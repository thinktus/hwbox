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
def disk(w, sel=0):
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
    L += related_tools("disk", w)
    return L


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
    L += related_tools("gpu", w)
    return L


# ============================================================
#  网络
# ============================================================
def net(w):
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
    L += related_tools("net", w)
    return L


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
        return L

    if mine and task.get("cancelled"):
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
        return L
    if mine and task.get("error"):
        L.append(paint(" 测试失败：" + str(task["error"]), T.bad))
        L.append("")
        L.append(paint(" 按 Enter 重新测试", T.head))
        return L

    if st.get("done"):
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
        return L

    L.append(paint(" 按 Enter 开始 60 秒 CPU 满载测试", T.head))
    L.append("")
    L.append(paint(" 说明：", T.mute))
    L += _para("· 会让所有核心跑满，期间机器会变慢，生产环境慎用", w, T.warn, indent="   ")
    L += _para("· 只跑本地计算，不写磁盘，不占网络", w, T.mute, indent="   ")
    L += _para("· 建议先看一眼传感器页，确认温度起点正常", w, T.mute, indent="   ")
    return L


# ============================================================
#  报告
# ============================================================
def report_page(w):
    L = []
    L += [section("导出报告", w)]
    for _l in U.wrap(" 把当前机器的检测结果整理成纯文本报告，方便存档或贴到工单里",
                     w - 1, indent=" "):
        L.append(paint(_l, T.mute))
    L.append("")
    L.append(paint(" 按 Enter 生成并保存", T.head))
    L.append("")
    L.append(paint(" 默认路径：~/hwbox-report.txt", T.mute))
    L.append("")
    L.append(paint(" 报告包含：", T.mute))
    for item in ("系统与机型", "处理器规格与缓存", "内存容量与插槽",
                 "磁盘列表、SMART 健康、分区", "显卡与驱动", "网络接口与地址",
                 "传感器读数", "健康评估结论"):
        L.append(paint("   · " + item, T.mute))
    L.append("")
    L += _para("不含序列号以外的敏感信息，序列号可用 --no-serial 隐藏", w, T.dim)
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
