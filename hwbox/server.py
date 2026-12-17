"""hwbox 图形界面的本地服务。

只依赖标准库：起一个 HTTP 服务，前端调用的还是同一份采集层
（collect / disk / bench / health），所以终端版和图形版看到的数值必然一致，
不存在两套逻辑各自漂移的问题。

端口固定在 27182（e 的前几位，好记且几乎没人用）。只监听本机
（默认 --gui）时直接打开即可；监听局域网（--serve / --host 0.0.0.0）时
httpbox 会自动生成一次性访问口令并要求带口令访问，避免同一网段的人
随手打开就能点压测、装包或关掉服务。想固定口令可加 --token 你的口令。
"""

import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import VERSION
from . import accept as ACCEPT
from . import alerts as AL
from . import bench as B
from . import collect as COL
from . import dcgm as DCGM
from . import disk as DK
from . import gpustress as GP
from . import health as HEALTH
from . import modelbench as MB
from . import netbench as NB
from . import pcie as PCIE
from . import priv as PRIV
from . import report as R
from . import report_html as RH
from . import state as ST
from . import tools as TL
from . import util as U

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
        """追加一行输出。只留最近 2000 行：够装下 hardinfo 这类完整报告
        （约 1200 行），长跑任务也不会把内存吃满。"""
        s = str(line).rstrip("\r\n")
        if not s:
            return
        self.log.append(s)
        self.log_n += 1
        if len(self.log) > 2000:
            del self.log[:1000]
        self.message = s[-160:]

    def snapshot(self, keep=2000):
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
    DONE_TTL = 3600.0          # 已完成任务保留 1 小时，供页面轮询收尾
    MAX_JOBS = 200             # 再多就淘汰最老的已完成任务，防止内存只涨不降

    def __init__(self):
        self._jobs = {}
        self._lock = threading.Lock()
        self._current = {}

    def _prune_locked(self, now=None):
        now = time.time() if now is None else now
        dead = [jid for jid, j in self._jobs.items()
                if j.state != "running" and j.finished
                and now - j.finished > self.DONE_TTL]
        for jid in dead:
            self._jobs.pop(jid, None)
        if len(self._jobs) > self.MAX_JOBS:
            done = sorted((j.finished or j.started, jid)
                          for jid, j in self._jobs.items()
                          if j.state != "running")
            for _ts, jid in done[:len(self._jobs) - self.MAX_JOBS]:
                self._jobs.pop(jid, None)

    def start(self, kind, title, fn):
        """同一类任务同时只允许跑一个，避免两个测速互相拖累。"""
        with self._lock:
            self._prune_locked()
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
                    if out is not None and kind in ST.RESULT_KINDS:
                        try:
                            ST.record_result(kind, title, out)
                        except Exception:
                            traceback.print_exc()
            except Exception as e:
                if job.cancelled():
                    job.state = "cancelled"
                else:
                    job.state = "error"
                    # RuntimeError 是写给用户看的，别再套一层「RuntimeError:」
                    msg = str(e) or e.__class__.__name__
                    job.error = msg if isinstance(e, RuntimeError) \
                        else "%s: %s" % (type(e).__name__, msg)
                    traceback.print_exc()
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
    # fresh 必须继续往下传：否则只绕过了服务端这层 60 秒缓存，
    # DK.smart 自己的 20 秒缓存照样命中，页面点「重新扫描」还是读旧值
    data = DK.smart(node, force_scan=bool(fresh))
    with _smart_lock:
        _smart_cache[node] = (now, data)
    return data


def _disk_item(d, smart=None):
    """把一块盘整理成前端直接可用的一条。"""
    node = d["node"]
    mount = DK.primary_mount(node)
    mu = DK.usage(mount)
    if smart is None:
        try:
            smart = _smart(node)
        except Exception:
            smart = {}
    temp = smart.get("temp")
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
        "temp": temp,
        "usage": dict(mu) if mu else None,
    }


def _smart_state():
    """顶栏那枚 SMART 标签的真实状态：ok / cache / auth / missing。"""
    if os.environ.get("HWBOX_DEMO") == "1":
        return "ok"
    if not DK.smartctl_available():
        return "missing"
    if U.is_root() or PRIV.sudo_n_ok():
        return "ok"
    if PRIV.has_smart_cache():
        return "cache"
    return "auth"


def api_meta():
    return {
        "version": VERSION,
        "python": ".".join(str(x) for x in __import__("sys").version_info[:3]),
        "hostname": COL.hostname(),
        "user": COL.current_user(),
        "linux": U.IS_LINUX,
        "root": U.is_root(),
        "smartctl": DK.smartctl_available(),
        # 顶栏标签用：装了工具 ≠ 现在读得到，还得看权限 / 缓存
        "smart_state": _smart_state(),
        "demo": os.environ.get("HWBOX_DEMO") == "1",
        "os": COL.os_pretty(),
        "kernel": COL.kernel(),
        "pdf": bool(RH.find_chrome()),
        # 普通用户能不能读内存条 / SMART：直读、免密 sudo、或已授权过的缓存
        "priv": PRIV.status(),
        "serve": {
            "host": _host,
            "port": (_httpd.server_address[1] if _httpd else 0),
            "remote": _host not in ("127.0.0.1", "localhost", "::1", ""),
            "remote_readonly": _remote_readonly_enabled(),
        },
    }


def api_overview():
    disks = []
    for d in DK.list_disks():
        try:
            s = _smart(d["node"])
        except Exception:
            s = {}
        item = _disk_item(d, s)
        try:
            lvl, msg = DK.smart_verdict(s)
        except Exception:
            lvl, msg = "unknown", "读取失败"
        item["health"] = {"level": lvl, "text": msg}
        disks.append(item)
    mem = COL.mem_info()
    cpu = COL.cpu_info()
    items = HEALTH.evaluate(disks=disks, mem=mem, cpu_temp=COL.cpu_temp())
    lvl, text = HEALTH.summary(items)
    addrs = COL.net_addrs()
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
            "vendor": cpu.get("vendor"),
            "sockets": cpu.get("sockets"),
            "cores": cpu.get("cores"),
            "threads": cpu.get("threads"),
            "cores_per_socket": cpu.get("cores_per_socket"),
            "threads_per_socket": cpu.get("threads_per_socket"),
            "packages": cpu.get("packages"),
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
        "gpu_nvidia": COL.gpu_nvidia(),
        "net": [dict(n, ipv4=(addrs.get(n["name"]) or {}).get("ipv4", []))
                for n in COL.net_ifaces()],
        "health": {"level": lvl, "text": text, "items": items},
    }


def api_cpu():
    c = dict(COL.cpu_info())
    c["usage"] = COL.cpu_usage()
    c["per_core"] = COL.per_core_usage()
    c["freq"] = COL.cpu_freq_now()
    c["freq_max"] = COL.cpu_freq_max()
    c["freq_base"] = COL.cpu_freq_base()
    c["temp"] = COL.cpu_temp()
    c["temp_each"] = COL.cpu_temp_each()
    c["core_threads"] = COL.core_threads()
    c["caches"] = [{"level": l, "type": t, "size": s} for l, t, s in COL.cpu_caches()]
    c["top"] = COL.top_procs(8)
    return c


def api_cpu_live():
    """处理器页每秒拉一次：只给会变的数，top / 指令集 / 缓存都不带。"""
    return {
        "usage": COL.cpu_usage(),
        "per_core": COL.per_core_usage(),
        "freq": COL.cpu_freq_now(),
        "freq_max": COL.cpu_freq_max(),
        "temp": COL.cpu_temp(),
        "temp_each": COL.cpu_temp_each(),
        "load": COL.loadavg(),
    }


def api_memory():
    m = dict(COL.mem_info())
    slots = COL.mem_slots()
    out = []
    for mo in slots:
        if not mo.get("populated"):
            continue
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
    m["slots_total"] = len(slots)
    m["slots_used"] = len(out)
    m["slots_empty"] = max(0, len(slots) - len(out))
    m["temp_each"] = COL.mem_temp_each()
    m["bandwidth"] = (_last_bench("mem") or {}).get("mb_s")
    # 普通用户也能读：直读 / sudo -n / 上次授权的缓存，都没有才要求授权
    st = COL.mem_status()
    m["source"] = st["source"]
    m["cache_ts"] = st["ts"]
    m["need_auth"] = st["need_auth"]
    m["priv"] = dict(PRIV.status(), error=st["error"])
    return m


def _last_bench(kind):
    """取最近一次跑分/测速的结果，供各页面复用。"""
    j = JOBS._current.get(kind)
    return j.result if j and j.state == "done" else None


def api_disks(fresh=False):
    ds = []
    for d in DK.list_disks():
        s = _smart(d["node"], fresh)
        item = _disk_item(d, s)
        lvl, msg = DK.smart_verdict(s)
        item["health"] = {"level": lvl, "text": msg}
        item["health_raw"] = s.get("health")
        item["temp"] = s.get("temp")
        item["source"] = s.get("source") or ""
        item["cache_ts"] = s.get("cache_ts") or 0
        item["need_auth"] = bool(s.get("need_auth"))
        item["smart_error"] = s.get("error") or ""
        ds.append(item)
    need = any(d["need_auth"] for d in ds)
    return {"disks": ds, "smartctl": DK.smartctl_available(), "root": U.is_root(),
            "need_auth": need, "priv": dict(PRIV.status(),
                                            error=next((d["smart_error"] for d in ds
                                                        if d["smart_error"]), ""))}


_DEV_NODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def api_smart(node, fresh=False):
    if not node:
        return {"error": "缺少设备名"}
    node = str(node).strip()
    if not _DEV_NODE_RE.match(node) or ".." in node:
        return {"error": "设备名不合法"}
    # 只允许查当前枚举到的物理磁盘，不把任意字符串拼成 /dev/<node> 交给 smartctl
    if node not in {d["node"] for d in DK.list_disks()}:
        return {"error": "未知磁盘设备：%s" % node}
    s = dict(_smart(node, fresh))
    s["verdict"] = dict(zip(("level", "text"), DK.smart_verdict(s)))
    s["partitions"] = DK.partitions(node)
    s["usage"] = DK.usage(DK.primary_mount(node))
    return s


# ============================================================
#  实时指标：压测时页面上的「跑着的数字」
# ============================================================
_LIVE = {"ts": 0.0, "cpu": {}, "gpu": (0.0, []), "resp": None, "resp_ts": 0.0}
_live_lock = threading.Lock()


def _stat_sample():
    """读 /proc/stat，返回 {cpu: (idle, total), cpu0: (...), ...}。"""
    out = {}
    try:
        with open("/proc/stat", "r") as f:
            for line in f:
                if not line.startswith("cpu"):
                    break
                parts = line.split()
                key = parts[0]
                nums = [int(x) for x in parts[1:]]
                idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                out[key] = (idle, sum(nums))
    except Exception:
        pass
    return out


def _pct(prev, cur):
    di, dt = cur[0] - prev[0], cur[1] - prev[1]
    if dt <= 0:
        return None
    return max(0.0, min(100.0, (1.0 - float(di) / dt) * 100.0))


def _freq_mhz():
    best = 0.0
    try:
        with open("/proc/cpuinfo", "r") as f:
            for line in f:
                if line.startswith("cpu MHz"):
                    try:
                        best = max(best, float(line.split(":", 1)[1]))
                    except ValueError:
                        pass
    except Exception:
        pass
    return round(best)


def _gpu_live():
    """NVIDIA 走 nvidia-smi（1.5 秒缓存），AMD 读 sysfs；拿不到就空列表。"""
    now = time.time()
    with _live_lock:
        ts, cached = _LIVE["gpu"]
    if now - ts < 1.5:
        return cached
    out = []
    if shutil.which("nvidia-smi"):
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,temperature.gpu,power.draw",
                 "--format=csv,noheader,nounits"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, text=True)
            for line in (r.stdout or "").splitlines():
                parts = [x.strip() for x in line.split(",")]
                if len(parts) >= 3:
                    out.append({"name": parts[0],
                                "util": _num(parts[1]), "temp": _num(parts[2]),
                                "power": _num(parts[3]) if len(parts) > 3 else None})
        except Exception:
            pass
    if not out:
        for card in U.read_glob("/sys/class/drm", r"^card\d+$"):
            busy = U.read_int(os.path.join(card, "device", "gpu_busy_percent"))
            if busy is None:
                continue
            temp = None
            for f in U.read_glob(os.path.join(card, "device", "hwmon"), r"^hwmon\d+$"):
                temp = U.read_int(os.path.join(f, "temp1_input"))
                if temp:
                    temp = temp / 1000.0
                    break
            out.append({"name": os.path.basename(card), "util": busy,
                        "temp": temp, "power": None})
    out = out[:4]
    with _live_lock:
        _LIVE["gpu"] = (time.time(), out)
    return out


def _num(s):
    try:
        v = float(str(s).strip())
        return round(v, 1)
    except Exception:
        return None


def api_live():
    """轻量实时快照，压测时 1 秒拉一次：CPU 总占用 / 每核 / 频率 / 温度 / 内存 / 显卡。"""
    now = time.time()
    with _live_lock:
        cached = _LIVE.get("resp")
        if cached is not None and now - _LIVE.get("resp_ts", 0.0) < 0.2:
            return cached
    cur = _stat_sample()
    with _live_lock:
        prev = dict(_LIVE["cpu"])
        _LIVE["cpu"] = cur
    cpu = _pct(prev["cpu"], cur["cpu"]) if ("cpu" in prev and "cpu" in cur) else None
    cores = []
    for key, val in cur.items():
        if key == "cpu":
            continue
        p = prev.get(key)
        cores.append({"n": int(key[3:]) if key[3:].isdigit() else 0,
                      "pct": round(_pct(p, val), 1) if p else 0.0})
    cores.sort(key=lambda x: x["n"])

    mem = COL.mem_info()
    mem_pct = None
    try:
        total = float(mem.get("total") or 0)
        used = float(mem.get("used") or 0)
        if total:
            mem_pct = round(used * 100.0 / total, 1)
    except Exception:
        pass

    temps = [x for x in COL.hwmon_list() if x.get("kind") == "temp"]
    hottest = max(temps, key=lambda x: x["value"]) if temps else None

    res = {
        "ok": True,
        "ts": round(time.time(), 2),
        "cpu": round(cpu, 1) if cpu is not None else None,
        "cores": cores,
        "load": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
        "freq_mhz": _freq_mhz(),
        "temp": COL.cpu_temp(),
        "temp_max": round(hottest["value"], 1) if hottest else None,
        "temp_max_where": (hottest["chip"] + " " + hottest["label"]) if hottest else "",
        "mem": mem_pct,
        "gpu": _gpu_live(),
    }
    with _live_lock:
        _LIVE["resp"] = res
        _LIVE["resp_ts"] = time.time()
    return res


def api_priv():
    """当前用户能用到什么程度：直读 / 免密 sudo / 有没有 pkexec / 缓存读没读过。"""
    return {"priv": PRIV.status(), "memory": COL.mem_status()}


def api_priv_auth(body):
    """一次性授权：把 DMI 内存表和 SMART 抓下来写进缓存。

    密码只在这次请求里用一次（喂给 sudo -S 的 stdin），不落盘、不回显、
    不写日志。成功后普通用户再启动 hwbox 也能直接看到这些数据。
    """
    target = (body.get("target") or "all").strip()
    if target not in ("memory", "disks", "all"):
        return {"error": "target 只能是 memory / disks / all"}
    pwd = body.get("password")
    if pwd is not None and not isinstance(pwd, str):
        return {"error": "password 必须是字符串"}
    use_pkexec = bool(body.get("pkexec"))
    if pwd:
        pwd = pwd.rstrip("\n")
        use_pkexec = False

    res = {"target": target, "priv": PRIV.status()}
    if target in ("memory", "all"):
        res["memory"] = PRIV.authorize_memory(pwd, use_pkexec)
        COL.reset_mem_cache()
        res["memory"]["slots_now"] = len(COL.mem_slots())
    if target in ("disks", "all"):
        nodes = [d["node"] for d in DK.list_disks()]
        res["disks"] = PRIV.authorize_smart(nodes, pwd, use_pkexec)
        DK.clear_smart_cache()
        with _smart_lock:
            _smart_cache.clear()
    res["ok"] = bool((res.get("memory") or {}).get("ok")
                     or (res.get("disks") or {}).get("ok"))
    res["priv"] = PRIV.status()
    return res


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


# 温度告警阈值：和前端 tempKind 一套口径（<70 正常、70–84 偏高、≥85 过高）
ALARM_WARN = 70.0
ALARM_BAD = 85.0


def _temp_page(chip):
    """hwmon 芯片名 → 该去哪个页面看。认不出就回概览。"""
    c = (chip or "").lower()
    if any(k in c for k in ("coretemp", "k10temp", "zenpower", "cpu")):
        return "cpu"
    if any(k in c for k in ("nvme", "drivetemp")):
        return "storage"
    if any(k in c for k in ("amdgpu", "nouveau", "radeon", "i915", "xe")):
        return "gpu"
    if any(k in c for k in ("spd", "jc42", "dimm", "memory")):
        return "memory"
    if any(k in c for k in ("r8169", "igb", "e1000", "iwlwifi", "mt7921",
                            "ath", "ena", "bnx2", "net")):
        return "net"
    return "overview"


def api_alarm():
    """全机温度告警：hwmon 全部测温点 + NVIDIA 核心 / 显存。

    只报 ≥70°C 的点，按温度从高到低给前 6 个；level=bad 表示有 ≥85°C 的。
    消费级内存 / 显卡没有传感器就自然不参与，不显示假数据。
    """
    items, seen = [], set()

    def add(label, value, source, page):
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        if v < ALARM_WARN:
            return
        key = (page, round(v))          # 同一传感器可能被 hwmon / 专有接口各报一次
        if key in seen:
            return
        seen.add(key)
        items.append({"label": label, "value": round(v, 1), "source": source,
                      "page": page, "kind": "bad" if v >= ALARM_BAD else "warn"})

    for it in COL.hwmon_list():
        if it.get("kind") != "temp":
            continue
        add("%s · %s" % (it.get("chip") or "hwmon", it.get("label") or "temp"),
            it.get("value"), "hwmon", _temp_page(it.get("chip")))
    for g in COL.gpu_nvidia():
        add(g.get("name") or "NVIDIA GPU", g.get("temp"), "nvidia-smi", "gpu")
    for v in COL.gpu_vram_temp():
        add("%s 显存" % (v.get("name") or "GPU"), v.get("value"),
            v.get("source") or "hwmon", "gpu")

    items.sort(key=lambda x: x["value"], reverse=True)
    level = "ok"
    if items:
        level = "bad" if any(i["kind"] == "bad" for i in items) else "warn"
    return {"level": level, "max": items[0] if items else None,
            "items": items[:6], "warn": ALARM_WARN, "bad": ALARM_BAD}


def api_gpu():
    cards = COL.gpu_list()
    nv = COL.gpu_nvidia()
    try:
        link_map = {d["bdf"]: d for d in PCIE.topology().get("gpus") or []}
        links = []
        for x in nv:
            b = PCIE.normalize_bdf(x.get("pci"))
            d = link_map.get(b)
            links.append({
                "index": x.get("index"), "pci": x.get("pci"), "bdf": b,
                "link_speed": d.get("link_speed") if d else "",
                "link_width": d.get("link_width") if d else None,
                "max_speed": d.get("max_speed") if d else "",
                "max_width": d.get("max_width") if d else None,
                "degraded": bool(d and d.get("degraded")),
                "degraded_reason": d.get("degraded_reason") if d else "",
                "speed_reduced": bool(d and d.get("speed_reduced")),
                "speed_note": d.get("speed_note") if d else "",
                "replay_timeout": d.get("replay_timeout") if d else None,
            })
    except Exception:
        links = []
    try:
        dc = DCGM.sample()
    except Exception as e:
        dc = {"installed": False, "ready": False, "error": str(e), "gpus": []}
    return {
        "cards": cards,
        "nvidia": nv,
        "driver": nv[0] if nv else {},
        "has_nvidia": U.have("nvidia-smi"),
        "count": len(cards) or len(nv),
        "temps": COL.gpu_temp_each(),
        "vram_temp": COL.gpu_vram_temp(),
        "dcgm": dc,
        "pcie_links": links,
    }


def api_pcie():
    topo = PCIE.topology()
    return {
        "devices": topo.get("devices") or [],
        "summary": topo.get("summary") or {},
        "ifaces": PCIE.iface_pci_map(),
    }


def api_dcgm():
    return DCGM.sample()


def api_alerts(can_edit=False, light=False):
    cfg = AL.load_config()
    # 远程只读用户不需要看到完整 webhook 地址（可能带签名 token），只给主机部分
    if not can_edit and cfg.get("webhook"):
        try:
            u = urlparse(cfg["webhook"])
            cfg["webhook"] = ("%s://%s/…" % (u.scheme, u.netloc)) \
                if u.scheme and u.netloc else ""
        except Exception:
            cfg["webhook"] = ""
    out = {
        "config": cfg,
        "active": AL.cached_current(cfg),
        "can_edit": bool(can_edit),
        "background": AL.running(),
    }
    if not light:
        out["history"] = AL.history(100)
        out["audit"] = ST.read_audit(120)
    return out


def api_acceptance():
    return {
        "latest": ST.latest_acceptance(),
        "results": ST.latest_results(),
        "report": {
            "html": "/api/report/html",
            "pdf": "/api/report/pdf",
            "txt": "/api/report",
        },
    }


def api_gpustress():
    """内嵌 Linux 版 gpustress 的状态：二进制 / 驱动探活 / 可选模式与负载 / 显卡列表。"""
    return GP.info()


def api_net():
    addrs = COL.net_addrs()
    try:
        topo = PCIE.topology()
        pmap = PCIE.iface_pci_map()
        by_bdf = {x["bdf"]: x for x in topo.get("devices") or []}
    except Exception:
        by_bdf, pmap = {}, {}
    out = []
    for n in COL.net_ifaces():
        a = addrs.get(n["name"]) or {}
        d = dict(n)
        d["ipv4"] = a.get("ipv4", [])
        d["ipv6"] = a.get("ipv6", [])
        bdf = pmap.get(n["name"], "")
        d["pci"] = bdf
        pdev = by_bdf.get(bdf) if bdf else None
        if pdev:
            d["pcie"] = {
                "link_speed": pdev.get("link_speed") or "",
                "link_width": pdev.get("link_width"),
                "max_speed": pdev.get("max_speed") or "",
                "max_width": pdev.get("max_width"),
                "degraded": bool(pdev.get("degraded")),
                "degraded_reason": pdev.get("degraded_reason") or "",
            }
        out.append(d)
    return {"ifaces": out, "users": COL.logged_users(),
            "bw_port": NB.DEFAULT_PORT}


def api_report():
    return {"text": R.build_text()}


def api_tools():
    lst, summary = TL.detect()
    # 工具跟着部件走：每个工具标上它属于哪个页面，前端直接按 page 分组，
    # 不用在前端再维护一份 cat → 页面的映射
    for t in lst:
        t["page"] = TL.page_of(t)
    # 让页面知道「现在能不能装」：普通用户且没有提权手段时，安装按钮点了也白点
    pre, how = _elevate()
    # 页面按这个文案提示：普通用户 + 有 sudo 时其实走「页内输一次密码」，不是 pkexec 弹窗
    if PRIV.password_needed():
        how = "sudo-pw"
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
    # 页面维度：每个部件页各自有多少工具、其中多少能一键装
    pages = []
    for key, title, pcats in TL.PAGE_CATS:
        items = [x for x in lst if x["cat"] in pcats]
        cmd, pkgs = TL.bulk_cmd(items)
        pages.append({
            "key": key,
            "title": title,
            "total": len(items),
            "have": sum(1 for x in items if x["installed"]),
            "cats": list(pcats),
            "bulk": cmd,
            "pkgable": pkgs,
        })
    return {"tools": lst, "summary": summary, "cats": cats, "pages": pages}


# ============================================================
#  模型测试：内置推理算力基准 + 本地大模型运行时
# ============================================================
def api_modelbench():
    """给前端一次拿全：内置基准口径 + LLM 运行时探测结果 + hf-mirror 模型下载清单。"""
    return {
        "info": MB.info(),
        "parts": [{"key": "single", "name": "单核推理"},
                  {"key": "multi", "name": "多核推理"}],
        "runtimes": MB.detect_llm(),
        "downloads": MB.downloads(),
        "hf_cli": MB.HF_CLI,
        "hf_mirror": MB.HF_MIRROR,
        "model_dir": MB.MODEL_DIR,
        "stress": {"workers": min(32, os.cpu_count() or 1),
                   "max_seconds": 600},
    }


# ============================================================
#  外部工具：真装、真跑
# ============================================================
def _is_root():
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def _tool_root(name):
    """这个工具是不是本身要 root（看清单里的静态标记，不用重新 detect）。"""
    for t in TL.TOOLS:
        if t.get("name") == name:
            return bool(t.get("root"))
    return False


def _elevate(password=None):
    """要 root 时用谁提权，返回 (前缀 argv, 方式)。

    已经是 root 就不提；普通用户下先试 sudo -n（配了 NOPASSWD 就秒过，不会卡），
    再用手输的密码走 sudo -S（页面里弹一次输入框，最可靠），最后才退 pkexec。
    """
    pre, feed, how = PRIV.elevation(password)
    if pre is None:
        return None, ""
    if feed:
        return pre, "sudo-pw"
    return pre, ("sudo" if how == "sudo -n" else how)


def _run_stream(argv, job, cwd=None, limit=0, auth_timeout=0, password=None,
                stdout_only=False, tool_name="", drop_noise=False):
    """把子进程输出逐行灌进 job.log，返回退出码。

    limit 是整条命令的硬超时；auth_timeout 专门盯「等系统授权框」这一段：
    pkexec 弹了框但没人输密码时会一直挂着，界面上看着就像卡死。超过
    auth_timeout 且子进程一行都没吐出来，就主动终止并让调用方报错。

    stdout_only：只收标准输出、把标准错误丢掉。CPU-X / hardinfo 这类「报告
    型」工具用它 —— 数据报告在 stdout（干净），而 GLFW/Vulkan 报错、扫描
    进度条和 warning 全在 stderr，合并进来就是一屏乱码盖住真正的报告。
    """
    env = dict(os.environ)
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env.setdefault("LC_ALL", "C.UTF-8")
    env["LANG"] = env.get("LANG") or "C.UTF-8"
    job.out("$ " + " ".join(argv))
    baseline = job.log_n
    stdin_mode = subprocess.PIPE if password else subprocess.DEVNULL
    err = subprocess.DEVNULL if stdout_only else subprocess.STDOUT
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=err,
                             stdin=stdin_mode, bufsize=1, cwd=cwd, env=env,
                             universal_newlines=True, errors="replace")
    except FileNotFoundError:
        raise RuntimeError("找不到可执行文件：%s" % argv[0])
    except PermissionError:
        raise RuntimeError("没有执行权限：%s" % argv[0])
    job._proc = p
    if password:
        # sudo -S 从 stdin 读密码：喂完这一行立刻关掉 stdin。
        # 不关的话 apt 调 dpkg-preconfigure 时 stdin 是个空管道，会报
        # "unable to re-open stdin" 然后以 100 退出。
        try:
            p.stdin.write(str(password).strip() + "\n")
            p.stdin.flush()
            p.stdin.close()
        except Exception:
            pass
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
            if drop_noise and TL.should_drop_output(tool_name, line):
                continue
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


# 提权失败时子进程只吐一行 pkexec/sudo 自己的话，退出码是 127/1/126 看不出原因：
# 界面会显示成「编译失败」或者「包管理器退出码」，「需要 CUDA」之类的话全是误导。
_AUTH_FAIL_PAT = (
    ("pkexec must be setuid", "提权失败：这台机器上的 pkexec 不是 setuid root"
                              "（容器 / WSL 里常见），系统授权框根本弹不出来"),
    ("not authorized", "提权被拒绝：授权框里点了取消，或密码不对"),
    ("incorrect password", "sudo 密码不对"),
    ("a password is required", "sudo 要密码，但没拿到"),
    ("no askpass program", "没有可用的图形口令输入程序"),
    ("not in the sudoers", "当前用户不在 sudoers 里，没法提权"),
    ("no new privileges", "sudo 在这个环境里被禁了（no new privileges），"
                          "容器里常见；得在宿主机上装，或用 root 启动 hwbox"),
)


def _auth_fail_reason(job):
    """从最近几十行输出里认出「提权那一步就失败了」。"""
    text = "\n".join(job.log[-40:]).lower()
    for pat, msg in _AUTH_FAIL_PAT:
        if pat in text:
            return msg
    return ""


def job_tool_install(names=None, password=None):
    """names 为空表示「这一系源里能装的全部」。password 走 sudo -S。"""
    def fn(job):
        pm = TL.pkg_manager()
        lst, summary = TL.detect()
        base = TL.INSTALL_ARGV.get("dnf" if pm == "yum" else pm)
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

        pre, how = _elevate(password)
        if pre is None:
            raise RuntimeError("装包要 root：%s。%s"
                               % (PRIV.why_no_elevation(), PRIV.elevate_hint()))
        if how == "pkexec":
            job.auth_required = True
            job.out("[等待授权] 屏幕中央会弹出系统授权框，请输入你的登录密码。")
            job.out("[提示] 这是系统的弹窗，hwbox 窗口此时不会动；90 秒不确认会自动取消。")
            job.out("[提示] 不想输密码：点「停止」，改用 sudo hwbox --gui 启动。")
        elif how == "sudo":
            job.out("[提示] 用 sudo -n 直接提权（已配 NOPASSWD）")
        elif how == "sudo-pw":
            job.out("[授权] 用页面里输入的密码提权（auth_timeout 内有效）")
        argv = pre + base + want
        job.set(0.08, "安装 %d 个包…" % len(want))
        code = _run_stream(argv, job, limit=900, auth_timeout=90,
                           password=password if how == "sudo-pw" else None)
        if getattr(job, "_auth_timed_out", False):
            raise RuntimeError("等了 90 秒没拿到系统授权（授权框没弹或没人确认）；"
                               "请改用 sudo hwbox --gui 启动后重试")
        if job.cancelled():
            return {"cancelled": True}
        if code != 0:
            why = _auth_fail_reason(job)
            if why:
                raise RuntimeError("%s。改用 sudo hwbox 启动，"
                                   "或在页面里输一次 sudo 密码再试" % why)
            raise RuntimeError("包管理器退出码 %d（常见原因：源没更新、dpkg 被锁、"
                               "授权框被取消、或某个包名在这个发行版里不存在）" % code)
        job.set(1, "装完了")
        after, summ2 = TL.detect()
        return {"code": 0, "how": how, "have": summ2["have"], "total": summ2["total"],
                "installed": [x["name"] for x in after if x["installed"]]}
    return JOBS.start("tool-install", "安装外部工具", fn)


def job_tool_install_recipe(name, password=None):
    """走安装配方：源码类拉取→编译→装到 /usr/local/bin；DCGM / 驱动 / CUDA 走 apt 配官方源。
    命令全来自 tools.RECIPES 的静态白名单，不拼用户输入。
    """
    def fn(job):
        r = TL.recipe_for(name)
        if not r:
            raise RuntimeError("没有 %s 的源码安装配方" % name)
        missing = TL.recipe_need_missing(name)
        if missing:
            raise RuntimeError("缺前置工具：%s。先装它们再试%s"
                               % ("、".join(missing),
                                  ("（" + r["note"] + "）") if r.get("note") else ""))
        pre, how = _elevate(password)
        if pre is None:
            raise RuntimeError("安装 %s 需要 root：%s。%s"
                               % (name, PRIV.why_no_elevation(), PRIV.elevate_hint()))
        if how == "sudo-pw":
            job.out("[授权] 用页面里输入的密码提权")
        elif how == "pkexec":
            job.auth_required = True
            job.out("[等待授权] 屏幕中央会弹出系统授权框，请输入登录密码。")

        work = tempfile.mkdtemp(prefix="hwbox-src-")
        job.out("[安装] 工作目录 %s" % work)
        # 没进白名单的额外静态命令都不加；step 里 cd 都是相对这个目录
        step_lines = ["set -e", "cd " + work] + list(r["steps"])
        script = "\n".join(step_lines) + "\n"
        sh = os.path.join(work, ".hwbox-build.sh")
        with open(sh, "w") as f:
            f.write(script)
        try:
            job.set(0.1, "编译安装 %s…" % name)
            # 用 bash 跑脚本；密码喂给 sudo -S 后即关 stdin（同 apt 安装）
            code = _run_stream(pre + ["bash", sh], job, cwd=work, limit=900,
                               auth_timeout=90,
                               password=password if how == "sudo-pw" else None)
            if getattr(job, "_auth_timed_out", False):
                raise RuntimeError("等了 90 秒没拿到系统授权；请确认授权框，"
                                   "或改用 sudo hwbox --gui 启动后重试")
            if job.cancelled():
                return {"cancelled": True}
            if code != 0:
                why = _auth_fail_reason(job)
                if why:
                    raise RuntimeError("%s。改用 sudo hwbox 启动，"
                                       "或在页面里输一次 sudo 密码再试" % why)
                raise RuntimeError("安装失败，退出码 %d。%s"
                                   % (code, r.get("note") or "看上面的输出找原因"))
            # 校验产物确实装上了
            missing_bin = [b for b in r["bins"] if not shutil.which(b)
                           and not os.path.exists("/usr/local/bin/" + b)]
            if missing_bin:
                raise RuntimeError("命令跑完了，但没找到装好的程序：%s" % "、".join(missing_bin))
            TL._PKGSET = None  # 让下一次 detect 重新扫，认出新装的程序
            TL._probe_cache.pop(name, None)  # 驱动装完要重新探活，别吃旧结果
            if r.get("reboot"):
                job.out("[重要] 驱动已装到系统，但要重启后才会真正生效；"
                        "重启前 nvidia-smi / 烤机可能依旧不可用。")
            job.set(1, "%s 已装好" % name)
            return {"code": 0, "how": how, "installed": r["bins"],
                    "reboot": bool(r.get("reboot"))}
        finally:
            try:
                shutil.rmtree(work, ignore_errors=True)
            except Exception:
                pass

    return JOBS.start("tool-install", "一键安装 %s" % name, fn)


def job_tool_run(name, password=None):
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
        # 要显卡的工具先探一下：驱动不通就跑，等于让人干等半分钟换一屏 CUDA 报错
        need = TL.needs_ready(name)
        if need and TL.ready_ok(need) is False:
            raise RuntimeError("%s 现在跑不了：「%s」没就绪（nvidia-smi 连不上显卡）。"
                               "先把驱动装好（网页版是「GPU 一键就绪」第①步），"
                               "或确认 /dev/nvidia* 在" % (name, need))
        how = ""
        if t.get("root"):
            pre, how = _elevate(password)
            if pre is None:
                raise RuntimeError("这个工具要 root：%s。%s"
                                   % (PRIV.why_no_elevation(), PRIV.elevate_hint()))
            if how == "pkexec":
                job.auth_required = True
                job.out("[等待授权] 屏幕中央会弹出系统授权框，请输入你的登录密码。")
                job.out("[提示] 没看到弹窗或不想输密码：点「停止」，改用 sudo hwbox --gui 启动。")
            elif how == "sudo-pw":
                job.out("[授权] 用页面里输入的密码提权")
            argv = pre + argv
        job.set(0.02, "运行 %s（上限 %d 秒）" % (name, sec))
        # 报告型工具（CPU-X --dump / hardinfo -r）只收 stdout：它们的 stderr
        # 是 GLFW/Vulkan 报错和扫描进度，混进来会盖住真正的报告
        report_like = name in ("CPU-X", "hardinfo", "hardinfo2")
        code = _run_stream(argv, job, limit=sec, auth_timeout=min(90, sec),
                           password=password if how == "sudo-pw" else None,
                           stdout_only=report_like, tool_name=name,
                           drop_noise=report_like)
        if getattr(job, "_auth_timed_out", False):
            raise RuntimeError("等了 %d 秒没拿到系统授权；请确认屏幕中央的授权框，"
                               "或改用 sudo hwbox --gui 启动后重试" % min(90, sec))
        if job.cancelled():
            return {"cancelled": True, "code": code}
        # 退出码非 0 且报错是认识的那种（比如没显卡），翻成人话直接报失败；
        # 界面写「完成·退出码 19」会让人以为烤过了
        if code != 0:
            reason = TL.run_fail_reason(name, "\n".join(job.log[-40:]))
            if reason:
                raise RuntimeError("退出码 %d：%s" % (code, reason))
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
        # 根分区普通用户不可写：在家目录等同一文件系统里找可写目录，
        # 都没有才报错——不能一上来就「需要 root」把普通用户挡在门外。
        work, mount = DK.writable_dir(node)
        if not work:
            raise RuntimeError(
                "%s 挂载在 %s，当前用户不可写。换一块可写分区测速，"
                "或用 sudo hwbox 启动" % (node, mount or "?"))
        job.set(0, "顺序写入 %d MB…" % size_mb)
        seq = B.disk_seq(work, size_mb=size_mb, cancel=job.cancelled,
                         on_progress=lambda what, p: job.set(p * 0.7, "%s中…" % what))
        if job.cancelled():
            return {"cancelled": True}
        job.set(0.72, "4K 随机…")
        rnd = B.disk_rand(work, size_mb=min(64, size_mb), cancel=job.cancelled)
        job.set(1.0, "完成")
        return {"node": node, "mount": mount, "dir": work, "seq": seq, "rand": rnd,
                "score": B.score_disk(seq.get("write"), seq.get("read"))}
    return JOBS.start("speed", "磁盘测速", fn)


def job_mem(seconds=1.0):
    """只测内存带宽，供内存页单独调用。"""
    def fn(job):
        job.set(0.15, "整块拷贝…")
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
        seq = B.disk_seq(mount, size_mb=128, cancel=job.cancelled)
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
    """跑分选一个可写目录：优先第一块盘上、同一文件系统里的可写目录。"""
    for d in DK.list_disks():
        work, _ = DK.writable_dir(d["node"])
        if work:
            return work
    for cand in ("/var/tmp", "/tmp", os.path.expanduser("~")):
        if os.path.isdir(cand) and os.access(cand, os.W_OK):
            return cand
    return "/tmp"


def job_modelbench(seconds=1.0):
    """内置推理算力基准：单核 + 多核，归一化打分。"""
    def fn(job):
        job.set(0.05, "单核推理吞吐…")
        sps, lat = MB.bench_single(max(0.4, seconds * 0.6), cancel=job.cancelled)
        if job.cancelled():
            return {"cancelled": True}
        job.set(0.45, "多核推理吞吐…")
        multi, minfo = MB.bench_multi(seconds, cancel=job.cancelled)
        job.set(1.0, "完成")
        sc = MB.score(sps, multi)
        grade, desc, lvl = MB.grade(sc["model"])
        macs = MB._macs()
        return {
            "raw": {"single": round(sps, 1), "multi": round(multi, 1),
                    "latency_ms": round(lat, 2),
                    "gflops_single": round(sps * macs * 2 / 1e9, 3),
                    "gflops_multi": round(multi * macs * 2 / 1e9, 3),
                    "mode": minfo.get("mode", ""), "cores": MB.info()["cores"]},
            "parts": [{"name": "单核推理", "score": sc["single"]},
                      {"name": "多核推理", "score": sc["multi"]}],
            "total": sc["model"], "grade": grade, "desc": desc, "level": lvl,
        }
    return JOBS.start("modelbench", "模型算力基准", fn)


def job_modelstress(seconds=30):
    """模型压力测试：多进程持续满载推理，逐秒采样吞吐 / 温度 / 占用。"""
    def fn(job):
        job.set(0.01, "准备启动推理进程…")

        def on_update(res):
            live = res.get("live") or {}
            el = live.get("elapsed") or 0.0
            job.result = res
            temp = live.get("temp")
            job.set(min(0.99, el / max(1, int(seconds))),
                    "满载 %d 秒 / 共 %d 秒 · %.0f 样本/s · 温度 %s" % (
                        int(el), int(seconds), live.get("sps") or 0.0,
                        ("%.0f°C" % temp) if temp else "—"))

        res = MB.stress(seconds=seconds, cancel=job.cancelled,
                        on_update=on_update)
        job.set(1.0, "完成")
        return res
    return JOBS.start("modelstress", "模型压力测试", fn)


def job_llm_speed(runtime, model=None):
    """实测本地大模型 token/s；runtime 是 llama.cpp / vllm。"""
    def fn(job):
        job.set(0.05, "准备测速 %s…" % runtime)
        res = MB.llm_speed(runtime, model=model, cancel=job.cancelled,
                           on_progress=lambda m: job.set(0.3, m))
        job.set(1.0, "完成")
        if res.get("error"):
            raise RuntimeError(res["error"])
        return res
    return JOBS.start("llm-speed", "大模型测速 · %s" % runtime, fn)


def job_hf_download(body):
    """一键下载模型：从 hf-mirror 流式下到 ~/models/<owner>__<仓库名>/，带进度与速度。"""
    repo = MB.check_repo(body.get("repo") or "")
    files = body.get("files")
    if files is not None:
        if not isinstance(files, list) or not all(
                isinstance(x, str) and x.strip() for x in files):
            raise ValueError("files 必须是非空文件名列表")
        if not files:
            raise ValueError("files 不能为空列表；要下整个仓库请不传 files")
    title = "模型下载 · %s" % repo.split("/", 1)[-1]

    def _mb(n):
        n = float(n or 0)
        if n >= 1073741824:
            return "%.2f GB" % (n / 1073741824.0)
        if n >= 1048576:
            return "%.1f MB" % (n / 1048576.0)
        return "%.1f KB" % (n / 1024.0)

    def fn(job):
        job.set(0.0, "连接 hf-mirror 读取文件列表…")

        def on_prog(p):
            total = p.get("total") or 0
            done = p.get("done") or 0
            spd = p.get("speed") or 0
            pct = (float(done) / total) if total else 0.0
            job.set(min(0.999, pct),
                    "下载 %s（%d/%d）· %s / %s · %s" % (
                        p.get("file") or "", p.get("index") or 0,
                        p.get("count") or 0, _mb(done), _mb(total),
                        ("%s/s" % _mb(spd)) if spd else "—"))

        res = MB.download(repo, files=files, cancel=job.cancelled,
                          on_progress=on_prog)
        if job.cancelled() or (isinstance(res, dict) and res.get("cancelled")):
            job.set(job.progress, "已停止（已下部分保留 .part，下次点下载可续传）")
            return res
        avg = res.get("avg_mb_s") or 0
        job.set(1.0, "完成：%s · %d 个文件 · %s · 平均 %s MB/s" % (
            res.get("path") or "", res.get("count") or 0,
            _mb(res.get("bytes")), ("%.2f" % avg) if avg else "—"))
        return res

    return JOBS.start("download", title, fn)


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


def job_gpustress(body):
    """用内嵌 Linux 版 gpustress 跑一次 GPU 烤机，日志走 job.out，结果从 --json 读回。"""
    opts = GP.parse_opts(body)          # 非法参数在这里就抛 ValueError，由路由返回 400
    title = "gpustress · %s · %d 秒" % (GP.mode_name(opts["mode"]), opts["seconds"])

    def fn(job):
        binp = GP.bin_path()
        if not binp:
            raise RuntimeError("缺少内置 gpustress 二进制；请重新打包或执行 "
                               "gpustress-linux/build.sh")
        ready, why = GP.driver_ready()
        if not ready:
            raise RuntimeError(why)
        work = tempfile.mkdtemp(prefix="hwbox-gpustress-")
        jpath = os.path.join(work, "result.json")
        argv = GP.build_argv(opts, jpath)
        job.set(0.02, "启动 gpustress：%s，%d 秒" % (GP.mode_name(opts["mode"]), opts["seconds"]))
        try:
            # 多给 180 秒余量：显存分配 / 初始化 / 收尾写 JSON 都要时间
            code = _run_stream(argv, job, limit=opts["seconds"] + 180)
            if job.cancelled():
                return {"cancelled": True, "mode": opts["mode"],
                        "seconds": opts["seconds"]}
            res = GP.read_result(jpath)
            if not res:
                reason = GP.fail_reason("\n".join(job.log[-40:]))
                if code != 0:
                    raise RuntimeError(reason or (
                        "gpustress 退出码 %d（%s）" % (code, GP.mode_name(opts["mode"]))))
                raise RuntimeError("gpustress 结束但没有产出结果 JSON（退出码 0）")
            gpus = res.get("gpus") or []
            failed = [g for g in gpus if str(g.get("verdict") or "").upper() != "PASS"]
            job.set(1.0, "完成：%s" % ("全部 PASS" if code == 0 and not failed
                                       else "有 FAIL / 异常（退出码 %d）" % code))
            return {
                "code": code,
                "mode": opts["mode"],
                "mode_name": GP.mode_name(opts["mode"]),
                "seconds": opts["seconds"],
                "options": dict({k: v for k, v in opts.items() if k != "loads"},
                                loads=opts["loads"]),
                "elapsed": round(time.time() - job.started, 1),
                "gpus": gpus,
                "ok": code == 0 and not failed,
            }
        finally:
            try:
                shutil.rmtree(work, ignore_errors=True)
            except Exception:
                pass

    return JOBS.start("gpustress", title, fn)


def job_nic(body):
    """内置网卡吞吐客户端：向对端 hwbox --bw-server 持续发送数据。"""
    body = body if isinstance(body, dict) else {}
    host = str(body.get("host") or "").strip()
    if not host:
        raise ValueError("缺少对端地址（填运行 hwbox --bw-server 的机器 IP 或主机名）")
    if ":" in host or not re.match(r"^[A-Za-z0-9._-]{1,253}$", host):
        raise ValueError("对端地址不合法（只填 IPv4 / 主机名，端口单独填）")
    try:
        port = int(body.get("port") or NB.DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("端口必须是整数")
    if not (1 <= port <= 65535):
        raise ValueError("端口必须在 1~65535")
    try:
        seconds = float(body.get("seconds") or 5)
    except (TypeError, ValueError):
        raise ValueError("时长必须是数字")
    if seconds < 1 or seconds > 120:
        raise ValueError("时长需在 1~120 秒之间")
    iface = str(body.get("iface") or "").strip()
    if iface and not re.match(r"^[A-Za-z0-9_.:@-]{1,32}$", iface):
        raise ValueError("网卡名不合法")

    def fn(job):
        res = NB.run_client(host, port=port, seconds=seconds, iface=iface,
                            on_progress=lambda m: job.set(job.progress, m),
                            cancel=job.cancelled)
        if res.get("cancelled"):
            return {"cancelled": True}
        if res.get("error"):
            msg = res["error"]
            if res.get("partial") and res.get("bytes"):
                msg += "（中断前已发送 %.1f MB / %.2f Gbps）" % (
                    res["bytes"] / 1048576.0, res.get("gbps") or 0)
            raise RuntimeError(msg)
        job.set(1.0, "完成：%.2f Gbps（%.0f MB/s）" % (res["gbps"], res["mb_s"]))
        return res

    return JOBS.start("nic", "网卡测速 → %s:%d" % (host, port), fn)


def job_acceptance(body):
    """一键验收：CPU / 内存 / 硬盘 / GPU / PCIe / DCGM / 网卡，并生成验收报告。"""
    opts = ACCEPT.normalize_opts(body)

    def fn(job):
        return ACCEPT.run_acceptance(job, opts)

    return JOBS.start("acceptance", "一键验收", fn)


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
        if not (full == WEB_DIR or full.startswith(WEB_DIR + os.sep)) \
                or not os.path.isfile(full):
            self._send(404, "404 %s" % rel, "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",
                                                  "image/svg+xml"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            body = f.read()
        self._send(200, body, ctype)

    # ---------- 访问口令（只有在显式给了 --token / 远程监听自动生成时才生效） ----------
    def _need_token(self):
        return bool(_token)

    def _auth(self, q):
        """返回 ok / set（用 ?t= 换 cookie）/ deny。没设口令就直接放行。"""
        if not self._need_token():
            return "ok"
        got = q.get("t") or ""
        if got and secrets.compare_digest(got, _token):
            return "set"
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "hwbox_token" and secrets.compare_digest(v, _token):
                return "ok"
        return "deny"

    # ---------- 跨站 / DNS 重绑定防护 ----------
    @staticmethod
    def _host_only(hostport):
        hp = (hostport or "").strip().lower()
        if not hp:
            return ""
        if hp.startswith("["):
            end = hp.find("]")
            return hp[:end + 1] if end >= 0 else hp
        if hp.count(":") == 1:
            return hp.rsplit(":", 1)[0]
        return hp

    @staticmethod
    def _is_ip_literal(host):
        try:
            ipaddress.ip_address(host.strip("[]"))
            return True
        except ValueError:
            return False

    def _client_local(self):
        addr = (self.client_address or ("",))[0]
        try:
            return ipaddress.ip_address(addr.split("%", 1)[0]).is_loopback
        except ValueError:
            return addr in ("localhost", "")

    def _client(self):
        return (self.client_address or ("",))[0]

    def _audit(self, action, detail="", ok=True):
        try:
            ST.audit(action, detail, self._client(), ok)
        except Exception:
            pass

    def _host_ok(self):
        host = self._host_only(self.headers.get("Host"))
        if not host:
            return True
        if self._is_ip_literal(host):
            return True
        local = {"localhost", "127.0.0.1", "::1", "[::1]"}
        h = socket.gethostname().lower()
        if h:
            local.add(h)
            local.add(h.split(".", 1)[0])
        if host in local or host.endswith(".local"):
            return True
        cfg = (_host or "").lower()
        return bool(cfg and cfg not in ("0.0.0.0", "::", "") and host == cfg)

    def _same_origin(self, origin):
        try:
            p = urlparse(origin)
        except Exception:
            return False
        if p.scheme not in ("http", "https"):
            return False
        return p.netloc.lower() == (self.headers.get("Host") or "").strip().lower()

    def _cross_site(self):
        sec = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec in ("cross-site", "same-site"):
            return True
        origin = (self.headers.get("Origin") or "").strip()
        if origin and origin != "null" and not self._same_origin(origin):
            return True
        ref = (self.headers.get("Referer") or "").strip()
        if ref and not self._same_origin(ref):
            return True
        return False

    def _reject_cross(self):
        return self._json({"error": "拒绝跨站请求：请直接在本机页面内操作"}, 403)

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
        if path.startswith("/api/"):
            if not self._host_ok():
                return self._json({"error": "拒绝访问：Host 不合法"}, 403)
            if self._cross_site():
                return self._reject_cross()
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
            if path == "/api/cpu/live":
                return self._json(api_cpu_live())
            if path == "/api/memory":
                return self._json(api_memory())
            if path == "/api/disks":
                return self._json(api_disks(q.get("fresh") == "1"))
            if path == "/api/disk/smart":
                return self._json(api_smart(q.get("node", ""),
                                            fresh=q.get("fresh") == "1"))
            if path == "/api/sensors":
                return self._json(api_sensors())
            if path == "/api/alarm":
                return self._json(api_alarm())
            if path == "/api/gpu":
                return self._json(api_gpu())
            if path == "/api/gpustress":
                return self._json(api_gpustress())
            if path == "/api/net":
                return self._json(api_net())
            if path == "/api/pcie":
                return self._json(api_pcie())
            if path == "/api/dcgm":
                return self._json(api_dcgm())
            if path == "/api/alerts":
                return self._json(api_alerts(
                    self._client_local(), light=q.get("light") in ("1", "yes")))
            if path == "/api/acceptance":
                return self._json(api_acceptance())
            if path == "/api/tools":
                return self._json(api_tools())
            if path == "/api/modelbench":
                return self._json(api_modelbench())
            if path == "/api/hf/search":
                try:
                    try:
                        lim = int(q.get("limit") or 24)
                    except (TypeError, ValueError):
                        raise ValueError("limit 必须是整数")
                    return self._json(MB.hf_search(
                        q.get("q", ""), lim, cursor=q.get("cursor", "")))
                except ValueError as e:
                    return self._err(str(e), 400)
                except RuntimeError as e:
                    return self._err(str(e), 502)
            if path == "/api/hf/files":
                try:
                    return self._json(MB.hf_files(q.get("repo", "")))
                except ValueError as e:
                    return self._err(str(e), 400)
                except RuntimeError as e:
                    return self._err(str(e), 502)
            if path == "/api/live":
                return self._json(api_live())
            if path == "/api/priv":
                return self._json(api_priv())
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
            return self._err("未知接口 %s" % path, 404)
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": "%s: %s" % (type(e).__name__, e)}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        _touch()
        if not self._host_ok():
            return self._json({"error": "拒绝访问：Host 不合法"}, 403)
        if self._cross_site():
            return self._reject_cross()
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self._err("Content-Type 必须是 application/json", 415)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._err("Content-Length 不合法", 400)
        if n < 0 or n > 1024 * 1024:
            return self._err("请求体过大或长度不合法", 413)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return self._err("请求体必须是 JSON 对象", 400)

        qa = {k: v[0] for k, v in parse_qs(u.query).items()}
        if self._auth(qa) not in ("ok", "set"):
            return self._err("需要访问口令", 401)
        if body.get("password") and not self._client_local():
            return self._err("局域网远程访问禁用密码授权：请在主机终端运行 "
                             "hwbox --authorize，或以 root 启动 hwbox", 403)

        try:
            local = self._client_local()
            # 可选「远程只读」模式：默认关闭（持口令者按可信任管理员对待）；
            # 开启后局域网客户端只能看，不能启动/取消任务、装/跑工具、授权或改配置。
            if not local and _remote_readonly_enabled() and (
                    u.path.startswith(("/api/job/", "/api/tools/", "/api/alerts/",
                                       "/api/priv/"))
                    or u.path == "/api/shutdown"):
                self._audit("remote.readonly", u.path, ok=False)
                return self._err("已开启远程只读模式：局域网客户端不能启动/取消任务、"
                                 "确认告警或修改配置", 403)
            if u.path == "/api/job/speed":
                node = body.get("node") or ""
                if not node:
                    return self._err("缺少设备名")
                size = int(body.get("size_mb") or 200)
                job = job_speed(node, size)
                self._audit("job.speed", "%s %dMB" % (node, size))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/bench":
                job = job_bench(float(body.get("seconds") or 1.0))
                self._audit("job.bench", "%.1fs" % float(body.get("seconds") or 1.0))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/mem":
                job = job_mem(float(body.get("seconds") or 1.0))
                self._audit("job.mem", "%.1fs" % float(body.get("seconds") or 1.0))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/modelbench":
                job = job_modelbench(float(body.get("seconds") or 1.0))
                self._audit("job.modelbench", "%.1fs" % float(body.get("seconds") or 1.0))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/modelstress":
                job = job_modelstress(int(body.get("seconds") or 30))
                self._audit("job.modelstress", "%ss" % int(body.get("seconds") or 30))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/llm":
                rt = (body.get("runtime") or "").strip()
                if not rt:
                    return self._err("缺少运行时名")
                job = job_llm_speed(rt, model=(body.get("model") or None))
                self._audit("job.llm", rt)
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/download":
                try:
                    job = job_hf_download(body)
                except ValueError as e:
                    return self._err(str(e), 400)
                self._audit("job.download", str(body.get("repo") or ""))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/stress":
                job = job_stress(int(body.get("seconds") or 30))
                self._audit("job.stress", "%ss" % int(body.get("seconds") or 30))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/gpustress":
                try:
                    job = job_gpustress(body)
                except ValueError as e:
                    return self._err(str(e), 400)
                self._audit("job.gpustress", "mode=%s %ss" % (
                    body.get("mode") or "bench", body.get("seconds") or ""))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/nic":
                try:
                    job = job_nic(body)
                except ValueError as e:
                    self._audit("job.nic", str(e), ok=False)
                    return self._err(str(e), 400)
                self._audit("job.nic", "→ %s:%s" % (
                    body.get("host") or "", body.get("port") or NB.DEFAULT_PORT))
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/acceptance":
                try:
                    job = job_acceptance(body)
                except ValueError as e:
                    self._audit("job.acceptance", str(e), ok=False)
                    return self._err(str(e), 400)
                self._audit("job.acceptance", "一键验收")
                return self._json({"job": job.snapshot()})
            if u.path == "/api/tools/install":
                pw, guard = self._want_password(body)
                if guard:
                    return self._json(guard)
                names = body.get("names") or None
                self._audit("tools.install", ",".join(names) if names else "auto")
                # 单个工具且带安装配方（含 DCGM：需要先配 NVIDIA 官方源）：
                # 一律走配方，不能按默认源里的同名包去 apt install
                if names and len(names) == 1 and TL.recipe_for(names[0]):
                    job = job_tool_install_recipe(names[0], pw)
                else:
                    job = job_tool_install(names, pw)
                return self._json({"job": job.snapshot()})
            if u.path == "/api/tools/run":
                name = (body.get("name") or "").strip()
                if not name:
                    return self._err("缺少工具名")
                pw, guard = self._want_password(body, _tool_root(name))
                if guard:
                    return self._json(guard)
                job = job_tool_run(name, pw)
                self._audit("tools.run", name)
                return self._json({"job": job.snapshot()})
            if u.path == "/api/job/cancel":
                jid = body.get("id") or ""
                ok = JOBS.cancel(jid)
                if ok:
                    self._audit("job.cancel", jid)
                return self._json({"ok": ok})
            if u.path == "/api/alerts/config":
                if not local:
                    self._audit("alerts.config", "远程修改被拒绝", ok=False)
                    return self._err("局域网远程访问禁止修改告警配置：请在主机本机页面操作", 403)
                try:
                    cfg = AL.save_config(body)
                except ValueError as e:
                    self._audit("alerts.config", str(e), ok=False)
                    return self._err(str(e), 400)
                self._audit("alerts.config", "enabled=%s webhook=%s" % (
                    cfg.get("enabled"), "on" if cfg.get("webhook") else "off"))
                try:
                    # 改完阈值立刻同步一次状态；新触发的告警要照常发 webhook，
                    # 否则这次状态变化被提前消化掉，后台轮询再也不会通知。
                    AL.poll(notify=True)
                except Exception:
                    traceback.print_exc()
                return self._json({"ok": True, "config": cfg,
                                   "active": AL.cached_current(cfg)})
            if u.path == "/api/alerts/test-webhook":
                if not local:
                    return self._err("局域网远程访问禁止测试 webhook：请在主机本机页面操作", 403)
                try:
                    r = AL.test_webhook(body.get("webhook"))
                except ValueError as e:
                    return self._err(str(e), 400)
                self._audit("alerts.test_webhook", r.get("message") or "",
                            ok=bool(r.get("ok")))
                return self._json(r)
            if u.path == "/api/alerts/ack":
                if not local:
                    self._audit("alerts.ack", "远程确认被拒绝", ok=False)
                    return self._err("局域网远程访问禁止确认告警：请在主机本机页面操作", 403)
                try:
                    AL.acknowledge(body.get("id"), bool(body.get("acked", True)))
                except ValueError as e:
                    return self._err(str(e), 400)
                self._audit("alerts.ack", str(body.get("id") or ""))
                return self._json({"ok": True, "active": AL.cached_current()})
            if u.path == "/api/priv/auth":
                r = api_priv_auth(body)
                ok = not r.get("error")
                self._audit("priv.auth", "成功" if ok else str(r.get("error"))[:120], ok=ok)
                return self._json(r, 400 if r.get("error") else 200)
            if u.path == "/api/shutdown":
                if not local:
                    self._audit("server.shutdown", "远程关闭被拒绝", ok=False)
                    return self._err("局域网远程访问禁止关闭服务：请在主机终端停止 hwbox", 403)
                self._audit("server.shutdown", "")
                self._json({"ok": True})
                threading.Thread(target=_shutdown, daemon=True).start()
                return
            return self._err("未知接口 %s" % u.path, 404)
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": "%s: %s" % (type(e).__name__, e)}, 500)

    def _want_password(self, body, need_root=True):
        """普通用户 + 没配 NOPASSWD：返回 (密码, None) 或 (None, 提示前端弹输入框)。

        need_root=False（普通工具）直接放行，别为了跑个只读命令也弹密码框。
        局域网远程访问一律不接收 sudo 密码（HTTP 明文），只能走 pkexec / root / 本机授权。
        """
        if not need_root:
            return None, None
        pw = body.get("password")
        if pw is not None and not isinstance(pw, str):
            return None, {"error": "password 必须是字符串"}
        pw = (pw or "").rstrip("\n")
        if pw:
            if not self._client_local():
                return None, {"error": "局域网远程访问禁用密码授权：请在主机终端运行 "
                                       "hwbox --authorize，或以 root 启动 hwbox"}
            return pw, None
        if PRIV.password_needed(force=True):
            if not self._client_local():
                return None, {"error": "局域网远程访问不支持输入 sudo 密码；请在主机终"
                                       "端运行 hwbox --authorize，或以 root 启动 hwbox"}
            # 只有 sudo、没有免密：让页面弹一次密码框，比 pkexec 在 SSH / 无 polkit 时可靠
            return None, {"need_password": True,
                          "why": "装包和部分工具需要 root：输入一次 sudo 密码，"
                                 "本次打开页面内有效，不保存。",
                          "pkexec": PRIV.pkexec_ok()}
        return None, None

    def log_message(self, fmt, *args):
        pass          # 静音：本地工具不需要访问日志


def _touch():
    global _last_seen
    _last_seen = time.time()


_last_seen = 0.0
_httpd = None
_host = "0.0.0.0"       # 监听地址
_token = ""             # 空 = 不设口令；给了才校验
_remote_readonly = False


def _remote_readonly_enabled():
    if _remote_readonly:
        return True
    return os.environ.get("HWBOX_REMOTE_READONLY", "").strip().lower() in (
        "1", "true", "yes", "on")


def _shutdown():
    time.sleep(0.2)
    try:
        AL.stop_background()
    except Exception:
        pass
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


def serve(port=0, open_ui=True, host="0.0.0.0", token="", watchdog=None,
          remote_readonly=False):
    """启动服务。返回 (httpd, url)。

    只监听回环地址时不强制口令；监听 0.0.0.0 / 局域网地址而没给 token 时
    自动生成一次性口令。watchdog 为 None 时跟随 open_ui：窗口模式（页面每
    15 秒 ping 一次）关掉窗口两分钟就自行退出，好把端口让出来；--serve 常驻
    模式不该这样，传 False。remote_readonly=True 时局域网客户端只读。
    """
    global _httpd, _host, _token, _remote_readonly
    _remote_readonly = bool(remote_readonly)
    p = find_port(port, host)
    _host = host
    if host not in ("127.0.0.1", "localhost", "::1", "") and not token:
        token = secrets.token_urlsafe(9)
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
    try:
        AL.start_background()
    except Exception:
        traceback.print_exc()

    if open_ui:
        from . import desktop
        threading.Thread(target=desktop.open_window, args=(url,), daemon=True).start()
    return httpd, url
