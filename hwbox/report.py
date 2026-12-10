"""hwbox 文本报告生成。"""

import datetime
import os

from . import collect as COL
from . import disk as DK
from . import util as U

VERSION = "0.1.0"
WIDTH = 68                        # 报告正文宽度，与页头分隔线一致


def _r(key, value, kw=12, indent=2):
    """按显示宽度对齐的键值行；值过长时折行，续行对齐到值列。"""
    pad = " " * indent + U.dpad(key, kw)
    val = str(value)
    if U.dwidth(pad) + U.dwidth(val) <= WIDTH:
        return pad + val
    room = max(16, WIDTH - indent - kw)
    parts = U.wrap_words(val, room)
    return pad + ("\n" + " " * (indent + kw)).join(parts)


def build_text(hide_serial=False):
    """生成报告全文。"""
    L = []
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    L.append("=" * 68)
    L.append("  hwbox 硬件检测报告")
    L.append("  生成时间  %s" % now)
    L.append("  工具版本  %s" % VERSION)
    L.append("=" * 68)
    L.append("")

    # 系统
    L.append("[ 系统 ]")
    bd = COL.board_info()
    L.append(_r("主机名", COL.hostname()))
    L.append(_r("操作系统", COL.os_pretty()))
    L.append(_r("内核", COL.kernel()))
    L.append(_r("架构", COL.arch()))
    if bd.get("product"):
        L.append(_r("设备型号", ("%s %s" % (bd.get("vendor", ""), bd["product"])).strip()))
    if bd.get("board"):
        L.append(_r("主板", ("%s %s" % (bd.get("board_vendor", ""), bd["board"])).strip()))
    if bd.get("bios"):
        L.append(_r("BIOS", "%s %s (%s)" % (bd.get("bios_vendor", ""), bd["bios"],
                                            bd.get("bios_date", ""))))
    virt, vtype = COL.virtualization()
    if virt:
        L.append(_r("虚拟化", vtype or "是"))
    L.append(_r("运行时间", U.fmt_dur(COL.uptime())))
    la = COL.loadavg()
    if la:
        L.append(_r("平均负载", "%s / %s / %s" % (la["1"], la["5"], la["15"])))
    L.append("")

    # CPU
    c = COL.cpu_info()
    sockets = c.get("sockets") or 1
    L.append("[ 处理器 ]")
    L.append(_r("型号", ("%d × " % sockets if sockets > 1 else "") +
                (c.get("model") or "未知")))
    L.append(_r("厂商", c.get("vendor") or "—"))
    L.append(_r("路数", "%d 路" % sockets if sockets > 1 else "单路"))
    L.append(_r("核心", "%s 核 / %s 线程" % (c.get("cores"), c.get("threads"))))
    for p in c.get("packages") or []:
        if sockets > 1:
            L.append("    CPU%s  %s  %s 核 / %s 线程" % (
                p.get("id", "?"), p.get("model", "—"),
                p.get("cores", "—"), p.get("threads", "—")))
    if COL.cpu_freq_now():
        L.append(_r("当前频率", U.fmt_hz(COL.cpu_freq_now())))
    if c.get("cache"):
        L.append(_r("缓存", c["cache"]))
    caches = COL.cpu_caches()
    if caches:
        L.append(_r("缓存层级", "  ".join("L%d %s %s" % (l, t, s) for l, t, s in caches)))
    t = COL.cpu_temp()
    if t is not None:
        L.append(_r("温度", "%.0f °C" % t))
    flags = c.get("flags") or []
    if flags:
        key = [f for f in ("sse4_2", "avx", "avx2", "avx512f", "aes", "sha_ni")
               if f in flags]
        L.append(_r("关键指令集", " ".join(x.upper() for x in key) or "—"))
        L.append(_r("", "共 %d 项：%s" % (len(flags), " ".join(flags))))
    L.append("")

    # 内存
    m = COL.mem_info()
    L.append("[ 内存 ]")
    if m.get("total"):
        pct = (m.get("used") or 0) * 100.0 / m["total"]
        L.append(_r("总容量", U.fmt_bytes(m["total"])))
        L.append(_r("已用", "%s (%.1f%%)" % (U.fmt_bytes(m.get("used")), pct)))
        L.append(_r("可用", U.fmt_bytes(m.get("available"))))
        if m.get("swap_total"):
            L.append(_r("交换分区", "%s / %s" % (U.fmt_bytes(m.get("swap_used")),
                                              U.fmt_bytes(m["swap_total"]))))
    slots = COL.mem_slots()
    mods = [mo for mo in slots if mo.get("populated")] if slots else COL.mem_modules()
    if mods:
        L.append(_r("内存条", "%d 条" % len(mods)))
        if slots:
            L.append(_r("插槽", "共 %d 个，已插 %d，空 %d" % (
                len(slots), len(mods), len(slots) - len(mods))))
        for mo in mods:
            L.append("    " + "  ".join([
                U.dpad(mo.get("Locator", "—"), 6),
                U.dpad(mo.get("Size", "—"), 8),
                U.dpad(mo.get("Type", "—"), 6),
                U.dpad(mo.get("Speed", mo.get("Configured Memory Speed", "—")), 12),
                str(mo.get("Part Number", "—")),
            ]))
    else:
        st = COL.mem_status()
        if not U.have("dmidecode"):
            L.append(_r("内存条", "未读取（没装 dmidecode）"))
        elif st.get("need_auth"):
            L.append(_r("内存条", "未读取（执行 hwbox --authorize 后可读）"))
        else:
            L.append(_r("内存条", "本机没有提供 DMI 内存表"))
    L.append("")

    # 磁盘
    disks = DK.list_disks()
    L.append("[ 存储 ]")
    if not disks:
        L.append("  未检测到物理磁盘")
    for d in disks:
        L.append("  ── %s ──" % d["node"])
        L.append(_r("型号", d["model"], kw=10, indent=4))
        if d.get("serial") and not hide_serial:
            L.append(_r("序列号", d["serial"], kw=10, indent=4))
        L.append(_r("容量", U.fmt_bytes(d["size"]), kw=10, indent=4))
        L.append(_r("介质", "%s / %s" % (d["media"], d["bus"]), kw=10, indent=4))
        mount = DK.primary_mount(d["node"])
        u = DK.usage(mount)
        if u:
            L.append(_r("占用", "%s  %s / %s (%.1f%%)" % (
                mount, U.fmt_bytes(u["used"]), U.fmt_bytes(u["total"]), u["pct"]),
                kw=10, indent=4))
        s = DK.smart(d["node"])
        lvl, msg = DK.smart_verdict(s)
        tag = {"ok": "正常", "warn": "注意", "bad": "异常", "unknown": "未知"}.get(lvl, "—")
        L.append(_r("SMART", "%s（%s）" % (tag, msg), kw=10, indent=4))
        if not s.get("error"):
            bits = []
            if s.get("temp") is not None:
                bits.append("温度 %s°C" % s["temp"])
            if s.get("power_on_hours") is not None:
                bits.append("通电 %s 小时" % U.fmt_num(s["power_on_hours"]))
            if s.get("wear") is not None:
                bits.append("寿命消耗 %s%%" % s["wear"])
            if bits:
                L.append(_r("", "  ".join(bits), kw=10, indent=4))
        parts = DK.partitions(d["node"])
        for p in parts:
            L.append("      " + "  ".join([
                U.dpad(p["name"], 14),
                U.dpad(U.fmt_bytes(p["size"]), 9, "r"),
                U.dpad(p["fstype"], 8),
                U.dpad(p["label"] or "-", 10),
                p["mount"] or "未挂载",
            ]))
    L.append("")

    # 显卡
    gpus = COL.gpu_list()
    nv = COL.gpu_nvidia()
    L.append("[ 显卡 ]")
    for g in gpus:
        L.append(_r(g.get("slot", "—"), "%s  [%s]" % (g.get("name", "—"), g.get("pci_id", "—"))))
    for i, x in enumerate(nv):
        L.append(_r("NVIDIA #%s" % x.get("index", i),
                    "%s  驱动 %s  显存 %s MB  温度 %s  利用率 %s%%" % (
                        x.get("name", "—"), x.get("driver", "—"), x.get("mem", "—"),
                        x.get("temp", "—"), x.get("util", "—"))))
    if not gpus and not nv:
        L.append("  未发现独立显卡")
    L.append("")

    # 网络
    L.append("[ 网络 ]")
    addrs = COL.net_addrs()
    for i in COL.net_ifaces():
        a = addrs.get(i["name"], {})
        L.append("  " + "  ".join([
            U.dpad(i["name"], 10),
            U.dpad(i["state"].upper(), 5),
            U.dpad(("%s Mb/s" % i["speed"]) if i["speed"] else "-", 10),
            U.dpad(", ".join(a.get("ipv4", [])) or "-", 16),
            i["mac"],
        ]))
    L.append("")

    # 传感器
    hw = COL.hwmon_list()
    if hw:
        L.append("[ 传感器 ]")
        for it in hw:
            if it["kind"] == "temp":
                L.append("  %s %s %.1f °C" % (U.dpad(it["chip"], 16),
                                             U.dpad(it["label"], 22), it["value"]))
            elif it["kind"] == "fan":
                L.append("  %s %s %.0f RPM" % (U.dpad(it["chip"], 16),
                                              U.dpad(it["label"], 22), it["value"]))
            elif it["kind"] == "power":
                L.append("  %s %s %.1f W" % (U.dpad(it["chip"], 16),
                                            U.dpad(it["label"], 22), it["value"]))
        L.append("")

    # 评估
    L.append("[ 评估 ]")
    issues = 0
    unknown = []
    for d in disks:
        s = DK.smart(d["node"])
        lvl, msg = DK.smart_verdict(s)
        if lvl == "bad":
            L.append("  [异常] %s %s" % (d["node"], msg))
            issues += 1
        elif lvl == "warn":
            L.append("  [注意] %s %s" % (d["node"], msg))
            issues += 1
        elif lvl == "unknown":
            unknown.append(d["node"])
    if unknown:
        # 读不到必须说出来，否则报告看着「各项正常」，其实健康数据是空的
        if not DK.smartctl_available():
            why = "未安装 smartmontools"
        elif DK.smart(unknown[0]).get("need_auth"):
            why = "执行 hwbox --authorize 后可读"
        else:
            why = "这些盘不提供 SMART"
        L.append("  [注意] %d 块盘的 SMART 读不到（%s）：%s"
                 % (len(unknown), why, "、".join(unknown)))
        issues += 1
    if t is not None and t >= 80:
        L.append("  [注意] 处理器温度 %.0f°C" % t)
        issues += 1
    fu = COL.failed_units()
    if fu:
        L.append("  [注意] %d 个 systemd 单元失败：%s" % (len(fu), "、".join(fu[:5])))
        issues += 1
    if issues == 0:
        L.append("  各项检查未见异常")
    L.append("")
    L.append("=" * 68)
    L.append("  报告由 hwbox %s 生成" % VERSION)
    return "\n".join(L) + "\n"


def build(path, hide_serial=False):
    """写入文件，返回路径。"""
    txt = build_text(hide_serial)
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(txt)
    return path
