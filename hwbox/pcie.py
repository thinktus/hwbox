"""PCIe 拓扑与链路状态（纯 sysfs，lspci 仅用于补设备名）。

读取 /sys/bus/pci/devices 下每个设备的：
  - BDF 地址、父桥（从 sysfs 真实路径推导）、类别、驱动、NUMA 节点
  - current_link_speed / current_link_width 与 max_* 的对比（降速/降宽检测）
  - AER 可纠正错误里的 Replay Timer Timeout 计数（PCIe 重传计数）
没有 lspci / 某些虚拟设备缺链路属性时如实留空，不编造数据。
"""

import os
import re
import subprocess
import threading
import time

PCI_DIR = "/sys/bus/pci/devices"
NET_DIR = "/sys/class/net"
_BDF_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")
_SHORT_RE = re.compile(r"^[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")
_GEN_BY_GTS = {2.5: 1, 5.0: 2, 8.0: 3, 16.0: 4, 32.0: 5, 64.0: 6}

_CACHE = {"ts": 0.0, "data": None}
_LOCK = threading.Lock()
_TTL = 5.0

_CAT_NAMES = {
    "gpu": "显卡", "net": "网卡", "nvme": "NVMe", "storage": "存储",
    "bridge": "桥", "usb": "USB", "other": "其他",
}


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _speed_info(raw):
    raw = (raw or "").strip()
    if not raw or raw.lower() in ("unknown", "n/a"):
        return {"text": raw or "", "gts": None, "gen": None}
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*GT/s", raw, re.I)
    if not m:
        return {"text": raw, "gts": None, "gen": None}
    try:
        gts = float(m.group(1))
    except ValueError:
        return {"text": raw, "gts": None, "gen": None}
    gen = _GEN_BY_GTS.get(round(gts, 1))
    if gen is None:
        gen = _GEN_BY_GTS.get(gts)
    return {"text": raw, "gts": gts, "gen": gen}


def _width(raw):
    m = re.search(r"(\d+)", raw or "")
    if not m:
        return None
    try:
        n = int(m.group(1))
        return n if n > 0 else None
    except ValueError:
        return None


def _category(cls_hex):
    try:
        v = int(cls_hex, 16)
    except (TypeError, ValueError):
        return "other"
    base = (v >> 16) & 0xff
    sub = (v >> 8) & 0xff
    prog = v & 0xff
    if base == 0x03:
        return "gpu"
    if base == 0x02:
        return "net"
    if base == 0x01 and sub == 0x08 and prog == 0x02:
        return "nvme"
    if base == 0x01:
        return "storage"
    if base == 0x06:
        return "bridge"
    if base == 0x0c and sub == 0x03:
        return "usb"
    return "other"


def _aer_replay(devdir):
    """从 sysfs AER 统计里取 Replay Timer Timeout 计数（读不到返回 None）。"""
    for fn in ("aer_dev_correctable", "aer_dev_correctable_total"):
        txt = _read(os.path.join(devdir, fn))
        if not txt:
            continue
        for line in txt.splitlines():
            parts = line.split()
            if len(parts) >= 2 and "replay" in parts[0].lower():
                try:
                    return int(parts[-1])
                except ValueError:
                    continue
    return None


def _lspci_names():
    """lspci -Dnn → {bdf: 可读名称}；没有 lspci 返回空表。"""
    out = {}
    try:
        r = subprocess.run(["lspci", "-Dnn"], capture_output=True, text=True,
                           timeout=4, errors="replace")
    except Exception:
        return out
    if r.returncode != 0:
        return out
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        bdf, rest = parts[0].lower(), parts[1]
        if ":" in rest:
            # "VGA compatible controller [0300]: NVIDIA ..." → 取冒号后的型号
            rest = rest.split(":", 1)[1].strip() or rest
        out[bdf] = rest
    return out


def _parent_from_realpath(devdir):
    real = os.path.realpath(devdir)
    comps = [c for c in real.replace("\\", "/").split("/") if _BDF_RE.match(c)]
    if len(comps) >= 2:
        return comps[-2].lower()
    return ""


def _build():
    base = os.environ.get("HWBOX_SYS_PCI", PCI_DIR)
    names = _lspci_names()
    devices = []
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        entries = []
    for bdf in entries:
        if not _BDF_RE.match(bdf):
            continue
        d = os.path.join(base, bdf)
        cls_hex = _read(os.path.join(d, "class"))
        cat = _category(cls_hex)
        cur_sp = _speed_info(_read(os.path.join(d, "current_link_speed")))
        max_sp = _speed_info(_read(os.path.join(d, "max_link_speed")))
        cur_w = _width(_read(os.path.join(d, "current_link_width")))
        max_w = _width(_read(os.path.join(d, "max_link_width")))
        vendor = _read(os.path.join(d, "vendor"))
        device = _read(os.path.join(d, "device"))
        drv_link = os.path.join(d, "driver")
        driver = os.path.basename(os.path.realpath(drv_link)) if os.path.exists(drv_link) else ""
        speed_reduced = False
        speed_note = ""
        if cur_sp["gts"] and max_sp["gts"] and cur_sp["gts"] + 1e-6 < max_sp["gts"]:
            # 链路速率会被 PCIe 省电机制动态降到 Gen1/Gen2，不能据此断定故障；
            # 真正的降级看协商宽度（宽度缩水通常意味着金手指/转接卡/槽位问题）。
            speed_reduced = True
            speed_note = "当前速率 %s 低于上限 %s（空闲省电也会降速）" % (
                cur_sp["text"], max_sp["text"])
        degraded = False
        reasons = []
        if cur_w and max_w and cur_w < max_w:
            degraded = True
            reasons.append("宽度 x%d < 上限 x%d" % (cur_w, max_w))
        dev = {
            "bdf": bdf.lower(),
            "short": bdf.lower().split(":", 1)[1] if ":" in bdf else bdf.lower(),
            "parent": _parent_from_realpath(d),
            "class": cls_hex,
            "category": cat,
            "category_name": _CAT_NAMES.get(cat, cat),
            "name": names.get(bdf.lower()) or ("%s %s" % (vendor, device)).strip(),
            "vendor": vendor,
            "device": device,
            "driver": driver,
            "numa": _read(os.path.join(d, "numa_node")),
            "link_gen": cur_sp["gen"],
            "link_gts": cur_sp["gts"],
            "link_speed": cur_sp["text"],
            "link_width": cur_w,
            "max_gen": max_sp["gen"],
            "max_gts": max_sp["gts"],
            "max_speed": max_sp["text"],
            "max_width": max_w,
            "has_link": bool(cur_sp["text"] or cur_w),
            "speed_reduced": speed_reduced,
            "speed_note": speed_note,
            "degraded": degraded,
            "degraded_reason": "；".join(reasons),
            "replay_timeout": _aer_replay(d),
            "depth": 0,
        }
        devices.append(dev)
    by_bdf = {d["bdf"]: d for d in devices}
    children = {}
    roots = []
    for d in devices:
        p = d.get("parent") or ""
        if p and p in by_bdf and p != d["bdf"]:
            children.setdefault(p, []).append(d)
        else:
            roots.append(d)

    def _sortkey(d):
        # 桥排同层前面，其余按 BDF 排序，拓扑更接近 lspci -t
        return (0 if d["category"] == "bridge" else 1, d["bdf"])

    ordered = []
    stack = [("enter", x, 0) for x in sorted(roots, key=_sortkey, reverse=True)]
    while stack:
        kind, node, depth = stack.pop()
        if kind == "exit":
            continue
        node = dict(node)
        node["depth"] = min(depth, 12)
        ordered.append(node)
        for ch in sorted(children.get(node["bdf"], []), key=_sortkey, reverse=True):
            stack.append(("enter", ch, depth + 1))

    degraded = [d for d in ordered if d["degraded"]]
    gpus = [d for d in ordered if d["category"] == "gpu"]
    nics = [d for d in ordered if d["category"] == "net"]
    with_link = [d for d in ordered if d["has_link"]]
    summary = {
        "total": len(ordered),
        "with_link": len(with_link),
        "degraded": len(degraded),
        "gpus": len(gpus),
        "nics": len(nics),
        "speed_reduced": sum(1 for d in ordered if d.get("speed_reduced")),
        "degraded_list": [{
            "bdf": d["bdf"], "name": d["name"], "category": d["category"],
            "reason": d["degraded_reason"],
            "current": "%s / x%s" % (d["link_speed"] or "—", d["link_width"] or "—"),
            "max": "%s / x%s" % (d["max_speed"] or "—", d["max_width"] or "—"),
        } for d in degraded],
    }
    return {"devices": ordered, "summary": summary,
            "gpus": gpus, "nics": nics, "ts": time.time()}


def topology(force=False):
    now = time.time()
    with _LOCK:
        if not force and _CACHE["data"] is not None and now - _CACHE["ts"] < _TTL:
            return _CACHE["data"]
    data = _build()
    with _LOCK:
        _CACHE["ts"] = time.time()
        _CACHE["data"] = data
    return data


def clear_cache():
    with _LOCK:
        _CACHE["ts"] = 0.0
        _CACHE["data"] = None


def normalize_bdf(s):
    """'01:00.0' / '00000000:01:00.0' → '0000:01:00.0'（用于和 sysfs 对齐）。"""
    s = str(s or "").strip().lower()
    if _BDF_RE.match(s):
        return s
    # nvidia-smi 的 pci.bus_id 形如 00000000:01:00.0
    parts = s.split(":")
    if len(parts) >= 3:
        dom = parts[-3].zfill(4)[-4:]
        tail = "%s:%s" % (parts[-2], parts[-1])
        cand = dom + ":" + tail
        if _BDF_RE.match(cand):
            return cand
    if len(parts) == 2:
        cand = "0000:" + s
        if _BDF_RE.match(cand):
            return cand
    return s


def find(bdf, topo=None):
    bdf = normalize_bdf(bdf)
    topo = topo or topology()
    for d in topo.get("devices") or []:
        if d["bdf"] == bdf:
            return d
    return None


def iface_pci_map():
    """{网卡名: 0000:bb:dd.f}（读 /sys/class/net/<if>/device 的真实路径）。"""
    base = os.environ.get("HWBOX_SYS_NET", NET_DIR)
    out = {}
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        link = os.path.join(base, name, "device")
        if not os.path.exists(link):
            continue
        real = os.path.realpath(link)
        bdf = os.path.basename(real).lower()
        if _BDF_RE.match(bdf):
            out[name] = bdf
    return out
