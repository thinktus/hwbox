"""hwbox 单文件 HTML 报告：给客户、存档、打印成 PDF。

不引第三方库、不联外网 —— 样式和图表全部内联，一个文件发给谁都打得开。
打印用浏览器自带的那套（Ctrl+P），或者装了 Chromium 内核的浏览器时
直接调 headless 打成 PDF（见 to_pdf）。
"""

import datetime
import html
import os
import shutil
import subprocess
import tempfile

from . import collect as COL
from . import disk as DK
from . import health as HEALTH
from . import util as U

VERSION = "0.1.0"

LEVEL_TEXT = {"ok": "正常", "warn": "注意", "bad": "异常", "unknown": "未知"}
LEVEL_HEX = {"ok": "#12a150", "warn": "#c47f0a", "bad": "#d2354a", "unknown": "#6b7280"}

CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f4f6f9;color:#1b2430;
  font:14px/1.65 -apple-system,"Segoe UI","Noto Sans CJK SC","Microsoft YaHei",sans-serif}
.page{max-width:820px;margin:0 auto;padding:34px 30px 56px;background:#fff;
  box-shadow:0 1px 3px rgba(16,24,40,.08)}
h1{margin:0;font-size:23px;letter-spacing:-.01em}
h2{margin:34px 0 10px;font-size:15px;letter-spacing:.02em;
  padding-bottom:6px;border-bottom:1px solid #e3e8ef;color:#0f172a}
h2 .count{float:right;font-weight:400;color:#7b8794;font-size:12px}
.masthead{display:flex;justify-content:space-between;gap:20px;align-items:flex-start;
  padding-bottom:16px;border-bottom:2px solid #1b2430}
.masthead .meta{font-size:12px;color:#66707d;text-align:right;line-height:1.7;
  white-space:nowrap}
.masthead .sub{margin-top:5px;font-size:12.5px;color:#66707d}
.verdict{margin:18px 0 4px;padding:14px 16px;border-radius:8px;border:1px solid #e3e8ef;
  background:#fafbfd}
.verdict .hd{display:flex;align-items:center;gap:10px;font-weight:600;font-size:14px}
.pill{display:inline-block;padding:2px 9px;border-radius:99px;font-size:11.5px;
  font-weight:600;color:#fff}
.verdict ul{margin:9px 0 0;padding-left:20px}
.verdict li{margin:3px 0}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px 26px}
.kv{display:flex;gap:10px;padding:3px 0;border-bottom:1px dashed #eef1f5}
.kv .k{flex:0 0 92px;color:#66707d}
.kv .v{flex:1;min-width:0;word-break:break-word}
table{width:100%;border-collapse:collapse;font-size:12.5px;margin-top:6px}
th,td{padding:6px 9px;text-align:left;border-bottom:1px solid #eef1f5;vertical-align:top}
th{background:#f7f9fc;font-weight:600;color:#49525e;font-size:11.5px;
  letter-spacing:.03em;text-transform:uppercase}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
.disk{margin-top:12px;padding:13px 15px;border:1px solid #e3e8ef;border-radius:8px}
.disk .dh{display:flex;align-items:baseline;gap:9px;flex-wrap:wrap}
.disk .dh b{font-size:14px}
.disk .dh .model{color:#49525e}
.bar{height:7px;border-radius:99px;background:#edf0f4;overflow:hidden;margin:7px 0 2px}
.bar > i{display:block;height:100%;border-radius:99px}
.bar-row{display:flex;align-items:center;gap:9px;font-size:12px;margin:6px 0}
.bar-row .name{flex:0 0 150px;color:#49525e;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}
.bar-row .bar{flex:1;margin:0}
.bar-row .val{flex:0 0 84px;text-align:right;font-variant-numeric:tabular-nums}
.tag{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11px;
  border:1px solid currentColor}
.mono{font-family:ui-monospace,"SFMono-Regular",Consolas,"Noto Sans Mono",monospace;
  font-size:11.5px}
.muted{color:#7b8794}
.foot{margin-top:38px;padding-top:12px;border-top:1px solid #e3e8ef;
  font-size:11.5px;color:#8a95a1;display:flex;justify-content:space-between;gap:12px}
@media print{
  body{background:#fff}
  .page{box-shadow:none;max-width:none;padding:0 8mm}
  h2{break-after:avoid}
  .disk,tr,table{break-inside:avoid}
}
@page{size:A4;margin:14mm 12mm}
"""


def _e(s):
    return html.escape("—" if s is None or s == "" else str(s))


def _kv(k, v):
    return '<div class="kv"><span class="k">%s</span><span class="v">%s</span></div>' % (
        _e(k), _e(v))


def _bar(pct, color):
    p = max(0.0, min(100.0, float(pct or 0)))
    return '<div class="bar"><i style="width:%.1f%%;background:%s"></i></div>' % (p, color)


def _pct_color(pct):
    p = float(pct or 0)
    if p >= 92:
        return LEVEL_HEX["bad"]
    if p >= 80:
        return LEVEL_HEX["warn"]
    return "#2b8ad6"


def _section(title, body, count=""):
    c = '<span class="count">%s</span>' % _e(count) if count else ""
    return "<h2>%s%s</h2>%s" % (_e(title), c, body)


def build_html(hide_serial=False):
    """生成完整 HTML（单文件，自带样式，无外链）。"""
    now = datetime.datetime.now()
    bd = COL.board_info()
    c = COL.cpu_info()
    m = COL.mem_info()
    disks = DK.list_disks()
    gpus = COL.gpu_list()
    nvs = COL.gpu_nvidia()
    hw = COL.hwmon_list()
    ifaces = COL.net_ifaces()
    addrs = COL.net_addrs()
    ctemp = COL.cpu_temp()

    # ---- 结论 ----
    findings = []
    level = "ok"
    disks_info = []
    for d in disks:
        s = DK.smart(d["node"])
        lvl, msg = DK.smart_verdict(s)
        mount = DK.primary_mount(d["node"])
        u = DK.usage(mount)
        disks_info.append((d, s, lvl, msg, mount, u))
        if lvl == "bad":
            level = "bad"
            findings.append((lvl, "%s %s：%s" % (d["node"], d.get("model", ""), msg)))
        elif lvl == "warn" and level != "bad":
            level = "warn"
            findings.append((lvl, "%s %s：%s" % (d["node"], d.get("model", ""), msg)))
        if u and u["pct"] >= 92:
            level = "bad" if level != "bad" else level
            findings.append(("bad", "%s 已用 %.0f%%（%s），建议清理或扩容"
                             % (mount, u["pct"], U.fmt_bytes(u["total"]))))
    for it in HEALTH.evaluate(disks, m, ctemp):
        lv = it.get("level", "ok")
        if lv in ("bad", "warn"):
            if lv == "bad":
                level = "bad"
            elif level != "bad":
                level = "warn"
            findings.append((lv, it.get("text", "")))
    fu = COL.failed_units()
    if fu:
        if level != "bad":
            level = "warn"
        findings.append(("warn", "%d 个 systemd 单元启动失败：%s"
                         % (len(fu), "、".join(fu[:4]))))

    verdict_map = {
        "ok": ("可以放心用", "各项检查未见异常"),
        "warn": ("能用，但有几处要注意", "下面这些不致命，建议排期处理"),
        "bad": ("有需要立刻处理的问题", "先看下面这些，别拖"),
    }
    v_title, v_desc = verdict_map.get(level, verdict_map["ok"])
    if findings:
        seen = set()
        items = []
        for lv, txt in findings:
            if txt in seen:
                continue
            seen.add(txt)
            items.append('<li><span class="pill" style="background:%s">%s</span> %s</li>'
                         % (LEVEL_HEX.get(lv, "#6b7280"),
                            _e(LEVEL_TEXT.get(lv, "—")), _e(txt)))
        v_body = "<ul>%s</ul>" % "".join(items)
    else:
        v_body = '<div class="muted" style="margin-top:6px">%s</div>' % _e(v_desc)

    # ---- 系统 ----
    sys_rows = [
        _kv("主机名", COL.hostname()),
        _kv("操作系统", COL.os_pretty()),
        _kv("内核", COL.kernel()),
        _kv("架构", COL.arch()),
        _kv("运行时间", U.fmt_dur(COL.uptime())),
    ]
    la = COL.loadavg()
    if la:
        sys_rows.append(_kv("平均负载", "%s / %s / %s" % (la["1"], la["5"], la["15"])))
    if bd.get("product"):
        sys_rows.append(_kv("设备型号", ("%s %s" % (bd.get("vendor", ""),
                                                 bd["product"])).strip()))
    if bd.get("board"):
        sys_rows.append(_kv("主板", ("%s %s" % (bd.get("board_vendor", ""),
                                             bd.get("board", ""))).strip()))
    if bd.get("bios"):
        sys_rows.append(_kv("BIOS", "%s %s (%s)" % (bd.get("bios_vendor", ""),
                                                  bd.get("bios", ""),
                                                  bd.get("bios_date", ""))))
    virt, vtype = COL.virtualization()
    if virt:
        sys_rows.append(_kv("虚拟化", vtype or "是"))
    sys_html = '<div class="grid">%s</div>' % "".join(sys_rows)

    # ---- 处理器 ----
    sockets = c.get("sockets") or 1
    cpu_rows = [
        _kv("型号", ("%d × " % sockets if sockets > 1 else "") + (c.get("model") or "未知")),
        _kv("路数", "%d 路" % sockets if sockets > 1 else "单路"),
        _kv("核心", "%s 核 / %s 线程" % (c.get("cores"), c.get("threads"))),
    ]
    for p in c.get("packages") or []:
        if sockets > 1:
            cpu_rows.append(_kv("CPU%s" % p.get("id", "?"),
                                "%s · %s 核 / %s 线程" % (
                                    p.get("model", "—"), p.get("cores", "—"),
                                    p.get("threads", "—"))))
    f = COL.cpu_freq_now()
    if f:
        cpu_rows.append(_kv("当前频率", U.fmt_hz(f)))
    if c.get("cache"):
        cpu_rows.append(_kv("缓存", c["cache"]))
    if ctemp is not None:
        cpu_rows.append(_kv("温度", "%.0f °C" % ctemp))
    flags = c.get("flags") or []
    if flags:
        key = [x for x in ("sse4_2", "avx", "avx2", "avx512f", "aes", "sha_ni")
               if x in flags]
        cpu_rows.append(_kv("关键指令集", " ".join(x.upper() for x in key) or "—"))
    cpu_html = '<div class="grid">%s</div>' % "".join(cpu_rows)
    if flags:
        # 完整指令集 80 多项，报告里只是噪声：给个总数，细项留在终端版和 --dump 里
        cpu_html += ('<div class="muted" style="margin-top:8px;font-size:12px">'
                     '指令集共 %d 项</div>' % len(flags))

    # ---- 内存 ----
    if m.get("total"):
        pct = (m.get("used") or 0) * 100.0 / m["total"]
        mem_html = ('<div class="bar-row"><span class="name">已用 %s / %s</span>'
                    '<div class="bar"><i style="width:%.1f%%;background:%s"></i></div>'
                    '<span class="val">%.1f%%</span></div>'
                    % (_e(U.fmt_bytes(m.get("used"))), _e(U.fmt_bytes(m["total"])),
                       pct, _pct_color(pct), pct))
        swap = ""
        if m.get("swap_total"):
            swap = _kv("交换分区", "%s / %s" % (U.fmt_bytes(m.get("swap_used")),
                                              U.fmt_bytes(m["swap_total"])))
        mem_html += '<div class="grid">%s</div>' % "".join([
            _kv("总容量", U.fmt_bytes(m["total"])),
            _kv("可用", U.fmt_bytes(m.get("available"))),
        ] + ([swap] if swap else []))
    else:
        mem_html = '<div class="muted">未读到内存信息</div>'
    slots = COL.mem_slots()
    mods = [mo for mo in slots if mo.get("populated")] if slots else COL.mem_modules()
    if mods:
        if slots:
            mem_html += ('<div class="muted" style="margin-top:8px;font-size:12px">'
                         '插槽共 %d 个，已插 %d 条，空 %d 个</div>'
                         % (len(slots), len(mods), len(slots) - len(mods)))
        rows = "".join(
            "<tr><td>%s</td><td class=\"num\">%s</td><td>%s</td><td class=\"num\">%s</td>"
            "<td class=\"mono\">%s</td></tr>"
            % (_e(mo.get("Locator", "—")), _e(mo.get("Size", "—")),
               _e(mo.get("Type", "—")),
               _e(mo.get("Speed", mo.get("Configured Memory Speed", "—"))),
               _e(mo.get("Part Number", "—")))
            for mo in mods)
        mem_html += ('<table><thead><tr><th>槽位</th><th class="num">容量</th><th>类型</th>'
                     '<th class="num">频率</th><th>型号</th></tr></thead><tbody>%s</tbody>'
                     '</table>' % rows)
    else:
        st = COL.mem_status()
        if not U.have("dmidecode"):
            why = "没装 dmidecode"
        elif st.get("need_auth"):
            why = "执行 hwbox --authorize 后可读"
        else:
            why = "本机没有提供 DMI 内存表"
        mem_html += ('<div class="muted" style="margin-top:8px;font-size:12px">'
                     '内存条明细未读取（%s）</div>' % _e(why))

    # ---- 存储 ----
    disk_html = []
    for (d, s, lvl, msg, mount, u) in disks_info:
        head = ['<b>%s</b>' % _e(d.get("model") or "未知型号"),
                '<span class="muted">%s · %s · %s</span>'
                % (_e(d["node"]), _e(U.fmt_bytes(d.get("size"))), _e(d.get("bus"))),
                '<span class="tag" style="color:%s">SMART %s</span>'
                % (LEVEL_HEX.get(lvl, "#6b7280"), _e(LEVEL_TEXT.get(lvl, "—")))]
        body = []
        if u:
            body.append('<div class="bar-row"><span class="name">%s</span>'
                        '<div class="bar"><i style="width:%.1f%%;background:%s"></i></div>'
                        '<span class="val">%.1f%%</span></div>'
                        % (_e(mount), u["pct"], _pct_color(u["pct"]), u["pct"]))
        stats = []
        if s.get("temp") is not None:
            stats.append(_kv("温度", "%s °C" % s["temp"]))
        if s.get("power_on_hours") is not None:
            stats.append(_kv("通电时间", "%s 小时" % U.fmt_num(s["power_on_hours"])))
        if s.get("wear") is not None:
            stats.append(_kv("寿命消耗", "%s %%" % s["wear"]))
        if s.get("reallocated") is not None:
            stats.append(_kv("重映射扇区", s["reallocated"]))
        if s.get("start_stop") is not None:
            stats.append(_kv("启停次数", s["start_stop"]))
        if not s.get("error") and d.get("serial") and not hide_serial:
            stats.append(_kv("序列号", d["serial"]))
        if stats:
            body.append('<div class="grid" style="margin-top:8px">%s</div>'
                        % "".join(stats))
        if msg:
            body.append('<div class="muted" style="margin-top:6px">%s</div>' % _e(msg))
        parts = DK.partitions(d["node"])
        if parts:
            prow = "".join(
                '<tr><td class="mono">%s</td><td class="num">%s</td><td>%s</td>'
                '<td>%s</td><td class="mono">%s</td></tr>'
                % (_e(p["name"]), _e(U.fmt_bytes(p["size"])), _e(p["fstype"]),
                   _e(p["label"] or "-"), _e(p["mount"] or "未挂载")) for p in parts)
            body.append('<table><thead><tr><th>分区</th><th class="num">大小</th>'
                        '<th>文件系统</th><th>卷标</th><th>挂载点</th></tr></thead>'
                        '<tbody>%s</tbody></table>' % prow)
        disk_html.append('<div class="disk"><div class="dh">%s</div>%s</div>'
                         % ("".join(head), "".join(body)))
    if not disk_html:
        disk_html.append('<div class="muted">未检测到物理磁盘</div>')

    # ---- 显卡 ----
    gpu_rows = []
    for g in gpus:
        gpu_rows.append("<tr><td class=\"mono\">%s</td><td>%s</td><td class=\"mono\">%s</td></tr>"
                        % (_e(g.get("slot")), _e(g.get("name")), _e(g.get("pci_id"))))
    for x in nvs:
        gpu_rows.append('<tr><td class="mono">NVIDIA #%s</td><td>%s</td>'
                        '<td class="mono">驱动 %s · %s MB · %s°C · %s%%</td></tr>'
                        % (_e(x.get("index")), _e(x.get("name")), _e(x.get("driver")),
                           _e(x.get("mem")), _e(x.get("temp")), _e(x.get("util"))))
    gpu_html = ('<table><thead><tr><th>位置</th><th>适配器</th><th>标识</th></tr></thead>'
                '<tbody>%s</tbody></table>' % "".join(gpu_rows)) if gpu_rows \
        else '<div class="muted">未发现独立显卡</div>'

    # ---- 传感器 ----
    sens = []
    for it in hw:
        if it["kind"] == "temp":
            pct = max(0, min(100, (it["value"] - 20) / 70.0 * 100))
            color = LEVEL_HEX["bad"] if it["value"] >= 80 else (
                LEVEL_HEX["warn"] if it["value"] >= 65 else LEVEL_HEX["ok"])
            sens.append('<div class="bar-row"><span class="name">%s · %s</span>'
                        '<div class="bar"><i style="width:%.0f%%;background:%s"></i></div>'
                        '<span class="val">%.1f °C</span></div>'
                        % (_e(it["chip"]), _e(it["label"]), pct, color, it["value"]))
        elif it["kind"] == "fan":
            sens.append('<div class="bar-row"><span class="name">%s · %s</span>'
                        '<span style="flex:1"></span>'
                        '<span class="val">%.0f RPM</span></div>'
                        % (_e(it["chip"]), _e(it["label"]), it["value"]))
        elif it["kind"] == "power":
            sens.append('<div class="bar-row"><span class="name">%s · %s</span>'
                        '<span style="flex:1"></span>'
                        '<span class="val">%.1f W</span></div>'
                        % (_e(it["chip"]), _e(it["label"]), it["value"]))
    sens_html = "".join(sens) if sens else '<div class="muted">没有可读的传感器</div>'

    # ---- 网络 ----
    nrow = []
    for i in ifaces:
        a = addrs.get(i["name"], {})
        nrow.append('<tr><td class="mono">%s</td><td>%s</td><td class="num">%s</td>'
                    '<td class="mono">%s</td><td class="mono">%s</td></tr>'
                    % (_e(i["name"]), _e(i["state"].upper()),
                       _e(("%s Mb/s" % i["speed"]) if i["speed"] else "—"),
                       _e(", ".join(a.get("ipv4", [])) or "—"), _e(i["mac"])))
    net_html = ('<table><thead><tr><th>接口</th><th>状态</th><th class="num">速率</th>'
                '<th>IPv4</th><th>MAC</th></tr></thead><tbody>%s</tbody></table>'
                % "".join(nrow)) if nrow else '<div class="muted">没有网络接口</div>'

    stamp = now.strftime("%Y-%m-%d %H:%M")
    rows_out = [
        ('<div class="masthead"><div><h1>硬件检测报告</h1>'
         '<div class="sub">%s · %s</div></div>'
         '<div class="meta">生成时间 %s<br>hwbox %s · %s</div></div>'
         % (_e(COL.hostname()), _e(COL.os_pretty()), _e(stamp), _e(VERSION),
            _e(COL.kernel()))),
        ('<div class="verdict"><div class="hd"><span class="pill" style="background:%s">%s</span>'
         '%s</div>%s</div>'
         % (LEVEL_HEX.get(level, "#6b7280"), _e(LEVEL_TEXT.get(level, "—")),
            _e(v_title), v_body)),
        _section("系统", sys_html),
        _section("处理器", cpu_html, "%s%s 核 / %s 线程" % (
            ("%d 路 × " % sockets) if sockets > 1 else "",
            c.get("cores"), c.get("threads"))),
        _section("内存", mem_html),
        _section("存储", "".join(disk_html), "%d 块设备" % len(disks)),
        _section("显卡", gpu_html),
        _section("传感器", sens_html),
        _section("网络", net_html, "%d 个接口" % len(ifaces)),
        ('<div class="foot"><span>本报告由 hwbox %s 采集生成，数值为采集时刻的快照。</span>'
         '<span>%s</span></div>' % (_e(VERSION), _e(stamp))),
    ]
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>hwbox 硬件检测报告 · %s</title><style>%s</style></head>"
            "<body><div class=\"page\">%s</div></body></html>"
            % (_e(COL.hostname()), CSS, "".join(rows_out)))


def default_name(ext):
    d = datetime.datetime.now()
    return "hwbox-report-%s.%s" % (d.strftime("%Y%m%d-%H%M"), ext)


def build(path, hide_serial=False):
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_html(hide_serial))
    return path


# ============================================================
#  HTML → PDF：借 Chromium 内核浏览器的打印能力
# ============================================================
CHROME_CANDIDATES = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "microsoft-edge", "microsoft-edge-stable", "brave-browser", "chrome",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/snap/bin/chromium",
]


def find_chrome():
    for c in CHROME_CANDIDATES:
        p = shutil.which(c) if not os.path.isabs(c) else (c if os.path.exists(c) else None)
        if p:
            return p
    return ""


def to_pdf(html_path, pdf_path, timeout=90):
    """返回 (是否成功, 说明)。没有 Chromium 内核时退回「自己开浏览器 Ctrl+P」。"""
    exe = find_chrome()
    if not exe:
        return False, ("没找到 Chromium 内核的浏览器（Chrome / Edge / Chromium / Brave）。"
                       "用浏览器打开 HTML 报告后按 Ctrl+P 选「另存为 PDF」即可。")
    url = "file:///" + os.path.abspath(html_path).replace("\\", "/").lstrip("/")
    argv = [exe, "--headless=new", "--disable-gpu", "--no-sandbox",
            "--no-pdf-header-footer", "--virtual-time-budget=3000",
            "--print-to-pdf=" + os.path.abspath(pdf_path), url]
    try:
        subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return False, "浏览器打 PDF 超时（%d 秒）" % timeout
    except Exception as e:
        return False, "调用浏览器失败：%s" % e
    if os.path.isfile(pdf_path) and os.path.getsize(pdf_path) > 1024:
        return True, ""
    return False, "浏览器没产出 PDF，改用 Ctrl+P 打印"


def pdf_bytes(hide_serial=False):
    """生成 PDF 并读成字节；失败时抛 RuntimeError 带上人话说明。"""
    tmp = tempfile.mkdtemp(prefix="hwbox-pdf-")
    try:
        hp = os.path.join(tmp, "report.html")
        pp = os.path.join(tmp, "report.pdf")
        build(hp, hide_serial)
        ok, why = to_pdf(hp, pp)
        if not ok:
            raise RuntimeError(why)
        with open(pp, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
