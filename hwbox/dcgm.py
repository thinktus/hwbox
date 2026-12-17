"""NVIDIA DCGM（dcgmi）指标接入。

不依赖 pynvml / dcgm Python 绑定，直接调用本机已有的 `dcgmi`：
  1. `dcgmi dmon --list` 读取本机 DCGM 版本支持的字段目录（不同版本字段 ID 会变）；
  2. 按字段名挑出温度、功耗、利用率、显存、PCIe 链路代数/宽度、
     PCIe Replay 计数（DCGM_FI_DEV_PCIE_REPLAY_COUNTER）、NVLink Replay 等；
  3. `dcgmi dmon -e <ids> -c 1 -d 100` 采一次，解析成按 GPU 分组的数据。

没装 DCGM、主机引擎没启动、字段在当前卡上不支持（N/A）都如实标注，
不编造数值，也不把 N/A 当成硬件故障。结果短缓存 5 秒，避免显卡页每秒轮询都起进程。
"""

import os
import re
import shutil
import subprocess
import threading
import time

from . import nvml as NVML

_CACHE = {"ts": 0.0, "data": None}
_LOCK = threading.Lock()
_TTL = 5.0
_CAT_CACHE = {"ts": 0.0, "data": None}

# 字段 key → 优先匹配的长名（小写）。找不到时再退回常见版本的固定 ID。
_SPEC = [
    ("temp", ["dcgm_fi_dev_gpu_temp"]),
    ("power", ["dcgm_fi_dev_power_usage"]),
    ("gpu_util", ["dcgm_fi_dev_gpu_utilization"]),
    ("mem_util", ["dcgm_fi_dev_mem_copy_utilization"]),
    ("sm_clock", ["dcgm_fi_dev_sm_clock"]),
    ("mem_clock", ["dcgm_fi_dev_mem_clock"]),
    ("mem_total", ["dcgm_fi_dev_fb_total"]),
    ("mem_free", ["dcgm_fi_dev_fb_free"]),
    ("mem_used", ["dcgm_fi_dev_fb_used"]),
    ("replay", ["dcgm_fi_dev_pcie_replay_counter"]),
    ("link_gen", ["dcgm_fi_dev_pcie_link_gen"]),
    ("link_width", ["dcgm_fi_dev_pcie_link_width"]),
    ("max_link_gen", ["dcgm_fi_dev_pcie_max_link_gen"]),
    ("max_link_width", ["dcgm_fi_dev_pcie_max_link_width"]),
    ("nvlink_replay", ["dcgm_fi_dev_nvlink_replay_error_count_total"]),
    ("ecc_sbe", ["dcgm_fi_dev_ecc_sbe_volatile_total"]),
    ("ecc_dbe", ["dcgm_fi_dev_ecc_dbe_volatile_total"]),
]

_FALLBACK_IDS = {
    "temp": 150, "power": 155, "gpu_util": 203, "mem_util": 204,
    "sm_clock": 100, "mem_clock": 101, "mem_total": 250,
    "mem_free": 251, "mem_used": 252, "replay": 202,
    "max_link_gen": 235, "max_link_width": 236,
    "link_gen": 237, "link_width": 238,
}

_LABELS = {
    "temp": "GPU 温度", "power": "功耗", "gpu_util": "GPU 利用率",
    "mem_util": "显存拷贝利用率", "sm_clock": "SM 时钟", "mem_clock": "显存时钟",
    "mem_total": "显存总量", "mem_free": "显存空闲", "mem_used": "显存已用",
    "replay": "PCIe Replay 计数", "link_gen": "PCIe 链路代数",
    "link_width": "PCIe 链路宽度", "max_link_gen": "PCIe 最大代数",
    "max_link_width": "PCIe 最大宽度",
    "nvlink_replay": "NVLink Replay 错误计数",
    "ecc_sbe": "ECC 可纠正错误", "ecc_dbe": "ECC 不可纠正错误",
}

_UNITS = {
    "temp": "°C", "power": "W", "gpu_util": "%", "mem_util": "%",
    "sm_clock": "MHz", "mem_clock": "MHz", "mem_total": "MB",
    "mem_free": "MB", "mem_used": "MB",
}


def labels():
    return dict(_LABELS)


def units():
    return dict(_UNITS)


def _bin():
    env = os.environ.get("HWBOX_DCGMI")
    if env:
        return env
    return shutil.which("dcgmi") or ""


def _run(argv, timeout=8):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           errors="replace")
        return r.returncode, r.stdout or "", r.stderr or ""
    except FileNotFoundError:
        return -1, "", "找不到可执行文件：%s" % argv[0]
    except subprocess.TimeoutExpired:
        return -2, "", "命令超时（%d 秒）" % timeout
    except Exception as e:
        return -1, "", str(e)


def _catalog(force=False):
    """dcgmi dmon --list → {'by_long': {name: id}, 'by_short': {short: id}}，缓存 60s。"""
    now = time.time()
    with _LOCK:
        if not force and _CAT_CACHE["data"] is not None \
                and now - _CAT_CACHE["ts"] < 60.0:
            return _CAT_CACHE["data"]
    exe = _bin()
    data = {"by_long": {}, "by_short": {}, "error": ""}
    if not exe:
        data["error"] = "未安装 DCGM（dcgmi）"
    else:
        rc, out, err = _run([exe, "dmon", "--list"], timeout=8)
        if rc != 0:
            data["error"] = ((err or out).strip() or "dcgmi dmon --list 失败")
        else:
            for line in out.splitlines():
                s = line.strip()
                if not s or s.startswith("#") or s.startswith("-"):
                    continue
                parts = s.split()
                if len(parts) < 3:
                    continue
                try:
                    fid = int(parts[-1])
                except ValueError:
                    continue
                long = parts[0].lower()
                short = parts[1].lower()
                data["by_long"][long] = fid
                data["by_short"][short] = fid
    with _LOCK:
        _CAT_CACHE["ts"] = time.time()
        _CAT_CACHE["data"] = data
    return data


def _pick_fields(cat):
    paired = []
    used = set()
    by_long = cat.get("by_long") or {}
    for key, names in _SPEC:
        fid = None
        for nm in names:
            if nm in by_long:
                fid = by_long[nm]
                break
        if fid is None:
            fid = _FALLBACK_IDS.get(key)
        if fid is not None and fid not in used:
            used.add(fid)
            paired.append((key, fid))
    return paired


def _friendly_error(text):
    low = (text or "").lower()
    if any(k in low for k in ("unable to connect", "connection refused",
                              "failed to connect", "host engine",
                              "hostengine", "nv-hostengine", "dcgm service")):
        return ("DCGM 主机引擎未运行或连不上：请先启动 nvidia-dcgm / nv-hostengine"
                "（例如 sudo systemctl start nvidia-dcgm）")
    if "permission" in low or "access denied" in low:
        return "读取 DCGM 指标权限不足（请用 root / 配置 DCGM 权限）"
    tail = " ".join((text or "").split())
    return tail[-300:] if tail else "dcgmi dmon 没有返回数据"


def _to_num(s):
    s = str(s).strip()
    if not s or s.upper() in ("N/A", "NA", "NAN", "-"):
        return None
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        try:
            return float(s)
        except ValueError:
            return None


def _parse_dmon(out, paired):
    """解析 dcgmi dmon 输出。兼容行首是 GPU 号或 'GPU <号>' 两种格式。"""
    rows = []
    keys = [k for k, _ in paired]
    pat_num = re.compile(r"^\d+$")
    for line in (out or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if not parts:
            continue
        first = parts[0]
        fl = first.lower()
        if fl in ("gpu", "gpu-i"):
            if len(parts) < 2:
                continue
            gid, vals = parts[1], parts[2:]
        elif pat_num.match(first):
            gid, vals = first, parts[1:]
        else:
            continue
        if not pat_num.match(str(gid)):
            continue
        if len(vals) < len(keys):
            # 兼容列数不足的行：只有拿到至少一个字段才认
            if not vals:
                continue
        rec = {"gpu": int(gid)}
        for i, k in enumerate(keys):
            rec[k] = _to_num(vals[i]) if i < len(vals) else None
        rec["values"] = {k: rec.get(k) for k in keys}
        rows.append(rec)
    rows.sort(key=lambda x: x["gpu"])
    return rows


def _nvml_data(nv, source, dcgm_error=""):
    """把内置 NVML 采集结果套成 dcgm.sample() 的统一结构。"""
    gpus = []
    for i, g in enumerate(nv.get("gpus") or []):
        rec = {"gpu": g.get("gpu", i)}
        for k in _LABELS:
            rec[k] = g.get(k)
        rec["values"] = {k: g.get(k) for k in _LABELS}
        if g.get("name"):
            rec["name"] = g.get("name")
        gpus.append(rec)
    data = {"installed": True, "ready": True, "error": "", "gpus": gpus,
            "fields": {k: k for k in _LABELS}, "labels": labels(),
            "units": units(), "source": source, "ts": time.time()}
    if dcgm_error:
        data["dcgm_error"] = dcgm_error
    return data


def sample(force=False):
    """采一次 DCGM 指标（5 秒缓存）。永远返回可序列化 dict，不抛异常。"""
    now = time.time()
    with _LOCK:
        if not force and _CACHE["data"] is not None \
                and now - _CACHE["ts"] < _TTL:
            return _CACHE["data"]
    exe = _bin()
    if not exe:
        # 没装 dcgmi 时用内置 NVML 直采兜底（驱动在就能读温度/功耗/Replay 等）
        nv = NVML.sample()
        if nv.get("ready") and nv.get("gpus"):
            data = _nvml_data(nv, "NVML（内置直采，无需 DCGM）")
        else:
            data = {"installed": False, "ready": False,
                    "error": "未安装 DCGM（dcgmi），且内置 NVML 直采不可用：%s"
                             % (nv.get("error") or "NVIDIA 驱动未就绪"),
                    "gpus": [], "fields": {}, "labels": labels(), "units": units(),
                    "source": "nvml", "ts": time.time(),
                    "nvml": {"lib": bool(nv.get("lib")),
                             "error": nv.get("error") or ""}}
        with _LOCK:
            _CACHE["ts"] = time.time()
            _CACHE["data"] = data
        return data

    cat = _catalog()
    paired = _pick_fields(cat)
    if not paired:
        data = {"installed": True, "ready": False,
                "error": _friendly_error(cat.get("error") or "无法读取 DCGM 字段目录"),
                "gpus": [], "fields": {}, "labels": labels(), "units": units(),
                "source": "dcgmi", "ts": time.time()}
        with _LOCK:
            _CACHE["ts"] = time.time()
            _CACHE["data"] = data
        return data

    ids = [str(fid) for _, fid in paired]
    rc, out, err = _run([exe, "dmon", "-e", ",".join(ids), "-c", "1", "-d", "100"],
                        timeout=10)
    text = (out or "") + "\n" + (err or "")
    gpus = _parse_dmon(out, paired) if rc == 0 else []
    if rc != 0 or not gpus:
        err_msg = _friendly_error(text or ("dcgmi 退出码 %s" % rc))
        # dcgmi 装了但主机引擎没起 / 报错时，也尝试 NVML 直采，指标不至于全空
        nv = NVML.sample()
        if nv.get("ready") and nv.get("gpus"):
            data = _nvml_data(nv, "NVML（内置直采；DCGM 未就绪已回退）",
                              dcgm_error=err_msg)
        else:
            data = {"installed": True, "ready": False,
                    "error": err_msg,
                    "gpus": [], "fields": dict(paired), "labels": labels(),
                    "units": units(), "source": "dcgmi", "ts": time.time(),
                    "raw_tail": text.strip()[-400:]}
    else:
        data = {"installed": True, "ready": True, "error": "",
                "gpus": gpus, "fields": dict(paired), "labels": labels(),
                "units": units(), "source": "dcgmi dmon", "ts": time.time()}
    with _LOCK:
        _CACHE["ts"] = time.time()
        _CACHE["data"] = data
    return data


def clear_cache():
    with _LOCK:
        _CACHE["ts"] = 0.0
        _CACHE["data"] = None
        _CAT_CACHE["ts"] = 0.0
        _CAT_CACHE["data"] = None
