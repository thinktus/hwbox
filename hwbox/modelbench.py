"""模型测试：内置零依赖 AI 推理算力基准 + 本地大模型运行时探测。

分两块，各管一件事：

1. **内置推理算力基准**（开箱即用，不依赖 numpy / torch）
   用纯 Python 手写一个小多层感知机（MLP）的前向传播当负载，反复跑
   固定大小的矩阵乘加，测：
     单核吞吐（样本/秒）、多核吞吐、单样本延迟、折算 GFLOPS
   同一套参考基准归一化成 1000 分，和「综合跑分」一个口径。为什么不用
   numpy —— 装了 numpy 的机器跑出来的分不能和没装的比，而且 hwbox 的
   原则是「有 python3 就能跑」。纯 Python 的绝对值低（受解释器开销限制），
   但它测的是「这台机器算推理有多快」的相对量，横向对比同一负载仍然有意义。

2. **本地大模型运行时探测 + 测速**
   看这台机器有没有 ollama / llama.cpp / Python 推理库，有就给一条能
   真跑的 token/s 测速，没有就列出安装方式。真跑大模型要模型文件、要
   显存/内存、耗时不可控，所以只在「装了运行时 + 有可用模型」时才提供
   一键测速，其余情况只做探测和指路。
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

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
    }


# ============================================================
#  二、本地大模型运行时探测 + 测速
# ============================================================
# 每个运行时的探测方式、版本命令、测速方式、装法。真测 token/s 的只用
# 有稳定命令行 / 本地 HTTP 接口的那几家（ollama / llama.cpp / vLLM）；
# 其余只报「装了没 + 怎么用」。
#
# 模型一律不集成、不代下载：只给 hf-mirror.com 的链接与下载命令，用户自己下。
_OLLAMA_API = "http://127.0.0.1:11434"
_VLLM_API = os.environ.get("HWBOX_VLLM_API", "http://127.0.0.1:8000").rstrip("/")
HF_MIRROR = "https://hf-mirror.com"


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


def _has_module(name):
    try:
        import importlib.util as iu
        return bool(iu.find_spec(name))
    except Exception:
        return False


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


def _ollama_models():
    """列 ollama 已下载模型（走本地 HTTP，超时短，没服务就空）。"""
    try:
        with urllib.request.urlopen(_OLLAMA_API + "/api/tags", timeout=2) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        out = []
        for m in d.get("models", []) or []:
            name = m.get("name") or m.get("model") or ""
            if name:
                out.append({"name": name, "size": m.get("size")})
        return out
    except Exception:
        return []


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
    vinst = bool(vbin or vmod)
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
        vneed = "模型（按下方 hf-mirror 清单下载，或手填目录 / 仓库名）"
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
        "run_cmd": "vllm serve ~/models/Qwen2.5-7B-Instruct --port 8000",
        "model_hint": "模型目录或 HF 仓库名，如 ~/models/Qwen2.5-7B-Instruct",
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
        lneed = ".gguf 模型（按下方 hf-mirror 清单下，放到 ~/models）"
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

    # ---- ollama ----
    p = shutil.which("ollama")
    models = _ollama_models() if p else []
    ver = ""
    if p:
        _, out, err = _run([p, "--version"], timeout=6)
        ver = (out or err).strip().splitlines()[0] if (out or err).strip() else ""
    runtimes.append({
        "id": "ollama", "name": "Ollama", "installed": bool(p), "path": p or "",
        "version": ver,
        "models": models,
        "speed_ready": bool(p and models),
        "can_speed": True,
        "need": "模型" if (p and not models) else "",
        "howto": ("装好后 `ollama pull llama3.2:3b` 拉个模型，再回这里测速"
                  if not models else "点「测 token/s」用已下载模型实测"),
        "install": "curl -fsSL https://ollama.com/install.sh | sh",
        "run_cmd": "ollama run llama3.2:3b",
        "model_hint": "ollama 模型名，如 llama3.2:3b",
        "note": "一站式本地大模型运行时，自带 OpenAI 兼容接口",
    })

    # ---- Python 推理库 ----
    pylibs = []
    try:
        import importlib.util as iu
        for mod, label in (("torch", "PyTorch"), ("transformers", "Transformers"),
                           ("onnxruntime", "ONNX Runtime")):
            if iu.find_spec(mod):
                pylibs.append(label)
    except Exception:
        pass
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
            return {"error": "没有 .gguf 模型：在模型框填路径，或按下方 hf-mirror 清单下载到 ~/models"}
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
            return {"error": "没有可用模型：在模型框填目录 / HF 仓库名，或按 hf-mirror 清单先下载"}
        model = cands[0]["path"]
    model = os.path.expanduser(model.strip())
    port = _free_port()
    base = "http://127.0.0.1:%d" % port
    if vbin:
        argv = [vbin, "serve", model, "--host", "127.0.0.1", "--port", str(port),
                "--max-model-len", "2048"]
    else:
        argv = [sys.executable, "-m", "vllm.entrypoints.openai.api_server",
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
    """实测 token/s：ollama（本地 HTTP）/ llama.cpp（llama-bench）/ vLLM（OpenAI 接口）。"""
    if runtime == "ollama":
        models = _ollama_models()
        if not models:
            return {"error": "ollama 没在运行或没有已下载模型——先 `ollama serve` 并 pull 一个模型"}
        name = model or models[0]["name"]
        if on_progress:
            on_progress("向 %s 发一个固定提示，统计输出 token 速率…" % name)
        body = json.dumps({
            "model": name,
            "prompt": _PROMPT,
            "stream": False,
            "options": {"num_predict": 200},
        }).encode("utf-8")
        try:
            req = urllib.request.Request(_OLLAMA_API + "/api/generate", data=body,
                                         headers={"Content-Type": "application/json"})
            t0 = time.perf_counter()
            with urllib.request.urlopen(req, timeout=180) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            el = time.perf_counter() - t0
        except Exception as e:
            return {"error": "调用 ollama 失败：%s" % str(e)[:120]}
        ec = d.get("eval_count") or 0
        ed = (d.get("eval_duration") or 0) / 1e9  # ns → s
        tps = (ec / ed) if ed > 0 else (ec / el if el > 0 else 0)
        return {
            "runtime": "ollama", "model": name, "tokens": ec,
            "tokens_per_s": round(tps, 2),
            "gen_s": round(ed or el, 2),
            "prompt_eval_count": d.get("prompt_eval_count"),
        }

    if runtime == "llama.cpp":
        return _llama_speed(model, cancel=cancel, on_progress=on_progress)

    if runtime == "vllm":
        return _vllm_speed(model, cancel=cancel, on_progress=on_progress)

    return {"error": "这个运行时暂不支持一键测速：%s" % runtime}


# ============================================================
#  三、推荐模型清单（全部指向 hf-mirror.com，hwbox 不代下载）
# ============================================================
HF_CLI = 'pip install -U "huggingface_hub[cli]"'


def downloads():
    """推荐模型：按档位给出 hf-mirror 链接与现成下载命令。

    只给地址和命令，不代下也不代管 —— 模型动辄几个 GB，放哪、下哪个量化
    由用户自己定。命令里的 HF_ENDPOINT 指向 hf-mirror.com（国内直连）。
    """

    def gguf(name, repo, fname, size, note, tier):
        return {
            "runtime": "llama.cpp", "kind": "GGUF", "name": name, "repo": repo,
            "file": fname, "size": size, "note": note, "tier": tier,
            "url": "%s/%s" % (HF_MIRROR, repo),
            "cmd": "HF_ENDPOINT=%s hf download %s %s --local-dir ~/models"
                   % (HF_MIRROR, repo, fname),
        }

    def full(name, repo, size, note, tier):
        return {
            "runtime": "vLLM", "kind": "safetensors", "name": name, "repo": repo,
            "file": "", "size": size, "note": note, "tier": tier,
            "url": "%s/%s" % (HF_MIRROR, repo),
            "cmd": "HF_ENDPOINT=%s hf download %s --local-dir ~/models/%s"
                   % (HF_MIRROR, repo, name),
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
