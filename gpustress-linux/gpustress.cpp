/* gpustress.cu - GPU compute stress test (Windows / Linux, single file)
 *
 * Three load types, each independently verified:
 *   1. FP32 / FP64  FMA dependency chain (serial chain per element)
 *   2. INT64        LCG dependency chain (integer overflow is defined, must match bit-exact)
 *   3. Memory copy  uint4 vector copy, measures read+write bandwidth
 *
 * Every round a rotating window is copied back to the host and recomputed on the CPU
 * with the same formula. Integers must match exactly, floats get a tolerance plus
 * NaN/Inf checks. The window slides forward so the whole buffer gets covered.
 *
 * Sensors come from NVML (loaded at runtime, no nvml.lib linkage), so the binary
 * only needs nvcuda.dll / nvml.dll from the driver.
 *
 * NOTE: keep this file pure ASCII. nvcc's CUDA front-end reads .cu sources using the
 * system ANSI code page (GBK on zh-CN Windows) regardless of BOM or /utf-8, so any
 * multibyte character can eat a following quote and break the lexer. Messages are
 * English for that reason.
 *
 * Build:
 *   nvcc -O3 -std=c++17 --cudart static -arch=native -o gpustress gpustress.cu
 */

#define NOMINMAX
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <cstdint>
#include <cstdarg>
#include <string>
#include <vector>
#include <deque>
#include <thread>
#include <atomic>
#include <mutex>
#include <condition_variable>
#include <chrono>
#include <algorithm>
#include <csignal>
#include <cerrno>

/* CUDA access goes through the driver API (cuda_drv.h + runtime_shim.h).
 * Nothing links against cudart, so there is no "your driver is too old for this
 * toolkit" refusal on startup. Kernels live in kernels.cu and are embedded as
 * one cubin per architecture; the host loads the one the card understands. */
#include "runtime_shim.h"

/* The narrow formats live in one place, shared with the kernels: the CPU
 * reference and the card must apply byte-for-byte the same rounding rules. */
#include "lowp.h"

/* The 3D mode is pure graphics (Direct3D 11) and never touches CUDA; it only
 * borrows the card name to pick the matching adapter. */
#include "gfx3d.h"

/* 16-byte vector, same layout as the CUDA type. Only used for sizing and
 * pointer arithmetic here -- the copy kernel sees the real definition. */
struct alignas(16) uint4 { unsigned x, y, z, w; };

/* ---------------------------------------------------------------- options */

struct Opt {
    int  time_sec   = 60;
    int  mem_pct    = 80;
    int  gpu        = -1;
    int  iters      = 64;
    bool int_only   = false;
    int  fp64       = 0;      /* 0 = decide per card, 1 = --fp64, 2 = --no-fp64 */
    bool lowp       = true;   /* FP16 / BF16 / TF32 / FP8 / INT8 / INT4 loads */

    /* Per-load switches. --loads builds these directly; the coarse older flags
     * (--int / --fp64 / --no-fp64 / --no-lowp) set them the way they always did,
     * so scripts written before --loads existed keep working unchanged. */
    bool     f32_on    = true;
    bool     f64_on    = true;
    bool     int64_on  = true;
    unsigned low_mask  = 0x3Fu;   /* bit t set = run narrow format t */
    bool monitor    = true;
    bool selftest   = false;
    bool list_only  = false;
    bool preflight  = false;
    /* stress  - FMA/INT64/bandwidth burn-in with CPU verification (default)
     * memtest - VRAM cell test, classic patterns, reports bad addresses
     * fill    - write-only VRAM saturation (max memory pressure, no verify)
     * bench   - short run, reports peak (best-case) numbers instead of averages
     * gfx     - Direct3D 11 raster load, the only one that moves Task Manager's
     *           "3D" engine (CUDA kernels are scheduled on the compute engine) */
    std::string mode = "stress";
    std::string csv, json;

    /* gfx mode */
    int  gfx_w = 1920, gfx_h = 1080;
    int  gfx_iters = 0, gfx_passes = 0;   /* 0 = let the controller find the load */
    bool gfx_window = false;
    bool no_3d = false;                   /* --no-3d: no Direct3D companion in stress */
};

/* Which cards have full-rate FP64? Only the compute parts do: A100/H100/H200/B200
 * run it at 1/2 of FP32, everything consumer (RTX 20/30/40/50, L4/L20/L40S, RTX PRO)
 * is at 1/64 - it stretches the run and barely heats the card, the opposite of what a
 * burn-in wants. Decided per card so one command line works across a mixed fleet. */
static bool fp64_full_rate(const std::string &name)
{
    static const char *keys[] = { "A100", "A800", "A30", "H100", "H800", "H200",
                                  "GH200", "B200", "GB200", "B300" };
    for (const char *k : keys)
        if (name.find(k) != std::string::npos) return true;
    return false;
}

/* ---------------------------------------------------------------- NVML (runtime loaded) */

typedef void *nvmlDevice_t;

struct NvmlUtil { unsigned int gpu, memory; };
struct NvmlMem  { unsigned long long total, free_, used, reserved; };

typedef int (*PFN_nvmlInit)(void);
typedef int (*PFN_nvmlShutdown)(void);
typedef int (*PFN_nvmlGetHandle)(unsigned int, nvmlDevice_t *);
typedef int (*PFN_nvmlTemp)(nvmlDevice_t, int, unsigned int *);
typedef int (*PFN_nvmlU32)(nvmlDevice_t, unsigned int *);
typedef int (*PFN_nvmlClock)(nvmlDevice_t, int, unsigned int *);
typedef int (*PFN_nvmlUtil)(nvmlDevice_t, NvmlUtil *);
typedef int (*PFN_nvmlU64)(nvmlDevice_t, unsigned long long *);
typedef int (*PFN_nvmlMemInfo)(nvmlDevice_t, NvmlMem *);

static struct Nvml {
    bool ready = false;
    PFN_nvmlShutdown  Shutdown      = nullptr;
    PFN_nvmlGetHandle GetHandle     = nullptr;
    PFN_nvmlTemp      GetTemp       = nullptr;
    PFN_nvmlU32       GetPower      = nullptr;
    PFN_nvmlU32       GetPowerLimit = nullptr;
    PFN_nvmlClock     GetClock      = nullptr;
    PFN_nvmlUtil      GetUtil       = nullptr;
    PFN_nvmlU64       GetThrottle   = nullptr;
    PFN_nvmlMemInfo   GetMem        = nullptr;
} g_nvml;

static void *lib_open(const char *name)
{
#ifdef _WIN32
    return (void *)LoadLibraryA(name);
#else
    return dlopen(name, RTLD_LAZY);
#endif
}

static void *lib_sym(void *h, const char *sym)
{
    if (!h) return nullptr;
#ifdef _WIN32
    return (void *)GetProcAddress((HMODULE)h, sym);
#else
    return dlsym(h, sym);
#endif
}

static bool nvml_load()
{
#ifdef _WIN32
    const char *cands[] = { "nvml.dll", "C:\\Program Files\\NVIDIA Corporation\\NVSMI\\nvml.dll" };
#else
    const char *cands[] = { "libnvidia-ml.so.1", "libnvidia-ml.so" };
#endif
    void *h = nullptr;
    for (const char *c : cands) { h = lib_open(c); if (h) break; }
    if (!h) return false;

    PFN_nvmlInit init = (PFN_nvmlInit)lib_sym(h, "nvmlInit_v2");
    if (!init) init = (PFN_nvmlInit)lib_sym(h, "nvmlInit");
    if (!init || init() != 0) return false;

    g_nvml.Shutdown  = (PFN_nvmlShutdown)lib_sym(h, "nvmlShutdown");
    g_nvml.GetHandle = (PFN_nvmlGetHandle)lib_sym(h, "nvmlDeviceGetHandleByIndex_v2");
    if (!g_nvml.GetHandle)
        g_nvml.GetHandle = (PFN_nvmlGetHandle)lib_sym(h, "nvmlDeviceGetHandleByIndex");
    g_nvml.GetTemp       = (PFN_nvmlTemp)lib_sym(h, "nvmlDeviceGetTemperature");
    g_nvml.GetPower      = (PFN_nvmlU32)lib_sym(h, "nvmlDeviceGetPowerUsage");
    g_nvml.GetPowerLimit = (PFN_nvmlU32)lib_sym(h, "nvmlDeviceGetEnforcedPowerLimit");
    g_nvml.GetClock      = (PFN_nvmlClock)lib_sym(h, "nvmlDeviceGetClockInfo");
    g_nvml.GetUtil       = (PFN_nvmlUtil)lib_sym(h, "nvmlDeviceGetUtilizationRates");
    g_nvml.GetThrottle   = (PFN_nvmlU64)lib_sym(h, "nvmlDeviceGetCurrentClocksThrottleReasons");
    g_nvml.GetMem        = (PFN_nvmlMemInfo)lib_sym(h, "nvmlDeviceGetMemoryInfo");

    g_nvml.ready = (g_nvml.GetHandle != nullptr) && (g_nvml.GetTemp != nullptr);
    return g_nvml.ready;
}

/* ---------------------------------------------------------------- helpers */

static std::mutex g_print;

static void say(const char *fmt, ...)
{
    std::lock_guard<std::mutex> lk(g_print);
    va_list ap; va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    fflush(stdout);
}

static double now_s()
{
    using namespace std::chrono;
    return duration<double>(steady_clock::now().time_since_epoch()).count();
}

static std::atomic<bool> g_stop{false};

static void on_sigint(int) { g_stop.store(true); }

static const char *cu_err(cudaError_t e)
{
    const char *s = cudaGetErrorString(e);
    return s ? s : "unknown CUDA error";
}

/* ---------------------------------------------------------------- kernels */

/* Seed depends only on the global index so the CPU can reproduce it exactly. */
static inline unsigned seed_of(size_t gi)
{
    return (unsigned)((unsigned)gi * 2654435761u) & 0xFFFFu;
}

/* Per-accumulator seed: 4 independent chains per element (ILP=4).
 * One dependent FMA chain per thread is latency-bound and only reaches about half
 * of peak, which under-loads the card. Four chains keep the FMA pipes busy. */
static inline unsigned iseed(unsigned s, int k)
{
    return (unsigned)((s + (unsigned)k * 0x9E3779B9u) * 2654435761u) & 0xFFFFu;
}

#define ILP 4

/* Chain constants, shared by the kernels and the CPU reference. mul is just above 1
 * so the accumulator drifts slowly instead of saturating, add keeps it off zero. */
static const float  MUL32 = 1.0000001f,         ADD32 = 1e-7f;
static const double MUL64 = 1.0000000000000002, ADD64 = 1e-15;

/* The kernels themselves live in kernels.cu: compiled once per architecture
 * and embedded as cubins, so the host can hand the driver exactly the
 * one image this card understands. */

/* ---------------------------------------------------------------- narrow formats
 *
 * Six extra loads. Each one owns a whole 32-bit word per element: the chain is
 * ILP=4 lanes deep and the four lanes are folded into the one word that gets
 * read back, so verification is the same window copy the other types use.
 *
 * What each one really exercises:
 *   fp16 / bf16  HFMA2 on the half-precision units (native from sm_53 / sm_80).
 *   tf32         operands cut to 10 mantissa bits each step, FMA in fp32 - the
 *                numeric model of a TF32 tensor core, not a scalar TF32 unit
 *                (there is no such instruction on any card).
 *   fp8          e4m3 operands, fp32 accumulator - what an FP8 mma does. The
 *                format only holds 8 values per octave, so the operands tour
 *                the grid from a state word instead of converging on a fixed
 *                point, which a multiply chain would do within three steps.
 *   int8         DP4A, four int8 products per instruction (sm_61+).
 *   int4         eight 4-bit products; every card emulates this, there is no
 *                INT4 instruction outside the tensor cores.
 *
 * ops = operations per element (word) per iteration, counted the way a spec
 * sheet counts them: a multiply-add is two, DP4A is four of those.
 */
enum { LOW_F16 = 0, LOW_BF16, LOW_TF32, LOW_FP8, LOW_I8, LOW_I4, LOW_COUNT };

struct LowType {
    const char *name;    /* as printed in the log */
    const char *unit;    /* TFLOPS or TOPS */
    int         min_cc;  /* lowest sm_ this load needs, 0 = any */
    double      ops;     /* per element per iteration */
    bool        integer; /* integer arithmetic: kept by --int */
};

static const LowType LOW_TYPES[LOW_COUNT] = {
    /* 4 words x 2 halves x 1 fma x 2 flops */
    { "fp16", "TFLOPS", 53, 16.0, false },
    { "bf16", "TFLOPS", 80, 16.0, false },
    /* 4 fma x 2 flops */
    { "tf32", "TFLOPS",  0,  8.0, false },
    { "fp8",  "TFLOPS",  0,  8.0, false },
    /* 4 lanes x 4 int8 products x 2 ops */
    { "int8", "TOPS",   61, 32.0, true  },
    /* 4 lanes x 8 nibbles x 2 ops */
    { "int4", "TOPS",    0, 64.0, true  },
};

/* Same formulas as the kernels in kernels.cu, in the same order, with one
 * rounding per step. Written out per type on purpose: a shared helper would
 * hide exactly the differences that matter. */
static unsigned ref_low(int t, size_t gi, int iters)
{
    unsigned s = seed_of(gi);

    if (t == LOW_F16 || t == LOW_BF16) {
        const bool bf = (t == LOW_BF16);
        double v[2 * ILP];
        unsigned short m[2 * ILP], a[2 * ILP];
        for (int k = 0; k < ILP; ++k) {
            for (int l = 0; l < 2; ++l) {
                unsigned b = iseed(s, 2 * k + l);
                float start = (float)b / 65536.0f + 0.5f;
                int j = 2 * k + l;
                v[j] = bf ? (double)lpx_bf2f(lpx_f2bf(start))
                          : (double)lpx_h2f(lpx_f2h(start));
                m[j] = bf ? lpx_bf_mul(b) : lpx_h_mul(b);
                a[j] = bf ? lpx_bf_add(b) : lpx_h_add(b);
            }
        }
        for (int it = 0; it < iters; ++it)
            for (int j = 0; j < 2 * ILP; ++j) {
                double mul = bf ? (double)lpx_bf2f(m[j]) : (double)lpx_h2f(m[j]);
                double add = bf ? (double)lpx_bf2f(a[j]) : (double)lpx_h2f(a[j]);
                double r = v[j] * mul + add;          /* exact: operands are 11 bits */
                v[j] = bf ? (double)lpx_bf2f(lpx_d2bf(r))
                          : (double)lpx_h2f(lpx_d2h(r));
            }
        /* __hadd2 is lane-wise, so the two lanes of the result are
         * (v0+v2)+(v4+v6) and (v1+v3)+(v5+v7), with a rounding per add -
         * exactly what __hadd2(__hadd2(x0,x1), __hadd2(x2,x3)) does. */
        double t[4];
        const int pair[4][2] = { { 0, 2 }, { 4, 6 }, { 1, 3 }, { 5, 7 } };
        for (int q = 0; q < 4; ++q) {
            double r = v[pair[q][0]] + v[pair[q][1]];
            t[q] = bf ? (double)lpx_bf2f(lpx_d2bf(r)) : (double)lpx_h2f(lpx_d2h(r));
        }
        double rlo = t[0] + t[1];
        double rhi = t[2] + t[3];
        unsigned short wlo = bf ? lpx_d2bf(rlo) : lpx_d2h(rlo);
        unsigned short whi = bf ? lpx_d2bf(rhi) : lpx_d2h(rhi);
        return (unsigned)wlo | ((unsigned)whi << 16);
    }

    if (t == LOW_TF32) {
        float v[ILP], m[ILP], a[ILP];
        for (int k = 0; k < ILP; ++k) {
            unsigned b = iseed(s, k);
            v[k] = lpx_tf32((float)iseed(s, k) / 65536.0f + 0.5f);
            m[k] = lpx_tf32(lpx_tf_mul(b));
            a[k] = lpx_tf32(lpx_tf_add(b));
        }
        for (int it = 0; it < iters; ++it)
            for (int k = 0; k < ILP; ++k)
                v[k] = std::fmaf(lpx_tf32(v[k]), m[k], a[k]);
        return lpx_u32((v[0] + v[1]) + (v[2] + v[3]));
    }

    if (t == LOW_FP8) {
        unsigned sa[ILP], sb[ILP];
        for (int k = 0; k < ILP; ++k) {
            sa[k] = iseed(s, k) | 1u;
            sb[k] = iseed(s, k + 4) | 1u;
        }
        float acc = 0.0f;
        for (int it = 0; it < iters; ++it)
            for (int k = 0; k < ILP; ++k) {
                unsigned char a = lpx_e4m3_of((sa[k] >> 4) & 0xFFu);
                unsigned char b = lpx_e4m3_of((sb[k] >> 4) & 0xFFu);
                acc = std::fmaf(lpx_e4m3f_nm(a), lpx_e4m3f_nm(b), acc);
                sa[k] = sa[k] * 1664525u + 1013904223u;
                sb[k] = sb[k] * 1103515245u + 12345u;
            }
        return lpx_u32(acc);
    }

    unsigned x[ILP], c[ILP];
    int acc[ILP];
    for (int k = 0; k < ILP; ++k) {
        if (t == LOW_I8) {
            x[k] = (iseed(s, k) * 0x9E3779B1u) | 0x01010101u;
            c[k] = (iseed(s, k + 4) * 0x85EBCA6Bu) | 0x00010101u;
        } else {
            x[k] = (iseed(s, k) * 0x9E3779B1u) | 0x11111111u;
            c[k] = (iseed(s, k + 4) * 0x85EBCA6Bu) | 0x10101010u;
        }
        acc[k] = 0;
    }
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) {
            acc[k] = (t == LOW_I8) ? lpx_dp4a_sw(x[k], c[k], acc[k])
                                   : lpx_dp8(x[k], c[k], acc[k]);
            x[k] = x[k] * 1103515245u + 12345u;
        }
    return (unsigned)(acc[0] ^ acc[1] ^ acc[2] ^ acc[3]);
}

/* ---------------------------------------------------------------- CPU reference */

static inline float ref_f32(size_t gi, int iters, float mul, float add)
{
    unsigned s = seed_of(gi);
    float x[ILP];
    for (int k = 0; k < ILP; ++k) x[k] = (float)iseed(s, k) / 65536.0f + 0.5f;
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) x[k] = std::fmaf(x[k], mul, add);
    return (x[0] + x[1]) + (x[2] + x[3]);
}

static inline double ref_f64(size_t gi, int iters, double mul, double add)
{
    unsigned s = seed_of(gi);
    double x[ILP];
    for (int k = 0; k < ILP; ++k) x[k] = (double)iseed(s, k) / 65536.0 + 0.5;
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) x[k] = std::fma(x[k], mul, add);
    return (x[0] + x[1]) + (x[2] + x[3]);
}

static inline unsigned long long ref_int64(size_t gi, int iters)
{
    unsigned s = seed_of(gi);
    unsigned long long x[ILP];
    for (int k = 0; k < ILP; ++k)
        x[k] = ((unsigned long long)iseed(s, k) * 0x9E3779B97F4A7C15ULL) | 1ULL;
    for (int it = 0; it < iters; ++it) {
        for (int k = 0; k < ILP; ++k) {
            x[k] = x[k] * 6364136223846793005ULL + 1442695040888963407ULL;
            x[k] ^= x[k] >> 33;
        }
    }
    return x[0] ^ x[1] ^ x[2] ^ x[3];
}

/* ---------------------------------------------------------------- async verify
 *
 * Verification used to run inline: right after each kernel the window was copied back
 * and recomputed on one CPU core, and the GPU idled while that happened. Measured on
 * an RTX 4060 Laptop (nvidia-smi sampling, same command line):
 *
 *   inline  : 66-82 W, GPU busy 49-88%
 *   skipped : 89.6-90.3 W, GPU busy 97-99%
 *
 * That gap is the whole difference between "the card is loaded" and "the card is
 * saturated like gpu-burn". So the window is snapshotted into host memory the moment
 * the kernel finishes (a plain copy - the device buffer is reused by the next load
 * type microseconds later) and recomputed on a worker thread while the next kernels
 * run. VSLOTS windows of slack; only if the CPU falls that far behind does the GPU
 * ever wait again.
 */

enum VKind { VK_F32 = 0, VK_F64 = 1, VK_I64 = 2, VK_LOW0 = 3 };  /* + LOW_* index */

static const int VSLOTS = 6;

static size_t vkind_size(VKind k) { return (k == VK_F32 || k >= VK_LOW0) ? 4 : 8; }

static const char *vkind_name(VKind k)
{
    if (k == VK_F32) return "f32";
    if (k == VK_F64) return "f64";
    if (k == VK_I64) return "int64";
    int t = (int)k - (int)VK_LOW0;
    return (t >= 0 && t < LOW_COUNT) ? LOW_TYPES[t].name : "?";
}

struct VSlot {
    std::vector<unsigned char> host;
    VKind  kind  = VK_F32;
    size_t base  = 0;      /* element offset inside the device buffer */
    size_t count = 0;
    int    round = 0;
    bool   filled = false; /* reserved / queued / being verified: not available */
};

struct Verifier {
    Verifier(int gpu, int iters, size_t win)
        : gpu_(gpu), iters_(iters), slots_(VSLOTS), inflight_(0)
    {
        for (auto &s : slots_) s.host.resize(win * sizeof(double));
        th_ = std::thread([this] { loop(); });
    }

    ~Verifier() { finish(); }

    Verifier(const Verifier &) = delete;
    Verifier &operator=(const Verifier &) = delete;

    /* Snapshot one window and hand it to the worker. Blocks only if the worker is
     * VSLOTS windows behind, which would mean the CPU is the bottleneck. */
    void submit(VKind k, const void *dev, size_t base, size_t count, int round)
    {
        if (count == 0) return;
        int idx = acquire();
        VSlot &s = slots_[idx];
        s.kind = k; s.base = base; s.count = count; s.round = round;

        size_t esz = vkind_size(k);
        cudaError_t e = cudaMemcpy(s.host.data(), (const char *)dev + base * esz,
                                   count * esz, cudaMemcpyDeviceToHost);
        if (e != cudaSuccess) {
            bool shout;
            {
                std::lock_guard<std::mutex> lk(mu_);
                shout = (++skips_ <= 4);
            }
            if (shout)
                say("  [%d] %s verify read-back failed: %s (round %d not checked)\n",
                    gpu_, vkind_name(k), cu_err(e), round);
            release(idx);
            return;
        }

        {
            std::lock_guard<std::mutex> lk(mu_);
            s.filled = true;          /* already reserved, just mark it queued */
            queue_.push_back(idx);
            inflight_++;
        }
        cv_.notify_one();
    }

    /* Wait for every queued window to be checked, then stop the worker. */
    void finish()
    {
        if (!th_.joinable()) return;
        {
            std::unique_lock<std::mutex> lk(mu_);
            done_cv_.wait(lk, [&] { return inflight_ == 0; });
            quit_ = true;
        }
        cv_.notify_all();
        th_.join();
    }

    long long errs()   { std::lock_guard<std::mutex> lk(mu_); return errs_; }
    long long skips()  { std::lock_guard<std::mutex> lk(mu_); return skips_; }

private:
    int acquire()
    {
        std::unique_lock<std::mutex> lk(mu_);
        free_cv_.wait(lk, [&] {
            for (const auto &s : slots_) if (!s.filled) return true;
            return false;
        });
        for (int i = 0; i < (int)slots_.size(); ++i)
            if (!slots_[i].filled) { slots_[i].filled = true; return i; }
        return 0;   /* unreachable */
    }

    void release(int idx)
    {
        {
            std::lock_guard<std::mutex> lk(mu_);
            slots_[idx].filled = false;
        }
        free_cv_.notify_one();
    }

    void loop()
    {
        for (;;) {
            int idx = -1;
            {
                std::unique_lock<std::mutex> lk(mu_);
                cv_.wait(lk, [&] { return quit_ || !queue_.empty(); });
                if (queue_.empty()) return;    /* quit_ and drained */
                idx = queue_.front();
                queue_.pop_front();
            }
            check(slots_[idx]);
            {
                std::lock_guard<std::mutex> lk(mu_);
                inflight_--;
            }
            done_cv_.notify_all();
            release(idx);
        }
    }

    void check(const VSlot &s)
    {
        long long bad = 0;
        if (s.kind == VK_F32) {
            const float *h = (const float *)s.host.data();
            for (size_t i = 0; i < s.count; ++i) {
                float got = h[i];
                float want = ref_f32(s.base + i, iters_, MUL32, ADD32);
                if (std::isnan(got) || std::isinf(got) || std::fabs(got - want) > 1e-4f) {
                    if (++bad <= 8)
                        say("  [%d] f32 mismatch @%zu: got %.8g want %.8g\n",
                            gpu_, s.base + i, (double)got, (double)want);
                }
            }
        } else if (s.kind == VK_F64) {
            const double *h = (const double *)s.host.data();
            for (size_t i = 0; i < s.count; ++i) {
                double got = h[i];
                double want = ref_f64(s.base + i, iters_, MUL64, ADD64);
                if (std::isnan(got) || std::isinf(got) || std::fabs(got - want) > 1e-9) {
                    if (++bad <= 8)
                        say("  [%d] f64 mismatch @%zu: got %.17g want %.17g\n",
                            gpu_, s.base + i, got, want);
                }
            }
        } else if (s.kind >= VK_LOW0) {
            /* narrow formats: one 32-bit word per element, compared bit for bit.
             * The reference uses the same rounding code the kernel does, so an
             * exact match is the expected outcome - a difference means the card
             * produced a different number. */
            int t = (int)s.kind - (int)VK_LOW0;
            const unsigned *h = (const unsigned *)s.host.data();
            for (size_t i = 0; i < s.count; ++i) {
                unsigned got  = h[i];
                unsigned want = ref_low(t, s.base + i, iters_);
                if (got != want) {
                    if (++bad <= 8)
                        say("  [%d] %s mismatch @%zu: got 0x%08x want 0x%08x\n",
                            gpu_, LOW_TYPES[t].name, s.base + i, got, want);
                }
            }
        } else {
            const unsigned long long *h = (const unsigned long long *)s.host.data();
            for (size_t i = 0; i < s.count; ++i) {
                unsigned long long got = h[i];
                unsigned long long want = ref_int64(s.base + i, iters_);
                if (got != want) {
                    if (++bad <= 8)
                        say("  [%d] int64 mismatch @%zu: got %llu want %llu\n",
                            gpu_, s.base + i, got, want);
                }
            }
        }
        if (bad > 0) {
            std::lock_guard<std::mutex> lk(mu_);
            errs_ += bad;
        }
    }

    int gpu_, iters_;
    std::vector<VSlot> slots_;
    std::deque<int> queue_;
    std::thread th_;
    std::mutex mu_;
    std::condition_variable cv_, free_cv_, done_cv_;
    size_t inflight_;
    bool quit_ = false;
    long long errs_ = 0, skips_ = 0;
};

/* ---------------------------------------------------------------- results */

struct GpuResult {
    int index = -1;
    std::string name;
    std::string mode = "stress";
    int cc_major = 0, cc_minor = 0, sm = 0;
    unsigned long long mem_total = 0;

    double elapsed = 0;
    double tflops32 = 0, tflops64 = 0, gops_int = 0, bw_gbs = 0;
    /* --loads can switch a load off; 0 would then be indistinguishable from a real
     * measurement of zero, so say explicitly which ones actually ran. */
    bool   ran_f32 = false, ran_i64 = false;
    /* bench mode: the best single round instead of the whole-run average */
    double best32 = 0, best64 = 0, best_int = 0;
    /* narrow formats: averaged rate per type, and whether it ran at all */
    double low_rate[LOW_COUNT] = {};
    double best_low[LOW_COUNT] = {};
    bool   ran_low[LOW_COUNT]  = {};
    int    low_skipped = 0;
    long long err = 0;
    bool ok = false;
    bool fp64_skipped = false;
    std::string errmsg;

    /* memtest / fill */
    long long mem_bad = 0;              /* bad 64-bit words found */
    unsigned long long first_bad = 0;   /* word index of the first one */
    bool has_first_bad = false;
    int patterns_run = 0;
    unsigned long long mem_bytes_tested = 0;

    double peak_temp = -1, peak_power = -1;
    double plimit_min = -1, plimit_max = -1;   /* observed span of the enforced limit */
    int min_clock = 1 << 30, max_clock = 0;
    int thr_thermal = 0, thr_power = 0, samples = 0;

    /* gfx (Direct3D 11) */
    unsigned long long gfx_frames = 0;
    double gfx_fps = 0, gfx_ms = 0, gfx_gpix = 0;
    int    gfx_w = 0, gfx_h = 0, gfx_passes = 0, gfx_iters = 0;
    long long gfx_verify_runs = 0, gfx_verify_bad = 0;
    std::string gfx_adapter;

    /* Direct3D companion load that runs alongside stress mode */
    bool    comp3d = false;
    double  comp3d_fps = 0, comp3d_ms = 0, comp3d_gpix = 0;
    int     comp3d_passes = 0, comp3d_iters = 0;
    long long comp3d_verify_bad = 0;
    std::string comp3d_err;
};

struct MonState {
    double peak_temp = -1, peak_power = -1;
    /* Enforced limit is NOT a constant: it is 50 W on a low-end laptop part and
     * 600 W on an H100, and it even moves during a run (dynamic boost drops it while
     * the CPU is busy). Keep the whole observed span instead of the last sample. */
    double plimit_min = -1, plimit_max = -1;
    int min_clock = 1 << 30, max_clock = 0;
    int thr_thermal = 0, thr_power = 0, samples = 0;
};

static void mon_sample(nvmlDevice_t dev, MonState &m)
{
    if (!g_nvml.ready || !dev) return;
    unsigned int v = 0;
    if (g_nvml.GetTemp && g_nvml.GetTemp(dev, 0 /* NVML_TEMPERATURE_GPU */, &v) == 0)
        m.peak_temp = std::max(m.peak_temp, (double)v);
    if (g_nvml.GetPower && g_nvml.GetPower(dev, &v) == 0)
        m.peak_power = std::max(m.peak_power, v / 1000.0);
    if (g_nvml.GetPowerLimit && g_nvml.GetPowerLimit(dev, &v) == 0 && v > 0) {
        double w = v / 1000.0;
        if (m.plimit_min < 0 || w < m.plimit_min) m.plimit_min = w;
        if (w > m.plimit_max)                     m.plimit_max = w;
    }
    if (g_nvml.GetClock && g_nvml.GetClock(dev, 1 /* NVML_CLOCK_SM */, &v) == 0 && v > 0) {
        m.min_clock = std::min(m.min_clock, (int)v);
        m.max_clock = std::max(m.max_clock, (int)v);
    }
    unsigned long long reasons = 0;
    if (g_nvml.GetThrottle && g_nvml.GetThrottle(dev, &reasons) == 0) {
        const unsigned long long THERMAL = 0x8ULL | 0x20ULL | 0x40ULL; /* hw slowdown / thermal */
        const unsigned long long POWER   = 0x4ULL | 0x80ULL;           /* sw power cap / brake */
        if (reasons & THERMAL) m.thr_thermal++;
        if (reasons & POWER)   m.thr_power++;
    }
    m.samples++;
}

/* ---------------------------------------------------------------- per-GPU worker */

static const size_t VERIFY_WIN = 16384;  /* elements verified per round */
/* narrow formats: cheaper window, every second round (see the submit call) */
static const size_t LOW_VERIFY_WIN = 4096;
static const int    LOW_VERIFY_EVERY = 2;
static const int    CHUNKS     = 8;      /* split each launch to avoid Windows TDR */

/* Start of the window to verify this round.
 *
 * The three load types share one allocation but not one element count: the float
 * buffer holds twice as many elements as the double / int64 ones. The offset has to
 * be clamped per buffer, otherwise the double window runs past the end of the
 * allocation, the copy-back fails with an invalid-range error and verification is
 * silently skipped for the whole second half of the sweep. */
static size_t verify_base(size_t n, int round)
{
    if (n <= VERIFY_WIN) return 0;
    return ((size_t)round * VERIFY_WIN) % (n - VERIFY_WIN + 1);
}

/* Allocate `nbuf` buffers of `per` bytes each and prove they really sit in VRAM.
 * Same two Windows traps as the stress path: the driver can refuse a buffer while
 * free memory says there is room, and it will silently back part of one with
 * system RAM (which turns a memory test into a PCIe test). Every buffer is
 * touched before the drop is measured; only a set that landed is kept. */
static bool alloc_verified(int nbuf, size_t &per, size_t freeb, void **out, std::string &err)
{
    for (int attempt = 0;; ++attempt) {
        bool ok = true;
        for (int i = 0; i < nbuf; ++i) out[i] = nullptr;
        for (int i = 0; i < nbuf && ok; ++i)
            ok = (cudaMalloc(&out[i], per) == cudaSuccess);

        size_t landed = 0;
        if (ok) {
            for (int i = 0; i < nbuf; ++i) cudaMemset(out[i], 0, per);
            cudaDeviceSynchronize();
            size_t free_now = 0, totalb = 0;
            if (cudaMemGetInfo(&free_now, &totalb) == cudaSuccess && freeb > free_now)
                landed = freeb - free_now;
            ok = landed >= (size_t)((double)per * (double)nbuf * 0.85);
        }
        if (ok) return true;

        for (int i = 0; i < nbuf; ++i)
            if (out[i]) { cudaFree(out[i]); out[i] = nullptr; }
        cudaGetLastError();
        if (attempt >= 6 || per < 96ull * 1024 * 1024) {
            char b[200];
            snprintf(b, sizeof b,
                     "not enough VRAM for a memory test (wanted %.0f MB x%d, %.0f MB free)",
                     (double)per / 1048576.0, nbuf, (double)freeb / 1048576.0);
            err = b;
            return false;
        }
        if (landed > 0) {
            size_t fit = (size_t)((double)landed / (double)nbuf * 0.85);
            if (fit > 96ull * 1024 * 1024 && fit < per) per = fit;
            else per = per * 3 / 4;
        } else {
            per = per * 3 / 4;
        }
    }
}

struct MemPattern {
    int          kind;
    unsigned long long pat, mul;
    const char  *name;
};

static const MemPattern MEM_PATTERNS[] = {
    { 0, 0x0000000000000000ULL, 0, "const 0x0000...0000" },
    { 0, 0xFFFFFFFFFFFFFFFFULL, 0, "const 0xFFFF...FFFF" },
    { 0, 0x5555555555555555ULL, 0, "alternating 0101"   },
    { 0, 0xAAAAAAAAAAAAAAAAULL, 0, "alternating 1010"   },
    { 2, 0, 0,                      "walking 1"          },
    { 3, 0, 0,                      "walking 0"          },
    { 1, 0, 0x9E3779B97F4A7C15ULL,  "address in data"    },
};
static const int MEM_PATTERN_COUNT = (int)(sizeof MEM_PATTERNS / sizeof MEM_PATTERNS[0]);

/* The classic VRAM cell test: write a pattern over the whole buffer, read it
 * back, count words that do not match. Catches a card that computes correctly
 * but cannot hold data. Reports the first bad byte offset - the address is what
 * a technician needs to decide "reseat / RMA". */
static void run_memtest(int idx, const Opt &o, GpuResult &res, nvmlDevice_t nvdev)
{
    res.mode = "memtest";

    cudaError_t ce = cudaSetDevice(idx);
    if (ce != cudaSuccess) { res.errmsg = std::string("cudaSetDevice: ") + cu_err(ce); return; }

    cudaDeviceProp prop{};
    if ((ce = cudaGetDeviceProperties(&prop, idx)) != cudaSuccess) {
        res.errmsg = std::string("cudaGetDeviceProperties: ") + cu_err(ce); return;
    }
    res.name = prop.name; res.cc_major = prop.major; res.cc_minor = prop.minor;
    res.sm = prop.multiProcessorCount; res.mem_total = prop.totalGlobalMem;

    {
        std::string why;
        if (!shim::load_kernels(prop.major, prop.minor, why)) { res.errmsg = why; return; }
    }

    size_t freeb = 0, totalb = 0;
    if ((ce = cudaMemGetInfo(&freeb, &totalb)) != cudaSuccess) {
        res.errmsg = std::string("cudaMemGetInfo: ") + cu_err(ce); return;
    }
    size_t per = (size_t)((double)freeb * (double)o.mem_pct / 100.0);
    if (per < 64ull * 1024 * 1024) {
        res.errmsg = "not enough free VRAM to test (close other GPU apps)";
        return;
    }

    void *bufs[1] = { nullptr };
    {
        std::string err;
        if (!alloc_verified(1, per, freeb, bufs, err)) { res.errmsg = err; return; }
    }
    unsigned long long *buf = (unsigned long long *)bufs[0];
    const size_t n = per / sizeof(unsigned long long);
    res.mem_bytes_tested = per;

    void *d_cnt = nullptr;
    if (cudaMalloc(&d_cnt, 16) != cudaSuccess) { cudaFree(buf); res.errmsg = "cudaMalloc(counters)"; return; }

    cudaEvent_t e0, e1;
    cudaEventCreate(&e0); cudaEventCreate(&e1);

    const size_t chunk = (n + CHUNKS - 1) / CHUNKS;
    MonState mon;
    long long bad_total = 0;
    int pass = 0;
    const double t_start = now_s();
    double last_report = t_start;

    say("  [%d] memory test: %.0f MB, %d patterns, up to %d s\n",
        idx, (double)per / 1048576.0, MEM_PATTERN_COUNT, o.time_sec);

    while (!g_stop.load()) {
        double el = now_s() - t_start;
        if (o.time_sec > 0 && el >= o.time_sec) break;
        pass++;

        for (int p = 0; p < MEM_PATTERN_COUNT; ++p) {
            const MemPattern &mp = MEM_PATTERNS[p];
            cudaMemset(d_cnt, 0, 16);
            cudaEventRecord(e0);

            for (size_t off = 0; off < n; off += chunk) {
                size_t cnt = std::min(chunk, n - off);
                int grid = (int)((cnt + 255) / 256);
                k_fill64_launch(grid, 256, buf + off, cnt, off, mp.kind, mp.pat, mp.mul);
            }
            cudaEventRecord(e1); cudaEventSynchronize(e1);
            float ms_w = 0; cudaEventElapsedTime(&ms_w, e0, e1);

            /* write a different pattern over the first half before reading the
             * second half: a cell that only holds its neighbour's value fails here */
            cudaEventRecord(e0);
            for (size_t off = 0; off < n; off += chunk) {
                size_t cnt = std::min(chunk, n - off);
                int grid = (int)((cnt + 255) / 256);
                k_check64_launch(grid, 256, buf + off, cnt, off, mp.kind, mp.pat, mp.mul,
                                 d_cnt, (char *)d_cnt + 8);
            }
            cudaEventRecord(e1); cudaEventSynchronize(e1);
            float ms_r = 0; cudaEventElapsedTime(&ms_r, e0, e1);

            if ((ce = cudaGetLastError()) != cudaSuccess) {
                res.errmsg = std::string("memory test kernel failed: ") + cu_err(ce);
                break;
            }

            unsigned long long cnts[2] = { 0, 0 };
            cudaMemcpy(cnts, d_cnt, 16, cudaMemcpyDeviceToHost);
            const long long bad = (long long)cnts[0];

            if (bad > 0) {
                bad_total += bad;
                if (!res.has_first_bad) {
                    res.first_bad = cnts[1];
                    res.has_first_bad = true;
                }
            }
            /* print each pattern once, and every failure as it shows up */
            if (pass == 1 || bad > 0) {
                double gbs = 0;
                if (ms_w + ms_r > 0)
                    gbs = (double)per * 2.0 / (((double)ms_w + (double)ms_r) / 1000.0) / 1e9;
                if (bad == 0)
                    say("      %-22s ok    %6.1f GB/s\n", mp.name, gbs);
                else
                    say("      %-22s BAD %lld word(s), first at byte %.0f (word %llu)\n",
                        mp.name, bad, (double)cnts[1] * 8.0, cnts[1]);
            }
            if (o.monitor) mon_sample(nvdev, mon);
        }
        res.patterns_run = pass * MEM_PATTERN_COUNT;
        if (!res.errmsg.empty()) break;

        if (now_s() - last_report >= 2.0) {
            last_report = now_s();
            say("[%3.0fs][%d] memtest pass %d  %.0f C  %.0f W  bad %lld\n",
                now_s() - t_start, idx, pass,
                mon.peak_temp >= 0 ? mon.peak_temp : 0.0,
                mon.peak_power >= 0 ? mon.peak_power : 0.0, bad_total);
        }
    }

    cudaEventDestroy(e0); cudaEventDestroy(e1);
    cudaFree(d_cnt);
    cudaFree(buf);
    cudaDeviceSynchronize();

    res.elapsed  = now_s() - t_start;
    res.mem_bad  = bad_total;
    res.err      = bad_total;
    res.ok       = (bad_total == 0) && res.errmsg.empty();
    res.peak_temp   = mon.peak_temp;   res.peak_power = mon.peak_power;
    res.plimit_min = mon.plimit_min;   res.plimit_max = mon.plimit_max;
    res.min_clock  = (mon.min_clock == (1 << 30)) ? 0 : mon.min_clock;
    res.max_clock  = mon.max_clock;
    res.thr_thermal = mon.thr_thermal; res.thr_power = mon.thr_power;
    res.samples     = mon.samples;
}

/* Write-only saturation: every SM writing as fast as it can, nothing read back
 * until the end. This is the load that actually heats VRAM; it is also the
 * quickest way to find a card whose memory cannot hold full-rate writes. */
static void run_fill(int idx, const Opt &o, GpuResult &res, nvmlDevice_t nvdev)
{
    res.mode = "fill";

    cudaError_t ce = cudaSetDevice(idx);
    if (ce != cudaSuccess) { res.errmsg = std::string("cudaSetDevice: ") + cu_err(ce); return; }

    cudaDeviceProp prop{};
    if ((ce = cudaGetDeviceProperties(&prop, idx)) != cudaSuccess) {
        res.errmsg = std::string("cudaGetDeviceProperties: ") + cu_err(ce); return;
    }
    res.name = prop.name; res.cc_major = prop.major; res.cc_minor = prop.minor;
    res.sm = prop.multiProcessorCount; res.mem_total = prop.totalGlobalMem;
    {
        std::string why;
        if (!shim::load_kernels(prop.major, prop.minor, why)) { res.errmsg = why; return; }
    }

    size_t freeb = 0, totalb = 0;
    if ((ce = cudaMemGetInfo(&freeb, &totalb)) != cudaSuccess) {
        res.errmsg = std::string("cudaMemGetInfo: ") + cu_err(ce); return;
    }
    size_t per = (size_t)((double)freeb * (double)o.mem_pct / 100.0);
    if (per < 64ull * 1024 * 1024) { res.errmsg = "not enough free VRAM to fill"; return; }

    void *bufs[1] = { nullptr };
    {
        std::string err;
        if (!alloc_verified(1, per, freeb, bufs, err)) { res.errmsg = err; return; }
    }
    unsigned long long *buf = (unsigned long long *)bufs[0];
    const size_t n = per / sizeof(unsigned long long);

    cudaEvent_t e0, e1;
    cudaEventCreate(&e0); cudaEventCreate(&e1);

    void *d_cnt = nullptr;
    cudaMalloc(&d_cnt, 16);

    const size_t chunk = (n + CHUNKS - 1) / CHUNKS;
    MonState mon;
    const double t_start = now_s();
    double last_report = t_start;
    double bytes = 0;
    int rounds = 0;
    unsigned long long last_pat = 0;

    say("  [%d] fill test: %.0f MB write-only, up to %d s\n",
        idx, (double)per / 1048576.0, o.time_sec);

    while (!g_stop.load()) {
        double el = now_s() - t_start;
        if (o.time_sec > 0 && el >= o.time_sec) break;
        rounds++;
        last_pat = 0xA5A5A5A5A5A50000ULL | (unsigned)rounds;

        cudaEventRecord(e0);
        for (size_t off = 0; off < n; off += chunk) {
            size_t cnt = std::min(chunk, n - off);
            int grid = (int)((cnt + 255) / 256);
            k_fill64_launch(grid, 256, buf + off, cnt, off, 0, last_pat, 0);
        }
        cudaEventRecord(e1); cudaEventSynchronize(e1);
        float ms = 0; cudaEventElapsedTime(&ms, e0, e1);
        if ((ce = cudaGetLastError()) != cudaSuccess) {
            res.errmsg = std::string("fill kernel failed: ") + cu_err(ce); break;
        }
        bytes += (double)per;
        if (o.monitor) mon_sample(nvdev, mon);

        if (now_s() - last_report >= 1.0) {
            last_report = now_s();
            double gbs = ms > 0 ? (double)per / ((double)ms / 1000.0) / 1e9 : 0;
            say("[%3.0fs][%d] fill %.0f MB/round  %.0f GB/s  %.0f C  %.0f W\n",
                now_s() - t_start, idx, (double)per / 1048576.0, gbs,
                mon.peak_temp >= 0 ? mon.peak_temp : 0.0,
                mon.peak_power >= 0 ? mon.peak_power : 0.0);
        }
    }

    /* final integrity check of what the last round wrote */
    long long bad = 0;
    if (res.errmsg.empty() && d_cnt) {
        cudaMemset(d_cnt, 0, 16);
        for (size_t off = 0; off < n; off += chunk) {
            size_t cnt = std::min(chunk, n - off);
            int grid = (int)((cnt + 255) / 256);
            k_check64_launch(grid, 256, buf + off, cnt, off, 0, last_pat, 0,
                             d_cnt, (char *)d_cnt + 8);
        }
        cudaDeviceSynchronize();
        unsigned long long cnts[2] = { 0, 0 };
        cudaMemcpy(cnts, d_cnt, 16, cudaMemcpyDeviceToHost);
        bad = (long long)cnts[0];
        res.mem_bad = bad;
        res.first_bad = cnts[1];
        res.has_first_bad = (bad > 0);
    }

    cudaEventDestroy(e0); cudaEventDestroy(e1);
    if (d_cnt) cudaFree(d_cnt);
    cudaFree(buf);
    cudaDeviceSynchronize();

    res.elapsed = now_s() - t_start;
    res.bw_gbs  = res.elapsed > 0 ? bytes / res.elapsed / 1e9 : 0;
    res.err     = bad;
    res.ok      = res.errmsg.empty() && (bad == 0);
    res.peak_temp   = mon.peak_temp;   res.peak_power = mon.peak_power;
    res.plimit_min = mon.plimit_min;   res.plimit_max = mon.plimit_max;
    res.min_clock  = (mon.min_clock == (1 << 30)) ? 0 : mon.min_clock;
    res.max_clock  = mon.max_clock;
    res.thr_thermal = mon.thr_thermal; res.thr_power = mon.thr_power;
    res.samples     = mon.samples;
}

/* ---------------------------------------------------------------- 3D graphics
 *
 * Everything else in this file is CUDA, and on WDDM that lands on the compute
 * engine. Task Manager draws the 3D engine by default, which is why a fully
 * saturated CUDA burn-in can still read "3D 30%". This mode submits real
 * raster work instead, so that counter is the one that moves.
 *
 * No CUDA context is created here on purpose: a context would compete with the
 * graphics queue we are trying to keep busy. Only the device name is read, and
 * that needs no context. */
struct GfxTickCtx {
    int         idx;
    nvmlDevice_t dev;
    bool        monitor;
    MonState    mon;
    double      t0;
};

static void gfx_tick(void *user, const GfxStats &st)
{
    GfxTickCtx *c = (GfxTickCtx *)user;
    if (c->monitor) mon_sample(c->dev, c->mon);
    say("[%3.0fs][%d] gfx %.1f fps  %.1f ms/frame  %dx%d x%d pass  iters %d"
        "  %.2f Gpix/s  %.0f C  %.0f W\n",
        now_s() - c->t0, c->idx, st.fps, st.avg_ms, st.width, st.height,
        st.passes, st.iters, st.gpix_s,
        c->mon.peak_temp >= 0 ? c->mon.peak_temp : 0.0,
        c->mon.peak_power >= 0 ? c->mon.peak_power : 0.0);
}

static void run_gfx(int idx, const Opt &o, GpuResult &res, nvmlDevice_t nvdev)
{
    res.mode = "gfx";

    cudaDeviceProp prop{};
    cudaError_t ce = cudaGetDeviceProperties(&prop, idx);
    if (ce != cudaSuccess) {
        res.errmsg = std::string("cudaGetDeviceProperties: ") + cu_err(ce);
        return;
    }
    res.name = prop.name; res.cc_major = prop.major; res.cc_minor = prop.minor;
    res.sm = prop.multiProcessorCount; res.mem_total = prop.totalGlobalMem;

    std::string why;
    if (!gfx3d_available(why)) { res.errmsg = why; return; }

    GfxOptions go;
    go.width  = o.gfx_w;
    go.height = o.gfx_h;
    go.iters  = o.gfx_iters;
    go.passes = o.gfx_passes;
    go.window = o.gfx_window;
    go.name_hint = prop.name;
    go.ordinal   = idx;
    go.max_seconds = (double)o.time_sec;

    say("  [%d] 3D graphics test: %dx%d, load auto%s\n",
        idx, go.width, go.height,
        (o.gfx_iters > 0 && o.gfx_passes > 0) ? " (fixed)" : "");

    GfxTickCtx tc;
    tc.idx = idx; tc.dev = nvdev; tc.monitor = o.monitor; tc.t0 = now_s();

    GfxStats st;
    bool ok = gfx3d_run(go, &g_stop, gfx_tick, &tc, st);

    res.elapsed = st.elapsed;
    res.gfx_frames = st.frames;
    res.gfx_fps  = st.fps;
    res.gfx_ms   = st.avg_ms;
    res.gfx_gpix = st.gpix_s;
    res.gfx_w = st.width; res.gfx_h = st.height;
    res.gfx_passes = st.max_passes; res.gfx_iters = st.max_iters;
    res.gfx_verify_runs = st.verify_runs;
    res.gfx_verify_bad  = st.verify_bad;
    res.gfx_adapter = st.adapter;

    if (!st.errmsg.empty()) res.errmsg = st.errmsg;
    res.err = st.verify_bad;
    res.ok  = ok && st.verify_bad == 0 && st.frames > 0;

    res.peak_temp   = tc.mon.peak_temp;   res.peak_power = tc.mon.peak_power;
    res.plimit_min  = tc.mon.plimit_min;  res.plimit_max = tc.mon.plimit_max;
    res.min_clock   = (tc.mon.min_clock == (1 << 30)) ? 0 : tc.mon.min_clock;
    res.max_clock   = tc.mon.max_clock;
    res.thr_thermal = tc.mon.thr_thermal; res.thr_power = tc.mon.thr_power;
    res.samples     = tc.mon.samples;
}

static void run_gpu(int idx, const Opt &o, GpuResult &res, nvmlDevice_t nvdev)
{
    if (o.mode == "memtest") { run_memtest(idx, o, res, nvdev); return; }
    if (o.mode == "fill")    { run_fill(idx, o, res, nvdev);    return; }
    if (o.mode == "gfx")     { run_gfx(idx, o, res, nvdev);     return; }

    res.mode = o.mode;

    cudaError_t ce = cudaSetDevice(idx);
    if (ce != cudaSuccess) { res.errmsg = std::string("cudaSetDevice: ") + cu_err(ce); return; }

    cudaDeviceProp prop{};
    if ((ce = cudaGetDeviceProperties(&prop, idx)) != cudaSuccess) {
        res.errmsg = std::string("cudaGetDeviceProperties: ") + cu_err(ce);
        return;
    }
    res.name      = prop.name;
    res.cc_major  = prop.major;
    res.cc_minor  = prop.minor;
    res.sm        = prop.multiProcessorCount;
    res.mem_total = prop.totalGlobalMem;

    /* FP64 policy: explicit flag wins, otherwise follow the card. A 1/64-rate FP64
     * phase adds seconds of nearly-idle time to every round and drags peak power
     * down, so on consumer silicon it is skipped unless asked for. */
    const bool use_fp64 = (o.fp64 == 1) || (o.fp64 == 0 && fp64_full_rate(res.name));
    res.fp64_skipped = o.f64_on && !use_fp64;

    int image_cc = prop.major * 10 + prop.minor;

    /* Does this binary actually carry machine code for this card? A fat binary
     * built for other architectures fails here with "no kernel image available",
     * which is the single most confusing error when you copy the exe to a new
     * machine. Catch it early and say what to do. */
    {
        std::string why;
        if (!shim::load_kernels(prop.major, prop.minor, why)) {
            res.errmsg = why;
            return;
        }
        shim::Kernels &K = shim::kern();
        if (K.jit)
            say("  [%d] no cubin for sm_%d%d - driver is JIT-compiling the PTX fallback\n",
                idx, prop.major, prop.minor);
        else if (K.cc != prop.major * 10 + prop.minor)
            say("  [%d] running the sm_%d cubin on this sm_%d%d card\n",
                idx, K.cc, prop.major, prop.minor);
        /* What matters for the narrow formats is the architecture of the code we
         * actually launch, not the card: a sm_53 part running the sm_52 cubin has
         * no half2 code in it, and launching the stub would report a mismatch on
         * every element instead of skipping the load. */
        image_cc = K.cc;
    }

    size_t freeb = 0, totalb = 0;
    if ((ce = cudaMemGetInfo(&freeb, &totalb)) != cudaSuccess) {
        res.errmsg = std::string("cudaMemGetInfo: ") + cu_err(ce);
        return;
    }
    size_t budget = (size_t)((double)freeb * (double)o.mem_pct / 100.0);
    if (budget < 128ull * 1024 * 1024) {
        char b[160];
        snprintf(b, sizeof b,
                 "only %.0f MB free, not enough to stress (close GPU apps or lower --mem)",
                 (double)freeb / 1048576.0);
        res.errmsg = b;
        return;
    }
    size_t per = budget / 3;
    const size_t per_asked = per;

    void *dout = nullptr, *dsrc = nullptr, *ddst = nullptr;
    /* Two Windows traps, both hit on real cards:
     *  - WDDM refuses the third buffer although cudaMemGetInfo() said there was
     *    room (the compositor and the driver reservation keep moving), so a 32 GB
     *    card can fail with "out of memory" while 8 GB are unaccounted for;
     *  - it also happily hands out more than the card holds and backs the rest
     *    with system RAM. That "works", but the run then measures PCIe speed and
     *    does not stress the GPU at all.
     * So every attempt is touched once and the VRAM drop is measured: only a set
     * that really landed in VRAM is kept. */
    for (int attempt = 0;; ++attempt) {
        ce = cudaMalloc(&dout, per);
        if (ce == cudaSuccess) {
            ce = cudaMalloc(&dsrc, per);
            if (ce == cudaSuccess) ce = cudaMalloc(&ddst, per);
        }
        bool ok = (ce == cudaSuccess);
        size_t landed = 0;
        if (ok) {
            cudaMemset(dout, 0, per);
            cudaMemset(dsrc, 0, per);
            cudaMemset(ddst, 0, per);
            cudaDeviceSynchronize();
            size_t free_now = 0;
            if (cudaMemGetInfo(&free_now, &totalb) == cudaSuccess && freeb > free_now)
                landed = freeb - free_now;
            ok = landed >= (size_t)((double)per * 3.0 * 0.85);
        }
        if (ok) break;
        if (dout) { cudaFree(dout); dout = nullptr; }
        if (dsrc) { cudaFree(dsrc); dsrc = nullptr; }
        if (ddst) { cudaFree(ddst); ddst = nullptr; }
        cudaGetLastError();                 /* clear the error before retrying */
        if (attempt >= 6 || per < 96ull * 1024 * 1024) {
            char b[280];
            if (ce != cudaSuccess)
                snprintf(b, sizeof b,
                         "cudaMalloc %.0f MB x3 failed (%s); free was %.0f MB. "
                         "Close other GPU apps or lower --mem",
                         (double)per / 1048576.0, cu_err(ce), (double)freeb / 1048576.0);
            else
                snprintf(b, sizeof b,
                         "only %.0f of %.0f MB x3 stayed in VRAM (the rest went to "
                         "system memory); free was %.0f MB. Lower --mem",
                         (double)landed / 1048576.0, (double)per * 3.0 / 1048576.0,
                         (double)freeb / 1048576.0);
            res.errmsg = b;
            return;
        }
        if (landed > 0) {
            /* spilled: jump straight to what the card actually kept */
            size_t fit = (size_t)((double)landed / 3.0 * 0.85);
            if (fit > 96ull * 1024 * 1024 && fit < per) per = fit;
            else per = per * 3 / 4;
        } else {
            per = per * 3 / 4;
        }
    }
    if (per != per_asked)
        say("  [%d] VRAM %.0f MB free; buffers set to %.0f MB x3 "
            "(asked %.0f MB x3 - the card would not hold it)\n",
            idx, (double)freeb / 1048576.0, (double)per / 1048576.0,
            (double)per_asked / 1048576.0);

    auto cleanup = [&]() { cudaFree(dout); cudaFree(dsrc); cudaFree(ddst); cudaDeviceSynchronize(); };

    const size_t nf = per / sizeof(float);
    const size_t nd = per / sizeof(double);
    const size_t ni = per / sizeof(unsigned long long);
    const size_t n4 = per / sizeof(uint4);
    const size_t nw = per / sizeof(unsigned);          /* narrow formats: one word each */
    const size_t cnf = (nf + CHUNKS - 1) / CHUNKS;
    const size_t cnd = (nd + CHUNKS - 1) / CHUNKS;
    const size_t cni = (ni + CHUNKS - 1) / CHUNKS;
    const size_t cn4 = (n4 + CHUNKS - 1) / CHUNKS;
    const size_t cnw = (nw + CHUNKS - 1) / CHUNKS;

    cudaEvent_t e0, e1;
    cudaEventCreate(&e0); cudaEventCreate(&e1);

    /* ---- phase 1: bandwidth, 2 seconds of pure copy ---- */
    double bw = 0;
    {
        int rounds = 0;
        cudaEventRecord(e0);
        double t_begin = now_s();
        while (now_s() - t_begin < 2.0 && !g_stop.load()) {
            for (size_t off = 0; off < n4; off += cn4) {
                size_t cnt = std::min(cn4, n4 - off);
                int grid = (int)((cnt + 255) / 256);
                k_copy16_launch(grid, 256, (uint4 *)ddst + off, (const uint4 *)dsrc + off, cnt);
            }
            if ((ce = cudaGetLastError()) != cudaSuccess) break;
            if ((ce = cudaDeviceSynchronize()) != cudaSuccess) break;
            rounds++;
        }
        cudaEventRecord(e1);
        cudaEventSynchronize(e1);
        float ms = 0; cudaEventElapsedTime(&ms, e0, e1);
        if (ms > 0 && ce == cudaSuccess) {
            double bytes = (double)rounds * (double)n4 * 16.0 * 2.0;  /* read + write */
            bw = bytes / ((double)ms / 1000.0) / 1e9;
        }
    }
    if (ce != cudaSuccess) {
        res.errmsg = std::string("copy kernel failed: ") + cu_err(ce);
        cudaEventDestroy(e0); cudaEventDestroy(e1); cleanup(); return;
    }

    /* ---- phase 2: compute ---- */
    MonState mon;
    Verifier ver(idx, o.iters, VERIFY_WIN);

    double f32_ms = 0, f64_ms = 0, int_ms = 0;
    double f32_flops = 0, f64_flops = 0, int_ops = 0;
    double low_ms[LOW_COUNT] = {}, low_ops[LOW_COUNT] = {};
    int round = 0;
    double t_start = now_s();
    double last_report = t_start;
    double last_low_report = t_start;

    /* Which narrow loads this card can run. FP16 needs half2 arithmetic (sm_53),
     * BF16 needs the bf16 unit (sm_80), DP4A needs sm_61; TF32 / FP8 / INT4 are
     * software quantizers and run anywhere. Saying "skipped" once is better than
     * silently dropping a load type the operator asked for. */
    const int cc_here = image_cc;
    bool low_on[LOW_COUNT];
    int  low_enabled = 0;
    for (int t = 0; t < LOW_COUNT; ++t) {
        const bool want = o.lowp && ((o.low_mask >> t) & 1u) != 0;
        const bool fits = (cc_here >= LOW_TYPES[t].min_cc);
        low_on[t] = want && fits;
        if (low_on[t]) { low_enabled++; continue; }
        if (want && !fits) {
            res.low_skipped++;
            say("  [%d] %s skipped: needs sm_%d, this is sm_%d%d\n",
                idx, LOW_TYPES[t].name, LOW_TYPES[t].min_cc, res.cc_major, res.cc_minor);
        }
    }

    /* Direct3D companion. CUDA kernels are scheduled on the compute engine, so
     * Windows Task Manager's default GPU graph ("3D") barely moves during a
     * pure compute burn-in (about 30 % on a GTX 1070) even when the card is
     * fully loaded. Running a real Direct3D 11 raster load alongside the
     * compute loads keeps the 3D engine busy too, without changing what the
     * compute verification checks. It only runs in stress mode (bench needs
     * clean peak numbers); --no-3d turns it off. */
    std::atomic<bool> comp3d_stop{false};
    std::thread comp3d_th;
    GfxStats comp3d_stats;
    if (o.mode == "stress" && !o.no_3d) {
        std::string why;
        if (gfx3d_available(why)) {
            GfxOptions go;
            go.width = o.gfx_w; go.height = o.gfx_h;
            go.iters = 0; go.passes = 0;        /* adaptive */
            go.window = false;
            go.name_hint = prop.name;
            go.ordinal = idx;
            go.max_seconds = 0;                 /* stopped by comp3d_stop */
            say("  [%d] 3D companion: Direct3D 11 load runs alongside the compute loads"
                " (keeps Task Manager 3D busy); --no-3d disables\n", idx);
            comp3d_th = std::thread([&comp3d_stats, &comp3d_stop, go]() {
                GfxStats st;
                gfx3d_run(go, &comp3d_stop, nullptr, nullptr, st);
                comp3d_stats = st;
            });
        } else {
            say("  [%d] 3D companion off: %s\n", idx, why.c_str());
        }
    }

    while (!g_stop.load()) {
        double el = now_s() - t_start;
        if (o.time_sec > 0 && el >= o.time_sec) break;
        round++;

        /* verification window slides forward so the whole buffer gets covered;
         * one offset per buffer, see verify_base() */
        const size_t base_f = verify_base(nf, round);
        const size_t base_d = verify_base(nd, round);
        const size_t base_i = verify_base(ni, round);

        if (o.f32_on) {
            cudaEventRecord(e0);
            for (size_t off = 0; off < nf; off += cnf) {
                size_t cnt = std::min(cnf, nf - off);
                int grid = (int)((cnt + 255) / 256);
                k_fma32_launch(grid, 256, (float *)dout + off, cnt, off, o.iters, MUL32, ADD32);
            }
            if ((ce = cudaGetLastError()) != cudaSuccess) {
                res.errmsg = std::string("f32 kernel failed: ") + cu_err(ce); break;
            }
            cudaEventRecord(e1); cudaEventSynchronize(e1);
            float ms = 0; cudaEventElapsedTime(&ms, e0, e1);
            f32_ms += ms;
            f32_flops += 2.0 * (double)nf * o.iters * ILP;
            if (ms > 0) {
                double r = 2.0 * (double)nf * o.iters * ILP / ((double)ms / 1000.0) / 1e12;
                if (r > res.best32) res.best32 = r;
            }
            if (o.monitor) mon_sample(nvdev, mon);

            /* snapshot straight away - the buffer is reused by the next load type -
             * but recompute it on the worker so the GPU never waits for the CPU.
             * Bench mode skips it: the point there is the best possible number. */
            if (o.mode != "bench")
                ver.submit(VK_F32, dout, base_f, std::min(VERIFY_WIN, nf - base_f), round);
            res.ran_f32 = true;
        }

        if (o.f64_on && use_fp64) {
            cudaEventRecord(e0);
            for (size_t off = 0; off < nd; off += cnd) {
                size_t cnt = std::min(cnd, nd - off);
                int grid = (int)((cnt + 255) / 256);
                k_fma64_launch(grid, 256, (double *)dout + off, cnt, off, o.iters, MUL64, ADD64);
            }
            if ((ce = cudaGetLastError()) != cudaSuccess) {
                res.errmsg = std::string("f64 kernel failed: ") + cu_err(ce); break;
            }
            cudaEventRecord(e1); cudaEventSynchronize(e1);
            float ms = 0; cudaEventElapsedTime(&ms, e0, e1);
            f64_ms += ms;
            f64_flops += 2.0 * (double)nd * o.iters * ILP;
            if (ms > 0) {
                double r = 2.0 * (double)nd * o.iters * ILP / ((double)ms / 1000.0) / 1e12;
                if (r > res.best64) res.best64 = r;
            }
            if (o.monitor) mon_sample(nvdev, mon);

            if (o.mode != "bench")
                ver.submit(VK_F64, dout, base_d, std::min(VERIFY_WIN, nd - base_d), round);
        }

        if (o.int64_on) {
            cudaEventRecord(e0);
            for (size_t off = 0; off < ni; off += cni) {
                size_t cnt = std::min(cni, ni - off);
                int grid = (int)((cnt + 255) / 256);
                k_int64_launch(grid, 256, (unsigned long long *)dout + off, cnt, off, o.iters);
            }
            if ((ce = cudaGetLastError()) != cudaSuccess) {
                res.errmsg = std::string("int64 kernel failed: ") + cu_err(ce); break;
            }
            cudaEventRecord(e1); cudaEventSynchronize(e1);
            float ms = 0; cudaEventElapsedTime(&ms, e0, e1);
            int_ms += ms;
            /* 4 integer ops per element per iteration: mul, add, xor, shift */
            int_ops += 4.0 * (double)ni * o.iters * ILP;
            if (ms > 0) {
                double r = 4.0 * (double)ni * o.iters * ILP / ((double)ms / 1000.0) / 1e9;
                if (r > res.best_int) res.best_int = r;
            }
            if (o.monitor) mon_sample(nvdev, mon);

            if (o.mode != "bench")
                ver.submit(VK_I64, dout, base_i, std::min(VERIFY_WIN, ni - base_i), round);
            res.ran_i64 = true;
        }

        /* ---- narrow formats, one launch per enabled type ----
         * Same buffer as f32 (per bytes), just addressed as 32-bit words: every
         * one of the six produces exactly one word per element. */
        bool low_fail = false;
        for (int t = 0; t < LOW_COUNT && !low_fail; ++t) {
            if (!low_on[t]) continue;

            cudaEventRecord(e0);
            for (size_t off = 0; off < nw; off += cnw) {
                size_t cnt = std::min(cnw, nw - off);
                int grid = (int)((cnt + 255) / 256);
                k_low_launch(t, grid, 256, (unsigned *)dout + off, cnt, off, o.iters);
            }
            if ((ce = cudaGetLastError()) != cudaSuccess) {
                res.errmsg = std::string(LOW_TYPES[t].name) + " kernel failed: " + cu_err(ce);
                low_fail = true;
                break;
            }
            cudaEventRecord(e1); cudaEventSynchronize(e1);
            float ms = 0; cudaEventElapsedTime(&ms, e0, e1);
            {
                const double ops = LOW_TYPES[t].ops * (double)nw * o.iters;
                low_ms[t] += ms;
                low_ops[t] += ops;
                if (ms > 0) {
                    double r = ops / ((double)ms / 1000.0) / 1e12;
                    if (r > res.best_low[t]) res.best_low[t] = r;
                }
                res.ran_low[t] = true;
            }
            if (o.monitor) mon_sample(nvdev, mon);

            /* Recomputing a narrow-format window on one CPU core costs far more
             * than a round of the kernel itself, so these are checked every other
             * round with a smaller window. The window still walks the whole
             * buffer over the run; the load never waits on the verifier. */
            if (o.mode != "bench" && (round % LOW_VERIFY_EVERY) == 0) {
                int pass = round / LOW_VERIFY_EVERY;
                size_t b = verify_base(nw, pass);
                ver.submit((VKind)(VK_LOW0 + t), dout, b,
                           std::min(LOW_VERIFY_WIN, nw - b), round);
            }
        }
        if (low_fail) break;

        /* ---- live line ---- */
        double el2 = now_s() - t_start;
        if (now_s() - last_report >= 1.0) {
            last_report = now_s();
            double t32 = f32_ms > 0 ? f32_flops / (f32_ms / 1000.0) / 1e12 : 0;
            double t64 = f64_ms > 0 ? f64_flops / (f64_ms / 1000.0) / 1e12 : 0;
            double gi  = int_ms > 0 ? int_ops / (int_ms / 1000.0) / 1e9 : 0;
            /* only print the loads that are actually running - a "f32 0.00" left
             * over from --loads looks like a failed measurement */
            char buf[160];
            std::string s;
            snprintf(buf, sizeof buf, "[%3.0fs][%d] %3.0f C  %4.0f W  %4d MHz", el2, idx,
                     mon.peak_temp  >= 0 ? mon.peak_temp  : 0.0,
                     mon.peak_power >= 0 ? mon.peak_power : 0.0,
                     mon.max_clock);
            s = buf;
            if (o.f32_on)   { snprintf(buf, sizeof buf, "  f32 %.2f TFLOPS", t32); s += buf; }
            if (o.f64_on && use_fp64) { snprintf(buf, sizeof buf, "  f64 %.2f", t64); s += buf; }
            if (o.int64_on) { snprintf(buf, sizeof buf, "  int %.1f GIOPS", gi); s += buf; }
            snprintf(buf, sizeof buf, "  err %lld", ver.errs());
            s += buf;
            say("%s\n", s.c_str());
        }

        /* the narrow formats change slowly, so they get their own line every
         * three seconds instead of widening the one above */
        if (low_enabled > 0 && now_s() - last_low_report >= 3.0) {
            last_low_report = now_s();
            std::string s = "[";
            char head[64];
            snprintf(head, sizeof head, "%3.0fs][%d] lowp", el2, idx);
            s += head;
            int nfloat = 0;
            for (int t = 0; t < LOW_COUNT; ++t) {
                if (low_ms[t] <= 0 || LOW_TYPES[t].integer) continue;
                char one[64];
                snprintf(one, sizeof one, " %s %.2f", LOW_TYPES[t].name,
                         low_ops[t] / (low_ms[t] / 1000.0) / 1e12);
                s += one;
                nfloat++;
            }
            if (nfloat > 0) s += " TFLOPS";
            /* integer types are TOPS by definition; say so once at the end */
            double ti8 = 0, ti4 = 0;
            if (low_ms[LOW_I8] > 0) ti8 = low_ops[LOW_I8] / (low_ms[LOW_I8] / 1000.0) / 1e12;
            if (low_ms[LOW_I4] > 0) ti4 = low_ops[LOW_I4] / (low_ms[LOW_I4] / 1000.0) / 1e12;
            {
                char one[80];
                if (ti8 > 0) { snprintf(one, sizeof one, " | int8 %.2f TOPS", ti8); s += one; }
                if (ti4 > 0) { snprintf(one, sizeof one, " | int4 %.2f TOPS", ti4); s += one; }
            }
            say("%s\n", s.c_str());
        }
    }

    /* stop the Direct3D companion and collect what it did */
    if (comp3d_th.joinable()) {
        comp3d_stop.store(true);
        comp3d_th.join();
        res.comp3d = true;
        res.comp3d_fps = comp3d_stats.fps;
        res.comp3d_ms = comp3d_stats.avg_ms;
        res.comp3d_gpix = comp3d_stats.gpix_s;
        res.comp3d_passes = comp3d_stats.max_passes;
        res.comp3d_iters = comp3d_stats.max_iters;
        res.comp3d_verify_bad = comp3d_stats.verify_bad;
        res.comp3d_err = comp3d_stats.errmsg;
        if (!comp3d_stats.errmsg.empty())
            say("  [%d] 3D companion warning: %s\n", idx, comp3d_stats.errmsg.c_str());
        else
            say("  [%d] 3D companion done: %llu frames, %.1f fps, %.1f ms/frame,"
                " %d pass x %d iters, %.2f Gpix/s, signature bad %lld\n",
                idx, comp3d_stats.frames, comp3d_stats.fps, comp3d_stats.avg_ms,
                comp3d_stats.max_passes, comp3d_stats.max_iters, comp3d_stats.gpix_s,
                comp3d_stats.verify_bad);
    }

    /* drain the verify queue before we read the counters (and before the buffers
     * this GPU used are handed back) */
    ver.finish();
    const long long errs  = ver.errs();
    const long long vskip = ver.skips();

    if (ce != cudaSuccess) {
        if (res.errmsg.empty()) res.errmsg = std::string("CUDA error: ") + cu_err(ce);
        if (ce == cudaErrorLaunchTimeout || ce == cudaErrorUnknown)
            res.errmsg += " (looks like a Windows TDR reset: raise TdrDelay or lower -m)";
    }

    /* A round that could not be read back was never checked, so it is not a pass. */
    if (vskip > 0) {
        char b[160];
        snprintf(b, sizeof b, "%lld round(s) could not be verified (read-back failed)", vskip);
        if (res.errmsg.empty()) res.errmsg = b;
        else res.errmsg += std::string("; ") + b;
    }

    res.elapsed  = now_s() - t_start;
    res.tflops32 = f32_ms > 0 ? f32_flops / (f32_ms / 1000.0) / 1e12 : 0;
    res.tflops64 = f64_ms > 0 ? f64_flops / (f64_ms / 1000.0) / 1e12 : 0;
    res.gops_int = int_ms > 0 ? int_ops / (int_ms / 1000.0) / 1e9 : 0;
    for (int t = 0; t < LOW_COUNT; ++t)
        res.low_rate[t] = low_ms[t] > 0 ? low_ops[t] / (low_ms[t] / 1000.0) / 1e12 : 0;
    res.bw_gbs   = bw;
    res.err      = errs;
    res.ok       = (errs == 0) && res.errmsg.empty();

    res.peak_temp   = mon.peak_temp;
    res.peak_power  = mon.peak_power;
    res.plimit_min = mon.plimit_min;
    res.plimit_max = mon.plimit_max;
    res.min_clock   = (mon.min_clock == (1 << 30)) ? 0 : mon.min_clock;
    res.max_clock   = mon.max_clock;
    res.thr_thermal = mon.thr_thermal;
    res.thr_power   = mon.thr_power;
    res.samples     = mon.samples;

    cudaEventDestroy(e0); cudaEventDestroy(e1);
    cleanup();
}

/* ---------------------------------------------------------------- report */

static void print_results(const std::vector<GpuResult> &rs, const Opt &o)
{
    say("\nResults\n");
    for (const auto &r : rs) {
        say("  [%d] %s  (sm_%d%d, %d SM, %.0f MB)\n",
            r.index, r.name.c_str(), r.cc_major, r.cc_minor, r.sm,
            (double)r.mem_total / 1048576.0);
        if (!r.errmsg.empty()) {
            say("      FAILED: %s\n", r.errmsg.c_str());
            continue;
        }
        if (r.mode == "memtest") {
            say("      %.1fs  |  %.0f MB tested  |  %d pattern run(s)  |  bad words %lld\n",
                r.elapsed, (double)r.mem_bytes_tested / 1048576.0, r.patterns_run, r.mem_bad);
            if (r.has_first_bad)
                say("      first bad word at buffer offset %.0f (word %llu)\n",
                    (double)r.first_bad * 8.0, r.first_bad);
        } else if (r.mode == "fill") {
            say("      %.1fs  |  write %.0f GB/s  |  bad words %lld\n",
                r.elapsed, r.bw_gbs, r.mem_bad);
            if (r.has_first_bad)
                say("      first bad word at buffer offset %.0f (word %llu)\n",
                    (double)r.first_bad * 8.0, r.first_bad);
        } else if (r.mode == "gfx") {
            say("      %.1fs  |  %llu frames  |  %.1f fps  |  %.1f ms/frame"
                "  |  %dx%d, %d pass x %d iters  |  %.2f Gpix/s\n",
                r.elapsed, r.gfx_frames, r.gfx_fps, r.gfx_ms,
                r.gfx_w, r.gfx_h, r.gfx_passes, r.gfx_iters, r.gfx_gpix);
            say("      signature check: %lld read-back(s), %lld mismatching pixel(s)"
                "  |  adapter %s\n",
                r.gfx_verify_runs, r.gfx_verify_bad, r.gfx_adapter.c_str());
        } else if (r.mode == "bench") {
            say("      %.1fs  |  peak FP32 %.2f TFLOPS  |  FP64 %.2f  |  INT64 %.1f GIOPS"
                "  |  BW %.2f TB/s\n",
                r.elapsed, r.best32, r.best64, r.best_int, r.bw_gbs / 1000.0);
        } else {
            char f32s[32], f64s[32], i64s[32];
            if (r.ran_f32) snprintf(f32s, sizeof f32s, "%.2f TFLOPS", r.tflops32);
            else           snprintf(f32s, sizeof f32s, "skipped");
            if (r.ran_i64) snprintf(i64s, sizeof i64s, "%.1f GIOPS", r.gops_int);
            else           snprintf(i64s, sizeof i64s, "skipped");
            if (o.f64_on && !r.fp64_skipped) snprintf(f64s, sizeof f64s, "%.2f TFLOPS", r.tflops64);
            else                             snprintf(f64s, sizeof f64s, "skipped");
            say("      %.1fs  |  FP32 %s  |  FP64 %s  |  INT64 %s"
                "  |  BW %.2f TB/s  |  errors %lld\n",
                r.elapsed, f32s, f64s, i64s, r.bw_gbs / 1000.0, r.err);
        }
        /* narrow formats: one line, only the ones that actually ran.
         * "FP16 12.34 TFLOPS | ... | INT8 44.1 TOPS" - the unit per type, because
         * the integer ones are TOPS and the float ones TFLOPS. */
        {
            std::string s;
            for (int t = 0; t < LOW_COUNT; ++t) {
                if (!r.ran_low[t]) continue;
                char one[64];
                double v = (r.mode == "bench") ? r.best_low[t] : r.low_rate[t];
                snprintf(one, sizeof one, "%s%s %.2f %s", s.empty() ? "" : "  |  ",
                         LOW_TYPES[t].name, v, LOW_TYPES[t].unit);
                s += one;
            }
            if (!s.empty())
                say("      %s%s\n", r.mode == "bench" ? "peak " : "", s.c_str());
        }
        if (r.fp64_skipped)
            say("      fp64 skipped (1/64 rate on this card; --fp64 forces it)\n");
        if (r.comp3d) {
            if (!r.comp3d_err.empty())
                say("      3D companion FAILED: %s\n", r.comp3d_err.c_str());
            else
                say("      3D companion: %.1f fps  |  %.1f ms/frame  |  %d pass x %d iters"
                    "  |  %.2f Gpix/s  |  signature bad %lld\n",
                    r.comp3d_fps, r.comp3d_ms, r.comp3d_passes, r.comp3d_iters,
                    r.comp3d_gpix, r.comp3d_verify_bad);
        }
        if (r.samples > 0) {
            /* "max power" is the highest instantaneous reading of THIS run, and the
             * cap is the one enforced during THIS run - it is not the card's spec
             * sheet number, and on a laptop it even moves while the CPU is busy. */
            say("      max temp %.0f C / max power %.0f W", r.peak_temp, r.peak_power);
            /* the enforced limit differs per card (50 W laptop part .. 600 W H100) and
             * can move during the run, so show the whole span when it does. NVML reports
             * milliwatts, so compare in whole watts - 89.999 vs 90.001 would otherwise
             * print a silly "90-90 W". */
            if (r.plimit_max > 0) {
                long lim_lo = lround(r.plimit_min), lim_hi = lround(r.plimit_max);
                if (lim_lo == lim_hi) say(" (cap this run %ld W)", lim_hi);
                else say(" (cap this run %ld-%ld W)", lim_lo, lim_hi);
                if (r.peak_power > 0)
                    say(", %.0f%% of cap", 100.0 * r.peak_power / r.plimit_max);
            }
            say("  |  SM %d-%d MHz  |  thermal-throttle %d / power-throttle %d of %d samples\n",
                r.min_clock, r.max_clock, r.thr_thermal, r.thr_power, r.samples);
        }
        say("      verdict %s\n", r.ok ? "PASS" : "FAIL");
    }

    if (!o.csv.empty()) {
        FILE *f = fopen(o.csv.c_str(), "w");
        if (f) {
            fprintf(f, "index,name,cc,sm,mem_total_mb,elapsed_s,tflops_fp32,tflops_fp64,"
                       "gops_int64,bw_gbs,errors,peak_temp_c,peak_power_w,power_limit_w,"
                       "power_limit_min_w,min_clock_mhz,max_clock_mhz,thermal_throttle,"
                       "power_throttle,samples,verdict,errmsg,"
                       "mode,mem_bad_words,best_fp32_tflops,best_fp64_tflops,best_int64_gops,"
                       "tflops_fp16,tflops_bf16,tflops_tf32,tflops_fp8,tops_int8,tops_int4,"
                       "gfx_frames,gfx_fps,gfx_frame_ms,gfx_res,gfx_passes,gfx_iters,"
                       "gfx_gpix_s,gfx_verify_runs,gfx_verify_bad\n");
            for (const auto &r : rs) {
                /* -1 = this load was not part of the run (--loads), same convention
                 * the narrow formats already use */
                const double t32 = r.ran_f32 ? r.tflops32 : -1.0;
                const double t64 = (o.f64_on && !r.fp64_skipped) ? r.tflops64 : -1.0;
                const double gi  = r.ran_i64 ? r.gops_int : -1.0;
                fprintf(f, "%d,\"%s\",%d%d,%d,%.0f,%.1f,%.4f,%.4f,%.2f,%.1f,%lld,%.0f,%.0f,"
                           "%.0f,%.0f,%d,%d,%d,%d,%d,%s,\"%s\","
                           "%s,%lld,%.4f,%.4f,%.2f,"
                           "%.2f,%.2f,%.2f,%.2f,%.2f,%.2f,"
                           "%llu,%.2f,%.2f,%dx%d,%d,%d,%.2f,%lld,%lld\n",
                        r.index, r.name.c_str(), r.cc_major, r.cc_minor, r.sm,
                        (double)r.mem_total / 1048576.0, r.elapsed, t32, t64,
                        gi, r.bw_gbs, r.err, r.peak_temp, r.peak_power, r.plimit_max,
                        r.plimit_min,
                        r.min_clock, r.max_clock, r.thr_thermal, r.thr_power, r.samples,
                        r.ok ? "PASS" : "FAIL", r.errmsg.c_str(),
                        r.mode.c_str(), r.mem_bad, r.best32, r.best64, r.best_int,
                        r.ran_low[LOW_F16] ? r.low_rate[LOW_F16] : -1.0,
                        r.ran_low[LOW_BF16] ? r.low_rate[LOW_BF16] : -1.0,
                        r.ran_low[LOW_TF32] ? r.low_rate[LOW_TF32] : -1.0,
                        r.ran_low[LOW_FP8] ? r.low_rate[LOW_FP8] : -1.0,
                        r.ran_low[LOW_I8] ? r.low_rate[LOW_I8] : -1.0,
                        r.ran_low[LOW_I4] ? r.low_rate[LOW_I4] : -1.0,
                        r.gfx_frames, r.gfx_fps, r.gfx_ms, r.gfx_w, r.gfx_h,
                        r.gfx_passes, r.gfx_iters, r.gfx_gpix,
                        r.gfx_verify_runs, r.gfx_verify_bad);
            }
            fclose(f);
            say("\nCSV written to %s\n", o.csv.c_str());
        } else {
            say("\ncannot write CSV: %s\n", o.csv.c_str());
        }
    }

    if (!o.json.empty()) {
        FILE *f = fopen(o.json.c_str(), "w");
        if (f) {
            fprintf(f, "{\n  \"tool\": \"gpustress\",\n  \"gpus\": [\n");
            for (size_t k = 0; k < rs.size(); ++k) {
                const auto &r = rs[k];
                fprintf(f, "    {\n");
                fprintf(f, "      \"index\": %d,\n", r.index);
                fprintf(f, "      \"mode\": \"%s\",\n", r.mode.c_str());
                fprintf(f, "      \"name\": \"%s\",\n", r.name.c_str());
                fprintf(f, "      \"compute_capability\": \"%d.%d\",\n", r.cc_major, r.cc_minor);
                fprintf(f, "      \"sm_count\": %d,\n", r.sm);
                fprintf(f, "      \"mem_total_mb\": %.0f,\n", (double)r.mem_total / 1048576.0);
                fprintf(f, "      \"elapsed_s\": %.1f,\n", r.elapsed);
                fprintf(f, "      \"tflops_fp32\": %.4f,\n", r.ran_f32 ? r.tflops32 : -1.0);
                fprintf(f, "      \"tflops_fp64\": %.4f,\n",
                        (o.f64_on && !r.fp64_skipped) ? r.tflops64 : -1.0);
                fprintf(f, "      \"gops_int64\": %.2f,\n", r.ran_i64 ? r.gops_int : -1.0);
                fprintf(f, "      \"bw_gbs\": %.2f,\n", r.bw_gbs);
                fprintf(f, "      \"mem_bad_words\": %lld,\n", r.mem_bad);
                fprintf(f, "      \"first_bad_byte\": %.0f,\n",
                        r.has_first_bad ? (double)r.first_bad * 8.0 : -1.0);
                fprintf(f, "      \"best_fp32_tflops\": %.4f,\n", r.best32);
                fprintf(f, "      \"best_fp64_tflops\": %.4f,\n", r.best64);
                fprintf(f, "      \"best_int64_gops\": %.2f,\n", r.best_int);
                fprintf(f, "      \"tflops_fp16\": %.2f,\n", r.ran_low[LOW_F16] ? r.low_rate[LOW_F16] : -1.0);
                fprintf(f, "      \"tflops_bf16\": %.2f,\n", r.ran_low[LOW_BF16] ? r.low_rate[LOW_BF16] : -1.0);
                fprintf(f, "      \"tflops_tf32\": %.2f,\n", r.ran_low[LOW_TF32] ? r.low_rate[LOW_TF32] : -1.0);
                fprintf(f, "      \"tflops_fp8\": %.2f,\n", r.ran_low[LOW_FP8] ? r.low_rate[LOW_FP8] : -1.0);
                fprintf(f, "      \"tops_int8\": %.2f,\n", r.ran_low[LOW_I8] ? r.low_rate[LOW_I8] : -1.0);
                fprintf(f, "      \"tops_int4\": %.2f,\n", r.ran_low[LOW_I4] ? r.low_rate[LOW_I4] : -1.0);
                fprintf(f, "      \"gfx_frames\": %llu,\n", r.gfx_frames);
                fprintf(f, "      \"gfx_fps\": %.2f,\n", r.gfx_fps);
                fprintf(f, "      \"gfx_frame_ms\": %.2f,\n", r.gfx_ms);
                fprintf(f, "      \"gfx_resolution\": \"%dx%d\",\n", r.gfx_w, r.gfx_h);
                fprintf(f, "      \"gfx_passes\": %d,\n", r.gfx_passes);
                fprintf(f, "      \"gfx_iters\": %d,\n", r.gfx_iters);
                fprintf(f, "      \"gfx_gpix_s\": %.2f,\n", r.gfx_gpix);
                fprintf(f, "      \"gfx_verify_runs\": %lld,\n", r.gfx_verify_runs);
                fprintf(f, "      \"gfx_verify_bad\": %lld,\n", r.gfx_verify_bad);
                fprintf(f, "      \"gfx_adapter\": \"%s\",\n", r.gfx_adapter.c_str());
                fprintf(f, "      \"gfx3d_companion\": %s,\n", r.comp3d ? "true" : "false");
                fprintf(f, "      \"gfx3d_fps\": %.2f,\n", r.comp3d_fps);
                fprintf(f, "      \"gfx3d_frame_ms\": %.2f,\n", r.comp3d_ms);
                fprintf(f, "      \"gfx3d_gpix_s\": %.2f,\n", r.comp3d_gpix);
                fprintf(f, "      \"gfx3d_passes\": %d,\n", r.comp3d_passes);
                fprintf(f, "      \"gfx3d_iters\": %d,\n", r.comp3d_iters);
                fprintf(f, "      \"gfx3d_verify_bad\": %lld,\n", r.comp3d_verify_bad);
                fprintf(f, "      \"errors\": %lld,\n", r.err);
                fprintf(f, "      \"peak_temp_c\": %.0f,\n", r.peak_temp);
                fprintf(f, "      \"peak_power_w\": %.0f,\n", r.peak_power);
                fprintf(f, "      \"power_limit_w\": %.0f,\n", r.plimit_max);
                fprintf(f, "      \"power_limit_min_w\": %.0f,\n", r.plimit_min);
                fprintf(f, "      \"min_clock_mhz\": %d,\n", r.min_clock);
                fprintf(f, "      \"max_clock_mhz\": %d,\n", r.max_clock);
                fprintf(f, "      \"thermal_throttle_samples\": %d,\n", r.thr_thermal);
                fprintf(f, "      \"power_throttle_samples\": %d,\n", r.thr_power);
                fprintf(f, "      \"verdict\": \"%s\",\n", r.ok ? "PASS" : "FAIL");
                fprintf(f, "      \"error_message\": \"%s\"\n", r.errmsg.c_str());
                fprintf(f, "    }%s\n", (k + 1 < rs.size()) ? "," : "");
            }
            fprintf(f, "  ]\n}\n");
            fclose(f);
            say("JSON written to %s\n", o.json.c_str());
        } else {
            say("cannot write JSON: %s\n", o.json.c_str());
        }
    }
}

/* ---------------------------------------------------------------- help / list */

static void usage()
{
    printf(
        "gpustress - GPU compute stress test\n"
        "  FP32/FP64 FMA + INT64 + FP16/BF16/TF32/FP8/INT8/INT4 + memory bandwidth,\n"
        "  every result recomputed on the CPU and checked.\n\n"
        "usage: gpustress [options]         (add --cli when you run the GUI build)\n\n"
        "  --cli               run as the console tool instead of opening the window\n"
        "  -l, --list          list GPUs with temperature/power, then exit\n"
        "      --preflight     check driver / NVML / kernel images, then exit\n"
        "      --mode M        stress (default) | memtest | fill | bench | gfx\n"
        "                        stress  = FMA + INT64 + bandwidth burn-in, CPU-verified\n"
        "                        memtest = VRAM cell test with classic patterns\n"
        "                        fill    = write-only VRAM saturation\n"
        "                        bench   = short run, reports peak numbers, no verification\n"
        "                        gfx     = Direct3D 11 raster load. The only mode that\n"
        "                                  moves Task Manager's \"3D\" engine: CUDA kernels\n"
        "                                  are scheduled on the compute engine instead.\n"
        "  -t, --time N        duration in seconds, default 60; 0 = until Ctrl+C\n"
        "  -m, --mem P         percent of free VRAM to occupy, default 80\n"
        "  -g, --gpu N         only stress GPU N (default: all)\n"
        "      --iters N       operations per element per round, default 64\n"
        "      --loads LIST    run exactly these loads (comma separated):\n"
        "                        fp32,fp64,int64,fp16,bf16,tf32,fp8,int8,int4\n"
        "                        e.g. --loads fp8,int8 = only the 8-bit ones\n"
        "      --int           integer loads only (cooler, still catches errors)\n"
        "      --fp64          force the FP64 phase on (default: only on full-rate cards)\n"
        "      --no-fp64       never run FP64 (weak on gaming cards)\n"
        "      --no-lowp       skip the narrow formats (FP16 BF16 TF32 FP8 INT8 INT4)\n"
        "      --no-monitor    do not read temperature/power/clocks\n"
        "      --gfx-res WxH   render target for --mode gfx, default 1920x1080\n"
        "      --gfx-iters N   pixel-shader loop count, 0 = adaptive (default)\n"
        "      --gfx-passes N  full-screen draws per frame, 0 = adaptive (default)\n"
        "      --gfx-window    show the render target (default: offscreen, no window)\n"
        "      --no-3d         stress mode: do not run the Direct3D companion load\n"
        "                      (stress runs it by default so Task Manager's 3D graph\n"
        "                       stays busy; --with-3d puts it back)\n"
        "      --selftest      3-second self test (kernels load, results correct)\n"
        "      --csv PATH      also write results as CSV\n"
        "      --json PATH     also write results as JSON\n"
        "  -h, --help          show this help\n\n"
        "exit codes: 0 ok, 1 numeric errors found, 2 environment/argument problem\n");
}

static void list_gpus()
{
    int n = 0;
    cudaError_t ce = cudaGetDeviceCount(&n);
    if (ce != cudaSuccess) {
        printf("cannot query device count: %s\n", cu_err(ce));
        printf("(no NVIDIA GPU, or the driver is not working)\n");
        exit(2);
    }
    printf("gpustress - %d NVIDIA GPU(s)\n", n);
    int drv = 0;
    if (cudaDriverGetVersion(&drv) == cudaSuccess)
        printf("driver supports CUDA %d.%d\n", drv / 1000, (drv % 1000) / 10);
    printf("\n");
    for (int i = 0; i < n; ++i) {
        cudaDeviceProp p{};
        if (cudaGetDeviceProperties(&p, i) != cudaSuccess) continue;
        printf("  [%d] %-42s sm_%d%d  %2d SM  %.0f MB\n", i, p.name, p.major, p.minor,
               p.multiProcessorCount, (double)p.totalGlobalMem / 1048576.0);
    }
    if (g_nvml.ready) {
        printf("\nlive status (NVML):\n");
        for (int i = 0; i < n; ++i) {
            nvmlDevice_t d = nullptr;
            if (!g_nvml.GetHandle || g_nvml.GetHandle(i, &d) != 0 || !d) continue;
            unsigned int t = 0, pw = 0, clk = 0, lim = 0;
            NvmlUtil u{};
            if (g_nvml.GetTemp)       g_nvml.GetTemp(d, 0, &t);
            if (g_nvml.GetPower)      g_nvml.GetPower(d, &pw);
            if (g_nvml.GetPowerLimit) g_nvml.GetPowerLimit(d, &lim);
            if (g_nvml.GetClock)      g_nvml.GetClock(d, 1, &clk);
            if (g_nvml.GetUtil)       g_nvml.GetUtil(d, &u);
            printf("  [%d] %u C  %u/%u W  %u MHz  util %u%%\n",
                   i, t, pw / 1000, lim / 1000, clk, u.gpu);
        }
    } else {
        printf("\n(NVML unavailable, no temperature/power readings)\n");
    }
}

/* Environment check before anything is stressed. Every line starts with OK /
 * WARN / FAIL so a human and the GUI read it the same way. Exit 0 when nothing
 * is actually broken: a WARN still lets a run start. */
static int preflight()
{
    int fails = 0, warns = 0;

    printf("preflight\n");

    if (!drv::init()) {
        printf("FAIL driver-api  %s\n", drv::api().why);
        return 2;
    }
    {
        int dv = drv::driverVersion();
        printf("OK   driver-api  nvcuda.dll, driver %d.%d\n", dv / 1000, (dv % 1000) / 10);
    }

    if (!g_nvml.ready) {
        printf("WARN nvml        nvml.dll unavailable - no temperature / power / fan readings\n");
        warns++;
    } else {
        printf("OK   nvml        nvml.dll, sensors available\n");
    }

    int n = 0;
    if (cudaGetDeviceCount(&n) != cudaSuccess || n <= 0) {
        printf("FAIL devices     no NVIDIA GPU visible (driver not installed or not loaded)\n");
        return 2;
    }
    printf("OK   devices     %d GPU(s)\n", n);

    for (int i = 0; i < n; ++i) {
        cudaDeviceProp p{};
        if (cudaGetDeviceProperties(&p, i) != cudaSuccess) {
            printf("FAIL device %d    cannot query properties\n", i);
            fails++;
            continue;
        }
        printf("OK   device %d    %s  sm_%d%d  %d SM  %.0f MB\n",
               i, p.name, p.major, p.minor, p.multiProcessorCount,
               (double)p.totalGlobalMem / 1048576.0);

        const KImage *k = drv::pick_image(p.major, p.minor);
        if (k) {
            printf("OK   image %d     sm_%d%d cubin embedded (native code)\n", i, k->major, k->minor);
        } else {
            printf("WARN image %d     no cubin for sm_%d%d - PTX fallback will be JIT-compiled "
                   "(slow first start)\n", i, p.major, p.minor);
            warns++;
        }

        if (g_nvml.ready && g_nvml.GetHandle && g_nvml.GetMem) {
            nvmlDevice_t d = nullptr;
            if (g_nvml.GetHandle(i, &d) == 0 && d) {
                NvmlMem m{};
                if (g_nvml.GetMem(d, &m) == 0 && m.total > 0) {
                    double tot = (double)m.total / 1073741824.0;
                    double use = (double)m.used  / 1073741824.0;
                    printf("OK   vram %d      %.1f GB free of %.1f GB (%.0f%% in use)\n",
                           i, tot - use, tot, 100.0 * use / (double)m.total);
                    if (use / (double)m.total > 0.5) {
                        printf("WARN vram %d      more than half of VRAM is taken - close other "
                               "GPU apps for a full-size run\n", i);
                        warns++;
                    }
                }
            }
        }
    }

    printf("\npreflight: %s\n", fails ? "problems found" : (warns ? "OK with warnings" : "all clear"));
    return fails ? 2 : 0;
}

/* ---------------------------------------------------------------- main */

/* Strict integer parsing: the whole token must be a number and inside [lo, hi].
 * Plain atoi() would silently turn "-t abc" into 0, i.e. "run until Ctrl+C" -
 * a typo would start an endless burn on a machine nobody is watching. */
static int arg_int(const char *name, const char *s, int lo, int hi)
{
    char *end = nullptr;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (end == s || *end != '\0' || errno == ERANGE || v < (long)lo || v > (long)hi) {
        fprintf(stderr, "%s expects an integer in %d..%d, got '%s'\n", name, lo, hi, s);
        exit(2);
    }
    return (int)v;
}

/* One token of --loads. Returns false for anything that is not a load name so the
 * caller can print the whole menu instead of guessing which synonym was meant. */
static bool apply_load(Opt &o, const char *tok)
{
    if (!strcmp(tok, "fp32"))  { o.f32_on   = true; return true; }
    if (!strcmp(tok, "fp64"))  { o.f64_on   = true; o.fp64 = 1; return true; }
    if (!strcmp(tok, "int64")) { o.int64_on = true; return true; }
    for (int t = 0; t < LOW_COUNT; ++t)
        if (!strcmp(tok, LOW_TYPES[t].name)) { o.low_mask |= 1u << t; return true; }
    return false;
}

/* Called by the GUI's wWinMain when the binary is started with --cli, so one
 * exe carries both the mouse front end and the scriptable console tool. */
int gpustress_cli_main(int argc, char **argv)
{
#ifdef _WIN32
    SetConsoleOutputCP(CP_UTF8);
#endif

    Opt o;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto need = [&](const char *name) -> const char * {
            if (i + 1 >= argc) { printf("%s needs a value\n", name); exit(2); }
            return argv[++i];
        };
        if (a == "-h" || a == "--help")      { usage(); return 0; }
        else if (a == "--cli")               { /* consumed by the GUI entry point */ }
        else if (a == "-l" || a == "--list") o.list_only = true;
        else if (a == "-t" || a == "--time") o.time_sec  = arg_int("--time",  need("--time"),  0, 604800);
        else if (a == "-m" || a == "--mem")  o.mem_pct   = arg_int("--mem",   need("--mem"),   5, 98);
        else if (a == "-g" || a == "--gpu")  o.gpu       = arg_int("--gpu",   need("--gpu"),   0, 255);
        else if (a == "--iters")             o.iters     = arg_int("--iters", need("--iters"), 1, 100000);
        else if (a == "--int")               { o.int_only = true; o.f32_on = false; o.fp64 = 2;
                                              o.f64_on = false; o.low_mask = 0x30u; }
        else if (a == "--fp64")              { o.fp64 = 1; o.f64_on = true; }
        else if (a == "--no-fp64")           { o.fp64 = 2; o.f64_on = false; }
        else if (a == "--lowp")              o.low_mask = 0x3Fu;
        else if (a == "--no-lowp")           o.low_mask = 0u;
        else if (a == "--loads") {
            /* --loads fp32,int64,fp16,fp8 : run exactly these, nothing else.
             * Everything is switched off first so the list is the whole truth. */
            std::string list = need("--loads");
            o.int_only = false;
            o.f32_on = o.f64_on = o.int64_on = false;
            o.fp64 = 2;
            o.low_mask = 0u;
            size_t p = 0;
            while (p <= list.size()) {
                size_t q = list.find(',', p);
                if (q == std::string::npos) q = list.size();
                std::string tok = list.substr(p, q - p);
                while (!tok.empty() && (tok.front() == ' ' || tok.front() == '\t')) tok.erase(tok.begin());
                while (!tok.empty() && (tok.back() == ' '  || tok.back() == '\t')) tok.pop_back();
                if (!tok.empty()) {
                    if (!apply_load(o, tok.c_str())) {
                        printf("--loads: unknown load '%s'\n"
                               "  pick from fp32, fp64, int64, fp16, bf16, tf32, fp8, int8, int4\n",
                               tok.c_str());
                        return 2;
                    }
                }
                if (q == list.size()) break;
                p = q + 1;
            }
            if (!o.f32_on && !o.f64_on && !o.int64_on && o.low_mask == 0) {
                printf("--loads: nothing selected\n");
                return 2;
            }
        }
        else if (a == "--no-monitor")        o.monitor   = false;
        else if (a == "--selftest")          o.selftest  = true;
        else if (a == "--preflight")         o.preflight = true;
        else if (a == "--mode") {
            const char *m = need("--mode");
            if (strcmp(m, "stress") != 0 && strcmp(m, "memtest") != 0 &&
                strcmp(m, "fill")   != 0 && strcmp(m, "bench")   != 0 &&
                strcmp(m, "gfx")    != 0) {
                printf("--mode expects stress | memtest | fill | bench | gfx, got '%s'\n", m);
                return 2;
            }
            o.mode = m;
        }
        else if (a == "--gfx-res") {
            const char *v = need("--gfx-res");
            int w = 0, h = 0;
            if (sscanf(v, "%dx%d", &w, &h) != 2 || w < 64 || h < 64 ||
                w > 16384 || h > 16384) {
                printf("--gfx-res expects WIDTHxHEIGHT with both in 64..16384, got '%s'\n", v);
                return 2;
            }
            o.gfx_w = w; o.gfx_h = h;
        }
        else if (a == "--gfx-iters")  o.gfx_iters  = arg_int("--gfx-iters",  need("--gfx-iters"),  0, 4096);
        else if (a == "--gfx-passes") o.gfx_passes = arg_int("--gfx-passes", need("--gfx-passes"), 0, 256);
        else if (a == "--gfx-window") o.gfx_window = true;
        else if (a == "--no-3d")      o.no_3d = true;
        else if (a == "--with-3d")    o.no_3d = false;
        else if (a == "--csv")               o.csv       = need("--csv");
        else if (a == "--json")              o.json      = need("--json");
        else { printf("unknown option: %s (try -h)\n", a.c_str()); return 2; }
    }

    /* ranges were enforced by arg_int() above */
    o.lowp = (o.low_mask & 0x3Fu) != 0;
    if (o.selftest) o.time_sec = 3;

    nvml_load();   /* always try; --no-monitor only stops the sampling */

    if (o.preflight) {
        int rc = preflight();
        if (g_nvml.Shutdown) g_nvml.Shutdown();
        return rc;
    }

    /* Resolve the driver entry points before anything touches CUDA. There is no
     * runtime to do this for us -- that is the whole point of the change. */
    if (!drv::init()) {
        printf("gpustress: %s\n", drv::api().why);
        if (g_nvml.Shutdown) g_nvml.Shutdown();
        return 2;
    }

    if (o.list_only) { list_gpus(); if (g_nvml.Shutdown) g_nvml.Shutdown(); return 0; }

    int ndev = 0;
    cudaError_t ce = cudaGetDeviceCount(&ndev);
    if (ce != cudaSuccess || ndev <= 0) {
        printf("no NVIDIA GPU found: %s\n", cu_err(ce));
        printf("check the driver (does nvidia-smi work?)\n");
        if (g_nvml.Shutdown) g_nvml.Shutdown();
        return 2;
    }

    std::vector<int> pick;
    if (o.gpu >= 0) {
        if (o.gpu >= ndev) { printf("GPU %d does not exist (%d present)\n", o.gpu, ndev); return 2; }
        pick.push_back(o.gpu);
    } else {
        for (int i = 0; i < ndev; ++i) pick.push_back(i);
    }

    signal(SIGINT, on_sigint);
#ifdef _WIN32
    SetConsoleCtrlHandler([](DWORD) -> BOOL { g_stop.store(true); return TRUE; }, TRUE);
#endif

    {
        int drv = 0; cudaDriverGetVersion(&drv);
        say("gpustress - CUDA driver %d.%d (driver API, no runtime linked)\n",
            drv / 1000, (drv % 1000) / 10);
        if (o.selftest)
            say("self test: 3 seconds\n");
        else if (o.mode == "gfx") {
            if (o.time_sec == 0)
                say("gfx: unlimited (Ctrl+C to stop); %dx%d render target; %zu GPU(s)\n",
                    o.gfx_w, o.gfx_h, pick.size());
            else
                say("gfx: %d seconds; %dx%d render target; %zu GPU(s)\n",
                    o.time_sec, o.gfx_w, o.gfx_h, pick.size());
        }
        else if (o.time_sec == 0)
            say("%s: unlimited (Ctrl+C to stop); VRAM %d%%; %zu GPU(s)\n",
                o.mode.c_str(), o.mem_pct, pick.size());
        else if (o.mode != "stress")
            say("%s: %d seconds; VRAM %d%%; %zu GPU(s)\n",
                o.mode.c_str(), o.time_sec, o.mem_pct, pick.size());
        else
            say("stress: %d seconds; VRAM %d%%; %zu GPU(s)\n", o.time_sec, o.mem_pct, pick.size());
        say("\n");
    }

    std::vector<GpuResult> results(pick.size());
    std::vector<std::thread> th;

    for (size_t k = 0; k < pick.size(); ++k) {
        int idx = pick[k];
        results[k].index = idx;
        nvmlDevice_t d = nullptr;
        if (g_nvml.ready && g_nvml.GetHandle) g_nvml.GetHandle(idx, &d);
        th.emplace_back([&, k, idx, d]() { run_gpu(idx, o, results[k], d); });
    }
    for (auto &t : th) t.join();

    print_results(results, o);
    if (g_nvml.Shutdown) g_nvml.Shutdown();

    for (const auto &r : results) {
        if (!r.errmsg.empty()) return 2;
        if (r.err != 0)        return 1;
    }
    return 0;
}

/* Linux / WSL: the console build has no GUI to host gpustress_cli_main(), so
 * provide the process entry point here. On Windows gui.cpp's wWinMain() calls
 * gpustress_cli_main() after seeing --cli. */
#ifndef _WIN32
int main(int argc, char **argv)
{
    return gpustress_cli_main(argc, argv);
}
#endif
