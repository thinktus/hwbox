/* lowp.h - low-precision formats, implemented once.
 *
 * The device kernels (kernels.cu) and the CPU reference (gpustress.cpp) both
 * include this file. That is the whole point: if the card and the reference
 * had two independent implementations of "round to e4m3", they would disagree
 * on a tie and every run would report a false error. Here there is exactly one
 * implementation of every rounding rule, so a mismatch means the hardware
 * really produced a different number.
 *
 * Everything below is pure integer / float arithmetic: no host symbols, no CUDA
 * intrinsics except __float_as_uint (device only). It compiles with
 * nvcc -cubin and with cl.exe unmodified. */
#ifndef LOWP_H
#define LOWP_H

#include <cstring>

#ifdef __CUDACC__
#define LOWP_INLINE __host__ __device__ __forceinline__
#else
#define LOWP_INLINE inline
#endif

/* ---------------------------------------------------------------- fp16
 * IEEE binary16: 1 sign, 5 exponent (bias 15), 10 mantissa. Round to nearest
 * even, subnormals and overflow handled - a chain that drifts near 2^-14 or
 * 65504 must land on the same bits on both sides. */
LOWP_INLINE unsigned lpx_u32(float f)
{
#ifdef __CUDA_ARCH__
    return __float_as_uint(f);
#else
    unsigned u; std::memcpy(&u, &f, 4); return u;
#endif
}

LOWP_INLINE float lpx_f32(unsigned u)
{
#ifdef __CUDA_ARCH__
    return __uint_as_float(u);
#else
    float f; std::memcpy(&f, &u, 4); return f;
#endif
}

LOWP_INLINE unsigned short lpx_f2h(float f)
{
    unsigned u = lpx_u32(f);
    unsigned sign = (u >> 16) & 0x8000u;
    int e = (int)((u >> 23) & 0xFFu);
    unsigned m = u & 0x7FFFFFu;

    if (e == 0xFF) return (unsigned short)(sign | 0x7C00u | (m ? 0x200u : 0u));

    int ef = e - 127 + 15;                 /* target exponent field */
    if (ef >= 0x1F) return (unsigned short)(sign | 0x7C00u);   /* overflow -> inf */

    if (ef <= 0) {                          /* subnormal, or rounds to zero */
        int shift = 1 - ef;
        if (shift > 24) return (unsigned short)sign;
        unsigned sig = m | 0x800000u;
        unsigned r = sig >> shift;
        unsigned rem = sig & ((1u << shift) - 1u);
        unsigned half = 1u << (shift - 1);
        if (rem > half || (rem == half && (r & 1u))) r++;
        return (unsigned short)(sign | r);  /* a carry turns it into 2^-14 */
    }

    unsigned sig = m | 0x800000u;
    unsigned r = sig >> 13;                 /* 11 bits: implicit 1 + 10 */
    unsigned rem = sig & 0x1FFFu;
    if (rem > 0x1000u || (rem == 0x1000u && (r & 1u))) r++;
    return (unsigned short)(sign + (unsigned)(ef << 10) + (r - 0x400u));
}

LOWP_INLINE float lpx_h2f(unsigned short h)
{
    unsigned sign = (unsigned)(h & 0x8000u) << 16;
    int e = (h >> 10) & 0x1Fu;
    unsigned m = h & 0x3FFu;

    if (e == 0) {
        if (!m) return lpx_f32(sign);
        int shift = 0;
        while (!(m & 0x400u)) { m <<= 1; shift++; }
        m &= 0x3FFu;
        return lpx_f32(sign | ((unsigned)(113 - shift) << 23) | (m << 13));
    }
    if (e == 0x1F) return lpx_f32(sign | 0x7F800000u | (m << 13));
    return lpx_f32(sign | ((unsigned)(e - 15 + 127) << 23) | (m << 13));
}

/* ---------------------------------------------------------------- bf16
 * bfloat16 is the top 16 bits of an fp32, rounded to nearest even. */
LOWP_INLINE unsigned short lpx_f2bf(float f)
{
    unsigned u = lpx_u32(f);
    if ((u & 0x7FFFFFFFu) > 0x7F800000u)          /* NaN */
        return (unsigned short)((u >> 16) | 0x40u);
    unsigned r = (u + 0x7FFFu + ((u >> 16) & 1u)) >> 16;
    return (unsigned short)r;
}

LOWP_INLINE float lpx_bf2f(unsigned short b)
{
    return lpx_f32((unsigned)b << 16);
}

/* ---------------------------------------------------------------- e4m3
 * OCP FP8 E4M3FN: 1 sign, 4 exponent (bias 7), 3 mantissa, no infinity,
 * 0x7F is NaN, largest finite is 448 (0x7E). "satfinite" semantics: anything
 * that overflows lands on +/-448 instead of inf, which is what the hardware
 * conversion does.
 *
 * fp32 subnormals (|x| < 2^-126) flush to zero: they are 1000x below the
 * smallest e4m3 subnormal and never occur in these chains. */
LOWP_INLINE unsigned char lpx_f2e4m3(float f)
{
    unsigned u = lpx_u32(f);
    unsigned sign = (u >> 24) & 0x80u;
    unsigned absu = u & 0x7FFFFFFFu;

    if (absu > 0x7F800000u) return 0x7F;                 /* NaN */
    if (absu >= 0x7F800000u) return (unsigned char)(sign | 0x7Eu);  /* inf -> 448 */

    int e = (int)((u >> 23) & 0xFFu);
    unsigned m = u & 0x7FFFFFu;
    if (e == 0) return (unsigned char)sign;               /* fp32 subnormal -> 0 */

    int ef = e - 127 + 7;
    if (ef > 0x0F) return (unsigned char)(sign | 0x7Eu);  /* saturate */

    if (ef <= 0) {
        int shift = 141 - e;                              /* value / 2^-9 */
        if (shift > 24) return (unsigned char)sign;
        unsigned sig = m | 0x800000u;
        unsigned r = sig >> shift;
        unsigned rem = sig & ((1u << shift) - 1u);
        unsigned half = 1u << (shift - 1);
        if (rem > half || (rem == half && (r & 1u))) r++;
        return (unsigned char)(sign | r);                 /* r == 8 -> 2^-6 */
    }

    unsigned sig = m | 0x800000u;
    unsigned r = sig >> 20;                               /* 4 bits: 1 + 3 */
    unsigned rem = sig & 0xFFFFFu;
    if (rem > 0x80000u || (rem == 0x80000u && (r & 1u))) r++;
    unsigned v = (unsigned)(ef << 3) + (r - 8u);
    if (v > 0x7Eu) return (unsigned char)(sign | 0x7Eu);
    return (unsigned char)(sign | v);
}

/* Fast path for values the generators above actually produce: exponent between
 * 1 and 14 and never the NaN encoding. Same result as lpx_e4m3f(), minus the
 * subnormal normalisation loop - which is what makes the FP8 load slow if it
 * sits in the inner loop. */
LOWP_INLINE float lpx_e4m3f_nm(unsigned char x)
{
    unsigned sign = (unsigned)(x & 0x80u) << 24;
    unsigned e = (x >> 3) & 0x0Fu;
    unsigned m = x & 0x07u;
    return lpx_f32(sign | ((e - 7u + 127u) << 23) | (m << 20));
}

LOWP_INLINE float lpx_e4m3f(unsigned char x)
{
    unsigned sign = (unsigned)(x & 0x80u) << 24;
    unsigned e = (x >> 3) & 0x0Fu;
    unsigned m = x & 0x07u;

    if (e == 0) {
        if (!m) return lpx_f32(sign);
        int shift = 0;
        while (!(m & 0x08u)) { m <<= 1; shift++; }
        m &= 0x07u;
        return lpx_f32(sign | ((unsigned)(120 - shift) << 23) | (m << 20));
    }
    if (e == 0x0F && m == 0x07u) return lpx_f32(sign | 0x7FC00000u);  /* NaN */
    return lpx_f32(sign | ((unsigned)(e - 7 + 127) << 23) | (m << 20));
}

/* ---------------------------------------------------------------- tf32
 * TF32 is an fp32 with the mantissa cut to 10 bits: same exponent range, same
 * sign. Round to nearest with ties away from zero, which is what the hardware
 * converter (cvt.rna.tf32.f32) does - adding half an ulp and truncating is
 * exactly that for the magnitude, and the sign bit rides along untouched. */
LOWP_INLINE float lpx_tf32(float f)
{
    unsigned u = lpx_u32(f);
    if ((u & 0x7F800000u) == 0x7F800000u) return f;   /* inf / NaN stay put */
    return lpx_f32((u + 0x1000u) & 0xFFFFE000u);
}

/* ---------------------------------------------------------------- double -> half
 * The CPU reference evaluates each step exactly in double (the operands are
 * half, so the product and the sum are exact there). Rounding that straight to
 * half is what the hardware does; going through float first would round twice
 * and disagree on roughly one element in eight.
 *
 * The fix is small: when the float rounding lands exactly on a half tie, the
 * residual says which side of the tie the true value was, and that decides the
 * direction. */
LOWP_INLINE double lpx_abs_d(double d)
{
    return d < 0.0 ? -d : d;
}

LOWP_INLINE unsigned short lpx_d2h(double d)
{
    float f = (float)d;
    unsigned u = lpx_u32(f);
    unsigned mag = u & 0x7FFFFFFFu;
    unsigned short h = lpx_f2h(f);
    if ((mag & 0x1FFFu) == 0x1000u) {                 /* f is on a half tie */
        double back = (double)f;
        if (back != d) {
            if (lpx_abs_d(d) > lpx_abs_d(back)) mag = (mag & ~0x1FFFu) + 0x2000u;
            else                               mag = (mag & ~0x1FFFu);
            h = lpx_f2h(lpx_f32((u & 0x80000000u) | mag));
        }
    }
    return h;
}

LOWP_INLINE unsigned short lpx_d2bf(double d)
{
    float f = (float)d;
    unsigned u = lpx_u32(f);
    unsigned mag = u & 0x7FFFFFFFu;
    unsigned short b = lpx_f2bf(f);
    if ((mag & 0x7FFFu) == 0x4000u) {                 /* f is on a bf16 tie */
        double back = (double)f;
        if (back != d) {
            if (lpx_abs_d(d) > lpx_abs_d(back)) mag = (mag & ~0x7FFFu) + 0x8000u;
            else                               mag = (mag & ~0x7FFFu);
            b = lpx_f2bf(lpx_f32((u & 0x80000000u) | mag));
        }
    }
    return b;
}

/* ---------------------------------------------------------------- integer dot
 * Software forms, used directly by the CPU reference and by the kernel on cards
 * without DP4A. __dp4a() is defined to be exactly this, so the hardware path
 * cannot disagree. */
LOWP_INLINE int lpx_dp4a_sw(unsigned a, unsigned c, int acc)
{
    int r = acc;
    for (int j = 0; j < 4; ++j) {
        int av = (int)(signed char)((a >> (8 * j)) & 0xFFu);
        int cv = (int)(signed char)((c >> (8 * j)) & 0xFFu);
        r += av * cv;
    }
    return r;
}

LOWP_INLINE int lpx_dp8(unsigned a, unsigned c, int acc)
{
    int r = acc;
    for (int j = 0; j < 8; ++j) {
        int av = (int)((a >> (4 * j)) & 0xFu); if (av & 8) av -= 16;
        int cv = (int)((c >> (4 * j)) & 0xFu); if (cv & 8) cv -= 16;
        r += av * cv;
    }
    return r;
}

/* ---------------------------------------------------------------- per-lane
 * Chain constants. A plain "x = x*1.0009 + 0.0009" settles on one fixed point
 * within a few steps, and then every element of every card holds the same value
 * - a verification that cannot see anything. So the multiplier and the addend
 * are picked per element and per lane out of a small set of *exactly
 * representable* values, with the sign flipped half the time: the lanes then
 * wander instead of collapsing, and the low bits of the result depend on every
 * rounding along the way. */

/* fp16: multiplier 1.<1..4 ulp> (0x3C00 + n), addend 2^-10 / 1.25 / 1.5 / 1.75 */
LOWP_INLINE unsigned short lpx_h_mul(unsigned b)
{
    return (unsigned short)(0x3C00u | (1u << (b & 3u)) | ((b & 0x10u) ? 0x8000u : 0u));
}
LOWP_INLINE unsigned short lpx_h_add(unsigned b)
{
    return (unsigned short)(0x1400u | (((b >> 5) & 3u) << 8) | ((b & 0x20u) ? 0x8000u : 0u));
}
/* bf16: multiplier 1 + n/128, addend 2^-7 / 1.5*2^-7 / 2^-6 ... */
LOWP_INLINE unsigned short lpx_bf_mul(unsigned b)
{
    return (unsigned short)(0x3F80u | (1u << (b & 1u)) | ((b & 0x10u) ? 0x8000u : 0u));
}
LOWP_INLINE unsigned short lpx_bf_add(unsigned b)
{
    return (unsigned short)(0x3C00u | (((b >> 5) & 3u) << 5) | ((b & 0x20u) ? 0x8000u : 0u));
}

/* tf32 keeps the fp32 exponent, so the constants are built as floats. */
LOWP_INLINE float lpx_tf_mul(unsigned b)
{
    float m = 1.0f + (float)(1u + (b & 3u)) * (1.0f / 1024.0f);
    return (b & 0x10u) ? -m : m;
}
LOWP_INLINE float lpx_tf_add(unsigned b)
{
    float a = (float)(1u + ((b >> 5) & 3u)) * (1.0f / 1024.0f);
    return (b & 0x20u) ? -a : a;
}

/* fp8: an e4m3 grid only holds 8 values per octave, so any "x = x*m + a" orbit
 * collapses onto a couple of attractors in three steps. The operands are
 * generated from the low bits of a state word instead - a full pseudo-random
 * tour of the grid - and accumulated in fp32, which is what an FP8 tensor-core
 * mma does (fp8 in, fp32 accumulator out). */
LOWP_INLINE unsigned char lpx_e4m3_of(unsigned st)
{
    unsigned sign = ((st >> 7) & 1u) << 7;
    unsigned e = 3u + ((st >> 1) & 7u);       /* 2^-4 .. 2^3, never exp 15 */
    unsigned m = (st >> 4) & 7u;
    return (unsigned char)(sign | (e << 3) | m);
}

#endif /* LOWP_H */
