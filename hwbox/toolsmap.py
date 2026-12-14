"""硬件 → 工具映射表：把「哪块硬件由哪个页面负责、自带能测什么、缺的用哪个专业工具」讲清楚。

数据只有一份 —— 外部工具全部来自 `hwbox/tools.py` 的 TOOLS 清单，这里只补
「部件 / 页面 / 自带检测 / 缺口」这层人工说明。所以：

    hwbox --map                     终端里看（带本机装没装）
    hwbox --map-md                  输出 Markdown（写进仓库文档）
    python3 -m hwbox.toolsmap --write docs/tools-map.md

改工具请改 tools.py，别手改生成出来的 docs/tools-map.md。
"""

from __future__ import annotations

import datetime
import sys

from . import tools as TL
from . import util as U


def _version():
    try:
        from .app import VERSION
        return VERSION
    except Exception:
        return "dev"


# ============================================================
#  部件 → 页面 → 工具分类
# ============================================================
#  web / tui —— 这个部件在两种界面里分别看哪个页面
#  builtin   —— hwbox 自己就能读出来的（不装任何东西）
#  gap       —— 自带读不到、必须靠外部工具的那部分
GROUPS = [
    {
        "key": "sys",
        "title": "整机、系统与平台",
        "cats": ["sys"],
        "web": "综合测试",
        "tui": "综合测试",
        "builtin": [
            "主机名、发行版、内核、架构、设备型号、主板、BIOS/固件版本与日期、序列号、运行时间、负载",
            "健康评估：分区占用、温度、SMART、驱动缺失逐项给结论",
            "全机温度告警：任何页面顶部，≥70°C 偏高、≥85°C 过高，联动到对应部件页",
            "报告导出：纯文本 / 单文件 HTML / PDF（A4 分页）",
        ],
        "gap": "没有历史曲线（sar）、没有内核态剖析（perf / trace-cmd）、"
               "没有进程级 IO 归属（pidstat）；整机电源与 BMC 走 ipmitool",
    },
    {
        "key": "suite",
        "title": "综合测试（整套基准与老化）",
        "cats": ["suite"],
        "web": "综合测试",
        "tui": "综合测试",
        "builtin": [
            "自带跑分：处理器单核 / 多核、内存带宽、磁盘顺序读写各出一份分",
            "压力测试：CPU 满载 + 温度 / 频率曲线，跑完给结论",
        ],
        "gap": "没有成套的行业基准（UnixBench / Phoronix / Geekbench），"
               "也没有长时间老化（stress-ng / stressant）",
    },
    {
        "key": "cpu",
        "title": "处理器",
        "cats": ["cpu"],
        "web": "处理器",
        "tui": "处理器",
        "builtin": [
            "多路（socket）拓扑：几颗 CPU、每颗几个物理核 / 几个线程",
            "基准频率与当前频率、缓存层级（L1d / L1i / L2 / L3）",
            "逐核使用率、指令集、占用最高的进程",
            "单核 / 多核跑分（hwbox 自带简化版）",
        ],
        "gap": "不做长时间稳定性验证（sysbench / cpuburn），没有微架构计数器（perf / PAPI / lmbench），逐核频率曲线看 s-tui",
    },
    {
        "key": "mem",
        "title": "内存",
        "cats": ["mem"],
        "web": "内存",
        "tui": "内存",
        "builtin": [
            "总量、已用 / 可用 / 缓存 / 交换分区明细",
            "全部插槽（含空槽）：每条容量、类型（DDR4/DDR5）、频率、厂商、型号、rank",
            "逐条温度：有 SPD 传感器（DDR5 jc42 / spd5118）的插槽显示读数并按温度着色，"
            "没传感器的插槽保留一格显示「无传感器」",
            "内存带宽实测（自带简化版）",
        ],
        "gap": "查不了物理错误（memtest86+ 需重启进 GRUB），不做加压（memtester / mprime / stressapptest），ECC 计数看 edac-util、SPD 原始时序看 decode-dimms",
    },
    {
        "key": "disk",
        "title": "磁盘与文件系统",
        "cats": ["disk"],
        "web": "磁盘",
        "tui": "磁盘",
        "builtin": [
            "所有物理块设备、分区表、挂载点与占用",
            "SMART：温度、通电时间、启停次数、寿命消耗、重映射扇区、NVMe / SATA 属性明细、自检记录",
            "顺序读写测速 + 4K 随机 IOPS（O_DIRECT，绕开页缓存）",
        ],
        "gap": "没有队列深度 / 混合读写矩阵（fio / iozone / bonnie++），坏道与扩容盘只能靠 badblocks / f3，目录占用看 ncdu",
    },
    {
        "key": "raid",
        "title": "RAID 卡与 HBA",
        "cats": ["raid"],
        "web": "磁盘（只能到块设备层）",
        "tui": "磁盘（只能到块设备层）",
        "builtin": [
            "RAID 卡挂出来的逻辑盘会作为普通块设备列出，容量、SMART 能看",
        ],
        "gap": "看不到阵列级别、重建进度、缓存电池、固件版本 —— 这部分只能厂商工具（storcli / MegaCLI / sas3flash）",
    },
    {
        "key": "gpu",
        "title": "显卡",
        "cats": ["gpu_drv", "gpu_nv", "gpu_amd", "gpu_intel", "gpu_gen"],
        "web": "显卡",
        "tui": "显卡",
        "builtin": [
            "全部 PCI 显示适配器（独显 / 集显 / 服务器 BMC 显卡），不只第一块",
            "逐卡：插槽、驱动与版本、显存、显存温度、核心温度、利用率"
            "（NVIDIA 走 nvidia-smi 对齐 PCI 地址，显存温度取 temperature.memory；"
            "AMD / Intel 取 hwmon 的 mem 标签）",
            "CUDA 版本、nvidia-smi 可见的多卡列表",
        ],
        "gap": "没有实时曲线（nvtop / amd-smi / intel_gpu_top）、没有数据中心级诊断（dcgmi / RVS）、"
               "没有图形基准（glmark2 / vkmark）、没有烤机（gpu-burn / FurMark）",
    },
    {
        "key": "net",
        "title": "网络",
        "cats": ["net"],
        "web": "网络",
        "tui": "网络",
        "builtin": [
            "接口状态、协商速率与双工、IPv4 / IPv6、MAC、收发字节与错误包计数",
        ],
        "gap": "不测实际吞吐（iperf3 / netperf），不做驱动级错误计数下钻（ethtool -S）",
    },
]

# hwbox 明确不管、或只做到一半的部件
OUT_OF_SCOPE = [
    ("显示器 / 屏幕", "Web 版自带屏幕测试页",
     "纯色找坏点、坏点网格、漏光、11 级灰阶、RGB 色带、文本清晰度，六种模式，不用外部工具"),
    ("AI 推理 / 大模型", "Web 版自带模型测试页（内置算力基准、模型压力测试 + vLLM / llama.cpp 探测与 token/s 实测）",
     "内置基准与压测跑的是 CPU 上的前向吞吐，不代表 GPU 算力或某个框架的真实性能；"
     "真实推理速度用 vLLM / llama-bench 实测 token/s，模型按 hf-mirror.com 清单自己下，hwbox 不代下载模型"),
    ("主板 / BIOS 固件", "只读型号、版本、日期",
     "刷写走厂商工具（fwupd / afuflash / 各家的 .bin），hwbox 不做写固件这类不可逆操作"),
    ("USB / 外设", "未覆盖", "lsusb、usb-devices；需要抓包用 usbmon + Wireshark"),
    ("风扇 / 电源 / 电池", "传感器页读 hwmon 的转速、电压、功耗",
     "电池看 upower -i；服务器整机电源/风扇走 BMC（ipmitool，需 root）"),
    ("TPM / 安全芯片", "未覆盖", "tpm2-tools（tpm2_getcap、tpm2_pcrread）"),
    ("IPMI / BMC 带外", "未覆盖", "ipmitool（sdr / sensor / sel，需 root 与 /dev/ipmi0）"),
    ("超频 / 改电压", "不做", "工作机与服务器上这类操作风险不对等，hwbox 只管读和轻量压测"),
]


# ============================================================
#  Markdown
# ============================================================
def _md_cell(s):
    return str(s).replace("|", r"\|").replace("\n", " ")


def _install_cell(t):
    """安装方式：优先给包名，其次给来源。跨发行版差异交给 tools.PKG_ALIAS。"""
    pkg = t.get("pkg")
    if pkg:
        alt = TL.PKG_ALIAS.get(pkg) or {}
        diff = {k: v for k, v in alt.items()
                if v and v != pkg and k in ("dnf", "pacman", "zypper")}
        if diff:
            names = " · ".join("%s: %s" % (k, v) for k, v in diff.items())
            return "`%s`（%s）" % (pkg, names)
        return "`%s`" % pkg
    if t.get("risk") == "build":
        return "源码编译"
    if t.get("url"):
        return "官网 / 随驱动装"
    return "自行获取"


def _risk_cell(t):
    label = TL.RISK.get(t.get("risk"), ("只读", ""))[0]
    if t.get("root"):
        label += " · root"
    return label


def _run_cell(t):
    cmd = (t.get("run") or t.get("bin") or "").strip()
    return "`%s`" % _md_cell(cmd) if cmd else "—"


def _tools_by_cat(cat):
    return [t for t in TL.TOOLS if t.get("cat") == cat]


def _items_of(group):
    for cat in group["cats"]:
        items = _tools_by_cat(cat)
        if items:
            yield cat, items


def stats():
    total = len(TL.TOOLS)
    cats = len({t.get("cat") for t in TL.TOOLS})
    root = sum(1 for t in TL.TOOLS if t.get("root"))
    build = sum(1 for t in TL.TOOLS if t.get("risk") == "build")
    nopkg = sum(1 for t in TL.TOOLS if not t.get("pkg"))
    runnable = 0
    for t in TL.TOOLS:
        try:
            argv, _ = TL.gui_argv(t["name"])
        except Exception:
            argv = None
        if argv:
            runnable += 1
    return {"total": total, "cats": cats, "root": root,
            "build": build, "nopkg": nopkg, "runnable": runnable}


def render_md():
    st = stats()
    today = datetime.date.today().isoformat()
    L = []
    A = L.append

    A("# hwbox 硬件 → 工具映射表")
    A("")
    A("> 由 `python3 -m hwbox.toolsmap --write docs/tools-map.md` 从 `hwbox/tools.py` 生成，"
      "**别手改**；改工具清单请改 `tools.py`，表会跟着变。")
    A(">")
    A("> 版本 %s · 生成于 %s · %d 个外部工具 / %d 个分类"
      % (_version(), today, st["total"], st["cats"]))
    A("")
    A("怎么读：")
    A("")
    A("- **自带** = hwbox 自己读出来，不装任何东西；**外部工具** = 专业工具，hwbox 只负责"
      "「查装没装 / 给安装命令 / 能跑的直接跑」")
    A("- 风险：`只读` 随时可跑 · `加压` 会占满资源 · `改引导` 要重启 · `写固件` 不可逆 · `需编译` 要先 build")
    A("- `· root` = 这个工具本身要 root；`一键` = 界面里能直接点运行（参数固定、有硬超时），"
      "`—` 表示只给命令")
    A("- 安装列给的是 Debian / Ubuntu 的包名，Fedora、Arch、openSUSE 的差异名写在括号里；"
      "hwbox 运行时按本机包管理器自动换")
    A("")

    # 总览
    A("## 一、总览")
    A("")
    A("| 部件 | 页面（Web / TUI） | 自带检测 | 外部工具 | 可一键 | 需 root |")
    A("|---|---|---|---|---|---|")
    for g in GROUPS:
        items = [t for _c, lst in _items_of(g) for t in lst]
        run_ok = 0
        for t in items:
            try:
                if TL.gui_argv(t["name"])[0]:
                    run_ok += 1
            except Exception:
                pass
        need_root = sum(1 for t in items if t.get("root"))
        page = g["web"] if g["web"] == g["tui"] else "%s / %s" % (g["web"], g["tui"])
        A("| **%s** | %s | %d 项 | %d 个 | %d | %d |"
          % (g["title"], _md_cell(page), len(g["builtin"]), len(items), run_ok, need_root))
    A("")
    A("合计 **%d 个工具**，其中 %d 个能一键运行、%d 个需要 root、%d 个要先编译、"
      "%d 个没有发行版包（只能源码或官网）。"
      % (st["total"], st["runnable"], st["root"], st["build"], st["nopkg"]))
    A("")

    # 分部件
    A("## 二、分部件详表")
    A("")
    for i, g in enumerate(GROUPS, 1):
        A("### 2.%d %s" % (i, g["title"]))
        A("")
        if g["web"] == g["tui"]:
            A("页面：**%s**" % g["web"])
        else:
            A("页面：Web **%s** · TUI **%s**" % (g["web"], g["tui"]))
        A("")
        A("hwbox 自带：")
        A("")
        for b in g["builtin"]:
            A("- " + b)
        A("")
        A("自带的缺口：" + g["gap"])
        A("")
        for cat, items in _items_of(g):
            title = dict(TL.CATS).get(cat, cat)
            if len(g["cats"]) > 1:
                A("**%s**" % title)
                A("")
            A("| 工具 | 干什么 | 风险 | 安装 | 一键 | 运行 |")
            A("|---|---|---|---|---|---|")
            for t in items:
                try:
                    run_ok = bool(TL.gui_argv(t["name"])[0])
                except Exception:
                    run_ok = False
                A("| %s | %s | %s | %s | %s | %s |"
                  % (_md_cell(t["name"]), _md_cell(t.get("what", "")),
                     _risk_cell(t), _install_cell(t),
                     "可" if run_ok else "—", _run_cell(t)))
            A("")
            extra = [t for t in items if t.get("note")]
            if extra:
                for t in extra:
                    A("- `%s`：%s" % (t["name"], t["note"]))
                A("")

    # 不管的部分
    A("## 三、hwbox 不管、或只做到一半的部件")
    A("")
    A("| 部件 | hwbox 现状 | 现在该用什么 |")
    A("|---|---|---|")
    for part, now, how in OUT_OF_SCOPE:
        A("| %s | %s | %s |" % (_md_cell(part), _md_cell(now), _md_cell(how)))
    A("")

    # 统计
    A("## 四、统计口径")
    A("")
    A("| 指标 | 数值 | 说明 |")
    A("|---|---|---|")
    A("| 外部工具 | %d | `tools.py` TOOLS 条目数 |" % st["total"])
    A("| 分类 | %d | 处理器 / 内存 / 显卡（5 类）/ 磁盘 / RAID / 网络 / 综合基准 / 系统与追踪 |"
      % st["cats"])
    A("| 可一键运行 | %d | `gui_argv()` 有固定参数与超时 |" % st["runnable"])
    A("| 需 root | %d | 多数是压测、固件、内核剖析 |" % st["root"])
    A("| 需编译 | %d | 发行版没包的源码项目 |" % st["build"])
    A("| 无发行版包 | %d | 只能官网下载或随驱动 / ROCm 装 |" % st["nopkg"])
    A("")
    return "\n".join(L)


# ============================================================
#  终端文本
# ============================================================
def render_text(width=100):
    """终端版：带本机装没装，逐部件列出。"""
    st = stats()
    try:
        det = {d["name"]: d for d in TL.detect()[0]}
    except Exception:
        det = {}
    have = sum(1 for d in det.values() if d.get("installed"))
    width = max(72, min(int(width or 100), 160))

    L = []
    A = L.append
    title = "硬件 → 工具映射表"
    head = "hwbox %s" % _version()
    A(" " + title + " " * max(1, width - U.dwidth(title) - U.dwidth(head) - 1) + head)
    A(" " + "─" * (width - 2))
    A(" %d 个工具 / %d 类 · 本机已装 %d · 可一键运行 %d · 需 root %d"
      % (st["total"], st["cats"], have, st["runnable"], st["root"]))
    A("")

    namew = 22 if width >= 96 else 16
    riskw = 10
    tailw = width - 6 - namew - 1 - riskw - 1
    for g in GROUPS:
        items = [t for _c, lst in _items_of(g) for t in lst]
        A(" %s  [%s]  %d 个工具" % (g["title"], g["web"], len(items)))
        A("   自带：")
        for b in g["builtin"][:3]:
            for line in U.wrap_mixed("· " + b, width - 6, indent=" "):
                A("    " + line)
        A("")
        A("    %s %s%s" % (U.dfit("工具", namew), U.dfit("风险", riskw), " 干什么"))
        for t in items:
            d = det.get(t["name"], {})
            mark = "✓" if d.get("installed") else "✗"
            risk = TL.RISK.get(t.get("risk"), ("只读", ""))[0]
            if t.get("root"):
                risk += "*"
            what = t.get("what", "")
            hint = ""
            if not d.get("installed"):
                pkg = t.get("pkg")
                if pkg:
                    hint = "  ← %s" % pkg
                elif t.get("risk") == "build":
                    hint = "  ← 源码编译"
                elif t.get("url"):
                    hint = "  ← 官网"
            if hint:
                what = U.dtrunc(what, max(8, tailw - U.dwidth(hint)))
            A("   %s %s %s %s%s"
              % (mark, U.dfit(t["name"], namew), U.dfit(risk, riskw),
                 U.dtrunc(what, tailw), hint))
        A("")
        for line in U.wrap_mixed("缺口：" + g["gap"], width - 4, indent=" "):
            A("   " + line)
        A("")

    A(" 图例：✓ 已装 · ✗ 未装 · 风险带 * 的需要 root")
    A(" 完整说明：hwbox --map-md > tools-map.md，或看仓库 docs/tools-map.md")
    return "\n".join(L)


def write_md(path="docs/tools-map.md"):
    import os
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_md() + "\n")
    return path


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--write" in argv:
        i = argv.index("--write")
        path = argv[i + 1] if len(argv) > i + 1 else "docs/tools-map.md"
        print("已写入", write_md(path))
        return 0
    if "--md" in argv:
        print(render_md())
        return 0
    print(render_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
