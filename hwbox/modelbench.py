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
import subprocess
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
# 有稳定命令行 / 本地 HTTP 接口的那几家；其余只报「装了没 + 怎么用」。
_OLLAMA_API = "http://127.0.0.1:11434"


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


def _find_gguf():
    """在常见目录里找 .gguf 模型文件（给 llama.cpp 用）。"""
    roots = [os.path.expanduser("~/models"), os.path.expanduser("~/.cache/llama.cpp"),
             "/usr/share/llama.cpp", os.path.expanduser("~/Downloads"),
             os.path.expanduser("~")]
    found = []
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        try:
            for name in os.listdir(root):
                if name.lower().endswith(".gguf"):
                    found.append(os.path.join(root, name))
                    if len(found) >= 8:
                        return found
        except OSError:
            continue
    return found


def detect_llm():
    """探测本地大模型运行时，返回列表（每项含装了没、版本、测速就绪否、装法）。"""
    runtimes = []

    # ---- ollama ----
    p = shutil.which("ollama")
    models = _ollama_models() if p else []
    ver = ""
    if p:
        rc, out, err = _run([p, "--version"], timeout=6)
        ver = (out or err).strip().splitlines()[0] if (out or err).strip() else ""
    runtimes.append({
        "id": "ollama", "name": "Ollama", "installed": bool(p), "path": p or "",
        "version": ver,
        "models": models,
        "speed_ready": bool(p and models),
        "need": "模型" if (p and not models) else "",
        "howto": ("装好后 `ollama pull llama3.2:3b` 拉个模型，再回这里测速"
                  if not models else "点「测 token/s」用已下载模型实测"),
        "install": "curl -fsSL https://ollama.com/install.sh | sh",
        "note": "一站式本地大模型运行时，自带 OpenAI 兼容接口",
    })

    # ---- llama.cpp ----
    lc = (shutil.which("llama-cli") or shutil.which("llama-bench")
          or shutil.which("main"))
    lbench = shutil.which("llama-bench")
    gguf = _find_gguf() if lc else []
    lver = ""
    if lc:
        rc, out, err = _run([lc, "--version"], timeout=6)
        t = (out or err).strip()
        lver = t.splitlines()[0] if t else ""
    runtimes.append({
        "id": "llama.cpp", "name": "llama.cpp", "installed": bool(lc),
        "path": lc or "", "version": lver,
        "models": [{"name": os.path.basename(g), "size": _size(g)} for g in gguf],
        "speed_ready": bool(lbench and gguf),
        "need": "llama-bench + .gguf 模型" if (lc and not (lbench and gguf)) else "",
        "howto": ("用 llama-bench 跑 tg128 测 token/s；需要 .gguf 模型文件"
                  if not gguf else "点「测 token/s」用找到的 .gguf 实测"),
        "install": "https://github.com/ggml-org/llama.cpp（编译或下预编译包）",
        "note": "C/C++ 推理引擎，CPU / 各 GPU 后端都能跑",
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
        "speed_ready": False,
        "need": "模型脚本" if pylibs else "",
        "howto": ("装了 " + "、".join(pylibs) + "，写脚本加载模型即可；"
                  "hwbox 不代跑任意脚本") if pylibs else "pip install torch transformers onnxruntime",
        "install": "pip install torch transformers onnxruntime",
        "note": "生态最全，但要自己写加载/推理脚本",
    })

    return runtimes


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def llm_speed(runtime, model=None, cancel=None, on_progress=None):
    """实测 token/s。目前支持 ollama（本地 HTTP）与 llama-bench（命令行）。"""
    if runtime == "ollama":
        models = _ollama_models()
        if not models:
            return {"error": "ollama 没在运行或没有已下载模型——先 `ollama serve` 并 pull 一个模型"}
        name = model or models[0]["name"]
        if on_progress:
            on_progress("向 %s 发一个固定提示，统计输出 token 速率…" % name)
        body = json.dumps({
            "model": name,
            "prompt": ("Write a factual paragraph about why the sky is blue, "
                       "around 120 words."),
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
        lbench = shutil.which("llama-bench")
        if not lbench:
            return {"error": "没找到 llama-bench——装 llama.cpp 的预编译包才有它"}
        gguf = _find_gguf()
        if not gguf:
            return {"error": "没找到 .gguf 模型文件；放到 ~/models 下再试"}
        m = model or gguf[0]
        if on_progress:
            on_progress("llama-bench 正在跑 %s…" % os.path.basename(m))
        # -p 0 只测生成（tg128），-n 128 生成 128 token
        rc, out, err = _run([lbench, "-m", m, "-p", "0", "-n", "128",
                             "-r", "1"], timeout=300)
        text = (out or "") + "\n" + (err or "")
        tps = None
        for line in text.splitlines():
            # llama-bench 表格行形如：... | 12.34 ± 0.12 |
            if "tg128" in line or "t/s" in line.lower():
                for tok in line.replace("|", " ").split():
                    try:
                        v = float(tok)
                        if v > 0:
                            tps = v
                            break
                    except ValueError:
                        continue
        if tps is None:
            return {"error": "没能从 llama-bench 输出里解析出 tokens/s",
                    "raw": text[-800:]}
        return {"runtime": "llama.cpp", "model": os.path.basename(m),
                "tokens_per_s": round(tps, 2)}

    return {"error": "这个运行时暂不支持一键测速：%s" % runtime}
