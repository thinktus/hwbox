"""本机持久化：验收 / 测试结果、告警状态、操作审计。

目录约定（都只在“写”的时候创建，GET 查询不产生副作用）：
  ~/.config/hwbox/        告警规则等配置（可用 HWBOX_CONFIG_DIR 覆盖）
  ~/.local/state/hwbox/   测试结果、验收结果、自动生成的报告、审计日志
                          （可用 HWBOX_STATE_DIR 覆盖）

所有文件用 0600、目录用 0700 写入；JSON 采用同目录临时文件 + os.replace
原子替换，避免写到一半断电留下半截文件。
"""

import datetime
import json
import os
import tempfile
import threading
import time

_LOCK = threading.RLock()


def _now_str(ts=None):
    t = datetime.datetime.fromtimestamp(ts if ts is not None else time.time())
    return t.strftime("%Y-%m-%d %H:%M:%S")


def _dir_from_env(env, default_rel, create):
    base = os.environ.get(env) or os.path.join(os.path.expanduser("~"), default_rel)
    if create:
        try:
            os.makedirs(base, mode=0o700, exist_ok=True)
            try:
                os.chmod(base, 0o700)
            except OSError:
                pass
        except OSError:
            return ""
    return base


def config_dir(create=False):
    return _dir_from_env("HWBOX_CONFIG_DIR", ".config/hwbox", create)


def data_dir(create=False):
    return _dir_from_env("HWBOX_STATE_DIR", ".local/state/hwbox", create)


def reports_dir(create=False):
    base = data_dir(create=create)
    if not base:
        return ""
    p = os.path.join(base, "reports")
    if create:
        try:
            os.makedirs(p, mode=0o700, exist_ok=True)
        except OSError:
            return ""
    return p


def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _atomic_write(path, text, mode=0o600):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _write_json(path, data):
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _num(v, nd=1):
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


# ============================================================
#  测试结果（每个 kind 保留最近一条）
# ============================================================
RESULT_KINDS = ("bench", "stress", "mem", "speed", "gpustress",
                "modelbench", "modelstress", "llm-speed", "nic", "acceptance")
_RESULT_LABEL = {
    "bench": "综合跑分", "stress": "CPU 压力测试", "mem": "内存带宽",
    "speed": "磁盘测速", "gpustress": "GPU 烤机 / 跑分",
    "modelbench": "模型推理基准", "modelstress": "模型压力测试",
    "llm-speed": "本地大模型测速", "nic": "网卡打流测速",
    "acceptance": "一键验收",
}


def _trim_result(kind, result):
    """避免把过大的中间数据写进结果文件。"""
    if not isinstance(result, dict):
        return result
    out = dict(result)
    if kind == "stress" and isinstance(out.get("samples"), list):
        if len(out["samples"]) > 360:
            step = max(1, len(out["samples"]) // 360)
            out["samples"] = out["samples"][::step]
    return out


def summarize_result(kind, result):
    """把 job result 压成 (level, 摘要文案)。level: ok / warn / bad。"""
    r = result if isinstance(result, dict) else {}
    if kind == "bench":
        lv = r.get("level")
        lv = lv if lv in ("ok", "warn", "bad") else "ok"
        return lv, "总分 %s（%s）" % (r.get("total", "—"), r.get("grade", "—"))
    if kind == "stress":
        tmax = _num(r.get("temp_max"))
        lv = "ok"
        if tmax is not None:
            lv = "bad" if tmax >= 90 else ("warn" if tmax >= 80 else "ok")
        txt = "满载 %s 秒 · %s 进程" % (r.get("seconds", "—"), r.get("workers", "—"))
        if tmax is not None:
            txt += " · 峰值 %s°C" % tmax
        return lv, txt
    if kind == "mem":
        return "ok", "带宽 %s MB/s（%s 分）" % (
            r.get("mb_s", "—"), r.get("score", "—"))
    if kind == "speed":
        seq = r.get("seq") or {}
        rnd = r.get("rand") or {}
        lv = "bad" if (seq.get("error") or rnd.get("error")) else "ok"
        return lv, "顺序读 %s / 写 %s MB/s · 4K 随机读 %s / 写 %s IOPS" % (
            _num(seq.get("read")) or "—", _num(seq.get("write")) or "—",
            _num(rnd.get("read_iops"), 0) or "—",
            _num(rnd.get("write_iops"), 0) or "—")
    if kind == "gpustress":
        ok = r.get("ok") is True
        gpus = r.get("gpus") or []
        bits = []
        if gpus:
            g = gpus[0]
            if g.get("tflops_fp8") not in (None, -1, -1.0):
                bits.append("FP8 %.2f TFLOPS" % float(g.get("tflops_fp8")))
            if g.get("tflops_bf16") not in (None, -1, -1.0):
                bits.append("BF16 %.2f TFLOPS" % float(g.get("tflops_bf16")))
            if g.get("bw_gbs") is not None:
                bits.append("显存带宽 %.1f GB/s" % float(g.get("bw_gbs")))
        txt = "%s · %s 秒" % (r.get("mode_name") or r.get("mode") or "gpustress",
                              r.get("elapsed", "—"))
        if bits:
            txt += " · " + " · ".join(bits)
        if not ok:
            txt += " · 存在错误或 FAIL"
        return ("ok" if ok else "bad"), txt
    if kind == "modelbench":
        lv = r.get("level")
        lv = lv if lv in ("ok", "warn", "bad") else "ok"
        return lv, "推理评分 %s（%s）" % (r.get("total", "—"), r.get("grade", "—"))
    if kind == "modelstress":
        lv = r.get("level")
        lv = lv if lv in ("ok", "warn", "bad") else "ok"
        avg = r.get("sps_avg") if r.get("sps_avg") is not None else r.get("avg_ops")
        ret = r.get("retention") if r.get("retention") is not None else r.get("retain_pct")
        return lv, "平均吞吐 %s 样本/秒 · 保持率 %s%%" % (
            _num(avg), _num(ret))
    if kind == "llm-speed":
        return "ok", "%s · %s token/s" % (r.get("model") or r.get("runtime") or "",
                                          r.get("tokens_per_s", "—"))
    if kind == "nic":
        return "ok", "吞吐 %.2f Gbps（%.0f MB/s）" % (
            float(r.get("gbps") or 0), float(r.get("mb_s") or 0))
    if kind == "acceptance":
        ov = r.get("overall") or "pass"
        lv = {"pass": "ok", "warn": "warn", "fail": "bad",
              "incomplete": "warn"}.get(ov, "ok")
        return lv, r.get("summary") or ("通过" if ov == "pass" else ov)
    return "ok", "已完成"


def record_result(kind, title, result):
    """记录一条测试结果。不保存被取消 / 无结果的任务。"""
    if kind not in RESULT_KINDS or not isinstance(result, dict):
        return None
    if result.get("cancelled"):
        return None
    base = data_dir(create=True)
    if not base:
        return None
    lv, summary = summarize_result(kind, result)
    ts = time.time()
    entry = {
        "kind": kind,
        "title": title or _RESULT_LABEL.get(kind, kind),
        "ts": ts,
        "time": _now_str(ts),
        "level": lv,
        "summary": summary,
        "data": _trim_result(kind, result),
    }
    path = os.path.join(base, "results.json")
    with _LOCK:
        doc = _read_json(path, {}) or {}
        items = doc.get("items") if isinstance(doc.get("items"), dict) else {}
        items[kind] = entry
        _write_json(path, {"version": 1, "updated": ts, "items": items})
    return entry


def latest_results():
    """按时间倒序返回最近测试结果列表（只读，不建目录）。"""
    base = data_dir(create=False)
    if not base:
        return []
    doc = _read_json(os.path.join(base, "results.json"), {}) or {}
    items = doc.get("items") if isinstance(doc.get("items"), dict) else {}
    out = [dict(v, kind=k) for k, v in items.items() if isinstance(v, dict)]
    out.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    return out


def result_for(kind):
    for it in latest_results():
        if it.get("kind") == kind:
            return it
    return None


# ============================================================
#  验收结果
# ============================================================
def save_acceptance(result):
    base = data_dir(create=True)
    if not base:
        return None
    ts = result.get("ts") or time.time()
    result["ts"] = ts
    result["time"] = result.get("time") or _now_str(ts)
    path = os.path.join(base, "acceptance.json")
    _write_json(path, result)
    # 在 results.json 里只留摘要，详细 items 在 acceptance.json
    slim = {"overall": result.get("overall"), "summary": result.get("summary"),
            "items": [{"key": i.get("key"), "name": i.get("name"),
                       "status": i.get("status"), "summary": i.get("summary")}
                      for i in result.get("items") or []]}
    record_result("acceptance", "一键验收", slim)
    return path


def latest_acceptance():
    base = data_dir(create=False)
    if not base:
        return None
    d = _read_json(os.path.join(base, "acceptance.json"), None)
    return d if isinstance(d, dict) else None


def write_acceptance_reports(text, html):
    """把验收时自动生成的报告写到 data/reports/。返回 (txt_path, html_path)。"""
    d = reports_dir(create=True)
    if not d:
        return "", ""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    paths = []
    for ext, content in (("txt", text), ("html", html)):
        if content is None:
            paths.append("")
            continue
        latest = os.path.join(d, "acceptance-latest." + ext)
        stamped = os.path.join(d, "acceptance-%s.%s" % (stamp, ext))
        _atomic_write(latest, content)
        _atomic_write(stamped, content)
        paths.append(latest)
    return paths[0], paths[1]


# ============================================================
#  操作审计
# ============================================================
def audit(action, detail="", client="", ok=True):
    base = data_dir(create=True)
    if not base:
        return False
    path = os.path.join(base, "audit.jsonl")
    ev = {
        "ts": time.time(),
        "time": _now_str(),
        "action": str(action)[:80],
        "detail": str(detail)[:500],
        "client": str(client)[:64],
        "ok": bool(ok),
    }
    line = json.dumps(ev, ensure_ascii=False) + "\n"
    with _LOCK:
        try:
            # 单个文件控制在约 2 MB 以内，超出轮转一份 .1
            if os.path.isfile(path) and os.path.getsize(path) > 2 * 1024 * 1024:
                old = path + ".1"
                try:
                    os.replace(path, old)
                except OSError:
                    pass
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except OSError:
            return False


def read_audit(limit=200):
    base = data_dir(create=False)
    if not base:
        return []
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = 200
    if n <= 0:
        return []
    path = os.path.join(base, "audit.jsonl")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return []
    out = []
    for ln in lines[-n:]:
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    out.reverse()
    return out
