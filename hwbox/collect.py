"""hwbox 硬件与系统信息采集。全部只读，读不到就降级，绝不抛异常。"""

import os
import platform
import re
import socket
import time

from . import util as U
from .util import IS_LINUX, read, read_line, read_int, read_glob, run, run_ok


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
def cpu_info():
    d = {"model": "", "vendor": "", "cores": None, "threads": None,
         "mhz": None, "cache": "", "flags": [], "arch": platform.machine()}
    if IS_LINUX:
        txt = read("/proc/cpuinfo")
        if txt:
            m = re.search(r"^model name\s*:\s*(.+)$", txt, re.M)
            if m:
                d["model"] = m.group(1).strip()
            if not d["model"]:
                m = re.search(r"^(?:Model|Processor)\s*:\s*(.+)$", txt, re.M)
                if m:
                    d["model"] = m.group(1).strip()
            m = re.search(r"^vendor_id\s*:\s*(.+)$", txt, re.M)
            if m:
                d["vendor"] = m.group(1).strip()
            m = re.search(r"^cpu cores\s*:\s*(\d+)", txt, re.M)
            if m:
                d["cores"] = int(m.group(1))
            m = re.search(r"^siblings\s*:\s*(\d+)", txt, re.M)
            if m:
                d["threads"] = int(m.group(1))
            m = re.search(r"^cpu MHz\s*:\s*([\d.]+)", txt, re.M)
            if m:
                d["mhz"] = float(m.group(1))
            m = re.search(r"^cache size\s*:\s*(.+)$", txt, re.M)
            if m:
                d["cache"] = m.group(1).strip()
            m = re.search(r"^flags\s*:\s*(.+)$", txt, re.M)
            if m:
                d["flags"] = m.group(1).split()
            m = re.search(r"^Processor\s*:\s*(.+)$", txt, re.M)
            if m and not d["model"]:
                d["model"] = m.group(1).strip()
        if d["threads"] is None:
            n = 0
            for line in txt.splitlines():
                if line.startswith("processor"):
                    n += 1
            d["threads"] = n or os.cpu_count()
        if d["cores"] is None:
            d["cores"] = d["threads"]
    else:
        d["model"] = platform.processor() or "演示处理器"
        d["threads"] = os.cpu_count()
        d["cores"] = d["threads"]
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


_prev_cpu = {"total": None, "idle": None, "ts": 0}


def cpu_usage():
    """总体 CPU 使用率（0-100），基于两次采样差值。"""
    if not IS_LINUX:
        return None
    txt = read("/proc/stat")
    m = re.search(r"^cpu\s+(.+)$", txt, re.M)
    if not m:
        return None
    vals = [int(x) for x in m.group(1).split()[:8]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    total = sum(vals)
    prev = _prev_cpu
    _prev_cpu.update(total=total, idle=idle, ts=time.time())
    if prev["total"] is None:
        return None
    dt = total - prev["total"]
    di = idle - prev["idle"]
    if dt <= 0:
        return 0.0
    return max(0.0, min(100.0, (1.0 - di / dt) * 100.0))


_prev_cores = {}


def _cpu_snapshot():
    """读取每核 (total, idle) 累计值。"""
    snap = {}
    for m in re.finditer(r"^cpu(\d+)\s+(.+)$", read("/proc/stat"), re.M):
        vals = [int(x) for x in m.group(2).split()[:8]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        snap[int(m.group(1))] = (sum(vals), idle)
    return snap


def per_core_usage():
    """每个逻辑核的实时使用率（基于两次采样差值）。"""
    if not IS_LINUX:
        return []
    global _prev_cores
    if not _prev_cores:
        _prev_cores = _cpu_snapshot()
        time.sleep(0.2)
    cur = _cpu_snapshot()
    out = []
    for idx in sorted(cur):
        total, idle = cur[idx]
        prev = _prev_cores.get(idx)
        if prev:
            dt, di = total - prev[0], idle - prev[1]
            pct = 0.0 if dt <= 0 else max(0.0, min(100.0, (1.0 - di / float(dt)) * 100.0))
        else:
            pct = 0.0
        out.append(round(pct, 1))
    _prev_cores = cur
    return out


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


def mem_modules():
    """内存条明细，需 root + dmidecode。"""
    if not IS_LINUX or not U.have("dmidecode"):
        return []
    ok, out = run_ok(["dmidecode", "-t", "memory"], timeout=6)
    if not ok or not out:
        return []
    mods, cur = [], None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Memory Device"):
            if cur and cur.get("size") and cur["size"] not in ("No Module Installed", "Unknown"):
                mods.append(cur)
            cur = {}
            continue
        if cur is None:
            continue
        m = re.match(r"^(\w[\w \.()#/-]*):\s*(.+)$", s)
        if m:
            cur[m.group(1).strip()] = m.group(2).strip()
    if cur and cur.get("size") and cur["size"] not in ("No Module Installed", "Unknown"):
        mods.append(cur)
    return mods


# ============================================================
#  网络
# ============================================================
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
        d = {"name": name, "state": read_line(os.path.join(p, "operstate")) or "unknown",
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
    """{iface: {"ipv4": [...], "ipv6": [...]}}"""
    res = {}
    if not IS_LINUX:
        return res
    ok, out = run_ok(["ip", "-o", "addr"], timeout=3)
    if not ok:
        return res
    for line in out.splitlines():
        m = re.match(r"^\d+:\s+(\S+)\s+inet6?\s+([0-9a-fA-F:.]+)/(\d+)", line)
        if not m:
            continue
        iface, addr = m.group(1), m.group(2)
        key = "ipv6" if ":" in addr else "ipv4"
        res.setdefault(iface, {"ipv4": [], "ipv6": []})[key].append(addr)
    return res


# ============================================================
#  显卡 / PCI
# ============================================================
def gpu_list():
    out = []
    if not IS_LINUX or not U.have("lspci"):
        return out
    ok, txt = run_ok(["lspci", "-nn"], timeout=4)
    if not ok:
        return out
    for line in txt.splitlines():
        low = line.lower()
        if "vga compatible controller" in low or "3d controller" in low or "display controller" in low:
            parts = line.split(":", 2)
            slot = parts[0].strip() if parts else ""
            desc = parts[2].strip() if len(parts) > 2 else line
            # 拆出厂商 PCI ID
            m = re.search(r"\[([0-9a-f]{4}:[0-9a-f]{4})\]", desc)
            pid = m.group(1) if m else ""
            name = re.sub(r"\s*\[[0-9a-f]{4}:[0-9a-f]{4}\]\s*$", "", desc).strip()
            name = re.sub(r"\(rev [0-9a-f]+\)", "", name).strip()
            out.append({"slot": slot, "name": name, "pci_id": pid})
    return out


def gpu_driver():
    """NVIDIA 驱动版本与显存，若有 nvidia-smi。"""
    d = {}
    if not U.have("nvidia-smi"):
        return d
    ok, out = run_ok(["nvidia-smi", "--query-gpu=name,memory.total,driver_version,temperature.gpu,utilization.gpu",
                      "--format=csv,noheader,nounits"], timeout=5)
    if ok and out.strip():
        p = [x.strip() for x in out.strip().splitlines()[0].split(",")]
        if len(p) >= 3:
            d = {"name": p[0], "mem": p[1], "driver": p[2]}
            if len(p) > 3:
                d["temp"] = p[3]
            if len(p) > 4:
                d["util"] = p[4]
    return d


# ============================================================
#  传感器
# ============================================================
def hwmon_list():
    """[{chip, label, value, unit, kind}]，按类型分类。"""
    out = []
    if not IS_LINUX:
        return out
    for chip in read_glob("/sys/class/hwmon", r"^hwmon\d+$"):
        cname = read_line(os.path.join(chip, "name")) or os.path.basename(chip)
        for kind, unit, div in (("temp", "°C", 1000.0), ("fan", "RPM", 1.0),
                                ("in", "V", 1000.0), ("power", "W", 1e6)):
            for f in read_glob(chip, r"^%s\d+_input$" % kind):
                base = os.path.basename(f)[:-6]
                v = read_int(f)
                if v is None:
                    continue
                label = read_line(os.path.join(chip, base + "_label"))
                out.append({"chip": cname, "label": label or base,
                            "value": v / div, "unit": unit, "kind": kind})
    return out


# ============================================================
#  服务与进程（服务器特色）
# ============================================================
def failed_units():
    if not IS_LINUX or not U.have("systemctl"):
        return []
    ok, out = run_ok(["systemctl", "--failed", "--no-legend", "--plain"], timeout=5)
    res = []
    if ok:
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
