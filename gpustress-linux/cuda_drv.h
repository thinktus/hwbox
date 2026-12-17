/* Driver-API binding, resolved at runtime from nvcuda.dll.
 *
 * Why not cudart: the CUDA *runtime* refuses to start when the installed driver
 * is older than the toolkit it was built with (CUDA 12.8 wants r570+). The
 * driver API has no such check -- cuInit() just asks "can I talk to the driver",
 * and cuModuleLoadData() loads whatever cubin matches the card in front of you.
 * So one binary can serve a Maxwell card on a 2016 driver and a Blackwell card
 * on a 2026 driver, as long as we hand each one the right cubin.
 *
 * Everything is resolved through GetProcAddress so no import library is needed
 * and no minimum driver version is baked into the executable. */
#ifndef CUDA_DRV_H
#define CUDA_DRV_H

#ifdef _WIN32
#  include <windows.h>
#else
#  include <dlfcn.h>
#endif
#include <cstdio>
#include <cstddef>
#include <cstring>

/* the driver library is opened by name at runtime, so nothing here links
 * against cudart or against an import library of any particular version */
#ifdef _WIN32
typedef HMODULE LibHandle;
inline LibHandle open_driver_lib() { return LoadLibraryA("nvcuda.dll"); }
inline void *driver_sym(LibHandle h, const char *n) { return (void *)GetProcAddress(h, n); }
#else
typedef void *LibHandle;
inline LibHandle open_driver_lib() { return dlopen("libcuda.so.1", RTLD_NOW); }
inline void *driver_sym(LibHandle h, const char *n) { return dlsym(h, n); }
#endif

typedef int              CUresult;
typedef int              CUdevice;
typedef void            *CUcontext;
typedef void            *CUmodule;
typedef void            *CUfunction;
typedef void            *CUevent;
typedef unsigned long long CUdeviceptr;

/* the few result codes we branch on */
#define DRV_SUCCESS                     0
#define DRV_ERR_NO_DEVICE          100
#define DRV_ERR_NO_BINARY_FOR_GPU  209
#define DRV_ERR_LAUNCH_TIMEOUT     702
#define DRV_ERR_UNKNOWN            999

/* CU_DEVICE_ATTRIBUTE_* */
#define DRV_ATTR_CC_MAJOR   75
#define DRV_ATTR_CC_MINOR   76
#define DRV_ATTR_SM_COUNT   16

/* one embedded cubin */
struct KImage {
    int major, minor;
    const unsigned char *data;
    unsigned len;
};

extern const KImage        k_images[];
extern const int           k_image_count;
extern const unsigned char k_ptx[];
extern const unsigned     k_ptx_len;
extern const int           k_ptx_cc_major;   /* highest arch the PTX targets */

namespace drv {

struct Api {
    bool ready = false;
    const char *why = "";

    CUresult (*Init)(unsigned);
    CUresult (*DeviceGetCount)(int *);
    CUresult (*DeviceGet)(CUdevice *, int);
    CUresult (*DeviceGetName)(char *, int, CUdevice);
    CUresult (*DeviceGetAttribute)(int *, int, CUdevice);
    CUresult (*DeviceTotalMem)(size_t *, CUdevice);
    CUresult (*CtxCreate)(CUcontext *, unsigned, CUdevice);
    CUresult (*CtxDestroy)(CUcontext);
    CUresult (*CtxSynchronize)(void);
    CUresult (*CtxSetCurrent)(CUcontext);
    CUresult (*ModuleLoadData)(CUmodule *, const void *);
    CUresult (*ModuleUnload)(CUmodule);
    CUresult (*ModuleGetFunction)(CUfunction *, CUmodule, const char *);
    CUresult (*MemAlloc)(CUdeviceptr *, size_t);
    CUresult (*MemFree)(CUdeviceptr);
    CUresult (*MemGetInfo)(size_t *, size_t *);
    CUresult (*MemcpyHtoD)(CUdeviceptr, const void *, size_t);
    CUresult (*MemcpyDtoH)(void *, CUdeviceptr, size_t);
    CUresult (*MemsetD8)(CUdeviceptr, unsigned char, size_t);
    CUresult (*LaunchKernel)(CUfunction, unsigned, unsigned, unsigned,
                             unsigned, unsigned, unsigned,
                             unsigned, void *, void **, void **);
    CUresult (*EventCreate)(CUevent *, unsigned);
    CUresult (*EventRecord)(CUevent, void *);   /* takes a stream: 2 args */
    CUresult (*EventSynchronize)(CUevent);
    CUresult (*EventElapsedTime)(float *, CUevent, CUevent);
    CUresult (*EventDestroy)(CUevent);
    CUresult (*GetErrorName)(CUresult, const char **);
    CUresult (*DriverGetVersion)(int *);
};

inline Api &api() { static Api a; return a; }

template <class T>
static bool grab(LibHandle lib, T &fn, const char *name)
{
    fn = (T)driver_sym(lib, name);
    return fn != nullptr;
}

/* Resolve everything once. Safe to call repeatedly. */
inline bool init()
{
    Api &a = api();
    if (a.ready) return true;

    LibHandle lib = open_driver_lib();
    if (!lib) {
        a.why = "driver library not found - no NVIDIA driver installed";
        return false;
    }

    /* core entry points; every supported driver has these */
    bool ok = grab(lib, a.Init,              "cuInit")
           && grab(lib, a.DeviceGetCount,    "cuDeviceGetCount")
           && grab(lib, a.DeviceGet,         "cuDeviceGet")
           && grab(lib, a.DeviceGetName,     "cuDeviceGetName")
           && grab(lib, a.DeviceGetAttribute,"cuDeviceGetAttribute")
           && grab(lib, a.CtxCreate,         "cuCtxCreate_v2")
           && grab(lib, a.ModuleLoadData,    "cuModuleLoadData")
           && grab(lib, a.ModuleGetFunction, "cuModuleGetFunction");
    if (!ok) {
        a.why = "the driver library is missing expected driver-API entry points";
        return false;
    }

    /* the rest are resolved leniently: name variants differ slightly across
     * driver generations, and a missing one only disables a feature. */
    grab(lib, a.DeviceTotalMem,   "cuDeviceTotalMem_v2");
    grab(lib, a.CtxDestroy,       "cuCtxDestroy_v2");
    grab(lib, a.CtxSynchronize,   "cuCtxSynchronize");
    grab(lib, a.CtxSetCurrent,    "cuCtxSetCurrent");
    grab(lib, a.ModuleUnload,     "cuModuleUnload");
    grab(lib, a.MemAlloc,         "cuMemAlloc_v2");
    grab(lib, a.MemFree,          "cuMemFree_v2");
    grab(lib, a.MemGetInfo,       "cuMemGetInfo_v2");
    grab(lib, a.MemcpyHtoD,       "cuMemcpyHtoD_v2");
    grab(lib, a.MemcpyDtoH,       "cuMemcpyDtoH_v2");
    grab(lib, a.MemsetD8,         "cuMemsetD8_v2");
    grab(lib, a.LaunchKernel,     "cuLaunchKernel");
    grab(lib, a.EventCreate,      "cuEventCreate");
    grab(lib, a.EventRecord,      "cuEventRecord");
    grab(lib, a.EventSynchronize, "cuEventSynchronize");
    grab(lib, a.EventElapsedTime, "cuEventElapsedTime");
    grab(lib, a.EventDestroy,     "cuEventDestroy_v2");
    grab(lib, a.GetErrorName,     "cuGetErrorName");
    grab(lib, a.DriverGetVersion, "cuDriverGetVersion");

    a.ready = true;

    /* cuInit() is what actually brings the driver up; without it every later
     * call answers CUDA_ERROR_NOT_INITIALIZED. */
    CUresult r = a.Init(0);
    if (r != DRV_SUCCESS) {
        a.why = "cuInit failed - the NVIDIA driver is not usable (try nvidia-smi)";
        a.ready = false;
        return false;
    }
    return true;
}

inline const char *err(CUresult r)
{
    Api &a = api();
    const char *s = nullptr;
    if (a.GetErrorName && a.GetErrorName(r, &s) == DRV_SUCCESS && s) return s;
    static char b[64];
    snprintf(b, sizeof b, "driver error %d", r);
    return b;
}

inline int driverVersion() { int v = 0; if (api().DriverGetVersion) api().DriverGetVersion(&v); return v; }

/* Choose the cubin to load for a card of the given compute capability.
 *
 * Rule: exact match first; otherwise the highest minor inside the same major
 * (a cubin for sm_86 runs on sm_89, that is what "minor version compatible"
 * means). Never cross a major boundary -- sm_75 code cannot run on sm_89.
 * Returns nullptr when nothing fits, in which case the caller should fall back
 * to the PTX and let the driver JIT. */
inline const KImage *pick_image(int major, int minor)
{
    const KImage *best = nullptr;
    for (int i = 0; i < k_image_count; ++i) {
        const KImage &k = k_images[i];
        if (k.major != major) continue;
        if (k.minor > minor)  continue;
        if (!best || k.minor > best->minor) best = &k;
    }
    return best;
}

} // namespace drv

#endif /* CUDA_DRV_H */
