"""内嵌 Linux 版 gpustress 的调用封装。

二进制随 hwbox 放在 hwbox/bin/gpustress（源码在 gpustress-linux/）。
界面只通过这里构造 argv、校验参数、解析 --json 结果：不经过 shell，
所有参数都在白名单 / 数值范围内。
"""

import json
import os

from . import collect as COL
from . import tools as TL

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "gpustress")

MODES = [
    {"id": "stress", "name": "算力稳定性烤机",
     "desc": "FP32 / INT64 / 低精度满载 + CPU 逐位校验，看温度、功耗墙与数值错误"},
    {"id": "memtest", "name": "显存坏块校验",
     "desc": "7 种图样全盘写读比对，报坏字数与首个坏字节位置"},
    {"id": "fill", "name": "显存带宽填充",
     "desc": "满带宽写入显存，报告真实写带宽（GB/s）"},
    {"id": "bench", "name": "性能跑分",
     "desc": "记录每轮峰值 FP32 / FP64 / INT64 吞吐，不做校验"},
]
_MODE_IDS = [m["id"] for m in MODES]

LOADS = [
    {"id": "fp32", "name": "FP32", "unit": "TFLOPS"},
    {"id": "fp64", "name": "FP64", "unit": "TFLOPS"},
    {"id": "int64", "name": "INT64", "unit": "GIOPS"},
    {"id": "fp16", "name": "FP16", "unit": "TFLOPS"},
    {"id": "bf16", "name": "BF16", "unit": "TFLOPS"},
    {"id": "tf32", "name": "TF32", "unit": "TFLOPS"},
    {"id": "fp8", "name": "FP8", "unit": "TFLOPS"},
    {"id": "int8", "name": "INT8", "unit": "TOPS"},
    {"id": "int4", "name": "INT4", "unit": "TOPS"},
]
_LOAD_IDS = [x["id"] for x in LOADS]

LIMITS = {
    "seconds_min": 1, "seconds_max": 86400,
    "mem_min": 5, "mem_max": 98,
    "iters_min": 1, "iters_max": 100000,
}

# 退出码非 0 时把 gpustress 的原话翻成人话
_FAIL_PAT = (
    ("cuinit failed", "NVIDIA 驱动不可用（cuInit 失败）：先确认驱动装好、nvidia-smi 能正常列出显卡"),
    ("nvidia driver is not usable", "NVIDIA 驱动不可用：先装好驱动并重启机器"),
    ("no nvidia gpu found", "没有可用的 NVIDIA GPU：驱动起来了但看不到显卡设备"),
    ("cannot query device count", "查询不到 NVIDIA 设备：驱动未就绪或 /dev/nvidia* 不可用"),
    ("out of memory", "显存不足：把显存占用百分比调低后重试"),
)


def demo():
    return os.environ.get("HWBOX_DEMO") == "1"


def bin_path():
    """内置二进制全路径；缺失或不可执行返回空串。"""
    return BIN if os.path.isfile(BIN) and os.access(BIN, os.X_OK) else ""


def driver_ready():
    """返回 (是否可跑, 原因)。演示模式直接放行，方便看界面。"""
    if demo():
        return True, ""
    if TL.ready_ok("NVIDIA 驱动") is False:
        return False, "NVIDIA 驱动没就绪（nvidia-smi 连不上显卡），先按显卡页「GPU 一键就绪」装驱动并重启"
    return True, ""


def mode_name(mode):
    for m in MODES:
        if m["id"] == mode:
            return m["name"]
    return mode


def info():
    path = bin_path()
    ready, why = driver_ready()
    gpus = []
    for i, g in enumerate(COL.gpu_nvidia() or []):
        try:
            idx = int(g.get("index", i))
        except (TypeError, ValueError):
            idx = i
        gpus.append({
            "index": idx,
            "name": g.get("name") or ("GPU %d" % idx),
            "mem": g.get("mem"),
            "temp": g.get("temp"),
            "util": g.get("util"),
        })
    return {
        "available": bool(path),
        "path": path,
        "ready": bool(path and ready),
        "ready_reason": "" if path else "缺少内置 gpustress 二进制（重新打包或执行 gpustress-linux/build.sh）",
        "driver_reason": why,
        "demo": demo(),
        "modes": MODES,
        "loads": LOADS,
        "limits": LIMITS,
        "gpus": gpus,
        "defaults": {
            "mode": "stress", "seconds": 30, "mem": 80,
            "loads": list(_LOAD_IDS),
        },
    }


def _as_int(v, name, lo, hi, default):
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        raise ValueError("%s 必须是整数" % name)
    try:
        if isinstance(v, float) and not v.is_integer():
            raise ValueError
        n = v if isinstance(v, int) else int(str(v).strip())
    except (TypeError, ValueError):
        raise ValueError("%s 必须是整数" % name)
    if n < lo or n > hi:
        raise ValueError("%s 超出范围（%d~%d）" % (name, lo, hi))
    return n


def parse_opts(body):
    """校验前端提交的参数，返回规范化后的 dict；非法值抛 ValueError。"""
    body = body if isinstance(body, dict) else {}
    mode = str(body.get("mode") or "stress").strip()
    if mode not in _MODE_IDS:
        raise ValueError("mode 只能是 %s（Linux 版没有 gfx / Direct3D）" % " / ".join(_MODE_IDS))
    seconds = _as_int(body.get("seconds"), "时长（秒）",
                      LIMITS["seconds_min"], LIMITS["seconds_max"], 30)
    mem = _as_int(body.get("mem"), "显存占用（%）",
                  LIMITS["mem_min"], LIMITS["mem_max"], 80)
    iters = _as_int(body.get("iters"), "iters",
                    LIMITS["iters_min"], LIMITS["iters_max"], None)

    g = body.get("gpu")
    if g is None or g == "" or g == "all":
        gpu = None
    else:
        gpu = _as_int(g, "gpu", 0, 255, None)
        if gpu is None:
            gpu = None

    raw = body.get("loads")
    if raw is None or raw == "":
        loads = list(_LOAD_IDS)
    elif isinstance(raw, str):
        loads = [x.strip() for x in raw.split(",") if x.strip()]
    elif isinstance(raw, (list, tuple)):
        loads = [str(x).strip() for x in raw if str(x).strip()]
    else:
        raise ValueError("loads 必须是数组或逗号分隔字符串")
    bad = [x for x in loads if x not in _LOAD_IDS]
    if bad:
        raise ValueError("未知负载：%s（可选 %s）" % ("、".join(bad), ",".join(_LOAD_IDS)))
    # 去重且保持顺序
    loads = list(dict.fromkeys(loads))
    if not loads:
        raise ValueError("至少选择一项负载")

    return {
        "mode": mode,
        "seconds": seconds,
        "mem": mem,
        "gpu": gpu,
        "loads": loads,
        "iters": iters,
    }


def build_argv(opts, json_path=None):
    """按规范化参数拼 argv（不经 shell）。"""
    argv = [bin_path() or "gpustress",
            "--mode", opts["mode"],
            "-t", str(opts["seconds"]),
            "-m", str(opts["mem"])]
    if opts.get("gpu") is not None:
        argv += ["-g", str(opts["gpu"])]
    # 只有部分勾选才发 --loads；九项全选走默认，让 FP64 按卡自动决定
    if opts["mode"] in ("stress", "bench"):
        loads = opts.get("loads") or []
        if loads and set(loads) != set(_LOAD_IDS):
            argv += ["--loads", ",".join(loads)]
    if opts.get("iters"):
        argv += ["--iters", str(opts["iters"])]
    if json_path:
        argv += ["--json", json_path]
    return argv


def read_result(path):
    """读 gpustress 写出的结果 JSON；读不到/格式不对返回 None。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("gpus"), list):
            return data
    except Exception:
        pass
    return None


def fail_reason(text):
    low = (text or "").lower()
    for pat, msg in _FAIL_PAT:
        if pat in low:
            return msg
    return ""
