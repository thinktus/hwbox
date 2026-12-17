"""hwbox 演示数据：在没有 Linux 硬件接口的机器上预览界面。

用法：hwbox --demo，或环境变量 HWBOX_DEMO=1
"""

import os

from . import collect as COL
from . import disk as DK


def _patch(mod, name, fn):
    setattr(mod, name, fn)


def enable():
    """把 collect / disk 的采集函数替换为演示数据。"""
    # ── 系统 ──
    _patch(COL, "os_pretty", lambda: "Ubuntu 22.04.4 LTS")
    _patch(COL, "os_id", lambda: "ubuntu")
    _patch(COL, "kernel", lambda: "5.15.0-107-generic")
    _patch(COL, "arch", lambda: "x86_64 (64 位)")
    _patch(COL, "hostname", lambda: "node-prod-01")
    _patch(COL, "uptime", lambda: 17 * 86400 + 6 * 3600 + 42 * 60)
    _patch(COL, "loadavg", lambda: {"1": "2.14", "5": "1.87", "15": "1.63",
                                    "running": "3/1248"})
    _patch(COL, "virtualization", lambda: (False, ""))
    _patch(COL, "board_info", lambda: {
        "vendor": "Dell Inc.", "product": "PowerEdge R750",
        "board_vendor": "Dell Inc.", "board": "0P3R7V",
        "bios_vendor": "Dell Inc.", "bios": "2.9.3", "bios_date": "06/12/2024",
    })
    _patch(COL, "boot_time", lambda: 1764650000)

    # ── 处理器 ──
    _patch(COL, "cpu_info", lambda: {
        "model": "Intel(R) Xeon(R) Silver 4314 CPU @ 2.40GHz",
        "vendor": "GenuineIntel", "cores": 32, "threads": 64, "mhz": 2400.0,
        "sockets": 2, "cores_per_socket": 16, "threads_per_socket": 32,
        "packages": [
            {"id": "0", "model": "Intel(R) Xeon(R) Silver 4314 CPU @ 2.40GHz",
             "cores": 16, "threads": 32, "mhz": 2400.0, "cache": "24576 KB"},
            {"id": "1", "model": "Intel(R) Xeon(R) Silver 4314 CPU @ 2.40GHz",
             "cores": 16, "threads": 32, "mhz": 2400.0, "cache": "24576 KB"},
        ],
        "cache": "24576 KB", "arch": "x86_64",
        "flags": ["fpu", "vme", "de", "pse", "tsc", "msr", "pae", "mce", "cx8",
                  "apic", "sep", "mtrr", "pge", "mca", "cmov", "pat", "pse36",
                  "clflush", "mmx", "fxsr", "sse", "sse2", "ss", "ht", "syscall",
                  "nx", "pdpe1gb", "rdtscp", "lm", "sse3", "pclmulqdq", "ssse3",
                  "fma", "cx16", "pcid", "sse4_1", "sse4_2", "x2apic", "movbe",
                  "popcnt", "tsc_deadline_timer", "aes", "xsave", "avx", "f16c",
                  "rdrand", "hypervisor", "avx2", "smep", "bmi1", "bmi2",
                  "avx512f", "avx512dq", "avx512cd", "avx512bw", "avx512vl",
                  "avx512_vnni", "sha_ni", "vaes", "vpclmulqdq"],
    })
    _patch(COL, "cpu_freq_now", lambda: 2.79e9)
    _patch(COL, "cpu_freq_max", lambda: 3.40e9)
    _patch(COL, "cpu_caches", lambda: [(1, "Data", "48K"), (1, "Instruction", "32K"),
                                       (2, "Unified", "1280K"), (3, "Unified", "24576K")])
    _patch(COL, "cpu_usage", lambda: 23.6)
    _demo_cores = [12.4, 8.1, 31.2, 4.5, 18.9, 22.7, 6.3, 41.8,
                   15.2, 9.7, 27.4, 3.8, 11.6, 34.1, 7.9, 19.3,
                   13.7, 5.2, 28.6, 8.8, 16.4, 24.9, 10.1, 37.5,
                   14.8, 7.4, 21.3, 6.1, 18.2, 30.7, 9.3, 25.6] * 2
    _patch(COL, "per_core_usage", lambda: _demo_cores)
    _patch(COL, "cpu_temp", lambda: 52.0)
    _patch(COL, "cpu_temp_each", lambda: [
        {"label": "Package id 0", "value": 52.0},
        {"label": "Core 0", "value": 49.0},
        {"label": "Core 4", "value": 51.0},
        {"label": "Core 8", "value": 54.0},
        {"label": "Core 12", "value": 50.0},
        {"label": "Package id 1", "value": 53.0},
    ])
    _patch(COL, "core_threads", lambda: [
        {"core": core, "pkg": pkg,
         "threads": [pkg * 32 + core, pkg * 32 + core + 16]}
        for pkg in range(2) for core in range(16)
    ])

    # ── 内存 ──
    _patch(COL, "mem_info", lambda: {
        "total": 128 * 1024 ** 3, "free": 41 * 1024 ** 3,
        "available": 88 * 1024 ** 3, "used": 40 * 1024 ** 3,
        "buffers": 1.2 * 1024 ** 3, "cached": 46.8 * 1024 ** 3,
        "swap_total": 8 * 1024 ** 3, "swap_used": 0.4 * 1024 ** 3,
    })
    _demo_mods = [
        {"Locator": "A1", "Size": "32 GB", "Type": "DDR4",
         "Speed": "3200 MT/s", "Manufacturer": "Samsung",
         "Part Number": "M393A4K40EB3-CWE", "Rank": "2 Rank"},
        {"Locator": "A2", "Size": "32 GB", "Type": "DDR4",
         "Speed": "3200 MT/s", "Manufacturer": "Samsung",
         "Part Number": "M393A4K40EB3-CWE", "Rank": "2 Rank"},
        {"Locator": "B1", "Size": "32 GB", "Type": "DDR4",
         "Speed": "3200 MT/s", "Manufacturer": "Samsung",
         "Part Number": "M393A4K40EB3-CWE", "Rank": "2 Rank"},
        {"Locator": "B2", "Size": "32 GB", "Type": "DDR4",
         "Speed": "3200 MT/s", "Manufacturer": "Samsung",
         "Part Number": "M393A4K40EB3-CWE", "Rank": "2 Rank"},
    ]
    _patch(COL, "mem_modules", lambda: _demo_mods)
    _patch(COL, "mem_slots", lambda: [dict(x, populated=True) for x in _demo_mods])
    _patch(COL, "mem_status", lambda: {"source": "live", "ts": 0.0,
                                       "need_auth": False, "error": ""})
    _patch(COL, "mem_temp_each", lambda: [
        {"label": "DIMM A1", "value": 38.5},
        {"label": "DIMM B1", "value": 39.2},
    ])

    # ── 网络 ──
    _patch(COL, "net_ifaces", lambda: [
        {"name": "eno1", "state": "up", "mac": "3c:fd:fe:9a:21:07", "speed": 10000,
         "driver": "ixgbe", "rx": 842 * 1024 ** 3, "tx": 316 * 1024 ** 3},
        {"name": "eno2", "state": "down", "mac": "3c:fd:fe:9a:21:08", "speed": None,
         "driver": "ixgbe", "rx": 0, "tx": 0},
        {"name": "docker0", "state": "up", "mac": "02:42:8f:11:33:aa", "speed": None,
         "driver": "", "rx": 12 * 1024 ** 2, "tx": 8 * 1024 ** 2},
    ])
    _patch(COL, "net_addrs", lambda: {
        "eno1": {"ipv4": ["192.168.10.21"], "ipv6": ["fe80::3efd:feff:fe9a:2107"]},
        "docker0": {"ipv4": ["172.17.0.1"], "ipv6": []},
    })

    # ── 显卡 ──
    _patch(COL, "gpu_list", lambda: [
        {"slot": "3b:00.0", "name": "NVIDIA Corporation GA102GL [RTX A5000]",
         "pci_id": "10de:2231"},
        {"slot": "5e:00.0", "name": "Matrox Electronics Systems Ltd. Integrated Matrox G200eW3 Graphics",
         "pci_id": "102b:0536"},
    ])
    _patch(COL, "gpu_nvidia", lambda: [{
        "index": "0", "name": "NVIDIA RTX A5000", "mem": "24576",
        "driver": "550.90.07", "temp": "38", "util": "0", "pci": "3b:00.0"}])
    _patch(COL, "gpu_driver", lambda: COL.gpu_nvidia()[0])
    _patch(COL, "gpu_temp_each", lambda: [
        {"name": "NVIDIA RTX A5000", "value": 38.0, "source": "nvidia-smi"},
    ])

    # ── 传感器 ──
    _patch(COL, "hwmon_list", lambda: [
        {"chip": "coretemp", "label": "Package id 0", "value": 52.0, "unit": "°C", "kind": "temp"},
        {"chip": "coretemp", "label": "Core 0", "value": 49.0, "unit": "°C", "kind": "temp"},
        {"chip": "coretemp", "label": "Core 8", "value": 54.0, "unit": "°C", "kind": "temp"},
        {"chip": "coretemp", "label": "Core 16", "value": 51.0, "unit": "°C", "kind": "temp"},
        {"chip": "nvme", "label": "Composite", "value": 41.5, "unit": "°C", "kind": "temp"},
        {"chip": "nvme", "label": "Sensor 1", "value": 44.0, "unit": "°C", "kind": "temp"},
        {"chip": "dell_smm", "label": "Fan1", "value": 4800, "unit": "RPM", "kind": "fan"},
        {"chip": "dell_smm", "label": "Fan2", "value": 4600, "unit": "RPM", "kind": "fan"},
        {"chip": "dell_smm", "label": "Fan3", "value": 4900, "unit": "RPM", "kind": "fan"},
        {"chip": "dell_smm", "label": "in0", "value": 1.82, "unit": "V", "kind": "in"},
        {"chip": "dell_smm", "label": "in1", "value": 12.06, "unit": "V", "kind": "in"},
        {"chip": "dell_smm", "label": "power1", "value": 96.4, "unit": "W", "kind": "power"},
    ])

    # ── 服务与进程 ──
    _patch(COL, "failed_units", lambda: [])
    _patch(COL, "top_procs", lambda n=8: [
        {"pid": "2104", "cpu": "42.3", "mem": "8.2", "name": "java"},
        {"pid": "1176", "cpu": "18.7", "mem": "1.4", "name": "nginx"},
        {"pid": "8842", "cpu": "12.1", "mem": "22.6", "name": "mysqld"},
        {"pid": "3011", "cpu": "6.4", "mem": "3.8", "name": "dockerd"},
        {"pid": "5590", "cpu": "4.2", "mem": "0.9", "name": "redis-server"},
        {"pid": "772", "cpu": "2.8", "mem": "0.6", "name": "systemd-journald"},
        {"pid": "4413", "cpu": "1.9", "mem": "1.1", "name": "sshd"},
        {"pid": "9902", "cpu": "0.7", "mem": "0.3", "name": "cron"},
    ])
    _patch(COL, "logged_users", lambda: [
        "root     pts/0        2026-12-09 09:14 (192.168.10.8)",
    ])

    # ── 磁盘 ──
    _patch(DK, "smartctl_available", lambda: True)
    _patch(DK, "list_disks", lambda: [
        {"node": "nvme0n1", "path": "/dev/nvme0n1", "size": 960 * 1000 ** 3,
         "model": "Samsung PM9A3 960GB", "serial": "S6B2NX0T512345",
         "rev": "GDC5902Q", "media": "NVMe 固态", "bus": "PCIe/NVMe", "rota": 0},
        {"node": "sda", "path": "/dev/sda", "size": 4 * 1000 ** 4,
         "model": "ST4000NM000A-2HZ100", "serial": "ZGY1ABCD",
         "rev": "SN02", "media": "机械硬盘", "bus": "SATA", "rota": 1},
        {"node": "sdb", "path": "/dev/sdb", "size": 4 * 1000 ** 4,
         "model": "ST4000NM000A-2HZ100", "serial": "ZGY1EFGH",
         "rev": "SN02", "media": "机械硬盘", "bus": "SATA", "rota": 1},
    ])

    _parts = {
        "nvme0n1": [
            {"name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "size": 1073741824,
             "fstype": "vfat", "label": "", "mount": "/boot/efi", "type": "part"},
            {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "size": 2147483648,
             "fstype": "ext4", "label": "", "mount": "/boot", "type": "part"},
            {"name": "nvme0n1p3", "path": "/dev/nvme0n1p3", "size": 956_000_000_000,
             "fstype": "ext4", "label": "root", "mount": "/", "type": "part"},
        ],
        "sda": [
            {"name": "sda1", "path": "/dev/sda1", "size": 4 * 1000 ** 4,
             "fstype": "xfs", "label": "data1", "mount": "/data1", "type": "part"},
        ],
        "sdb": [
            {"name": "sdb1", "path": "/dev/sdb1", "size": 4 * 1000 ** 4,
             "fstype": "xfs", "label": "data2", "mount": "/data2", "type": "part"},
        ],
    }
    _patch(DK, "partitions", lambda node: _parts.get(node, []))

    _mounts = {"nvme0n1": "/", "sda": "/data1", "sdb": "/data2"}
    _patch(DK, "primary_mount", lambda node: _mounts.get(node))

    _usage = {
        "/": {"total": 956 * 1000 ** 3, "used": 412 * 1000 ** 3,
              "free": 544 * 1000 ** 3, "pct": 43.1},
        "/data1": {"total": 4 * 1000 ** 4, "used": 3.1 * 1000 ** 4,
                   "free": 0.9 * 1000 ** 4, "pct": 77.5},
        "/data2": {"total": 4 * 1000 ** 4, "used": 1.2 * 1000 ** 4,
                   "free": 2.8 * 1000 ** 4, "pct": 30.0},
    }
    _patch(DK, "usage", lambda m: _usage.get(m))

    _patch(DK, "smart", lambda node, force_scan=False: _smart_for(node))
    _patch(DK, "smart_verdict", _demo_verdict)

    # ── 外部工具：假装是台已经在用的 Ubuntu 服务器 ──
    from . import tools as TL

    def _demo_found(tool):
        if tool["bin"] in _DEMO_HAVE:
            return "/usr/bin/" + tool["bin"]
        return ""

    # 演示环境默认当 Ubuntu 用；HWBOX_PM 可以改（想看看别的发行版会给什么命令）
    _pm = (os.environ.get("HWBOX_PM", "") or "apt").strip()
    _patch(TL, "pkg_manager", lambda: _pm)
    _patch(TL, "_found", _demo_found)


# 演示环境里「已经装好」的那批工具
_DEMO_HAVE = {"nvtop", "fio", "iperf3", "ethtool", "sar", "mpstat",
              "pidstat", "perf", "stress-ng"}


def _smart_for(node):
    base = {"device": "/dev/" + node, "node": node, "error": None,
            "model": "", "serial": "", "firmware": "", "protocol": "",
            "capacity": None, "attrs": [], "reallocated": 0, "pending": 0,
            "wear": None, "wear_pct": None, "errors_log": 0,
            "critical_warning": 0, "media_errors": 0}
    if node == "nvme0n1":
        base.update({
            "health": "PASSED", "temp": 41, "power_on_hours": 12408,
            "power_cycles": 96, "model": "Samsung PM9A3 960GB",
            "serial": "S6B2NX0T512345", "firmware": "GDC5902Q",
            "protocol": "NVMe", "capacity": 960 * 1000 ** 3,
            "wear": 4, "wear_pct": 4, "errors_log": 0,
            "critical_warning": 0, "media_errors": 0,
            "attrs": [
                {"id": "", "name": "严重警告", "value": 0, "worst": "", "thresh": "", "raw": "", "failed": False},
                {"id": "", "name": "可用备用块", "value": 100, "worst": "", "thresh": "", "raw": "%", "failed": False},
                {"id": "", "name": "已用寿命", "value": 4, "worst": "", "thresh": "", "raw": "%", "failed": False},
                {"id": "", "name": "异常断电", "value": 12, "worst": "", "thresh": "", "raw": "次", "failed": False},
                {"id": "", "name": "介质错误", "value": 0, "worst": "", "thresh": "", "raw": "次", "failed": False},
            ],
        })
    else:
        base.update({
            "health": "PASSED", "temp": 36, "power_on_hours": 26184,
            "power_cycles": 47, "model": "ST4000NM000A-2HZ100",
            "serial": "ZGY1ABCD" if node == "sda" else "ZGY1EFGH",
            "firmware": "SN02", "protocol": "ATA", "capacity": 4 * 1000 ** 4,
            "reallocated": 0, "pending": 0,
            "attrs": [
                {"id": 1, "name": "Raw_Read_Error_Rate", "value": 82, "worst": 64, "thresh": 44, "raw": 152330416, "failed": False},
                {"id": 3, "name": "Spin_Up_Time", "value": 88, "worst": 86, "thresh": 0, "raw": 0, "failed": False},
                {"id": 5, "name": "Reallocated_Sector_Ct", "value": 100, "worst": 100, "thresh": 10, "raw": 0, "failed": False},
                {"id": 7, "name": "Seek_Error_Rate", "value": 84, "worst": 60, "thresh": 45, "raw": 412033816, "failed": False},
                {"id": 9, "name": "Power_On_Hours", "value": 70, "worst": 70, "thresh": 0, "raw": 26184, "failed": False},
                {"id": 187, "name": "Reported_Uncorrect", "value": 100, "worst": 100, "thresh": 0, "raw": 0, "failed": False},
                {"id": 190, "name": "Airflow_Temperature_Cel", "value": 64, "worst": 55, "thresh": 40, "raw": 36, "failed": False},
                {"id": 194, "name": "Temperature_Celsius", "value": 36, "worst": 45, "thresh": 0, "raw": 36, "failed": False},
                {"id": 197, "name": "Current_Pending_Sector", "value": 100, "worst": 100, "thresh": 0, "raw": 0, "failed": False},
                {"id": 198, "name": "Offline_Uncorrectable", "value": 100, "worst": 100, "thresh": 0, "raw": 0, "failed": False},
            ],
        })
    return base


def _demo_verdict(s):
    if s.get("error"):
        return "unknown", s["error"]
    if s.get("health") == "FAILED":
        return "bad", "SMART 自检未通过"
    if s.get("critical_warning"):
        return "bad", "NVMe 严重警告标志 0x%x" % int(s["critical_warning"])
    if s.get("media_errors"):
        return "bad", "NVMe 介质错误 %d 次" % int(s["media_errors"])
    t = s.get("temp")
    if t is not None and t >= 60:
        return "warn", "温度偏高（%d°C）" % int(t)
    if t is not None and t >= 50:
        return "warn", "温度略高（%d°C）" % int(t)
    wear = s.get("wear_pct")
    if wear is not None and wear >= 80:
        return "warn", "寿命已消耗 %d%%" % int(wear)
    return "ok", "各项指标正常"
