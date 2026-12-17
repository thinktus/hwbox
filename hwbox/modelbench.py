"""模型测试：内置零依赖 AI 推理算力基准 / 压力测试 + 本地大模型运行时探测。

分三块：

1. **内置推理算力基准与模型压力测试**（开箱即用，不依赖 numpy / torch）
   用纯 Python 手写一个小多层感知机（MLP）的前向传播当负载，反复跑
   固定大小的矩阵乘加：
     · 短跑基准：单核吞吐（样本/秒）、多核吞吐、单样本延迟、折算 GFLOPS，
       同一套参考基准归一化成 1000 分，和「综合跑分」一个口径
     · 长跑压测：所有核心持续满载推理若干秒，逐秒采样吞吐、温度与占用，
       看长时间满载下会不会因散热/供电而降频、吞吐掉多少
   为什么不用 numpy —— 装了 numpy 的机器跑出来的分不能和没装的比，而且
   hwbox 的原则是「有 python3 就能跑」。纯 Python 的绝对值低（受解释器
   开销限制），但它测的是「这台机器算推理有多快」的相对量，横向对比同一
   负载仍然有意义。

2. **本地大模型运行时探测 + 测速**
   看这台机器有没有 vLLM / llama.cpp / Python 推理库，有就给一条能
   真跑的 token/s 测速，没有就列出安装方式。真跑大模型要模型文件、要
   显存/内存、耗时不可控，所以只在「装了运行时 + 有可用模型」时才提供
   一键测速，其余情况只做探测和指路。

3. **推荐模型 + hf-mirror 模型搜索与一键下载**：清单和搜索结果都走 hf-mirror.com；
   内置流式下载器（纯标准库）支持断点续传、实时速度与停止，下载到 ~/models。
"""

import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from . import VERSION as _PKG_VERSION
from .util import IS_LINUX


# ============================================================
#  一、内置推理算力基准（纯 Python MLP 前向）
# ============================================================
# 一个小 MLP 的形状：输入 512 → 隐藏 256 → 隐藏 128 → 输出 10。
# 每样本的乘加次数（MAC）由相邻层相乘求和得到，用来折算 FLOPs。
LAYERS = [512, 256, 128, 10]

# 归一化基准：单核 / 多核吞吐（样本/秒）。和「综合跑分」一个口径——
# 高性能桌面约 1000 分。实测 16 核 / 32 线程桌面：单核约 640 sps、
# 全核约 6600 sps，取 480 / 4500 作参考，这台机器落在 1000~1500 的
# 「主流偏高性能」区间，和它的 CPU 跑分档位一致。
REF_SINGLE = 480.0
REF_MULTI = 4500.0


def _macs():
    """每样本乘加次数：Σ(第 i 层 × 第 i+1 层)。"""
    return sum(LAYERS[i] * LAYERS[i + 1] for i in range(len(LAYERS) - 1))


def _build_weights():
    """确定性伪随机权重（LCG），保证每次跑的是同一个模型、可比。"""
    ws = []
    seed = 2463534242
    for i in range(len(LAYERS) - 1):
        nin, nout = LAYERS[i], LAYERS[i + 1]
        # 每行一个输出神经元的权重向量，行内按输入顺序
        W = []
        for _ in range(nout):
            row = []
            for _ in range(nin):
                seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
                # 映射到 [-1, 1)
                row.append((seed / 0x3FFFFFFF) - 1.0)
            # 原地缩放成小权重，避免深层激活爆炸（只前向，不训练，够用）
            inv = 1.0 / (nin ** 0.5)
            W.append([v * inv for v in row])
        ws.append(W)
    return ws


def _forward(weights, x):
    """一次前向。返回输出向量。用 map+sum 做点积，比生成器快一截。"""
    from operator import mul
    for W in weights:
        # 每层：out[j] = Σ W[j][i] * x[i]，再过 ReLU
        out = [sum(map(mul, row, x)) for row in W]
        # 最后一层不过激活（logits）
        if W is not weights[-1]:
            out = [v if v > 0.0 else 0.0 for v in out]
        x = out
    return x


# 固定输入向量（与权重同法生成），所有机器跑同一份输入
def _fixed_input():
    seed = 987654321
    x = []
    for _ in range(LAYERS[0]):
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        x.append((seed / 0x3FFFFFFF) - 1.0)
    return x


_WEIGHTS = None
_INPUT = None


def _ensure_model():
    global _WEIGHTS, _INPUT
    if _WEIGHTS is None:
        _WEIGHTS = _build_weights()
        _INPUT = _fixed_input()
    return _WEIGHTS, _INPUT


def bench_single(seconds=1.0, cancel=None):
    """单核推理吞吐（样本/秒）与单样本延迟。"""
    weights, inp = _ensure_model()
    count = 0
    t0 = time.perf_counter()
    while True:
        if cancel and cancel():
            break
        _forward(weights, inp)
        count += 1
        if time.perf_counter() - t0 >= seconds:
            break
    el = max(1e-9, time.perf_counter() - t0)
    sps = count / el
    latency_ms = 1000.0 / sps if sps else 0.0
    return sps, latency_ms


def bench_multi(seconds=1.2, workers=None, cancel=None):
    """多核推理吞吐。用进程并行；返回 (样本/秒, 信息)。"""
    workers = workers or (os.cpu_count() or 1)
    single, _ = bench_single(max(0.3, seconds * 0.6), cancel=cancel)
    if workers <= 1:
        return single, {"mode": "单核", "workers": 1}
    if hasattr(os, "fork") and IS_LINUX:
        try:
            import multiprocessing as mp
            ctx = mp.get_context("fork")
            q = ctx.Queue()

            def _worker(q):
                weights, inp = _ensure_model()
                n = 0
                t0 = time.perf_counter()
                while time.perf_counter() - t0 < seconds:
                    _forward(weights, inp)
                    n += 1
                q.put(n / max(1e-9, time.perf_counter() - t0))

            ps = [ctx.Process(target=_worker, args=(q,)) for _ in range(workers)]
            t0 = time.perf_counter()
            for p in ps:
                p.start()
            total = 0.0
            for _ in ps:
                try:
                    total += q.get(timeout=seconds + 10)
                except Exception:
                    pass
            for p in ps:
                p.join(timeout=2)
            return total, {"mode": "%d 进程并行" % workers, "workers": workers,
                           "elapsed": round(time.perf_counter() - t0, 2)}
        except Exception as e:
            return single * workers * 0.85, {"mode": "估算（%s）" % str(e)[:30],
                                             "workers": workers}
    return single * workers * 0.85, {"mode": "估算", "workers": workers}


def score(single, multi):
    """把吞吐折算成 1000 口径的分。"""
    from operator import mul
    a = single / REF_SINGLE * 1000.0
    b = multi / REF_MULTI * 1000.0
    return {"single": round(a), "multi": round(b),
            "model": round(a * 0.4 + b * 0.6)}


def grade(total, parts=None):
    """模型算力评级。"""
    if total >= 1800:
        return "旗舰", "推理算力在第一梯队，能扛本地大模型实时推理", "ok"
    if total >= 1400:
        return "高性能", "本地中小模型推理、批处理都够用", "ok"
    if total >= 1000:
        return "主流", "跑 7B 级量化模型做轻量问答没问题", "blue"
    if total >= 650:
        return "够用", "适合小模型、embedding、分类类推理", "warn"
    if total >= 300:
        return "入门", "只能跑很小的模型，别指望实时", "warn"
    return "待测", "数据不足", "mute"


def pyenv():
    """跑基准的解释器是哪一份 —— 自带的和系统的，分数不可直接混比。"""
    # 装在 hwbox 自己目录下的解释器就是随包那份（deb: /usr/lib/hwbox/runtime，
    # 源码树: packaging/cache/python-runtime）；其余都算系统里装的那份。
    home = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    prefix = os.path.normpath(sys.prefix or "")
    return {
        "impl": platform.python_implementation(),
        "version": platform.python_version(),
        "bundled": prefix.startswith(os.path.normpath(home) + os.sep),
    }


def info():
    """基准的静态信息，给前端画口径说明用。"""
    macs = _macs()
    return {
        "layers": LAYERS,
        "macs": macs,
        "flops": macs * 2,
        "ref_single": REF_SINGLE,
        "ref_multi": REF_MULTI,
        "cores": os.cpu_count() or 1,
        "python": pyenv(),
    }


def _stress_worker(counter, stop):
    """压测子进程：持续跑前向，每 16 次把计数合并进共享计数器。"""
    weights, inp = _ensure_model()
    n = 0
    while not stop.is_set():
        for _ in range(16):
            if stop.is_set():
                break
            _forward(weights, inp)
            n += 1
        if n:
            with counter.get_lock():
                counter.value += n
            n = 0


def stress(seconds=30, workers=None, cancel=None, on_update=None):
    """模型压力测试：多进程持续满载推理，逐秒采样吞吐 / 温度 / 占用。

    和 bench_multi 的区别是「持续」：跑满用户给的时长，每秒采一格，
    看末段吞吐相对前段掉没掉（热降频 / 供电墙 / 后台抢占），而不是只取
    一个平均吞吐。结果里 samples 是逐秒序列，方便前端画曲线。
    """
    from . import collect as COL

    seconds = max(5, min(600, int(seconds or 30)))
    cores = os.cpu_count() or 1
    workers = int(workers or min(32, cores))
    workers = max(1, min(workers, cores))
    _ensure_model()  # fork 前先建好权重，子进程直接继承，避免每个进程重复构造

    samples = []
    counter = stop = None
    procs = []
    t0 = time.time()
    cancelled = False

    def emit(live=None, partial=True):
        res = {
            "partial": partial, "seconds": seconds, "workers": workers,
            "samples": samples, "live": live or {},
        }
        if partial and on_update:
            try:
                on_update(res)
            except Exception:
                pass
        return res

    try:
        import multiprocessing as mp
        try:
            ctx = mp.get_context("fork")
        except ValueError:
            ctx = mp.get_context()
        counter = ctx.Value("Q", 0)
        stop = ctx.Event()
        for _ in range(workers):
            p = ctx.Process(target=_stress_worker, args=(counter, stop))
            p.daemon = True
            p.start()
            procs.append(p)
    except Exception as e:
        raise RuntimeError("无法启动模型压力测试进程：%s" % str(e)[:120])

    try:
        last_t = 0.0
        last_cnt = 0
        next_tick = 1.0
        emit({"elapsed": 0.0, "sps": 0.0, "temp": COL.cpu_temp(),
              "usage": None, "total": 0})
        while True:
            if cancel and cancel():
                cancelled = True
                break
            el = time.time() - t0
            if el >= seconds:
                break
            time.sleep(min(0.2, max(0.02, seconds - el)))
            el = time.time() - t0
            if el + 0.02 < next_tick:
                continue
            cnt = int(counter.value)
            dt = max(1e-6, el - last_t)
            sps = (cnt - last_cnt) / dt
            temp = COL.cpu_temp()
            usage = COL.cpu_usage()
            rec = {
                "t": round(el, 1),
                "sps": round(sps, 1),
                "temp": round(temp, 1) if temp else None,
                "usage": round(usage, 1) if usage is not None else None,
            }
            samples.append(rec)
            last_t, last_cnt = el, cnt
            next_tick += 1.0
            emit({"elapsed": round(el, 1), "sps": rec["sps"],
                  "temp": rec["temp"], "usage": rec["usage"], "total": cnt})
    finally:
        try:
            if stop is not None:
                stop.set()
        except Exception:
            pass
        for p in procs:
            try:
                p.join(timeout=2)
                if p.is_alive():
                    p.terminate()
            except Exception:
                pass
        for p in procs:
            try:
                p.join(timeout=1)
            except Exception:
                pass

    elapsed = max(0.1, time.time() - t0)
    total = int(counter.value) if counter is not None else 0

    # 去掉第 1 秒的爬坡样本再算统计，否则进程刚起来那一格会把均值拉低
    body = samples[1:] if len(samples) >= 3 else list(samples)
    vals = [s["sps"] for s in body if s["sps"] > 0]
    if len(vals) < 2:
        vals = [s["sps"] for s in samples if s["sps"] > 0]
    sps_avg = sum(vals) / len(vals) if vals else 0.0
    sps_peak = max(vals) if vals else 0.0
    sps_min = min(vals) if vals else 0.0

    first_avg = last_avg = None
    retention = None
    if len(vals) >= 4:
        mid = len(vals) // 2
        first_avg = sum(vals[:mid]) / mid
        last_avg = sum(vals[mid:]) / (len(vals) - mid)
        if first_avg > 0:
            retention = round(last_avg / first_avg * 100.0, 1)

    temps = [s["temp"] for s in samples if s.get("temp")]
    temp_max = round(max(temps), 1) if temps else None
    temp_avg = round(sum(temps) / len(temps), 1) if temps else None
    usages = [s["usage"] for s in samples if s.get("usage") is not None]
    usage_avg = round(sum(usages) / len(usages), 1) if usages else None

    # 结论：先看温度墙，再看末段吞吐保持率，最后看整体波动
    if not vals:
        level, verdict = "mute", "还没采到有效吞吐，压测时间太短或全部被取消了"
    elif temp_max is not None and temp_max >= 90:
        level = "bad"
        verdict = "最高温度 %.0f°C，已经踩到过热降频线" % temp_max
        if retention is not None:
            verdict += "；末段吞吐保持 %.0f%%" % retention
        verdict += "，散热/供电余量不足"
    elif retention is not None and retention < 88:
        level = "warn"
        verdict = ("末段吞吐只剩前段的 %.0f%%（%.0f → %.0f 样本/s），"
                   "可能有热降频或后台抢占" % (retention, first_avg, last_avg))
    elif temp_max is not None and temp_max >= 80:
        level = "warn"
        verdict = "最高温度 %.0f°C，偏高" % temp_max
        if retention is not None:
            verdict += "；吞吐保持 %.0f%%" % retention
    else:
        jitter = ((sps_peak - sps_min) / sps_avg * 100.0) if sps_avg > 0 else 0.0
        level = "ok"
        verdict = "吞吐稳定（波动 %.0f%%）" % jitter
        if retention is not None:
            verdict += "，末段保持 %.0f%%" % retention
        if temp_max is not None:
            verdict += "，最高温度 %.0f°C" % temp_max
        else:
            verdict += "；未读到温度传感器"

    return {
        "seconds": round(elapsed, 1), "workers": workers,
        "samples": samples, "total_samples": total,
        "sps_avg": round(sps_avg, 1), "sps_peak": round(sps_peak, 1),
        "sps_min": round(sps_min, 1), "sps_first": round(first_avg or 0, 1),
        "sps_last": round(last_avg or 0, 1),
        "retention": retention,
        "temp_max": temp_max, "temp_avg": temp_avg,
        "usage_avg": usage_avg,
        "verdict": verdict, "level": level,
        "cancelled": cancelled,
    }


# ============================================================
#  二、本地大模型运行时探测 + 测速
# ============================================================
# 每个运行时的探测方式、版本命令、测速方式、装法。真测 token/s 的只用
# 有稳定命令行 / 本地 HTTP 接口的那两家（vLLM / llama.cpp）；
# 其余只报「装了没 + 怎么用」。
#
# 模型一律不集成；下载、搜索全部直连 hf-mirror.com（国内镜像）。
# 下载器把文件放到 ~/models/<owner>__<仓库名>/，下完本地大模型探测会自动认出来。
_VLLM_API = os.environ.get("HWBOX_VLLM_API", "http://127.0.0.1:8000").rstrip("/")
HF_MIRROR = "https://hf-mirror.com"
MODEL_DIR = "~/models"


def _run(argv, timeout=8, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           env=env)
        return r.returncode, (r.stdout or ""), (r.stderr or "")
    except Exception as e:
        return -1, "", str(e)


def _run_poll(argv, timeout, cancel=None, env_extra=None):
    """跑一个可能较久的命令，期间响应取消。返回 (rc, out, err)，rc=-9 取消、-2 超时。"""
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, errors="replace", env=env)
    except Exception as e:
        return -1, "", str(e)
    t0 = time.time()
    while True:
        if p.poll() is not None:
            out, err = p.communicate()
            return p.returncode, (out or ""), (err or "")
        if cancel and cancel():
            p.terminate()
            try:
                out, err = p.communicate(timeout=4)
            except Exception:
                p.kill()
                out, err = "", ""
            return -9, (out or ""), (err or "")
        if time.time() - t0 > timeout:
            try:
                p.kill()
                p.communicate(timeout=4)
            except Exception:
                pass
            return -2, "", "超时（%d 秒）" % int(timeout)
        time.sleep(0.2)


def _pkg_version(name):
    """pip 包的版本号；没装返回空串（不 import，避免拖起 torch）。"""
    try:
        import importlib.metadata as im
        return im.version(name)
    except Exception:
        return ""


_VLLM_PY = None


def vllm_python():
    """哪个解释器里有 vllm 模块。

    自带解释器的 site-packages 是空的（装包时裁掉了），vllm 装在系统 python 或
    venv 里，所以 `sys.executable -m vllm` 会 ModuleNotFoundError。这里找出真正
    装了 vllm 的那个解释器，找不到返回空串。结果缓存，import vllm 很贵。
    """
    global _VLLM_PY
    if _VLLM_PY is not None:
        return _VLLM_PY
    _VLLM_PY = ""
    cands = [sys.executable, shutil.which("python3"),
             "/usr/bin/python3", "/usr/local/bin/python3"]
    for py in cands:
        if not py:
            continue
        if os.path.normpath(py) == os.path.normpath(sys.executable or ""):
            ok = _has_module("vllm")
        else:
            rc, _o, _e = _run([py, "-c", "import vllm"], timeout=20)
            ok = rc == 0
        if ok:
            _VLLM_PY = py
            break
    return _VLLM_PY


def _has_module(name):
    try:
        import importlib.util as iu
        return bool(iu.find_spec(name))
    except Exception:
        return False


_PY_LIB_PROBE = (("torch", "PyTorch"), ("transformers", "Transformers"),
                 ("onnxruntime", "ONNX Runtime"))


def _python_libs():
    """探测本机 Python 推理库：当前解释器找不到时，再问系统 python3。

    正式安装后 hwbox 跑在自带 CPython 上，它的 site-packages 是空的，
    系统 pip 装的 torch / transformers / onnxruntime 在当前解释器里看不见。
    这里只调 importlib.util.find_spec（不 import 大包），几毫秒就能问完。
    """
    names = set()
    try:
        import importlib.util as iu
        for mod, _ in _PY_LIB_PROBE:
            try:
                if iu.find_spec(mod):
                    names.add(mod)
            except Exception:
                pass
    except Exception:
        pass
    if len(names) < len(_PY_LIB_PROBE):
        code = ("import importlib.util as u, json;"
                "print(json.dumps([m for m, _ in %r if u.find_spec(m)]))"
                % (_PY_LIB_PROBE,))
        cands = [shutil.which("python3"), "/usr/bin/python3", "/usr/local/bin/python3"]
        seen = {os.path.realpath(sys.executable or "")}
        for py in cands:
            if not py:
                continue
            rp = os.path.realpath(py)
            if rp in seen:
                continue
            seen.add(rp)
            rc, out, _err = _run([py, "-c", code], timeout=6)
            if rc != 0:
                continue
            try:
                mods = json.loads((out or "").strip().splitlines()[-1])
            except Exception:
                continue
            for mod in (mods if isinstance(mods, list) else []):
                names.add(mod)
            if len(names) >= len(_PY_LIB_PROBE):
                break
    return [label for mod, label in _PY_LIB_PROBE if mod in names]


def _gpu_accel():
    """GPU 加速可用性：'nvidia' / 'amd' / ''。nvidia-smi 真能列出卡才算数。"""
    smi = shutil.which("nvidia-smi")
    if smi:
        rc, out, _ = _run([smi, "-L"], timeout=5)
        if rc == 0 and "GPU" in (out or ""):
            return "nvidia"
    if os.path.exists("/dev/kfd"):
        return "amd"
    return ""


def _free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _vllm_server():
    """本机是否已有 vLLM（或其它 OpenAI 兼容）服务在跑。返回 (base, [模型 id]) 或 None。"""
    try:
        with urllib.request.urlopen(_VLLM_API + "/v1/models", timeout=2) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        ids = [m.get("id") for m in (d.get("data") or []) if m.get("id")]
        return _VLLM_API, ids
    except Exception:
        return None


def _vllm_gen(base, model_id, prompt, max_tokens, timeout=300):
    """打一次 OpenAI 兼容接口，返回 (生成 token 数, 耗时秒)。"""
    body = json.dumps({
        "model": model_id, "prompt": prompt, "max_tokens": max_tokens,
        "temperature": 0.7, "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/v1/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    el = time.perf_counter() - t0
    n = int(((d.get("usage") or {}).get("completion_tokens") or 0))
    return n, el


def _is_later_split(fname):
    """分卷 gguf 的后续卷（xxx-00002-of-00004.gguf）不单独当模型列出来。"""
    low = fname.lower()
    i = low.find("-of-")
    if i < 0:
        return False
    j = low.rfind("-", 0, i)
    if j < 0:
        return False
    num = low[j + 1:i]
    return num.isdigit() and int(num) > 1


def _walk_gguf(root, max_depth, found, limit=12):
    root_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        d = dirpath.rstrip(os.sep).count(os.sep) - root_depth
        if d >= max_depth:
            dirnames[:] = []
        else:
            dirnames[:] = [x for x in dirnames if not x.startswith(".")]
        for name in filenames:
            if not name.lower().endswith(".gguf") or _is_later_split(name):
                continue
            found.append(os.path.join(dirpath, name))
            if len(found) >= limit:
                return


def _find_gguf():
    """在常见目录里找 .gguf 模型文件（给 llama.cpp 用）。"""
    home = os.path.expanduser("~")
    found = []
    for root, depth in ((os.path.join(home, "models"), 2),
                        (os.path.join(home, "Models"), 2),
                        (os.path.join(home, ".cache", "llama.cpp"), 1),
                        ("/usr/share/llama.cpp", 1),
                        (os.path.join(home, "Downloads"), 1)):
        if os.path.isdir(root):
            _walk_gguf(root, depth, found)
            if len(found) >= 12:
                break
    # HF 缓存里的 snapshots（hf download 没写 --local-dir 时会落在这）
    hub = os.path.join(home, ".cache", "huggingface", "hub")
    if len(found) < 12 and os.path.isdir(hub):
        try:
            for name in sorted(os.listdir(hub)):
                if not name.startswith("models--"):
                    continue
                snap = os.path.join(hub, name, "snapshots")
                if not os.path.isdir(snap):
                    continue
                for sha in sorted(os.listdir(snap)):
                    _walk_gguf(os.path.join(snap, sha), 1, found)
                    if len(found) >= 12:
                        break
                if len(found) >= 12:
                    break
        except OSError:
            pass
    # 兜底：直接丢在家目录顶层的
    if len(found) < 12 and os.path.isdir(home):
        try:
            for name in sorted(os.listdir(home)):
                p = os.path.join(home, name)
                if name.lower().endswith(".gguf") and os.path.isfile(p):
                    found.append(p)
        except OSError:
            pass
    uniq, seen = [], set()
    for p in found:
        rp = os.path.realpath(p)
        if rp in seen:
            continue
        seen.add(rp)
        uniq.append(p)
    uniq.sort(key=lambda p: -_size(p))
    return uniq[:12]


def _size_dir(path):
    total = 0
    try:
        for n in os.listdir(path):
            total += _size(os.path.join(path, n))
    except OSError:
        pass
    return total


def _looks_like_model_dir(p):
    """vLLM 能直接加载的目录：有 config.json，且有 safetensors / bin 权重。"""
    try:
        names = os.listdir(p)
    except OSError:
        return False
    if "config.json" not in names:
        return False
    return any(n.endswith((".safetensors", ".bin")) for n in names)


def _find_vllm_models(limit=10):
    """找 vLLM 能直接加载的本地模型目录：~/models 下的子目录 + HF 缓存。"""
    home = os.path.expanduser("~")
    found, seen = [], set()

    def add(name, path):
        rp = os.path.realpath(path)
        if rp in seen:
            return
        seen.add(rp)
        found.append({"name": name, "path": path, "size": _size_dir(path)})

    for root in (os.path.join(home, "models"), os.path.join(home, "Models"),
                 "/data/models"):
        if not os.path.isdir(root):
            continue
        try:
            for name in sorted(os.listdir(root)):
                p = os.path.join(root, name)
                if os.path.isdir(p) and _looks_like_model_dir(p):
                    add(os.path.basename(p.rstrip("/")), p)
                    if len(found) >= limit:
                        return found
        except OSError:
            continue

    hub = os.path.join(home, ".cache", "huggingface", "hub")
    if os.path.isdir(hub) and len(found) < limit:
        try:
            for name in sorted(os.listdir(hub)):
                if not name.startswith("models--"):
                    continue
                repo = name[len("models--"):].replace("--", "/", 1)
                snap = os.path.join(hub, name, "snapshots")
                if not os.path.isdir(snap):
                    continue
                for sha in sorted(os.listdir(snap)):
                    p = os.path.join(snap, sha)
                    if _looks_like_model_dir(p):
                        add(repo, p)
                        break
                if len(found) >= limit:
                    break
        except OSError:
            pass
    return found


def _llama_version(binpath):
    _, out, err = _run([binpath, "--version"], timeout=6)
    txt = ((out or "") + "\n" + (err or "")).strip()
    for line in txt.splitlines():
        s = line.strip()
        if "version" in s.lower():
            # llama.cpp 输出形如 "version: 5321 (abcdef0)"，只留版本号和提交
            return (s.split(":", 1)[1].strip() if ":" in s else s)[:60]
    return txt.splitlines()[0][:60] if txt else ""


def detect_llm():
    """探测本地大模型运行时，返回列表（每项含装了没、版本、测速就绪否、装法）。"""
    runtimes = []
    accel = _gpu_accel()

    # ---- vLLM ----
    vbin = shutil.which("vllm")
    vmod = _has_module("vllm")
    vpy = "" if (vbin or vmod) else vllm_python()   # 只有前两条都不成立才去翻别的解释器
    vinst = bool(vbin or vmod or vpy)
    vver = _pkg_version("vllm") if vinst else ""
    if vinst and not vver and vbin:
        # 不在当前 python 的 site-packages 里（venv / pipx）：问 CLI 要版本
        _, out, err = _run([vbin, "--version"], timeout=8)
        txt = ((out or "") + "\n" + (err or "")).strip()
        vver = txt.splitlines()[0].replace("vllm", "").strip()[:24] if txt else ""
    srv = _vllm_server() if vinst else None
    vmodels = []
    if srv:
        vmodels = [{"name": mid, "path": mid} for mid in srv[1]]
    if vinst:
        have = {m["name"] for m in vmodels}
        for m in _find_vllm_models():
            if m["name"] not in have:
                vmodels.append(m)
    if not vinst:
        vneed = ""
        vhowto = "pip install vllm（需要 NVIDIA / AMD 显卡与匹配驱动）"
    elif not accel:
        vneed = "可用 GPU（vLLM 主要跑 NVIDIA / AMD 显卡）"
        vhowto = "已装 vLLM，但没探到可用 GPU；仍可手填模型试 CPU 后端，会非常慢"
    elif srv and srv[1]:
        vneed = ""
        vhowto = "检测到运行中的 vLLM 服务（%s），点「测 token/s」直接打它的 OpenAI 接口" % srv[0]
    elif vmodels:
        vneed = ""
        vhowto = "点「测 token/s」会起一个临时 vllm serve 加载模型，生成 200 token 后自动关掉"
    else:
        vneed = "模型（在下方搜索或清单下载，或手填目录 / 仓库名）"
        vhowto = "先下模型，或在模型框里填本地目录 / HF 仓库名（仓库名会走 hf-mirror 拉取）"
    runtimes.append({
        "id": "vllm", "name": "vLLM", "installed": vinst,
        "path": vbin or "", "version": ("v" + vver) if vver else "",
        "models": vmodels,
        "speed_ready": bool(vinst and accel and (srv or vmodels)),
        "can_speed": True,
        "need": vneed,
        "howto": vhowto,
        "install": "pip install vllm",
        "run_cmd": "vllm serve ~/models/Qwen__Qwen2.5-7B-Instruct --port 8000",
        "model_hint": "模型目录或 HF 仓库名，如 ~/models/Qwen__Qwen2.5-7B-Instruct",
        "note": "GPU 上的高吞吐推理服务，OpenAI 兼容接口；适合批量 / 服务化",
    })

    # ---- llama.cpp ----
    lbench = shutil.which("llama-bench")
    lcli = (shutil.which("llama-cli") or shutil.which("llama-server")
            or shutil.which("main"))
    lc = lcli or lbench
    gguf = _find_gguf() if lc else []
    lver = _llama_version(lc) if lc else ""
    if not lc:
        lneed, lhowto = "", "下 Releases 预编译包，或按「复制安装」里的命令自己编译"
    elif not lbench:
        lneed = "llama-bench（随 llama.cpp 一起发布，预编译包 / 完整编译才有）"
        lhowto = "已有 llama.cpp 但没找到 llama-bench，测速用不了；补装完整包即可"
    elif not gguf:
        lneed = ".gguf 模型（在下方搜索 / 清单下载，会放到 ~/models）"
        lhowto = "把 .gguf 放到 ~/models 或 ~/Downloads 会自动认出来；也可手填绝对路径"
    else:
        lneed = ""
        lhowto = "点「测 token/s」用 llama-bench 测 tg128（只测生成，128 token）"
    runtimes.append({
        "id": "llama.cpp", "name": "llama.cpp", "installed": bool(lc),
        "path": lc or "", "version": lver,
        "models": [{"name": os.path.basename(g), "path": g, "size": _size(g)}
                   for g in gguf],
        "speed_ready": bool(lbench and gguf),
        "can_speed": True,
        "need": lneed,
        "howto": lhowto,
        "install": ("git clone https://github.com/ggml-org/llama.cpp && cd llama.cpp "
                    "&& cmake -B build -DGGML_CUDA=ON && cmake --build build -j"),
        "run_cmd": (("llama-bench -m %s -p 0 -n 128" % gguf[0]) if gguf
                    else "llama-cli -m ~/models/model.gguf"),
        "model_hint": ".gguf 文件路径，或 ~/models 下的文件名",
        "note": "C/C++ 推理引擎，GGUF 单文件；CPU / NVIDIA / AMD / Apple 后端都行"
                "（NVIDIA 编译加 -DGGML_CUDA=ON，纯 CPU 去掉该参数）",
    })

    # ---- Python 推理库 ----
    pylibs = _python_libs()
    runtimes.append({
        "id": "python", "name": "Python 推理库", "installed": bool(pylibs),
        "path": "", "version": "、".join(pylibs) if pylibs else "",
        "models": [],
        "speed_ready": False, "can_speed": False,
        "need": "模型脚本" if pylibs else "",
        "howto": ("装了 " + "、".join(pylibs) + "，写脚本加载模型即可；"
                  "hwbox 不代跑任意脚本") if pylibs else "pip install torch transformers onnxruntime",
        "install": "pip install torch transformers onnxruntime",
        "run_cmd": "", "model_hint": "",
        "note": "生态最全，但要自己写加载/推理脚本",
    })

    return runtimes


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


_PROMPT = ("Write a factual paragraph about why the sky is blue, "
           "around 120 words.")


def _llama_tps(text):
    """从 llama-bench 输出里取生成速度（tokens/s）：先试 JSON，再退回文本表。"""
    s = (text or "").strip()
    i, j = s.find("["), s.rfind("]")
    if 0 <= i < j:
        try:
            data = json.loads(s[i:j + 1])
            for row in (data if isinstance(data, list) else [data]):
                if not isinstance(row, dict):
                    continue
                test = str(row.get("test") or "")
                if "tg" not in test and "gen" not in test:
                    continue
                for k in ("avg_ts", "t/s", "ts", "tokens_per_second"):
                    v = row.get(k)
                    if isinstance(v, (int, float)) and v > 0:
                        return float(v)
                for k, v in row.items():
                    if isinstance(v, (int, float)) and "ts" in k.lower() and v > 0:
                        return float(v)
        except Exception:
            pass
    # 文本表：| ... | tg128 | 42.10 ± 0.25 | —— 取含 tg128 那行最后一格的第一个数
    for line in s.splitlines():
        if "tg128" not in line:
            continue
        cells = [c.strip() for c in line.split("|") if c.strip()]
        if not cells:
            continue
        for tok in cells[-1].replace("±", " ").split():
            try:
                v = float(tok)
                if v > 0:
                    return v
            except ValueError:
                continue
    return None


def _llama_speed(model, cancel=None, on_progress=None):
    lbench = shutil.which("llama-bench")
    if not lbench:
        return {"error": "没找到 llama-bench——装 llama.cpp 的预编译包（或完整编译）才有它"}
    cands = _find_gguf()
    if not model:
        if not cands:
            return {"error": "没有 .gguf 模型：在模型框填路径，或在下方搜索 / 清单一键下载到 ~/models"}
        m = cands[0]
    else:
        m = os.path.expanduser(model.strip())
        if not os.path.exists(m):
            # 允许只写文件名：按已找到的清单里对一下
            base = os.path.basename(m)
            hit = [g for g in cands if os.path.basename(g) == base]
            if not hit:
                return {"error": "找不到模型文件：%s（.gguf 放到 ~/models，或用绝对路径）" % m}
            m = hit[0]
    if on_progress:
        on_progress("llama-bench 正在测 %s（tg128，128 token）…" % os.path.basename(m))
    rc, out, err = _run_poll([lbench, "-m", m, "-p", "0", "-n", "128", "-r", "1",
                              "-o", "json"], timeout=600, cancel=cancel)
    text = (out or "") + "\n" + (err or "")
    tps = _llama_tps(text) if rc == 0 else None
    if tps is None:
        if cancel and cancel():
            return {"error": "已取消"}
        # 老版本 llama-bench 不认 -o json：退回默认文本表再跑一次
        rc, out, err = _run_poll([lbench, "-m", m, "-p", "0", "-n", "128", "-r", "1"],
                                 timeout=600, cancel=cancel)
        text = (out or "") + "\n" + (err or "")
        tps = _llama_tps(text)
    if tps is None:
        if rc == -9:
            return {"error": "已取消"}
        return {"error": "没能从 llama-bench 输出解析出 tokens/s（退出码 %s）：%s"
                         % (rc, text.strip()[-200:]), "raw": text[-800:]}
    return {"runtime": "llama.cpp", "model": os.path.basename(m), "tokens": 128,
            "tokens_per_s": round(tps, 2), "mode": "llama-bench（tg128）"}


def _vllm_speed(model=None, cancel=None, on_progress=None):
    vbin = shutil.which("vllm")
    vmod = _has_module("vllm")
    if not (vbin or vmod):
        return {"error": "没装 vLLM：pip install vllm（需要 NVIDIA / AMD GPU 与驱动）"}

    # 1) 本机已有 vLLM 服务在跑：直接打它的 OpenAI 接口，最快
    srv = _vllm_server()
    if srv and srv[1]:
        base, ids = srv
        if model and model not in ids and ("/" in model or os.path.exists(
                os.path.expanduser(model))):
            return {"error": "端口 %s 上已有 vLLM 服务在跑（模型：%s）；测别的模型请先停掉它，"
                             "或把模型框留空测正在跑的这个" % (base, "、".join(ids))}
        mid = model if (model and model in ids) else ids[0]
        if on_progress:
            on_progress("复用运行中的 vLLM 服务（%s，模型 %s）…" % (base, mid))
        try:
            _vllm_gen(base, mid, _PROMPT, 1, timeout=120)   # 预热
            n, el = _vllm_gen(base, mid, _PROMPT, 200, timeout=300)
        except Exception as e:
            return {"error": "调用 vLLM 接口失败：%s" % str(e)[:160]}
        tps = (n / el) if el > 0 else 0
        return {"runtime": "vllm", "model": mid, "tokens": n,
                "tokens_per_s": round(tps, 2), "gen_s": round(el, 2),
                "mode": "复用运行中的服务（%s）" % base}

    # 2) 没在跑：自己起一个临时 vllm serve，测完关掉
    if not model:
        cands = _find_vllm_models()
        if not cands:
            return {"error": "没有可用模型：在模型框填目录 / HF 仓库名，或在下方搜索 / 清单一键下载"}
        model = cands[0]["path"]
    model = os.path.expanduser(model.strip())
    port = _free_port()
    base = "http://127.0.0.1:%d" % port
    if vbin:
        argv = [vbin, "serve", model, "--host", "127.0.0.1", "--port", str(port),
                "--max-model-len", "2048"]
    else:
        # 自带解释器里没有 vllm：用真正装了它的那个 python3
        py = vllm_python() or sys.executable
        argv = [py, "-m", "vllm.entrypoints.openai.api_server",
                "--model", model, "--host", "127.0.0.1", "--port", str(port),
                "--max-model-len", "2048"]
    env = dict(os.environ)
    env.setdefault("HF_ENDPOINT", HF_MIRROR)     # 传 HF 仓库名时也走国内镜像
    env.setdefault("VLLM_NO_USAGE_STATS", "1")
    env.setdefault("DO_NOT_TRACK", "1")
    try:
        logf = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    except Exception as e:
        return {"error": "建临时日志失败：%s" % str(e)[:100]}

    def tail(n=500):
        try:
            logf.flush()
            logf.seek(0)
            return logf.read()[-n:]
        except Exception:
            return ""

    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=logf,
                                stderr=subprocess.STDOUT, env=env)
    except Exception as e:
        logf.close()
        return {"error": "启动 vllm 失败：%s" % str(e)[:140]}

    if on_progress:
        on_progress("正在启动 vLLM 并加载模型 %s …" % os.path.basename(model.rstrip("/")))
    t0 = time.time()
    try:
        ids = []
        while True:
            if cancel and cancel():
                return {"error": "已取消"}
            if proc.poll() is not None:
                return {"error": "vLLM 启动后退出（退出码 %s）：%s"
                                 % (proc.returncode, tail(400).strip()[-300:])}
            try:
                with urllib.request.urlopen(base + "/v1/models", timeout=1.5) as r:
                    d = json.loads(r.read().decode("utf-8", "replace"))
                ids = [m.get("id") for m in (d.get("data") or []) if m.get("id")]
                if ids:
                    break
            except Exception:
                pass
            waited = time.time() - t0
            if waited > 240:
                return {"error": "等 vLLM 就绪超时（240 秒）：%s" % tail(400).strip()[-250:]}
            if on_progress and int(waited) % 5 == 0:
                on_progress("vLLM 正在加载模型… 已等 %d 秒" % int(waited))
            time.sleep(1.0)
        mid = ids[0]
        load_s = time.time() - t0
        if on_progress:
            on_progress("模型就绪（加载 %d 秒），生成 200 token 测速…" % int(load_s))
        try:
            _vllm_gen(base, mid, _PROMPT, 1, timeout=120)   # 预热
            n, el = _vllm_gen(base, mid, _PROMPT, 200, timeout=300)
        except Exception as e:
            return {"error": "vLLM 生成失败：%s" % str(e)[:160]}
        tps = (n / el) if el > 0 else 0
        return {"runtime": "vllm", "model": os.path.basename(model.rstrip("/")) or model,
                "tokens": n, "tokens_per_s": round(tps, 2), "gen_s": round(el, 2),
                "load_s": round(load_s, 1), "mode": "临时 vllm serve（测完已关闭）"}
    finally:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except Exception:
                    proc.kill()
        except Exception:
            pass
        try:
            logf.close()
        except Exception:
            pass


def llm_speed(runtime, model=None, cancel=None, on_progress=None):
    """实测 token/s：llama.cpp（llama-bench）/ vLLM（OpenAI 接口）。"""
    if runtime == "llama.cpp":
        return _llama_speed(model, cancel=cancel, on_progress=on_progress)

    if runtime == "vllm":
        return _vllm_speed(model, cancel=cancel, on_progress=on_progress)

    return {"error": "这个运行时暂不支持一键测速：%s" % runtime}


# ============================================================
#  三、推荐模型清单（全部指向 hf-mirror.com）
# ============================================================
HF_CLI = 'pip install -U "huggingface_hub[cli]"'


def downloads():
    """推荐模型：按档位给出 hf-mirror 链接与现成下载命令。

    界面上的「下载」按钮直接调 download() 一键下到 ~/models；cmd 字段保留给
    终端用户复制；所有地址都指向 hf-mirror.com（国内直连）。
    """

    def gguf(name, repo, fname, size, note, tier):
        return {
            "runtime": "llama.cpp", "kind": "GGUF", "name": name, "repo": repo,
            "file": fname, "size": size, "note": note, "tier": tier,
            "url": "%s/%s" % (HF_MIRROR, repo),
            "cmd": "HF_ENDPOINT=%s hf download %s %s --local-dir ~/models/%s"
                   % (HF_MIRROR, repo, fname, repo.replace("/", "__", 1)),
        }

    def full(name, repo, size, note, tier):
        return {
            "runtime": "vLLM", "kind": "safetensors", "name": name, "repo": repo,
            "file": "", "size": size, "note": note, "tier": tier,
            "url": "%s/%s" % (HF_MIRROR, repo),
            "cmd": "HF_ENDPOINT=%s hf download %s --local-dir ~/models/%s"
                   % (HF_MIRROR, repo, repo.replace("/", "__", 1)),
        }

    return [
        gguf("Qwen2.5-1.5B-Instruct", "Qwen/Qwen2.5-1.5B-Instruct-GGUF",
             "qwen2.5-1.5b-instruct-q4_k_m.gguf", "约 1.1 GB",
             "最小一档，纯 CPU 也能流畅对话，适合先把流程跑通", "入门"),
        gguf("Qwen2.5-3B-Instruct", "Qwen/Qwen2.5-3B-Instruct-GGUF",
             "qwen2.5-3b-instruct-q4_k_m.gguf", "约 2.0 GB",
             "CPU / 入门独显都合适，日常问答够用", "够用"),
        gguf("Qwen2.5-7B-Instruct", "bartowski/Qwen2.5-7B-Instruct-GGUF",
             "Qwen2.5-7B-Instruct-Q4_K_M.gguf", "约 4.7 GB",
             "主流档，质量明显更好；建议 8 GB+ 显存或 16 GB+ 内存", "主流"),
        full("Qwen2.5-1.5B-Instruct", "Qwen/Qwen2.5-1.5B-Instruct", "约 3 GB",
             "vLLM 最小档，小显存卡（4–6 GB）也能起服务", "入门"),
        full("Qwen2.5-7B-Instruct", "Qwen/Qwen2.5-7B-Instruct", "约 15 GB",
             "vLLM 主流档，bf16 需要 16 GB+ 显存；显存小可换 AWQ / GPTQ 量化版", "主流"),
        full("Qwen2.5-14B-Instruct", "Qwen/Qwen2.5-14B-Instruct", "约 28 GB",
             "vLLM 高配档，24 GB 显存（4090 / 3090 / A5000 级）", "高配"),
    ]


# ============================================================
#  四、hf-mirror 搜索 + 一键下载
# ============================================================
# 只用标准库，不依赖 huggingface_hub / pip；搜索走 hf-mirror 的 /api/models，
# 文件列表走 /api/models/<repo>/tree/main?recursive=true，下载走
# https://hf-mirror.com/<repo>/resolve/main/<file>（LFS 文件支持 Range 续传）。
_HF_UA = "hwbox/" + _PKG_VERSION
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


def _models_root():
    return os.path.expanduser(MODEL_DIR)


def _disp_path(path):
    """家目录下显示成 ~/...，其它路径原样返回。"""
    home = os.path.expanduser("~")
    try:
        rel = os.path.relpath(path, home)
    except ValueError:
        return path
    if rel == ".":
        return "~"
    if rel.startswith(".."):
        return path
    return "~/" + rel.replace(os.sep, "/")


def check_repo(repo):
    """校验 HF 仓库名（owner/name），不合法抛 ValueError。"""
    repo = (repo or "").strip()
    if not _REPO_RE.match(repo):
        raise ValueError("仓库名不合法，应为 owner/name，例如 Qwen/Qwen2.5-1.5B-Instruct")
    return repo


def _safe_relpath(path):
    """校验仓库内相对路径：不能是绝对路径，不能含 ..。"""
    if not isinstance(path, str):
        raise ValueError("文件名必须是字符串")
    if "\x00" in path:
        raise ValueError("文件名含非法字符")
    p = path.replace("\\", "/").strip()
    if not p or p.startswith("/"):
        raise ValueError("文件名不合法：%r" % (path,))
    parts = p.split("/")
    if any(x in ("", ".", "..") for x in parts):
        raise ValueError("文件名含非法路径：%s" % path)
    return "/".join(parts)


def _next_link(url, headers):
    """从 Link 响应头里取 rel="next" 的下一页地址，并限制在 hf-mirror 的 /api/ 内。"""
    raw = (headers.get("Link") if headers else "") or ""
    nxt = ""
    for href, attrs in re.findall(r"<([^>]+)>([^,]*)", raw):
        if re.search(r'rel\s*=\s*"?next"?', attrs, re.I):
            nxt = href.strip()
            break
    if not nxt:
        return ""
    base = urllib.parse.urlparse(HF_MIRROR)
    p = urllib.parse.urlparse(nxt)
    if p.netloc in ("huggingface.co", "www.huggingface.co"):
        nxt = urllib.parse.urlunparse(
            (base.scheme, base.netloc, p.path, p.params, p.query, ""))
        p = urllib.parse.urlparse(nxt)
    if p.scheme != base.scheme or p.netloc != base.netloc \
            or not p.path.startswith("/api/"):
        return ""
    return nxt


def _cursor_of(url):
    """从下一页 URL 的查询串里取 cursor；手工拆串，避免 + 被当成空格。"""
    query = urllib.parse.urlparse(url).query
    m = re.search(r"(?:^|&)cursor=([^&]+)", query)
    return urllib.parse.unquote(m.group(1)) if m else ""


def _hf_fetch(url, timeout=20, tries=3):
    """GET JSON；对 429 / 502 / 503 与瞬时断网做短重试，返回 (数据, 响应头)。"""
    req_headers = {"User-Agent": _HF_UA, "Accept": "application/json"}
    last = ""
    for attempt in range(tries):
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                headers = r.headers
            try:
                return json.loads(raw.decode("utf-8", "replace")), headers
            except Exception:
                raise RuntimeError("hf-mirror 返回的不是合法 JSON")
        except urllib.error.HTTPError as e:
            last = "HTTP %s（%s）" % (e.code, e.reason)
            if e.code == 404:
                raise RuntimeError("hf-mirror 上找不到对应仓库或文件（HTTP 404）")
            if e.code in (429, 502, 503, 504) and attempt < tries - 1:
                delay = 1.2 * (attempt + 1)
                ra = (e.headers.get("Retry-After") if e.headers else "") or ""
                try:
                    delay = max(delay, min(5.0, float(ra.strip())))
                except ValueError:
                    pass
                time.sleep(delay)
                continue
            raise RuntimeError("hf-mirror 返回 %s" % last)
        except urllib.error.URLError as e:
            last = str(e.reason)
            if attempt < tries - 1:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise RuntimeError("连不上 hf-mirror：%s" % last)
        except RuntimeError:
            raise
        except Exception as e:
            last = str(e)
            if attempt < tries - 1:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise RuntimeError("访问 hf-mirror 失败：%s" % last)
    raise RuntimeError("访问 hf-mirror 失败：%s" % last)


def _hf_json(url, timeout=20, tries=3):
    """GET JSON，只返回数据本体（不需要翻页头时用）。"""
    data, _ = _hf_fetch(url, timeout=timeout, tries=tries)
    return data


def _fmt_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.0f %s" if unit == "B" else "%.1f %s") % (n, unit)
        n /= 1024.0
    return "%.1f TB" % n


def hf_search(query="", limit=24, cursor=""):
    """搜索 hf-mirror 上的全部模型（走官方 /api/models?search=，按下载量排序）。

    返回 {"query", "items", "next"}；next 非空时，把它作为 cursor 再调一次即可翻页。
    """
    q = (query or "").strip()[:120]
    try:
        limit = int(limit or 24)
    except (TypeError, ValueError):
        raise ValueError("limit 必须是整数")
    limit = max(1, min(50, limit))
    cursor = (cursor or "").strip()
    if len(cursor) > 4096 or any(ord(c) < 32 for c in cursor):
        raise ValueError("cursor 不合法")
    params = {"limit": limit, "sort": "downloads", "direction": -1}
    if q:
        params["search"] = q
    if cursor:
        params["cursor"] = cursor
    url = HF_MIRROR + "/api/models?" + urllib.parse.urlencode(params)
    arr, headers = _hf_fetch(url)
    if not isinstance(arr, list):
        raise RuntimeError("hf-mirror 搜索结果格式异常")
    items = []
    for m in arr:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        tags = [t for t in (m.get("tags") or []) if isinstance(t, str)]
        items.append({
            "id": m["id"],
            "downloads": int(m.get("downloads") or 0),
            "likes": int(m.get("likes") or 0),
            "pipeline_tag": m.get("pipeline_tag") or m.get("library_name") or "",
            "tags": tags[:8],
            "gguf": any(t.lower() == "gguf" for t in tags),
            "url": "%s/%s" % (HF_MIRROR, urllib.parse.quote(m["id"], safe="/")),
        })
    nxt = _next_link(url, headers)
    return {"query": q, "items": items, "next": _cursor_of(nxt) if nxt else ""}


_HF_FILES_CACHE = {}
_HF_FILES_TTL = 300.0
_HF_TREE_MAX_PAGES = 50


def hf_files(repo, fresh=False):
    """列出仓库 main 分支的全部文件与大小（按体积从大到小）。"""
    repo = check_repo(repo)
    now = time.time()
    hit = _HF_FILES_CACHE.get(repo)
    if hit and not fresh and now - hit[0] < _HF_FILES_TTL:
        return hit[1]
    url = "%s/api/models/%s/tree/main?recursive=true&limit=1000" % (
        HF_MIRROR, urllib.parse.quote(repo, safe="/"))
    files = []
    seen_pages = 0
    while url:
        seen_pages += 1
        if seen_pages > _HF_TREE_MAX_PAGES:
            raise RuntimeError("仓库文件太多（超过 %d 页），超出可处理上限"
                               % _HF_TREE_MAX_PAGES)
        arr, headers = _hf_fetch(url)
        if isinstance(arr, list):
            for e in arr:
                if not isinstance(e, dict) or e.get("type") not in (None, "file"):
                    continue
                p = e.get("path") or e.get("rfilename")
                if not p or p == ".gitattributes":
                    continue
                lfs = e.get("lfs") if isinstance(e.get("lfs"), dict) else None
                size = e.get("size")
                if size is None and lfs:
                    size = lfs.get("size")
                try:
                    size = int(size or 0)
                except (TypeError, ValueError):
                    size = 0
                sha = ""
                if lfs:
                    oid = str(lfs.get("oid") or "").strip().lower()
                    if re.fullmatch(r"[0-9a-f]{64}", oid):
                        sha = oid          # LFS 文件的 sha256
                rec = {"path": p, "size": size}
                if sha:
                    rec["sha256"] = sha
                files.append(rec)
        url = _next_link(url, headers)
    files.sort(key=lambda x: -x["size"])
    out = {"repo": repo, "files": files,
           "total_size": sum(f["size"] for f in files)}
    if len(_HF_FILES_CACHE) > 80:
        _HF_FILES_CACHE.clear()
    _HF_FILES_CACHE[repo] = (now, out)
    return out


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download(repo, files=None, cancel=None, on_progress=None):
    """把仓库或指定文件流式下载到 ~/models/<owner>__<仓库名>/，支持续传与校验。

    目录名带上 owner，避免两个不同作者的仓库同名时互相覆盖。
    files 为 None 时下载整个仓库；只给一个文件时也放进仓库同名子目录，
    这样 llama.cpp（GGUF）和 vLLM（整目录）两边都能按目录认出来。
    空列表不当作「整个仓库」，会直接报错，避免误触把几十 GB 全拉下来。
    LFS 文件带 sha256 元数据时会在落盘前流式校验，不一致就删除损坏的 .part。
    on_progress 每 ~0.25 秒回调一次：done/total/speed/file/index/count。
    """
    repo = check_repo(repo)
    if files is not None:
        if isinstance(files, str):
            files = [files]
        if not isinstance(files, (list, tuple)) or not files:
            raise ValueError("files 必须是非空文件名列表；要下整个仓库请不传 files")
    if cancel and cancel():
        return {"repo": repo, "cancelled": True}
    full_repo = files is None
    meta = hf_files(repo)
    size_map = {f["path"]: f["size"] for f in meta["files"]}
    sha_map = {f["path"]: f.get("sha256") or "" for f in meta["files"]}
    if full_repo:
        chosen = [f["path"] for f in meta["files"]]
        if not chosen:
            raise RuntimeError("仓库里没有可下载的文件：%s" % repo)
    else:
        chosen = []
        for p in files:
            p = _safe_relpath(p)
            if p not in chosen:
                chosen.append(p)
        miss = [p for p in chosen if p not in size_map]
        if miss:
            raise RuntimeError("仓库里没有这些文件：%s" % ", ".join(miss))
    total = sum(max(0, size_map.get(p) or 0) for p in chosen)
    dest_root = os.path.join(_models_root(), repo.replace("/", "__", 1))

    # 开下之前先看盘够不够：几十 GB 的仓库别等到写满磁盘才失败
    need = 0
    for p in chosen:
        exp = max(0, int(size_map.get(p) or 0))
        if exp <= 0:
            continue
        dpath = os.path.join(dest_root, *p.split("/"))
        if os.path.isfile(dpath) and os.path.getsize(dpath) == exp:
            continue
        part = dpath + ".part"
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have > exp:
            have = 0
        need += max(0, exp - have)
    if need:
        probe = dest_root
        while probe and not os.path.exists(probe):
            up = os.path.dirname(probe)
            if up == probe:
                break
            probe = up
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            free = None
        if free is not None and free < need:
            raise RuntimeError(
                "磁盘空间不足：%s 还需下载 %s，所在分区只剩 %s；"
                "腾出空间后重试（已下的 .part 可续传）"
                % (_disp_path(dest_root), _fmt_size(need), _fmt_size(free)))

    t_start = time.time()
    done = 0
    fetched = 0
    last_emit = 0.0
    speed = 0.0
    speed_t = t_start
    speed_b = 0

    def emit(idx, p, dest, force=False):
        nonlocal last_emit
        now = time.time()
        if not force and now - last_emit < 0.25:
            return
        last_emit = now
        if on_progress:
            on_progress({"done": min(done, total) if total else done,
                         "total": total, "speed": speed, "file": p,
                         "index": idx, "count": len(chosen),
                         "dest": _disp_path(dest)})

    for idx, p in enumerate(chosen, 1):
        if cancel and cancel():
            return {"repo": repo, "cancelled": True}
        dest = os.path.join(dest_root, *p.split("/"))
        part = dest + ".part"
        expected = int(size_map.get(p) or 0)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.isfile(dest) and (expected <= 0 or os.path.getsize(dest) == expected):
            done += os.path.getsize(dest)
            emit(idx, p, dest, force=True)
            continue
        sha = sha_map.get(p) or ""
        start = os.path.getsize(part) if os.path.isfile(part) else 0
        if expected and start == expected:
            if sha and _sha256_file(part).lower() != sha:
                try:
                    os.remove(part)
                except OSError:
                    pass
                start = 0
            else:
                os.replace(part, dest)
                done += start
                emit(idx, p, dest, force=True)
                continue
        if expected and start > expected:
            os.remove(part)
            start = 0
        url = "%s/%s/resolve/main/%s" % (
            HF_MIRROR, urllib.parse.quote(repo, safe="/"),
            urllib.parse.quote(p, safe="/"))
        try:
            r = None
            for attempt in (0, 1):
                headers = {"User-Agent": _HF_UA}
                if start:
                    headers["Range"] = "bytes=%d-" % start
                req = urllib.request.Request(url, headers=headers)
                try:
                    r = urllib.request.urlopen(req, timeout=30)
                    break
                except urllib.error.HTTPError as e:
                    if e.code == 416 and start and attempt == 0:
                        os.remove(part)
                        start = 0
                        continue
                    if e.code in (429, 502, 503, 504) and attempt == 0:
                        time.sleep(1.5)
                        continue
                    raise
            status = getattr(r, "status", 200)
            if start and status == 206:
                mode = "ab"
                done += start
            else:
                mode = "wb"
                start = 0
            hasher = hashlib.sha256() if sha else None
            if hasher is not None and mode == "ab" and start:
                try:
                    with open(part, "rb") as pf:
                        while True:
                            old = pf.read(1024 * 1024)
                            if not old:
                                break
                            hasher.update(old)
                except OSError:
                    mode = "wb"
                    start = 0
                    hasher = hashlib.sha256()
            with r, open(part, mode) as f:
                while True:
                    if cancel and cancel():
                        return {"repo": repo, "cancelled": True}
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    if hasher is not None:
                        hasher.update(chunk)
                    n = len(chunk)
                    done += n
                    fetched += n
                    now = time.time()
                    if now - speed_t >= 0.5:
                        speed = (fetched - speed_b) / (now - speed_t)
                        speed_t = now
                        speed_b = fetched
                    emit(idx, p, dest)
            got = os.path.getsize(part)
            if expected and got != expected:
                raise RuntimeError(
                    "下载不完整：%s（%d / %d 字节），已保留 .part 可重试续传"
                    % (p, got, expected))
            if hasher is not None and hasher.hexdigest().lower() != sha:
                try:
                    os.remove(part)
                except OSError:
                    pass
                raise RuntimeError("下载校验失败：%s 的 sha256 与仓库记录不一致，"
                                   "已删除损坏的 .part，请重试" % p)
            os.replace(part, dest)
            emit(idx, p, dest, force=True)
        except RuntimeError:
            raise
        except urllib.error.HTTPError as e:
            raise RuntimeError("下载 %s 失败：HTTP %s（%s）" % (p, e.code, e.reason))
        except urllib.error.URLError as e:
            raise RuntimeError("下载 %s 失败：%s（已保留 .part 可重试续传）" % (p, e.reason))
        except Exception as e:
            raise RuntimeError("下载 %s 中断：%s（已保留 .part 可重试续传）" % (p, e))
    elapsed = max(0.001, time.time() - t_start)
    avg = (fetched / elapsed / 1048576.0) if fetched else 0.0
    return {
        "repo": repo, "path": _disp_path(dest_root), "root": dest_root,
        "count": len(chosen), "bytes": total, "fetched": fetched,
        "elapsed": round(elapsed, 1), "avg_mb_s": round(avg, 2),
    }
