"""外部专业工具清单与可用性检测。

hwbox 自己只做「开箱即用」的那部分：信息采集、健康评估、轻量跑分。
剩下的专业工具（压测、烤机、剖析、固件）不重复造，这里只负责回答三个问题：

    这台机器上已经有什么
    缺的怎么装
    装完用什么命令跑

刻意不代跑任何工具 —— 其中大半是压测类，误跑会拖慢甚至打挂生产机。
"""

import os
import shutil
import subprocess
import time

# 随 hwbox 一起打包的二进制（bin/ 目录）：cpuburn / gpustress。
# 这两个工具原本只能「联网 git clone + 编译」才能用，离线 / 无网机器上永远装不上。
# 现在把编好的二进制直接放进包里，detect() 认到就当已装，gui_argv() 直接用它们跑，
# 不再依赖网络、git 或 nvcc。gpustress 是内嵌 Linux 版（源码在 gpustress-linux/），
# 纯驱动 API、不链 CUDA runtime，驱动就绪即可跑。
_BIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin")

# 工具名 → 随包二进制在 bin/ 下的文件名。cpuburn 的可执行文件名叫 cpuburn，
# 但清单里历史沿用 burnP6 作为探测名，这里显式映射。
_BUNDLED_BIN = {
    "cpuburn": "cpuburn",
    "gpustress": "gpustress",
}


def bundled_path(name):
    """工具 name 的随包二进制全路径；不存在或不可执行则返回空串。"""
    fn = _BUNDLED_BIN.get(name)
    if not fn:
        return ""
    p = os.path.join(_BIN_DIR, fn)
    return p if os.path.isfile(p) and os.access(p, os.X_OK) else ""


# 装包用原生 argv，不走 shell —— 包名再怪也不会被拼成别的命令
# apt 那两个 -o 是防 dpkg 在配置文件冲突时停在那儿等输入（stdin 是 DEVNULL，等不到就死住）
# TUI（app.py）和 Web（server.py）都从这里取，避免一个模块反向导入另一个入口。
INSTALL_ARGV = {
    "apt": ["apt-get", "install", "-y",
            "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold"],
    "dnf": ["dnf", "install", "-y"],
    "yum": ["yum", "install", "-y"],
    "pacman": ["pacman", "-S", "--needed", "--noconfirm"],
    "zypper": ["zypper", "--non-interactive", "install"],
    "apk": ["apk", "add"],
}


# nvcc 常见安装位置：官方 CUDA runfile / deb 把它放 /usr/local/cuda/bin，不在 PATH 里。
# 只看 shutil.which 会把「已经装了 CUDA」误判成缺前置。
_NVCC_CANDIDATES = ("/usr/local/cuda/bin/nvcc", "/usr/bin/nvcc")

# 已装包清单缓存：detect() 一个页面会被调用多次，包管理器只查一次
_PKGSET = None

# 「二进制在」不等于「能用」：驱动坏掉时 nvidia-smi 还在，但 nvidia-smi -L 会失败。
# 这类工具额外探活，测出来是坏的 → 界面显示未就绪、安装按钮重新点亮。
_READY_PROBE = {
    "NVIDIA 驱动": (["nvidia-smi", "-L"], 8),
}
_probe_cache = {}   # name -> (timestamp, ok)，短时缓存免得每次 detect 都跑一次 nvidia-smi


def ready_ok(name):
    """返回 None=没有探针（按二进制在不在算）；True/False=探活结果。"""
    probe = _READY_PROBE.get(name)
    if not probe:
        return None
    cmd, ttl = probe[0], probe[1]
    now = time.time()
    hit = _probe_cache.get(name)
    if hit and now - hit[0] < ttl:
        return hit[1]
    ok = False
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=ttl)
        ok = r.returncode == 0 and "GPU" in (r.stdout or "")
    except Exception:
        ok = False
    _probe_cache[name] = (now, ok)
    return ok


def _installed_pkgs():
    """本机已安装的包名集合。dpkg 系用 dpkg-query，其它系退到 rpm。"""
    global _PKGSET
    if _PKGSET is not None:
        return _PKGSET
    names = set()
    try:
        r = subprocess.run(["dpkg-query", "-W", "-f=${Package}\\n"],
                           capture_output=True, text=True, timeout=8)
        if r.returncode == 0:
            names = {x.strip() for x in r.stdout.splitlines() if x.strip()}
    except Exception:
        pass
    if not names:
        try:
            r = subprocess.run(["rpm", "-qa", "--qf", "%{NAME}\\n"],
                               capture_output=True, text=True, timeout=8)
            if r.returncode == 0:
                names = {x.strip() for x in r.stdout.splitlines() if x.strip()}
        except Exception:
            pass
    _PKGSET = names
    return names


def _find_pkg_file(pkg, names):
    """包已装但二进制不在 PATH 时，从包的文件清单里找可执行文件全路径。"""
    try:
        r = subprocess.run(["dpkg", "-L", pkg], capture_output=True,
                           text=True, timeout=6)
        if r.returncode != 0:
            return ""
        for line in r.stdout.splitlines():
            p = line.strip()
            if os.path.basename(p) in names and os.access(p, os.X_OK):
                return p
    except Exception:
        pass
    return ""

# ============================================================
#  分类
# ============================================================
CATS = [
    ("cpu", "处理器"),
    ("mem", "内存"),
    ("gpu_drv", "显卡 · 驱动与计算平台"),
    ("gpu_nv", "显卡 · NVIDIA"),
    ("gpu_amd", "显卡 · AMD"),
    ("gpu_intel", "显卡 · Intel"),
    ("gpu_gen", "显卡 · 通用图形基准"),
    ("disk", "磁盘与文件系统"),
    ("raid", "RAID 卡与 HBA"),
    ("net", "网络"),
    ("suite", "综合 · 基准与压测"),
    ("sys", "系统与追踪"),
]

# 工具跟着部件走：不再单开一页「外部工具」，看处理器时处理器相关的工具就在
# 本页下面，看显卡时就在显卡页。分不到具体部件的（综合基准、系统剖析）归到
# 「综合测试」页。这一张表是唯一真源，终端、网页、文档都从这里取。
PAGE_CATS = [
    ("cpu", "处理器", ["cpu"]),
    ("memory", "内存", ["mem"]),
    ("disk", "磁盘", ["disk", "raid"]),
    ("gpu", "显卡", ["gpu_drv", "gpu_nv", "gpu_amd", "gpu_intel", "gpu_gen"]),
    ("net", "网络", ["net"]),
    ("suite", "综合测试", ["suite", "sys"]),
]

_PAGE_OF_CAT = {c: p[0] for p in PAGE_CATS for c in p[2]}


def cats_of_page(page_key):
    """某个页面负责哪几个分类。"""
    for key, _title, cats in PAGE_CATS:
        if key == page_key:
            return list(cats)
    return []


def page_of(tool):
    """某个工具归到哪个页面：cpu / memory / disk / gpu / net / suite。"""
    return _PAGE_OF_CAT.get(tool.get("cat"), "suite")


def page_title(page_key):
    for key, title, _cats in PAGE_CATS:
        if key == page_key:
            return title
    return ""

# 风险等级：跑之前要知道会发生什么
# light 用灰而非绿，避免和「已安装」的绿点混淆
RISK = {
    "light": ("只读", "mute"),
    "load": ("加压", "warn"),
    "boot": ("改引导", "bad"),
    "flash": ("写固件", "bad"),
    "build": ("需编译", "mute"),
}


def _t(name, bin, cat, what, pkg=None, url=None, run=None,
       risk="light", root=False, builtin="", note="", alt=None, bulk=True):
    return {
        "name": name,
        "bin": bin,
        "alt": list(alt or []),
        "cat": cat,
        "what": what,
        "pkg": pkg,
        "url": url,
        "run": run or bin,
        "risk": risk,
        "root": root,
        "builtin": builtin,
        "note": note,
        # bulk=False：单个能装，但不能塞进「一条命令装完」——得先配第三方源
        "bulk": bulk,
    }


# ============================================================
#  清单
# ============================================================
# 说明：
#   pkg  —— Debian/Ubuntu 源里的包名，None 表示需自行下载或编译
#   bin  —— 用来判断「装没装」的可执行文件名，以 / 开头则按路径判断
#   risk —— light 只读 / load 加压 / boot 改引导 / flash 写固件 / build 需编译
TOOLS = [
    # ── 处理器 ──
    _t("CPU-X", "cpu-x", "cpu",
       "CPU / 主板 / 内存信息面板，桌面版 AIDA64；--dump 可直接出文本报告",
       pkg="cpu-x", run="cpu-x --dump", builtin="概览页已给出同等信息"),
    _t("lmbench", "lat_mem_rd", "cpu",
       "微基准套件：系统调用开销、内存延迟与带宽、进程切换",
       pkg="lmbench", run="lat_mem_rd 64m 128", risk="load"),
    _t("sysbench", "sysbench", "cpu",
       "CPU / 内存 / 线程 / 文件 IO 一把抓，最通用的压测工具",
       pkg="sysbench", run="sysbench cpu --threads=8 run", risk="load",
       note="三种常用模式：cpu（质数）/ memory（带宽）/ fileio（磁盘），"
            "界面里跑的是 cpu，其余把命令复制出去改一下"),
    _t("cpuburn", "cpuburn", "cpu",
       "汇编手写的纯烤机（burnP6 / burnK7 / burnMMX / burnBX 一套），专烧供电与散热",
       pkg=None, url="https://sources.debian.org/src/cpuburn/",
       run="cpuburn -u 1", risk="load",
       alt=["burnP6", "burnK6", "burnK7", "burnMMX", "burnBX", "burnP5"],
       note="已随 hwbox 内置，开箱即用（默认烧满所有核，-u 1 每秒刷新）；"
            "Debian 源已移除，散热不良会真烧硬件"),
    _t("cyclictest", "cyclictest", "cpu",
       "实时延迟抖动测量，看最坏情况延迟（实时业务必测）",
       pkg="rt-tests", run="cyclictest -m -Sp90 -i200 -h400 -D10m", risk="load", root=True),
    _t("nbench", "nbench", "cpu", "BYTEmark 整数 / 浮点 / 内存综合基准",
       pkg="nbench", url="https://www.tux.org/~mayer/linux/bmark.html",
       run="nbench", risk="load",
       note="近几版 Debian 已不带这个包，要用得找源码"),
    _t("i7z", "i7z", "cpu", "逐核频率、温度、C-state 实时查看",
       pkg="i7z", run="i7z", root=True,
       note="只认 Nehalem～Haswell 的老 Intel，新 CPU 上读数不准"),
    _t("x86info", "x86info", "cpu", "老派 CPUID 信息读取",
       pkg="x86info", run="x86info -a",
       note="2008 年后基本停更，新平台会误报"),
    _t("stress", "stress", "cpu",
       "极简加压：平方根循环 + 可选内存 / IO 子进程，几十 KB，装完就能跑",
       pkg="stress", run="stress --cpu 8 --io 4 --vm 2 --timeout 60s", risk="load",
       builtin="hwbox 处理器页能看占用，但没有加压功能"),
    _t("7z", "7z", "cpu",
       "7-Zip 自带跑分：压缩 / 解压循环，顺手把 CPU 和内存一起压（7z b）",
       pkg="p7zip-full", alt=["7zz"], run="7z b", risk="load",
       note="老版本 Debian 包名 p7zip-full，新版本实际装的是 7zip；命令都是 7z b"),
    _t("ffmpeg", "ffmpeg", "cpu",
       "真实负载烤机：x264 转码压满多核，比合成循环更接近实际工作",
       pkg="ffmpeg",
       run="ffmpeg -f lavfi -i testsrc2=size=1280x720:rate=60 -t 20 -c:v libx264 -preset ultrafast -f null -",
       risk="load", builtin="hwbox 没有视频编码负载，只有整数 / 浮点跑分"),
    _t("HPL / Linpack", "xhpl", "cpu",
       "HPC 浮点算力标准（Linpack），服务器验收报告里常要这一项",
       pkg=None, url="https://www.netlib.org/benchmark/hpl/", run="./xhpl", risk="build",
       note="要先装 BLAS（OpenBLAS / MKL）再编译，还要按内存写 HPL.dat；"
            "装了 NVIDIA HPC SDK 的话可直接跑 hpl.sh"),
    _t("Geekbench", "geekbench6", "cpu",
       "跨平台单核 / 多核跑分，方便和别的机器横向比（Geekbench 6）",
       pkg=None, url="https://www.geekbench.com/download/linux/",
       alt=["geekbench5", "geekbench_x86_64"], run="geekbench6", risk="load",
       note="官网下 tar.gz 解压即用；结果要传到官网才看得到详细分项"),
    _t("cpuid", "cpuid", "cpu",
       "直接读 CPUID：特性位、缓存、拓扑，比 x86info 新且准",
       pkg="cpuid", run="cpuid", builtin="hwbox 处理器页已给型号、缓存与拓扑"),
    _t("s-tui", "s-tui", "cpu",
       "终端里的频率 / 温度 / 占用曲线，压测时盯着看最直观",
       pkg="s-tui", run="s-tui", builtin="hwbox 有逐核占用，但没有时间曲线"),
    _t("stockfish", "stockfish", "cpu",
       "国际象棋引擎，自带 bench 当整数性能基准（Fritz Chess 的替代）",
       pkg="stockfish", run="stockfish bench", risk="load"),
    _t("y-cruncher", "y-cruncher", "cpu",
       "算 π 与大数运算的烤机 + 跑分，超频圈常用（wPrime 的替代）",
       pkg=None, url="https://www.numberworld.org/y-cruncher/",
       run="./y-cruncher bench 100m", risk="load",
       note="官网下载解压即用；长时间跑发热很大，先看传感器页"),

    # ── 内存 ──
    _t("memtest86+", "/boot/memtest86+.bin", "mem",
       "脱离操作系统跑的内存诊断，抓隐性位翻转最可靠",
       pkg="memtest86+", run="重启后在 GRUB 里选 memtest86+", risk="boot",
       alt=["/boot/memtest86+x64.bin", "/boot/memtest86+ia32.bin"],
       builtin="hwbox 健康页只做容量与占用判断，查不了物理错误"),
    _t("memtester", "memtester", "mem", "用户态内存稳定性测试，可按容量指定",
       pkg="memtester", run="memtester 8G 2", risk="load", root=True),
    _t("mprime", "mprime", "mem", "Prime95 的 Linux 版，长时间烤机与稳定性验证",
       pkg=None, url="https://www.mersenne.org/download/",
       run="./mprime -t", risk="load", note="官方下载解压即用"),
    _t("mbw", "mbw", "mem", "memcpy 型内存带宽，简单直接",
       pkg="mbw", run="mbw -n 5 512", risk="load"),
    _t("STREAM", "stream", "mem", "内存带宽的事实标准，HPL 同源算法",
       pkg=None, url="https://github.com/jeffhammond/STREAM",
       run="./stream", risk="build", builtin="hwbox 跑分页有简化版带宽实测"),
    _t("stressapptest", "stressapptest", "mem",
       "内存 + 缓存 + IO 混合压力，服务器验收常用（Google 出品）",
       pkg="stressapptest", run="stressapptest -s 60 -M 2048 -m 8", risk="load"),
    _t("edac-util", "edac-util", "mem",
       "读 EDAC，看 ECC 有没有记过错：可纠正 / 不可纠正各多少",
       pkg="edac-utils", run="edac-util -v",
       builtin="hwbox 内存页读容量与插槽，看不到 ECC 错误计数"),
    _t("decode-dimms", "decode-dimms", "mem",
       "从 SPD EEPROM 读内存条原始信息：时序、rank、厂商、序列号",
       pkg="i2c-tools", run="decode-dimms", root=True,
       builtin="hwbox 用 dmidecode 读插槽，这里能看 SPD 原始字节与时序"),

    # ── 显卡 · 驱动与计算平台 ──
    _t("NVIDIA 驱动", "nvidia-smi", "gpu_drv",
       "显卡驱动；nvidia-smi 看型号、驱动版本、温度、显存占用与运算进程",
       pkg=None, url="https://www.nvidia.com/drivers/",
       run="nvidia-smi", risk="light",
       builtin="显卡页已读出型号与驱动版本",
       note="装驱动用「软件和更新→附加驱动」或官网 runfile；装完需重启"),
    _t("CUDA Toolkit", "nvcc", "gpu_drv",
       "CUDA 编译器与工具链；编译 CUDA 程序的前置条件",
       pkg=None, url="https://developer.nvidia.com/cuda-downloads",
       run="nvcc --version", risk="light",
       alt=["/usr/local/cuda/bin/nvcc", "/usr/local/cuda-13/bin/nvcc"],
       note="发行版源里的版本较旧，建议按官网选版本；装后把 /usr/local/cuda/bin 加进 PATH"),
    _t("gpustress", "gpustress", "gpu_drv",
       "CUDA 算力烤机（内嵌 Linux 版）：FP32/INT64/低精度全负载 + CPU 逐位校验，"
       "另有显存坏块、带宽填充、性能跑分模式",
       pkg=None, url="https://github.com/thinktus/gpustress",
       run="gpustress --mode stress -t 60", risk="load",
       note="已随 hwbox 内置，无需另装 CUDA Toolkit，驱动就绪即可跑；"
            "完整模式/参数在「压力测试」页的 gpustress 面板"),

    # ── 显卡 · NVIDIA ──
    _t("nvidia-settings", "nvidia-settings", "gpu_nv",
       "NVIDIA 官方设置面板，命令行 -q 可查时钟、风扇、显存分配",
       pkg="nvidia-settings", run="nvidia-settings -q gpus",
       builtin="显卡页已给型号、驱动、温度；这里是驱动侧全量属性"),
    _t("nvtop", "nvtop", "gpu_nv", "多卡实时监控，TUI 里最顺手的那个",
       pkg="nvtop", run="nvtop",
       builtin="显卡页只列设备，不做实时曲线"),
    _t("DCGM (dcgmi)", "dcgmi", "gpu_nv",
       "数据中心 GPU 管理与诊断；dcgmi diag 做整卡硬件体检",
       pkg="datacenter-gpu-manager", url="https://developer.nvidia.com/dcgm",
       run="dcgmi diag -r 2", risk="load", root=True,
       note="支持一键安装（自动配 NVIDIA CUDA 官方源并装 datacenter-gpu-manager-4-core）；"
            "默认源里没有；不装也能用内置 NVML 直采看温度/功耗/Replay",
       bulk=False),
    _t("dcgmproftester", "dcgmproftester12", "gpu_nv",
       "按指定利用率造负载，配合 dcgmi 做功耗与压力打点",
       pkg="datacenter-gpu-manager", url="https://developer.nvidia.com/dcgm",
       run="dcgmproftester12 --no-dcgm-validation -t 1001 -d 60",
       risk="load", root=True, alt=["dcgmproftester13", "dcgmproftester"], bulk=False),
    _t("cuda_memtest", "cuda_memtest", "gpu_nv",
       "专门查显存软错 / 坏块：跑一遍比只看带宽更能说明显存本身有没有问题",
       pkg=None, url="https://github.com/ComputationalRadiationPhysics/cuda_memtest",
       run="cuda_memtest --disable_test 0 --num_passes 1 --num_iterations 100",
       risk="load", root=True,
       note="要自己 make；多卡用 --device 指定。算力机验收建议 gpustress 之后再单独跑一遍"),
    _t("NCCL Tests", "all_reduce_perf", "gpu_nv",
       "多卡 / 多机通信带宽与正确性，AI 集群跑分必备",
       pkg=None, url="https://github.com/NVIDIA/nccl-tests",
       run="./all_reduce_perf -b 8 -e 8G -f 2 -g 8", risk="load", note="源码编译"),
    _t("nvbandwidth", "nvbandwidth", "gpu_nv",
       "显存、PCIe、NVLink P2P 带宽的官方测量工具",
       pkg=None, url="https://github.com/NVIDIA/nvbandwidth",
       run="./nvbandwidth", risk="load", note="源码编译，需 CMake"),
    _t("Nsight Compute (ncu)", "ncu", "gpu_nv",
       "内核级性能剖析，逐 kernel 看瓶颈在算力还是访存",
       pkg=None, url="https://developer.nvidia.com/nsight-compute",
       run="ncu --set full ./app", risk="load",
       alt=["nv-nsight-cu-cli"], note="旧名 nv-nsight-cu-cli 已弃用"),
    _t("Nsight Systems (nsys)", "nsys", "gpu_nv",
       "系统级时间线追踪，看 CPU 与 GPU 的空转与同步",
       pkg=None, url="https://developer.nvidia.com/nsight-systems",
       run="nsys profile -o out ./app", risk="load"),
    _t("cuda-bandwidthTest", "bandwidthTest", "gpu_nv",
       "CUDA 自带的显存带宽测试",
       pkg=None, url="https://github.com/NVIDIA/cuda-samples",
       run="./bandwidthTest", risk="build", note="cuda-samples 里自行编译"),
    _t("cuda-deviceQuery", "deviceQuery", "gpu_nv",
       "列出计算能力、显存、驱动版本等设备属性",
       pkg=None, url="https://github.com/NVIDIA/cuda-samples",
       run="./deviceQuery", risk="build", builtin="显卡页已给出型号与驱动"),
    _t("NVIDIA HPC Benchmarks", "hpl.sh", "gpu_nv",
       "HPL / HPL-MxP / STREAM 的容器化套件，Top500 口径",
       pkg=None, url="https://github.com/NVIDIA/HPC-benchmarks",
       run="./hpl.sh --dat ./hpl-linux-x86_64/sample-dat/HPL-1GPU.dat",
       risk="load", note="容器镜像，需 NGC 账号"),
    _t("FurMark", "furmark", "gpu_nv", "极限拷机，专治散热与供电",
       pkg=None, url="https://geeks3d.com/furmark/",
       run="furmark", risk="load", alt=["FurMark"],
       note="Linux 版停在 1.9.2（2011 年），新卡基本跑不起来"),

    # ── 显卡 · AMD ──
    _t("rocminfo", "rocminfo", "gpu_amd",
       "ROCm 的 agent / 队列 / 显存拓扑，装完 ROCm 第一件事就是跑它",
       pkg="rocminfo", run="rocminfo",
       note="Debian / Ubuntu 官方源有包；只是查询，不动显卡"),
    _t("amd-smi", "amd-smi", "gpu_amd",
       "ROCm 官方 GPU 管理与监控，已取代 rocm-smi",
       pkg=None, url="https://rocm.docs.amd.com/",
       run="amd-smi monitor", alt=["rocm-smi"], note="随 ROCm 安装"),
    _t("amdgpu_top", "amdgpu_top", "gpu_amd",
       "AMD 显卡实时监控 TUI，能看到各队列占用",
       pkg=None, url="https://github.com/Umio-Yasuno/amdgpu_top",
       run="amdgpu_top", risk="build", note="cargo 安装或发行版社区源"),
    _t("radeontop", "radeontop", "gpu_amd", "老牌占用率与显存监控，轻量",
       pkg="radeontop", run="radeontop", root=True),
    _t("RVS", "rvs", "gpu_amd",
       "ROCm Validation Suite，AMD 官方的验证与压测套件",
       pkg=None, url="https://github.com/ROCm/ROCmValidationSuite",
       run="rvs -c conf/gst_single.conf", risk="load", root=True,
       note="等同于「AMD 版 dcgmi diag」"),
    _t("rocm-bandwidth-test", "rocm-bandwidth-test", "gpu_amd",
       "显存与卡间 P2P 带宽测量",
       pkg=None, url="https://github.com/ROCm/rocm_bandwidth_test",
       run="rocm-bandwidth-test", risk="load", note="随 ROCm 安装"),

    # ── 显卡 · Intel ──
    _t("intel_gpu_top", "intel_gpu_top", "gpu_intel",
       "Intel 核显 / 独显的引擎占用与频率",
       pkg="intel-gpu-tools", run="intel_gpu_top", root=True),

    # ── 显卡 · 通用图形基准 ──
    _t("glmark2", "glmark2", "gpu_gen", "OpenGL 2.0 / ES 2.0 基准，看图形栈是否正常",
       pkg="glmark2", run="glmark2 --fullscreen", risk="load",
       note="需要 X 或 Wayland 会话"),
    _t("vkmark", "vkmark", "gpu_gen", "Vulkan 基准，测驱动与渲染管线",
       pkg="vkmark", run="vkmark", risk="load"),
    _t("glxgears", "glxgears", "gpu_gen",
       "最简单的 OpenGL 冒烟：开窗看帧率，只验证「驱动 / 渲染通不通」",
       pkg="mesa-utils", run="glxgears", builtin="hwbox 显卡页能看到驱动与 OpenGL 版本",
       note="vsync 开着时帧率被锁在 60，别拿它当性能数字"),
    _t("GpuTest", "GpuTest", "gpu_gen",
       "跨平台 OpenGL 压力测试（含 FurMark 同款皮毛场景），烤核心 + 显存",
       pkg=None, url="https://www.geeks3d.com/gputest/", risk="load",
       note="官网下压缩包解压即用，要图形界面；多卡可分别指定"),
    _t("Blender", "blender", "gpu_gen",
       "真实渲染负载：Cycles 跑一帧，CPU / GPU 渲染算力都能测",
       pkg="blender", run="blender -b", risk="load",
       note="要有 .blend 场景才有意义；官方 Blender Benchmark 是另一个独立安装包"),
    _t("xmrig", "xmrig", "gpu_gen",
       "挖矿算法负载（RandomX / KawPow），纯拿来压 CPU 与 GPU 看稳定性",
       pkg="xmrig", run="xmrig --bench=1M", risk="load",
       note="--bench 只跑本地基准、不连矿池；公司环境先确认合规再装"),
    _t("MangoHud", "mangohud", "gpu_gen",
       "游戏 / Vulkan 程序的叠加层：帧率、帧时间、GPU 温度频率压在画面上",
       pkg="mangohud", run="mangohud glxgears", builtin="hwbox 压测窗口自带 GPU 利用率与温度曲线"),
    _t("glxinfo", "glxinfo", "gpu_gen", "查 OpenGL 渲染器、直接渲染是否启用",
       pkg="mesa-utils", run="glxinfo -B", builtin="hwbox 能读设备，但读不到 GL 栈"),

    # ── 磁盘 ──
    _t("fio", "fio", "disk",
       "最主流的 IO 压测，能精确描述读写比例、块大小、队列深度",
       pkg="fio", run="fio --name=t --rw=randread --bs=4k --iodepth=32 --size=1G --runtime=30",
       risk="load", builtin="磁盘页只有一次性的顺序读写测速"),
    _t("iozone", "iozone", "disk", "文件系统综合基准，覆盖读写 / 重写 / 随机 / 跨文件",
       pkg="iozone3", run="iozone -a -s 1g -r 4k", risk="load"),
    _t("bonnie++", "bonnie++", "disk", "吞吐与元数据操作（创建 / 删除 / stat）压力",
       pkg="bonnie++", run="bonnie++ -d /tmp -s 2g", risk="load",
       note="普通用户直接跑；root 身份下要加 -u root"),
    _t("tiobench", "tiotest", "disk", "多线程 IO 测试",
       pkg="tiobench", url="https://sourceforge.net/projects/tiobench/",
       run="tiotest -t 8 -f 8 -r 1000", risk="load",
       note="2003 年后停更，Debian 只到 wheezy，测 IO 用 fio 更靠谱"),
    _t("nvme-cli", "nvme", "disk",
       "NVMe 专用：控制器 / 命名空间清单、SMART 日志、固件版本",
       pkg="nvme-cli", run="nvme list",
       builtin="磁盘页已解析 NVMe SMART，这里给原生命令全量输出"),
    _t("hdparm", "hdparm", "disk",
       "SATA 盘的缓存与直读测速、APM / 待机设置",
       pkg="hdparm", run="hdparm -tT /dev/sda", root=True,
       note="把 /dev/sda 换成实际盘；-tT 只读，不动数据"),
    _t("ioping", "ioping", "disk",
       "像 ping 一样测 IO 延迟，比吞吐更容易暴露卡顿",
       pkg="ioping", run="ioping -c 10 ."),
    _t("f3", "f3probe", "disk",
       "验 U 盘 / SD 卡真实容量，抓扩容盘（MyDiskTest 的替代）",
       pkg="f3", run="f3probe --time-ops /dev/sdX", root=True,
       alt=["f3write", "f3read"],
       note="f3probe 非破坏性；f3write/f3read 要写满整盘，别对着有数据的盘跑"),
    _t("badblocks", "badblocks", "disk",
       "整盘坏道扫描，读写校验比只看 SMART 更直接（HD Tune 的替代）",
       pkg="e2fsprogs", run="badblocks -svn /dev/sdX", risk="load", root=True,
       note="-n 是非破坏性读写测试；不加 -n 会清数据，务必换成空闲盘"),
    _t("dd", "dd", "disk",
       "最快的顺序读写粗测：一条命令看这块盘大概多少 MB/s",
       pkg="coreutils", run="dd if=/dev/zero of=/tmp/hwbox-dd.bin bs=1M count=1024 oflag=direct",
       risk="load", builtin="磁盘页的顺序测速用的是同一套 O_DIRECT 思路，结果更可信",
       note="不加 oflag=direct 测的是页缓存，数字会虚高；dd 只测顺序，4K 随机看 fio / ioping"),
    _t("iostat", "iostat", "disk",
       "按盘看吞吐、IOPS、await 与利用率，判断瓶颈在盘还是在应用",
       pkg="sysstat", run="iostat -x 1 5"),
    _t("iotop", "iotop", "disk",
       "按进程看谁在读写磁盘，定位「盘忙但不知道谁在忙」",
       pkg="iotop", run="iotop -o -b -n 3 -d 1", root=True,
       note="要 root 才能看到所有进程；-b 是批处理模式，界面里能直接滚动"),
    _t("ncdu", "ncdu", "disk",
       "按目录统计占用，找“谁把盘吃满了”（WizTree 的替代）",
       pkg="ncdu", run="ncdu /"),

    # ── RAID 卡与 HBA ──
    _t("storcli", "storcli64", "raid",
       "Broadcom / LSI RAID 卡管理，MegaCLI 的继任者",
       pkg=None, url="https://www.broadcom.com/support/download-search",
       run="storcli64 /c0 show all", risk="light", root=True, alt=["storcli"],
       builtin="hwbox 只看到块设备，看不到阵列与电池"),
    _t("sas3flash", "sas3flash", "raid", "SAS3 HBA 固件刷新与 NVDATA 更新",
       pkg=None, url="https://www.broadcom.com/support/download-search",
       run="sas3flash -list", risk="flash", root=True,
       note="刷固件不可逆，务必先备份 NVDATA"),
    _t("MegaCLI", "MegaCli64", "raid", "老版 LSI RAID 管理命令行",
       pkg=None, url="https://www.broadcom.com/support/download-search",
       run="MegaCli64 -AdpAllInfo -aALL", risk="light", root=True,
       alt=["MegaCli"], note="已停止公开分发，功能被 storcli 完全覆盖"),

    # ── 网络 ──
    _t("iperf3", "iperf3", "net", "点对点带宽，最常用的那个",
       pkg="iperf3", run="iperf3 -s   # 对端 iperf3 -c <本机IP>", risk="load",
       builtin="网络页只列接口与速率，不测实际吞吐"),
    _t("netperf", "netperf", "net", "TCP / UDP 吞吐与请求响应延迟",
       pkg="netperf", run="netperf -H <对端> -t TCP_STREAM", risk="load",
       note="已停更，脚本化批量测试仍好用"),
    _t("mtr", "mtr", "net",
       "ping + traceroute 合体：逐跳看丢包和抖动，判断是链路还是对端",
       pkg="mtr-tiny", run="mtr -rwc 10 8.8.8.8",
       note="把 8.8.8.8 换成对端地址；-r 出报告，-w 不截断列宽"),
    _t("ethtool", "ethtool", "net", "协商速率、驱动、丢包与错误计数",
       pkg="ethtool", run="ethtool -S eth0", builtin="网络页已读速率，但不含错误计数"),

    # ── 综合：一次压多个部件、自己就能出一套分的 ──
    _t("UnixBench", "Run", "suite",
       "老牌综合 Unix 基准：CPU / 内存 / 进程 / 图形一次过一遍，单核多核各出一分",
       pkg=None, url="https://github.com/kdlucas/byte-unixbench",
       run="./Run", risk="build", note="源码编译；已多年停更，结果只适合同机对比"),
    _t("Phoronix Test Suite", "phoronix-test-suite", "suite",
       "测试套件编排框架，内置 600+ 个基准，能出可比对的分数",
       pkg="phoronix-test-suite", url="https://github.com/phoronix-test-suite/phoronix-test-suite",
       run="phoronix-test-suite benchmark pts/cpu", risk="load",
       note="Debian 只打包到 wheezy，新版要自己下"),
    _t("stress-ng", "stress-ng", "suite",
       "全维度压力：CPU / 内存 / IO / 调度器，一个工具覆盖所有部件",
       pkg="stress-ng", run="stress-ng --cpu 8 --timeout 60s", risk="load",
       builtin="hwbox 压测页只做 CPU 满载"),
    _t("stressant", "stressant", "suite", "老化测试：磁盘 / CPU / 网络一起压",
       pkg="stressant", run="stressant --log-file stressant.log", risk="load",
       note="Debian 源里时有时无，装不上属正常"),

    # ── 系统与追踪 ──
    _t("hardinfo", "hardinfo", "sys",
       "系统信息汇总，硬件清单 / 内核模块 / PCI 设备；-r 可只出文本报告",
       pkg="hardinfo", run="hardinfo -r -f text", builtin="hwbox 概览页覆盖大部分内容"),
    _t("sar", "sar", "sys", "历史性能回看，需 sysstat 服务预先采集",
       pkg="sysstat", run="sar -u 1 5",
       builtin="hwbox 只看当下，没有历史曲线"),
    _t("vmstat", "vmstat", "sys",
       "内存换页、IO 等待、运行队列一屏看完，压测时最省事的观察窗",
       pkg="procps", run="vmstat 1 5"),
    _t("mpstat", "mpstat", "sys", "逐核 CPU 使用率与中断分布",
       pkg="sysstat", run="mpstat -P ALL 1 3"),
    _t("pidstat", "pidstat", "sys", "逐进程 CPU / IO / 内存 / 上下文切换",
       pkg="sysstat", run="pidstat -d 1 3"),
    _t("perf", "perf", "sys", "内核性能计数器剖析，CPU 侧定位热点的首选",
       pkg="linux-tools-common", run="perf top", risk="load", root=True,
       note="实际还要装 linux-tools-$(uname -r)"),
    _t("PAPI", "papi_avail", "sys", "硬件性能计数器统一接口，被大量剖析工具依赖",
       pkg="papi-tools", run="papi_avail"),
    _t("trace-cmd", "trace-cmd", "sys", "ftrace 的命令行前端，抓内核态延迟",
       pkg="trace-cmd", run="trace-cmd record -p function sleep 5", risk="load", root=True),
    _t("inxi", "inxi", "sys",
       "一条命令汇总整机硬件与系统，输出紧凑，贴工单最方便",
       pkg="inxi", run="inxi -Fxz", builtin="hwbox 概览页给同等信息，排版更细"),
    _t("lshw", "lshw", "sys",
       "PCI / USB / 内存 / 磁盘的设备树清单，验证“这块卡到底认没认”最快",
       pkg="lshw", run="lshw -short", root=True,
       builtin="hwbox 按部件分页展示，这里是设备树全量"),
    _t("htop", "htop", "sys",
       "最经典的进程 / CPU / 内存监视器，几乎每台机器都有",
       pkg="htop", run="htop", builtin="hwbox 有逐核占用与负载，但没有进程树"),
    _t("sensors", "sensors", "sys",
       "lm-sensors：CPU / 主板 / 显卡温度、风扇转速、电压，命令行一次看完",
       pkg="lm-sensors", run="sensors", builtin="hwbox 传感器页直接读 hwmon，不用装也看得到"),
    _t("btop", "btop", "sys",
       "彩色资源监视：CPU / 内存 / 磁盘 / 网络一屏（Process Explorer 的替代）",
       pkg="btop", run="btop"),
    _t("ipmitool", "ipmitool", "sys",
       "服务器带外管理：BMC 的温度、风扇、电压、电源与事件日志",
       pkg="ipmitool", run="ipmitool sdr", root=True,
       builtin="hwbox 只读本机 hwmon，读不到 BMC 和整机电源"),
    _t("peak-mem", "peak-mem", "sys",
       "统计一条命令跑完时的进程树峰值内存",
       pkg=None, url="https://github.com/charmitro/peak-mem",
       run="peak-mem -- ./build.sh", risk="build",
       note="cargo install peak-mem；只看内存不压测"),
]


# ============================================================
#  一键安装配方（源码 / 二进制工具）
# ============================================================
#  apt 源里没有的工具，用这些配方「拉取源码 → 编译 → 安装到 /usr/local/bin」。
#  每条 recipe 的命令都是静态可信字符串，不拼用户输入，避免注入。
#    need  —— 前置命令，缺了就先报清楚（如 CUDA 工具的 nvcc）
#    steps —— 依次执行的 shell 命令（在临时目录里跑）
#    bins  —— 装完后应在 /usr/local/bin 出现的名字，用于成功后校验
#  全部经 sudo 提权执行，复用页面里输一次的密码。
import tempfile as _tempfile

# DCGM：NVIDIA 不把 DCGM 放发行版默认源，且许可不允许随 hwbox 分发，
# 这里「一键」= 自动加 NVIDIA CUDA 官方源（cuda-keyring）→ apt 装 datacenter-gpu-manager-4-core → 启动 nvidia-dcgm。
# 只静态拼脚本；镜像可用 HWBOX_CUDA_REPO_BASE 覆盖。
_DCGM_INSTALL_SH = """osr=${HWBOX_OS_RELEASE:-/etc/os-release}
ID=""; VERSION_ID=""; UBUNTU_CODENAME=""
if [ -r "$osr" ]; then . "$osr"; fi
arch=$(uname -m)
case "$arch" in
  x86_64) nvarch=x86_64 ;;
  aarch64|arm64) nvarch=sbsa ;;
  *) echo "DCGM 一键安装不支持当前架构：$arch（NVIDIA CUDA 源仅提供 x86_64 / aarch64-sbsa），请按官网手动安装"; exit 3 ;;
esac
if ! command -v apt-get >/dev/null 2>&1; then
  echo "DCGM 一键安装目前仅支持 Debian/Ubuntu（apt）；当前系统 ID=${ID:-未知}，请按 https://developer.nvidia.com/dcgm 手动安装"
  exit 3
fi
repo=""
case "$ID" in
  ubuntu) repo="ubuntu$(printf '%s' "$VERSION_ID" | tr -d '.')" ;;
  debian) repo="debian${VERSION_ID%%.*}" ;;
  linuxmint|pop|elementary|zorin|neon|kali)
    case "${UBUNTU_CODENAME:-}" in
      bionic) repo=ubuntu1804 ;; focal) repo=ubuntu2004 ;; jammy) repo=ubuntu2204 ;;
      noble) repo=ubuntu2404 ;; oracular) repo=ubuntu2410 ;; plucky) repo=ubuntu2504 ;;
      questing) repo=ubuntu2510 ;; resolute) repo=ubuntu2604 ;;
    esac
    ;;
esac
case "$repo" in
  ubuntu[0-9]*|debian[0-9]*) ;;
  *) echo "无法把当前发行版映射到 NVIDIA CUDA 源（ID=${ID:-未知} VERSION_ID=${VERSION_ID:-未知}），请按 https://developer.nvidia.com/dcgm 手动安装"; exit 3 ;;
esac
REPO_BASE=${HWBOX_CUDA_REPO_BASE:-https://developer.download.nvidia.com/compute/cuda/repos}
REPO_BASE=${REPO_BASE%/}
if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
  echo "[准备] 安装下载工具 ca-certificates / curl…"
  DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates curl >/dev/null || true
fi
fetch() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --connect-timeout 20 --max-time 120 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then
    wget -q --timeout=30 --tries=2 -O "$2" "$1"
  else
    return 1
  fi
}
keyring="$PWD/cuda-keyring.deb"
url="$REPO_BASE/$repo/$nvarch/cuda-keyring_1.1-1_all.deb"
if ! fetch "$url" "$keyring"; then
  url2="$REPO_BASE/$repo/$nvarch/cuda-keyring_1.0-1_all.deb"
  if fetch "$url2" "$keyring"; then url=$url2; else
    echo "下载 NVIDIA CUDA keyring 失败：$url"
    echo "请检查网络连通性（或用 HWBOX_CUDA_REPO_BASE 指定镜像），以及该发行版是否有对应源目录 $repo/$nvarch"
    exit 4
  fi
fi
echo "[源] 添加 NVIDIA CUDA 官方源（$repo/$nvarch）…"
if ! dpkg -i "$keyring" >/dev/null; then echo "安装 cuda-keyring 失败（dpkg 输出见上）"; exit 4; fi
rm -f "$keyring"
if ! DEBIAN_FRONTEND=noninteractive apt-get update -qq; then
  echo "apt-get update 失败：可能是系统里其他失效的第三方源拖累了更新，修好后重试"
  exit 4
fi
pkg=""
for p in datacenter-gpu-manager-4-core datacenter-gpu-manager; do
  if apt-cache show "$p" >/dev/null 2>&1; then pkg=$p; break; fi
done
if [ -z "$pkg" ]; then
  pkg=$(apt-cache pkgnames datacenter-gpu-manager 2>/dev/null | grep -E '^datacenter-gpu-manager-4-cuda[0-9]+$' | sort -V | tail -n 1 || true)
fi
if [ -z "$pkg" ]; then
  echo "已添加 NVIDIA CUDA 源，但源里找不到 datacenter-gpu-manager 包（$repo/$nvarch 可能暂未提供），请稍后重试或按官网手动安装"
  exit 4
fi
echo "[装包] 安装 $pkg（体积较大，请稍等）…"
if ! DEBIAN_FRONTEND=noninteractive apt-get install -y "$pkg"; then
  echo "安装 $pkg 失败（原因看上面的 apt 输出；常见：磁盘空间不足、dpkg 被锁、依赖冲突）"
  exit 4
fi
if ! command -v dcgmi >/dev/null 2>&1; then
  echo "apt 执行完成但仍找不到 dcgmi：可能包没有装完整"; exit 4
fi
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl enable nvidia-dcgm >/dev/null 2>&1 || true
  systemctl restart nvidia-dcgm >/dev/null 2>&1 || systemctl start nvidia-dcgm >/dev/null 2>&1 || true
  if systemctl is-active --quiet nvidia-dcgm 2>/dev/null; then
    echo "[服务] nvidia-dcgm 主机引擎已启动"
  else
    echo "[提示] nvidia-dcgm 暂未激活：确认 NVIDIA 驱动正常后执行 sudo systemctl enable --now nvidia-dcgm；未启动时 hwbox 会自动用内置 NVML 直采"
  fi
else
  echo "[提示] 当前环境没有 systemd，未自动启动 nvidia-dcgm；驱动就绪后可执行 sudo nv-hostengine 或启用服务，hwbox 会自动用内置 NVML 直采兜底"
fi
echo "[完成] dcgmi 已装好：$(command -v dcgmi)"
"""


RECIPES = {
    "STREAM": {
        "need": ["gcc", "make", "git"],
        "steps": [
            "git clone --depth 1 https://github.com/jeffhammond/STREAM.git src",
            "(cd src && gcc -O3 -fopenmp -o stream stream.c)",
            "install -m 755 src/stream /usr/local/bin/stream",
        ],
        "bins": ["stream"],
    },
    "UnixBench": {
        "need": ["make", "gcc", "git", "perl"],
        "steps": [
            "git clone --depth 1 https://github.com/kdlucas/byte-unixbench.git src",
            "(cd src/UnixBench && make -j2)",
            "rm -rf /usr/local/share/hwbox-UnixBench",
            "mkdir -p /usr/local/share/hwbox-UnixBench",
            "cp -a src/UnixBench/Run src/UnixBench/pgms src/UnixBench/results "
            "src/UnixBench/testdir /usr/local/share/hwbox-UnixBench/",
            "printf '#!/bin/sh\\nexec perl /usr/local/share/hwbox-UnixBench/Run \"$@\"\\n' "
            "> /usr/local/bin/Run && chmod 755 /usr/local/bin/Run",
        ],
        "bins": ["Run"],
    },
    "cuda_memtest": {
        "need": ["nvcc", "cmake", "make", "git"],
        "steps": [
            "git clone --depth 1 https://github.com/ComputationalRadiationPhysics/cuda_memtest.git src",
            "(cd src && mkdir -p build && cd build && cmake .. && make -j2)",
            "install -m 755 src/build/cuda_memtest /usr/local/bin/cuda_memtest",
        ],
        "bins": ["cuda_memtest"],
        "note": "需要 CUDA Toolkit（nvcc）与 CMake",
    },
    "nvbandwidth": {
        "need": ["nvcc", "cmake", "make", "git"],
        "steps": [
            "git clone --depth 1 https://github.com/NVIDIA/nvbandwidth.git src",
            "(cd src && mkdir -p build && cd build && cmake .. && make -j2)",
            "install -m 755 src/build/nvbandwidth /usr/local/bin/nvbandwidth",
        ],
        "bins": ["nvbandwidth"],
        "note": "需要 CUDA Toolkit（nvcc）与 CMake",
    },
    "NCCL Tests": {
        "need": ["nvcc", "cmake", "make", "git"],
        "steps": [
            "git clone --depth 1 https://github.com/NVIDIA/nccl-tests.git src",
            "(cd src && make -j2 MPI=0 CUDA_HOME=/usr/local/cuda)",
            "install -m 755 src/build/all_reduce_perf /usr/local/bin/all_reduce_perf",
        ],
        "bins": ["all_reduce_perf"],
        "note": "需要 CUDA Toolkit 与 NCCL",
    },
    "cpuburn": {
        "need": ["gcc", "make", "git"],
        "steps": [
            "git clone --depth 1 https://github.com/matonga/cpuburn.git src",
            "(cd src/c && make)",
            "install -m 755 src/c/cpuburn /usr/local/bin/burnP6",
        ],
        "bins": ["burnP6"],
        "note": "Debian 官方源已移除，这里从社区镜像编译等价的烧机程序",
    },
    # ── 显卡驱动 / CUDA：走系统包管理器，不编译 ──
    #   ubuntu-drivers 自动挑「推荐」版本并拉黑 nouveau、装 DKMS，比手写版本号可靠。
    #   need 留空：ubuntu-drivers-common 在 steps 里显式装，装不上会报错说明原因。
    "NVIDIA 驱动": {
        "need": [],
        "steps": [
            "command -v apt-get >/dev/null || { echo '显卡驱动一键安装目前仅支持 Debian/Ubuntu（apt），其他发行版请照官网手动装'; exit 3; }",
            "DEBIAN_FRONTEND=noninteractive apt-get install -y ubuntu-drivers-common",
            "ubuntu-drivers install",
        ],
        "bins": ["nvidia-smi"],
        # 装完必须重启；正在跑的图形会话这次不会切换驱动
        "note": "自动选推荐驱动并编译内核模块；装完需重启生效",
        "reboot": True,
    },
    "CUDA Toolkit": {
        "need": [],
        "steps": [
            "command -v apt-get >/dev/null || { echo 'CUDA 一键安装目前仅支持 Debian/Ubuntu（apt），其他发行版请照官网手动装'; exit 3; }",
            "DEBIAN_FRONTEND=noninteractive apt-get install -y nvidia-cuda-toolkit",
        ],
        "bins": ["nvcc"],
        "note": "装发行版源里的 CUDA（含 nvcc）；要 CUDA 13 等新版本请去 NVIDIA 官网",
    },
    # ── DCGM：不编译，按 NVIDIA 官方流程配 CUDA 源再 apt 装 ──
    "DCGM (dcgmi)": {
        "need": [],
        "steps": [_DCGM_INSTALL_SH],
        "bins": ["dcgmi"],
        "note": "自动添加 NVIDIA CUDA 官方源并安装 datacenter-gpu-manager-4-core、"
                "启用 nvidia-dcgm 服务；需 Debian/Ubuntu 与网络，装完要有 NVIDIA 驱动服务才能出指标",
    },
}


def recipe_for(name):
    """该工具有没有一键源码安装配方。"""
    return RECIPES.get(name)


# 配方的按钮文案：驱动 / CUDA 走的是 apt，不是编译，别一律写「源码编译安装」——
# 在一台没装驱动的机器上看到「源码编译安装 NVIDIA 驱动」，谁也不敢点。
_RECIPE_TITLE = {
    "NVIDIA 驱动": "安装显卡驱动",
    "CUDA Toolkit": "安装 CUDA Toolkit",
    "DCGM (dcgmi)": "安装 DCGM",
}


def recipe_label(name, missing=None):
    """配方条目的按钮文案，缺前置时把缺的写在括号里。"""
    base = _RECIPE_TITLE.get(name) or "源码编译安装"
    if missing:
        return "%s（缺 %s）" % (base, "、".join(missing))
    return base


def _need_here(cmd):
    """前置工具在不在。CUDA 的 nvcc 可能在 /usr/local/cuda/bin，补几个常见位置。"""
    if shutil.which(cmd):
        return True
    if cmd == "nvcc":
        return any(os.path.exists(p) and os.access(p, os.X_OK)
                   for p in _NVCC_CANDIDATES)
    return False


def recipe_need_missing(name):
    """配方前置命令里，本机缺哪些。空列表表示齐了。"""
    r = RECIPES.get(name)
    if not r:
        return []
    return [c for c in r.get("need", []) if not _need_here(c)]


# ============================================================
#  检测
# ============================================================
def _exists(path):
    if path.startswith("/"):
        return os.path.exists(path)
    return bool(shutil.which(path))


def _found(tool):
    # 随包二进制优先：不依赖 PATH / 网络 / 编译，认到就用
    bp = bundled_path(tool["name"])
    if bp:
        return bp
    for name in [tool["bin"]] + tool["alt"]:
        if not name:
            continue
        if _exists(name):
            return shutil.which(name) or name
    return ""


def pkg_manager():
    """判断本机包管理器，用来生成安装命令。

    环境变量 HWBOX_PM 可以强行指定（在容器里、或者想先看看别的发行版会给出什么命令时用）。
    """
    forced = os.environ.get("HWBOX_PM", "").strip()
    if forced:
        return forced
    for name in ("apt", "dnf", "yum", "pacman", "zypper", "apk"):
        if shutil.which(name):
            return name
    return ""


_INSTALL = {
    "apt": "sudo apt install -y %s",
    "dnf": "sudo dnf install -y %s",
    "yum": "sudo yum install -y %s",
    "pacman": "sudo pacman -S --needed %s",
    "zypper": "sudo zypper install -y %s",
    "apk": "sudo apk add %s",
}

_PM_LABEL = {
    "apt": "Debian / Ubuntu",
    "dnf": "Fedora / RHEL 8+",
    "yum": "CentOS 7 / 老 RHEL",
    "pacman": "Arch / Manjaro",
    "zypper": "openSUSE / SLES",
    "apk": "Alpine",
}

# 跨发行版包名差异。键是 Debian 名，值是别的系该叫什么。
#   只收录「确认不同名」和「确认没有」两类，没收录的一律当同名处理。
#   None 表示该系官方源里没有这个包，命令里就不给，免得用户照抄一堆 not found。
#   核对来源：repology 各发行版仓库、sources.debian.org、packages.debian.org。
PKG_ALIAS = {
    # Debian 的源码包往非自由区叫 iozone3，别家就叫 iozone；Fedora 本体没有，只在 RPM Fusion
    "iozone3": {"dnf": None, "pacman": "iozone", "zypper": "iozone", "apk": "iozone"},
    # hardinfo 上游改名为 hardinfo2，Fedora / Arch 跟了新名字，openSUSE 两个都留
    "hardinfo": {"dnf": "hardinfo2", "pacman": "hardinfo2", "zypper": "hardinfo",
                 "apk": "hardinfo2"},
    # glxinfo 那套：Fedora 叫 glx-utils，openSUSE 塞在 Mesa-demo-utils 里
    "mesa-utils": {"dnf": "glx-utils", "pacman": "mesa-utils", "zypper": "Mesa-demo-utils",
                   "apk": "mesa-utils"},
    # perf：Debian 拆成 linux-tools-common + linux-perf，Fedora 塞进 kernel-tools，Arch / SUSE 就叫 perf
    "linux-tools-common": {"dnf": "kernel-tools", "pacman": "perf", "zypper": "perf",
                           "apk": None},
    # papi 的命令行子包：Arch / SUSE 不拆，直接叫 papi
    "papi-tools": {"dnf": "papi-tools", "pacman": "papi", "zypper": "papi", "apk": "papi"},
    # 下面几个只在某些发行版有，别的系给了也是错。
    # 反过来也有：Debian 早就不带的包，apt 里也得标 None，否则聚合命令装到一半全挂。
    "lmbench": {"dnf": None, "pacman": None, "zypper": None, "apk": None},
    "mbw": {"dnf": None, "pacman": "mbw", "zypper": None, "apk": None},
    "stressant": {"dnf": None, "pacman": None, "zypper": None, "apk": None},
    "tiobench": {"apt": None, "dnf": None, "pacman": None, "zypper": "tiobench", "apk": None},
    # 这两个 Debian 最后打包到 wheezy（2013）就没了，apt 上装不出来
    "phoronix-test-suite": {"apt": None},
    "nbench": {"apt": None},
    # intel-gpu-tools：Debian / Arch / SUSE 都有，Fedora 本体没有
    "intel-gpu-tools": {"dnf": None, "pacman": "intel-gpu-tools",
                        "zypper": "intel-gpu-tools", "apk": "intel-gpu-tools"},
}


def pkg_name(tool, pm=None):
    """该工具在指定包管理器下的包名；空串表示这个系的源里没有。"""
    pkg = tool.get("pkg")
    if not pkg:
        return ""
    pm = pm if pm is not None else pkg_manager()
    if not pm:
        return pkg  # 认不出包管理器，按 Debian 名给，写错了用户能看出来
    if pm == "yum":
        pm = "dnf"  # CentOS 7 和老 RHEL 的包名跟 RHEL 8+ 基本一致，共用一张表
    alias = PKG_ALIAS.get(pkg)
    if alias and pm in alias:
        return alias[pm] or ""
    return pkg


def install_cmd(tool, pm=None):
    """返回该工具的安装命令。

    空串有两种含义：本来就得源码装，或者这个发行版源里没有这个包 ——
    两者对界面是一致的（都退回去复制官网地址），但后者会另标 missing_here。
    """
    pm = pm if pm is not None else pkg_manager()
    pkg = pkg_name(tool, pm)
    if not pkg:
        return ""
    fmt = _INSTALL.get(pm)
    if not fmt:
        return "用你的包管理器装 %s" % pkg
    return fmt % pkg


def bulk_cmd(items, pm=None):
    """把一组工具里「本系源里有、且不需要先配第三方源」的包聚成一条安装命令。

    返回 (命令, 包名列表)。工具跟着部件分到各页后，每页要有自己的一条命令，
    不能只给全站那一条 —— 在处理器页复制一条装显卡工具的命令没有意义。
    """
    pm = pm if pm is not None else pkg_manager()
    pkgs = sorted({x["pkg_here"] for x in items
                   if not x.get("installed") and x.get("pkg_here") and x.get("bulk")})
    if not pkgs:
        return "", []
    fmt = _INSTALL.get(pm, "安装 %s")
    return fmt % " ".join(pkgs), pkgs


def detect():
    """返回 (工具列表, 汇总)。列表项在原字段上补 installed / path / cmd / risk_label。"""
    pm = pkg_manager()
    out = []
    installed_pkgs = _installed_pkgs()
    for t in TOOLS:
        d = dict(t)
        path = _found(t)
        pkg_here = pkg_name(t, pm)
        # 兜底：包已装但可执行文件不在 PATH（如 lmbench 的 lat_mem_rd 在
        # /usr/lib/lmbench/bin/<arch>/，memtest86+ 在新版叫 memtest86+x64.bin）
        if not path and pkg_here and pkg_here in installed_pkgs:
            names = set(n for n in [t["bin"]] + t["alt"] if n and not n.startswith("/"))
            path = _find_pkg_file(pkg_here, names)
        # 找到了 PATH 外的可执行文件时，把 run 命令里的程序名换成全路径，
        # 这样「复制命令」得到的指令能直接粘贴执行
        if path and path.startswith("/") and os.path.basename(path) == t["bin"]:
            run = d.get("run") or ""
            if run.startswith(t["bin"]):
                d["run"] = path + run[len(t["bin"]):]
        # 随包二进制的「复制命令」要能在任意 cwd 下粘贴执行：
        if path and path == bundled_path(d["name"]) and d["name"] == "gpustress":
            d["run"] = "%s --mode stress -t 60" % path
        d["installed"] = bool(path)
        # 二进制在≠能用：驱动坏掉时 nvidia-smi 还在，但探活失败 → 当「未就绪」，
        # 这样安装/重装按钮会重新点亮，而不是灰着写「已安装」
        d["ready_ok"] = ready_ok(d["name"])
        if d["ready_ok"] is False:
            d["installed"] = False
            d["not_ready"] = True
        d["path"] = path
        d["pkg_here"] = pkg_here
        # 一键源码配方：apt 源里没有时，看看有没有可以「拉取→编译→装」的配方
        r = RECIPES.get(d["name"])
        d["recipe"] = bool(r)
        d["recipe_note"] = (r or {}).get("note", "")
        d["recipe_missing"] = recipe_need_missing(d["name"]) if r else []
        d["can_install"] = bool(pkg_here) or bool(r)
        # 有 Debian 包名、但在当前这个系上查不到 —— 那是「这个发行版没有」，不是「本来就得编译」
        d["missing_here"] = bool(t.get("pkg")) and not d["pkg_here"] and not d["recipe"]
        # 有配方的工具统一走「安装」按钮（如 DCGM 需先配 NVIDIA 源），
        # 不再给一条直接 apt install 默认源包的命令误导人
        d["cmd"] = "" if r else install_cmd(t, pm)
        label, level = RISK.get(t["risk"], ("—", "mute"))
        d["risk_label"] = label
        d["risk_level"] = level
        argv, sec = gui_argv(d["name"])
        d["runnable"] = bool(argv)
        d["run_sec"] = sec
        d["why_not"] = "" if argv else WHY_NOT_RUN.get(d["name"], "要自己定参数")
        # 要显卡的工具（gpustress / nvbandwidth / cuda_memtest）光有二进制不算能跑：
        # 驱动没起来时按钮还亮着，点下去就是干等 30 秒换一屏 cuInit 报错。这里提前判掉，
        # 按钮灰着并写清原因，别让人以为是工具坏了。
        need = needs_ready(d["name"])
        if need and argv and d["installed"] and ready_ok(need) is False:
            d["runnable"] = False
            d["blocked_by"] = need
            d["why_not"] = "「%s」没就绪（nvidia-smi 连不上卡），先装驱动再跑" % need
        out.append(d)

    by_cat = []
    for key, title in CATS:
        items = [x for x in out if x["cat"] == key]
        if items:
            by_cat.append({
                "key": key,
                "title": title,
                "items": items,
                "have": sum(1 for x in items if x["installed"]),
                "total": len(items),
            })

    have = sum(1 for x in out if x["installed"])
    need = [x for x in out if not x["installed"]]
    # 只把「当前这个系的源里真有、且不需要先配第三方源」的包聚合成一条命令
    bulk, aptable = bulk_cmd(out, pm)
    manual = [x for x in need if not x["pkg_here"] or not x["bulk"]]

    return out, {
        "have": have,
        "total": len(out),
        "aptable": aptable,
        "apt_cover": sum(1 for x in need if x["pkg_here"] and x["bulk"]),
        "missing": sum(1 for x in need if x["missing_here"]),
        "manual": len(manual),
        "bulk": bulk,
        "pm": pm,
        "pm_label": _PM_LABEL.get(pm, "本机（包管理器未识别）"),
    }


# ============================================================
#  图形界面里可以「点一下就真跑」的
# ============================================================
#  只收这三类：参数固定、单次跑完、有硬超时。
#  没进表的不是不能跑，而是必须人来定参数、或者要交互终端 ——
#  nvtop / i7z / radeontop 这类 TUI，iperf3 服务端要指定对端 IP，
#  sas3flash 写固件不可逆，dcgmproftester 要按利用率写脚本。
#  这些在界面上只给命令，复制出去自己跑。
#
#  注意：「图形界面」不等于「不能代跑」。CPU-X / hardinfo 平时开窗，但都带
#  --dump / -r 这类非交互模式，能在终端一次性吐出完整信息就退出，属于
#  「参数固定、单次跑完」——所以在这里，用它们的文本模式代跑，别一律灰掉。
#
#  命令一律是 argv 列表，不经过 shell —— 没有 $()、管道、重定向可注入。
_GUI_RAW = {
    # 图形工具的非交互文本模式：dump 完就退，不弹窗
    "CPU-X":      (["cpu-x", "--dump", "--nocolor"], 30),
    # hardinfo 的 -r 默认会把 benchmark 一起跑（要几分钟），-m 只加载信息模块
    # 跳过基准。单加载一个模块会崩（0.6-alpha 的坑），三个一起才稳。
    "hardinfo":   (["hardinfo", "-r", "-f", "text",
                    "-m", "computer.so", "-m", "devices.so", "-m", "network.so"], 90),
    "sysbench":   (["sysbench", "cpu", "--threads={cpus}", "--time=10", "run"], 60),
    "cyclictest": (["cyclictest", "-t", "{cpus}", "-p", "80", "-i", "1000", "-l", "10000", "-q"], 120),
    "nbench":     (["nbench"], 180),
    # lmbench 套件本身带一个交互式菜单，但清单用的是 lat_mem_rd 这个单次跑完的
    # 子程序（固定参数、一次性出内存延迟结果），不是菜单——可以一键跑。
    # lat_mem_rd 常在 /usr/lib/lmbench/bin/<arch>/ 不在 PATH，见 gui_argv 特判。
    "lmbench":    (["lat_mem_rd", "64m", "128"], 120),
    "x86info":    (["x86info", "-a"], 20),
    "memtester":  (["memtester", "256M", "1"], 150),
    "mbw":        (["mbw", "-n", "3", "256"], 60),
    "NVIDIA 驱动": (["nvidia-smi"], 30),
    "nvbandwidth": (["nvbandwidth", "-t", "device_to_device_memcpy_read_ce"], 120),
    "DCGM (dcgmi)": (["dcgmi", "diag", "-r", "1"], 300),
    "rocm-bandwidth-test": (["rocm-bandwidth-test", "-m"], 120),
    "amd-smi":    (["amd-smi", "static"], 40),
    "glxinfo":    (["glxinfo", "-B"], 30),
    "fio":        (["fio", "--name=hwbox", "--filename=/tmp/hwbox-fio.tmp",
                    "--size=256m", "--bs=1m", "--rw=read", "--direct=1",
                    "--iodepth=16", "--runtime=10", "--time_based",
                    "--group_reporting"], 90),
    "iozone":     (["iozone", "-a", "-s", "64m", "-r", "4k", "-i", "0", "-i", "1",
                    "-f", "/tmp/hwbox-iozone.tmp"], 240),
    "tiobench":   (["tiotest", "-t", "{cpus}", "-f", "4", "-r", "500"], 150),
    "bonnie++":   (["bonnie++", "-d", "/tmp", "-s", "2g"], 180),
    "storcli":    (["storcli64", "/c0", "show"], 40),
    "MegaCLI":    (["MegaCli64", "-AdpAllInfo", "-aALL"], 40),
    "sar":        (["sar", "-u", "1", "5"], 20),
    "mpstat":     (["mpstat", "-P", "ALL", "1", "5"], 20),
    "pidstat":    (["pidstat", "-d", "1", "5"], 25),
    "perf":       (["perf", "stat", "-a", "sleep", "3"], 40),
    "PAPI":       (["papi_avail"], 20),
    # --cpu 0 表示「所有处理器」：固定 4 个在 32 线程机器上只有 12%，看着像没压上去
    "stress-ng":  (["stress-ng", "--cpu", "0", "--timeout", "30s", "--metrics-brief"], 60),
    "cpuid":      (["cpuid"], 15),
    "stockfish":  (["stockfish", "bench"], 120),
    "stressapptest": (["stressapptest", "-s", "30", "-M", "1024", "-m", "{cpus}"], 120),
    "edac-util":  (["edac-util", "-v"], 15),
    "decode-dimms": (["decode-dimms"], 30),
    "nvme-cli":   (["nvme", "list"], 20),
    "ioping":     (["ioping", "-c", "10", "."], 40),
    "inxi":       (["inxi", "-Fxz"], 40),
    "lshw":       (["lshw", "-short"], 30),
    "rocminfo":   (["rocminfo"], 30),
    "ipmitool":   (["ipmitool", "sdr"], 30),
    "stress":     (["stress", "--cpu", "{cpus}", "--vm", "2", "--vm-bytes", "512M",
                    "--timeout", "30s"], 60),
    "7z":         (["7z", "b"], 180),
    "ffmpeg":     (["ffmpeg", "-hide_banner", "-f", "lavfi", "-i",
                    "testsrc2=size=1280x720:rate=60", "-t", "20", "-c:v", "libx264",
                    "-preset", "ultrafast", "-f", "null", "-"], 120),
    "iostat":     (["iostat", "-x", "1", "5"], 25),
    "vmstat":     (["vmstat", "1", "5"], 25),
    "iotop":      (["iotop", "-o", "-b", "-n", "3", "-d", "1"], 30),
    "sensors":    (["sensors"], 15),
    "mtr":        (["mtr", "-rwc", "10", "8.8.8.8"], 40),
    "xmrig":      (["xmrig", "--bench=1M", "--no-color"], 240),
    "cuda_memtest": (["cuda_memtest", "--disable_test", "0", "--num_passes", "1",
                      "--num_iterations", "100"], 240),
}


# 这些工具「有二进制」也没用：得要显卡能用。跑之前先看探针，不然用户干等
# 30 秒，等来的是一屏 cuInit returned 100。
_NEEDS_READY = {
    "gpustress": "NVIDIA 驱动",
    "nvbandwidth": "NVIDIA 驱动",
    "cuda_memtest": "NVIDIA 驱动",
}

# 退出码非 0 时，输出里出现这些字样说明是「环境不具备」而不是工具坏了。
# CUDA 工具尤其坑：设备不可用时它会打印一堆 CUDA 报错，界面上只有一句
# 「退出码 19」，不翻译成人话根本看不出是驱动/设备没进来。
_RUN_FAIL_PAT = {
    "gpustress": [
        ("cuinit failed",
         "NVIDIA 驱动不可用（cuInit 失败）：先确认驱动装好、nvidia-smi 能列出显卡，"
         "再回来跑 gpustress"),
        ("nvidia driver is not usable",
         "NVIDIA 驱动不可用：先按显卡页「GPU 一键就绪」装驱动并重启"),
        ("no nvidia gpu found",
         "没有可用的 NVIDIA GPU：驱动起来了但看不到显卡设备，确认卡已插好、/dev/nvidia* 在"),
        ("cannot query device count",
         "查询不到 NVIDIA 设备：驱动未就绪或 /dev/nvidia* 不可用"),
    ],
    "cuda_memtest": [
        ("no cuda-capable device",
         "没有可用的 NVIDIA 设备：先确认驱动正常、/dev/nvidia* 存在"),
    ],
    "nvbandwidth": [
        ("no cuda-capable device",
         "没有可用的 NVIDIA 设备：先确认驱动正常、/dev/nvidia* 存在"),
    ],
    "mtr": [
        ("failure to open",
         "mtr 发探测包要 raw socket 权限：物理机上给 mtr-packet 设了 cap_net_raw "
         "即可（sudo setcap cap_net_raw+ep $(which mtr-packet)）；容器 / 沙箱里"
         "这个能力常被内核挡掉，只能在宿主机上跑。或按提示改用 sudo 运行 hwbox"),
        ("permission denied",
         "权限不足：mtr 需要 raw socket。给 mtr-packet 设 cap_net_raw，"
         "或改用 sudo 运行 hwbox；容器里则需在宿主机上跑"),
    ],
}

# 报告型工具（CPU-X --dump）会把诊断信息也打到 stdout，混在正式报告前头：
# Vulkan 初始化失败、CPU 不在数据库里…… 这些不是错误（工具照常出完整报告），
# 但顶着「Failed to create Vulkan」开头的日志，用户会以为工具坏了。按前缀滤掉，
# 报告从「>>>>>>>>>> CPU」开始。hardinfo 的扫描进度在 stderr，不在此列。
_OUTPUT_NOISE = {
    "CPU-X": (
        "Failed to create Vulkan",
        "VK_EXT_pci_bus_info",
        "failed to retrieve all monitoring data",
        "Your CPU socket is not present",
        "Selected graphic card",
    ),
}


def should_drop_output(name, line):
    """报告型工具里该丢弃的诊断噪音行；正常行返回 False。"""
    s = (line or "").strip()
    for pref in _OUTPUT_NOISE.get(name, ()):
        if s.startswith(pref):
            return True
    return False


def needs_ready(name):
    """要显卡才能跑的工具，返回它依赖的探针名；否则 None。"""
    return _NEEDS_READY.get(name)


def run_fail_reason(name, text):
    """退出码非 0 时，把已知报错翻成一句人话；不认识就返回空串。"""
    low = (text or "").lower()
    for pat, msg in _RUN_FAIL_PAT.get(name, []):
        if pat in low:
            return msg
    return ""


def _default_iface():
    """挑一张真网卡，给 ethtool 用。"""
    try:
        names = sorted(n for n in os.listdir("/sys/class/net") if n != "lo")
    except OSError:
        return ""
    for n in names:
        if not n.startswith(("docker", "veth", "br-", "virbr", "tun", "tap")):
            return n
    return names[0] if names else ""


def static_gui_supported(name):
    """不探测本机状态：这个工具有没有固定参数的一键运行入口（文档统计用）。"""
    if bundled_path(name):
        return True
    if name in ("ethtool", "CUDA Toolkit", "lmbench", "bonnie++"):
        return True
    return name in _GUI_RAW


def gui_argv(name):
    """图形界面一键运行时用的 (argv, 超时秒)；不能代跑返回 (None, 0)。"""
    # 随包二进制：直接用包内可执行文件，不走 PATH。
    bp = bundled_path(name)
    if bp:
        if name == "cpuburn":
            # Go 版 cpuburn 默认烧满所有核，-u 1 每秒打印一次进度；
            # 它不会自己停，靠界面超时杀掉（见下方 sec）
            return [bp, "-u", "1"], 90
        if name == "gpustress":
            # 内嵌 Linux 版：驱动 API 直连，固定 60 秒算力烤机；完整参数在压力测试页
            return [bp, "--mode", "stress", "-t", "60"], 150
    if name == "ethtool":
        iface = _default_iface()
        if not iface:
            return None, 0
        return ["ethtool", "-i", iface], 15
    if name == "CUDA Toolkit":
        # nvcc 常在 /usr/local/cuda/bin，不在 PATH；运行时用实际找到的全路径
        nvcc = (shutil.which("nvcc") or "/usr/local/cuda/bin/nvcc"
                if _exists("/usr/local/cuda/bin/nvcc") else "")
        if not nvcc:
            return None, 0
        return [nvcc, "--version"], 30
    if name == "lmbench":
        # lat_mem_rd 常被 dpkg 装在 /usr/lib/lmbench/bin/<arch>/，不在 PATH；
        # 直接跑 argv[0]="lat_mem_rd" 会 FileNotFoundError。detect() 已把全路径
        # 记在 path 里，这里从包文件清单再找一次，保证一键运行和「复制命令」一致。
        exe = shutil.which("lat_mem_rd") or _find_pkg_file("lmbench", {"lat_mem_rd"})
        if not exe:
            return None, 0
        return [exe, "64m", "128"], 120
    if name == "bonnie++":
        # bonnie++ 以 root 跑时必须显式 -u root，普通用户则不能带 -u
        argv = ["bonnie++", "-d", "/tmp", "-s", "2g"]
        if os.geteuid() == 0 if hasattr(os, "geteuid") else False:
            argv += ["-u", "root"]
        return argv, 180
    raw = _GUI_RAW.get(name)
    if not raw:
        return None, 0
    return _expand(list(raw[0])), raw[1]


def _expand(argv):
    """把 {cpus} 换成实际线程数：压测要压满，不能写死 4 个。"""
    n = os.cpu_count() or 4
    return [a.replace("{cpus}", str(max(1, n))) for a in argv]


# 需要人填参数的，界面上不代跑，但可以给一句「为什么」
WHY_NOT_RUN = {
    "FurMark": "要图形界面，自己在桌面里开",
    "glmark2": "会全屏渲染，需要显示器",
    "vkmark": "会全屏渲染，需要显示器",
    "lmbench": "交互式菜单，要按提示一步步选",
    "UnixBench": "要先 make 编译，再跑 Run",
    "Phoronix Test Suite": "会联网下载测试套件，耗时不可控",
    "STREAM": "要先编译（gcc），再按核数调 -O3 参数",
    "cuda-bandwidthTest": "CUDA 样例，要先 make",
    "cuda-deviceQuery": "CUDA 样例，要先 make",
    "NCCL Tests": "要指定多卡或多机拓扑",
    "NVIDIA HPC Benchmarks": "容器套件，要传 --gpus 与规模参数",
    "nvtop": "常驻监控界面（TUI），终端里跑",
    "i7z": "常驻监控界面（TUI），终端里跑",
    "radeontop": "常驻监控界面（TUI），终端里跑",
    "amdgpu_top": "常驻监控界面（TUI），终端里跑",
    "intel_gpu_top": "常驻监控界面（TUI），终端里跑",
    "Nsight Compute (ncu)": "要指定被测程序，形如 ncu ./app",
    "Nsight Systems (nsys)": "要指定被测程序，形如 nsys profile ./app",
    "RVS": "整套验证要写配置，按模块挑",
    "dcgmproftester": "要按目标利用率填参数，还要配 dcgmi 采集",
    "trace-cmd": "采集完还要 trace-cmd report 才能看，分两步",
    "peak-mem": "要指定被测命令，形如 peak-mem -- ./build.sh",
    "stressant": "会同时压磁盘和网络，时长不可控",
    "iperf3": "服务端要指定对端 IP，得两台机器配合",
    "netperf": "要填对端主机，形如 netperf -H 10.0.0.2",
    "sas3flash": "刷固件不可逆，界面坚决不代跑",
    "memtest86+": "要重启进引导环境，跑完再回来",
    "mprime": "跑到你手动停为止，界面不代跑",
    "hardinfo2": "要图形界面，自己在桌面里开",
    "s-tui": "常驻监控界面（TUI），终端里跑",
    "btop": "常驻监控界面（TUI），终端里跑",
    "ncdu": "交互式目录浏览，目录要自己挑",
    "nvidia-settings": "要 X 会话，或自己开设置面板",
    "hdparm": "要指定盘，形如 hdparm -tT /dev/sda",
    "f3": "要指定盘，形如 f3probe /dev/sdb；写满整盘的步骤界面不代跑",
    "badblocks": "要指定盘，且不加 -n 会清数据，界面不代跑",
    "y-cruncher": "官网下载解压，参数要按 CPU 规模自己选",
    "htop": "常驻监控界面（TUI），终端里跑",
    "glxgears": "要图形界面，自己在桌面里开；只作冒烟，不是基准",
    "GpuTest": "官网下载解压，要图形界面",
    "Blender": "要 .blend 场景文件才有意义；官方 Blender Benchmark 是另一个安装包",
    "MangoHud": "是叠加层，要挂在游戏 / Vulkan 程序上跑",
    "dd": "要指定盘和大小，形如 dd if=/dev/zero of=/tmp/t.bin bs=1M count=1024 oflag=direct",
    "HPL / Linpack": "要先装 BLAS 再编译，还要按内存写 HPL.dat",
    "Geekbench": "官网下载解压，跑之前要接受许可",
}
