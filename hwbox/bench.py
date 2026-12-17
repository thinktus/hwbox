"""hwbox 性能测试：CPU 跑分、内存带宽、磁盘测速。

全部通过临时负载完成，不修改系统设置，磁盘测试只在指定目录读写临时文件。
"""

import os
import sys
import time

from . import util as U
from .util import IS_LINUX

# 归一化基准（高性能桌面 / 入门服务器约为 1000 分）
REF_CPU_SINGLE = 16_000_000.0    # 次/秒
REF_CPU_MULTI = 240_000_000.0    # 次/秒（16 核量级）
# 内存口径是「整块拷贝的读+写合计」。旧值 12 GB/s 是按错误的测量方式
# 定的（只搬 1/64 字节却按全量记账），换算过来实际要求 36 GB/s 才算
# 1000 分。48 GB/s 对应 DDR5-5600 双通道（理论 89.6 GB/s，memcpy
# 实测约 45~50 GB/s），DDR4-3200 双通道落在 400~500 分。
REF_MEM = 48_000.0               # MB/s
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
def _block_copy():
    """返回 (copy, 说明)。copy(dst, src, n) 按字节整块搬；ctypes 不可用时给 None。"""
    try:
        import ctypes
        # 先确认能用：拿一块小内存试搬一次
        a = bytearray(b"\x01" * 16)
        b = bytearray(16)
        pa = ctypes.addressof((ctypes.c_char * 16).from_buffer(a))
        pb = ctypes.addressof((ctypes.c_char * 16).from_buffer(b))
        ctypes.memmove(pb, pa, 16)
        if bytes(b) != bytes(a):
            return None, "memoryview 切片"
        return ctypes.memmove, "ctypes.memmove"
    except Exception:
        return None, "memoryview 切片"


def mem_bandwidth(seconds=0.8):
    """顺序拷贝带宽（MB/s，读 + 写合计）。

    早先的实现是沿 64 字节步长一个字节一个字节地赋值，再抽样回读：
    那测的是 Python 循环开销（每次 20~30 ns），而且实际只写了 1/64
    的字节却按全量记账，结果必然虚低（同一台机器测出 5.6 GB/s，
    而真实 memmove 是 23 GB/s）。改成整块 memcpy 两个 64MB 缓冲区，
    缓冲区远大于 L3，跳过缓存直接压内存，读、写都按全量计。
    """
    copy, how = _block_copy()
    size = 0
    src = dst = None
    for mb in (64, 32, 16, 8, 4):
        try:
            size = mb * 1024 * 1024
            src = bytearray(size)
            dst = bytearray(size)
            break
        except MemoryError:
            size = 0
            src = dst = None
            continue
    if not size:
        return 0.0, {"size_mb": 0, "rounds": 0, "mode": "内存不足"}
    # 先把页全部落地，免得头几轮把缺页开销算成带宽
    for i in range(0, size, 4096):
        src[i] = i & 0xFF
    if copy is not None:
        import ctypes
        pa = ctypes.addressof((ctypes.c_char * size).from_buffer(src))
        pb = ctypes.addressof((ctypes.c_char * size).from_buffer(dst))
        call = lambda: copy(pb, pa, size)
    else:
        mv_src, mv_dst = memoryview(src), memoryview(dst)
        call = lambda: mv_dst.__setitem__(slice(None), mv_src)
    rates = []
    t_end = time.perf_counter() + seconds
    while time.perf_counter() < t_end:
        t0 = time.perf_counter()
        call()
        dt = time.perf_counter() - t0
        if dt > 1e-6:
            rates.append((size * 2) / (1024.0 * 1024.0) / dt)
    if not rates:
        return 0.0, {"size_mb": size // (1024 * 1024), "rounds": 0, "mode": how}
    rates.sort()
    n = len(rates)
    # 取中位数：单轮会被调度抖动抬高，取最大等于挑运气最好的一次
    med = rates[n // 2] if n % 2 else (rates[n // 2 - 1] + rates[n // 2]) / 2.0
    return med, {"size_mb": size // (1024 * 1024), "rounds": n,
                 "mode": how, "peak": round(rates[-1])}


# ============================================================
#  磁盘测速
# ============================================================
def disk_seq(path, size_mb=128, cancel=None, on_progress=None):
    """顺序写 + 顺序读，返回 {"write": MB/s, "read": MB/s, "direct": bool}。

    优先走 O_DIRECT：不经过页缓存，写下去就是介质的速度，读也绕开
    回读命中缓存的问题。之前是 buffered 写 + fsync、读前 fadvise 丢
    缓存，同一块 NVMe 上写会在 950 和 2600 MB/s 之间跳（差在几时
    触发回写、文件块什么时候真正分配），读则被页缓存预读卡在
    1.3~1.5 GB/s，和 dd 的 3.6 GB/s 对不上。tmpfs 之类不支持
    O_DIRECT 的文件系统自动退回 buffered 路径。
    """
    if not path or not os.path.isdir(path):
        return {"error": "目录不可写：%s" % path}
    tmp = os.path.join(path, ".hwbox_bench.tmp")
    blk = 1024 * 1024
    buf = b"\x5a" * blk
    res = {}
    try:
        fd, direct = _open_direct(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC)
        res["direct"] = direct
        if direct:
            # O_DIRECT 要求缓冲区和长度都按块对齐：mmap 出来天然是页对齐的
            chunk = 4 * blk
            bm = _aligned_buf(chunk, buf * 4)
            mv = memoryview(bm)
            try:
                # 先写一小段热身：空闲一会儿的盘第一笔写会慢一倍
                os.write(fd, mv[:chunk])
                os.ftruncate(fd, 0)
                # ftruncate 只把文件截短，不重置文件偏移：不 lseek 回去，
                # 正式写入会从 4 MiB 处开始，开头留一个 4 MiB 的稀疏洞
                os.lseek(fd, 0, os.SEEK_SET)
                left = size_mb * blk
                done = 0
                t0 = time.perf_counter()
                while left > 0:
                    if cancel and cancel():
                        raise KeyboardInterrupt
                    n = min(chunk, left)
                    # write 可能短写，按返回值补齐，别把少写的块算成满速
                    view = mv[:n]
                    sent = 0
                    while sent < n:
                        w = os.write(fd, view[sent:])
                        if w <= 0:
                            raise OSError("写入未推进")
                        sent += w
                    left -= n
                    done += n
                    if on_progress and done % (32 * blk) == 0:
                        on_progress("写入", done / float(size_mb * blk))
                res["write"] = size_mb / max(1e-6, time.perf_counter() - t0)
            finally:
                os.close(fd)

            fd, _ = _open_direct(tmp, os.O_RDONLY)
            try:
                total = 0
                t0 = time.perf_counter()
                while True:
                    if cancel and cancel():
                        raise KeyboardInterrupt
                    n = os.readv(fd, [mv])
                    if not n:
                        break
                    total += n
                    if on_progress and total % (32 * blk) == 0:
                        on_progress("读取", min(0.99, total / float(size_mb * blk)))
                res["read"] = (total / (1024.0 * 1024.0)) / max(
                    1e-6, time.perf_counter() - t0)
            finally:
                os.close(fd)
                try:
                    mv.release()
                    bm.close()
                except Exception:
                    pass
        else:
            # 退回 buffered：写完整段再 fsync，读前把该文件的页缓存丢掉
            t0 = time.perf_counter()
            fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC)
            try:
                for i in range(size_mb):
                    if cancel and cancel():
                        raise KeyboardInterrupt
                    os.write(fd, buf)
                    if on_progress and i % 32 == 0:
                        on_progress("写入", i / float(size_mb))
                try:
                    os.fsync(fd)
                except OSError:
                    pass
            finally:
                os.close(fd)
            res["write"] = size_mb / max(1e-6, time.perf_counter() - t0)

            _drop_cache(tmp)
            fd = os.open(tmp, os.O_RDONLY)
            n = 0
            t0 = time.perf_counter()
            try:
                while True:
                    if cancel and cancel():
                        raise KeyboardInterrupt
                    b = os.read(fd, blk * 4)
                    if not b:
                        break
                    n += len(b)
                    if on_progress and (n // (blk * 4)) % 32 == 0:
                        on_progress("读取", min(0.99, n / float(size_mb * blk)))
            finally:
                os.close(fd)
            res["read"] = (n / (1024.0 * 1024.0)) / max(1e-6, time.perf_counter() - t0)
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
        # 先把文件铺满并落盘，随机写就不会掺进分配空间的耗时；
        # 必须铺满 total_blocks：随机偏移上限就是 total_blocks，少铺的部分
        # 会落在稀疏洞 / EOF 之后，读测试直接撞 0，IOPS 虚高。
        with open(tmp, "wb") as f:
            left = total_blocks
            step = 4096                      # 每次写 16 MiB，避免一次性拼超大 bytes
            fill = buf * min(total_blocks, step)
            while left > 0:
                nb = min(left, step)
                f.write(fill[:nb * blk])
                left -= nb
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
