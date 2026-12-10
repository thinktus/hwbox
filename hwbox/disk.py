"""hwbox 磁盘模块：块设备枚举、分区、SMART 健康、容量占用。"""

import json
import os
import re
import time

from . import util as U
from .util import IS_LINUX, read, read_line, read_int, run, run_ok

# 不参与展示的虚拟设备
_SKIP_TYPE = {"loop", "ram", "zram", "dm", "md"}
_SKIP_NAME = re.compile(r"^(loop|ram|zram|sr)\d*$")


def _lsblk_tree():
    """用 lsblk -J 拿完整设备树；失败返回 []。"""
    if not IS_LINUX or not U.have("lsblk"):
        return []
    ok, out = run_ok(["lsblk", "-J", "-b", "-o",
                      "NAME,KNAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL,SERIAL,ROTA,TRAN,LABEL,REV,VENDOR"],
                     timeout=6)
    if not ok or not out.strip():
        return []
    try:
        data = json.loads(out)
    except Exception:
        return []
    return data.get("blockdevices") or []


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _clean(s):
    return str(s).strip() if s else ""


def _is_disk(node):
    """是否算作一块物理磁盘。"""
    name = _clean(node.get("name"))
    typ = _clean(node.get("type"))
    if typ != "disk":
        return False
    if _SKIP_NAME.match(name):
        return False
    if name.startswith(("dm-", "md")):
        return False
    return True


def _media(node):
    """介质类型判断：NVMe / 固态 / 机械 / 虚拟盘。"""
    name = _clean(node.get("name"))
    tran = _clean(node.get("tran")).lower()
    rota = _num(node.get("rota"))
    if name.startswith("nvme"):
        return "NVMe 固态"
    if not name.startswith(("sd", "hd", "vd", "xvd")):
        return tran.upper() or "其他"
    if rota == 1:
        return "机械硬盘"
    if rota == 0:
        return "固态硬盘"
    return tran.upper() or "未知"


def _bus(node):
    name = _clean(node.get("name"))
    tran = _clean(node.get("tran")).lower()
    if tran:
        return {"sata": "SATA", "nvme": "PCIe/NVMe", "usb": "USB",
                "sas": "SAS", "scsi": "SCSI"}.get(tran, tran.upper())
    if name.startswith("nvme"):
        return "PCIe/NVMe"
    if name.startswith("vd"):
        return "虚拟块设备"
    return "—"


def dev_path(node_name):
    return "/dev/" + node_name


def list_disks():
    """返回物理磁盘列表。"""
    res = []
    for node in _lsblk_tree():
        if not _is_disk(node):
            continue
        name = _clean(node.get("name"))
        res.append({
            "node": name,
            "path": dev_path(name),
            "size": _num(node.get("size")),
            "model": _clean(node.get("model")) or _clean(node.get("vendor")) or "未知型号",
            "serial": _clean(node.get("serial")),
            "rev": _clean(node.get("rev")),
            "media": _media(node),
            "bus": _bus(node),
            "rota": _num(node.get("rota")),
        })
    res.sort(key=lambda d: d["node"])
    return res


def partitions(disk_node):
    """取某块盘的分区列表。"""
    for node in _lsblk_tree():
        if _clean(node.get("name")) != disk_node:
            continue
        out = []
        for ch in (node.get("children") or []):
            out.append({
                "name": _clean(ch.get("name")),
                "path": "/dev/" + _clean(ch.get("name")),
                "size": _num(ch.get("size")),
                "fstype": _clean(ch.get("fstype")) or "—",
                "label": _clean(ch.get("label")) or "",
                "mount": _clean(ch.get("mountpoint")) or "",
                "type": _clean(ch.get("type")),
            })
        return out
    return []


def primary_mount(disk_node):
    """这块盘上最像“根”的挂载点，用于测速与容量显示。"""
    parts = partitions(disk_node)
    mounts = [p["mount"] for p in parts if p["mount"]]
    if not mounts:
        return None
    if "/" in mounts:
        return "/"
    for m in mounts:
        if m.startswith("/home") or m.startswith("/data") or m.startswith("/var"):
            return m
    return mounts[0]


def usage(mount):
    """(总量, 已用, 可用, 百分比)"""
    if not mount:
        return None
    try:
        import shutil
        u = shutil.disk_usage(mount)
        pct = u.used * 100.0 / u.total if u.total else 0.0
        return {"total": u.total, "used": u.used, "free": u.free, "pct": pct}
    except OSError:
        return None


# ============================================================
#  SMART
# ============================================================
def smartctl_available():
    return U.have("smartctl")


# SMART 读取结果缓存：概览页和健康评估会各问一次，没必要重复调 smartctl
_SMART_CACHE = {}
SMART_TTL = 20.0


def smart(node_name, force_scan=False):
    """读取 SMART（带短周期缓存）。返回 dict；无 smartctl 或无权限时带 error 字段。"""
    now = time.time()
    hit = _SMART_CACHE.get(node_name)
    if hit and not force_scan and now - hit[0] < SMART_TTL:
        return dict(hit[1])
    d = _smart_read(node_name)
    _SMART_CACHE[node_name] = (now, d)
    return dict(d)


def _smart_read(node_name):
    path = dev_path(node_name)
    d = {"device": path, "node": node_name, "error": None,
         "health": None, "temp": None, "power_on_hours": None,
         "power_cycles": None, "attrs": [], "model": "", "serial": "",
         "firmware": "", "protocol": "", "capacity": None,
         "reallocated": None, "pending": None, "wear": None, "errors_log": None}

    if not IS_LINUX:
        d["error"] = "非 Linux 环境"
        return d
    if not smartctl_available():
        d["error"] = "未安装 smartmontools"
        return d

    # 优先 JSON 输出（smartctl >= 7.0）
    ok, out = run_ok(["smartctl", "-a", "-j", path], timeout=12)
    if ok or out.strip().startswith("{"):
        try:
            j = json.loads(out)
            return _parse_json(j, d)
        except Exception:
            pass

    # 退回文本输出
    ok, out = run_ok(["smartctl", "-a", path], timeout=12)
    if not out.strip():
        d["error"] = "无法读取（需要 root 权限）"
        return d
    return _parse_text(out, d)


def _parse_json(j, d):
    d["model"] = (j.get("model_name") or "").strip()
    d["serial"] = (j.get("serial_number") or "").strip()
    d["firmware"] = (j.get("firmware_version") or "").strip()
    d["protocol"] = (j.get("device", {}) or {}).get("protocol", "")
    cap = (j.get("user_capacity") or {}).get("bytes")
    if cap:
        d["capacity"] = cap

    st = (j.get("smart_status") or {})
    passed = st.get("passed")
    if passed is True:
        d["health"] = "PASSED"
    elif passed is False:
        d["health"] = "FAILED"

    # 温度：nvme 用 temperature，sata 可能在 temperature.current
    t = j.get("temperature") or {}
    if isinstance(t, dict):
        cur = t.get("current")
        if cur is None and t.get("drive_trip"):
            cur = None
        d["temp"] = cur
    elif isinstance(t, (int, float)):
        d["temp"] = t

    ph = (j.get("power_on_time") or {}).get("hours")
    if ph is not None:
        d["power_on_hours"] = ph
    pc = (j.get("power_cycle_count"))
    if pc is not None:
        d["power_cycles"] = pc

    # ATA 属性表
    attrs = ((j.get("ata_smart_attributes") or {}).get("table") or [])
    for a in attrs:
        name = a.get("name", "")
        raw = (a.get("raw") or {}).get("value")
        val = a.get("value")
        worst = a.get("worst")
        thresh = a.get("thresh")
        when_failed = a.get("when_failed") or ""
        d["attrs"].append({
            "id": a.get("id"), "name": name, "value": val, "worst": worst,
            "thresh": thresh, "raw": raw if raw is not None else (a.get("raw") or {}).get("string"),
            "failed": bool(when_failed.strip()),
        })
        low = name.lower()
        if "reallocated_sector" in low:
            d["reallocated"] = raw
        elif "current_pending" in low:
            d["pending"] = raw
        elif "wear_leveling" in low or "media_wearout" in low or "percentage_used" in low:
            d["wear"] = raw

    # NVMe 专有字段
    nv = j.get("nvme_smart_health_information_log") or {}
    if nv:
        if d["temp"] is None:
            d["temp"] = nv.get("temperature")
        if d["power_on_hours"] is None:
            d["power_on_hours"] = nv.get("power_on_hours")
        if d["power_cycles"] is None:
            d["power_cycles"] = nv.get("power_cycles")
        d["wear"] = nv.get("percentage_used", d["wear"])
        d["errors_log"] = nv.get("media_errors", d["errors_log"])
        for k, label in (("critical_warning", "严重警告"),
                         ("available_spare", "可用备用块"),
                         ("data_units_read", "读取单位"),
                         ("data_units_written", "写入单位"),
                         ("unsafe_shutdowns", "异常断电")):
            if nv.get(k) is not None:
                d["attrs"].append({"id": "", "name": label, "value": nv.get(k),
                                   "worst": "", "thresh": "", "raw": "", "failed": False})

    d["health"] = d["health"] or "未知"
    return d


def _parse_text(txt, d):
    m = re.search(r"Device Model:\s*(.+)", txt) or re.search(r"Model Number:\s*(.+)", txt)
    if m:
        d["model"] = m.group(1).strip()
    m = re.search(r"Serial Number:\s*(.+)", txt)
    if m:
        d["serial"] = m.group(1).strip()
    m = re.search(r"Firmware Version:\s*(.+)", txt)
    if m:
        d["firmware"] = m.group(1).strip()

    if re.search(r"SMART overall-health self-assessment test result:\s*PASSED", txt):
        d["health"] = "PASSED"
    elif re.search(r"SMART overall-health self-assessment test result:\s*FAILED", txt):
        d["health"] = "FAILED"
    elif re.search(r"SMART Health Status:\s*OK", txt):
        d["health"] = "PASSED"

    m = re.search(r"Temperature:\s*(\d+)", txt)
    if m:
        d["temp"] = int(m.group(1))

    m = re.search(r"Power_On_Hours\s+\S+\s+\S+\s+\S+\s+\S+\s+(\d+)", txt)
    if m:
        d["power_on_hours"] = int(m.group(1))

    m = re.search(r"Power_Cycle_Count\s+\S+\s+\S+\s+\S+\s+\S+\s+(\d+)", txt)
    if m:
        d["power_cycles"] = int(m.group(1))

    for line in txt.splitlines():
        m = re.match(r"^\s*(\d+)\s+(\S+)\s+(0x[0-9a-fA-F]+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s*(.*)$", line)
        if not m:
            continue
        raw = m.group(10).strip()
        try:
            raw_num = int(raw.split()[0]) if raw else None
        except (ValueError, IndexError):
            raw_num = None
        item = {"id": int(m.group(1)), "name": m.group(2), "value": int(m.group(4)),
                "worst": int(m.group(5)), "thresh": int(m.group(6)),
                "raw": raw_num if raw_num is not None else raw,
                "failed": "FAILING_NOW" in m.group(7)}
        d["attrs"].append(item)
        low = item["name"].lower()
        if "reallocated_sector" in low:
            d["reallocated"] = item["raw"]
        elif "current_pending" in low:
            d["pending"] = item["raw"]
        elif "wear_leveling" in low or "media_wearout" in low:
            d["wear"] = item["raw"]

    if not d["health"]:
        d["health"] = "未知"
    return d


def smart_verdict(s):
    """根据 SMART 给出简明结论：(等级, 文案)
    等级：ok / warn / bad / unknown
    """
    if s.get("error"):
        return "unknown", s["error"]
    if s.get("health") == "FAILED":
        return "bad", "SMART 自检未通过，盘体存在故障"
    bad = []
    if s.get("reallocated") not in (None, 0):
        bad.append("已重映射 %s 个扇区" % s["reallocated"])
    if s.get("pending") not in (None, 0):
        bad.append("待重映射 %s 个扇区" % s["pending"])
    if bad:
        return "bad", "；".join(bad)
    t = s.get("temp")
    if t is not None and t >= 60:
        return "warn", "温度偏高（%d°C）" % int(t)
    if t is not None and t >= 50:
        return "warn", "温度略高（%d°C）" % int(t)
    wear = s.get("wear")
    if isinstance(wear, (int, float)) and wear >= 80:
        return "warn", "寿命已消耗 %d%%" % int(wear)
    return "ok", "各项指标正常"
