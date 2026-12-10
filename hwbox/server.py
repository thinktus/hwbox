"""hwbox 图形界面的本地服务。

只依赖标准库：起一个 HTTP 服务，前端调用的还是同一份采集层
（collect / disk / bench / health），所以终端版和图形版看到的数值必然一致，
不存在两套逻辑各自漂移的问题。

默认不设口令：端口固定在 27182（e 的前几位，好记且几乎没人用），
在本机上打开 http://127.0.0.1:27182/，局域网里用 http://本机IP:27182/。
要防同事顺手点进来，加 --token 你的口令 即可回到凭口令访问。
"""

import json
import mimetypes
import os
import shutil
import subprocess
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import bench as B
from . import collect as COL
from . import disk as DK
from . import health as HEALTH
from . import report as R
from . import report_html as RH
from . import tools as TL
from . import util as U

VERSION = "0.1.0"
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")

# 固定端口：27182 = e 的前几位（2.718281828…），好记，且不在任何常见
# 服务（80/443/3000/8080/8000/8731…）里，撞上的概率极低。
# 真撞上了 find_port() 会往后顺延，启动时会打印实际地址。
DEFAULT_PORT = 27182

# SMART 读取要 fork smartctl，且结果几分钟内不会变，做一层短缓存
_smart_cache = {}
_smart_lock = threading.Lock()
SMART_TTL = 60.0


# ============================================================
#  后台任务（测速、跑分、压力测试都是长任务）
# ============================================================
class Job(object):
    def __init__(self, kind, title):
        self.id = "%s-%d" % (kind, int(time.time() * 1000) % 100000)
        self.kind = kind
        self.title = title
        self.state = "running"        # running / done / error / cancelled
        self.progress = 0.0
        self.message = ""
        self.result = None
        self.error = None
        self.started = time.time()
        self.finished = None
        self._cancel = False
        # 外部工具的输出走这里：日志行 + 总行数，前端每次取末尾一段
        self.log = []
        self.log_n = 0
        self._proc = None
        self.auth_required = False    # 正在等 pkexec 授权框，前端据此提示
        self._auth_timed_out = False

    def cancel(self):
        self._cancel = True
        p = self._proc
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass

    def cancelled(self):
        return self._cancel

    def set(self, pct=None, msg=None):
        if pct is not None:
            self.progress = max(0.0, min(1.0, float(pct)))
        if msg is not None:
            self.message = msg

    def out(self, line):
        """追加一行输出。只留最近 400 行，长跑的任务不会把内存吃满。"""
        s = str(line).rstrip("\r\n")
        if not s:
            return
        self.log.append(s)
        self.log_n += 1
        if len(self.log) > 400:
            del self.log[:200]
        self.message = s[-160:]

    def snapshot(self):
        keep = 200
        tail = self.log[-keep:]
        return {
            "id": self.id, "kind": self.kind, "title": self.title,
            "state": self.state, "progress": round(self.progress, 3),
            "message": self.message, "result": self.result,
            "error": self.error,
            "elapsed": round((self.finished or time.time()) - self.started, 1),
            "auth_required": self.auth_required,
            "log": "\n".join(tail),
            "log_from": self.log_n - len(tail),
            "log_n": self.log_n,
        }


class JobPool(object):
    def __init__(self):
        self._jobs = {}
        self._lock = threading.Lock()
        self._current = {}

    def start(self, kind, title, fn):
        """同一类任务同时只允许跑一个，避免两个测速互相拖累。"""
        with self._lock:
            cur = self._current.get(kind)
            if cur and cur.state == "running":
                return cur
            job = Job(kind, title)
            self._jobs[job.id] = job
            self._current[kind] = job

        def runner():
            try:
                out = fn(job)
                if job.cancelled():
                    job.state = "cancelled"
                else:
                    job.state = "done"
                    job.result = out
            except Exception as e:
                if job.cancelled():
                    job.state = "cancelled"
                else:
                    job.state = "error"
                    job.error = "%s: %s" % (type(e).__name__, e)
                    job.result = {"traceback": traceback.format_exc()[-1200:]}
            finally:
                job.finished = time.time()
                if job.state == "running":
                    job.state = "done"

        t = threading.Thread(target=runner, daemon=True)
        t.start()
        return job

    def get(self, jid):
        with self._lock:
            return self._jobs.get(jid)

    def cancel(self, jid):
        job = self.get(jid)
        if job and job.state == "running":
            job.cancel()
            return True
        return False

    def active(self, kind=None):
        with self._lock:
            if kind:
                j = self._current.get(kind)
                return j if j and j.state == "running" else None
            return [j for j in self._jobs.values() if j.state == "running"]


JOBS = JobPool()


# ============================================================
#  数据整形
# ============================================================
def _smart(node, fresh=False):
    now = time.time()
    with _smart_lock:
        hit = _smart_cache.get(node)
        if hit and not fresh and now - hit[0] < SMART_TTL:
            return hit[1]
    data = DK.smart(node)
    with _smart_lock:
        _smart_cache[node] = (now, data)
    return data


def _disk_item(d):
    """把一块盘整理成前端直接可用的一条。"""
    node = d["node"]
    mount = DK.primary_mount(node)
    mu = DK.usage(mount)
    return {
        "node": node,
        "path": d.get("path") or "/dev/" + node,
        "model": d.get("model") or "未知型号",
        "serial": d.get("serial") or "",
        "size": d.get("size") or 0,
        "media": d.get("media") or "",
        "bus": d.get("bus") or "",
        "rota": d.get("rota"),
        "mount": mount,
        "usage": dict(mu) if mu else None,
    }


def api_meta():
    return {
        "version": VERSION,
        "python": ".".join(str(x) for x in __import__("sys").version_info[:3]),
        "hostname": COL.hostname(),
        "user": COL.current_user(),
        "linux": U.IS_LINUX,
        "root": U.is_root(),
        "smartctl": DK.smartctl_available(),
        "demo": os.environ.get("HWBOX_DEMO") == "1",
        "os": COL.os_pretty(),
        "kernel": COL.kernel(),
        "pdf": bool(RH.find_chrome()),
        "serve": {
            "host": _host,
            "port": (_httpd.server_address[1] if _httpd else 0),
            "remote": _host not in ("127.0.0.1", "localhost", ""),
        },
    }


def api_overview():
    disks = [_disk_item(d) for d in DK.list_disks()]
    # 顺手补上每块盘的健康结论，健康评估那一栏已经读过 SMART，这里不会额外多一次调用
    for d in disks:
        try:
            lvl, msg = DK.smart_verdict(DK.smart(d["node"]))
        except Exception:
            lvl, msg = "unknown", "读取失败"
        d["health"] = {"level": lvl, "text": msg}
    mem = COL.mem_info()
    cpu = COL.cpu_info()
    items = HEALTH.evaluate(disks=disks, mem=mem, cpu_temp=COL.cpu_temp())
    lvl, text = HEALTH.summary(items)
    return {
        "system": {
            "hostname": COL.hostname(),
            "os": COL.os_pretty(),
            "kernel": COL.kernel(),
            "arch": COL.arch(),
            "uptime": COL.uptime(),
            "user": COL.current_user(),
            "load": COL.loadavg(),
            "board": COL.board_info(),
            "virtual": COL.virtualization(),
        },
        "cpu": {
            "model": cpu.get("model"),
            "cores": cpu.get("cores"),
            "threads": cpu.get("threads"),
            "usage": COL.cpu_usage(),
            "temp": COL.cpu_temp(),
            "freq": COL.cpu_freq_now(),
            "freq_max": COL.cpu_freq_max(),
            "cache": cpu.get("cache"),
        },
        "mem": {
            "total": mem.get("total"), "used": mem.get("used"),
            "available": mem.get("available"),
            "swap_total": mem.get("swap_total"), "swap_used": mem.get("swap_used"),
        },
        "disks": disks,
        "gpu": COL.gpu_list(),
        "net": [dict(n, ipv4=(COL.net_addrs().get(n["name"]) or {}).get("ipv4", []))
                for n in COL.net_ifaces()],
        "health": {"level": lvl, "text": text, "items": items},
    }


def api_cpu():
    c = dict(COL.cpu_info())
    c["usage"] = COL.cpu_usage()
    c["per_core"] = COL.per_core_usage()
    c["freq"] = COL.cpu_freq_now()
    c["freq_max"] = COL.cpu_freq_max()
    c["temp"] = COL.cpu_temp()
    c["caches"] = [{"level": l, "type": t, "size": s} for l, t, s in COL.cpu_caches()]
    c["top"] = COL.top_procs(8)
    return c


def api_memory():
    m = dict(COL.mem_info())
    mods = COL.mem_modules()
    out = []
    for mo in mods:
        out.append({
            "slot": mo.get("Locator") or mo.get("Bank Locator") or "—",
            "size": mo.get("Size") or "—",
            "type": mo.get("Type") or "—",
            "speed": mo.get("Speed") or mo.get("Configured Memory Speed") or "—",
            "vendor": mo.get("Manufacturer") or "—",
            "part": mo.get("Part Number") or "—",
            "rank": mo.get("Rank") or "—",
        })
    m["modules"] = out
    m["bandwidth"] = (_last_bench("mem") or {}).get("mb_s")
    return m


def _last_bench(kind):
    """取最近一次跑分/测速的结果，供各页面复用。"""
    j = JOBS._current.get(kind)
    return j.result if j and j.state == "done" else None


def api_disks():
    ds = [_disk_item(d) for d in DK.list_disks()]
    for d in ds:
        s = _smart(d["node"])
        lvl, msg = DK.smart_verdict(s)
        d["health"] = {"level": lvl, "text": msg}
        d["health_raw"] = s.get("health")
        d["temp"] = s.get("temp")
    return {"disks": ds, "smartctl": DK.smartctl_available(), "root": U.is_root()}


def api_smart(node, fresh=False):
    if not node:
        return {"error": "缺少设备名"}
    s = dict(_smart(node, fresh))
    s["verdict"] = dict(zip(("level", "text"), DK.smart_verdict(s)))
    s["partitions"] = DK.partitions(node)
    s["bus"] = DK.bus_label(node) if hasattr(DK, "bus_label") else ""
    s["usage"] = DK.usage(DK.primary_mount(node))
    return s


def api_sensors():
    items = COL.hwmon_list()
    groups = {"temp": [], "fan": [], "power": [], "in": []}
    for it in items:
        groups.setdefault(it["kind"], []).append(it)
    return {
        "items": items,
        "groups": groups,
        "cpu_temp": COL.cpu_temp(),
        "acpi": U.have("acpi"),
    }


def api_gpu():
    return {
        "cards": COL.gpu_list(),
        "driver": COL.gpu_driver(),
        "has_nvidia": U.have("nvidia-smi"),
    }


def api_net():
    addrs = COL.net_addrs()
    out = []
    for n in COL.net_ifaces():
        a = addrs.get(n["name"]) or {}
        d = dict(n)
        d["ipv4"] = a.get("ipv4", [])
        d["ipv6"] = a.get("ipv6", [])
        out.append(d)
    return {"ifaces": out, "users": COL.logged_users()}


def api_report():
    return {"text": R.build_text()}


def api_tools():
    lst, summary = TL.detect()
    # 让页面知道「现在能不能装」：普通用户且没有提权手段时，安装按钮点了也白点
    pre, how = _elevate()
    summary["root"] = U.is_root()
    summary["elevate"] = how
    summary["can_install"] = pre is not None
    cats = []
    for key, title in TL.CATS:
        items = [x for x in lst if x["cat"] == key]
        if not items:
            continue
        cats.append({
            "key": key,
            "title": title,
            "items": items,
            "have": sum(1 for x in items if x["installed"]),
            "total": len(items),
        })
    return {"tools": lst, "summary": summary, "cats": cats}


# ============================================================
#  外部工具：真装、真跑
# ============================================================
def _is_root():
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def _elevate():
    """要 root 时用谁提权。

    已经是 root 就不提；普通用户下先试 sudo -n（配了 NOPASSWD 就秒过，不会卡），
    再退 pkexec（弹一次系统授权框）。都没有就直说，别让用户对着失败发呆。
    """
    if _is_root():
        return [], "root"
    if shutil.which("sudo"):
        try:
            r = subprocess.run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=4)
            if r.returncode == 0:
                return ["sudo", "-n"], "sudo"
        except Exception:
            pass
    if shutil.which("pkexec"):
        return ["pkexec"], "pkexec"
    return None, ""


def _run_stream(argv, job, cwd=None, limit=0, auth_timeout=0):
    """把子进程输出逐行灌进 job.log，返回退出码。

    limit 是整条命令的硬超时；auth_timeout 专门盯「等系统授权框」这一段：
    pkexec 弹了框但没人输密码时会一直挂着，界面上看着就像卡死。超过
    auth_timeout 且子进程一行都没吐出来，就主动终止并让调用方报错。
    """
    env = dict(os.environ)
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env.setdefault("LC_ALL", "C.UTF-8")
    env["LANG"] = env.get("LANG") or "C.UTF-8"
    job.out("$ " + " ".join(argv))
    baseline = job.log_n
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, bufsize=1, cwd=cwd, env=env,
                             universal_newlines=True, errors="replace")
    except FileNotFoundError:
        raise RuntimeError("找不到可执行文件：%s" % argv[0])
    except PermissionError:
        raise RuntimeError("没有执行权限：%s" % argv[0])
    job._proc = p
    timer = None
    auth_timer = None
    if limit:
        def _cut():
            if p.poll() is None:
                job.out("[超时 %d 秒，已终止]" % limit)
                try:
                    p.terminate()
                except Exception:
                    pass
        timer = threading.Timer(limit, _cut)
        timer.daemon = True
        timer.start()
    if auth_timeout:
        def _auth_cut():
            if p.poll() is None and job.log_n <= baseline:
                job.out("[等待授权超时 %d 秒，已终止]" % auth_timeout)
                job._auth_timed_out = True
                try:
                    p.terminate()
                except Exception:
                    pass
        auth_timer = threading.Timer(auth_timeout, _auth_cut)
        auth_timer.daemon = True
        auth_timer.start()
    try:
        for line in p.stdout:
            job.out(line)
            job.auth_required = False
            if job.cancelled():
                try:
                    p.terminate()
                except Exception:
                    pass
                break
        return p.wait()
    finally:
        if timer:
            timer.cancel()
        if auth_timer:
            auth_timer.cancel()
        job._proc = None


# 装包用原生 argv，不走 shell —— 包名再怪也不会被拼成别的命令
# apt 那两个 -o 是防 dpkg 在配置文件冲突时停在那儿等输入（stdin 是 DEVNULL，等不到就死住）
_INSTALL_ARGV = {
    "apt": ["apt-get", "install", "-y",
            "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold"],
    "dnf": ["dnf", "install", "-y"],
    "yum": ["yum", "install", "-y"],
    "pacman": ["pacman", "-S", "--needed", "--noconfirm"],
    "zypper": ["zypper", "--non-interactive", "install"],
    "apk": ["apk", "add"],
}


def job_tool_install(names=None):
    """names 为空表示「这一系源里能装的全部」。"""
    def fn(job):
        pm = TL.pkg_manager()
        lst, summary = TL.detect()
        base = _INSTALL_ARGV.get("dnf" if pm == "yum" else pm)
        if not base:
            raise RuntimeError("认不出包管理器，不知道该用哪条命令装")
        if names:
            want = []
            for n in names:
                t = next((x for x in lst if x["name"] == n), None)
                if not t:
                    raise RuntimeError("清单里没有 %s" % n)
                if t["installed"]:
                    job.out("已装，跳过：%s" % n)
                    continue
                if not t["pkg_here"]:
                    raise RuntimeError("%s 在 %s 的源里没有包，得走官方渠道"
                                       % (n, summary["pm_label"]))
                if t["pkg_here"] not in want:
                    want.append(t["pkg_here"])
        else:
            want = list(summary["aptable"])
            if not want:
                job.out("这个系里能装的都已经装好了")
                return {"code": 0, "installed": summary["have"]}

        pre, how = _elevate()
        if pre is None:
            raise RuntimeError("装包要 root：用 sudo hwbox --gui 重新启动，或先装 pkexec")
        if how == "pkexec":
            job.auth_required = True
            job.out("[等待授权] 屏幕中央会弹出系统授权框，请输入你的登录密码。")
            job.out("[提示] 这是系统的弹窗，hwbox 窗口此时不会动；90 秒不确认会自动取消。")
            job.out("[提示] 不想输密码：点「停止」，改用 sudo hwbox --gui 启动。")
        elif how == "sudo":
            job.out("[提示] 用 sudo -n 直接提权（已配 NOPASSWD）")
        argv = pre + base + want
        job.set(0.08, "安装 %d 个包…" % len(want))
        code = _run_stream(argv, job, limit=900, auth_timeout=90)
        if getattr(job, "_auth_timed_out", False):
            raise RuntimeError("等了 90 秒没拿到系统授权（授权框没弹或没人确认）；"
                               "请改用 sudo hwbox --gui 启动后重试")
        if job.cancelled():
            return {"cancelled": True}
        if code != 0:
            raise RuntimeError("包管理器退出码 %d（常见原因：源没更新、dpkg 被锁、"
                               "授权框被取消、或某个包名在这个发行版里不存在）" % code)
        job.set(1, "装完了")
        after, summ2 = TL.detect()
        return {"code": 0, "how": how, "have": summ2["have"], "total": summ2["total"],
                "installed": [x["name"] for x in after if x["installed"]]}
    return JOBS.start("tool-install", "安装外部工具", fn)


def job_tool_run(name):
    def fn(job):
        lst, _ = TL.detect()
        t = next((x for x in lst if x["name"] == name), None)
        if not t:
            raise RuntimeError("清单里没有 %s" % name)
        if not t["installed"]:
            raise RuntimeError("还没装：%s（先点安装）" % name)
        argv, sec = TL.gui_argv(name)
        if not argv:
            raise RuntimeError("%s 不能在界面里代跑：%s"
                               % (name, t.get("why_not") or "要自己定参数"))
        if t.get("root"):
            pre, how = _elevate()
            if pre is None:
                raise RuntimeError("这个工具要 root：用 sudo hwbox --gui 重新启动，或先装 pkexec")
            if how == "pkexec":
                job.auth_required = True
                job.out("[等待授权] 屏幕中央会弹出系统授权框，请输入你的登录密码。")
                job.out("[提示] 没看到弹窗或不想输密码：点「停止」，改用 sudo hwbox --gui 启动。")
            argv = pre + argv
        job.set(0.02, "运行 %s（上限 %d 秒）" % (name, sec))
        code = _run_stream(argv, job, limit=sec, auth_timeout=min(90, sec))
        if getattr(job, "_auth_timed_out", False):
            raise RuntimeError("等了 %d 秒没拿到系统授权；请确认屏幕中央的授权框，"
                               "或改用 sudo hwbox --gui 启动后重试" % min(90, sec))
        if job.cancelled():
            return {"cancelled": True, "code": code}
        job.set(1, "结束，退出码 %d" % code)
        # fio / iozone 会在 /tmp 留测试文件，跑完顺手清掉
        for f in ("/tmp/hwbox-fio.tmp", "/tmp/hwbox-iozone.tmp"):
            try:
                os.unlink(f)
            except OSError:
                pass
        return {"code": code, "limit": sec}
    return JOBS.start("tool-run", "运行 %s" % name, fn)


# ============================================================
#  长任务入口
# ============================================================
def job_speed(node, size_mb=200):
    def fn(job):
        mount = DK.primary_mount(node) or "/tmp"
        if not os.access(mount, os.W_OK):
            raise RuntimeError("目录不可写：%s（需要 root 或换一块盘）" % mount)
        job.set(0, "顺序写入 %d MB…" % size_mb)
        seq = B.disk_seq(mount, size_mb=size_mb, cancel=job.cancelled,
                         on_progress=lambda what, p: job.set(p * 0.7, "%s中…" % what))
        if job.cancelled():
            return {"cancelled": True}
        job.set(0.72, "4K 随机…")
        rnd = B.disk_rand(mount, size_mb=min(64, size_mb), cancel=job.cancelled)
        job.set(1.0, "完成")
        return {"node": node, "mount": mount, "seq": seq, "rand": rnd,
                "score": B.score_disk(seq.get("write"), seq.get("read"))}
    return JOBS.start("speed", "磁盘测速", fn)


def job_mem(seconds=1.0):
    """只测内存带宽，供内存页单独调用。"""
    def fn(job):
        job.set(0.15, "遍历内存…")
        mb, info = B.mem_bandwidth(seconds)
        job.set(1.0, "完成")
        return {"mb_s": round(mb), "score": B.score_mem(mb), "info": info}
    return JOBS.start("mem", "内存带宽", fn)


def job_bench(seconds=1.0):
    def fn(job):
        job.set(0.05, "处理器单核…")
        single = B.cpu_single(seconds, cancel=job.cancelled)
        job.set(0.45, "处理器多核…")
        multi_raw, multi_info = B.cpu_multi(seconds * 1.2, cancel=job.cancelled)
        job.set(0.75, "内存带宽…")
        mem, mem_info = B.mem_bandwidth()
        job.set(0.9, "磁盘顺序读写…")
        mount = _bench_mount()
        seq = B.disk_seq(mount, size_mb=64, cancel=job.cancelled)
        job.set(1.0, "完成")

        sc = B.score_cpu(single, multi_raw)
        s_mem = B.score_mem(mem)
        s_disk = B.score_disk(seq.get("write"), seq.get("read"))
        total = round(sc["cpu"] * 0.5 + s_mem * 0.25 + s_disk * 0.25)
        grade, desc, lvl = B.grade(total)
        return {
            "raw": {"cpu_single": round(single), "cpu_multi": round(multi_raw),
                    "mem": round(mem), "disk_write": round(seq.get("write") or 0),
                    "disk_read": round(seq.get("read") or 0),
                    "mount": mount, "mode": multi_info.get("mode", "")},            "parts": [
                {"key": "cpu", "name": "处理器", "score": sc["cpu"]},
                {"key": "mem", "name": "内存", "score": s_mem},
                {"key": "disk", "name": "磁盘", "score": s_disk},
            ],
            "sub": [{"name": "单核", "score": sc["single"]},
                    {"name": "多核", "score": sc["multi"]}],
            "total": total, "grade": grade, "desc": desc, "level": lvl,
        }
    return JOBS.start("bench", "综合跑分", fn)


def _bench_mount():
    """跑分选一个可写的目录：优先第一块盘的挂载点，退回 /tmp。"""
    for d in DK.list_disks():
        m = DK.primary_mount(d["node"])
        if m and os.access(m, os.W_OK):
            return m
    for cand in ("/tmp", "/var/tmp", os.path.expanduser("~")):
        if os.path.isdir(cand) and os.access(cand, os.W_OK):
            return cand
    return "/tmp"


def job_stress(seconds=30):
    def fn(job):
        import multiprocessing as mp
        workers = min(32, (os.cpu_count() or 2))
        job.set(0.02, "已启动 %d 个满载进程" % workers)
        t0 = time.time()
        procs = []
        for i in range(workers):
            p = mp.Process(target=_burn, args=(seconds + 5,))
            p.daemon = True
            p.start()
            procs.append(p)

        samples = []
        while time.time() - t0 < seconds:
            if job.cancelled():
                break
            el = time.time() - t0
            samples.append({"t": round(el, 1), "temp": COL.cpu_temp(),
                            "usage": COL.cpu_usage()})
            job.set(min(0.98, el / seconds),
                    "满载中 %d 秒 / 共 %d 秒 · 温度 %s" % (
                        int(el), int(seconds),
                        ("%.0f°C" % COL.cpu_temp()) if COL.cpu_temp() else "—"))
            time.sleep(1.0)

        for p in procs:
            if p.is_alive():
                p.terminate()
        for p in procs:
            p.join(timeout=2)

        temps = [s["temp"] for s in samples if s["temp"]]
        job.set(1.0, "结束")
        return {
            "seconds": int(time.time() - t0),
            "workers": workers,
            "samples": samples,
            "temp_max": max(temps) if temps else None,
            "temp_avg": round(sum(temps) / len(temps), 1) if temps else None,
            "usage_avg": round(sum(s["usage"] for s in samples) / len(samples), 1)
            if samples else None,
        }
    return JOBS.start("stress", "压力测试", fn)


def _burn(seconds):
    """纯整数循环，把单核跑满。"""
    import time as _t
    end = _t.time() + seconds
    x = 12345
    while _t.time() < end:
        for _ in range(2000):
            x = (x * 1103515245 + 12345) & 0x7FFFFFFF
    return x


# ============================================================
#  HTTP
# ============================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "hwbox/" + VERSION
    protocol_version = "HTTP/1.1"

    # ---------- 输出 ----------
    def _send(self, code, body, ctype="application/json; charset=utf-8",
              extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str))

    def _err(self, msg, code=400):
        self._json({"error": str(msg)}, code)

    # ---------- 静态文件 ----------
    def _static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/")
        # 只允许读 web 目录内的文件
        full = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not full.startswith(WEB_DIR) or not os.path.isfile(full):
            self._send(404, "404 %s" % rel, "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",
                                                  "image/svg+xml"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            body = f.read()
        self._send(200, body, ctype)

    # ---------- 访问口令（只有在显式给了 --token 时才生效） ----------
    def _need_token(self):
        return bool(_token)

    def _auth(self, q):
        """返回 ok / set（用 ?t= 换 cookie）/ deny。没设口令就直接放行。"""
        if not self._need_token():
            return "ok"
        got = q.get("t") or ""
        if got and got == _token:
            return "set"
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "hwbox_token" and v == _token:
                return "ok"
        return "deny"

    def _deny(self):
        page = ("<!DOCTYPE html><meta charset=\"utf-8\">"
                "<title>hwbox 需要访问口令</title>"
                "<body style=\"font:15px/1.7 system-ui;background:#0e141d;color:#dfe7f0;"
                "display:flex;align-items:center;justify-content:center;height:100vh;margin:0\">"
                "<form style=\"background:#151d29;padding:26px 30px;border-radius:10px;"
                "border:1px solid #26303f\">"
                "<h2 style=\"margin:0 0 6px;font-size:16px\">hwbox 需要访问口令</h2>"
                "<p style=\"margin:0 0 14px;color:#8b98a8;font-size:12.5px\">"
                "口令在启动 hwbox 的那台机器的终端里</p>"
                "<input name=\"t\" placeholder=\"粘贴口令\" autofocus "
                "style=\"width:250px;padding:7px 9px;border-radius:6px;"
                "border:1px solid #2b3546;background:#0b1119;color:#dfe7f0\">"
                "<button style=\"margin-left:8px;padding:7px 14px;border-radius:6px;border:0;"
                "background:#29d3e8;color:#04171b;font-weight:600\">进入</button></form>")
        self._send(401, page, "text/html; charset=utf-8")

    # ---------- 路由 ----------
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        path = unquote(u.path)
        _touch()
        st = self._auth(q)
        if st == "set":
            self.send_response(302)
            self.send_header("Set-Cookie",
                             "hwbox_token=%s; Path=/; HttpOnly; SameSite=Lax" % _token)
            self.send_header("Location", path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if st != "ok":
            return self._deny()
        try:
            if not path.startswith("/api/"):
                return self._static(path)

            if path == "/api/meta":
                return self._json(api_meta())
            if path == "/api/ping":
                _touch()
                return self._json({"ok": True})
            if path == "/api/overview":
                return self._json(api_overview())
            if path == "/api/cpu":
                return self._json(api_cpu())
            if path == "/api/memory":
                return self._json(api_memory())
            if path == "/api/disks":
                return self._json(api_disks())
            if path == "/api/disk/smart":
                return self._json(api_smart(q.get("node", ""),
                                            fresh=q.get("fresh") == "1"))
            if path == "/api/sensors":
                return self._json(api_sensors())
            if path == "/api/gpu":
                return self._json(api_gpu())
            if path == "/api/net":
                return self._json(api_net())
            if path == "/api/tools":
                return self._json(api_tools())
            if path == "/api/report":
                return self._json(api_report())
            if path == "/api/report/html":
                body = RH.build_html(q.get("serial", "1") not in ("0", "no"))
                dl = q.get("download", "") in ("1", "yes")
                extra = {}
                if dl:
                    extra["Content-Disposition"] = (
                        'attachment; filename="%s"' % RH.default_name("html"))
                self._send(200, body, "text/html; charset=utf-8", extra)
                return
            if path == "/api/report/pdf":
                try:
                    data = RH.pdf_bytes(q.get("serial", "1") not in ("0", "no"))
                except Exception as e:
                    return self._err(str(e), 501)
                self._send(200, data, "application/pdf", {
                    "Content-Disposition": 'attachment; filename="%s"'
                                           % RH.default_name("pdf")})
                return
            if path == "/api/job":
                job = JOBS.get(q.get("id", ""))
                if not job:
                    return self._err("任务不存在", 404)
                return self._json(job.snapshot())
            if path == "/api/jobs":
                return self._json({"jobs": [j.snapshot() for j in JOBS.active()]})
            if path == "/api/shutdown":
                self._json({"ok": True})
                threading.Thread(target=_shutdown, daemon=True).start()
                return
            return self._err("未知接口 %s" % path, 404)
        except Exception as e:
            tb = traceback.format_exc()[-800:]
            return self._json({"error": "%s: %s" % (type(e).__name__, e),
                               "traceback": tb}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        _touch()

        qa = {k: v[0] for k, v in parse_qs(u.query).items()}
        if self._auth(qa) not in ("ok", "set"):
            return self._err("需要访问口令", 401)

        try:
            if u.path == "/api/job/speed":
                node = body.get("node") or ""
                if not node:
                    return self._err("缺少设备名")
                size = int(body.get("size_mb") or 200)
                job = job_speed(node, size)
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/bench":
                job = job_bench(float(body.get("seconds") or 1.0))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/mem":
                job = job_mem(float(body.get("seconds") or 1.0))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/stress":
                job = job_stress(int(body.get("seconds") or 30))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/tools/install":
                job = job_tool_install(body.get("names") or None)
                return self._json({"job": job.snapshot()})
            if u.path == "/api/tools/run":
                name = (body.get("name") or "").strip()
                if not name:
                    return self._err("缺少工具名")
                job = job_tool_run(name)
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/cancel":
                ok = JOBS.cancel(body.get("id") or "")
                return self._json({"ok": ok})
            return self._err("未知接口 %s" % u.path, 404)
        except Exception as e:
            tb = traceback.format_exc()[-800:]
            return self._json({"error": "%s: %s" % (type(e).__name__, e),
                               "traceback": tb}, 500)

    def log_message(self, fmt, *args):
        pass          # 静音：本地工具不需要访问日志


def _touch():
    global _last_seen
    _last_seen = time.time()


_last_seen = 0.0
_httpd = None
_host = "0.0.0.0"       # 监听地址
_token = ""             # 空 = 不设口令；给了才校验


def _shutdown():
    time.sleep(0.2)
    if _httpd:
        _httpd.shutdown()


def _watchdog(idle=120.0):
    """窗口关掉后自动退出，避免服务在后台残留。"""
    global _last_seen
    while True:
        time.sleep(5)
        if _last_seen and time.time() - _last_seen > idle:
            try:
                if _httpd:
                    _httpd.shutdown()
            except Exception:
                pass
            # 主线程还在 sleep 循环里等着，这里直接结束进程
            os._exit(0)


def find_port(port=0, host="127.0.0.1"):
    """优先用给的端口；被占了就往后顺延几个，都不行再交给系统随便挑。"""
    import socket
    base = port or DEFAULT_PORT
    tries = [base] + [base + i for i in range(1, 6)] + [0]
    for p in tries:
        s = socket.socket()
        try:
            s.bind((host, p))
            real = s.getsockname()[1]
            s.close()
            return real
        except OSError:
            s.close()
            continue
    return 0


def serve(port=0, open_ui=True, host="0.0.0.0", token="", watchdog=None):
    """启动服务。返回 (httpd, url)。

    默认走 27182、不设口令：本机 http://127.0.0.1:27182/，局域网
    http://本机IP:27182/。给了 token 才会要求口令（适合开在不可信网络上）。

    watchdog 为 None 时跟随 open_ui：窗口模式（页面每 15 秒 ping 一次）关掉窗口
    两分钟就自行退出，好把端口让出来；--serve 常驻模式不该这样，传 False。
    """
    global _httpd, _host, _token
    p = find_port(port, host)
    _host = host
    _token = token
    httpd = ThreadingHTTPServer((host, p), Handler)
    httpd.daemon_threads = True
    _httpd = httpd
    shown = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = "http://%s:%d/" % (shown, httpd.server_address[1])
    if token:
        url += "?t=" + token

    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    if (open_ui if watchdog is None else watchdog) and not token:
        threading.Thread(target=_watchdog, daemon=True).start()
    _touch()

    if open_ui:
        threading.Thread(target=open_window, args=(url,), daemon=True).start()
    return httpd, url


def open_window(url):
    """优先用 Chromium 内核的 --app 模式开一个无地址栏的窗口，
    退化成默认浏览器，再退化成 xdg-open。"""
    if os.name == "nt":
        for exe in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
            if os.path.exists(exe):
                subprocess.Popen([exe, "--app=" + url, "--window-size=1320,880",
                                  "--disable-extensions"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return "app"
        webbrowser.open(url)
        return "browser"

    for exe in ("google-chrome", "chromium", "chromium-browser",
                "microsoft-edge", "brave-browser", "vivaldi"):
        path = shutil.which(exe)
        if not path:
            continue
        try:
            subprocess.Popen([path, "--app=" + url, "--window-size=1320,880"],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return "app"
        except OSError:
            continue

    if shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return "xdg-open"
    webbrowser.open(url)
    return "browser"
