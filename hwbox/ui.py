"""hwbox 终端渲染层：ANSI 上色、宽度安全的表格与面板、整屏框架。"""

import os
import re
import sys
import shutil

from .util import dwidth, dtrunc

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# 颜色码（16 色，兼容各种终端）
RESET = "\x1b[0m"


class C:
    """语义化颜色。"" """
    title = "1;36"      # 亮青 标题
    head = "1;37"       # 白   表头
    key = "36"          # 青   键
    val = "97"          # 亮白 值
    mute = "90"         # 灰   次要
    dim = "2"           # 暗
    ok = "92"           # 绿
    warn = "93"         # 黄
    bad = "91"          # 红
    accent = "1;35"     # 品红
    blue = "94"
    sel = "1;30;46"     # 选中：黑字青底
    bar_ok = "42"
    bar_warn = "43"
    bar_bad = "41"
    bar_blue = "44"
    bar_empty = "100"


# 是否启用颜色（非 tty / NO_COLOR / --plain 时关闭）
_use_color = True


def set_color(on):
    global _use_color
    _use_color = bool(on)


def color_on():
    return _use_color


def paint(s, code):
    """给文本上色。code 为 None 时原样返回。"""
    if not _use_color or not code or not s:
        return str(s)
    return "\x1b[%sm%s%s" % (code, s, RESET)


def strip_ansi(s):
    return _ANSI.sub("", str(s))


def clip(s, width):
    """把一行裁到指定显示宽度。放得下就原样返回（保留颜色），否则去掉颜色再截断。"""
    if swidth(s) <= width:
        return s
    return dtrunc(strip_ansi(s), width)


def swidth(s):
    """去掉 ANSI 后的显示宽度。"""
    return dwidth(strip_ansi(s))


def spad(s, width, align="l"):
    """按可见宽度补齐。"""
    gap = width - swidth(s)
    if gap <= 0:
        return s
    if align == "r":
        return " " * gap + s
    if align == "c":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def strunc(s, width, ellipsis="…"):
    """按可见宽度截断，保留 ANSI 前缀。简单起见：先剥色再截再上色不可行，
    这里按原串逐字符截断，遇到转义序列整段跳过。"""
    if swidth(s) <= width:
        return s
    ew = dwidth(ellipsis)
    out, w, i = [], 0, 0
    n = len(s)
    while i < n:
        m = _ANSI.match(s, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        ch = s[i]
        cw = dwidth(ch)
        if w + cw > width - ew:
            break
        out.append(ch)
        w += cw
        i += 1
    out.append(RESET if _use_color else "")
    return "".join(out) + ellipsis


def fit(s, width, align="l"):
    """截断 + 补齐到正好 width 可见列。"""
    return spad(strunc(s, width), width, align)


# ============================================================
#  基础图形组件
# ============================================================
def bar(pct, width=20, color=None):
    """方块进度条。pct 0-100。"""
    pct = max(0.0, min(100.0, float(pct or 0)))
    filled = int(round(pct / 100.0 * width))
    if color is None:
        color = C.bar_ok if pct < 70 else (C.bar_warn if pct < 90 else C.bar_bad)
    solid = "█" * filled
    empty = "░" * (width - filled)
    return paint(solid, color) + paint(empty, C.bar_empty)


def strip_bar(pct, width=20):
    """无颜色版本，用于 --plain。"""
    pct = max(0.0, min(100.0, float(pct or 0)))
    filled = int(round(pct / 100.0 * width))
    return "█" * filled + "░" * (width - filled)


def hr(width, ch="─", color=None):
    return paint(ch * max(0, width), color or C.dim)


def hline_chars(width, left="├", mid="┼", right="┤", ch="─"):
    return left + ch * max(0, width - 2) + right


# ============================================================
#  表格
# ============================================================
class Col(object):
    """列定义：标题、对齐、最小宽度、是否吸收富余宽度。"""

    def __init__(self, title, align="l", minw=None, weight=1.0, color=None, flex=False):
        self.title = title
        self.align = align
        self.minw = minw if minw is not None else max(4, dwidth(title))
        self.weight = weight
        self.color = color
        self.flex = flex


def _cell_width(cell):
    if isinstance(cell, tuple):
        cell = cell[0]
    return swidth(str(cell)) if _use_color else dwidth(str(cell))


def _calc_widths(cols, rows, total):
    """列宽：优先保持内容自然宽度，富余与亏空都只由 flex 列承担。

    返回 (widths, 实际总宽)。

    压缩时同样只压 flex 列，固定列保持最小宽度。早先的写法把亏空按比例
    平摊给所有列，结果「√」这种 1 格宽的标记列被撑到十几格，表头看上去
    像多出一列空白，整张表右移一截（工具列表在窄终端下就是这样）。
    """
    n = len(cols)
    gap = 2 * (n - 1)
    natural = []
    for i, col in enumerate(cols):
        w = dwidth(col.title)
        for r in rows:
            if i < len(r):
                w = max(w, _cell_width(r[i]))
        natural.append(max(w, col.minw))

    if total <= 0:
        return natural, sum(natural) + gap
    avail = max(n, total - gap)
    need = sum(natural)

    if need <= avail:
        extra = avail - need
        widths = list(natural)
        flex_idx = [i for i, c in enumerate(cols) if c.flex]
        if extra > 0 and flex_idx:
            tw = sum(cols[i].weight for i in flex_idx) or 1.0
            for i in flex_idx:
                widths[i] += int(extra * cols[i].weight / tw)
            widths[flex_idx[-1]] += avail - sum(widths)
        return widths, sum(widths) + gap

    # 需要压缩：固定列守住最小宽度，剩下的全给 flex 列
    mins = [max(1, c.minw) for c in cols]
    flex_idx = [i for i, c in enumerate(cols) if c.flex]
    if not flex_idx:
        flex_idx = [max(range(n), key=lambda i: mins[i])]
    fixed = [i for i in range(n) if i not in flex_idx]
    room = avail - sum(mins[i] for i in fixed)

    if room < 6 * len(flex_idx):
        # 窄到连弹性列都放不下：只能整体等比压缩
        total_min = sum(mins) or 1
        widths = [max(3, int(avail * m / float(total_min))) for m in mins]
        widths[-1] += avail - sum(widths)
        return widths, sum(widths) + gap

    widths = list(mins)
    tw = sum(cols[i].weight for i in flex_idx) or 1.0
    for i in flex_idx:
        widths[i] = max(6, int(room * cols[i].weight / tw))
    widths[flex_idx[-1]] += avail - sum(widths)
    return widths, sum(widths) + gap


def table(cols, rows, total_width, sep="  ", head_sep=True):
    """渲染表格，返回行列表。

    cols: Col 列表
    rows: 二维列表；单元格可以是 str 或 (text, color_code)
    """
    if not cols:
        return []
    widths, used = _calc_widths(cols, rows, total_width)
    lines = []

    head = [fit(paint(col.title, C.mute), widths[i], col.align)
            for i, col in enumerate(cols)]
    lines.append(sep.join(head).rstrip())
    if head_sep:
        lines.append(paint("─" * used, C.dim))

    if not rows:
        lines.append(paint(fit("（无数据）", used, "c"), C.dim))
        return lines

    for r in rows:
        cells = []
        for i in range(len(cols)):
            raw = r[i] if i < len(r) else ""
            if isinstance(raw, tuple):
                text, code = raw[0], raw[1]
                code = code if code is not None else cols[i].color
            else:
                text, code = raw, cols[i].color
            text = "" if text is None else str(text)
            cells.append(fit(paint(text, code) if code else text, widths[i], cols[i].align))
        lines.append(sep.join(cells).rstrip() if not _use_color else sep.join(cells))
    return lines


# ============================================================
#  键值对区块
# ============================================================
def kv_rows(pairs, width, key_w=None, gap=2):
    """两列表格风格：键 值。返回行列表。"""
    if not pairs:
        return [paint("（无数据）", C.dim)]
    if key_w is None:
        key_w = max(dwidth(str(k)) for k, _ in pairs if k) + 1
    out = []
    for k, v in pairs:
        if isinstance(v, tuple):
            v, code = v
        else:
            code = None
        kk = fit(paint(str(k), C.mute), key_w)
        vv = paint(str(v), code or C.val)
        out.append(kk + " " * gap + strunc(vv, max(1, width - key_w - gap)))
    return out


def section(title, width, color=None):
    """小节标题： ▌标题 ─────── """
    t = paint("▌", color or C.title) + paint(" " + title + " ", C.head)
    tw = swidth(t)
    rest = width - tw
    if rest > 0:
        return t + paint("─" * rest, C.dim)
    return strunc(t, width)


# ============================================================
#  整屏框架
# ============================================================
class Screen(object):
    """负责输出整屏：标题栏 + 左侧导航 + 右侧内容 + 状态栏。"""

    def __init__(self, nav_width=20):
        self.nav_width = nav_width

    def size(self):
        s = shutil.get_terminal_size((100, 32))
        return max(60, s.columns), max(16, s.lines)

    def clear(self):
        if _use_color and sys.stdout.isatty():
            sys.stdout.write("\x1b[H\x1b[2J")
        else:
            sys.stdout.write("\n" * 2)

    def render(self, title, subtitle, nav, active, content, footer, scroll=0, hint=""):
        """渲染整屏并输出。

        nav: [(key, label), ...]  或 [("section", "检测")]
        active: 当前选中的 nav 索引（按可选项计数）
        content: 行列表（右侧内容，不含边框）
        """
        W, H = self.size()
        nw = self.nav_width
        right_w = W - nw - 3          # 左边框1 + 分隔1 + 右边框1

        out = []

        # ── 顶部标题栏 ──
        brand = " " + paint("hwbox", C.title) + paint("  " + subtitle, C.mute)
        out.append(paint(fit("", W), C.dim) if False else self._top_bar(title, W))

        # ── 主体：左导航 + 右内容 ──
        body_h = H - 3                 # 减去顶栏、底栏、两行空隙
        nav_lines = self._nav_block(nav, active, nw, body_h)
        content_lines = self._content_block(content, right_w, body_h, scroll)

        out.append(paint("│", C.dim) + paint(fit(" 导航", nw), C.mute) +
                   paint("│", C.dim) + paint(" " + fit(self._crumb(title), right_w - 1), C.mute) +
                   paint("│", C.dim))
        for i in range(body_h):
            left = nav_lines[i] if i < len(nav_lines) else ""
            right = content_lines[i] if i < len(content_lines) else ""
            out.append(paint("│", C.dim) + fit(left, nw) +
                       paint("│", C.dim) + " " + fit(right, right_w - 1) +
                       paint("│", C.dim))

        # ── 底部状态栏 ──
        f = paint(" " + footer, C.mute)
        left_txt = strunc(f, W - swidth(hint) - 2)
        out.append(paint("└" + "─" * nw + "┴" + "─" * right_w + "┘", C.dim))
        out.append(spad(left_txt, W - swidth(hint)) + paint(hint, C.dim))

        sys.stdout.write("\n".join(out) + "\n")
        sys.stdout.flush()

    def _top_bar(self, title, W):
        left = " " + paint("◆ hwbox", C.title) + paint("  Linux 硬件工具箱", C.mute)
        right = paint(title + " ", C.head)
        gap = W - swidth(left) - swidth(right)
        return left + " " * max(1, gap) + right

    def _crumb(self, title):
        return title

    def _nav_block(self, nav, active, nw, height):
        """左侧导航：分组标题 + 可选项。"""
        lines = []
        idx = 0
        for item in nav:
            if item[0] == "section":
                if lines:
                    lines.append("")
                lines.append(paint(fit(" " + item[1], nw), C.mute))
                continue
            key, label = item[0], item[1]
            selected = (idx == active)
            idx += 1
            if selected:
                lines.append(paint(fit(" ▸ " + label, nw), C.sel))
            else:
                lines.append(" " + fit(label, nw - 1))
            if len(lines) >= height:
                break
        return lines

    def _content_block(self, content, width, height, scroll):
        cw = width - 1
        # 每行先按内容区宽度截断，再补齐
        norm = [fit(line, cw) for line in content]
        if len(norm) > height:
            norm = norm[scroll:scroll + height]
        return norm


def visible_items(nav):
    """导航中可选项数量。"""
    return sum(1 for x in nav if x[0] != "section")
