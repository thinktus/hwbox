"""hwbox 基础工具：命令执行、文件读取、单位格式化。"""

import os
import re
import shutil
import subprocess
import unicodedata

IS_LINUX = os.name == "posix" and os.path.exists("/proc")
IS_WINDOWS = os.name == "nt"


# ============================================================
#  命令执行
# ============================================================
def run(cmd, timeout=4.0, shell=False):
    """执行命令，返回 stdout 文本；失败返回空串。绝不抛异常。"""
    try:
        if not shell and isinstance(cmd, str):
            cmd = cmd.split()
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout, shell=shell)
        return p.stdout.decode("utf-8", "replace")
    except Exception:
        return ""


def run_ok(cmd, timeout=4.0):
    """执行命令，返回 (是否成功, stdout)。"""
    try:
        if isinstance(cmd, str):
            cmd = cmd.split()
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout)
        return p.returncode == 0, p.stdout.decode("utf-8", "replace")
    except Exception:
        return False, ""


def have(*names):
    """检查命令是否存在（任一）。"""
    return any(shutil.which(n) for n in names)


def is_root():
    return hasattr(os, "geteuid") and os.geteuid() == 0


# ============================================================
#  文件读取
# ============================================================
def read(path, default=""):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return default


def read_line(path, default=""):
    s = read(path)
    return s.strip() if s else default


def read_int(path, default=None):
    s = read_line(path)
    if not s:
        return default
    try:
        return int(s)
    except ValueError:
        return default


def read_glob(base, pattern):
    """返回目录下匹配的文件路径列表。"""
    try:
        return sorted(os.path.join(base, f) for f in os.listdir(base)
                      if re.match(pattern, f))
    except OSError:
        return []


# ============================================================
#  单位格式化
# ============================================================
def fmt_bytes(n, prec=1):
    """1536 -> '1.5 KB'，按 1024 进制。"""
    if n is None:
        return "—"
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "—"
    if n < 0:
        return "—"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    if i == 0:
        return "%d %s" % (n, units[i])
    return ("%.*f %s" % (prec, n, units[i]))


def fmt_num(n):
    """千分位。"""
    if n is None:
        return "—"
    try:
        return "{:,}".format(int(n))
    except (TypeError, ValueError):
        return "—"


def fmt_hz(hz):
    """频率：2893000000 -> '2.89 GHz'"""
    if not hz:
        return "—"
    hz = float(hz)
    if hz >= 1e9:
        return "%.2f GHz" % (hz / 1e9)
    if hz >= 1e6:
        return "%.0f MHz" % (hz / 1e6)
    if hz >= 1e3:
        return "%.0f kHz" % (hz / 1e3)
    return "%.0f Hz" % hz


def fmt_dur(seconds):
    """运行时长：93784 -> '1 天 2 小时 3 分'"""
    if seconds is None:
        return "—"
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, _ = divmod(s, 60)
    if d:
        return "%d 天 %d 小时 %d 分" % (d, h, m)
    if h:
        return "%d 小时 %d 分" % (h, m)
    return "%d 分" % m


# ============================================================
#  显示宽度（中文占两列）
# ============================================================
def dwidth(s):
    """字符串在终端占用的列数。"""
    if not s:
        return 0
    w = 0
    for ch in str(s):
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 2
        elif unicodedata.combining(ch):
            w += 0
        else:
            w += 1
    return w


def dpad(s, width, align="l"):
    """按显示宽度补齐到 width 列。"""
    s = str(s)
    gap = width - dwidth(s)
    if gap <= 0:
        return s
    if align == "r":
        return " " * gap + s
    if align == "c":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def dtrunc(s, width, ellipsis="…"):
    """按显示宽度截断，超出加省略号。"""
    s = str(s)
    if dwidth(s) <= width:
        return s
    ew = dwidth(ellipsis)
    out, w = [], 0
    for ch in s:
        cw = dwidth(ch)
        if w + cw > width - ew:
            break
        out.append(ch)
        w += cw
    return "".join(out) + ellipsis


def dfit(s, width, align="l"):
    """截断 + 补齐，保证正好 width 列。"""
    return dpad(dtrunc(s, width), width, align)


def wrap(s, width, indent=""):
    """按显示宽度折行，中文按两列算。返回行列表（不含缩进时自动补）。

    宽度不够时也不会返回空字符串，至少保留一个字，避免死循环。
    """
    s = str(s)
    if width <= 0:
        return [s]
    out, cur, cur_w = [], [], 0
    for ch in s:
        if ch == "\n":
            out.append("".join(cur))
            cur, cur_w = [], 0
            continue
        cw = dwidth(ch)
        if cur_w + cw > width and cur:
            out.append("".join(cur))
            cur, cur_w = [], 0
        cur.append(ch)
        cur_w += cw
    if cur:
        out.append("".join(cur))
    return [(indent + l) if l else l for l in out] or [indent]


def _cut(s, width):
    """按显示宽度从左侧切一段，返回 (切出的段, 剩余部分)。"""
    cur, cur_w, idx = [], 0, 0
    for ch in s:
        cw = dwidth(ch)
        if cur_w + cw > width:
            break
        cur.append(ch)
        cur_w += cw
        idx += 1
    if not cur:                       # 单字就超宽，至少切一个
        return s[:1], s[1:]
    return "".join(cur), s[idx:]


def wrap_words(s, width, indent=""):
    """优先按空格断行的折行，避免把型号/单词劈成两半。

    单个单词本身超过 width 时才硬切。返回行列表，每行都带 indent。
    """
    s = str(s)
    if width <= 0:
        return [s]
    out, cur = [], ""
    for word in s.split(" "):
        cand = word if not cur else cur + " " + word
        if dwidth(cand) <= width:
            cur = cand
            continue
        if cur:
            out.append(cur)
            cur = ""
        while dwidth(word) > width:
            head, word = _cut(word, width)
            out.append(head)
        cur = word
    if cur:
        out.append(cur)
    return [(indent + l) if l else l for l in out] or [indent]

