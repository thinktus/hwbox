/* A tiny subset of the CUDA runtime API, implemented on top of the driver API.
 *
 * The point is to keep the stress loop readable while removing the runtime's
 * hard dependency on a recent driver. cudart checks "is this driver new enough
 * for the toolkit I was built with" and refuses to run otherwise; the driver API
 * does not. Kernels come from embedded cubins, so an old card on an old driver
 * simply gets an old cubin.
 *
 * Signatures deliberately mirror the runtime ones, so existing call sites stay
 * as they are. The one exception is kernel launch: <<<>>> needs nvcc, and the
 * kernels now live in their own cubin, so each launch has a small helper below. */
#ifndef RUNTIME_SHIM_H
#define RUNTIME_SHIM_H

#include "cuda_drv.h"
#include <string>
#include <cstdint>

typedef int cudaError_t;

/* values follow the driver API, which is what actually surfaces here */
enum {
    cudaSuccess                       = 0,
    cudaErrorInvalidDeviceFunction    = 98,
    cudaErrorNoKernelImageForDevice   = 209,
    cudaErrorUnsupportedPtxVersion    = 222,
    cudaErrorLaunchTimeout            = 702,
    cudaErrorUnknown                  = 999
};
enum { cudaMemcpyHostToDevice = 1, cudaMemcpyDeviceToHost = 2, cudaMemcpyDeviceToDevice = 3 };

struct cudaDeviceProp {
    char   name[256];
    int    major, minor;
    int    multiProcessorCount;
    size_t totalGlobalMem;
};

typedef void *cudaEvent_t;

namespace shim {

inline cudaError_t &last_err() { static cudaError_t e = cudaSuccess; return e; }

/* the kernels, resolved once per context */
struct Kernels {
    bool      loaded = false;
    CUmodule  mod    = nullptr;
    CUfunction probe = nullptr, fma32 = nullptr, fma64 = nullptr, int64 = nullptr,
               copy16 = nullptr, fill64 = nullptr, check64 = nullptr;
    /* narrow formats, in the order gpustress.cpp uses them */
    CUfunction f16 = nullptr, bf16 = nullptr, tf32 = nullptr,
               fp8 = nullptr, int8 = nullptr, int4 = nullptr;
    int       cc     = 0;        /* architecture actually used */
    bool      jit    = false;    /* true when we fell back to PTX */
};
/* One module per thread: a CUmodule belongs to the context that loaded it, and
 * every stress worker creates its own context (see cudaSetDevice). Sharing a
 * module across devices would be wrong even if it compiled. */
inline Kernels &kern() { thread_local Kernels k; return k; }

/* Load kernels for the card currently bound to this thread's context.
 * Returns false and fills `why` when neither a cubin nor the PTX fits. */
inline bool load_kernels(int major, int minor, std::string &why)
{
    Kernels &k = kern();
    if (k.loaded) return true;

    drv::Api &a = drv::api();
    if (!a.ready) { why = "driver API not initialised"; return false; }

    const void *img = nullptr;
    unsigned    len = 0;
    bool        jit = false;

    const KImage *match = drv::pick_image(major, minor);
    if (match) {
        img = match->data;
        len = match->len;
        k.cc = match->major * 10 + match->minor;
    } else {
        /* nothing compiled for this major version: hand the driver PTX and let
         * it JIT. Only works on a driver new enough to understand the PTX ISA,
         * which is guaranteed when the card itself is newer than the cubins. */
        img = k_ptx;
        len = k_ptx_len;
        jit = true;
        k.cc = k_ptx_cc_major * 10;
    }

    CUresult r = a.ModuleLoadData(&k.mod, img);
    if (r != DRV_SUCCESS) {
        char b[256];
        snprintf(b, sizeof b,
                 "no machine code for sm_%d%d: cubin for that architecture is missing "
                 "and the PTX fallback was rejected (%s). Rebuild with build.bat so "
                 "CUDA includes this architecture.",
                 major, minor, drv::err(r));
        why = b;
        return false;
    }

    struct { const char *name; CUfunction *slot; } fns[] = {
        {"k_probe",  &k.probe},
        {"k_fma32",  &k.fma32},
        {"k_fma64",  &k.fma64},
        {"k_int64",  &k.int64},
        {"k_copy16", &k.copy16},
        {"k_fill64", &k.fill64},
        {"k_check64", &k.check64},
        {"k_f16",    &k.f16},
        {"k_bf16",   &k.bf16},
        {"k_tf32",   &k.tf32},
        {"k_fp8",    &k.fp8},
        {"k_int8",   &k.int8},
        {"k_int4",   &k.int4},
    };
    for (auto &f : fns) {
        r = a.ModuleGetFunction(f.slot, k.mod, f.name);
        if (r != DRV_SUCCESS) {
            char b[200];
            snprintf(b, sizeof b, "kernel %s missing from the loaded image (%s)",
                     f.name, drv::err(r));
            why = b;
            return false;
        }
    }

    k.jit = jit;
    k.loaded = true;
    (void)len;
    return true;
}

} // namespace shim

/* ---------------------------------------------------------------- device */

inline cudaError_t cudaGetDeviceCount(int *n) { return drv::api().DeviceGetCount(n); }

inline cudaError_t cudaGetDeviceProperties(cudaDeviceProp *p, int dev)
{
    drv::Api &a = drv::api();
    CUdevice d = 0;
    CUresult r = a.DeviceGet(&d, dev);
    if (r != DRV_SUCCESS) return r;
    memset(p, 0, sizeof *p);
    a.DeviceGetName(p->name, sizeof p->name - 1, d);
    a.DeviceGetAttribute(&p->major, DRV_ATTR_CC_MAJOR, d);
    a.DeviceGetAttribute(&p->minor, DRV_ATTR_CC_MINOR, d);
    a.DeviceGetAttribute(&p->multiProcessorCount, DRV_ATTR_SM_COUNT, d);
    size_t bytes = 0;
    if (a.DeviceTotalMem && a.DeviceTotalMem(&bytes, d) == DRV_SUCCESS) p->totalGlobalMem = bytes;
    return cudaSuccess;
}

/* Binds a device to the calling thread by creating a context for it.
 * Each worker thread does this once, so contexts never fight each other. */
inline cudaError_t cudaSetDevice(int dev)
{
    drv::Api &a = drv::api();
    CUdevice d = 0;
    CUresult r = a.DeviceGet(&d, dev);
    if (r != DRV_SUCCESS) return r;
    CUcontext ctx = nullptr;
    r = a.CtxCreate(&ctx, 0, d);
    if (r != DRV_SUCCESS) return r;
    if (a.CtxSetCurrent) a.CtxSetCurrent(ctx);
    return cudaSuccess;
}

inline cudaError_t cudaDeviceSynchronize()
{
    drv::Api &a = drv::api();
    return a.CtxSynchronize ? a.CtxSynchronize() : cudaSuccess;
}

/* ---------------------------------------------------------------- memory */

inline cudaError_t cudaMalloc(void **p, size_t n)
{
    CUdeviceptr d = 0;
    CUresult r = drv::api().MemAlloc(&d, n);
    if (r == DRV_SUCCESS) *p = (void *)(uintptr_t)d;
    return r;
}

inline cudaError_t cudaFree(void *p)
{
    if (!p) return cudaSuccess;
    return drv::api().MemFree((CUdeviceptr)(uintptr_t)p);
}

inline cudaError_t cudaMemGetInfo(size_t *freeB, size_t *totalB)
{
    drv::Api &a = drv::api();
    if (!a.MemGetInfo) return cudaErrorUnknown;
    return a.MemGetInfo(freeB, totalB);
}

inline cudaError_t cudaMemset(void *p, int v, size_t n)
{
    drv::Api &a = drv::api();
    if (!a.MemsetD8) return cudaErrorUnknown;
    return a.MemsetD8((CUdeviceptr)(uintptr_t)p, (unsigned char)v, n);
}

inline cudaError_t cudaMemcpy(void *dst, const void *src, size_t n, int kind)
{
    drv::Api &a = drv::api();
    if (kind == cudaMemcpyDeviceToHost)
        return a.MemcpyDtoH(dst, (CUdeviceptr)(uintptr_t)src, n);
    if (kind == cudaMemcpyHostToDevice)
        return a.MemcpyHtoD((CUdeviceptr)(uintptr_t)dst, src, n);
    return cudaErrorUnknown;
}

/* ---------------------------------------------------------------- events */

inline cudaError_t cudaEventCreate(cudaEvent_t *e)
{
    drv::Api &a = drv::api();
    if (!a.EventCreate) { fprintf(stderr, "missing export: cuEventCreate\n"); return cudaErrorUnknown; }
    CUevent ev = nullptr;
    CUresult r = a.EventCreate(&ev, 0);
    if (r == DRV_SUCCESS) *e = ev;
    return r;
}

inline cudaError_t cudaEventRecord(cudaEvent_t e)
{
    drv::Api &a = drv::api();
    if (!a.EventRecord) return cudaErrorUnknown;
    return a.EventRecord(e, nullptr);
}
inline cudaError_t cudaEventSynchronize(cudaEvent_t e)
{
    drv::Api &a = drv::api();
    if (!a.EventSynchronize) return cudaErrorUnknown;
    return a.EventSynchronize(e);
}
inline cudaError_t cudaEventElapsedTime(float *ms, cudaEvent_t a, cudaEvent_t b)
{
    if (!drv::api().EventElapsedTime) return cudaErrorUnknown;
    return drv::api().EventElapsedTime(ms, a, b);
}
inline cudaError_t cudaEventDestroy(cudaEvent_t e)
{
    drv::Api &a = drv::api();
    return a.EventDestroy ? a.EventDestroy(e) : cudaSuccess;
}

inline cudaError_t cudaGetLastError() { cudaError_t e = shim::last_err(); shim::last_err() = cudaSuccess; return e; }
inline cudaError_t cudaPeekAtLastError() { return shim::last_err(); }

inline const char *cudaGetErrorString(cudaError_t e)
{
    if (e == cudaSuccess) return "no error";
    return drv::err(e);
}

inline cudaError_t cudaDriverGetVersion(int *v) { *v = drv::driverVersion(); return cudaSuccess; }

/* ---------------------------------------------------------------- launches
 * Same argument order as the kernels, with the grid/block moved in front. */

inline cudaError_t k_probe_launch(int grid, int block, void *p, int n)
{
    shim::Kernels &k = shim::kern();
    void *args[] = {&p, &n};
    CUresult r = drv::api().LaunchKernel(k.probe, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

inline cudaError_t k_fma32_launch(int grid, int block, void *out, size_t n, size_t base,
                                  int iters, float mul, float add)
{
    shim::Kernels &k = shim::kern();
    void *args[] = {&out, &n, &base, &iters, &mul, &add};
    CUresult r = drv::api().LaunchKernel(k.fma32, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

inline cudaError_t k_fma64_launch(int grid, int block, void *out, size_t n, size_t base,
                                  int iters, double mul, double add)
{
    shim::Kernels &k = shim::kern();
    void *args[] = {&out, &n, &base, &iters, &mul, &add};
    CUresult r = drv::api().LaunchKernel(k.fma64, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

inline cudaError_t k_int64_launch(int grid, int block, void *out, size_t n, size_t base, int iters)
{
    shim::Kernels &k = shim::kern();
    void *args[] = {&out, &n, &base, &iters};
    CUresult r = drv::api().LaunchKernel(k.int64, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

inline cudaError_t k_copy16_launch(int grid, int block, void *dst, const void *src, size_t n4)
{
    shim::Kernels &k = shim::kern();
    void *args[] = {&dst, &src, &n4};
    CUresult r = drv::api().LaunchKernel(k.copy16, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

inline cudaError_t k_fill64_launch(int grid, int block, void *buf, size_t n, size_t base,
                                   int kind, unsigned long long pat, unsigned long long mul)
{
    shim::Kernels &k = shim::kern();
    void *args[] = {&buf, &n, &base, &kind, &pat, &mul};
    CUresult r = drv::api().LaunchKernel(k.fill64, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

inline cudaError_t k_check64_launch(int grid, int block, const void *buf, size_t n, size_t base,
                                    int kind, unsigned long long pat, unsigned long long mul,
                                    void *bad_count, void *first_bad)
{
    shim::Kernels &k = shim::kern();
    void *args[] = {&buf, &n, &base, &kind, &pat, &mul, &bad_count, &first_bad};
    CUresult r = drv::api().LaunchKernel(k.check64, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

/* The six narrow-format kernels all take the same arguments (one 32-bit word per
 * element), so one switch covers every launch and the stress loop can iterate
 * over them instead of repeating the block six times. */
inline CUfunction low_fn(int which)
{
    shim::Kernels &k = shim::kern();
    switch (which) {
    case 0: return k.f16;
    case 1: return k.bf16;
    case 2: return k.tf32;
    case 3: return k.fp8;
    case 4: return k.int8;
    case 5: return k.int4;
    default: return nullptr;
    }
}

inline cudaError_t k_low_launch(int which, int grid, int block, void *out, size_t n,
                                size_t base, int iters)
{
    CUfunction f = low_fn(which);
    if (!f) return cudaErrorInvalidDeviceFunction;
    void *args[] = {&out, &n, &base, &iters};
    CUresult r = drv::api().LaunchKernel(f, (unsigned)grid, 1, 1,
                                         (unsigned)block, 1, 1, 0, nullptr, args, nullptr);
    if (r != DRV_SUCCESS) shim::last_err() = r;
    return r;
}

#endif /* RUNTIME_SHIM_H */
