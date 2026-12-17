"""hwbox 硬件与系统信息采集。全部只读，读不到就降级，绝不抛异常。"""

import os
import platform
import re
import socket
import threading
import time

from . import priv as PRIV
from . import util as U
from .util import IS_LINUX, read, read_line, read_int, read_glob, run, run_ok

# 1 秒轮询场景下，同一份硬件快照会被多个接口 / 多个页面同时要：
# lspci、nvidia-smi、ip 这类子进程调用和全量 hwmon 扫描没必要每秒重跑。
_TTL_LOCK = threading.Lock()
_TTL_CACHE = {}


def _ttl_cached(key, ttl, build):
    now = time.time()
    with _TTL_LOCK:
        hit = _TTL_CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = build()
    with _TTL_LOCK:
        _TTL_CACHE[key] = (now, val)
    return val


# ============================================================
#  系统
# ============================================================
def os_pretty():
    if IS_LINUX:
        txt = read("/etc/os-release")
        m = re.search(r'^PRETTY_NAME="?([^"\n]+)"?', txt, re.M)
        if m:
            return m.group(1)
    return "%s %s" % (platform.system(), platform.release())


def os_id():
    txt = read("/etc/os-release")
    m = re.search(r'^ID="?([^"\n]+)"?', txt, re.M)
    return m.group(1) if m else ""


def kernel():
    if IS_LINUX:
        return read_line("/proc/sys/kernel/osrelease") or platform.release()
    return platform.release()


def arch():
    m = platform.machine()
    nice = {
        "x86_64": "x86_64 (64 位)", "aarch64": "ARM64 (aarch64)",
        "armv7l": "ARMv7 (32 位)", "i686": "x86 (32 位)",
        "riscv64": "RISC-V 64",
    }
    return nice.get(m, m)


def hostname():
    return socket.gethostname()


def uptime():
    if IS_LINUX:
        s = read_line("/proc/uptime")
        if s:
            try:
                return float(s.split()[0])
            except (ValueError, IndexError):
                pass
    return None


def loadavg():
    if IS_LINUX:
        s = read_line("/proc/loadavg")
        if s:
            p = s.split()
            return {"1": p[0], "5": p[1], "15": p[2], "running": p[3] if len(p) > 3 else ""}
    return None


def virtualization():
    """判断是否虚拟机，返回 (是否虚拟, 类型)。"""
    if not IS_LINUX:
        return False, ""
    # systemd-detect-virt 最准
    ok, out = run_ok(["systemd-detect-virt"], timeout=2)
    if ok:
        v = out.strip()
        if v and v != "none":
            return True, v
    txt = read_line("/sys/hypervisor/type") or read_line("/sys/hypervisor/uuid")
    if txt:
        return True, "hypervisor"
    cpuinfo = read("/proc/cpuinfo").lower()
    for k, name in (("kvm", "KVM"), ("vmware", "VMware"), ("hyper-v", "Hyper-V"),
                    ("xen", "Xen"), ("qemu", "QEMU"), ("virtualbox", "VirtualBox")):
        if k in cpuinfo:
            return True, name
    return False, ""


_DMI_PLACEHOLDER = ("system product name", "system manufacturer", "default string",
                    "to be filled by o.e.m.", "not specified", "not applicable",
                    "unknown", "none", "oem")


def _dmi_placeholder(v):
    return str(v or "").strip().lower() in _DMI_PLACEHOLDER


def board_info():
    if not IS_LINUX:
        return {}
    d = {}
    # 直接读 DMI，不需要 root
    base = "/sys/class/dmi/id"
    for f, k in (("sys_vendor", "vendor"), ("product_name", "product"),
                 ("board_vendor", "board_vendor"), ("board_name", "board"),
                 ("bios_vendor", "bios_vendor"), ("bios_version", "bios"),
                 ("bios_date", "bios_date")):
        v = read_line(os.path.join(base, f))
        if v:
            d[k] = v
    # 组装机/白牌机常见 "System manufacturer / System Product Name" 占位符，
    # 这时用主板型号代替整机型号，别把无意义字符串当成设备型号。
    if _dmi_placeholder(d.get("product")):
        d["product"] = d.get("board") or ""
    if _dmi_placeholder(d.get("vendor")):
        d["vendor"] = d.get("board_vendor") or ""
    return d


def boot_time():
    if IS_LINUX:
        s = read_line("/proc/stat")
        m = re.search(r"^btime\s+(\d+)", s, re.M)
        if m:
            return int(m.group(1))
    return None


# ============================================================
#  处理器
# ============================================================
def _int_or_none(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _parse_cpuinfo(txt):
    """把 /proc/cpuinfo 拆成块，按 physical id 统计路数、每路核心/线程。

    多路服务器上 `siblings` / `cpu cores` 都是“每颗 CPU”的值，不能直接当整机总量；
    这里按 (physical id, core id) 去重，得到真实的物理核数。
    """
    d = {"model": "", "vendor": "", "sockets": 1, "cores": None, "threads": None,
         "cores_per_socket": None, "threads_per_socket": None,
         "packages": [], "mhz": None, "cache": "", "flags": []}
    if not txt:
        return d

    blocks, cur = [], {}
    for line in txt.splitlines():
        if not line.strip():
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            cur[k.strip()] = v.strip()
    if cur:
        blocks.append(cur)
    if not blocks:
        return d

    def pick(key):
        for b in blocks:
            if b.get(key):
                return b[key].strip()
        return ""

    d["model"] = (pick("model name") or pick("Processor") or pick("cpu model")
                  or pick("Model") or pick("Hardware"))
    d["vendor"] = (pick("vendor_id") or pick("CPU implementer")
                   or pick("vendor") or pick("Manufacturer"))
    d["flags"] = (pick("flags") or pick("Features") or "").split()
    d["mhz"] = None
    m = re.search(r"^cpu MHz\s*:\s*([\d.]+)", txt, re.M)
    if m:
        d["mhz"] = float(m.group(1))
    m = re.search(r"^cache size\s*:\s*(.+)$", txt, re.M)
    if m:
        d["cache"] = m.group(1).strip()

    groups = {}
    for b in blocks:
        sid = b.get("physical id")
        if sid is None:
            sid = "0"
        groups.setdefault(sid, []).append(b)

    packages = []
    total_cores = 0
    for sid, bs in groups.items():
        core_ids = {b.get("core id") for b in bs if b.get("core id") is not None}
        cores = len(core_ids) or _int_or_none(bs[0].get("cpu cores")) or len(bs)
        total_cores += cores
        mhz = None
        try:
            mhz = float(bs[0].get("cpu MHz"))
        except (TypeError, ValueError):
            pass
        packages.append({
            "id": sid,
            "model": bs[0].get("model name") or bs[0].get("Processor") or d["model"],
            "cores": cores,
            "threads": len(bs),
            "mhz": mhz,
            "cache": bs[0].get("cache size") or "",
        })

    # physical id 有 0..N，按数字排；非数字（ARM 等）保持原顺序
    packages.sort(key=lambda p: (_int_or_none(p["id"]) is None, _int_or_none(p["id"]) or 0))
    d["packages"] = packages
    d["sockets"] = len(packages) or 1
    d["threads"] = len(blocks)
    d["cores"] = total_cores or d["threads"]

    per_core = {p["cores"] for p in packages}
    per_thread = {p["threads"] for p in packages}
    d["cores_per_socket"] = per_core.pop() if len(per_core) == 1 else None
    d["threads_per_socket"] = per_thread.pop() if len(per_thread) == 1 else None
    return d


def cpu_info():
    if IS_LINUX:
        txt = read("/proc/cpuinfo")
        d = _parse_cpuinfo(txt)
        if not d["model"]:
            d["model"] = platform.processor() or ""
        if not d["threads"]:
            d["threads"] = os.cpu_count()
        if not d["cores"]:
            d["cores"] = d["threads"]
        if not d["packages"]:
            d["packages"] = [{"id": "0", "model": d["model"], "cores": d["cores"],
                              "threads": d["threads"], "mhz": d["mhz"], "cache": d["cache"]}]
        d["arch"] = platform.machine()
        return d

    d = {"model": platform.processor() or "演示处理器", "vendor": "",
         "sockets": 1, "cores": os.cpu_count(), "threads": os.cpu_count(),
         "cores_per_socket": os.cpu_count(), "threads_per_socket": os.cpu_count(),
         "packages": [], "mhz": None, "cache": "", "flags": [],
         "arch": platform.machine()}
    d["packages"] = [{"id": "0", "model": d["model"], "cores": d["cores"],
                      "threads": d["threads"], "mhz": None, "cache": ""}]
    return d


def cpu_freq_now():
    """当前频率（Hz），优先 cpufreq，退回 /proc/cpuinfo 的 MHz。"""
    if not IS_LINUX:
        return None
    vals = []
    for p in read_glob("/sys/devices/system/cpu", r"^cpu\d+$"):
        v = read_int(os.path.join(p, "cpufreq", "scaling_cur_freq"))
        if v:
            vals.append(v * 1000)
    if vals:
        return sum(vals) / len(vals)
    m = re.search(r"^cpu MHz\s*:\s*([\d.]+)", read("/proc/cpuinfo"), re.M)
    if m:
        return float(m.group(1)) * 1e6
    return None


def cpu_freq_max():
    if not IS_LINUX:
        return None
    for p in read_glob("/sys/devices/system/cpu", r"^cpu\d+$"):
        v = read_int(os.path.join(p, "cpufreq", "cpuinfo_max_freq"))
        if v:
            return v * 1000
    return None


def cpu_freq_base():
    """标称（基础）频率。cpufreq 的 base_frequency 才是它，/proc/cpuinfo 的
    「cpu MHz」是那一刻的实时频率 —— 空闲时能低到 800 MHz，标成「标称」会让人以为
    这颗 U 的主频只有 0.9 GHz。拿不到就返回 None。"""
    if not IS_LINUX:
        return None
    for p in read_glob("/sys/devices/system/cpu", r"^cpu\d+$"):
        v = read_int(os.path.join(p, "cpufreq", "base_frequency"))
        if v:
            return v * 1000
    return None


def cpu_caches():
    """缓存层级 [(level, type, size_str), ...]"""
    if not IS_LINUX:
        return []
    out = []
    base = "/sys/devices/system/cpu/cpu0/cache"
    for idx in read_glob(base, r"^index\d+$"):
        lvl = read_int(os.path.join(idx, "level"))
        typ = read_line(os.path.join(idx, "type"))
        size = read_line(os.path.join(idx, "size"))
        if lvl:
            out.append((lvl, typ, size))
    return out


_CPU_LOCK = threading.Lock()
_CPU_MIN_DT = 0.2                # 两次采样至少间隔 0.2 秒，避免并发/密集调用只量到几毫秒
_prev_cpu = {"total": None, "idle": None, "ts": 0.0, "pct": None}


_CORE_THREADS = None


def core_threads():
    """按物理核分组逻辑 CPU：[{core, pkg, threads: [...]}, ...]。

    coretemp 的标签就是 core_id（这颗 14900HX 的 P 核是 0/4/8…，E 核是
    32/33…），有了这张表，逐核温度和每核负载才能对上同一个圈。拓扑是死的，
    第一次读完就缓存。
    """
    global _CORE_THREADS
    if _CORE_THREADS is not None:
        return _CORE_THREADS
    groups = {}
    if IS_LINUX:
        base = "/sys/devices/system/cpu"
        try:
            names = [n for n in os.listdir(base) if re.match(r"^cpu\d+$", n)]
        except OSError:
            names = []
        for n in sorted(names, key=lambda s: int(s[3:])):
            idx = int(n[3:])
            core = read_int(os.path.join(base, n, "topology", "core_id"))
            pkg = read_int(os.path.join(base, n, "topology", "physical_package_id"))
            key = (0 if pkg is None else pkg, idx if core is None else core)
            groups.setdefault(key, []).append(idx)
    _CORE_THREADS = [{"core": k[1], "pkg": k[0], "threads": v}
                     for k, v in sorted(groups.items())]
    return _CORE_THREADS


def cpu_usage():
    """总体 CPU 使用率（0-100），基于两次采样差值。

    多个标签页 / 接口同时来问时共用一份最新采样：间隔不足 0.2 秒的直接返回
    上一次结果，既不重复覆盖采样点，也不会把窗口缩成几毫秒给出乱跳的值。
    """
    if not IS_LINUX:
        return None
    txt = read("/proc/stat")
    m = re.search(r"^cpu\s+(.+)$", txt, re.M)
    if not m:
        return None
    vals = [int(x) for x in m.group(1).split()[:8]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    total = sum(vals)
    now = time.time()
    with _CPU_LOCK:
        prev = _prev_cpu
        if prev["total"] is None:
            _prev_cpu.update(total=total, idle=idle, ts=now, pct=None)
            return None
        if now - prev["ts"] < _CPU_MIN_DT:
            return prev["pct"]
        dt = total - prev["total"]
        di = idle - prev["idle"]
        pct = 0.0 if dt <= 0 else max(0.0, min(100.0, (1.0 - di / dt) * 100.0))
        _prev_cpu.update(total=total, idle=idle, ts=now, pct=pct)
        return pct


_CORES_LOCK = threading.Lock()
_prev_cores = None
_prev_cores_pct = {}
_prev_cores_ts = 0.0


def _cpu_snapshot():
    """读取每核 (total, idle) 累计值。"""
    snap = {}
    for m in re.finditer(r"^cpu(\d+)\s+(.+)$", read("/proc/stat"), re.M):
        vals = [int(x) for x in m.group(2).split()[:8]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        snap[int(m.group(1))] = (sum(vals), idle)
    return snap


def per_core_usage():
    """每个逻辑核的实时使用率（基于两次采样差值）。

    首次调用立刻返回一排 0 并记下基准，不再在 HTTP 处理线程里 sleep(0.2)；
    之后同样有 0.2 秒最小窗口，多个并发调用共用同一份结果。
    """
    if not IS_LINUX:
        return []
    global _prev_cores, _prev_cores_pct, _prev_cores_ts
    cur = _cpu_snapshot()
    now = time.time()
    with _CORES_LOCK:
        order = sorted(cur)
        if _prev_cores is None:
            _prev_cores = cur
            _prev_cores_ts = now
            _prev_cores_pct = {idx: 0.0 for idx in order}
            return [0.0] * len(order)
        if _prev_cores_pct and now - _prev_cores_ts < _CPU_MIN_DT:
            return [round(_prev_cores_pct.get(idx, 0.0), 1) for idx in order]
        out = {}
        for idx in order:
            total, idle = cur[idx]
            prev = _prev_cores.get(idx)
            if prev:
                dt, di = total - prev[0], idle - prev[1]
                pct = 0.0 if dt <= 0 else max(0.0, min(100.0, (1.0 - di / float(dt)) * 100.0))
            else:
                pct = 0.0
            out[idx] = round(pct, 1)
        _prev_cores = cur
        _prev_cores_pct = out
        _prev_cores_ts = now
        return [out[idx] for idx in order]


def cpu_temp():
    """CPU 温度（摄氏度）。"""
    if not IS_LINUX:
        return None
    for chip in read_glob("/sys/class/hwmon", r"^hwmon\d+$"):
        name = read_line(os.path.join(chip, "name")).lower()
        if name in ("coretemp", "k10temp", "zenpower", "coretemp-isa-0000"):
            for f in read_glob(chip, r"^temp\d+_input$"):
                v = read_int(f)
                if v:
                    return v / 1000.0
    # 退回任意温度
    for chip in read_glob("/sys/class/hwmon", r"^hwmon\d+$"):
        label = (read_line(os.path.join(chip, "name")) or "").lower()
        if "nvme" in label or "acpi" in label:
            continue
        for f in read_glob(chip, r"^temp\d+_input$"):
            v = read_int(f)
            if v and 0 < v / 1000.0 < 120:
                return v / 1000.0
    return None


def cpu_temp_each():
    """逐核 CPU 温度：[{label, value}]，含 Package / Tctl。
    只认真正的 CPU 传感器芯片，避免把网卡 / NVMe 的温度混进来。
    """
    out = []
    if not IS_LINUX:
        return out
    CPU_CHIPS = ("coretemp", "k10temp", "zenpower", "core_temp")
    for chip in read_glob("/sys/class/hwmon", r"^hwmon\d+$"):
        name = (read_line(os.path.join(chip, "name")) or "").lower()
        if name not in CPU_CHIPS:
            continue
        for f in read_glob(chip, r"^temp\d+_input$"):
            v = read_int(f)
            if v is None or not (0 <= v / 1000.0 < 125):
                continue
            base = os.path.basename(f)[:-6]
            label = read_line(os.path.join(chip, base + "_label")) or base
            out.append({"label": label, "value": v / 1000.0})
    out.sort(key=lambda x: U.natkey(x["label"]))
    return out


def mem_temp_each():
    """内存条温度：[{label, value}]。
    DDR5 的 SPD 温度经 jc42 / spd5118 驱动暴露；消费级 DDR4 一般没有。
    只在 hwmon 芯片名或标签确实指向内存时才收，读不到就返回空列表。
    """
    out = []
    if not IS_LINUX:
        return out
    MEM_KEYS = ("dimm", "memory", "dram", "spd5118", "spd", "jc42")
    for chip in read_glob("/sys/class/hwmon", r"^hwmon\d+$"):
        cname = (read_line(os.path.join(chip, "name")) or "").lower()
        for f in read_glob(chip, r"^temp\d+_input$"):
            base = os.path.basename(f)[:-6]
            label = read_line(os.path.join(chip, base + "_label")) or base
            hay = (label + " " + cname).lower()
            if not any(k in hay for k in MEM_KEYS):
                continue
            v = read_int(f)
            if v is None or not (0 <= v / 1000.0 < 125):
                continue
            out.append({"label": label or cname or base, "value": v / 1000.0})
    out.sort(key=lambda x: U.natkey(x["label"]))
    return out


def gpu_temp_each():
    """每块显卡温度：[{name, value, source}]。
    NVIDIA 优先 nvidia-smi（每卡），AMD / Intel 读 DRM 下的 hwmon。
    """
    out = []
    covered = set()
    for nv in gpu_nvidia():
        t = nv.get("temp")
        if t in (None, ""):
            continue
        try:
            t = float(t)
        except (TypeError, ValueError):
            continue
        out.append({"name": nv.get("name") or "NVIDIA GPU",
                    "value": t, "source": "nvidia-smi"})
        pci = _short_pci(nv.get("pci"))
        if pci:
            covered.add(pci)
    if IS_LINUX:
        for card in read_glob("/sys/class/drm", r"^card\d+$"):
            dev = os.path.join(card, "device")
            pci = _short_pci(os.path.basename(os.path.realpath(dev)))
            if pci and pci in covered:
                continue
            for chip in read_glob(os.path.join(dev, "hwmon"), r"^hwmon\d+$"):
                got = False
                for f in read_glob(chip, r"^temp\d+_input$"):
                    v = read_int(f)
                    if v is None or not (0 <= v / 1000.0 < 125):
                        continue
                    base = os.path.basename(f)[:-6]
                    label = read_line(os.path.join(chip, base + "_label")) or base
                    out.append({"name": "%s · %s" % (os.path.basename(card), label),
                                "value": v / 1000.0, "source": "drm hwmon"})
                    got = True
                    break  # 一块卡只取一个代表温度（通常是 edge）
                if got:
                    if pci:
                        covered.add(pci)
                    break
    return out


# ============================================================
#  内存
# ============================================================
def mem_info():
    d = {"total": None, "free": None, "available": None, "used": None,
         "buffers": None, "cached": None, "swap_total": None, "swap_used": None}
    if IS_LINUX:
        txt = read("/proc/meminfo")
        kv = {}
        for line in txt.splitlines():
            m = re.match(r"^(\w+(?:\(\w+\))?):\s+(\d+)", line)
            if m:
                kv[m.group(1)] = int(m.group(2)) * 1024
        d["total"] = kv.get("MemTotal")
        d["free"] = kv.get("MemFree")
        d["available"] = kv.get("MemAvailable", kv.get("MemFree"))
        d["buffers"] = kv.get("Buffers", 0)
        d["cached"] = kv.get("Cached", 0)
        if d["total"] and d["available"] is not None:
            d["used"] = d["total"] - d["available"]
        st = kv.get("SwapTotal", 0)
        sf = kv.get("SwapFree", 0)
        d["swap_total"] = st
        d["swap_used"] = (st - sf) if st else 0
    return d


_DMI_MEM = {"ts": 0.0, "out": "", "source": "", "cache_ts": 0.0,
            "need_auth": False, "error": ""}


def _dmi_memory_raw():
    """dmidecode -t memory 的输出。

    dmidecode 读 /dev/mem，普通用户直接跑会失败。这里交给 priv.probe：
    直读 → sudo -n → 上次授权的缓存，都拿不到才返回空（界面提示授权）。
    同一次运行内短期缓存，失败结果也缓存 5 秒，免得每次刷新都白跑一遍。
    """
    if not IS_LINUX or not U.have("dmidecode"):
        return ""
    now = time.time()
    if _DMI_MEM["ts"] and now - _DMI_MEM["ts"] < (10 if _DMI_MEM["out"] else 5):
        return _DMI_MEM["out"]
    r = PRIV.probe(["dmidecode", "-t", "memory"], timeout=8,
                   cache="dmi-memory.txt",
                   accept=lambda rc, out: "Memory Device" in (out or ""))
    _DMI_MEM.update(ts=now, out=r["text"], source=r["source"],
                    cache_ts=r["ts"], need_auth=r["need_auth"],
                    error=r["error"])
    return r["text"]


def _parse_dmi_memory(out):
    """解析所有 Memory Device 条目，空插槽也保留（populated=False）。"""
    mods, cur = [], None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Memory Device"):
            if cur is not None:
                mods.append(cur)
            cur = {}
            continue
        if cur is None:
            continue
        m = re.match(r"^(\w[\w \.()#/-]*):\s*(.+)$", s)
        if m:
            cur[m.group(1).strip()] = m.group(2).strip()
    if cur is not None:
        mods.append(cur)
    for mo in mods:
        size = (mo.get("Size") or "").strip()
        low = size.lower()
        mo["populated"] = bool(size) and low not in (
            "no module installed", "not installed", "unknown", "0 mb", "0 gb", "0")
    return mods


def mem_slots():
    """全部内存插槽（含空槽）。普通用户会走 sudo -n 或上次授权的缓存。"""
    return _parse_dmi_memory(_dmi_memory_raw())


def mem_modules():
    """已安装的内存条明细。"""
    return [mo for mo in mem_slots() if mo.get("populated")]


def mem_status():
    """内存条数据的来路：live / sudo / cache / 空（需要授权）。"""
    _dmi_memory_raw()
    return {
        "source": _DMI_MEM["source"],
        "ts": _DMI_MEM["cache_ts"] if _DMI_MEM["source"] == "cache" else 0.0,
        "need_auth": bool(_DMI_MEM["need_auth"]) and not _DMI_MEM["out"],
        "error": _DMI_MEM["error"],
    }


def reset_mem_cache():
    """授权成功或用户点刷新时，让下一次读取重新走一遍。"""
    _DMI_MEM.update(ts=0.0, out="", source="", cache_ts=0.0,
                    need_auth=False, error="")


# ============================================================
#  网络
# ============================================================
def _operstate(path, wireless=False):
    """读 operstate；只有无线网卡才做抖动抹平。

    iwlwifi 这类无线驱动在省电 / 扫描信道时会短暂 netif_carrier_off，operstate
    就在 up / down 之间来回跳 —— 实测同一块网卡连读 20 次，9 次是 down，可它
    明明有 IP、收发计数还在涨。有线网卡（veth / docker / 物理口）不存在这种
    情况，对每一块 down 的接口都 sleep 两次 15ms，接口一多每次轮询都要被拖慢
    几百毫秒，所以只对无线做。
    """
    p = os.path.join(path, "operstate")
    st = read_line(p) or "unknown"
    if st == "up" or not wireless:
        return st
    for _ in range(2):
        time.sleep(0.015)
        again = read_line(p)
        if again == "up":
            return "up"
    return st


def net_ifaces():
    out = []
    if not IS_LINUX:
        return out
    base = "/sys/class/net"
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for name in sorted(names):
        if name == "lo":
            continue
        p = os.path.join(base, name)
        wireless = (name.startswith(("wl", "ww"))
                    or os.path.isdir(os.path.join(p, "wireless"))
                    or os.path.isdir(os.path.join(p, "phy80211")))
        d = {"name": name, "state": _operstate(p, wireless),
             "mac": read_line(os.path.join(p, "address")) or "",
             "speed": None, "driver": "", "rx": 0, "tx": 0}
        sp = read_int(os.path.join(p, "speed"))
        if sp and sp > 0:
            d["speed"] = sp
        drv = os.path.join(p, "device", "driver")
        if os.path.islink(drv):
            d["driver"] = os.path.basename(os.path.realpath(drv))
        d["rx"] = read_int(os.path.join(p, "statistics", "rx_bytes"), 0) or 0
        d["tx"] = read_int(os.path.join(p, "statistics", "tx_bytes"), 0) or 0
        out.append(d)
    return out


def net_addrs():
    """{iface: {"ipv4": [...], "ipv6": [...]}}（2 秒缓存，网络页每秒轮询）"""
    if not IS_LINUX:
        return {}

    def _build():
        res = {}
        ok, out = run_ok(["ip", "-o", "addr"], timeout=3)
        if ok and out.strip():
            for line in out.splitlines():
                m = re.match(r"^\d+:\s+(\S+)\s+inet6?\s+([0-9a-fA-F:.]+)/(\d+)", line)
                if not m:
                    continue
                # veth 等接口在 ip 输出里常带 @ifN 后缀（veth123@if5），
                # 而 /sys/class/net 和 net_ifaces() 里只有 veth123，必须对齐
                iface = m.group(1).split("@", 1)[0]
                addr = m.group(2)
                key = "ipv6" if ":" in addr else "ipv4"
                res.setdefault(iface, {"ipv4": [], "ipv6": []})[key].append(addr)
            return res
        return _net_addrs_fallback()

    return _ttl_cached("net_addrs", 2.0, _build)


def _net_addrs_fallback():
    """没有 iproute2 / ip 命令时的只读回退：IPv6 读 /proc/net/if_inet6，IPv4 走 SIOCGIFADDR。"""
    res = {}

    def _slot(name):
        return res.setdefault(name, {"ipv4": [], "ipv6": []})

    # IPv6：hex32 ifindex prefixlen scope flags devname
    txt = read("/proc/net/if_inet6")
    for line in txt.splitlines():
        p = line.split()
        if len(p) < 6:
            continue
        try:
            raw = bytes.fromhex(p[0])
            if len(raw) != 16:
                continue
            addr = socket.inet_ntop(socket.AF_INET6, raw)
        except (ValueError, OSError):
            continue
        _slot(p[5])["ipv6"].append(addr)

    # IPv4：AF_INET ioctl(SIOCGIFADDR) 逐个接口问一遍
    try:
        import fcntl
        import struct
        names = [n for _i, n in socket.if_nameindex()]
    except (ImportError, OSError):
        names = []
    SIOCGIFADDR = 0x8915
    for name in names:
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            ifreq = struct.pack("256s", name.encode("utf-8", "replace")[:15])
            out = fcntl.ioctl(s.fileno(), SIOCGIFADDR, ifreq)
            addr = socket.inet_ntoa(out[20:24])
        except OSError:
            continue
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        _slot(name)["ipv4"].append(addr)
    return res


# ============================================================
#  显卡 / PCI
# ============================================================
def gpu_list():
    if not IS_LINUX or not U.have("lspci"):
        return []

    def _build():
        out = []
        ok, txt = run_ok(["lspci", "-nn"], timeout=4)
        if not ok:
            return out
        for line in txt.splitlines():
            low = line.lower()
            if "vga compatible controller" in low or "3d controller" in low or "display controller" in low:
                # 行格式：01:00.0 VGA compatible controller [0300]: NVIDIA ... [10de:28e0]
                # PCI 地址本身带冒号，不能按冒号直接切
                m = re.match(r"^(\S+)\s+[^:]+:\s*(.*)$", line)
                if not m:
                    continue
                slot, desc = m.group(1).strip(), m.group(2).strip()
                # 拆出厂商 PCI ID
                mid = re.search(r"\[([0-9a-f]{4}:[0-9a-f]{4})\]", desc)
                pid = mid.group(1) if mid else ""
                name = re.sub(r"\(rev [0-9a-f]+\)", "", desc)
                name = re.sub(r"\s*\[[0-9a-f]{4}:[0-9a-f]{4}\]\s*$", "", name).strip()
                out.append({"slot": slot, "name": name, "pci_id": pid})
        return out

    return [dict(x) for x in _ttl_cached("gpu_list", 5.0, _build)]


def _short_pci(v):
    """00000000:01:00.0 -> 01:00.0，便于和 lspci 的槽位对上。"""
    p = [x for x in str(v or "").strip().split(":") if x]
    return ":".join(p[-2:]) if len(p) >= 2 else str(v or "").strip()


def _parse_nvidia_smi(out):
    """解析 nvidia-smi CSV，多卡每行一条。"""
    res = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        p = [x.strip() for x in line.split(",")]
        if len(p) < 3:
            continue
        rec = {"index": p[0], "name": p[1], "mem": p[2]}
        if len(p) > 3:
            rec["driver"] = p[3]
        if len(p) > 4:
            rec["temp"] = p[4]
        if len(p) > 5:
            rec["util"] = p[5]
        if len(p) > 6:
            rec["pci"] = _short_pci(p[6])
        res.append(rec)
    return res


def _nvidia_mem_temp():
    """显存温度（NVIDIA）：只有数据中心卡 / 新驱动才暴露 temperature.memory。

    消费级卡和老驱动这列要么命令直接报错，要么给 [N/A] / [Not Supported]，
    都按「没有传感器」处理，不编造数值。
    """
    if not U.have("nvidia-smi"):
        return {}
    ok, out = run_ok(["nvidia-smi", "--query-gpu=index,temperature.memory",
                      "--format=csv,noheader,nounits"], timeout=6)
    if not ok:
        return {}
    res = {}
    for line in out.splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) < 2 or p[1] in ("", "N/A", "[N/A]", "[Not Supported]"):
            continue
        try:
            res[p[0]] = float(p[1])
        except ValueError:
            continue
    return res


def gpu_nvidia():
    """所有 NVIDIA GPU 的实时状态；没有 nvidia-smi 返回 []（2 秒缓存）。

    显卡页每秒轮询 /api/gpu，告警每 5 秒也会问一次；nvidia-smi 每次要起
    子进程、碰驱动卡住时单次就能阻塞几秒，必须做短缓存。
    """
    if not U.have("nvidia-smi"):
        return []

    def _build():
        fields = ["index,name,memory.total,driver_version,temperature.gpu,"
                  "utilization.gpu,pci.bus_id",
                  # 老驱动可能不认 pci.bus_id，退回不带槽位的查询
                  "index,name,memory.total,driver_version,temperature.gpu,utilization.gpu"]
        for q in fields:
            ok, out = run_ok(["nvidia-smi", "--query-gpu=" + q,
                              "--format=csv,noheader,nounits"], timeout=6)
            if ok:
                gpus = _parse_nvidia_smi(out)
                mt = _nvidia_mem_temp()
                for g in gpus:
                    if g.get("index") in mt:
                        g["mem_temp"] = mt[g["index"]]
                return gpus
        return []

    return [dict(x) for x in _ttl_cached("gpu_nvidia", 2.0, _build)]


def gpu_driver():
    """兼容旧调用：返回第一块 NVIDIA GPU 的信息。"""
    gpus = gpu_nvidia()
    return gpus[0] if gpus else {}


# ============================================================
#  传感器
# ============================================================
def gpu_vram_temp():
    """显存温度：[{pci, name, value, source}]。

    NVIDIA 走 nvidia-smi 的 temperature.memory（数据中心卡、GDDR6X 等才有）；
    AMD / Intel 读 DRM hwmon 里标签是 mem / vram / gddr 的那一路（amdgpu 的
    显存温度一般是 temp3）。没有传感器的卡不出现，界面显示「无传感器」。
    """
    out, covered = [], set()
    for nv in gpu_nvidia():
        v = nv.get("mem_temp")
        if v is None:
            continue
        pci = _short_pci(nv.get("pci"))
        out.append({"pci": pci, "name": nv.get("name") or "NVIDIA GPU",
                    "value": float(v), "source": "nvidia-smi"})
        if pci:
            covered.add(pci)
    if IS_LINUX:
        for card in read_glob("/sys/class/drm", r"^card\d+$"):
            dev = os.path.join(card, "device")
            pci = _short_pci(os.path.basename(os.path.realpath(dev)))
            if pci and pci in covered:
                continue
            done = False
            for chip in read_glob(os.path.join(dev, "hwmon"), r"^hwmon\d+$"):
                for f in read_glob(chip, r"^temp\d+_input$"):
                    base = os.path.basename(f)[:-6]
                    label = (read_line(os.path.join(chip, base + "_label")) or "").lower()
                    if label not in ("mem", "vram", "gddr", "gpu mem", "memory"):
                        continue
                    val = read_int(f)
                    if val is None or not (0 <= val / 1000.0 < 125):
                        continue
                    out.append({"pci": pci, "name": os.path.basename(card),
                                "value": val / 1000.0, "source": "drm hwmon"})
                    done = True
                    break
                if done:
                    break
    return out


def hwmon_list():
    """[{chip, label, value, unit, kind}]，已按类型 / 芯片 / 标签自然排序（1 秒缓存）。"""
    if not IS_LINUX:
        return []

    def _build():
        out = []
        chips = read_glob("/sys/class/hwmon", r"^hwmon\d+$")
        # 同名芯片要能分清：两块 NVMe 的 hwmon 都叫 nvme，不标设备就成对不上了
        meta, dup = {}, {}
        for chip in chips:
            cname = read_line(os.path.join(chip, "name")) or os.path.basename(chip)
            dev = os.path.basename(os.path.realpath(os.path.join(chip, "device")))
            meta[chip] = (cname, dev)
            dup.setdefault(cname, 0)
            dup[cname] += 1
        for chip in chips:
            cname, dev = meta.get(chip, (os.path.basename(chip), ""))
            shown = "%s(%s)" % (cname, dev) if dup.get(cname, 0) > 1 and dev else cname
            for kind, unit, div in (("temp", "°C", 1000.0), ("fan", "RPM", 1.0),
                                    ("in", "V", 1000.0), ("power", "W", 1e6)):
                for f in read_glob(chip, r"^%s\d+_input$" % kind):
                    base = os.path.basename(f)[:-6]
                    v = read_int(f)
                    if v is None:
                        continue
                    label = read_line(os.path.join(chip, base + "_label"))
                    out.append({"chip": shown, "label": label or base,
                                "value": v / div, "unit": unit, "kind": kind})
        order = {"temp": 0, "fan": 1, "power": 2, "in": 3}
        # Package 排在同芯片最前面，其余按 Core 编号自然序（Core 4 在 Core 12 前）
        out.sort(key=lambda x: (order.get(x["kind"], 9), x["chip"],
                                0 if x["label"].lower().startswith("package") else 1,
                                U.natkey(x["label"])))
        return out

    return [dict(x) for x in _ttl_cached("hwmon_list", 1.0, _build)]


# ============================================================
#  服务与进程（服务器特色）
# ============================================================
def failed_units():
    """systemd 启动失败的单元列表；无法判断（非 systemd 或 systemctl 执行失败）返回 None。"""
    if not IS_LINUX or not U.have("systemctl"):
        return None
    if not os.path.isdir("/run/systemd/system"):
        return None
    ok, out = run_ok(["systemctl", "--failed", "--no-legend", "--plain"], timeout=5)
    if not ok and not out.strip():
        return None
    res = []
    for line in out.splitlines():
        p = line.split()
        if p:
            res.append(p[0])
    return res


def top_procs(n=8):
    """CPU 占用最高的进程。"""
    if not IS_LINUX:
        return []
    ok, out = run_ok(["ps", "-eo", "pid,pcpu,pmem,comm", "--sort=-pcpu", "--no-headers"], timeout=4)
    res = []
    if ok:
        for line in out.splitlines()[:n]:
            p = line.split(None, 3)
            if len(p) == 4:
                res.append({"pid": p[0], "cpu": p[1], "mem": p[2], "name": p[3]})
    return res


def current_user():
    """当前运行身份的用户名。"""
    try:
        import getpass
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER") or os.environ.get("USERNAME") or "—"


def logged_users():
    if not IS_LINUX or not U.have("who"):
        return []
    ok, out = run_ok(["who"], timeout=3)
    return [l for l in out.splitlines() if l.strip()] if ok else []
