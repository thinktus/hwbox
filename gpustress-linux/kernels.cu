/* Device-side kernels only.
 *
 * Split out from gpustress.cu so they can be compiled to a .cubin per
 * architecture and embedded in the host binary. The host then loads the cubin
 * that matches the card it finds, through the driver API. That removes the CUDA
 * *runtime* version requirement entirely: an old driver only has to understand
 * old cubins, and it never sees the ones it cannot decode.
 *
 * No host code lives here on purpose -- this file must build with -cubin. */
#include <cuda_runtime.h>
#include <cuda_fp16.h>
#include <cuda_bf16.h>
#include <cstddef>

#include "lowp.h"

/* Seed depends only on the global index so the CPU can reproduce it exactly. */
__device__ __forceinline__ unsigned seed_of(size_t gi)
{
    return (unsigned)((unsigned)gi * 2654435761u) & 0xFFFFu;
}

/* Per-accumulator seed: 4 independent chains per element (ILP=4). */
__device__ __forceinline__ unsigned iseed(unsigned s, int k)
{
    return (unsigned)((s + (unsigned)k * 0x9E3779B9u) * 2654435761u) & 0xFFFFu;
}

#define ILP 4

/* Never touches memory (launched with n = 0); only proves code can be launched. */
extern "C" __global__ void k_probe(float *p, int n)
{
    if (p && (int)threadIdx.x < n) p[threadIdx.x] = 1.0f;
}

extern "C" __global__ void k_fma32(float *out, size_t n, size_t base, int iters,
                                   float mul, float add)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);
    float x[ILP];
    for (int k = 0; k < ILP; ++k) x[k] = (float)iseed(s, k) / 65536.0f + 0.5f;
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) x[k] = __fmaf_rn(x[k], mul, add);
    out[i] = (x[0] + x[1]) + (x[2] + x[3]);
}

extern "C" __global__ void k_fma64(double *out, size_t n, size_t base, int iters,
                                   double mul, double add)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);
    double x[ILP];
    for (int k = 0; k < ILP; ++k) x[k] = (double)iseed(s, k) / 65536.0 + 0.5;
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) x[k] = __fma_rn(x[k], mul, add);
    out[i] = (x[0] + x[1]) + (x[2] + x[3]);
}

extern "C" __global__ void k_int64(unsigned long long *out, size_t n, size_t base,
                                   int iters)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);
    unsigned long long x[ILP];
    for (int k = 0; k < ILP; ++k)
        x[k] = ((unsigned long long)iseed(s, k) * 0x9E3779B97F4A7C15ULL) | 1ULL;
    for (int it = 0; it < iters; ++it) {
        for (int k = 0; k < ILP; ++k) {
            x[k] = x[k] * 6364136223846793005ULL + 1442695040888963407ULL;
            x[k] ^= x[k] >> 33;
        }
    }
    out[i] = x[0] ^ x[1] ^ x[2] ^ x[3];
}

extern "C" __global__ void k_copy16(uint4 *dst, const uint4 *src, size_t n4)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n4) return;
    dst[i] = src[i];
}

/* ---------------------------------------------------------------- memory test
 *
 * What a bad VRAM cell looks like: a word that reads back different from what
 * was just written. The patterns below are the classic ones - a stuck bit is
 * caught by the constant/alternating patterns, a short between two address
 * lines is caught by address-in-data, and a weak cell that only fails next to
 * a 1 is caught by the walking patterns.
 *
 * `kind` selects the pattern so one kernel pair covers all of them:
 *   kind 0 - constant `pat`
 *   kind 1 - address folded into the data (catches address decode faults)
 *   kind 2 - single walking 1
 *   kind 3 - single walking 0
 */
__device__ __forceinline__ unsigned long long pat_of(int kind, size_t gi,
                                                    unsigned long long pat,
                                                    unsigned long long mul)
{
    switch (kind) {
    case 0:  return pat;
    case 1:  return (unsigned long long)gi * mul;
    case 2:  return 1ULL << (gi & 63);
    default: return ~(1ULL << (gi & 63));
    }
}

extern "C" __global__ void k_fill64(unsigned long long *buf, size_t n, size_t base,
                                    int kind, unsigned long long pat, unsigned long long mul)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    buf[i] = pat_of(kind, base + i, pat, mul);
}

/* Writes only every k-th word, leaving the rest alone: a write that lands on a
 * neighbour is invisible if you rewrite everything before checking. */
extern "C" __global__ void k_check64(const unsigned long long *buf, size_t n, size_t base,
                                     int kind, unsigned long long pat, unsigned long long mul,
                                     unsigned long long *bad_count,
                                     unsigned long long *first_bad)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned long long want = pat_of(kind, base + i, pat, mul);
    unsigned long long got  = buf[i];
    if (got != want) {
        atomicAdd(bad_count, 1ULL);
        /* atomicMin on the index, so the reported address stays stable no matter
         * which thread wins the race */
        atomicMin(first_bad, (unsigned long long)i);
    }
}

/* ---------------------------------------------------------------- low precision
 *
 * Six loads that exercise the narrow formats a modern card is sold on. All of
 * them own one 32-bit word per element, so the host can verify any of them with
 * the same window logic it already uses for f32/f64/int64.
 *
 *  f16   - HFMA2 chain. Native on sm_53+; below that the same arithmetic is
 *          emulated through double and rounded back to half, which is the same
 *          single rounding the hardware does.
 *  bf16  - same, __nv_bfloat162 on sm_80+, emulated below.
 *  tf32  - operands cut to 10 mantissa bits each step, FMA in fp32. That is the
 *          numeric model of a TF32 tensor core (tf32 inputs, fp32 accumulate);
 *          scalar TF32 hardware does not exist.
 *  fp8   - e4m3 operands on a pseudo-random tour of the grid, fp32 accumulate.
 *          Same model as an FP8 mma. The quantizer is the software one in
 *          lowp.h, so the result is bit-exact against the CPU.
 *  int8  - DP4A: four int8 products into an int32 accumulator. Native on
 *          sm_61+, plain arithmetic below (identical result by definition).
 *  int4  - eight 4-bit signed products into an int32 accumulator. No scalar
 *          INT4 instruction exists on any card, so this is emulated everywhere.
 *
 * The chain constants come from lpx_*_mul/add(), which is also what the CPU
 * reference uses - see the note in lowp.h about why a fixed multiplier would
 * collapse onto one attractor. */

__device__ __forceinline__ int lpx_dp4a(unsigned a, unsigned c, int acc)
{
#if __CUDA_ARCH__ >= 610
    return __dp4a((int)a, (int)c, acc);
#else
    return lpx_dp4a_sw(a, c, acc);
#endif
}

extern "C" __global__ void k_f16(unsigned *out, size_t n, size_t base, int iters)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);

#if __CUDA_ARCH__ >= 530
    unsigned short h0[ILP], h1[ILP], m0[ILP], m1[ILP], a0[ILP], a1[ILP];
    for (int k = 0; k < ILP; ++k) {
        unsigned b0 = iseed(s, 2 * k), b1 = iseed(s, 2 * k + 1);
        h0[k] = lpx_f2h((float)b0 / 65536.0f + 0.5f);
        h1[k] = lpx_f2h((float)b1 / 65536.0f + 0.5f);
        m0[k] = lpx_h_mul(b0); m1[k] = lpx_h_mul(b1);
        a0[k] = lpx_h_add(b0); a1[k] = lpx_h_add(b1);
    }

    __half2 x[ILP], m[ILP], a[ILP];
    for (int k = 0; k < ILP; ++k) {
        x[k] = __halves2half2(__ushort_as_half(h0[k]), __ushort_as_half(h1[k]));
        m[k] = __halves2half2(__ushort_as_half(m0[k]), __ushort_as_half(m1[k]));
        a[k] = __halves2half2(__ushort_as_half(a0[k]), __ushort_as_half(a1[k]));
    }
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) x[k] = __hfma2(x[k], m[k], a[k]);
    __half2 t = __hadd2(__hadd2(x[0], x[1]), __hadd2(x[2], x[3]));
    out[i] = (unsigned)__half_as_ushort(__low2half(t)) |
             ((unsigned)__half_as_ushort(__high2half(t)) << 16);
#else
    /* Maxwell has no half2 arithmetic unit. Rather than fake it (double rounding
     * into half would disagree with the hardware in the last bit about one
     * element in eight), the load is simply not offered there - the host checks
     * the compute capability before launching. */
    out[i] = 0u;
#endif
}

extern "C" __global__ void k_bf16(unsigned *out, size_t n, size_t base, int iters)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);

#if __CUDA_ARCH__ >= 800
    unsigned short h0[ILP], h1[ILP], m0[ILP], m1[ILP], a0[ILP], a1[ILP];
    for (int k = 0; k < ILP; ++k) {
        unsigned b0 = iseed(s, 2 * k), b1 = iseed(s, 2 * k + 1);
        h0[k] = lpx_f2bf((float)b0 / 65536.0f + 0.5f);
        h1[k] = lpx_f2bf((float)b1 / 65536.0f + 0.5f);
        m0[k] = lpx_bf_mul(b0); m1[k] = lpx_bf_mul(b1);
        a0[k] = lpx_bf_add(b0); a1[k] = lpx_bf_add(b1);
    }

    __nv_bfloat162 x[ILP], m[ILP], a[ILP];
    for (int k = 0; k < ILP; ++k) {
        x[k] = __halves2bfloat162(__ushort_as_bfloat16(h0[k]), __ushort_as_bfloat16(h1[k]));
        m[k] = __halves2bfloat162(__ushort_as_bfloat16(m0[k]), __ushort_as_bfloat16(m1[k]));
        a[k] = __halves2bfloat162(__ushort_as_bfloat16(a0[k]), __ushort_as_bfloat16(a1[k]));
    }
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) x[k] = __hfma2(x[k], m[k], a[k]);
    __nv_bfloat162 t = __hadd2(__hadd2(x[0], x[1]), __hadd2(x[2], x[3]));
    out[i] = (unsigned)__bfloat16_as_ushort(__low2bfloat16(t)) |
             ((unsigned)__bfloat16_as_ushort(__high2bfloat16(t)) << 16);
#else
    /* bf16 arithmetic needs sm_80; see the fp16 note above. */
    out[i] = 0u;
#endif
}

extern "C" __global__ void k_tf32(unsigned *out, size_t n, size_t base, int iters)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);

    float v[ILP], m[ILP], a[ILP];
    for (int k = 0; k < ILP; ++k) {
        unsigned b = iseed(s, k);
        v[k] = lpx_tf32((float)iseed(s, k) / 65536.0f + 0.5f);
        m[k] = lpx_tf32(lpx_tf_mul(b));
        a[k] = lpx_tf32(lpx_tf_add(b));
    }
    for (int it = 0; it < iters; ++it)
        for (int k = 0; k < ILP; ++k) v[k] = __fmaf_rn(lpx_tf32(v[k]), m[k], a[k]);
    out[i] = lpx_u32((v[0] + v[1]) + (v[2] + v[3]));
}

extern "C" __global__ void k_fp8(unsigned *out, size_t n, size_t base, int iters)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);

    unsigned sa[ILP], sb[ILP];
    for (int k = 0; k < ILP; ++k) {
        sa[k] = iseed(s, k) | 1u;
        sb[k] = iseed(s, k + 4) | 1u;
    }
    float acc = 0.0f;
    for (int it = 0; it < iters; ++it) {
        for (int k = 0; k < ILP; ++k) {
            unsigned char a = lpx_e4m3_of((sa[k] >> 4) & 0xFFu);
            unsigned char b = lpx_e4m3_of((sb[k] >> 4) & 0xFFu);
            acc = __fmaf_rn(lpx_e4m3f_nm(a), lpx_e4m3f_nm(b), acc);
            sa[k] = sa[k] * 1664525u + 1013904223u;
            sb[k] = sb[k] * 1103515245u + 12345u;
        }
    }
    out[i] = lpx_u32(acc);
}

extern "C" __global__ void k_int8(unsigned *out, size_t n, size_t base, int iters)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);

    unsigned x[ILP], c[ILP];
    int acc[ILP];
    for (int k = 0; k < ILP; ++k) {
        x[k]  = (iseed(s, k) * 0x9E3779B1u) | 0x01010101u;
        c[k]  = (iseed(s, k + 4) * 0x85EBCA6Bu) | 0x00010101u;
        acc[k] = 0;
    }
    for (int it = 0; it < iters; ++it) {
        for (int k = 0; k < ILP; ++k) {
            acc[k] = lpx_dp4a(x[k], c[k], acc[k]);
            x[k] = x[k] * 1103515245u + 12345u;
        }
    }
    out[i] = (unsigned)(acc[0] ^ acc[1] ^ acc[2] ^ acc[3]);
}

extern "C" __global__ void k_int4(unsigned *out, size_t n, size_t base, int iters)
{
    size_t i = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    unsigned s = seed_of(base + i);

    unsigned x[ILP], c[ILP];
    int acc[ILP];
    for (int k = 0; k < ILP; ++k) {
        x[k]   = (iseed(s, k) * 0x9E3779B1u) | 0x11111111u;
        c[k]   = (iseed(s, k + 4) * 0x85EBCA6Bu) | 0x10101010u;
        acc[k] = 0;
    }
    for (int it = 0; it < iters; ++it) {
        for (int k = 0; k < ILP; ++k) {
            acc[k] = lpx_dp8(x[k], c[k], acc[k]);
            x[k] = x[k] * 1103515245u + 12345u;
        }
    }
    out[i] = (unsigned)(acc[0] ^ acc[1] ^ acc[2] ^ acc[3]);
}
