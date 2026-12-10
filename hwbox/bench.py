"""hwbox 性能测试：CPU 跑分、内存带宽、磁盘测速。

全部通过临时负载完成，不修改系统设置，磁盘测试只在指定目录读写临时文件。
"""

import os
import sys
import time

from . import util as U
from .util import IS_LINUX

# 归一化基准（服务器级硬件约为 1000 分）
REF_CPU_SINGLE = 16_000_000.0    # 次/秒
REF_CPU_MULTI = 240_000_000.0    # 次/秒（16 核量级）
REF_MEM = 12_000.0               # MB/s
REF_DISK_SEQ = 2_000.0           # MB/s（NVMe 量级）
REF_DISK_RND = 120_000.0         # IOPS（4K 随机）


# ============================================================
#  CPU
# ============================================================
def _lcg(n):
    """纯整数线性同余，负载稳定、不受浮点差异影响。"""
    x = 12345
    m = 1103515245
    for _ in range(n):
        x = (x * m + 12345) & 0x7FFFFFFF
    return x


def _calibrate_n(target=0.25, lo=100_000, hi=12_000_000):
    n = lo
    while n < hi:
        t0 = time.perf_counter()
        _lcg(n)
        dt = time.perf_counter() - t0
        if dt >= target:
            return n
        n = int(n * (4.0 if dt <= 0 else min(4.0, max(1.3, target / dt)))) or hi
    return hi


def cpu_single(seconds=1.0, cancel=None):
    """单核吞吐（次/秒）。"""
    n = _calibrate_n()
    loops = 0
    t0 = time.perf_counter()
    while True:
        if cancel and cancel():
            break
        _lcg(n)
        loops += 1
        if time.perf_counter() - t0 >= seconds:
            break
    el = max(1e-6, time.perf_counter() - t0)
    return (loops * n) / el


def cpu_multi(seconds=1.5, workers=None, cancel=None):
    """多核吞吐。返回 (次/秒, 信息)。"""
    workers = workers or (os.cpu_count() or 1)
    single = cpu_single(seconds, cancel=cancel)
    if workers <= 1:
        return single, {"mode": "单核", "workers": 1}
    # 用进程并行；Windows / 无 fork 时按经验系数估算
    if hasattr(os, "fork") and IS_LINUX:
        try:
            import multiprocessing as mp
            ctx = mp.get_context("fork")
            n = _calibrate_n()
            q = ctx.Queue()

            def _worker(q):
                loops = 0
                t0 = time.perf_counter()
                while time.perf_counter() - t0 < seconds:
                    _lcg(n)
                    loops += 1
                q.put(loops * n / max(1e-6, time.perf_counter() - t0))

            ps = [ctx.Process(target=_worker, args=(q,)) for _ in range(workers)]
            t0 = time.perf_counter()
            for p in ps:
                p.start()
            total = 0.0
            for _ in ps:
                try:
                    total += q.get(timeout=seconds + 8)
                except Exception:
                    pass
            for p in ps:
                p.join(timeout=2)
            el = max(1e-6, time.perf_counter() - t0)
            return total, {"mode": "%d 进程并行" % workers, "workers": workers,
                           "elapsed": round(el, 2)}
        except Exception as e:
            return single * workers * 0.85, {"mode": "估算（%s）" % str(e)[:30],
                                             "workers": workers}
    return single * workers * 0.88, {"mode": "估算", "workers": workers}


# ============================================================
#  内存带宽
# ============================================================
def mem_bandwidth(seconds=0.8):
    """顺序读写带宽（MB/s）。"""
    size = 48 * 1024 * 1024
    try:
        buf = bytearray(size)
    except MemoryError:
        size = 8 * 1024 * 1024
        buf = bytearray(size)
    stride = 64  # 缓存行
    mv = memoryview(buf)
    best = 0.0
    rounds = 0
    t_end = time.perf_counter() + seconds
    while time.perf_counter() < t_end:
        t0 = time.perf_counter()
        for i in range(0, size, stride):
            mv[i] = (i & 0xFF)
        # 回读
        total = 0
        for i in range(0, size, stride * 8):
            total += mv[i]
        dt = time.perf_counter() - t0
        rounds += 1
        if dt > 0:
            rate = (size * 2) / (1024.0 * 1024.0) / dt
            best = max(best, rate)
    del mv
    del buf
    return best, {"size_mb": size // (1024 * 1024), "rounds": rounds}


# ============================================================
#  磁盘测速
# ============================================================
def disk_seq(path, size_mb=256, cancel=None, on_progress=None):
    """顺序写 + 顺序读，返回 {"write": MB/s, "read": MB/s}。"""
    if not path or not os.path.isdir(path):
        return {"error": "目录不可写：%s" % path}
    tmp = os.path.join(path, ".hwbox_bench.tmp")
    blk = 1024 * 1024
    buf = b"\x5a" * blk
    res = {}
    try:
        # 写
        t0 = time.perf_counter()
        with open(tmp, "wb", buffering=0) as f:
            for i in range(size_mb):
                if cancel and cancel():
                    raise KeyboardInterrupt
                f.write(buf)
                if on_progress and i % 8 == 0:
                    on_progress("写入", i / float(size_mb))
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        dt = max(1e-6, time.perf_counter() - t0)
        res["write"] = size_mb / dt

        # 读（先尝试丢掉页缓存，让它读到真实介质）
        _drop_cache(tmp)
        t0 = time.perf_counter()
        n = 0
        with open(tmp, "rb", buffering=0) as f:
            while True:
                if cancel and cancel():
                    raise KeyboardInterrupt
                b = f.read(blk * 4)
                if not b:
                    break
                n += len(b)
                if on_progress and (n // (blk * 4)) % 8 == 0:
                    on_progress("读取", min(0.99, n / float(size_mb * blk)))
        dt = max(1e-6, time.perf_counter() - t0)
        res["read"] = (n / (1024.0 * 1024.0)) / dt
        res["size_mb"] = size_mb
    except KeyboardInterrupt:
        res["cancelled"] = True
    except OSError as e:
        res["error"] = str(e)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return res


def _open_direct(path, flags):
    """尽量用 O_DIRECT 打开。

    不加 O_DIRECT 的随机读全打在页缓存上，测出来的是内存速度
    （4K 随机读轻松报到 70 万 IOPS），对判断盘的好坏没有意义。
    tmpfs 之类不支持 O_DIRECT 的文件系统会在第一次读写时报 EINVAL，
    调用方负责回退。
    """
    direct = getattr(os, "O_DIRECT", 0)
    if direct:
        try:
            return os.open(path, flags | direct), True
        except OSError:
            pass
    return os.open(path, flags), False


def _aligned_buf(n, fill):
    """O_DIRECT 要求缓冲区按页对齐：mmap 申请出来的正好是对齐的。"""
    import mmap
    m = mmap.mmap(-1, n)
    m[:] = fill[:n]
    return m


def disk_rand(path, size_mb=64, cancel=None):
    """4K 随机读写 IOPS。"""
    if not path or not os.path.isdir(path):
        return {"error": "目录不可写：%s" % path}
    tmp = os.path.join(path, ".hwbox_rand.tmp")
    blk = 4096
    buf = b"\xa5" * blk
    total_blocks = max(1, (size_mb * 1024 * 1024) // blk)
    ops_target = min(8000, total_blocks * 2)
    res = {}
    try:
        # 先把文件铺满并落盘，随机写就不会掺进分配空间的耗时
        with open(tmp, "wb") as f:
            f.write(buf * min(total_blocks, 4096))
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        bufm = _aligned_buf(blk, buf)
        mv = memoryview(bufm)
        fd, direct = _open_direct(tmp, os.O_RDWR)
        try:
            os.pwrite(fd, mv, 0)          # 探一下 O_DIRECT 到底能不能用
        except OSError:
            os.close(fd)
            fd, direct = os.open(tmp, os.O_RDWR), False
        res["direct"] = direct
        # 随机写
        rnd = 7919
        t0 = time.perf_counter()
        n = 0
        for _ in range(ops_target):
            if cancel and cancel():
                break
            rnd = (rnd * 1103515245 + 12345) & 0x7FFFFFFF
            off = (rnd % total_blocks) * blk
            os.pwrite(fd, mv, off)
            n += 1
        dt = max(1e-6, time.perf_counter() - t0)
        res["write_iops"] = n / dt
        # 随机读
        t0 = time.perf_counter()
        n = 0
        for _ in range(ops_target):
            if cancel and cancel():
                break
            rnd = (rnd * 1103515245 + 12345) & 0x7FFFFFFF
            off = (rnd % total_blocks) * blk
            if direct:
                os.preadv(fd, [mv], off)
            else:
                os.pread(fd, blk, off)
            n += 1
        dt = max(1e-6, time.perf_counter() - t0)
        res["read_iops"] = n / dt
        os.close(fd)
        try:
            mv.release()
            bufm.close()
        except Exception:
            pass
    except (OSError, AttributeError, ValueError) as e:
        res["error"] = str(e)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return res


def _drop_cache(path):
    """尽力丢弃该文件的页缓存，使读测试落到真实介质上。"""
    if not IS_LINUX:
        return
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)
    except (OSError, AttributeError):
        pass


# ============================================================
#  评分
# ============================================================
def score_cpu(single, multi):
    a = single / REF_CPU_SINGLE * 1000.0
    b = multi / REF_CPU_MULTI * 1000.0
    return {"single": round(a), "multi": round(b), "cpu": round(a * 0.4 + b * 0.6)}


def score_mem(mb_s):
    return round(mb_s / REF_MEM * 1000.0)


def score_disk(seq_write, seq_read):
    if not seq_write and not seq_read:
        return 0
    avg = (seq_write + seq_read) / 2.0
    return round(avg / REF_DISK_SEQ * 1000.0)


def grade(total):
    """综合评级。"""
    if total >= 1800:
        return "旗舰", "本次测试各环节均处于第一梯队", "ok"
    if total >= 1400:
        return "高性能", "足以承担重负载业务与批量计算", "ok"
    if total >= 1000:
        return "主流", "常见服务、容器、数据库都能胜任", "blue"
    if total >= 650:
        return "够用", "轻量 Web、文件服务、定时任务没问题", "warn"
    if total >= 300:
        return "入门", "适合做代理、下载、备份节点", "warn"
    return "待测", "数据不足", "mute"
