"""hwbox 各页面的渲染逻辑。每个函数返回行列表（不含外框）。"""

import os
import time

from . import bench as B
from . import collect as COL
from . import disk as DK
from . import health as HEALTH
from . import tools as TL
from . import util as U
from . import ui as UI
from .ui import C as T, bar, kv_rows, section, table, Col, paint, fit, swidth


LEVEL_COLOR = {"ok": T.ok, "warn": T.warn, "bad": T.bad,
               "blue": T.blue, "mute": T.mute, "unknown": T.mute}


def _mark(level):
    """状态符号。用 SimSun 一定有的字形，避免豆腐块。"""
    return {"ok": ("√", T.ok), "warn": ("!", T.warn), "bad": ("×", T.bad)}.get(
        level, ("·", T.mute))


def _gap(n=1):
    return [""] * n


def _para(text, w, code, indent=" "):
    """说明文字按显示宽度折行，续行与首行同缩进。

    优先在空格处断行：中文段落两者没差别，但句子里带
    「hwbox --authorize」这种命令时，按字符硬切会把它劈成两半。
    """
    plain = UI.strip_ansi(str(text)).strip()
    body = max(8, w - U.dwidth(indent))
    return [paint(indent + ln, code) for ln in U.wrap_mixed(plain, body)]


# ============================================================
#  概览
# ============================================================
def overview(w):
    L = []
    osn = COL.os_pretty()
    ker = COL.kernel()
    arch = COL.arch()
    host = COL.hostname()
    up = COL.uptime()
    la = COL.loadavg()
    virt, vtype = COL.virtualization()
    bd = COL.board_info()
    cpu = COL.cpu_info()
    mem = COL.mem_info()
    disks = DK.list_disks()
    gpus = COL.gpu_list()
    ct = COL.cpu_temp()

    # 系统
    L += [section("系统", w, T.title)]
    rows = [("主机名", host), ("操作系统", osn), ("内核版本", ker), ("架构", arch)]
    if bd.get("product"):
        vendor = bd.get("vendor", "")
        model = "%s %s" % (vendor, bd["product"]) if vendor else bd["product"]
        rows.append(("设备型号", model.strip()))
    if bd.get("board"):
        rows.append(("主板", "%s %s" % (bd.get("board_vendor", ""), bd["board"])))
    if bd.get("bios"):
        rows.append(("BIOS", "%s %s (%s)" % (bd.get("bios_vendor", ""), bd["bios"],
                                             bd.get("bios_date", ""))))
    if virt:
        rows.append(("虚拟化", (vtype or "是", T.warn)))
    rows.append(("运行时间", U.fmt_dur(up)))
    if la:
        rows.append(("平均负载", "%s  %s  %s   %s" % (la["1"], la["5"], la["15"],
                                                 paint("(" + la["running"] + ")", T.mute))))
    L += kv_rows(rows, w)
    L += _gap()

    # 核心配置
    L += [section("核心配置", w, T.title)]
    LW = 12                       # 标签列宽，续行按同宽留白
    soft = paint(" " * LW, T.mute)

    def _item(label, text, code=None):
        """标签 + 值；值放不下时按显示宽度折行，续行与标签同宽留白。"""
        head = paint(U.dfit(label, LW), T.mute)
        parts = U.wrap_words(UI.strip_ansi(str(text)), max(8, w - LW))
        L.append(head + paint(parts[0], code))
        for extra in parts[1:]:
            L.append(soft + paint(extra, code))

    cpu_name = cpu.get("model") or "未知"
    if (cpu.get("sockets") or 1) > 1:
        cpu_name = "%d × %s" % (cpu["sockets"], cpu_name)
    _item("处理器", cpu_name, T.val)
    topo = "%s 核 / %s 线程" % (cpu.get("cores"), cpu.get("threads"))
    if (cpu.get("sockets") or 1) > 1 and cpu.get("cores_per_socket"):
        topo += "   %d 路 × %s 核" % (cpu["sockets"], cpu["cores_per_socket"])
    L.append(soft + "%s   %s" % (topo, U.fmt_hz(COL.cpu_freq_now())))
    total_mem = mem.get("total")
    if total_mem:
        used_pct = (mem["used"] or 0) * 100.0 / total_mem
        _item("内存", "%s   已用 %s (%.0f%%)" % (U.fmt_bytes(total_mem),
                                                U.fmt_bytes(mem.get("used")), used_pct))
    if disks:
        total_sz = sum(d["size"] for d in disks)
        _item("存储", "%d 块设备   合计 %s" % (len(disks), U.fmt_bytes(total_sz)))
        # 窄终端放不下「容量 + 进度条」时，只留容量，型号列再挤一点
        tail = 11 + 2 + 10 + 5
        mw = w - LW - 10 - tail
        show_bar = True
        if mw < 12:
            tail, mw, show_bar = 11, w - LW - 10 - 11, False
        mw = max(6, mw)
        for d in disks:
            mu = DK.usage(DK.primary_mount(d["node"]))
            line = soft
            line += paint(U.dfit(d["node"], 9), T.key) + " "
            line += U.dfit("%s %s" % (d["model"], d["media"]), mw)
            if mu:
                line += U.dfit(U.fmt_bytes(mu["total"]), 11, "r")
                if show_bar:
                    line += "  " + _mini_bar(mu["pct"], 10)
                    line += U.dfit("%.0f%%" % mu["pct"], 5, "r")
            L.append(line)
    if gpus:
        if len(gpus) == 1:
            _item("显卡", U.dtrunc(gpus[0]["name"], w - LW))
        else:
            _item("显卡", "%d 个显示适配器" % len(gpus))
            for g in gpus:
                L.append(soft + paint(U.dtrunc("  " + g["name"], w - LW), T.mute))
    L += _gap()

    # 健康
    L += [section("健康评估", w, T.title)]
    for level, text in _health(disks, ct, mem, up):
        mk, mc = _mark(level)
        L.append(paint(" " + mk + " ", mc) + text)

    L += _gap()
    L.append(paint(" 提示：按 ↑↓ 切换页面，r 刷新，q 退出", T.dim))
    L += _para("外部工具跟着部件走：处理器 / 内存 / 磁盘 / 显卡 / 网络各页末尾就是该部件的工具，"
               "整套基准与系统级剖析在「综合测试」页。", w, T.dim)
    return L


def _mini_bar(pct, width=10):
    pct = max(0.0, min(100.0, float(pct or 0)))
    filled = int(round(pct / 100.0 * width))
    color = T.bar_ok if pct < 70 else (T.bar_warn if pct < 90 else T.bar_bad)
    return paint("█" * filled, color) + paint("░" * (width - filled), T.bar_empty)


def _health(disks, cpu_temp, mem, uptime):
    """健康检查结果 [(level, text)]，判定逻辑与图形界面共用 health 模块。"""
    items = HEALTH.evaluate(disks=disks, mem=mem, cpu_temp=cpu_temp)
    return [(i["level"], i["text"]) for i in items]


def cpu(w):
    L = []
    c = COL.cpu_info()
    usage = COL.cpu_usage()
    temp = COL.cpu_temp()
    now = COL.cpu_freq_now()
    mx = COL.cpu_freq_max()
    caches = COL.cpu_caches()

    L += [section("规格", w)]
    topo = "%s 核 / %s 线程" % (c.get("cores"), c.get("threads"))
    sockets = c.get("sockets") or 1
    if sockets > 1:
        topo += "（%d 路" % sockets
        if c.get("cores_per_socket"):
            topo += " × %s 核" % c["cores_per_socket"]
        topo += "）"
    rows = [("型号", c.get("model") or "未知"),
            ("厂商", c.get("vendor") or "—"),
            ("路数", "%d 路" % sockets if sockets > 1 else "单路"),
            ("核心 / 线程", topo),
            ("架构", c.get("arch") or "—")]
    if now:
        s = U.fmt_hz(now)
        if mx:
            s += paint("  （上限 %s）" % U.fmt_hz(mx), T.mute)
        rows.append(("当前频率", s))
    if c.get("cache"):
        rows.append(("缓存", c["cache"]))
    rows.append(("温度", ("%.0f °C" % temp, T.warn if temp and temp >= 70 else T.val)
                 if temp is not None else ("未暴露", T.mute)))
    L += kv_rows(rows, w)
    L += _gap()

    # 多路服务器：每颗 CPU 单独列出来
    pkgs = c.get("packages") or []
    if sockets > 1 and len(pkgs) > 1:
        L += [section("每路处理器（%d 颗）" % len(pkgs), w)]
        prow = []
        for p in pkgs:
            mhz = p.get("mhz")
            prow.append(["CPU%s" % p.get("id", "?"),
                         U.dtrunc(p.get("model") or "—", max(12, w - 38)),
                         str(p.get("cores") or "—"),
                         str(p.get("threads") or "—"),
                         U.fmt_hz(mhz * 1e6) if mhz else "—"])
        L += table([Col("路"), Col("型号", flex=True), Col("核", "r"),
                    Col("线程", "r"), Col("频率", "r")], prow, w)
        L += _gap()

    # 缓存层级
    if caches:
        L += [section("缓存层级", w)]
        crow = []
        for lvl, typ, size in caches:
            crow.append(["L%d" % lvl, typ, size])
        L += table([Col("层级"), Col("类型"), Col("容量", "r")], crow, w)
        L += _gap()

    # 实时负载
    L += [section("实时负载", w)]
    # 第一次取样没有上一次的差值，usage 是 None：这一行照样画，写「—」，
    # 不然刚进页面时整行消失，看着像少了东西
    L.append(paint(" 总占用  ", T.mute) + bar(usage or 0, max(12, w - 32)) +
             "  %s" % paint("—" if usage is None else "%.1f%%" % usage, T.head))
    cores = COL.per_core_usage()
    if cores:
        ncol = 2 if w >= 70 else 1
        cellw = (w - 4) // ncol
        barlen = max(8, cellw - 18)
        for i in range(0, len(cores), ncol):
            line = ""
            for j in range(ncol):
                k = i + j
                if k >= len(cores):
                    break
                v = cores[k]
                line += paint("%3d " % k, T.mute) + bar(v, barlen) + \
                        paint(" %5.1f%%" % v, T.val)
                if j < ncol - 1:
                    line += "  "
            L.append(line)
    else:
        L.append(paint(" 无实时负载数据", T.mute))
    L += _gap()

    # 指令集
    flags = c.get("flags") or []
    if flags:
        L += [section("指令集与特性（共 %d 项）" % len(flags), w)]
        key_sets = ["sse4_2", "avx", "avx2", "avx512f", "avx512_vnni", "aes",
                    "sha_ni", "vmx", "smep", "fma", "bmi2", "rdrand", "pdpe1gb",
                    "xsave", "f16c", "vaes"]
        present = [f for f in key_sets if f in flags]
        if present:
            # 按宽度折行
            line = " "
            for f in present:
                tag = f.upper()
                if U.dwidth(line) + U.dwidth(tag) + 2 > w - 1:
                    L.append(line)
                    line = " "
                line += paint(tag, T.ok) + "  "
            if line.strip():
                L.append(line)
        missing = [f.upper() for f in ("avx2", "avx512f", "aes", "sha_ni") if f not in flags]
        L.append("")
        note = " 完整列表共 %d 项，导出报告时逐项列出" % len(flags)
        if missing:
            note += "；缺 " + " ".join(missing)
        L.append(paint(note, T.dim))
    try:
        procs = COL.top_procs(8)
    except Exception:
        procs = []
    if procs:
        L += _gap()
        L += [section("占用最高的进程", w)]
        rows = [[str(p.get("pid") or "—"), "%s%%" % p.get("cpu", "—"),
                 "%s%%" % p.get("mem", "—"),
                 U.dtrunc(str(p.get("name") or ""), max(8, w - 30))] for p in procs]
        L += table([Col("PID", "r", minw=7), Col("CPU", "r", minw=6),
                    Col("内存", "r", minw=6), Col("名称", flex=True)], rows, w)
    L += related_tools("cpu", w)
    return L


# ============================================================
#  内存
# ============================================================
def memory(w):
    L = []
    L += _para("容量 / 占用读 /proc/meminfo，不需要 root。内存条明细要读 DMI，"
               "普通用户执行一次 hwbox --authorize 就能看。", w, T.dim)
    m = COL.mem_info()
    slots = COL.mem_slots()
    mods = [mo for mo in slots if mo.get("populated")] if slots else COL.mem_modules()

    total = m.get("total")
    used = m.get("used")
    avail = m.get("available")
    if total:
        pct = used * 100.0 / total
        L += [section("使用情况", w)]
        head_lbl = " 总容量  "
        tail = "    已用 %s   可用 %s" % (U.fmt_bytes(used), U.fmt_bytes(avail))
        if U.dwidth(head_lbl) + U.dwidth(U.fmt_bytes(total)) + U.dwidth(tail) > w:
            tail = "    已用 %s" % U.fmt_bytes(used)
        L.append(paint(head_lbl, T.mute) + paint(U.fmt_bytes(total), T.head) +
                 paint(tail, T.mute))
        L.append("")
        L.append(" " + bar(pct, max(20, min(60, w - 20))) + "  " +
                 paint("%.1f%%" % pct, T.head))
        L.append("")
        L += kv_rows([
            ("内核缓冲", U.fmt_bytes(m.get("buffers"))),
            ("页缓存", U.fmt_bytes(m.get("cached"))),
            ("空闲", U.fmt_bytes(m.get("free"))),
        ], w)
        L += _gap()

    st, su = m.get("swap_total"), m.get("swap_used")
    if st:
        L += [section("交换分区", w)]
        p = (su or 0) * 100.0 / st if st else 0
        L.append(" " + bar(p, max(20, min(60, w - 20))) + "  " +
                 "%s / %s" % (U.fmt_bytes(su), U.fmt_bytes(st)))
        L += _gap()

    if mods:
        L += [section("内存条（%d 条）" % len(mods), w)]
        rows = []
        for i, mo in enumerate(mods, 1):
            rows.append([
                mo.get("Locator", "—"),
                mo.get("Size", "—"),
                mo.get("Type", "—"),
                mo.get("Speed", mo.get("Configured Memory Speed", "—")),
                mo.get("Manufacturer", "—"),
                mo.get("Part Number", "—"),
                mo.get("Rank", "—"),
            ])
        L += table([Col("插槽"), Col("容量", "r"), Col("类型"), Col("频率"),
                    Col("厂商"), Col("型号"), Col("Rank")], rows, w)
        L += _gap()
        empty = [s for s in slots if not s.get("populated")]
        note = " 共 %d 条已插，总容量 %s" % (len(mods), U.fmt_bytes(total))
        if slots:
            note += "；插槽共 %d 个，空 %d 个" % (len(slots), len(empty))
        st = COL.mem_status()
        if st.get("source") == "cache" and st.get("ts"):
            note += "（缓存于 %s）" % time.strftime("%m-%d %H:%M",
                                                 time.localtime(st["ts"]))
        L.append(paint(note, T.mute))
        if empty:
            names = [s.get("Locator") or s.get("Bank Locator") or "?" for s in empty]
            tail = "、".join(names[:8]) + ("…" if len(names) > 8 else "")
            L.append(paint(" 空槽：%s" % tail, T.dim))
    else:
        L += [section("内存条", w)]
        st = COL.mem_status()
        if not U.have("dmidecode"):
            L.append(paint(" 未安装 dmidecode，读不到内存条信息", T.warn))
            L.append(paint(" 装一下即可：sudo apt install dmidecode", T.mute))
        elif st.get("need_auth"):
            L.append(paint(" 读 DMI 需要 root 权限", T.warn))
            L.append(paint(" 执行一次 hwbox --authorize 即可", T.key))
        else:
            L.append(paint(" 这台机器没提供 DMI 内存表（虚拟机/容器常见）", T.mute))
    L += related_tools("memory", w)
    return L


# ============================================================
#  磁盘
# ============================================================
def disk(w, sel=0, task=None):
    L = []
    disks = DK.list_disks()
    if not disks:
        return [paint(" 未检测到物理磁盘", T.warn),
                paint(" 若在容器内运行，/sys/block 可能被屏蔽", T.mute)]

    # 设备表
    L += [section("块设备（%d）" % len(disks), w)]
    rows = []
    for i, d in enumerate(disks):
        name = d["node"]
        if i == sel:
            name = paint("▸ " + name, T.title)
        else:
            name = "  " + name
        rows.append([name, U.fmt_bytes(d["size"]), d["media"], d["bus"],
                     d["model"]])
    L += table([Col("设备"), Col("容量", "r"), Col("介质"), Col("接口", minw=6),
                Col("型号", flex=True)], rows, w)
    L += _gap()

    sel = max(0, min(sel, len(disks) - 1))
    d = disks[sel]
    dev = d["node"]

    # 选中设备详情
    L += [section("%s 详情" % dev, w)]
    mount = DK.primary_mount(dev)
    u = DK.usage(mount)
    rows = [("型号", d["model"]),
            ("序列号", d.get("serial") or "—"),
            ("固件", d.get("rev") or "—"),
            ("容量", U.fmt_bytes(d["size"])),
            ("介质", "%s / %s" % (d["media"], d["bus"]))]
    if mount and u:
        rows.append(("挂载点", "%s   已用 %s / %s" % (mount, U.fmt_bytes(u["used"]),
                                                   U.fmt_bytes(u["total"]))))
    L += kv_rows(rows, w)
    if u:
        L.append("")
        L.append(" " + bar(u["pct"], max(20, min(60, w - 20))) + "  " +
                 paint("%.1f%%" % u["pct"], T.head))
    L += _gap()

    # SMART
    s = DK.smart(dev)
    lvl, msg = DK.smart_verdict(s)
    mk, mc = _mark(lvl)
    hd = paint("SMART  ", T.mute) + paint(mk + " ", mc) + paint(msg, mc)
    if s.get("health") and s["health"] != "未知":
        hd += paint("   [%s]" % s["health"], T.ok if s["health"] == "PASSED" else T.bad)
    L.append(hd)

    if not s.get("error"):
        chips = []
        if s.get("temp") is not None:
            tc = T.ok
            if s["temp"] >= 60:
                tc = T.bad
            elif s["temp"] >= 50:
                tc = T.warn
            chips.append(("温度", paint("%d°C" % s["temp"], tc)))
        if s.get("power_on_hours") is not None:
            ph = s["power_on_hours"]
            chips.append(("通电", "%s 小时 (%.1f 年)" % (U.fmt_num(ph), ph / 8760.0)))
        if s.get("power_cycles") is not None:
            chips.append(("启停", "%s 次" % U.fmt_num(s["power_cycles"])))
        if s.get("wear") is not None:
            chips.append(("寿命消耗", "%s%%" % s["wear"]))
        if s.get("reallocated") not in (None, 0):
            chips.append(("重映射扇区", (str(s["reallocated"]), T.bad)))
        if s.get("pending") not in (None, 0):
            chips.append(("待映射扇区", (str(s["pending"]), T.bad)))
        if chips:
            L.append("")
            line = ""
            for k, v in chips:
                if isinstance(v, tuple):
                    v = paint(v[0], v[1])
                piece = paint(k + " ", T.mute) + str(v) + "   "
                if swidth(line + piece) > w - 2:
                    L.append(" " + line)
                    line = ""
                line += piece
            if line:
                L.append(" " + line)

        attrs = s.get("attrs") or []
        if attrs:
            L.append("")
            items = []
            for a in attrs[:12]:
                raw = a.get("raw")
                val = a.get("value")
                line = (U.dfit(str(a["name"]), 24) + " " +
                        U.dfit(str(val) if val is not None else "—", 6, "r"))
                if raw not in (None, ""):
                    line += "  " + str(raw)
                items.append(line)
            ncol = 2 if w >= 96 else 1
            if ncol == 2:
                half = (len(items) + 1) // 2
                for i in range(half):
                    left = items[i]
                    right = items[i + half] if i + half < len(items) else ""
                    L.append(" " + left + "    " + right)
            else:
                for it in items:
                    L.append(" " + it)
            if len(attrs) > 12:
                L.append(paint("  …另有 %d 项属性" % (len(attrs) - 12), T.dim))
    else:
        L.append("")
        if s.get("need_auth"):
            # error 字段本身就是「需要授权」，别再重复打印一遍
            L.append(paint("  SMART 要直接跟盘通信，读它要 root 权限", T.warn))
            L.append(paint("  执行一次 hwbox --authorize，之后普通用户也能看", T.key))
        else:
            L.append(paint("  " + str(s.get("error") or "读取失败"), T.warn))
            if not U.is_root():
                L.append(paint("  非 root 权限无法读取 SMART，试试：sudo hwbox", T.mute))

    L += _gap()

    # 分区
    parts = DK.partitions(dev)
    L += [section("分区（%d）" % len(parts), w)]
    if parts:
        rows = [[p["name"], U.fmt_bytes(p["size"]), p["fstype"], p["label"] or "—",
                 p["mount"] or paint("未挂载", T.mute)] for p in parts]
        L += table([Col("分区"), Col("容量", "r"), Col("文件系统"), Col("卷标"),
                    Col("挂载点", flex=True)], rows, w)
    else:
        L.append(paint("  没有分区表", T.mute))
    L += _gap()

    # 内置磁盘测速（顺序读写 + 4K 随机），跟网页版磁盘页同一套 bench 口径
    L += [section("磁盘测速（%s）" % dev, w)]
    mine = bool(task and task.get("kind") == "speed")
    if mine and task.get("running"):
        pct = task.get("pct")
        L.append(paint(" ● 测速中：", T.warn) +
                 paint(str(task.get("progress") or "准备中…"), T.head))
        if pct is not None:
            L.append(" " + bar(max(0.0, min(1.0, float(pct))) * 100,
                               max(18, min(46, w - 18))) +
                     paint("  %d%%" % int(float(pct) * 100), T.head))
        L.append(paint(" 按 x 可终止", T.dim))
    elif mine and task.get("error"):
        L.append(paint(" 测速失败：" + str(task["error"]), T.bad))
        L.append(paint(" 按 Enter 重试", T.head))
    elif mine and task.get("cancelled"):
        L.append(paint(" ■ 已终止测速（未跑完）", T.warn))
        L.append(paint(" 按 Enter 重试", T.head))
    elif mine and isinstance(task.get("result"), dict):
        _disk_speed_block(L, task["result"], w)
    else:
        try:
            from . import state as ST
            last = ST.result_for("speed")
        except Exception:
            last = None
        if last and isinstance(last.get("data"), dict):
            L.append(paint(" 最近一次测速（%s）：" % (last.get("time") or ""), T.mute))
            _disk_speed_block(L, last["data"], w, compact=True)
        else:
            L.append(paint(" 按 Enter 对选中磁盘做测速（顺序 64 MB + 4K 随机 32 MB，只写临时文件）",
                           T.mute))
        L.append(paint(" 测速会在选定磁盘的可写目录写临时文件，测完自动清理", T.dim))
    L += related_tools("disk", w)
    return L


def _disk_speed_block(L, res, w, compact=False):
    """磁盘测速结果：顺序读写 MB/s、4K 随机读写 IOPS、得分。"""
    seq = res.get("seq") or {}
    rnd = res.get("rand") or {}
    if res.get("node") and not compact:
        L.append(paint(" 设备 %s  挂载 %s  目录 %s" % (
            res.get("node") or "—", res.get("mount") or "—", res.get("dir") or "—"), T.dim))
    err = seq.get("error") or rnd.get("error")
    if err:
        L.append(paint(" 测速错误：" + str(err), T.bad))
    pairs = [
        ("顺序读", "%.0f MB/s" % seq["read"] if seq.get("read") else "—"),
        ("顺序写", "%.0f MB/s" % seq["write"] if seq.get("write") else "—"),
        ("4K 随机读", "%.0f IOPS" % rnd["read_iops"] if rnd.get("read_iops") else "—"),
        ("4K 随机写", "%.0f IOPS" % rnd["write_iops"] if rnd.get("write_iops") else "—"),
    ]
    if res.get("score") is not None:
        pairs.append(("得分", "%s 分" % res["score"]))
    # 两列排开，窄屏单列
    if w >= 68:
        for i in range(0, len(pairs), 2):
            left = pairs[i]
            right = pairs[i + 1] if i + 1 < len(pairs) else None
            line = paint(" " + U.dfit(left[0], 10), T.mute) + paint(left[1], T.head)
            if right:
                line += paint("    " + U.dfit(right[0], 10), T.mute) + paint(right[1], T.head)
            L.append(line)
    else:
        for k, v in pairs:
            L.append(paint(" " + U.dfit(k, 10), T.mute) + paint(v, T.head))


# ============================================================
#  显卡
# ============================================================
def gpu(w):
    L = []
    lst = COL.gpu_list()
    nv = COL.gpu_nvidia()
    if not lst and not nv:
        return [section("显卡", w),
                paint(" 未发现独立显卡", T.mute),
                "",
                paint(" 服务器常见情况：机型只带 BMC 集显，或未装 lspci", T.dim),
                paint(" 安装 pciutils 后可读取：sudo apt install pciutils", T.dim)]
    L += [section("PCI 显示设备（%d）" % len(lst), w)]
    rows = [[g.get("slot", "—"), U.dtrunc(g.get("name", "—"), w - 22),
             g.get("pci_id", "—")] for g in lst]
    L += table([Col("PCI 地址", minw=12), Col("设备"), Col("ID", minw=10)], rows, w)
    L += _gap()

    if nv:
        L += [section("NVIDIA 状态（%d 块）" % len(nv), w)]
        nrow = []
        for i, g in enumerate(nv):
            mem = g.get("mem")
            try:
                mem = U.fmt_bytes(int(float(mem)) * 1024 * 1024)
            except (TypeError, ValueError):
                mem = "—"
            nrow.append([
                str(g.get("index", i)),
                U.dtrunc(g.get("name", "—"), max(12, w - 42)),
                mem,
                ("%s °C" % g["temp"]) if g.get("temp") else "—",
                ("%s %%" % g["util"]) if g.get("util") else "—",
            ])
        L += table([Col("#"), Col("型号", flex=True), Col("显存", "r"),
                    Col("温度", "r"), Col("利用率", "r")], nrow, w)
        drivers = sorted({g.get("driver", "") for g in nv if g.get("driver")})
        if drivers:
            L += _gap()
            L.append(paint(" 驱动版本：" + "、".join(drivers), T.mute))
    else:
        L += [section("驱动", w)]
        L.append(paint(" 未检测到 NVIDIA 驱动（nvidia-smi 不可用）", T.mute))

    # ── DCGM 指标 / 内置 NVML 直采 ──
    try:
        from . import dcgm as DCGM
        dc = DCGM.sample()
    except Exception as e:
        dc = {"installed": False, "ready": False, "error": str(e), "gpus": []}
    L += _gap()
    if dc.get("installed") and dc.get("ready") and dc.get("gpus"):
        L += [section("DCGM 指标 / NVML 直采（%d 块）" % len(dc["gpus"]), w)]
        drow = []
        warn_notes = []
        for i, g in enumerate(dc["gpus"]):
            gid = g.get("gpu", i)
            temp, power, util = g.get("temp"), g.get("power"), g.get("gpu_util")
            used, total = g.get("mem_used"), g.get("mem_total")
            mem = ("%.1f / %.1f GB" % (used / 1024.0, total / 1024.0)
                   if used is not None and total is not None else "—")
            replay = g.get("replay")
            lg, lw = g.get("link_gen"), g.get("link_width")
            mlg, mlw = g.get("max_link_gen"), g.get("max_link_width")
            if lg and lw:
                link_txt = "Gen%s x%s" % (lg, lw)
                if mlw and lw < mlw:
                    warn_notes.append("GPU%s PCIe 链路宽度 x%s < 上限 x%s" % (gid, lw, mlw))
                    link = (link_txt, T.warn)
                elif mlg and lg < mlg:
                    link = (link_txt, T.warn)
                else:
                    link = (link_txt, T.ok)
            else:
                link = ("—", T.mute)
            if replay is not None and replay > 0:
                warn_notes.append("GPU%s PCIe Replay 计数为 %s（持续增长需查链路）" % (gid, replay))
            rep_cell = ("—", T.mute)
            if replay is not None:
                rep_cell = (str(replay), T.warn if replay else None)
            drow.append([
                str(gid),
                ("%s °C" % temp) if temp is not None else "—",
                ("%.0f W" % power) if power is not None else "—",
                ("%s %%" % util) if util is not None else "—",
                mem, rep_cell, link,
            ])
        L += table([Col("#", "r", minw=2), Col("温度", "r", minw=7),
                    Col("功耗", "r", minw=7), Col("利用率", "r", minw=7),
                    Col("显存 用/总", "r", minw=15), Col("Replay", "r", minw=7),
                    Col("链路", minw=9)], drow, w)
        src = dc.get("source") or "dcgmi"
        note = " 数据源：%s" % src
        if dc.get("dcgm_error"):
            note += "（DCGM 未就绪：%s）" % dc["dcgm_error"]
        L.append(paint(note, T.dim))
        for msg in warn_notes[:4]:
            L.append(paint(" ! " + msg, T.warn))
    else:
        L += [section("DCGM / NVML", w)]
        L += _para(dc.get("error") or "未安装 DCGM，且内置 NVML 直采不可用", w, T.mute)

    # ── GPU PCIe 链路（sysfs，不依赖 DCGM） ──
    try:
        from . import pcie as PCIE
        gl = PCIE.topology().get("gpus") or []
    except Exception:
        gl = []
    if gl:
        L += _gap()
        L += [section("GPU PCIe 链路（%d）" % len(gl), w)]
        prow = []
        for d in gl:
            cur = "%s / x%s" % (d.get("link_speed") or "—", d.get("link_width") or "—")
            mx = "%s / x%s" % (d.get("max_speed") or "—", d.get("max_width") or "—")
            if d.get("degraded"):
                st = ("降级", T.bad)
            elif d.get("speed_reduced"):
                st = ("速率低（可能省电）", T.warn)
            elif d.get("has_link"):
                st = ("正常", T.ok)
            else:
                st = ("—", T.mute)
            rep = d.get("replay_timeout")
            rep_cell = ("—", T.mute)
            if rep is not None:
                rep_cell = (str(rep), T.warn if rep else None)
            prow.append([d.get("short") or d.get("bdf"), U.dtrunc(d.get("name") or "", 26),
                         cur, mx, rep_cell, st])
        L += table([Col("BDF", minw=8), Col("名称", flex=True),
                    Col("当前链路", minw=12), Col("上限", minw=12),
                    Col("AER Replay", "r", minw=6), Col("状态", minw=6)], prow, w)
    L += related_tools("gpu", w)
    return L


# ============================================================
#  网络
# ============================================================
def net(w, task=None):
    L = []
    ifaces = COL.net_ifaces()
    addrs = COL.net_addrs()
    if not ifaces:
        return [paint(" 未读取到网络接口", T.warn)]
    L += [section("网络接口（%d）" % len(ifaces), w)]
    rows = []
    for i in ifaces:
        a = addrs.get(i["name"], {})
        ip = ", ".join(a.get("ipv4", [])) or "—"
        up = i["state"] == "up"
        rows.append([
            i["name"],
            (i["state"].upper(), T.ok if up else T.mute),
            "%s Mb/s" % i["speed"] if i["speed"] else "—",
            ip,
            U.dtrunc(i["mac"], 17),
            U.fmt_bytes(i["rx"]) + " / " + U.fmt_bytes(i["tx"]),
        ])
    L += table([Col("接口"), Col("状态", minw=6), Col("速率", "r", minw=9),
                Col("IPv4", minw=14, flex=True), Col("MAC", minw=17),
                Col("累计 收/发", "r", minw=18)], rows, w)
    L += _gap()
    L += _para("说明：速率仅对有线网卡有效；虚拟接口无速率信息", w, T.dim)

    # 网卡 PCIe 链路
    try:
        from . import pcie as PCIE
        topo = PCIE.topology()
        pmap = PCIE.iface_pci_map()
        by_bdf = {x["bdf"]: x for x in topo.get("devices") or []}
    except Exception:
        pmap, by_bdf = {}, {}
    links = []
    for i in ifaces:
        bdf = pmap.get(i["name"], "")
        d = by_bdf.get(bdf)
        if not d:
            continue
        if d.get("degraded"):
            st = ("降级", T.bad)
        elif d.get("speed_reduced"):
            st = ("速率低", T.warn)
        else:
            st = ("正常", T.ok)
        links.append([i["name"], bdf,
                      "%s / x%s" % (d.get("link_speed") or "—", d.get("link_width") or "—"),
                      "%s / x%s" % (d.get("max_speed") or "—", d.get("max_width") or "—"), st])
    if links:
        L += _gap()
        L += [section("网卡 PCIe 链路（%d）" % len(links), w)]
        L += table([Col("接口", minw=8), Col("BDF", minw=8), Col("当前链路", minw=12),
                    Col("上限", minw=12), Col("状态", minw=6)], links, w)

    # 内置网卡打流测速
    L += _gap()
    L += [section("内置网卡测速（TCP 打流）", w)]
    mine = bool(task and task.get("kind") == "nic")
    if mine and task.get("running"):
        L.append(paint(" ● 测速中：", T.warn) +
                 paint(str(task.get("progress") or "连接对端…"), T.head))
        L.append(paint(" 按 x 可终止（对端需运行 hwbox --bw-server）", T.dim))
    elif mine and task.get("error"):
        L.append(paint(" 测速失败：" + str(task["error"]), T.bad))
        L.append(paint(" 请确认对端已运行 hwbox --bw-server，端口未被防火墙拦截", T.dim))
    elif mine and task.get("cancelled"):
        L.append(paint(" ■ 已终止测速（未跑完）", T.warn))
    elif mine and isinstance(task.get("result"), dict):
        _nic_result_block(L, task["result"], w)
    else:
        try:
            from . import state as ST
            last = ST.result_for("nic")
        except Exception:
            last = None
        if last and isinstance(last.get("data"), dict):
            L.append(paint(" 最近一次测速（%s）：" % (last.get("time") or ""), T.mute))
            _nic_result_block(L, last["data"], w)
        else:
            L.append(paint(" 按 Enter 输入对端 host[:port] 开始测速（另需一台机器运行 hwbox --bw-server）",
                           T.head))
            L.append(paint(" 同机可输入 127.0.0.1 测回环（不代表物理链路性能）", T.dim))
    L += related_tools("net", w)
    return L


def _nic_result_block(L, res, w):
    """内置网卡测速结果。"""
    if res.get("error") and not res.get("gbps"):
        L.append(paint(" 测速失败：" + str(res["error"]), T.bad))
        return
    pairs = [
        ("吞吐", "%.2f Gbps" % float(res.get("gbps") or 0)),
        ("发送速率", "%.0f MB/s" % float(res.get("mb_s") or 0)),
        ("发送量", U.fmt_bytes(res.get("bytes") or 0)),
        ("时长", "%s 秒" % res.get("seconds", "—")),
        ("对端", "%s:%s" % (res.get("host", "—"), res.get("port", "—"))),
        ("连接耗时", "%s ms" % (res.get("connect_ms", "—"))),
    ]
    for i in range(0, len(pairs), 2):
        left = pairs[i]
        right = pairs[i + 1] if i + 1 < len(pairs) else None
        line = paint(" " + U.dfit(left[0], 8), T.mute) + paint(left[1], T.head)
        if right:
            line += paint("    " + U.dfit(right[0], 8), T.mute) + paint(right[1], T.head)
        L.append(line)
    if res.get("error"):
        L.append(paint(" 中断：" + str(res["error"]), T.warn))
    if str(res.get("host") or "") in ("127.0.0.1", "localhost", "::1"):
        L.append(paint(" 注：对端是本机，测的是回环吞吐，不代表物理网卡/链路性能", T.dim))


# ============================================================
#  传感器
# ============================================================
def sensor(w):
    L = []
    lst = COL.hwmon_list()
    if not lst:
        return [paint(" 未读到任何 hwmon 传感器", T.warn),
                "",
                paint(" 加载内核模块后可读取：", T.mute),
                paint("   Intel: sudo modprobe coretemp", T.dim),
                paint("   AMD:   sudo modprobe k10temp", T.dim),
                paint(" 也可安装 lm-sensors 后执行 sudo sensors-detect", T.dim)]
    order = {"temp": 0, "fan": 1, "power": 2, "in": 3}
    kind_name = {"temp": "温度", "fan": "风扇", "power": "功耗", "in": "电压"}
    lst = sorted(lst, key=lambda x: (order.get(x["kind"], 9), x["chip"], x["label"]))

    L += [section("传感器（%d 项）" % len(lst), w)]
    rows = []
    for it in lst[:26]:
        v = it["value"]
        kind = it["kind"]
        if kind == "temp":
            code = T.bad if v >= 80 else (T.warn if v >= 65 else T.ok)
            vs = paint("%.1f" % v, code)
        elif kind == "fan":
            vs = paint("%.0f" % v, T.ok if v > 0 else T.mute)
        elif kind == "power":
            vs = paint("%.1f" % v, T.val)
        else:
            vs = paint("%.3f" % v, T.val)
        rows.append([kind_name.get(kind, kind), it["chip"], it["label"], vs, it["unit"]])
    L += table([Col("类型", minw=4), Col("芯片", minw=10), Col("标签", minw=8),
                Col("数值", "r", minw=8), Col("单位", minw=4)], rows, w)
    if len(lst) > 26:
        L.append(paint("  …另有 %d 项未显示" % (len(lst) - 26), T.dim))
    L += _gap()
    L += _para("温度 ≥65°C 标黄，≥80°C 标红；风扇为 0 视为停转", w, T.dim)
    L += _para("温度 / 占用监控工具（sensors、btop、nvtop、i7z）在「综合测试」页，"
               "显卡侧的在「显卡」页。", w, T.dim)
    return L


# ============================================================
#  跑分
# ============================================================
def bench_page(w, task=None):
    L = []
    L += [section("综合跑分", w)]
    L += _para("测试内容：处理器单核 / 多核吞吐、内存带宽、磁盘顺序读写", w, T.mute)
    L += _para("全部为本地计算与临时文件，不改系统配置，测完自动清理", w, T.dim)
    L.append("")

    mine = bool(task and task.get("kind") == "bench")
    running = bool(mine and task.get("running"))
    res = task.get("result") if mine and isinstance(task.get("result"), dict) else None

    if running:
        L.append(paint(" ● 正在测试…  ", T.warn) + paint(str(task.get("progress", "")), T.head))
        L.append("")
        L.append(paint("   大致的顺序：单核 → 多核 → 内存 → 磁盘，一般 30～60 秒", T.mute))
        L.append(paint("   按 x 可终止本次测试", T.dim))
        return L

    if mine and task.get("cancelled"):
        L.append(paint(" ■ 已终止本次测试（未跑完）", T.warn))
        L.append("")
        L.append(paint(" 按 Enter 重新测试", T.head))
        return L
    if mine and task.get("error"):
        L.append(paint(" 测试失败：" + str(task["error"]), T.bad))
        L.append("")
        L.append(paint(" 按 Enter 重新测试", T.head))
        return L

    if not res:
        L.append(paint(" 按 Enter 开始测试", T.head))
        L.append("")
        L += _para("参考：本工具以服务器级硬件为 1000 分基准", w, T.dim)
        for _l in U.wrap(" 　　　Xeon Silver 4314 / DDR4-3200 / NVMe 大致落在 800～1000",
                         w - 1):
            L.append(paint(_l, T.dim))
        return L

    # 结果
    color = LEVEL_COLOR.get(res.get("color"), T.val)
    L.append(paint("  总分  ", T.mute) + paint(str(res["total"]), color) +
             paint("   " + res["grade"], color) + paint("   " + res["desc"], T.mute))
    L.append("")
    L.append(" " + bar(min(100, res["total"] / 18.0), max(20, min(50, w - 20)),
                       T.bar_ok if res["total"] >= 1000 else T.bar_warn))
    L += _gap()

    cs = res["cpu_score"]
    ms = res["mem_score"]
    ds = res["disk_score"]
    L += [section("分项", w)]
    rows = [
        ["处理器 单核", U.fmt_num(round(res["single"])) + " 次/秒", "%d 分" % cs["single"]],
        ["处理器 多核", U.fmt_num(round(res["multi"])) + " 次/秒", "%d 分" % cs["multi"]],
        ["内存带宽", "%.0f MB/s" % res["mem"], "%d 分" % ms],
    ]
    d = res.get("disk") or {}
    if d.get("write"):
        rows.append(["磁盘 顺序", "写 %.0f / 读 %.0f MB/s" % (d.get("write", 0), d.get("read", 0)),
                     "%d 分" % ds])
    if d.get("mount"):
        rows.append(["测试目录", d["mount"] + " (" + d.get("node", "") + ")", "—"])
    L += table([Col("项目", flex=True), Col("实测", "r"), Col("得分", "r", minw=8)], rows, w)
    L += _gap()

    if res.get("multi_info"):
        L.append(paint(" 并行方式：" + str(res["multi_info"].get("mode", "—")), T.dim))
    L.append(paint(" 再按 Enter 可重新测试", T.dim))
    return L


# ============================================================
#  压力测试
# ============================================================
def stress_page(w, task=None):
    L = []
    L += [section("压力测试", w)]
    for _l in U.wrap(" 用途：检查散热与供电是否撑得住持续满载，观察降频与温度墙",
                     w - 1, indent=" "):
        L.append(paint(_l, T.mute))
    L.append("")

    mine = bool(task and task.get("kind") == "stress")
    running = bool(mine and task.get("running"))
    st = (task.get("stress") if mine else None) or {}

    if running:
        el = st.get("elapsed", 0)
        total = st.get("seconds", 60)
        pct = min(100.0, el * 100.0 / max(1, total))
        L.append(paint(" ● CPU 满载中  ", T.warn) +
                 paint("%.0f / %.0f 秒" % (el, total), T.head))
        L.append("")
        L.append(" " + bar(pct, max(20, min(50, w - 20))))
        L.append("")
        cur = st.get("temp_now")
        peak = st.get("temp_peak")
        if cur:
            L.append(paint(" 当前温度  ", T.mute) + paint("%.0f °C" % cur, T.head))
        if peak:
            pc = T.bad if peak >= 90 else (T.warn if peak >= 80 else T.ok)
            L.append(paint(" 峰值温度  ", T.mute) + paint("%.0f °C" % peak, pc))
        if st.get("throttle"):
            L.append(paint(" 检测到频率下降，可能触及温度墙或功耗墙", T.warn))
        L.append("")
        L.append(paint(" 按 x 可提前终止", T.dim))
    elif mine and task.get("cancelled"):
        L.append(paint(" ■ 已终止压力测试（未跑完）", T.warn))
        L.append("")
        if st.get("elapsed"):
            L.append(paint(" 已运行  ", T.mute) +
                     paint("%.0f 秒" % st["elapsed"], T.head))
        if st.get("temp_peak"):
            L.append(paint(" 峰值温度  ", T.mute) +
                     paint("%.0f °C" % st["temp_peak"], T.head))
        L.append("")
        L.append(paint(" 按 Enter 重新测试", T.head))
    elif mine and task.get("error"):
        L.append(paint(" 测试失败：" + str(task["error"]), T.bad))
        L.append("")
        L.append(paint(" 按 Enter 重新测试", T.head))
    elif st.get("done"):
        L.append(paint(" ✓ 测试完成", T.ok))
        L.append("")
        rows = [("满载时长", "%.0f 秒" % st.get("seconds", 0)),
                ("起始温度", "%.0f °C" % st["temp_start"] if st.get("temp_start") else "—"),
                ("峰值温度", "%.0f °C" % st["temp_peak"] if st.get("temp_peak") else "—"),
                ("结束温度", "%.0f °C" % st["temp_end"] if st.get("temp_end") else "—"),
                ("平均单核吞吐", U.fmt_num(round(st.get("avg_ops", 0))) + " 次/秒")]
        L += kv_rows(rows, w)
        L.append("")
        verdict = st.get("verdict")
        if verdict:
            lvl, txt = verdict
            mk, mc = _mark(lvl)
            L.append(paint(" " + mk + " ", mc) + paint(txt, mc))
        L.append("")
        L.append(paint(" 再按 Enter 重新测试", T.dim))
    else:
        L.append(paint(" 按 Enter 开始 60 秒 CPU 满载测试", T.head))
        L.append("")
        L.append(paint(" 说明：", T.mute))
        L += _para("· 会让所有核心跑满，期间机器会变慢，生产环境慎用", w, T.warn, indent="   ")
        L += _para("· 只跑本地计算，不写磁盘，不占网络", w, T.mute, indent="   ")
        L += _para("· 建议先看一眼传感器页，确认温度起点正常", w, T.mute, indent="   ")

    # ── GPU 烤机（内嵌 gpustress） ──
    L += _gap()
    L += [section("GPU 烤机（内嵌 gpustress）", w)]
    try:
        from . import gpustress as GP
        gi = GP.info()
    except Exception as e:
        gi = {"available": False, "ready": False, "ready_reason": str(e), "gpus": []}
    gm = bool(task and task.get("kind") == "gpustress")
    gr = task if gm else None
    if gr and gr.get("running"):
        pct = gr.get("pct")
        L.append(paint(" ● GPU 烤机中：", T.warn) +
                 paint(str(gr.get("progress") or "运行中…"), T.head))
        if pct is not None:
            L.append(" " + bar(max(0.0, min(1.0, float(pct))) * 100,
                               max(18, min(46, w - 18))) +
                     paint("  %d%%" % int(float(pct) * 100), T.head))
        tail = (gr.get("log") or [])[-3:]
        for line in tail:
            L.append(paint("   " + U.dtrunc(str(line), max(10, w - 4)), T.mute))
        L.append(paint(" 按 x 可提前终止", T.dim))
    elif gr and gr.get("error"):
        L.append(paint(" GPU 烤机失败：" + str(gr["error"]), T.bad))
        L.append(paint(" 按 g 重试（需 NVIDIA 驱动就绪）", T.head))
    elif gr and gr.get("cancelled"):
        L.append(paint(" ■ 已终止 GPU 烤机（未跑完）", T.warn))
    elif gr and isinstance(gr.get("result"), dict):
        _gpustress_block(L, gr["result"], w)
    else:
        try:
            from . import state as ST
            last = ST.result_for("gpustress")
        except Exception:
            last = None
        if last and isinstance(last.get("data"), dict):
            L.append(paint(" 最近一次（%s）：" % (last.get("time") or ""), T.mute))
            _gpustress_block(L, last["data"], w, compact=True)
        elif not gi.get("available"):
            L.append(paint(" " + (gi.get("ready_reason") or "缺少内置 gpustress 二进制"), T.warn))
        elif not gi.get("ready"):
            L.append(paint(" 驱动未就绪：" + (gi.get("driver_reason") or "NVIDIA 驱动不可用"), T.warn))
        else:
            names = "、".join(g.get("name") or ("GPU %s" % g.get("index")) for g in (gi.get("gpus") or []))
            L.append(paint(" 内嵌 gpustress 已就绪" + ("：" + names if names else ""), T.ok))
            L.append(paint(" 按 g 运行 60 秒算力稳定性烤机（FP32/INT64/低精度 + 逐位校验）", T.head))
            L.append(paint(" 显存坏块 / 带宽 / 跑分等完整模式在网页版压力测试页或显卡页外部工具",
                           T.dim))
    return L


def _gpustress_block(L, res, w, compact=False):
    """gpustress 结果：每卡温度/算力/带宽/校验结论。"""
    mode = res.get("mode_name") or res.get("mode") or "gpustress"
    head = " %s · %s 秒 · %s" % (mode, res.get("elapsed", "—"),
                                 "全部 PASS" if res.get("ok") else "有 FAIL / 异常")
    L.append(paint(head, T.ok if res.get("ok") else T.bad))
    rows = []
    for i, g in enumerate(res.get("gpus") or []):
        def _num(k):
            v = g.get(k)
            if v in (None, -1, -1.0, ""):
                return "—"
            try:
                return "%.2f" % float(v)
            except (TypeError, ValueError):
                return str(v)
        verdict = str(g.get("verdict") or "")
        try:
            temp = "%.0f °C" % float(g.get("temp_max")) if g.get("temp_max") not in (None, "", -1) else "—"
        except (TypeError, ValueError):
            temp = str(g.get("temp_max") or "—")
        rows.append([
            str(g.get("gpu", g.get("index", i))),
            temp,
            _num("tflops_fp32") if g.get("tflops_fp32") not in (None, -1, -1.0) else _num("tflops_fp8"),
            ("%.1f GB/s" % float(g["bw_gbs"])) if g.get("bw_gbs") not in (None, "", -1) else "—",
            (verdict, T.ok if verdict.upper() == "PASS" else T.bad) if verdict else "—",
        ])
    if rows:
        L.append("")
        L += table([Col("#", "r", minw=2), Col("峰值温度", "r", minw=8),
                    Col("FP32/FP8 TFLOPS", "r", minw=15), Col("显存带宽", "r", minw=10),
                    Col("结论", minw=5)], rows, w)


# ============================================================
#  PCIe 拓扑
# ============================================================
def pcie_page(w):
    try:
        from . import pcie as PCIE
        topo = PCIE.topology()
    except Exception as e:
        return [paint(" 读取 PCIe 拓扑失败：" + str(e), T.bad)]
    devs = topo.get("devices") or []
    sm = topo.get("summary") or {}
    L = [section("PCIe 拓扑", w)]
    if not devs:
        L += _para("没有读到 PCIe 设备（需要 /sys/bus/pci/devices 与 pciutils；容器里可能被屏蔽）",
                   w, T.mute)
        return L
    deg = sm.get("degraded") or 0
    L.append(paint(" 设备 %d 个   带链路 %d 个   显卡/网卡 %d/%d   链路降级 " % (
        sm.get("total", len(devs)), sm.get("with_link", 0), sm.get("gpus", 0),
        sm.get("nics", 0)), T.mute) +
        paint(str(deg), T.bad if deg else T.ok) +
        paint("   速率低于上限 %d 个（可能空闲省电）" % (sm.get("speed_reduced") or 0), T.mute))
    dl = sm.get("degraded_list") or []
    if dl:
        L.append("")
        for x in dl[:6]:
            L.append(paint(" ! 链路降级：%s %s（%s；当前 %s，上限 %s）" % (
                x.get("bdf"), U.dtrunc(x.get("name") or "", 28),
                x.get("reason") or "降级", x.get("current") or "—",
                x.get("max") or "—"), T.bad))
        if len(dl) > 6:
            L.append(paint("   …另有 %d 个降级设备" % (len(dl) - 6), T.warn))
    L.append("")

    rows = []
    for d in devs:
        depth = min(int(d.get("depth") or 0), 4)
        nm = ("  " * depth) + U.dtrunc(d.get("name") or "未知设备", 28)
        if d.get("driver"):
            nm = ("  " * depth) + "[" + d["driver"] + "] " + U.dtrunc(d.get("name") or "未知设备", 24)
        if d.get("has_link"):
            cur = "%s x%s" % (d.get("link_speed") or "—", d.get("link_width") or "—")
            mx = "%s x%s" % (d.get("max_speed") or "—", d.get("max_width") or "—")
        else:
            cur, mx = "—", "—"
        if d.get("degraded"):
            st = ("降级", T.bad)
        elif d.get("speed_reduced"):
            st = ("速率低", T.warn)
        elif d.get("has_link"):
            st = ("正常", T.ok)
        else:
            st = ("—", T.mute)
        rep = d.get("replay_timeout")
        rep_cell = ("—", T.mute)
        if rep is not None:
            rep_cell = (str(rep), T.warn if rep else None)
        rows.append([d.get("short") or d.get("bdf"), U.dtrunc(d.get("category_name") or d.get("category") or "—", 8),
                     nm, cur, mx, rep_cell, st])
    L += table([Col("BDF", minw=8), Col("类别", minw=6), Col("名称 / 驱动", flex=True),
                Col("当前链路", minw=12), Col("最大链路", minw=12),
                Col("AER Replay", "r", minw=6), Col("状态", minw=6)], rows, w)
    L += _gap()
    L += _para("「最大链路」取自设备 max_link_speed / max_link_width；协商宽度低于最大值标为降级，"
               "速率低于上限只提示（PCIe 空闲省电会降速）。AER Replay 来自 "
               "aer_dev_correctable 的 Replay Timer Timeout 计数。", w, T.dim)
    try:
        from . import pcie as PCIE
        ifaces = PCIE.iface_pci_map()
    except Exception:
        ifaces = {}
    if ifaces:
        L += _gap()
        L += [section("网卡接口 → PCI 地址", w)]
        line = " "
        for name in sorted(ifaces):
            piece = "%s → %s   " % (name, ifaces[name] or "—")
            if swidth(line + piece) > w - 1:
                L.append(paint(line, T.mute))
                line = " "
            line += piece
        if line.strip():
            L.append(paint(line, T.mute))
    return L


# ============================================================
#  一键验收
# ============================================================
_ACCEPT_STATUS = {
    "pass": ("通过", T.ok), "warn": ("注意", T.warn),
    "fail": ("失败", T.bad), "skip": ("跳过", T.mute),
    "incomplete": ("部分完成", T.warn),
}


def acceptance_page(w, task=None):
    try:
        from . import state as ST
    except Exception:
        ST = None
    mine = bool(task and task.get("kind") == "acceptance")
    running = bool(mine and task.get("running"))
    res = task.get("result") if (mine and isinstance(task.get("result"), dict)) else None
    if not res and not running and ST:
        try:
            res = ST.latest_acceptance()
        except Exception:
            res = None
    L = [section("一键验收", w)]
    L += _para("按 CPU → 内存 → 硬盘 → GPU → PCIe → DCGM → 网卡 顺序跑一遍，自动生成文本与 HTML "
               "验收报告并保存记录；全程约十几秒到几十秒，按 x 可终止。", w, T.mute)
    L.append("")

    if running:
        pct = task.get("pct")
        L.append(paint(" ● 正在验收：", T.warn) +
                 paint(str(task.get("progress") or "准备中…"), T.head))
        if pct is not None:
            L.append(" " + bar(max(0.0, min(1.0, float(pct))) * 100,
                               max(20, min(50, w - 20))) +
                     paint("  %d%%" % int(float(pct) * 100), T.head))
        L.append("")
        for line in (task.get("log") or [])[-4:]:
            L.append(paint("   " + U.dtrunc(str(line), max(10, w - 4)), T.mute))
        L.append("")
        L.append(paint(" 按 x 终止本次验收", T.dim))
        return L
    if mine and task.get("error"):
        L.append(paint(" 验收失败：" + str(task["error"]), T.bad))
        L.append("")
        L.append(paint(" 按 Enter 重新验收", T.head))
        return L
    if mine and task.get("cancelled"):
        L.append(paint(" ■ 已终止本次验收（未完成）", T.warn))
        L.append("")
        L.append(paint(" 按 Enter 重新验收", T.head))
        return L

    if not res:
        L.append(paint(" 按 Enter 开始一键验收", T.head))
        L.append("")
        L.append(paint(" 验收会跑 CPU 跑分、内存带宽、硬盘 64MB 读写、GPU、PCIe、DCGM 与网卡；"
                       "没硬件或没配对端的项目会标为跳过", T.dim))
    else:
        ov = res.get("overall") or "pass"
        label, color = _ACCEPT_STATUS.get(ov, (ov, T.val))
        L.append(paint(" 总体结果  ", T.mute) + paint(label, color) +
                 paint("   " + str(res.get("summary") or ""), T.head))
        meta = []
        if res.get("time"):
            meta.append(str(res["time"]))
        if res.get("elapsed") is not None:
            meta.append("用时 %s 秒" % res["elapsed"])
        if res.get("host"):
            meta.append(str(res["host"]))
        if meta:
            L.append(paint(" " + " · ".join(meta), T.dim))
        L.append("")
        for it in res.get("items") or []:
            st = it.get("status") or "skip"
            sl, sc = _ACCEPT_STATUS.get(st, (st, T.val))
            L.append(paint(" [%s] " % sl, sc) + paint(str(it.get("name") or it.get("key") or ""), T.val))
            body = str(it.get("summary") or "")
            segs = U.wrap_mixed(body, max(10, w - 6), indent="      ")
            if segs:
                L.append(paint(segs[0], T.mute))
                for seg in segs[1:]:
                    L.append(paint(seg, T.mute))
            for m in it.get("metrics") or []:
                if m.get("label") and m.get("value") is not None:
                    L.append(paint("      · %s：%s" % (m.get("label"), m.get("value")), T.dim))
        rp = res.get("report") or {}
        if rp.get("txt"):
            L.append(paint(" 文本报告：%s" % rp["txt"], T.mute))
        if rp.get("html"):
            L.append(paint(" HTML 报告：%s" % rp["html"], T.mute))
        if res.get("report_error"):
            L.append(paint(" 报告生成失败：%s" % res["report_error"], T.warn))
        L.append("")
        L.append(paint(" 再按 Enter 可重新验收", T.dim))

    # 最近单项测试结果（跑分/压力/测速/模型基准等，写入同一份 results.json）
    results = []
    if ST:
        try:
            results = [x for x in ST.latest_results() if x.get("kind") != "acceptance"][:8]
        except Exception:
            results = []
    if results:
        L += _gap()
        L += [section("最近单项测试", w)]
        rows = []
        lvmap = {"ok": ("正常", T.ok), "warn": ("注意", T.warn), "bad": ("异常", T.bad)}
        for x in results:
            lv, lc = lvmap.get(x.get("level"), (str(x.get("level") or "—"), T.mute))
            rows.append([str(x.get("time") or "")[5:16], U.dtrunc(str(x.get("title") or x.get("kind") or ""), 14),
                         (lv, lc), U.dtrunc(str(x.get("summary") or ""), max(12, w - 46))])
        L += table([Col("时间", minw=11), Col("测试", minw=10), Col("结果", minw=4),
                    Col("摘要", flex=True)], rows, w)
    return L


# ============================================================
#  屏幕测试（终端版）
# ============================================================
def screen_page(w):
    L = [section("屏幕测试", w)]
    L += _para("测的是你面前的这块显示器。终端版直接在字符界面铺满屏幕输出纯色、灰阶与彩条，"
               "检查坏点、亮点、暗点、色偏与色阶过渡。", w, T.mute)
    L.append("")
    L += _para("按 Enter 进入全屏测试：任意键切下一张，q 或 Esc 退出并回到本页。", w, T.head)
    L.append("")
    L += [section("可测项目", w)]
    items = [
        ("纯白 / 纯黑", "查坏点（黑点/亮点）、背光漏光与亮度均匀性"),
        ("红 / 绿 / 蓝", "查色点（子像素坏点）与色彩纯度"),
        ("灰阶 11 级", "查灰阶过渡、色阶断层与亮度线性"),
        ("RGB 彩条", "查色彩过渡、色带与偏色"),
    ]
    for name, desc in items:
        L.append(paint("   · " + U.dfit(name, 14), T.val) + paint(" " + desc, T.mute))
    L.append("")
    L += _para("说明：终端版只能用字符单元铺色，适合快速检查纯色缺陷与色偏；坏点定位网格、"
               "漏光诊断、多字号文本清晰度等精细测试请用网页版 / 图形版的「屏幕测试」页。",
               w, T.dim)
    return L


# ============================================================
#  模型测试
# ============================================================
_MODEL_RT_CACHE = {"ts": 0.0, "runtimes": None}


def invalidate_model_cache():
    _MODEL_RT_CACHE["ts"] = 0.0
    _MODEL_RT_CACHE["runtimes"] = None


def _model_runtimes():
    now = time.time()
    if _MODEL_RT_CACHE["runtimes"] is None or now - _MODEL_RT_CACHE["ts"] > 30:
        try:
            from . import modelbench as MB
            lst = MB.detect_llm()
        except Exception:
            lst = []
        _MODEL_RT_CACHE["ts"] = now
        _MODEL_RT_CACHE["runtimes"] = lst
    return _MODEL_RT_CACHE["runtimes"]


def _modelbench_block(L, res, w):
    total = res.get("total")
    grade = res.get("grade") or ""
    lv = res.get("level")
    color = LEVEL_COLOR.get(lv, T.val)
    L.append(" " + paint(" 总分  ", T.mute) + paint(str(total), color) +
             paint("   " + grade, color) + paint("   " + str(res.get("desc") or ""), T.mute))
    raw = res.get("raw") or {}
    parts = {p.get("name"): p.get("score") for p in (res.get("parts") or [])}
    rows = []
    if raw:
        rows.append(["单核推理", "%.1f 样本/秒" % raw.get("single", 0),
                     "%s 分" % parts.get("单核推理", "—")])
        rows.append(["多核推理", "%.1f 样本/秒" % raw.get("multi", 0),
                     "%s 分" % parts.get("多核推理", "—")])
        if raw.get("latency_ms") is not None:
            rows.append(["单样本延迟", "%.2f ms" % raw["latency_ms"], "—"])
        if raw.get("mode"):
            rows.append(["并行方式", str(raw["mode"]), "—"])
    if rows:
        L += table([Col("项目", flex=True), Col("实测", "r"), Col("得分", "r", minw=8)], rows, w)


def _modelstress_block(L, res, w):
    lv = res.get("level")
    verdict = res.get("verdict") or ""
    color = LEVEL_COLOR.get(lv, T.mute if lv == "mute" else T.val)
    if verdict:
        L.append(paint(" " + verdict, color))
    rows = [
        ("满载时长", "%.0f 秒" % (res.get("seconds") or 0)),
        ("进程数", str(res.get("workers") or "—")),
        ("平均吞吐", "%s 样本/秒" % res.get("sps_avg", "—")),
        ("峰值吞吐", "%s 样本/秒" % res.get("sps_peak", "—")),
        ("末段保持率", ("%s%%" % res["retention"]) if res.get("retention") is not None else "—"),
        ("最高温度", ("%s °C" % res["temp_max"]) if res.get("temp_max") is not None else "—"),
    ]
    L += kv_rows(rows, w)


def model_page(w, task=None, mstate=None):
    try:
        from . import modelbench as MB
        info = MB.info()
    except Exception as e:
        MB = None
        info = {}
    L = [section("模型测试", w)]
    L += _para("这台机器跑 AI 推理有多快、扛不扛得住持续满载。内置基准与压力测试只用纯 Python，"
               "不依赖第三方库；本机有 vLLM / llama.cpp 且模型就绪可测 token/s。", w, T.mute)
    L.append("")
    if info:
        py = info.get("python") or {}
        L.append(paint(" 基准口径：单核 40%% + 多核 60%% 归一化到 1000 分 · 参考机单核 %s / 多核 %s 样本/秒 · "
                       "%s 核 · Python %s%s" % (
                           info.get("ref_single"), info.get("ref_multi"), info.get("cores"),
                           py.get("version") or "?", "（随包自带）" if py.get("bundled") else "（系统）"),
                       T.dim))
        L.append("")

    # 1) 推理算力基准
    L += [section("1. 推理算力（单核 + 多核）", w)]
    m_b = bool(task and task.get("kind") == "modelbench")
    if m_b and task.get("running"):
        L.append(paint(" ● 基准测试中：", T.warn) +
                 paint(str(task.get("progress") or "运行中…"), T.head))
        L.append(paint(" 按 x 可终止", T.dim))
    elif m_b and task.get("error"):
        L.append(paint(" 测试失败：" + str(task["error"]), T.bad))
    elif m_b and task.get("cancelled"):
        L.append(paint(" ■ 已终止", T.warn))
    elif m_b and isinstance(task.get("result"), dict):
        _modelbench_block(L, task["result"], w)
    else:
        last = None
        try:
            from . import state as ST
            last = ST.result_for("modelbench")
        except Exception:
            pass
        if last and isinstance(last.get("data"), dict):
            L.append(paint(" 最近一次（%s）：" % (last.get("time") or ""), T.mute))
            _modelbench_block(L, last["data"], w)
        else:
            L.append(paint(" 按 Enter 开始内置推理基准（约 2 秒）", T.head))

    # 2) 模型压力测试
    L += _gap()
    L += [section("2. 模型压力测试（持续满载推理）", w)]
    m_s = bool(task and task.get("kind") == "modelstress")
    if m_s and task.get("running"):
        live = task.get("model_live") or {}
        pct = task.get("pct")
        L.append(paint(" ● 满载推理中：", T.warn) +
                 paint("已跑 %.0f 秒 · %.0f 样本/秒 · 温度 %s" % (
                     live.get("elapsed") or 0.0, live.get("sps") or 0.0,
                     ("%.0f°C" % live["temp"]) if live.get("temp") else "—"), T.head))
        if pct is not None:
            L.append(" " + bar(max(0.0, min(1.0, float(pct))) * 100,
                               max(20, min(46, w - 20))) +
                     paint("  %d%%" % int(float(pct) * 100), T.head))
        L.append(paint(" 按 x 可提前终止", T.dim))
    elif m_s and task.get("error"):
        L.append(paint(" 测试失败：" + str(task["error"]), T.bad))
    elif m_s and task.get("cancelled"):
        L.append(paint(" ■ 已终止模型压力测试（未跑完）", T.warn))
    elif m_s and isinstance(task.get("result"), dict):
        _modelstress_block(L, task["result"], w)
    else:
        last = None
        try:
            from . import state as ST
            last = ST.result_for("modelstress")
        except Exception:
            pass
        if last and isinstance(last.get("data"), dict):
            L.append(paint(" 最近一次（%s）：" % (last.get("time") or ""), T.mute))
            _modelstress_block(L, last["data"], w)
        else:
            L.append(paint(" 按 s 开始 30 秒持续推理压测（逐秒采样吞吐与温度）", T.head))

    # 3) 本地大模型运行时
    L += _gap()
    L += [section("3. 本地大模型运行时（vLLM / llama.cpp / Python 库）", w)]
    rts = _model_runtimes()
    if rts:
        rows = []
        for r in rts:
            if r.get("installed"):
                st = ("可测速", T.ok) if r.get("speed_ready") else ("已装", T.warn)
            else:
                st = ("未安装", T.mute)
            models = r.get("models") or []
            ver = str(r.get("version") or "—")
            note = str(r.get("need") or r.get("howto") or "")
            rows.append([r.get("name") or r.get("id"), st, U.dtrunc(ver, 14),
                         str(len(models)), U.dtrunc(note, max(10, w - 44))])
        L += table([Col("运行时", minw=10), Col("状态", minw=6), Col("版本", minw=8),
                    Col("模型", "r", minw=4), Col("说明", flex=True)], rows, w)
        ready = [r for r in rts if r.get("speed_ready")]
        if ready:
            L.append(paint(" 按 l 对「%s」实测 token/s" % ready[0].get("name"), T.head))
        else:
            L.append(paint(" 没有可测速的运行时：装好运行时并下载模型后会自动识别", T.dim))
    else:
        L.append(paint(" 没有探测到本地大模型运行时", T.mute))
    m_l = bool(task and task.get("kind") == "llm-speed")
    if m_l and task.get("running"):
        L.append(paint(" ● 测 token/s 中：", T.warn) +
                 paint(str(task.get("progress") or "运行中…"), T.head))
    elif m_l and task.get("error"):
        L.append(paint(" 测速失败：" + str(task["error"]), T.bad))
    elif m_l and task.get("cancelled"):
        L.append(paint(" ■ 已终止测速", T.warn))
    elif m_l and isinstance(task.get("result"), dict):
        res = task["result"]
        L.append(paint(" 测速结果：%s · %s · %s token/s" % (
            res.get("runtime") or "", res.get("model") or "",
            res.get("tokens_per_s", "—")), T.ok))
        if res.get("gen_s") is not None:
            L.append(paint(" 生成 %s token，用时 %s 秒" % (res.get("tokens"), res.get("gen_s")),
                           T.dim))

    # 4) 模型下载与搜索
    L += _gap()
    L += [section("4. 模型下载（hf-mirror.com，下到 ~/models）", w)]
    try:
        dls = MB.downloads() if MB else []
    except Exception:
        dls = []
    for d in dls:
        L.append(paint(" [%s] " % d.get("tier"), T.key) +
                 paint(str(d.get("name") or ""), T.val) +
                 paint(" · %s · %s" % (d.get("runtime") or "", d.get("size") or ""), T.mute))
        repo_line = "      %s" % d.get("repo")
        if d.get("file"):
            repo_line += "  · 文件 %s" % d.get("file")
        L.append(paint(U.dtrunc(repo_line, max(12, w - 2)), T.dim))
    if mstate:
        q = mstate.get("query") or ""
        if q:
            L += _gap()
            L += [section("hf-mirror 搜索：%s" % q, w)]
            if mstate.get("error"):
                L.append(paint(" 搜索失败：" + str(mstate["error"]), T.warn))
            items = mstate.get("items") or []
            if items:
                srow = []
                for i, it in enumerate(items[:10], 1):
                    srow.append([str(i), U.dtrunc(str(it.get("id") or ""), 34),
                                 U.fmt_num(it.get("downloads") or 0),
                                 str(it.get("likes") or 0),
                                 ("GGUF", T.key) if it.get("gguf") else "—"])
                L += table([Col("#", "r", minw=2), Col("模型仓库", flex=True),
                            Col("下载", "r", minw=7), Col("赞", "r", minw=5),
                            Col("格式", minw=5)], srow, w)
            elif not mstate.get("error"):
                L.append(paint(" 没有匹配的模型", T.mute))
    m_d = bool(task and task.get("kind") == "download")
    if m_d and task.get("running"):
        pct = task.get("pct")
        L.append("")
        L.append(paint(" ● 下载中：", T.warn) +
                 paint(str(task.get("progress") or "连接中…"), T.head))
        if pct is not None:
            L.append(" " + bar(max(0.0, min(1.0, float(pct))) * 100,
                               max(20, min(46, w - 20))) +
                     paint("  %d%%" % int(float(pct) * 100), T.head))
        L.append(paint(" 按 x 可停止（已下部分保留 .part，下次可续传）", T.dim))
    elif m_d and task.get("error"):
        L.append("")
        L.append(paint(" 下载失败：" + str(task["error"]), T.bad))
    elif m_d and task.get("cancelled"):
        L.append("")
        L.append(paint(" ■ 已停止下载（.part 已保留，可续传）", T.warn))
    elif m_d and isinstance(task.get("result"), dict):
        res = task["result"]
        L.append("")
        L.append(paint(" 下载完成：%s · %s 个文件 · %s · 平均 %.2f MB/s（用时 %s 秒）" % (
            res.get("path") or "", res.get("count") or 0,
            U.fmt_bytes(res.get("bytes") or 0), float(res.get("avg_mb_s") or 0),
            res.get("elapsed") or "—"), T.ok))
    L.append("")
    L += _para("按键：Enter 推理基准 · s 模型压测 · l 测 token/s · / 搜索 hf-mirror · "
               "d 输入「owner/name [文件名]」下载（回车取消）", w, T.dim)
    return L


# ============================================================
#  告警与审计
# ============================================================
def alerts_page(w):
    try:
        from . import alerts as AL
        from . import state as ST
    except Exception as e:
        return [paint(" 告警模块不可用：" + str(e), T.bad)]
    try:
        cfg = AL.load_config()
        active = AL.cached_current(cfg)
    except Exception as e:
        cfg, active = {}, []
        L = [paint(" 读取告警失败：" + str(e), T.warn)]
    else:
        L = []
    L += [section("告警与审计", w)]
    L += _para("后台按间隔巡检温度 / 内存 / 磁盘 / SMART / PCIe 链路与 Replay；触发、升级、恢复"
               "都记入历史并可推送 webhook，操作日志在此可查。", w, T.mute)
    L.append("")
    running = AL.running()
    enabled = cfg.get("enabled", True)
    active_n = len(active)
    unacked = [a for a in active if not a.get("acked")]
    L.append(paint(" 活跃告警 ", T.mute) +
             paint(str(active_n), T.bad if any(a.get("level") == "bad" for a in active)
                   else (T.warn if active_n else T.ok)) +
             paint(" 项（%d 项未确认）   后台巡检 " % len(unacked), T.mute) +
             paint("运行中" if (enabled and running) else ("未启动" if enabled else "已停用"),
                   T.ok if (enabled and running) else T.warn) +
             paint("   每 %s 秒" % cfg.get("interval", 30), T.mute))
    L.append("")

    # 当前活跃告警
    L += [section("当前活跃告警（%d）" % active_n, w)]
    if active:
        rows = []
        for a in active[:12]:
            lv = a.get("level")
            lcell = ("严重", T.bad) if lv == "bad" else (("注意", T.warn) if lv == "warn" else (lv or "—", T.mute))
            st = ("已确认", T.mute) if a.get("acked") else ("未确认", T.warn)
            rows.append([lcell, U.dtrunc(str(a.get("title") or a.get("id") or ""), 20),
                         U.dtrunc(str(a.get("detail") or ""), max(12, w - 46)), st])
        L += table([Col("级别", minw=4), Col("告警", minw=12), Col("详情", flex=True),
                    Col("状态", minw=5)], rows, w)
        if unacked:
            L.append("")
            L.append(paint(" 按 a 确认第一条未确认告警（%s）" % unacked[0].get("id"), T.head))
        else:
            L.append(paint(" 全部告警已确认", T.dim))
    else:
        L.append(paint(" 当前没有活跃告警", T.ok))

    # 告警规则摘要
    L += _gap()
    L += [section("告警规则与通知", w)]
    hook = cfg.get("webhook") or ""
    rule_rows = [
        ("启用 / 间隔", "%s · 每 %s 秒" % ("开启" if enabled else "关闭", cfg.get("interval", 30))),
        ("CPU 温度", "注意 ≥ %s°C · 严重 ≥ %s°C" % (cfg.get("temp_warn"), cfg.get("temp_bad"))),
        ("GPU 温度", "注意 ≥ %s°C · 严重 ≥ %s°C" % (cfg.get("gpu_temp_warn"), cfg.get("gpu_temp_bad"))),
        ("磁盘温度", "注意 ≥ %s°C · 严重 ≥ %s°C" % (cfg.get("disk_temp_warn"), cfg.get("disk_temp_bad"))),
        ("内存占用", "注意 ≥ %s%% · 严重 ≥ %s%%" % (cfg.get("mem_warn"), cfg.get("mem_bad"))),
        ("磁盘使用率", "注意 ≥ %s%%" % cfg.get("disk_usage_warn")),
        ("PCIe Replay", "注意 ≥ %s" % cfg.get("pcie_replay_warn")),
        ("PCIe 链路降级", "开启" if cfg.get("pcie_degraded", True) else "关闭"),
        ("Webhook", ("已配置 %s" % U.dtrunc(hook, max(12, w - 22))) if hook else "未配置（仅本页查看）"),
    ]
    L += kv_rows(rule_rows, w)
    L += _para("阈值与 webhook 修改：网页版「告警与审计」页，或编辑 ~/.config/hwbox/alerts.json（重新启动后生效）",
               w, T.dim)

    # 历史事件
    try:
        hist = AL.history(12)
    except Exception:
        hist = []
    L += _gap()
    L += [section("告警历史（最近 %d 条）" % len(hist), w)]
    ev_name = {"firing": "触发", "escalated": "升级", "resolved": "恢复",
               "ack": "确认", "unack": "取消确认"}
    if hist:
        hrow = []
        for e in hist[:12]:
            ev = e.get("event") or ""
            color = T.ok if ev == "resolved" else (
                T.warn if ev in ("firing", "escalated") else T.key)
            lv = e.get("level")
            lname = ("严重", T.bad) if lv == "bad" else (("注意", T.warn) if lv == "warn" else (lv or "—", T.mute))
            title = str(e.get("title") or "")
            if e.get("detail"):
                title += " · " + str(e.get("detail"))
            hrow.append([_fmt_ts(e.get("ts")), (ev_name.get(ev, ev), color), lname,
                         U.dtrunc(title, max(12, w - 34))])
        L += table([Col("时间", minw=11), Col("事件", minw=4), Col("级别", minw=4),
                    Col("告警 / 详情", flex=True)], hrow, w)
    else:
        L.append(paint(" 暂无告警历史", T.mute))

    # 操作审计
    try:
        audit = ST.read_audit(12)
    except Exception:
        audit = []
    L += _gap()
    L += [section("操作审计（最近 %d 条）" % len(audit), w)]
    if audit:
        arow = []
        for a in audit[:12]:
            ts = a.get("time") or _fmt_ts(a.get("ts"))
            okc = ("拒绝/失败", T.bad) if a.get("ok") is False else ("成功", T.ok)
            detail = str(a.get("detail") or "")
            if a.get("client"):
                detail += " · " + str(a.get("client"))
            arow.append([str(ts)[5:16], U.dtrunc(str(a.get("action") or ""), 16), okc,
                         U.dtrunc(detail, max(12, w - 42))])
        L += table([Col("时间", minw=11), Col("操作", minw=12), Col("结果", minw=6),
                    Col("详情", flex=True)], arow, w)
    else:
        L.append(paint(" 暂无操作记录", T.mute))
    return L


def _fmt_ts(ts):
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(float(ts)))
    except Exception:
        return "—"


# ============================================================
#  报告
# ============================================================
def report_page(w, task=None, info=None):
    L = []
    L += [section("检测报告", w)]
    for _l in U.wrap(" 把当前机器的检测结果整理成报告：纯文本便于存档或贴工单，HTML 排版版可打印、"
                     "也可在网页版导出 PDF", w - 1, indent=" "):
        L.append(paint(_l, T.mute))
    L.append("")
    L.append(paint(" Enter 导出文本  ·  h 导出 HTML  ·  p 导出 PDF", T.head))
    L.append("")
    L.append(paint(" 默认保存到 ~/hwbox-report.txt / .html / .pdf", T.mute))
    L.append("")
    L.append(paint(" 报告包含：", T.mute))
    for item in ("系统与机型", "处理器规格、缓存与指令集", "内存容量与插槽",
                 "磁盘列表、SMART 健康、分区", "显卡、驱动、DCGM / NVML 指标",
                 "PCIe 拓扑与链路状态", "网络接口、地址与 PCIe 链路",
                 "传感器读数", "一键验收与最近测试结果", "健康评估结论"):
        L.append(paint("   · " + item, T.mute))
    L.append("")
    L += _para("不含序列号以外的敏感信息，序列号可用 --no-serial 隐藏", w, T.dim)

    if task and task.get("kind") == "report":
        L.append("")
        if task.get("running"):
            L.append(paint(" ● 正在导出 PDF：", T.warn) +
                     paint(str(task.get("progress") or "生成 HTML 并调用浏览器打印…"), T.head))
            L.append(paint(" 按 x 可终止", T.dim))
        elif task.get("error"):
            L.append(paint(" 导出 PDF 失败：" + str(task["error"]), T.bad))
        elif isinstance(task.get("result"), dict):
            res = task["result"]
            L.append(paint(" ✓ PDF 已导出：%s" % res.get("pdf"), T.ok))
            if res.get("html"):
                L.append(paint("   HTML：%s" % res.get("html"), T.mute))

    info = info or {}
    if info:
        L.append("")
        L += [section("最近导出", w)]
        for key, label in (("txt", "文本"), ("html", "HTML"), ("pdf", "PDF")):
            if info.get(key):
                L.append(paint(" %s：%s" % (label, info[key]), T.ok))
        if info.get("error"):
            L.append(paint(" 上次导出失败：%s" % info["error"], T.warn))
    return L


# ============================================================
#  硬件各页内嵌的「专业工具」
# ============================================================
#  分类 → 检测页的映射在 tools.PAGE_CATS 里（唯一真源），
#  网页版前端拿 /api/tools 返回的 page 字段分组，跟这里同源。

_RELATED_CACHE = {"ts": 0.0, "lst": None}


def _related_detect(ttl=30.0):
    """检测一次工具状态并缓存，避免实时页每 2 秒都跑一遍 dpkg/gui_argv。"""
    now = time.time()
    if _RELATED_CACHE["lst"] is None or now - _RELATED_CACHE["ts"] > ttl:
        try:
            _RELATED_CACHE["lst"] = TL.detect()[0]
        except Exception:
            _RELATED_CACHE["lst"] = []
        _RELATED_CACHE["ts"] = now
    return _RELATED_CACHE["lst"]


def invalidate_related_cache():
    """装完工具后调用，让下一次绘制重新扫描。"""
    _RELATED_CACHE["ts"] = 0.0
    _RELATED_CACHE["lst"] = None


def related_tools(page_key, w):
    """把某检测页对应的外部工具列成一段，追加到该页正文末尾。

    「外部工具」不再是一页大索引：处理器工具跟着处理器页、显卡工具跟着显卡页，
    看硬件的时候顺手就能装、能跑。图形界面里每行有按钮；终端里按 t 在本页操作。
    """
    cats = TL.cats_of_page(page_key)
    if not cats:
        return []
    lst = _related_detect()
    items = [x for x in lst if x["cat"] in cats]
    if not items:
        return []
    have = sum(1 for x in items if x["installed"])
    L = ["", section("外部工具（%d/%d 已装）" % (have, len(items)), w)]
    rows = []
    for it in items:
        mk, mc = ("√", T.ok) if it["installed"] else ("·", T.mute)
        rows.append([
            (mk, mc),
            (U.dtrunc(it["name"], 18), T.val if it["installed"] else T.mute),
            it["what"],
            (it["risk_label"], LEVEL_COLOR.get(it["risk_level"], T.mute)),
        ])
    L += table([Col("", "c", 1), Col("工具", "l", 18),
                Col("用途", "l", 12, flex=True), Col("风险", "r", 6)], rows, w)
    cmd, pkgs = TL.bulk_cmd(items)
    if cmd:
        L += _para("一次装完本页源里可得的 %d 个包：" % len(pkgs), w, T.dim)
        for ln in U.wrap_mixed(cmd, max(10, w - 3)):
            L.append(paint("   " + ln, T.head))
    L += _para("按 t 在本页装 / 跑（↑↓ 选条目，Enter 执行）；综合类工具见「综合测试」页。",
               w, T.dim)
    return L


# ============================================================
#  综合测试（分不到具体部件的工具）
# ============================================================
def suite_page(w):
    """综合测试：整套基准、综合压测、系统级剖析。

    处理器 / 内存 / 磁盘 / 显卡 / 网络各自的专业工具已经跟着部件分到那些页了，
    这里只留「一台机器整体跑一遍」的那批，以及系统级观察 / 剖析工具。
    """
    lst, s = TL.detect()
    cats = TL.cats_of_page("suite")
    items = [x for x in lst if x["cat"] in cats]
    have = sum(1 for x in items if x["installed"])
    L = []
    L += [section("综合测试", w, T.title)]
    L += _para("整套基准（UnixBench / Phoronix）与系统级压测、剖析放这里；"
               "CPU、内存、磁盘、显卡、网络各自的专业工具已经跟着部件分到对应页，"
               "在那一页就能装、能跑。", w, T.dim)
    L.append("")

    head = " 已装 %d" % have
    mid = " / %d 个" % len(items)
    # 口径按本页算：全站数字放在这一页会让人以为这页还有三十个包没装
    pkgable = [x for x in items if not x["installed"] and x["pkg_here"] and x["bulk"]]
    manual_n = len([x for x in items
                    if not x["installed"] and (not x["pkg_here"] or not x["bulk"])])
    tail = "    源里可装 %d 个    需自行下载 %d 个" % (len(pkgable), manual_n)
    if U.dwidth(head + mid + tail) <= w:
        L.append(paint(head, T.ok if have else T.mute) + paint(mid + tail, T.mute))
    else:
        L.append(paint(head, T.ok if have else T.mute) + paint(mid, T.mute))
        L.append(paint(mid + tail, T.mute))
    L += _para("包名按本机的包管理器给：%s" % s.get("pm_label", "未识别"), w, T.dim)
    L += _gap()

    # 工具去哪了：一张小表，省得用户以为工具被删了
    L += [section("工具按部件分到了各页", w)]
    rows = []
    for key, title, _c in TL.PAGE_CATS:
        sub = [x for x in lst if x["cat"] in TL.cats_of_page(key)]
        rows.append([title, "%d 个" % len(sub),
                     "%d 已装" % sum(1 for x in sub if x["installed"])])
    L += table([Col("页面"), Col("工具", "r", minw=8), Col("状态", "r", minw=9)],
               rows, w)
    L += _gap()

    # 一条命令装完本页源里能装的
    cmd, pkgs = TL.bulk_cmd(items)
    if cmd:
        L += [section("一条命令装完本页源里可得的 %d 个包" % len(pkgs), w)]
        # 按空格折行：包名不能被劈成两半（stress-ng 断成 stre / ss-ng 就没法粘了）
        L += [paint(" " + ln, T.head)
              for ln in U.wrap_mixed(cmd, max(10, w - 1))]
        L += _gap()

    for cat in TL.CATS:
        if cat[0] not in cats:
            continue
        sub = [x for x in items if x["cat"] == cat[0]]
        if not sub:
            continue
        h = sum(1 for x in sub if x["installed"])
        L += [section("%s  %d/%d" % (cat[1], h, len(sub)), w)]
        rows = []
        for it in sub:
            mk, mc = ("√", T.ok) if it["installed"] else ("·", T.mute)
            rows.append([
                (mk, mc),
                (U.dtrunc(it["name"], 18), T.val if it["installed"] else T.mute),
                it["what"],
                (it["risk_label"], LEVEL_COLOR.get(it["risk_level"], T.mute)),
            ])
        L += table([Col("", "c", 1), Col("工具", "l", 18),
                    Col("用途", "l", 12, flex=True), Col("风险", "r", 6)],
                   rows, w)
        L += _gap()

    # 需自行下载的（含「这个系源里没有」的）
    manual = [x for x in items
              if not x["installed"] and (not x["pkg_here"] or not x["bulk"]) and x["url"]]
    if manual:
        L += [section("需自行下载 / 随 SDK 安装（%d）" % len(manual), w)]
        nw = min(24, max(U.dwidth(x["name"]) for x in manual) + 2)
        for it in manual:
            L.append(paint(" " + U.dfit(it["name"], nw), T.key) +
                     paint(U.dtrunc(it["url"], max(10, w - nw - 1)), T.mute))
        L += _gap()

    # 风险图例
    L += [section("风险标记", w)]
    legend = [
        ("light", "看一眼就走，随时可跑"),
        ("load", "会占满 CPU / GPU / 磁盘，别在业务高峰跑"),
        ("boot", "要改引导项并重启，进专用环境里做"),
        ("flash", "写固件不可逆，务必先备份"),
        ("build", "发行版没包，要先自己编译"),
    ]
    for key, desc in legend:
        label, lvl = TL.RISK[key]
        head = " " + U.dfit(label, 8)
        if U.dwidth(head) + U.dwidth(desc) <= w:
            L.append(paint(head, LEVEL_COLOR.get(lvl, T.mute)) + paint(desc, T.mute))
        else:
            L.append(paint(head, LEVEL_COLOR.get(lvl, T.mute)))
            L += _para(desc, w, T.mute, indent="          ")
    L += _gap()
    L += _para("Enter 进入操作模式（↑↓ 选条目，Enter 执行）；各检测页按 t 直接操作本页工具。",
               w, T.dim)
    L += _para("部件 → 工具对照：hwbox --map（Markdown 版 --map-md）", w, T.dim)
    return L


def tools_action_page(w, acts, sel, task, scope="", show_log=False):
    """外部工具的操作模式：↑↓ 选条目，Enter 执行，Esc/q 返回，输出实时滚在这里。"""
    title = ("%s · 外部工具" % scope) if scope else "综合测试 · 外部工具"
    if task and task.get("kind") != "tool":
        task = None
    L = [section(title, w, T.title)]
    L += _para("↑↓ 选条目  Enter 执行  x 终止  Esc/q 返回。要 root 的会先问一次 "
               "sudo 密码；输出实时显示在下面，同时留一份 /tmp/hwbox-tool.log。", w, T.dim)
    L.append("")
    if task and task.get("running"):
        L.append(paint(" 正在执行：%s  %s" % (task.get("name", ""),
                                          task.get("progress", "")), T.warn))
        L.append("")
    elif task and (task.get("result") or task.get("log")):
        L.append(paint(" " + (task.get("result") or "已结束"), T.ok))
        L.append("")
    if not acts:
        L.append(paint(" 当前没有可操作的条目（都已装好，或本机缺编译前置 / 只能手动下载）", T.mute))
        return L
    rows = []
    for i, a in enumerate(acts):
        mark = "▸" if i == sel else " "
        rows.append([(mark, T.key if i == sel else T.mute),
                     (U.dtrunc(a["name"], 22), T.val if i == sel else T.mute),
                     (a["label"], T.mute)])
    has_log = bool(task and (task.get("log") or task.get("running")
                             or task.get("result")))
    if not (show_log and has_log):
        # 列表视图：选完条目按 Enter 后才切到实时日志
        L += table([Col("", "c", 1), Col("条目", "l", 22),
                    Col("动作", "l", 12, flex=True)], rows, w)
        if has_log:
            L.append("")
            L.append(paint(" Enter 查看/再执行当前条目；Esc/q 返回", T.dim))
        return L

    tail = (task.get("log") or [])[-14:]
    L += [section("实时输出", w)]
    if not tail:
        L.append(paint(" 等待输出…", T.mute))
    for line in tail:
        color = T.val if line.startswith("$") else (
            T.bad if line.startswith("[") and ("失败" in line or "超时" in line) else T.mute)
        segs = U.wrap_mixed(line, w - 4, indent="   ")
        for i, seg in enumerate(segs):
            L.append(paint(seg, color if i == 0 else T.mute))
    if not (task and task.get("running")):
        L.append("")
        L.append(paint(" Enter 再执行一次   Esc/q 返回条目列表", T.dim))
    return L
