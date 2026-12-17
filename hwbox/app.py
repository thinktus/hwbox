"""hwbox 主程序：导航、按键、页面调度。"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import VERSION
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


class _Cancelled(Exception):
    """后台任务被用户按 x 终止。"""


def _terminate_proc(p):
    """终止外部工具进程：优先杀整个进程组（工具常常再 fork 子进程）。"""
    try:
        if os.name == "posix":
            import signal
            os.killpg(p.pid, signal.SIGTERM)
            return
    except Exception:
        pass
    try:
        p.terminate()
    except Exception:
        pass


def _burn(duration, result_q=None, cancel=None):
    """CPU 满载负载，供压测子进程调用；返回 LCG 迭代次数。"""
    end = time.time() + duration
    x = 12345
    ops = 0
    while time.time() < end:
        if cancel and cancel():
            break
        for _ in range(50000):
            x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        ops += 50000
    if result_q is not None:
        try:
            result_q.put(ops)
        except Exception:
            pass
    return ops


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
            _INPUT_BUF.clear()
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
        _INPUT_BUF.clear()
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


# 输入缓冲：os.read 一次可能读回多个字节（方向键整段、快速连按），
# 不能交给 sys.stdin 的文本缓冲，否则 select 看不到已缓冲的剩余字节，
# 方向键会被拆成孤立的 ESC 丢掉。这里统一按字节读，剩下的留在缓冲里。
_INPUT_BUF = bytearray()
_ESC_TIMEOUT = 0.05


def _stdin_fd():
    try:
        return sys.stdin.fileno()
    except Exception:
        return None


def _read_byte(timeout):
    """读一个字节；优先消耗上次多读进来的缓冲。超时返回 None。"""
    if _INPUT_BUF:
        b = _INPUT_BUF[0]
        del _INPUT_BUF[0]
        return b
    fd = _stdin_fd()
    if fd is None:
        return None
    try:
        import select
        r, _, _ = select.select([fd], [], [], max(0.0, timeout))
    except Exception:
        return None
    if not r:
        return None
    try:
        chunk = os.read(fd, 64)
    except (OSError, ValueError):
        return None
    if not chunk:
        return None
    _INPUT_BUF.extend(chunk)
    b = _INPUT_BUF[0]
    del _INPUT_BUF[0]
    return b


def _map_csi(body, final):
    """CSI 序列 → 按键名。body 是终止字符前的参数（如 '1;5'），final 是终止字符。"""
    if final == "~":
        code = body.split(";")[0]
        return {"1": "home", "7": "home", "4": "end", "8": "end",
                "5": "pgup", "6": "pgdn", "2": "insert", "3": "delete"}.get(code)
    return {"A": "up", "B": "down", "C": "right", "D": "left",
            "H": "home", "F": "end", "Z": "backtab"}.get(final)


def _decode_char(first):
    """把首字节 + 后续 UTF-8 续字节解成一个字符。"""
    if first < 0x80:
        return chr(first)
    if 0xC0 <= first < 0xE0:
        need = 1
    elif 0xE0 <= first < 0xF0:
        need = 2
    elif 0xF0 <= first < 0xF8:
        need = 3
    else:
        return None
    data = bytearray([first])
    for _ in range(need):
        nb = _read_byte(_ESC_TIMEOUT)
        if nb is None:
            break
        data.append(nb)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def read_key(timeout=0.4):
    """读一个按键，超时返回 None。方向键返回 'up'/'down'/'left'/'right'。

    直接从文件描述符按字节读并维护剩余缓冲：既兼容 xterm 的 ESC[ 序列，
    也兼容 tmux/screen 等应用光标模式下的 ESC O 序列，且快速连按不丢键。
    """
    if os.name == "nt":
        return _read_key_windows(timeout)
    b = _read_byte(timeout)
    if b is None:
        return None
    if b != 0x1b:
        if b in (0x7f, 0x08):
            return "backspace"
        return _decode_char(b)
    # ESC：等一小会儿看后面是否跟着序列
    b2 = _read_byte(_ESC_TIMEOUT)
    if b2 is None:
        return "\x1b"
    if b2 == ord("O"):
        # SS3（应用光标模式）：ESC O A / B / C / D / H / F ...
        b3 = _read_byte(_ESC_TIMEOUT)
        if b3 is None:
            return None
        return {"A": "up", "B": "down", "C": "right", "D": "left",
                "H": "home", "F": "end"}.get(chr(b3))
    if b2 == ord("["):
        # CSI：ESC [ [参数...] 终止字符（0x40-0x7E）
        buf = bytearray()
        while True:
            nb = _read_byte(_ESC_TIMEOUT)
            if nb is None:
                return None
            if 0x40 <= nb <= 0x7E:
                return _map_csi(buf.decode("ascii", "ignore"), chr(nb))
            buf.append(nb)
            if len(buf) > 16:
                return None
    # Alt+字母等：忽略，避免误触发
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
                        "I": "pgup", "Q": "pgdn", "G": "home",
                        "O": "end"}.get(code)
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
        self.tool_show_log = False     # 操作浮层：True 看日志，False 看条目列表
        self.running = True
        self.message = ""
        self.msg_until = 0
        self._msg_shown = False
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
                                       self.task, self.tool_scope_title(),
                                       show_log=self.tool_show_log)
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
        key = self.page_key()
        if key == "disk":
            n = len(DK.list_disks())
            self.disk_sel = 0 if n <= 0 else min(self.disk_sel, n - 1)
        content_w = W - self.screen.nav_width - 4
        try:
            content = self.render_page(content_w)
        except Exception as e:
            content = ["", paint(" 页面渲染出错：" + str(e), T.bad)]

        # 兜底：任何一行都不能超出内容区，否则右边框会被顶破
        content = [UI.clip(line, content_w) for line in content]

        vis = max(1, H - 4)
        self._total = len(content)
        self._vis = vis
        max_scroll = max(0, len(content) - vis)
        self._max_scroll = max_scroll
        if self.scroll > max_scroll:
            self.scroll = max_scroll
        if self.scroll < 0:
            self.scroll = 0

        footer = self._footer()
        self._msg_shown = bool(self.message and time.time() < self.msg_until)
        hint = " ↑↓ 切换页  PgUp/PgDn 滚动  r 刷新  q 退出 "
        if self.tool_mode:
            if self.tool_show_log:
                hint = " ↑↓ 回列表  Enter 再执行  x 终止  Esc/q 回列表 "
            else:
                hint = " ↑↓ 选条目  Enter 执行  x 终止  Esc/q 返回 "
        elif key == "disk":
            hint = " ↑↓ 切换页  ←→ 换设备  PgUp/PgDn 滚动  t 磁盘工具  q 退出 "
        elif key == "suite":
            hint = " ↑↓ 切换页  PgUp/PgDn 滚动  Enter 进入操作  q 退出 "
        elif key in ("bench", "stress"):
            hint = " ↑↓ 切换页  PgUp/PgDn 滚动  Enter 开始测试  q 退出 "
        elif key == "report":
            hint = " ↑↓ 切换页  PgUp/PgDn 滚动  Enter 导出报告  q 退出 "
        elif TL.cats_of_page(key):
            hint = " ↑↓ 切换页  PgUp/PgDn 滚动  t 工具装/跑  q 退出 "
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
            if not n:
                return " 未检测到物理磁盘 "
            return " 磁盘 %d/%d   ←→ 换设备   t 磁盘工具 " % (self.disk_sel + 1, n)
        if self.is_live():
            return " 实时刷新中 · 每 2 秒"
        return " hwbox %s   Linux 硬件工具箱" % VERSION

    # ── 按键 ──
    def handle(self, k):
        if self.tool_mode:
            if k in ("\x1b", "q", "Q", "t", "T"):
                if self.tool_show_log:
                    # 先回条目列表，再按一次才退出工具操作
                    self.tool_show_log = False
                    self.scroll = 0
                    self.notify("已返回条目列表")
                else:
                    self.tool_mode = False
                    self.tool_show_log = False
                    self.scroll = 0
                    self.notify("已退出工具操作")
                return
            elif k in ("up", "k", "down", "j"):
                # 在日志视图里按方向键，先回到列表再移动，避免看不见选中项
                if self.tool_show_log:
                    self.tool_show_log = False
                    self.scroll = 0
                if k in ("up", "k"):
                    self.tool_idx = (self.tool_idx - 1) % max(1, len(self.tool_acts))
                else:
                    self.tool_idx = (self.tool_idx + 1) % max(1, len(self.tool_acts))
                return
            elif k in ("x", "X"):
                self.cancel_task()
                return
            elif k in ("\r", "\n", " "):
                self.run_tool_action()
                return
            elif k == "pgdn":
                if self.tool_show_log:
                    self.scroll = min(getattr(self, "_max_scroll", 10 ** 9),
                                      self.scroll + 10)
                return
            elif k == "pgup":
                if self.tool_show_log:
                    self.scroll = max(0, self.scroll - 10)
                return
            elif k == "home":
                if self.tool_show_log:
                    self.scroll = 0
                return
            elif k == "end":
                if self.tool_show_log:
                    self.scroll = getattr(self, "_max_scroll", 0)
                return
            else:
                return
        if k in ("q", "Q", "\x03"):
            if k != "\x03" and self.task and self.task.get("running"):
                self.notify("任务正在运行：按 x 终止任务后再按 q 退出", 4)
                return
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
                n = len(DK.list_disks())
                if n:
                    self.disk_sel = min(n - 1, self.disk_sel + 1)
            return
        if k == "pgdn":
            self.scroll = min(getattr(self, "_max_scroll", 10 ** 9), self.scroll + 10)
            return
        if k == "pgup":
            self.scroll = max(0, self.scroll - 10)
            return
        if k == "home":
            self.scroll = 0
            return
        if k == "end":
            self.scroll = getattr(self, "_max_scroll", 0)
            return
        if k in ("r", "R"):
            self.notify("已刷新")
            return
        if k in ("x", "X"):
            self.cancel_task()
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
                # 装好了但前置没就绪（gpustress 没驱动）：列出来告诉人等什么，
                # 别让它在列表里凭空消失，让人以为工具没装上
                acts.append({"name": t["name"], "kind": "blocked",
                             "label": "等「%s」就绪" % t["blocked_by"],
                             "reason": t.get("why_not") or ""})
            elif not t.get("installed") and t.get("pkg_here") and t.get("bulk"):
                acts.append({"name": t["name"], "kind": "install",
                             "pkgs": [t["pkg_here"]],
                             "label": "安装 %s" % t["pkg_here"]})
            elif not t.get("installed") and TL.recipe_for(t["name"]):
                # 源里没有、但能拉源码编译的（STREAM / UnixBench / cuda_memtest…）：
                # SSH 场景下没有网页界面，这里不给入口就只能自己去 clone + make
                miss = TL.recipe_need_missing(t["name"])
                acts.append({"name": t["name"], "kind": "recipe",
                             "label": TL.recipe_label(t["name"], miss)})
        self.tool_acts = acts
        self.tool_idx = 0
        self.tool_show_log = False
        self.tool_mode = True
        self.scroll = 0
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
        pre, feed = [], False
        if need_root and not U.is_root():
            if PRIV.sudo_n_ok():
                pre = ["sudo", "-n"]
            elif PRIV.password_needed(force=True):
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
            title = "安装 " + a["name"]
        elif a["kind"] in ("install", "install_all"):
            pm = TL.pkg_manager()
            base = TL.INSTALL_ARGV.get("dnf" if pm == "yum" else pm)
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

        self.tool_show_log = True
        self.scroll = 0

        def work():
            t0 = time.time()
            self.task["log"] = []
            cancelled = False
            timed_out = False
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
                        text=True, errors="replace", bufsize=1, env=env,
                        start_new_session=(os.name == "posix"))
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
                        if self.task.get("cancel"):
                            _terminate_proc(p)
                            self._task_log("[已终止]")
                            cancelled = True
                            break
                        if limit and time.time() - t0 > limit:
                            _terminate_proc(p)
                            self._task_log("[超时 %d 秒，已终止]" % limit)
                            timed_out = True
                            break
                        time.sleep(0.15)
                    code = p.wait()
                    th.join(timeout=1.5)
                if not cancelled and self.task.get("cancel"):
                    # 按 x 时子进程可能恰好自己退出了，循环来不及看到标志
                    cancelled = True
                    self._task_log("[已终止]")
                if cancelled:
                    self.task["cancelled"] = True
                    self.task["progress"] = "已终止"
                    self.task["result"] = "已终止 · 完整日志 %s" % logpath
                    self.notify("已终止：%s" % title, 4)
                    return
                if timed_out:
                    self.task["cancelled"] = True
                    self.task["progress"] = "超时终止"
                    self.task["result"] = "超过 %d 秒已终止 · 完整日志 %s" % (
                        limit, logpath)
                    self.notify("已超时终止：%s" % title, 4)
                    return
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

        self._run_task(title, work, kind="tool")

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
    def cancel_task(self, silent=False):
        """请求终止当前后台任务（压测子进程 / 外部工具子进程）。"""
        t = self.task
        if not (t and t.get("running")):
            if not silent:
                self.notify("当前没有在跑的任务")
            return False
        t["cancel"] = True
        p = t.get("proc")
        if p is not None:
            try:
                if p.poll() is None:
                    _terminate_proc(p)
            except Exception:
                pass
        for proc in list(t.get("procs") or []):
            try:
                if proc.is_alive():
                    proc.terminate()
            except Exception:
                pass
        if not silent:
            self.notify("已请求终止…", 3)
        return True

    def _run_task(self, name, fn, kind=""):
        if self.task and self.task.get("running"):
            self.notify("已有任务在跑，等它结束")
            return
        self.task = {"name": name, "kind": kind, "running": True, "progress": "0%",
                     "result": None, "log": [], "cancel": False,
                     "cancelled": False, "error": None, "procs": []}
        t = threading.Thread(target=fn, daemon=True)
        self.task_thread = t
        t.start()

    def start_bench(self):
        def work():
            def cancelled():
                return bool(self.task and self.task.get("cancel"))

            def check():
                if cancelled():
                    raise _Cancelled()

            try:
                self.task["progress"] = "单核吞吐…"
                single = B.cpu_single(1.0, cancel=cancelled)
                check()
                self.task["progress"] = "多核吞吐…"
                multi, info = B.cpu_multi(1.5, cancel=cancelled)
                check()
                self.task["progress"] = "内存带宽…"
                mb, minfo = B.mem_bandwidth(0.8)
                check()
                # 磁盘：选容量最大、且当前用户在盘上真有可写目录的一块
                disks = DK.list_disks()
                dres = {}
                for d in sorted(disks, key=lambda x: x["size"], reverse=True):
                    work, _mount = DK.writable_dir(d["node"])
                    if not work:
                        continue
                    self.task["progress"] = "磁盘顺序读写…"
                    r = B.disk_seq(work, 128, cancel=cancelled)
                    if r.get("cancelled"):
                        check()
                        dres = r
                        break
                    if r.get("error"):
                        dres = r
                        continue
                    r["mount"] = work
                    r["node"] = d["node"]
                    dres = r
                    break
                check()
                cs = B.score_cpu(single, multi)
                ms = B.score_mem(mb)
                ds = B.score_disk(dres.get("write", 0), dres.get("read", 0))
                total = round(cs["cpu"] * 0.5 + ms * 0.25 + ds * 0.25)
                grade, desc, color = B.grade(total)
                self.task["result"] = {
                    "single": single, "multi": multi, "multi_info": info,
                    "mem": mb, "mem_info": minfo, "disk": dres,
                    "cpu_score": cs, "mem_score": ms, "disk_score": ds,
                    "total": total, "grade": grade, "desc": desc, "color": color,
                }
            except _Cancelled:
                self.task["cancelled"] = True
            except Exception as e:
                self.task["error"] = str(e)
            finally:
                self.task["running"] = False
        self._run_task("综合跑分", work, kind="bench")

    def start_stress(self):
        def work():
            st = {"seconds": 60.0, "elapsed": 0.0, "temp_start": COL.cpu_temp(),
                  "temp_now": None, "temp_peak": None, "temp_end": None,
                  "avg_ops": 0.0, "throttle": False, "freq_now": None,
                  "freq_peak": None, "done": False, "cancelled": False,
                  "verdict": None}
            self.task["stress"] = st
            peak = st["temp_start"] or 0.0
            st["temp_peak"] = peak or None
            self.task["progress"] = "满载中…"
            t0 = time.time()

            procs = []
            q = None
            ops = 0
            try:
                try:
                    if hasattr(os, "fork"):
                        import multiprocessing as mp
                        ctx = mp.get_context("fork")
                        n = os.cpu_count() or 1
                        q = ctx.Queue()
                        for _ in range(n):
                            p = ctx.Process(target=_burn, args=(st["seconds"], q),
                                            daemon=True)
                            p.start()
                            procs.append(p)
                            # 每启动一个就登记，按 x 时能立刻停掉已经起来的子进程
                            self.task["procs"] = procs
                    else:
                        ops = _burn(st["seconds"])
                except Exception as e:
                    self.task["progress"] = "进程模式失败：%s" % str(e)[:30]
                    for p in procs:
                        try:
                            if p.is_alive():
                                p.terminate()
                        except Exception:
                            pass
                    procs = []
                    self.task["procs"] = procs
                    q = None
                    ops = _burn(st["seconds"],
                                cancel=lambda: bool(self.task and self.task.get("cancel")))

                # 监控温度 / 频率，直到时间结束、进程退出或用户终止
                low_freq = 0
                while time.time() - t0 < st["seconds"]:
                    if self.task.get("cancel"):
                        st["cancelled"] = True
                        self.task["cancelled"] = True
                        break
                    time.sleep(1.2)
                    if self.task.get("cancel"):
                        st["cancelled"] = True
                        self.task["cancelled"] = True
                        break
                    cur = COL.cpu_temp()
                    st["elapsed"] = time.time() - t0
                    st["temp_now"] = cur
                    if cur:
                        peak = max(peak, cur)
                        st["temp_peak"] = peak
                    fr = COL.cpu_freq_now()
                    st["freq_now"] = fr
                    if fr:
                        fp = st.get("freq_peak") or 0.0
                        if fr > fp:
                            st["freq_peak"] = fp = fr
                        # 前 4 秒是升频阶段；之后连续两次低于峰值 82% 才认定降频，
                        # 避免调度器在空闲核心上的瞬时读数误报
                        if st["elapsed"] >= 4 and fp > 0 and fr < fp * 0.82:
                            low_freq += 1
                            if low_freq >= 2:
                                st["throttle"] = True
                        else:
                            low_freq = 0
                    self.task["progress"] = "%.0f%%" % (
                        st["elapsed"] * 100 / st["seconds"])
                    if procs and all(not p.is_alive() for p in procs):
                        break

                if st["cancelled"]:
                    for p in procs:
                        try:
                            if p.is_alive():
                                p.terminate()
                        except Exception:
                            pass

                for p in procs:
                    try:
                        p.join(timeout=3)
                        if p.is_alive():
                            p.terminate()
                    except Exception:
                        pass

                if q is not None:
                    total_ops = 0
                    while True:
                        try:
                            total_ops += q.get(timeout=0.2)
                        except Exception:
                            break
                    ops = total_ops
                run_s = min(max(1e-6, time.time() - t0), st["seconds"])
                workers = max(1, len(procs))
                st["avg_ops"] = ops / run_s / workers
                st["elapsed"] = run_s
                st["temp_end"] = COL.cpu_temp()
                if st["cancelled"]:
                    self.notify("已终止压力测试", 4)
                    return
                st["done"] = True
                if peak >= 90:
                    st["verdict"] = ("bad", "峰值温度 %.0f°C，散热明显不足，建议检查风扇与风道" % peak)
                elif peak >= 80:
                    st["verdict"] = ("warn", "峰值温度 %.0f°C，偏高，长时间满载需注意" % peak)
                elif peak:
                    st["verdict"] = ("ok", "峰值温度 %.0f°C，散热正常" % peak)
                else:
                    st["verdict"] = ("unknown", "未读到温度传感器，无法判断散热")
            except Exception as e:
                self.task["error"] = str(e)
            finally:
                self.task["running"] = False
        self._run_task("压力测试", work, kind="stress")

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
        old_handlers = {}
        if interactive:
            try:
                import signal

                def _on_term(_signum, _frame):
                    raise KeyboardInterrupt()

                for sig in ("SIGTERM", "SIGHUP"):
                    name = getattr(signal, sig, None)
                    if name is not None:
                        old_handlers[name] = signal.getsignal(name)
                        signal.signal(name, _on_term)
            except Exception:
                old_handlers = {}
        with term:
            if interactive:
                # 进入备用屏幕并隐藏光标，退出时原样还原终端内容
                sys.stdout.write("\x1b[?1049h\x1b[?25l")
            try:
                self.draw()
                if not interactive:
                    return
                while self.running:
                    busy = bool(self.task and self.task.get("running"))
                    live = busy or self.is_live()
                    # 实时页 / 任务进行中按刷新间隔重绘；静态页只在按键后或提示
                    # 过期时重绘，免得每 0.5 秒重跑一遍 SMART / 工具检测。
                    timeout = 0.25 if busy else (2.0 if live else 1.0)
                    k = read_key(timeout)
                    if k:
                        self.handle(k)
                        if not self.running:
                            break
                        self.draw()
                        continue
                    if live:
                        self.draw()
                    elif self._msg_shown and not (self.message
                                                  and time.time() < self.msg_until):
                        self.draw()
            except KeyboardInterrupt:
                pass
            finally:
                # 退出时别把子进程留在后台
                self.cancel_task(silent=True)
                if interactive:
                    sys.stdout.write("\x1b[?25h\x1b[0m\x1b[?1049l")
                    try:
                        import signal
                        for name, handler in old_handlers.items():
                            signal.signal(name, handler)
                    except Exception:
                        pass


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
