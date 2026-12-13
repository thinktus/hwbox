"""hwbox 主程序：导航、按键、页面调度。"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import bench as B
from . import collect as COL
from . import disk as DK
from . import pages as P
from . import priv as PRIV
from . import tools as TL
from . import util as U
from . import ui as UI
from .ui import C as T
from .ui import paint

VERSION = "0.1.0"

# 导航结构：section 为分组标题，其余为页面 (key, 名称, 是否实时刷新)
NAV = [
    ("section", "硬件检测"),
    ("overview", "概览", True),
    ("cpu", "处理器", True),
    ("memory", "内存", True),
    ("disk", "磁盘", False),
    ("gpu", "显卡", False),
    ("net", "网络", True),
    ("sensor", "传感器", True),
    ("section", "测试"),
    ("bench", "跑分", False),
    ("stress", "压力测试", False),
    ("suite", "综合测试", False),
    ("section", "输出"),
    ("report", "导出报告", False),
]

PAGE_KEYS = [x[0] for x in NAV if x[0] != "section"]


def _burn(duration):
    """CPU 满载负载，供压测子进程调用。"""
    end = time.time() + duration
    x = 12345
    while time.time() < end:
        for _ in range(50000):
            x = (x * 1103515245 + 12345) & 0x7FFFFFFF
    return x


def _tui_elevate():
    """安装 / 要 root 的工具用什么提权：已是 root → []，不行 → None。"""
    try:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            return []
    except Exception:
        pass
    if shutil.which("sudo"):
        try:
            if subprocess.run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=4).returncode == 0:
                return ["sudo", "-n"]
        except Exception:
            pass
    if shutil.which("pkexec"):
        return ["pkexec"]
    return None


# ============================================================
#  终端按键
# ============================================================
class RawTerminal(object):
    """把终端切到单键模式，退出时恢复。"""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self._old = None

    def __enter__(self):
        if not self.enabled:
            return self
        try:
            import termios
            import tty
            self._fd = sys.stdin.fileno()
            self._old = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
        except Exception:
            self._old = None
        return self

    def pause(self):
        """临时回到常规终端模式，好让 getpass 正常读一行密码。"""
        if self._old is None:
            return
        try:
            import termios
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old)
        except Exception:
            pass

    def resume(self):
        if self._old is None:
            return
        try:
            import tty
            tty.setcbreak(self._fd)
        except Exception:
            pass

    def __exit__(self, *a):
        if self._old is not None:
            try:
                import termios
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old)
            except Exception:
                pass
        return False


def read_key(timeout=0.4):
    """读一个按键，超时返回 None。方向键返回 'up'/'down'/'left'/'right'。"""
    if os.name == "nt":
        return _read_key_windows(timeout)
    try:
        import select
        r, _, _ = select.select([sys.stdin], [], [], timeout)
        if not r:
            return None
        ch = sys.stdin.read(1)
        if ch != "\x1b":
            return ch
        # 转义序列
        r2, _, _ = select.select([sys.stdin], [], [], 0.05)
        if not r2:
            return "\x1b"
        seq = sys.stdin.read(1)
        if seq == "[":
            r3, _, _ = select.select([sys.stdin], [], [], 0.05)
            if not r3:
                return None
            fin = sys.stdin.read(1)
            return {"A": "up", "B": "down", "C": "right", "D": "left",
                    "5": "pgup", "6": "pgdn", "H": "home", "F": "end"}.get(fin)
        return None
    except Exception:
        return None


def _read_key_windows(timeout):
    try:
        import msvcrt
    except ImportError:
        time.sleep(timeout)
        return None
    t0 = time.time()
    while time.time() - t0 < timeout:
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                code = msvcrt.getwch()
                return {"H": "up", "P": "down", "K": "left", "M": "right",
                        "I": "pgup", "Q": "pgdn"}.get(code)
            return ch
        time.sleep(0.02)
    return None


# ============================================================
#  主程序
# ============================================================
class App(object):

    def __init__(self, demo=False):
        self.screen = UI.Screen(nav_width=20)
        self.nav_idx = 0            # 指向 PAGE_KEYS 的下标
        self.scroll = 0
        self.disk_sel = 0
        self.tool_mode = False         # 外部工具操作模式（浮层，跟着当前页走）
        self.tool_scope = "suite"      # 操作模式作用于哪个页面工具
        self.tool_acts = []
        self.tool_idx = 0
        self.running = True
        self.message = ""
        self.msg_until = 0
        # 后台任务
        self.task = None
        self.task_thread = None
        self._cache = {}
        self._cache_ts = {}

    # ── 页面调度 ──
    def page_key(self):
        return PAGE_KEYS[self.nav_idx]

    def page_title(self):
        for item in NAV:
            if item[0] == self.page_key():
                return item[1]
        return ""

    def is_live(self):
        for item in NAV:
            if item[0] == self.page_key():
                return len(item) > 2 and item[2]
        return False

    def render_page(self, w):
        key = self.page_key()
        # 工具操作模式是浮层：在哪一页按 t 就操作哪一页的工具
        if self.tool_mode:
            return P.tools_action_page(w, self.tool_acts, self.tool_idx,
                                       self.task, self.tool_scope_title())
        if key == "overview":
            return P.overview(w)
        if key == "cpu":
            return P.cpu(w)
        if key == "memory":
            return P.memory(w)
        if key == "disk":
            return P.disk(w, self.disk_sel)
        if key == "gpu":
            return P.gpu(w)
        if key == "net":
            return P.net(w)
        if key == "sensor":
            return P.sensor(w)
        if key == "bench":
            return P.bench_page(w, self.task)
        if key == "stress":
            return P.stress_page(w, self.task)
        if key == "suite":
            return P.suite_page(w)
        if key == "report":
            return P.report_page(w)
        return [paint("未知页面", T.mute)]

    # ── 绘制 ──
    def draw(self):
        W, H = self.screen.size()
        content_w = W - self.screen.nav_width - 4
        try:
            content = self.render_page(content_w)
        except Exception as e:
            content = ["", paint(" 页面渲染出错：" + str(e), T.bad)]

        # 兜底：任何一行都不能超出内容区，否则右边框会被顶破
        content = [UI.clip(line, content_w) for line in content]

        vis = max(1, H - 3)
        self._total = len(content)
        self._vis = vis
        max_scroll = max(0, len(content) - vis)
        if self.scroll > max_scroll:
            self.scroll = max_scroll

        footer = self._footer()
        hint = " ↑↓ 切换  ←→ 选项  Enter 执行  r 刷新  q 退出 "
        if self.tool_mode:
            hint = " ↑↓ 选条目  Enter 执行  x 终止  Esc/q 返回 "
        elif TL.cats_of_page(self.page_key()):
            hint = " ↑↓ 切换页  PgUp/PgDn 滚动  t 工具装/跑  q 退出 "
        elif self.page_key() == "suite":
            hint = " ↑↓ 切换页  PgUp/PgDn 滚动  Enter 进入操作  q 退出 "
        self.screen.render(self.page_title(), "", NAV, self.nav_idx,
                           content, footer, scroll=self.scroll, hint=hint)

    def _footer(self):
        if self.message and time.time() < self.msg_until:
            return paint(" " + self.message, T.accent)
        if self.task and self.task.get("running"):
            pct, temp = self._live_metrics()
            bits = []
            if pct is not None:
                bits.append("CPU %.0f%%" % pct)
            if temp:
                bits.append("%.0f℃" % temp)
            tail = ("  " + "  ".join(bits)) if bits else ""
            return " 正在执行：%s  %s%s   x 终止" % (
                self.task.get("name", ""), self.task.get("progress", ""), tail)
        total = getattr(self, "_total", 0)
        vis = getattr(self, "_vis", 0)
        if total > vis:
            end = min(self.scroll + vis, total)
            return " %d-%d / %d 行   PgUp PgDn 滚动" % (self.scroll + 1, end, total)
        key = self.page_key()
        if key == "disk":
            n = len(DK.list_disks())
            return " 磁盘 %d/%d   ←→ 换设备   Enter 测速 " % (self.disk_sel + 1, max(1, n))
        if self.is_live():
            return " 实时刷新中 · 每 2 秒"
        return " hwbox %s   Linux 硬件工具箱" % VERSION

    # ── 按键 ──
    def handle(self, k):
        if self.tool_mode:
            if k in ("\x1b", "q", "Q", "t", "T"):
                self.tool_mode = False
                self.notify("已退出工具操作")
                return
            elif k in ("up", "k"):
                self.tool_idx = (self.tool_idx - 1) % max(1, len(self.tool_acts))
                return
            elif k in ("down", "j"):
                self.tool_idx = (self.tool_idx + 1) % max(1, len(self.tool_acts))
                return
            elif k in ("x", "X"):
                t = self.task or {}
                p = t.get("proc")
                if t.get("running") and p is not None and p.poll() is None:
                    try:
                        p.terminate()
                    except Exception:
                        pass
                    self.notify("已请求终止…", 3)
                else:
                    self.notify("当前没有在跑的任务")
                return
            elif k in ("\r", "\n", " "):
                self.run_tool_action()
                return
            elif k in ("left", "right", "pgup", "pgdn") or k.isdigit():
                # 方向键 / 数字键：收起浮层，交回页面导航
                self.tool_mode = False
                return
            else:
                return
        if k in ("q", "Q", "\x03"):
            self.running = False
            return
        if k in ("up", "k"):
            self.nav_idx = (self.nav_idx - 1) % len(PAGE_KEYS)
            self.scroll = 0
            return
        if k in ("down", "j"):
            self.nav_idx = (self.nav_idx + 1) % len(PAGE_KEYS)
            self.scroll = 0
            return
        if k == "left":
            if self.page_key() == "disk":
                self.disk_sel = max(0, self.disk_sel - 1)
            return
        if k == "right":
            if self.page_key() == "disk":
                self.disk_sel = min(len(DK.list_disks()) - 1, self.disk_sel + 1)
            return
        if k in ("pgdn",):
            self.scroll += 10
            return
        if k in ("pgup",):
            self.scroll = max(0, self.scroll - 10)
            return
        if k in ("r", "R"):
            self.notify("已刷新")
            return
        if k in ("t", "T"):
            # t = 在当前页装 / 跑这一页的外部工具（不必再切页找）
            if TL.cats_of_page(self.page_key()):
                self.open_tools_actions(self.page_key())
            else:
                self.notify("这一页没有专属工具，去「综合测试」页看看")
            return
        if k in ("\r", "\n", " "):
            self.activate()
            return
        if k.isdigit():
            idx = int(k) - 1
            if 0 <= idx < len(PAGE_KEYS):
                self.nav_idx = idx
                self.scroll = 0

    def activate(self):
        """Enter：在工具页触发任务。"""
        key = self.page_key()
        if key == "bench":
            self.start_bench()
        elif key == "stress":
            self.start_stress()
        elif key == "report":
            self.export_report()
        elif key == "suite":
            self.open_tools_actions("suite")

    def tool_scope_title(self):
        if self.tool_scope == "suite":
            return "综合测试"
        return TL.page_title(self.tool_scope) or "外部工具"

    def open_tools_actions(self, scope="suite"):
        """Enter / t 进入工具操作模式：只列这一页负责的那几类工具。"""
        self.tool_scope = scope
        cats = TL.cats_of_page(scope)
        lst = [t for t in TL.detect()[0] if t["cat"] in cats]
        acts = []
        # 「全部安装」也按页来：在处理器页就不该把显卡驱动一起装上
        pkgs = sorted({t["pkg_here"] for t in lst
                       if not t["installed"] and t["pkg_here"] and t["bulk"]})
        if pkgs:
            acts.append({"name": "（本页可装包）", "kind": "install_all",
                         "pkgs": pkgs,
                         "label": "安装本页 %d 个包" % len(pkgs)})
        for t in lst:
            if t.get("installed") and t.get("runnable"):
                argv, sec = TL.gui_argv(t["name"])
                if argv:
                    acts.append({"name": t["name"], "kind": "run", "argv": argv,
                                 "sec": sec, "root": bool(t.get("root")),
                                 "label": "运行（≤%d 秒）" % sec})
            elif t.get("installed") and t.get("blocked_by"):
                # 装好了但前置没就绪（gpu-burn 没驱动）：列出来告诉人等什么，
                # 别让它在列表里凭空消失，让人以为工具没装上
                acts.append({"name": t["name"], "kind": "blocked",
                             "label": "等「%s」就绪" % t["blocked_by"],
                             "reason": t.get("why_not") or ""})
            elif not t.get("installed") and t.get("pkg_here") and t.get("bulk"):
                acts.append({"name": t["name"], "kind": "install",
                             "pkgs": [t["pkg_here"]],
                             "label": "安装 %s" % t["pkg_here"]})
            elif not t.get("installed") and TL.recipe_for(t["name"]):
                # 源里没有、但能拉源码编译的（gpu-burn / STREAM / UnixBench…）：
                # SSH 场景下没有网页界面，这里不给入口就只能自己去 clone + make
                miss = TL.recipe_need_missing(t["name"])
                acts.append({"name": t["name"], "kind": "recipe",
                             "label": TL.recipe_label(t["name"], miss)})
        self.tool_acts = acts
        self.tool_idx = 0
        self.tool_mode = True
        if not acts:
            self.notify("没有可操作的条目：装好的都能跑，剩下的缺编译前置或只能手动下载", 4)

    def run_tool_action(self):
        """在工具操作模式里执行当前选中的条目。

        要 root 的时候：已是 root → 直接跑；配了 NOPASSWD → sudo -n；
        否则在终端里问一次 sudo 密码（只用于这一次，不落盘）。输出实时
        刷在操作页里，同时留一份到 /tmp/hwbox-tool.log。
        """
        if not self.tool_acts:
            return
        a = self.tool_acts[self.tool_idx]
        if self.task and self.task.get("running"):
            self.notify("已有任务在跑，等它结束")
            return
        if a["kind"] == "blocked":
            # 前置没就绪的条目只用来告知，按 Enter 不该真去跑
            self.notify(a.get("reason") or "这个工具的前置还没就绪", 6)
            return

        need_root = (a["kind"] in ("install", "install_all", "recipe")) or a.get("root")
        pre, feed, pw = [], False, ""
        if need_root:
            if U.is_root():
                pre = []
            elif PRIV.sudo_n_ok():
                pre = ["sudo", "-n"]
            elif PRIV.sudo_ok():
                pw = self.ask_password("需要 root 权限，输入 sudo 密码（回车取消）：")
                if not pw:
                    self.notify("已取消：装包 / 这个工具需要 sudo 密码", 5)
                    return
                pre, feed = ["sudo", "-S", "-p", ""], True
            elif PRIV.pkexec_ok():
                pre = ["pkexec"]
                self.notify("屏幕中央会弹系统授权框，输入密码后继续", 6)
            else:
                self.notify("需要 root，但%s" % PRIV.why_no_elevation(), 6)
                return

        srcdir = None
        if a["kind"] == "recipe":
            r = TL.recipe_for(a["name"]) or {}
            miss = TL.recipe_need_missing(a["name"])
            if miss:
                self.notify("缺前置工具：%s，先装它们再编译%s"
                            % ("、".join(miss),
                               ("（" + r["note"] + "）") if r.get("note") else ""), 8)
                return
            # 配方里的步骤都写成脚本，跟网页端同一套（全部来自 tools.RECIPES 白名单）
            srcdir = tempfile.mkdtemp(prefix="hwbox-src-")
            sh = os.path.join(srcdir, ".hwbox-build.sh")
            with open(sh, "w") as f:
                f.write("\n".join(["set -e", "cd " + srcdir] + list(r["steps"])) + "\n")
            argv = pre + ["bash", sh]
            title = "编译安装 " + a["name"]
        elif a["kind"] in ("install", "install_all"):
            from .server import _INSTALL_ARGV
            pm = TL.pkg_manager()
            base = _INSTALL_ARGV.get("dnf" if pm == "yum" else pm)
            if not base:
                self.notify("认不出包管理器，没法装", 4)
                return
            argv = pre + base + a["pkgs"]
            title = a["label"]
        else:
            argv = pre + a["argv"]
            title = "运行 " + a["name"]

        logpath = "/tmp/hwbox-tool.log"
        limit = a.get("sec") if a["kind"] == "run" else 900

        # 要显卡的工具先探一下：驱动不通就别让它跑起来只吐一堆 CUDA 报错
        if a["kind"] == "run":
            need = TL.needs_ready(a["name"])
            if need and TL.ready_ok(need) is False:
                self.notify("%s 现在跑不了：%s 没就绪（nvidia-smi 连不上显卡）"
                            % (a["name"], need), 8)
                return

        def work():
            t0 = time.time()
            self.task["log"] = []
            try:
                with open(logpath, "w", encoding="utf-8", errors="replace") as f:
                    head = "$ " + " ".join(argv)
                    f.write(head + "\n")
                    f.flush()
                    self._task_log(head)
                    # 装包/编译时 dpkg 有时会想开 stdin 问问题，stdin 是管道等不到输入就死住
                    env = dict(os.environ)
                    if a["kind"] in ("install", "install_all", "recipe"):
                        env["DEBIAN_FRONTEND"] = "noninteractive"
                    p = subprocess.Popen(
                        argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        stdin=subprocess.PIPE if feed else subprocess.DEVNULL,
                        text=True, errors="replace", bufsize=1, env=env)
                    self.task["proc"] = p
                    if feed:
                        try:
                            p.stdin.write(pw + "\n")
                            p.stdin.flush()
                            p.stdin.close()   # 密码喂完就关，别让子进程挂在空管道上
                        except Exception:
                            pass

                    def pump():
                        try:
                            for line in p.stdout:
                                f.write(line)
                                f.flush()
                                self._task_log(line.rstrip("\n"))
                        except Exception:
                            pass

                    th = threading.Thread(target=pump, daemon=True)
                    th.start()
                    while p.poll() is None:
                        self.task["progress"] = "执行中 %ds" % int(time.time() - t0)
                        if limit and time.time() - t0 > limit:
                            p.terminate()
                            self._task_log("[超时 %d 秒，已终止]" % limit)
                            break
                        time.sleep(0.15)
                    code = p.wait()
                    th.join(timeout=1.5)
                self.task["progress"] = "结束（退出码 %d）" % code
                self.task["result"] = "退出码 %d · 完整日志 %s" % (code, logpath)
                # 退出码非 0 且是认识的那种报错（没显卡 / 驱动没起来）→ 直接说人话
                if code and a["kind"] == "run":
                    reason = TL.run_fail_reason(
                        a["name"], "\n".join(self.task["log"][-40:]))
                    if reason:
                        self.task["progress"] = "失败（退出码 %d）" % code
                        self.task["result"] = "失败：%s · 完整日志 %s" % (reason, logpath)
                        self._task_log("[失败] %s" % reason)
                        self.notify("失败：%s" % reason, 8)
                        return
                if a["kind"] in ("install", "install_all"):
                    P.invalidate_related_cache()
                    self.notify("装完了：%s" % title, 6)
                elif a["kind"] == "recipe":
                    # 编译装完要重新扫：包清单和探活缓存都得作废，不然工具页还显示「未安装」
                    TL._PKGSET = None
                    TL._probe_cache.pop(a["name"], None)
                    P.invalidate_related_cache()
                    bins = (TL.recipe_for(a["name"]) or {}).get("bins") or []
                    miss = [b for b in bins if not shutil.which(b)
                            and not os.path.exists("/usr/local/bin/" + b)]
                    if miss:
                        self.task["result"] = ("装完了但找不到 %s · 日志 %s"
                                               % ("、".join(miss), logpath))
                        self.task["progress"] = "失败（没找到 %s）" % "、".join(miss)
                        self.notify("没装成功：找不到 %s（看日志）" % "、".join(miss), 8)
                    else:
                        self.notify("装好了：%s（回车回工具页即可运行）" % a["name"], 6)
                else:
                    self.notify("结束：%s（退出码 %d）" % (title, code), 6)
            except Exception as e:
                self.task["result"] = "失败：%s" % e
                self._task_log("[失败] %s" % e)
                self.notify("失败：%s" % e, 6)
            finally:
                self.task["running"] = False
                if srcdir:
                    shutil.rmtree(srcdir, ignore_errors=True)

        self._run_task(title, work)

    # ── 交互式提权与实时输出 ──
    def ask_password(self, prompt="sudo 密码（回车取消）："):
        """暂停界面读一行密码。getpass 需要常规终端模式，读完立刻恢复。"""
        term = getattr(self, "_term", None)
        out = sys.stdout
        if term:
            term.pause()
        try:
            import getpass
            out.write("\x1b[2J\x1b[H")
            out.write(" " + prompt)
            out.flush()
            pw = getpass.getpass("")
            out.write("\x1b[?25l")
            out.flush()
        except Exception:
            pw = ""
        finally:
            if term:
                term.resume()
        return (pw or "").strip()

    def _task_log(self, line):
        """任务输出：留最近 120 行给操作页实时显示。"""
        if not self.task:
            return
        buf = self.task.setdefault("log", [])
        buf.append(line)
        if len(buf) > 120:
            del buf[:60]
        self.task["lines"] = len(buf)

    def _live_metrics(self):
        """极简实时读数：总 CPU 占用 + CPU 温度。压测时用来看「有没有真的在跑」。"""
        pct = None
        try:
            with open("/proc/stat", "r") as f:
                nums = [int(x) for x in f.readline().split()[1:]]
            idle, total = nums[3] + (nums[4] if len(nums) > 4 else 0), sum(nums)
            prev = getattr(self, "_cpu_prev", None)
            self._cpu_prev = (idle, total, time.time())
            if prev and total > prev[1] and time.time() - prev[2] < 6:
                pct = max(0.0, min(100.0, (1 - (idle - prev[0]) / float(total - prev[1])) * 100))
        except Exception:
            pass
        temp = None
        try:
            temp = COL.cpu_temp()
        except Exception:
            pass
        return pct, temp

    def notify(self, text, seconds=2.5):
        self.message = text
        self.msg_until = time.time() + seconds

    # ── 后台任务 ──
    def _run_task(self, name, fn):
        if self.task and self.task.get("running"):
            self.notify("已有任务在跑，等它结束")
            return
        self.task = {"name": name, "running": True, "progress": "0%",
                     "result": None, "log": []}
        t = threading.Thread(target=fn, daemon=True)
        self.task_thread = t
        t.start()

    def start_bench(self):
        def work():
            try:
                self.task["progress"] = "单核吞吐…"
                single = B.cpu_single(1.0)
                self.task["progress"] = "多核吞吐…"
                multi, info = B.cpu_multi(1.5)
                self.task["progress"] = "内存带宽…"
                mb, minfo = B.mem_bandwidth(0.8)
                # 磁盘：选容量最大的盘
                disks = DK.list_disks()
                dres = {}
                if disks:
                    d = max(disks, key=lambda x: x["size"])
                    mount = DK.primary_mount(d["node"])
                    if mount:
                        self.task["progress"] = "磁盘顺序读写…"
                        dres = B.disk_seq(mount, 128)
                        dres["mount"] = mount
                        dres["node"] = d["node"]
                cs = B.score_cpu(single, multi)
                ms = B.score_mem(mb)
                ds = B.score_disk(dres.get("write", 0), dres.get("read", 0))
                total = round(cs["cpu"] * 0.55 + ms * 0.25 + ds * 0.20)
                grade, desc, color = B.grade(total)
                self.task["result"] = {
                    "single": single, "multi": multi, "multi_info": info,
                    "mem": mb, "mem_info": minfo, "disk": dres,
                    "cpu_score": cs, "mem_score": ms, "disk_score": ds,
                    "total": total, "grade": grade, "desc": desc, "color": color,
                }
            except Exception as e:
                self.task["error"] = str(e)
            finally:
                self.task["running"] = False
        self._run_task("综合跑分", work)

    def start_stress(self):
        def work():
            st = {"seconds": 60.0, "elapsed": 0.0, "temp_start": COL.cpu_temp(),
                  "temp_now": None, "temp_peak": None, "temp_end": None,
                  "done": False, "verdict": None}
            self.task["stress"] = st
            peak = st["temp_start"] or 0.0
            st["temp_peak"] = peak or None
            self.task["progress"] = "满载中…"
            t0 = time.time()

            procs = []
            try:
                if hasattr(os, "fork"):
                    import multiprocessing as mp
                    ctx = mp.get_context("fork")
                    n = os.cpu_count() or 1
                    for _ in range(n):
                        p = ctx.Process(target=_burn, args=(st["seconds"],), daemon=True)
                        p.start()
                        procs.append(p)
                else:
                    _burn(st["seconds"])
            except Exception as e:
                self.task["progress"] = "进程模式失败：%s" % str(e)[:30]
                _burn(st["seconds"])

            # 监控温度，直到时间结束或进程退出
            while time.time() - t0 < st["seconds"]:
                time.sleep(1.2)
                cur = COL.cpu_temp()
                st["elapsed"] = time.time() - t0
                st["temp_now"] = cur
                if cur:
                    peak = max(peak, cur)
                    st["temp_peak"] = peak
                self.task["progress"] = "%.0f%%" % (st["elapsed"] * 100 / st["seconds"])
                if procs and all(not p.is_alive() for p in procs):
                    break

            for p in procs:
                try:
                    p.join(timeout=3)
                    if p.is_alive():
                        p.terminate()
                except Exception:
                    pass

            st["elapsed"] = min(st["elapsed"] or st["seconds"], st["seconds"])
            st["temp_end"] = COL.cpu_temp()
            st["done"] = True
            if peak >= 90:
                st["verdict"] = ("bad", "峰值温度 %.0f°C，散热明显不足，建议检查风扇与风道" % peak)
            elif peak >= 80:
                st["verdict"] = ("warn", "峰值温度 %.0f°C，偏高，长时间满载需注意" % peak)
            elif peak:
                st["verdict"] = ("ok", "峰值温度 %.0f°C，散热正常" % peak)
            else:
                st["verdict"] = ("unknown", "未读到温度传感器，无法判断散热")
        self._run_task("压力测试", work)

    def export_report(self):
        path = os.path.expanduser("~/hwbox-report.txt")
        try:
            from . import report as R
            R.build(path)
            self.notify("已保存到 " + path, 5)
        except Exception as e:
            self.notify("导出失败：" + str(e), 4)

    # ── 主循环 ──
    def run(self):
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
        term = RawTerminal(interactive)
        self._term = term
        with term:
            if interactive:
                sys.stdout.write("\x1b[?25l")   # 隐藏光标
            try:
                while self.running:
                    self.draw()
                    if not interactive:
                        break
                    busy = bool(self.task and self.task.get("running"))
                    k = read_key(0.25 if busy else 0.5)
                    if k:
                        self.handle(k)
            except KeyboardInterrupt:
                pass
            finally:
                if interactive:
                    sys.stdout.write("\x1b[?25h\x1b[0m\n")


def dump_all():
    """把每一页渲染一遍打到标准输出，用于检查排版（开发用）。"""
    app = App()
    W, H = 118, 34
    for key, title, *_ in [(x[0], x[1]) for x in NAV if x[0] != "section"]:
        idx = PAGE_KEYS.index(key)
        app.nav_idx = idx
        print("\n" + "=" * W)
        print("  页面：" + title + "  （" + key + "）")
        print("=" * W)
        for line in app.render_page(W - 24):
            print("  " + UI.strip_ansi(line))
