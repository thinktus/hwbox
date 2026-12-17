"""内置 NVML 直采（纯标准库 ctypes，不依赖 DCGM / pynvml）。

目的：NVIDIA DCGM 官方包体积大、需要 root 跑主机引擎且绑定驱动版本，不适合
直接塞进 hwbox；但显卡页 / 验收 / 告警需要的核心指标（温度、功耗、利用率、
显存、时钟、PCIe 链路代数与宽度、PCIe Replay 计数、NVLink Replay、ECC）
驱动自带的 libnvidia-ml.so.1 就能读到。这里直接通过 ctypes 调用 NVML：

  - 驱动在且 GPU 可访问即可用，消费级 GeForce 也支持（不支持的指标返回 None）；
  - 不启服务、默认不需要 root、无第三方 Python 依赖；
  - 任何失败都返回可序列化的 dict，不抛异常；dcgmi 存在时仍优先用 dcgmi。

可通过环境变量 HWBOX_NVML_LIB 指定 NVML 库路径（测试替身 / 非标准安装位置）。
"""

import ctypes
import ctypes.util
import os

_GPU_TEMP = 0          # NVML_TEMPERATURE_GPU
_CLOCK_SM = 1          # NVML_CLOCK_SM
_CLOCK_MEM = 2         # NVML_CLOCK_MEM
_ECC_CORRECTED = 0     # NVML_MEMORY_ERROR_TYPE_CORRECTED
_ECC_UNCORRECTED = 1   # NVML_MEMORY_ERROR_TYPE_UNCORRECTED
_ECC_VOLATILE = 0      # NVML_VOLATILE_ECC
_NVLINK_ERR_DL_REPLAY = 0
_MAX_NVLINK = 12

_ERR = {
    1: "NVML 未初始化",
    2: "参数无效",
    3: "当前设备不支持该指标",
    4: "权限不足（无法访问 GPU）",
    6: "找不到设备",
    9: "NVIDIA 驱动未加载或当前环境无法访问 GPU",
    12: "找不到 NVML 共享库",
    13: "当前 NVML 版本不支持该函数",
    14: "GPU infoROM 损坏",
    15: "GPU 已掉卡（无法访问）",
    16: "GPU 需要复位后才能使用",
    17: "GPU 控制设备被系统（cgroups / 沙箱）阻止",
    18: "驱动与 NVML 库版本不一致（可能需要重启）",
    19: "GPU 正在使用中",
    20: "内存不足",
}


class _Util(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _Mem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong),
                ("free", ctypes.c_ulonglong),
                ("used", ctypes.c_ulonglong)]


def _err(rc):
    return _ERR.get(int(rc), "NVML 错误码 %s" % rc)


def _find_lib():
    env = os.environ.get("HWBOX_NVML_LIB")
    if env is not None:
        return env.strip(), bool(env.strip())
    for name in ("libnvidia-ml.so.1", "libnvidia-ml.so"):
        try:
            ctypes.CDLL(name)
            return name, True
        except OSError:
            continue
    try:
        found = ctypes.util.find_library("nvidia-ml")
    except Exception:
        found = None
    return (found or ""), bool(found)


def _fn(lib, name, restype, argtypes):
    try:
        f = getattr(lib, name)
    except AttributeError:
        return None
    f.restype = restype
    f.argtypes = argtypes
    return f


def _u(fn, dev, *prefix):
    """调用形如 fn(dev, *prefix, unsigned int*) 的查询；不支持/出错返回 None。"""
    if fn is None:
        return None
    v = ctypes.c_uint()
    try:
        rc = fn(dev, *prefix, ctypes.byref(v))
    except Exception:
        return None
    return v.value if rc == 0 else None


def _one(dev, **kw):
    """采集单卡指标，统一成与 dcgm.sample() 相同的字段名。"""
    temp = _u(kw["temp"], dev, _GPU_TEMP)
    power_mw = _u(kw["power"], dev)
    power = round(power_mw / 1000.0, 2) if power_mw is not None else None

    gpu_util = mem_util = None
    if kw["util"] is not None:
        ut = _Util()
        try:
            if kw["util"](dev, ctypes.byref(ut)) == 0:
                gpu_util, mem_util = ut.gpu, ut.memory
        except Exception:
            pass

    mem_total = mem_free = mem_used = None
    if kw["mem"] is not None:
        mi = _Mem()
        try:
            if kw["mem"](dev, ctypes.byref(mi)) == 0:
                mem_total = int(round(mi.total / 1048576.0))
                mem_free = int(round(mi.free / 1048576.0))
                mem_used = int(round(mi.used / 1048576.0))
        except Exception:
            pass

    sm_clock = _u(kw["clk"], dev, _CLOCK_SM)
    mem_clock = _u(kw["clk"], dev, _CLOCK_MEM)
    link_gen = _u(kw["lgen"], dev)
    link_width = _u(kw["lwidth"], dev)
    max_link_gen = _u(kw["mlgen"], dev)
    max_link_width = _u(kw["mlwidth"], dev)
    replay = _u(kw["replay"], dev)

    ecc_sbe = ecc_dbe = None
    if kw["ecc"] is not None:
        try:
            v = ctypes.c_ulonglong()
            if kw["ecc"](dev, _ECC_CORRECTED, _ECC_VOLATILE, ctypes.byref(v)) == 0:
                ecc_sbe = v.value
            v = ctypes.c_ulonglong()
            if kw["ecc"](dev, _ECC_UNCORRECTED, _ECC_VOLATILE, ctypes.byref(v)) == 0:
                ecc_dbe = v.value
        except Exception:
            pass

    nvlink_replay = None
    if kw["nvlink"] is not None:
        total, got = 0, False
        for link in range(_MAX_NVLINK):
            v = ctypes.c_ulonglong()
            try:
                rc = kw["nvlink"](dev, link, _NVLINK_ERR_DL_REPLAY, ctypes.byref(v))
            except Exception:
                break
            if rc != 0:
                break
            got = True
            total += v.value
        nvlink_replay = total if got else None

    name = ""
    if kw["name"] is not None:
        try:
            buf = ctypes.create_string_buffer(96)
            if kw["name"](dev, buf, 96) == 0:
                name = buf.value.decode("utf-8", "replace")
        except Exception:
            pass

    return {
        "temp": temp, "power": power,
        "gpu_util": gpu_util, "mem_util": mem_util,
        "sm_clock": sm_clock, "mem_clock": mem_clock,
        "mem_total": mem_total, "mem_free": mem_free, "mem_used": mem_used,
        "replay": replay,
        "link_gen": link_gen, "link_width": link_width,
        "max_link_gen": max_link_gen, "max_link_width": max_link_width,
        "nvlink_replay": nvlink_replay,
        "ecc_sbe": ecc_sbe, "ecc_dbe": ecc_dbe,
        "name": name,
    }


def sample():
    """采一次 NVML 指标。返回 {'ready', 'lib', 'error', 'gpus': [...]}。"""
    path, found = _find_lib()
    if not found or not path:
        return {"ready": False, "lib": False,
                "error": "未找到 NVML 共享库（libnvidia-ml.so.1）", "gpus": []}
    try:
        lib = ctypes.CDLL(path)
    except OSError as e:
        return {"ready": False, "lib": False,
                "error": "无法加载 NVML 库 %s：%s" % (path, e), "gpus": []}

    init = _fn(lib, "nvmlInit", ctypes.c_int, [])
    shutdown = _fn(lib, "nvmlShutdown", ctypes.c_int, [])
    if init is None:
        return {"ready": False, "lib": True,
                "error": "NVML 库缺少 nvmlInit 符号", "gpus": []}
    try:
        rc = init()
    except Exception as e:
        return {"ready": False, "lib": True,
                "error": "NVML 初始化异常：%s" % e, "gpus": []}
    if rc != 0:
        return {"ready": False, "lib": True,
                "error": "NVML 初始化失败：%s（错误码 %s）" % (_err(rc), rc),
                "gpus": []}

    gpus = []
    err = ""
    try:
        count_fn = _fn(lib, "nvmlDeviceGetCount_v2", ctypes.c_int,
                       [ctypes.POINTER(ctypes.c_uint)]) \
            or _fn(lib, "nvmlDeviceGetCount", ctypes.c_int,
                   [ctypes.POINTER(ctypes.c_uint)])
        handle_fn = _fn(lib, "nvmlDeviceGetHandleByIndex_v2", ctypes.c_int,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]) \
            or _fn(lib, "nvmlDeviceGetHandleByIndex", ctypes.c_int,
                   [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)])
        if count_fn is None or handle_fn is None:
            return {"ready": False, "lib": True,
                    "error": "NVML 库缺少设备枚举函数", "gpus": []}
        cnt = ctypes.c_uint()
        rc = count_fn(ctypes.byref(cnt))
        if rc != 0:
            return {"ready": False, "lib": True,
                    "error": "枚举 GPU 失败：%s（错误码 %s）" % (_err(rc), rc),
                    "gpus": []}

        kw = {
            "temp": _fn(lib, "nvmlDeviceGetTemperature", ctypes.c_int,
                        [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "power": _fn(lib, "nvmlDeviceGetPowerUsage", ctypes.c_int,
                         [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]),
            "util": _fn(lib, "nvmlDeviceGetUtilizationRates", ctypes.c_int,
                        [ctypes.c_void_p, ctypes.POINTER(_Util)]),
            "mem": _fn(lib, "nvmlDeviceGetMemoryInfo", ctypes.c_int,
                       [ctypes.c_void_p, ctypes.POINTER(_Mem)]),
            "clk": _fn(lib, "nvmlDeviceGetClockInfo", ctypes.c_int,
                       [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "lgen": _fn(lib, "nvmlDeviceGetCurrPcieLinkGeneration", ctypes.c_int,
                        [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]),
            "lwidth": _fn(lib, "nvmlDeviceGetCurrPcieLinkWidth", ctypes.c_int,
                          [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]),
            "mlgen": _fn(lib, "nvmlDeviceGetMaxPcieLinkGeneration", ctypes.c_int,
                         [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]),
            "mlwidth": _fn(lib, "nvmlDeviceGetMaxPcieLinkWidth", ctypes.c_int,
                           [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]),
            "replay": _fn(lib, "nvmlDeviceGetPcieReplayCounter", ctypes.c_int,
                          [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]),
            "ecc": _fn(lib, "nvmlDeviceGetTotalEccErrors", ctypes.c_int,
                       [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                        ctypes.POINTER(ctypes.c_ulonglong)]),
            "nvlink": _fn(lib, "nvmlDeviceGetNvLinkErrorCounter", ctypes.c_int,
                          [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                           ctypes.POINTER(ctypes.c_ulonglong)]),
            "name": _fn(lib, "nvmlDeviceGetName", ctypes.c_int,
                        [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint]),
        }
        for i in range(cnt.value):
            dev = ctypes.c_void_p()
            hr = handle_fn(i, ctypes.byref(dev))
            if hr != 0:
                err = _err(hr)
                continue
            rec = _one(dev, **kw)
            rec["gpu"] = i
            gpus.append(rec)
        if not gpus:
            return {"ready": False, "lib": True,
                    "error": err or "NVML 未返回任何可访问的 GPU", "gpus": []}
    except Exception as e:
        return {"ready": False, "lib": True,
                "error": "读取 NVML 指标异常：%s" % e, "gpus": []}
    finally:
        if shutdown is not None:
            try:
                shutdown()
            except Exception:
                pass
    return {"ready": True, "lib": True, "error": "", "gpus": gpus}
