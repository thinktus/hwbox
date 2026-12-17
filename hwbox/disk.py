"""hwbox 磁盘模块：块设备枚举、分区、SMART 健康、容量占用。"""

import json
import os
import re
import threading
import time

from . import priv as PRIV
from . import util as U
from .util import IS_LINUX, read, read_line, read_int, run, run_ok

# 不参与展示的虚拟设备
_SKIP_TYPE = {"loop", "ram", "zram", "dm", "md"}
_SKIP_NAME = re.compile(r"^(loop|ram|zram|sr)\d*$")


_LSBLK_LOCK = threading.Lock()
_LSBLK_CACHE = {"ts": 0.0, "tree": []}
_LSBLK_TTL = 2.0


def clear_lsblk_cache():
    with _LSBLK_LOCK:
        _LSBLK_CACHE.update(ts=0.0, tree=[])


def _lsblk_tree():
    """用 lsblk -J 拿完整设备树；失败返回 []（2 秒缓存）。

    磁盘页每秒拉 /api/disks，每块盘还会问分区 / 挂载点；不缓存的话
    每秒都会重新 fork 一串 lsblk。设备树两秒内不变，短缓存足够。
    """
    if not IS_LINUX or not U.have("lsblk"):
        return []
    now = time.time()
    with _LSBLK_LOCK:
        if _LSBLK_CACHE["tree"] is not None and now - _LSBLK_CACHE["ts"] < _LSBLK_TTL:
            return _LSBLK_CACHE["tree"]
    tree = []
    ok, out = run_ok(["lsblk", "-J", "-b", "-o",
                      "NAME,KNAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL,SERIAL,ROTA,TRAN,LABEL,REV,VENDOR"],
                     timeout=6)
    if ok and out.strip():
        try:
            data = json.loads(out)
            tree = data.get("blockdevices") or []
        except Exception:
            tree = []
    with _LSBLK_LOCK:
        _LSBLK_CACHE.update(ts=time.time(), tree=tree)
    return tree


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _clean(s):
    return str(s).strip() if s else ""


def _as_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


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
        if any(m == p or m.startswith(p + "/") for p in ("/home", "/data", "/var")):
            return m
    return mounts[0]


def writable_dir(disk_node):
    """在这块盘的文件系统里找一个当前用户可写的目录，用于测速。

    返回 (目录, 主挂载点)；找不到返回 (None, 主挂载点)。

    只认跟主挂载点同一个 st_dev 的目录：/tmp 常常是 tmpfs，
    随手往那儿写，测出来的是内存速度，不是这块盘的速度。
    """
    base = primary_mount(disk_node) or "/"
    try:
        target = os.stat(base).st_dev
    except OSError:
        target = None
    cands = [p["mount"] for p in partitions(disk_node) if p["mount"]]
    cands += [os.path.expanduser("~"), "/var/tmp", "/tmp"]
    for c in cands:
        try:
            if not c or not os.path.isdir(c) or not os.access(c, os.W_OK):
                continue
            if target is not None and os.stat(c).st_dev != target:
                continue
            return c, base
        except OSError:
            continue
    return None, base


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


def clear_smart_cache():
    """授权成功、用户点刷新时清掉，让下一次读取真的重跑 smartctl。"""
    _SMART_CACHE.clear()


def _smart_json_ok(rc, out):
    """smartctl -j 的输出能不能用。

    注意：设备打不开（普通用户没权限）时 smartctl 也会吐一份合法 JSON，
    只是 exit_status 里带了「打开失败」的位。必须按 exit_status 判断，
    否则会把一份错误报告当成正常数据。
    位含义：1 命令行错误 / 2 设备打不开 / 4 部分 SMART 命令失败 /
            8 健康检查未通过 / 16 预失效属性 / 32 寿命属性 / 64 自检记录
    1 和 2 是「没读到」，其余都还能用。
    """
    out = (out or "").strip()
    if not out.startswith("{"):
        return False
    try:
        j = json.loads(out)
    except Exception:
        return False
    st = (j.get("smartctl") or {}).get("exit_status")
    if st is None:
        return True
    try:
        return (int(st) & 3) == 0
    except (TypeError, ValueError):
        return True


def _smart_text_ok(rc, out):
    return "=== START OF INFORMATION SECTION ===" in (out or "")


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
         "reallocated": None, "pending": None, "wear": None, "wear_pct": None,
         "errors_log": None, "critical_warning": None, "media_errors": None,
         "source": "", "cache_ts": 0.0, "need_auth": False}

    if not IS_LINUX:
        d["error"] = "非 Linux 环境"
        return d
    if not smartctl_available():
        d["error"] = "未安装 smartmontools"
        return d

    # 普通用户读 SMART 会失败：priv.probe 会依次试直读、sudo -n、
    # 以及上次授权留下的缓存，都拿不到才提示授权。
    r = PRIV.probe(["smartctl", "-a", "-j", path], timeout=12,
                   cache="smart-%s.json" % node_name,
                   accept=_smart_json_ok)
    d["source"] = r["source"]
    d["cache_ts"] = r["ts"]
    if r["text"].strip().startswith("{"):
        try:
            return _parse_json(json.loads(r["text"]), d)
        except Exception:
            pass

    # 老版本 smartctl 没有 -j，退回文本输出
    r2 = PRIV.probe(["smartctl", "-a", path], timeout=12,
                    cache="smart-%s.txt" % node_name,
                    accept=_smart_text_ok)
    d["source"] = d["source"] or r2["source"]
    d["cache_ts"] = d["cache_ts"] or r2["ts"]
    if r2["text"].strip():
        return _parse_text(r2["text"], d)

    d["need_auth"] = bool(r["need_auth"] or r2["need_auth"])
    if d["need_auth"]:
        d["error"] = "需要授权"
        d["error_detail"] = r["error"] or r2["error"] or "权限不足"
    else:
        d["error"] = "读不到 SMART：%s" % (r["error"] or r2["error"] or "权限不足")
    return d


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
        # 不再把 ATA 的 Wear_Leveling_Count / Media_Wearout raw 当百分比：
        # 那是厂商编码值（可能是擦除次数甚至反向计数），只有 NVMe 的
        # percentage_used 才是标准 0-100 的寿命消耗。

    # NVMe 专有字段
    nv = j.get("nvme_smart_health_information_log") or {}
    if nv:
        if d["temp"] is None:
            d["temp"] = nv.get("temperature")
        if d["power_on_hours"] is None:
            d["power_on_hours"] = nv.get("power_on_hours")
        if d["power_cycles"] is None:
            d["power_cycles"] = nv.get("power_cycles")
        pct = _as_num(nv.get("percentage_used"))
        if pct is not None:
            d["wear"] = int(pct) if pct == int(pct) else pct
            d["wear_pct"] = d["wear"]
        me = nv.get("media_errors")
        if me is not None:
            d["media_errors"] = me
            d["errors_log"] = me
        cw = nv.get("critical_warning")
        if cw is not None:
            d["critical_warning"] = cw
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

    # NVMe 文本输出（老版本 smartctl 没有 -j 时的回退）
    m = re.search(r"Percentage Used:\s*(\d+)%", txt)
    if m:
        d["wear"] = int(m.group(1))
        d["wear_pct"] = d["wear"]
    m = re.search(r"Media and Data Integrity Errors:\s*([\d,]+)", txt)
    if m:
        d["media_errors"] = int(m.group(1).replace(",", ""))
        d["errors_log"] = d["media_errors"]
    m = re.search(r"Critical Warning:\s*0x([0-9a-fA-F]+)", txt)
    if m:
        d["critical_warning"] = int(m.group(1), 16)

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
        # ATA 的 Wear_Leveling / Media_Wearout raw 不是统一百分比，不拿来当寿命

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
    cw = _as_num(s.get("critical_warning"))
    if cw:
        bad.append("NVMe 严重警告标志 0x%x" % int(cw))
    me = _as_num(s.get("media_errors"))
    if me and me > 0:
        bad.append("NVMe 介质错误 %d 次" % int(me))
    if bad:
        return "bad", "；".join(bad)
    t = s.get("temp")
    if t is not None and t >= 60:
        return "warn", "温度偏高（%d°C）" % int(t)
    if t is not None and t >= 50:
        return "warn", "温度略高（%d°C）" % int(t)
    wear = _as_num(s.get("wear_pct"))
    if wear is not None and wear >= 80:
        return "warn", "寿命已消耗 %d%%" % int(wear)
    return "ok", "各项指标正常"
