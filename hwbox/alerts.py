"""异常告警：可配置阈值、后台轮询、持久化历史、Webhook 通知。

规则覆盖：CPU/主板/内存/硬盘/GPU 温度、内存占用、磁盘空间、SMART 健康、
PCIe 链路降级、DCGM 的 PCIe Replay 计数。告警状态与历史写在 state 目录，
只有真正变化时才落盘 / 发通知；GET 查询不写文件。

后台线程只在 `hwbox --gui` / `--serve` 服务进程里启动（见 server.serve）。
"""

import json
import os
import threading
import time
import traceback
import urllib.parse
import urllib.request

from . import collect as COL
from . import dcgm as DCGM
from . import disk as DK
from . import pcie as PCIE
from . import state as ST
from . import util as U

DEFAULTS = {
    "enabled": True,
    "interval": 30,
    "temp_warn": 70.0,
    "temp_bad": 85.0,
    "gpu_temp_warn": 80.0,
    "gpu_temp_bad": 90.0,
    "disk_temp_warn": 55.0,
    "disk_temp_bad": 65.0,
    "mem_warn": 85.0,
    "mem_bad": 95.0,
    "disk_usage_warn": 85.0,
    "pcie_degraded": True,
    "pcie_replay_warn": 1000,
    "notify_acceptance": True,
    "notify_recovery": False,
    "webhook": "",
}

_BOOL_KEYS = ("enabled", "pcie_degraded", "notify_acceptance", "notify_recovery")
_RANGES = {
    "interval": (5, 3600),
    "temp_warn": (20, 120), "temp_bad": (20, 120),
    "gpu_temp_warn": (20, 130), "gpu_temp_bad": (20, 130),
    "disk_temp_warn": (20, 100), "disk_temp_bad": (20, 100),
    "mem_warn": (10, 100), "mem_bad": (10, 100),
    "disk_usage_warn": (10, 100),
    "pcie_replay_warn": (0, 100000000),
}
_INT_KEYS = ("interval", "pcie_replay_warn")

_SEV = {"warn": 1, "bad": 2}
_HISTORY_MAX = 2 * 1024 * 1024   # alerts.jsonl 约 2 MB 轮转一份 .1，与 audit.jsonl 一致
_LOCK = threading.RLock()
_THREAD = None
_STOP = threading.Event()
_LAST = {"ts": 0.0, "active": []}


# ============================================================
#  配置
# ============================================================
def _cfg_path():
    d = ST.config_dir(create=False)
    return os.path.join(d, "alerts.json") if d else ""


def _sanitize(cfg, strict=False):
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if k in cfg:
            out[k] = cfg[k]
    for k in _BOOL_KEYS:
        v = out[k]
        if isinstance(v, str):
            v = v.strip().lower() in ("1", "true", "yes", "on")
        if not isinstance(v, bool):
            if strict:
                raise ValueError("%s 必须是布尔值" % k)
            v = DEFAULTS[k]
        out[k] = v
    for k in _RANGES:
        lo, hi = _RANGES[k]
        v = out[k]
        if isinstance(v, bool):
            if strict:
                raise ValueError("%s 必须是数字" % k)
            v = DEFAULTS[k]
        try:
            if isinstance(v, str) and v.strip() == "":
                raise ValueError
            num = int(v) if k in _INT_KEYS else float(v)
        except (TypeError, ValueError):
            if strict:
                raise ValueError("%s 必须是数字" % k)
            num = DEFAULTS[k]
        if num < lo or num > hi:
            if strict:
                raise ValueError("%s 超出范围（%s~%s）" % (k, lo, hi))
            num = min(max(num, lo), hi)
        out[k] = num
    for wk, bk in (("temp_warn", "temp_bad"), ("gpu_temp_warn", "gpu_temp_bad"),
                   ("disk_temp_warn", "disk_temp_bad"), ("mem_warn", "mem_bad")):
        if out[wk] > out[bk]:
            if strict:
                raise ValueError("%s 不能大于 %s" % (wk, bk))
            out[wk] = out[bk]
    url = str(out.get("webhook") or "").strip()
    if url:
        try:
            u = urllib.parse.urlparse(url)
        except Exception:
            u = None
        if not u or u.scheme not in ("http", "https") or not u.netloc:
            if strict:
                raise ValueError("webhook 必须是 http:// 或 https:// 地址")
            url = ""
    if len(url) > 500:
        if strict:
            raise ValueError("webhook 地址过长")
        url = url[:500]
    out["webhook"] = url
    return out


def load_config():
    path = _cfg_path()
    raw = {}
    if path:
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return _sanitize(raw, strict=False)


def save_config(patch):
    if not isinstance(patch, dict):
        raise ValueError("配置必须是 JSON 对象")
    cur = load_config()
    merged = dict(cur)
    for k in DEFAULTS:
        if k in patch:
            merged[k] = patch[k]
    clean = _sanitize(merged, strict=True)
    d = ST.config_dir(create=True)
    if not d:
        raise RuntimeError("无法创建配置目录")
    path = os.path.join(d, "alerts.json")
    ST._atomic_write(path, json.dumps(clean, ensure_ascii=False, indent=2))
    return clean


# ============================================================
#  告警评估
# ============================================================
def _temp_page(chip):
    c = (chip or "").lower()
    if any(k in c for k in ("coretemp", "k10temp", "zenpower", "cpu")):
        return "cpu"
    if any(k in c for k in ("nvme", "drivetemp")):
        return "storage"
    if any(k in c for k in ("amdgpu", "nouveau", "radeon", "i915", "xe")):
        return "gpu"
    if any(k in c for k in ("spd", "jc42", "dimm", "memory")):
        return "memory"
    if any(k in c for k in ("r8169", "igb", "e1000", "iwlwifi", "mt7921",
                            "ath", "ena", "bnx2", "net")):
        return "net"
    return "overview"


def _disk_temp_alert_tmp(chip):
    c = (chip or "").lower()
    return "nvme" in c or "drivetemp" in c


def _mk(aid, level, cat, title, detail, page, value=None, threshold=None, unit=""):
    return {"id": aid, "level": level, "category": cat, "title": title,
            "detail": detail, "page": page, "value": value,
            "threshold": threshold, "unit": unit, "ts": time.time()}


def evaluate(cfg=None):
    """返回当前生效的告警列表（不读写历史、不通知）。"""
    c = _sanitize(cfg or load_config(), strict=False)
    out = []
    tw, tb = c["temp_warn"], c["temp_bad"]
    gw, gb = c["gpu_temp_warn"], c["gpu_temp_bad"]
    dw, db = c["disk_temp_warn"], c["disk_temp_bad"]

    def add_temp(aid, label, val, warn, bad, page, cat="temperature"):
        try:
            v = float(val)
        except (TypeError, ValueError):
            return
        if v < warn:
            return
        lv = "bad" if v >= bad else "warn"
        th = bad if lv == "bad" else warn
        out.append(_mk(aid, lv, cat,
                       "%s %.1f°C" % (label, v),
                       "%s 超过%s线 %.0f°C" % (
                           label, "严重" if lv == "bad" else "警戒", th),
                       page, round(v, 1), th, "°C"))

    # ---- 温度：hwmon ----
    # 32 核机器每个 Core 各自成一条告警太吵，还重复推 webhook：
    # 同芯片（每颗 CPU）只报最高点，id 固定到芯片级，最热核心换人时不拆事件。
    cpu_hw_seen = False
    cpu_max = {}
    try:
        hw = COL.hwmon_list()
    except Exception:
        hw = []
    for it in hw:
        if it.get("kind") != "temp":
            continue
        chip = it.get("chip") or "hwmon"
        label = it.get("label") or "temp"
        page = _temp_page(chip)
        if page == "cpu":
            cpu_hw_seen = True
            try:
                v = float(it.get("value"))
            except (TypeError, ValueError):
                continue
            cur = cpu_max.get(chip)
            if cur is None or v > cur[0]:
                cpu_max[chip] = (v, label)
            continue
        w, b = (dw, db) if _disk_temp_alert_tmp(chip) else (tw, tb)
        add_temp("temp:%s:%s" % (chip, label),
                 "%s · %s" % (chip, label), it.get("value"), w, b, page)
    for chip, (v, lab) in sorted(cpu_max.items()):
        add_temp("temp:cpu:%s" % chip,
                 "CPU %s（最高 %s）" % (chip, lab), v, tw, tb, "cpu")
    # 没走 hwmon 的 CPU 温度（比如只有 thermal_zone）
    if not cpu_hw_seen:
        try:
            ct = COL.cpu_temp()
        except Exception:
            ct = None
        if ct is not None:
            add_temp("temp:cpu", "处理器温度", ct, tw, tb, "cpu")

    # ---- 温度：NVIDIA 核心 / 显存 ----
    try:
        nvs = COL.gpu_nvidia()
    except Exception:
        nvs = []
    for g in nvs:
        idx = g.get("index", "?")
        name = g.get("name") or ("NVIDIA GPU %s" % idx)
        add_temp("temp:gpu:%s" % idx, "GPU #%s %s" % (idx, name),
                 g.get("temp"), gw, gb, "gpu")
    try:
        vrams = COL.gpu_vram_temp()
    except Exception:
        vrams = []
    for v in vrams:
        add_temp("temp:vram:%s" % (v.get("pci") or v.get("name") or "gpu"),
                 "%s 显存" % (v.get("name") or "GPU"),
                 v.get("value"), gw, gb, "gpu")

    # ---- 内存占用 ----
    try:
        mem = COL.mem_info()
    except Exception:
        mem = {}
    total, used = mem.get("total"), mem.get("used")
    if total and used:
        pct = used * 100.0 / total
        if pct >= c["mem_warn"]:
            lv = "bad" if pct >= c["mem_bad"] else "warn"
            out.append(_mk("mem:usage", lv, "memory",
                           "内存占用 %.0f%%" % pct,
                           "已用 %s / %s，超过%s线 %.0f%%" % (
                               U.fmt_bytes(used), U.fmt_bytes(total),
                               "严重" if lv == "bad" else "警戒",
                               c["mem_bad"] if lv == "bad" else c["mem_warn"]),
                           "memory", round(pct, 1),
                           c["mem_bad"] if lv == "bad" else c["mem_warn"], "%"))

    # ---- 磁盘：SMART 与空间 ----
    try:
        disks = DK.list_disks()
    except Exception:
        disks = []
    for d in disks:
        node = d.get("node") or "?"
        try:
            s = DK.smart(node)
            lvl, msg = DK.smart_verdict(s)
        except Exception:
            lvl, msg = "unknown", ""
        if lvl in ("warn", "bad"):
            out.append(_mk("disk:smart:%s" % node, lvl, "disk",
                           "%s SMART %s" % (node, "异常" if lvl == "bad" else "注意"),
                           "%s %s：%s" % (node, d.get("model") or "", msg),
                           "storage", None, None, ""))
        try:
            mount = DK.primary_mount(node)
            u = DK.usage(mount)
        except Exception:
            u = None
        if u and u.get("pct", 0) >= c["disk_usage_warn"]:
            pct = u["pct"]
            lv = "bad" if pct >= 95 else "warn"
            out.append(_mk("disk:usage:%s" % node, lv, "disk",
                           "%s 空间占用 %.0f%%" % (node, pct),
                           "挂载点 %s：%s / %s" % (
                               mount, U.fmt_bytes(u["used"]), U.fmt_bytes(u["total"])),
                           "storage", round(pct, 1), c["disk_usage_warn"], "%"))

    # ---- PCIe 链路降级 ----
    if c["pcie_degraded"]:
        try:
            topo = PCIE.topology()
            deg = (topo.get("summary") or {}).get("degraded_list") or []
        except Exception:
            deg = []
        for x in deg:
            out.append(_mk("pcie:link:%s" % x.get("bdf"), "warn", "pcie",
                           "PCIe 链路降级：%s" % (x.get("name") or x.get("bdf")),
                           "%s 当前 %s，上限 %s" % (
                               x.get("bdf"), x.get("current"), x.get("max")),
                           "pcie", None, None, ""))

    # ---- DCGM：PCIe Replay 计数 ----
    rep_warn = c.get("pcie_replay_warn", 0)
    if rep_warn and rep_warn > 0:
        try:
            dc = DCGM.sample()
        except Exception:
            dc = {"ready": False}
        if dc.get("ready"):
            for g in dc.get("gpus") or []:
                rep = g.get("replay")
                if isinstance(rep, (int, float)) and rep >= rep_warn:
                    out.append(_mk("gpu:replay:%s" % g.get("gpu"), "warn", "gpu",
                                   "GPU #%s PCIe Replay 计数 %s" % (g.get("gpu"), int(rep)),
                                   "超过阈值 %s，可能存在 PCIe 链路重传/信号问题" % rep_warn,
                                   "gpu", rep, rep_warn, "次"))

    out.sort(key=lambda a: (-_SEV.get(a["level"], 0), a.get("id", "")))
    return out


# ============================================================
#  状态与历史
# ============================================================
def _state_path():
    d = ST.data_dir(create=False)
    return os.path.join(d, "alert_state.json") if d else ""


def _history_path():
    d = ST.data_dir(create=False)
    return os.path.join(d, "alerts.jsonl") if d else ""


def _load_state():
    p = _state_path()
    if not p:
        return {"active": {}}
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("active"), dict):
            return d
    except Exception:
        pass
    return {"active": {}}


def _append_history(events):
    if not events:
        return
    d = ST.data_dir(create=True)
    if not d:
        return
    path = os.path.join(d, "alerts.jsonl")
    payload = "".join(json.dumps(ev, ensure_ascii=False, default=str) + "\n"
                      for ev in events).encode("utf-8")
    with _LOCK:
        try:
            if os.path.isfile(path) and os.path.getsize(path) > _HISTORY_MAX:
                try:
                    os.replace(path, path + ".1")
                except OSError:
                    pass
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
        except OSError:
            pass


def history(limit=100):
    path = _history_path()
    if not path:
        return []
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = 100
    if n <= 0:
        return []
    # 轮转后的 .1 也一起读，避免刚轮转完历史页突然变空
    lines = []
    for p in (path + ".1", path):
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                lines.extend(f.readlines())
        except OSError:
            continue
    out = []
    for ln in lines[-n:]:
        try:
            ev = json.loads(ln)
            if isinstance(ev, dict):
                out.append(ev)
        except Exception:
            continue
    out.reverse()
    return out


def _webhook_payload(event, level, title, detail, extra=None):
    p = {
        "source": "hwbox", "host": COL.hostname(), "event": event,
        "level": level, "title": title, "detail": detail,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(),
    }
    if extra:
        p.update(extra)
    return p


def post_webhook(url, payload, timeout=5.0):
    if not url:
        return False, "未配置 webhook"
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "hwbox"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 300, "HTTP %s" % r.status
    except Exception as e:
        return False, str(e)[:200]


def _notify_async(cfg, payload):
    url = (cfg or {}).get("webhook") or ""
    if not url:
        return
    threading.Thread(target=post_webhook, args=(url, payload, 5.0),
                     daemon=True).start()


def test_webhook(url=None):
    cfg = load_config()
    u = (url if url is not None else cfg.get("webhook") or "").strip()
    if not u:
        raise ValueError("请先填写 webhook 地址")
    try:
        p = urllib.parse.urlparse(u)
    except Exception:
        p = None
    if not p or p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("webhook 必须是 http:// 或 https:// 地址")
    payload = _webhook_payload("test", "ok", "hwbox 告警通道测试",
                               "这是一条来自 hwbox 的测试通知，收到说明 webhook 配置正确。")
    ok, msg = post_webhook(u, payload, timeout=6.0)
    return {"ok": ok, "message": msg}


def poll(notify=True):
    """采一次当前状态，和上次落盘状态对比，记录新告警/恢复/升级并按需通知。"""
    with _LOCK:
        cfg = load_config()
        active = evaluate(cfg)
        now = time.time()
        prev = _load_state().get("active") or {}
        cur = {}
        events = []
        for a in active:
            p = prev.get(a["id"]) if isinstance(prev.get(a["id"]), dict) else {}
            escalated = bool(p) and _SEV.get(a["level"], 0) > _SEV.get(p.get("level"), 0)
            a["since"] = p.get("since") or now
            # 升级（warn → bad）时清掉确认标记，让变严重的告警重新提醒
            a["acked"] = False if escalated else bool(p.get("acked"))
            cur[a["id"]] = a
            if not p:
                events.append({"ts": now, "event": "firing", "id": a["id"],
                               "level": a["level"], "title": a["title"],
                               "detail": a["detail"], "page": a["page"]})
            elif escalated:
                events.append({"ts": now, "event": "escalated", "id": a["id"],
                               "level": a["level"], "title": a["title"],
                               "detail": a["detail"], "page": a["page"]})
        for aid, p in prev.items():
            if aid not in cur and isinstance(p, dict):
                events.append({"ts": now, "event": "resolved", "id": aid,
                               "level": p.get("level") or "ok",
                               "title": p.get("title") or aid,
                               "detail": "告警已恢复", "page": p.get("page") or ""})
        # 状态变化或首次建立状态时才写盘
        old_flat = {k: (v.get("level"), v.get("acked")) for k, v in prev.items()
                    if isinstance(v, dict)}
        new_flat = {k: (v.get("level"), v.get("acked")) for k, v in cur.items()}
        if events or old_flat != new_flat or not os.path.isfile(_state_path() or "/nonexistent"):
            d = ST.data_dir(create=True)
            if d:
                slim = {}
                for k, v in cur.items():
                    slim[k] = {kk: v.get(kk) for kk in
                               ("id", "level", "title", "detail", "page", "since",
                                "acked", "category", "value", "threshold", "unit")}
                ST._atomic_write(os.path.join(d, "alert_state.json"),
                                 json.dumps({"version": 1, "updated": now,
                                             "active": slim},
                                            ensure_ascii=False, indent=2, default=str))
        if events:
            _append_history(events)
        if notify:
            for ev in events:
                if ev["event"] in ("firing", "escalated") and ev.get("level") in ("warn", "bad"):
                    _notify_async(cfg, _webhook_payload(
                        ev["event"], ev.get("level"), ev.get("title"),
                        ev.get("detail"), {"id": ev.get("id"), "page": ev.get("page")}))
                elif ev["event"] == "resolved" and cfg.get("notify_recovery"):
                    _notify_async(cfg, _webhook_payload(
                        "resolved", "ok", ev.get("title"), ev.get("detail"),
                        {"id": ev.get("id"), "page": ev.get("page")}))
        _LAST["ts"] = now
        _LAST["active"] = active
        return {"active": active, "events": events}


def current(cfg=None):
    """给接口用：实时采样并返回当前活跃告警（附带 since/acked），不写文件。"""
    c = cfg or load_config()
    active = evaluate(c)
    prev = _load_state().get("active") or {}
    now = time.time()
    for a in active:
        p = prev.get(a["id"]) if isinstance(prev.get(a["id"]), dict) else {}
        a["since"] = p.get("since") or now
        a["acked"] = bool(p.get("acked"))
    return active


def cached_current(cfg=None, max_age=None):
    """优先读后台巡检最近一次落盘的活跃告警，避免页面报警条每 5 秒全量采样
    （nvidia-smi / smartctl / dcgmi / lspci）；状态文件缺失或过旧时退回实时评估。"""
    c = cfg or load_config()
    st = _load_state()
    updated, active = st.get("updated"), st.get("active")
    if isinstance(active, dict) and updated:
        if max_age is None:
            try:
                iv = float(c.get("interval") or 30)
            except (TypeError, ValueError):
                iv = 30.0
            max_age = max(90.0, iv * 3.0)
        try:
            fresh = time.time() - float(updated) <= max_age
        except (TypeError, ValueError):
            fresh = False
        if fresh:
            out = []
            for v in active.values():
                if isinstance(v, dict):
                    row = dict(v)
                    row.setdefault("ts", updated)
                    out.append(row)
            out.sort(key=lambda a: (-_SEV.get(a.get("level"), 0), a.get("id", "")))
            return out
    return current(c)


def running():
    """后台巡检线程是否在跑（给页面显示状态用）。"""
    t = _THREAD
    return bool(t and t.is_alive())


def acknowledge(aid, acked=True):
    """标记某条告警已确认（不再影响顶栏，但仍留在历史里）。"""
    aid = str(aid or "").strip()
    if not aid:
        raise ValueError("缺少告警 ID")
    with _LOCK:
        st = _load_state()
        active = st.get("active") or {}
        if aid not in active:
            # 可能是刚出现还没 poll 过：先跑一次同步
            poll(notify=False)
            st = _load_state()
            active = st.get("active") or {}
        if aid not in active:
            raise ValueError("当前没有这条告警")
        active[aid]["acked"] = bool(acked)
        d = ST.data_dir(create=True)
        if not d:
            raise RuntimeError("无法创建状态目录")
        ST._atomic_write(os.path.join(d, "alert_state.json"),
                         json.dumps({"version": 1, "updated": time.time(),
                                     "active": active}, ensure_ascii=False,
                                    indent=2, default=str))
        _append_history([{"ts": time.time(),
                          "event": "ack" if acked else "unack",
                          "id": aid, "level": active[aid].get("level"),
                          "title": active[aid].get("title"),
                          "detail": "用户确认告警" if acked else "取消确认",
                          "page": active[aid].get("page") or ""}])
    return True


def notify_acceptance(result):
    """验收结束后按配置发 webhook（不阻塞调用方）。"""
    try:
        cfg = load_config()
    except Exception:
        return
    if not cfg.get("notify_acceptance") or not cfg.get("webhook"):
        return
    ov = (result or {}).get("overall") or "pass"
    level = {"pass": "ok", "warn": "warn", "fail": "bad",
             "incomplete": "warn"}.get(ov, "ok")
    title = "hwbox 一键验收：%s" % {
        "pass": "通过", "warn": "有注意项", "fail": "未通过",
        "incomplete": "部分完成（有跳过项）"}.get(ov, ov)
    items = (result or {}).get("items") or []
    lines = ["%s：%s" % (x.get("name"), x.get("summary")) for x in items]
    payload = _webhook_payload("acceptance", level, title,
                               "；".join(lines) if lines else (result or {}).get("summary", ""),
                               {"overall": ov, "items": [
                                   {"key": x.get("key"), "name": x.get("name"),
                                    "status": x.get("status"), "summary": x.get("summary")}
                                   for x in items]})
    _notify_async(cfg, payload)


# ============================================================
#  后台线程
# ============================================================
def start_background():
    global _THREAD
    if os.environ.get("HWBOX_NO_ALERTS") in ("1", "true", "yes"):
        return
    if os.environ.get("HWBOX_DEMO") == "1":
        return          # 演示数据是编的，别拿它跑巡检 / 发告警
    with _LOCK:
        if _THREAD and _THREAD.is_alive():
            return
        _STOP.clear()

        def loop():
            _LAST["ts"] = 0.0
            while not _STOP.is_set():
                try:
                    cfg = load_config()
                    if cfg.get("enabled", True):
                        poll(notify=True)
                except Exception:
                    traceback.print_exc()
                try:
                    interval = int(load_config().get("interval") or 30)
                except Exception:
                    interval = 30
                _STOP.wait(max(5, min(3600, interval)))

        _THREAD = threading.Thread(target=loop, name="hwbox-alerts", daemon=True)
        _THREAD.start()


def stop_background():
    _STOP.set()
