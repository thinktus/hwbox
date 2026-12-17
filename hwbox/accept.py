"""一键验收：按顺序跑 CPU → 内存 → 硬盘 → GPU → PCIe → DCGM → 网卡，
汇总判定并自动生成验收报告（文本 + HTML，PDF 可随时从页面导出）。

设计原则：
  - 每项独立，缺硬件 / 缺工具 / 没权限如实标 skip 或 warn，不伪装成通过；
  - 任何一步失败不影响后续项目继续跑；
  - 结果落到 state 目录，写入报告时自动带上本次验收明细和最近单项测试；
  - 默认耗时控制在几十秒内（各项时长可调）。
"""

import os
import re
import shutil
import subprocess
import tempfile
import time

from . import VERSION
from . import bench as B
from . import collect as COL
from . import dcgm as DCGM
from . import disk as DK
from . import gpustress as GP
from . import netbench as NB
from . import pcie as PCIE
from . import state as ST

_HOST_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,253}$")
_IFACE_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,32}$")


class Cancelled(Exception):
    pass


def _num(v, default, lo, hi, integer=False):
    if v is None or v == "":
        n = default
    else:
        if isinstance(v, bool):
            raise ValueError("数值参数不合法")
        try:
            n = float(v)
        except (TypeError, ValueError):
            raise ValueError("数值参数不合法")
        if integer:
            if not float(n).is_integer():
                raise ValueError("整数参数不合法")
            n = int(n)
    if n < lo or n > hi:
        raise ValueError("参数超出范围（%s~%s）" % (lo, hi))
    return int(n) if integer else float(n)


def normalize_opts(body):
    body = body if isinstance(body, dict) else {}
    opts = {
        "cpu_seconds": _num(body.get("cpu_seconds"), 1.0, 0.5, 10.0),
        "mem_seconds": _num(body.get("mem_seconds"), 0.8, 0.3, 10.0),
        "disk_mb": _num(body.get("disk_mb"), 64, 16, 1024, integer=True),
        "disk_node": str(body.get("disk_node") or "").strip(),
        "gpu_seconds": _num(body.get("gpu_seconds"), 5, 1, 120, integer=True),
        "nic_peer": str(body.get("nic_peer") or "").strip(),
        "nic_port": _num(body.get("nic_port"), NB.DEFAULT_PORT, 1, 65535, integer=True),
        "nic_seconds": _num(body.get("nic_seconds"), 5, 1, 60, integer=True),
        "nic_iface": str(body.get("nic_iface") or "").strip(),
    }
    if opts["disk_node"] and not re.match(r"^[A-Za-z0-9._/-]{1,64}$", opts["disk_node"]):
        raise ValueError("磁盘设备名不合法")
    if opts["nic_peer"] and not _HOST_RE.match(opts["nic_peer"]):
        raise ValueError("测速对端地址不合法（填 IPv4 或主机名）")
    if opts["nic_iface"] and not _IFACE_RE.match(opts["nic_iface"]):
        raise ValueError("网卡名不合法")
    if opts["nic_peer"] and ":" in opts["nic_peer"]:
        # 允许 host:port 写法？统一要求只填主机，端口用 nic_port
        raise ValueError("对端地址只填 IPv4 / 主机名，端口填在端口框")
    return opts


def _item(key, name, status, summary, metrics=None, details=None, duration=None):
    return {
        "key": key, "name": name, "status": status, "summary": summary,
        "metrics": metrics or [], "details": details or {},
        "duration": round(duration, 2) if duration is not None else None,
    }


def _check(job):
    if job.cancelled():
        raise Cancelled()


def _run_gpustress(job, seconds):
    """在内嵌 gpustress 上跑 bench（FP32/FP16/BF16/FP8），返回 (result, err)。"""
    exe = GP.bin_path()
    if not exe:
        return None, "缺少内置 gpustress 二进制"
    ready, why = GP.driver_ready()
    if not ready:
        return None, why or "NVIDIA 驱动未就绪"
    opts = {"mode": "bench", "seconds": int(seconds), "mem": 80, "gpu": None,
            "loads": ["fp32", "fp16", "bf16", "fp8"], "iters": None}
    tmpd = tempfile.mkdtemp(prefix="hwbox-accept-gpu-")
    jpath = os.path.join(tmpd, "result.json")
    logp = os.path.join(tmpd, "gpustress.log")
    argv = GP.build_argv(opts, jpath)
    proc = None
    try:
        with open(logp, "w", encoding="utf-8", errors="replace") as logf:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=logf,
                                    stderr=subprocess.STDOUT)
            t0 = time.time()
            while proc.poll() is None:
                _check(job)
                time.sleep(0.15)
                job.set(job.progress, "GPU 跑分 / 显存带宽（已跑 %ds）" % int(time.time() - t0))
            rc = proc.wait()
        try:
            with open(logp, "r", encoding="utf-8", errors="replace") as f:
                tail = f.read()[-800:]
        except OSError:
            tail = ""
        data = GP.read_result(jpath)
        if rc != 0 or not data:
            why = GP.fail_reason(tail) or tail.strip()[-300:] or ("gpustress 退出码 %s" % rc)
            return None, why
        return data, ""
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        shutil.rmtree(tmpd, ignore_errors=True)


def _gpu_item(job, opts, prog_base, prog_span):
    t0 = time.time()
    info = GP.info()
    if not info.get("available"):
        return _item("gpu", "GPU 压测 / FP8·BF16 跑分", "skip",
                     info.get("ready_reason") or "未内置 gpustress", duration=time.time() - t0)
    if not (info.get("gpus") or COL.gpu_nvidia()):
        return _item("gpu", "GPU 压测 / FP8·BF16 跑分", "skip",
                     "未检测到可用 NVIDIA GPU（或驱动未就绪）",
                     duration=time.time() - t0)
    if not info.get("ready"):
        return _item("gpu", "GPU 压测 / FP8·BF16 跑分", "warn",
                     info.get("driver_reason") or info.get("ready_reason") or "gpustress 未就绪",
                     duration=time.time() - t0)
    job.set(prog_base, "GPU 跑分（BF16 / FP8 / 显存带宽）…")
    data, err = _run_gpustress(job, opts["gpu_seconds"])
    if err:
        return _item("gpu", "GPU 压测 / FP8·BF16 跑分", "fail", err,
                     duration=time.time() - t0)
    gpus = data.get("gpus") or []
    if not gpus:
        return _item("gpu", "GPU 压测 / FP8·BF16 跑分", "fail",
                     "gpustress 未返回任何显卡结果", duration=time.time() - t0)
    errs = sum(int(g.get("errors") or 0) for g in gpus)
    bad = sum(int(g.get("mem_bad_words") or 0) for g in gpus)
    # gpustress 的结果 JSON 没有顶层 ok，只有每张卡的 verdict；
    # 判定口径与 server.job_gpustress 保持一致：全部 PASS 且无校验错误 / 坏字。
    failed = [g for g in gpus if str(g.get("verdict") or "").upper() != "PASS"]
    ok = not failed and errs == 0 and bad == 0
    first = gpus[0]

    def _fmt(v, nd=2):
        try:
            x = float(v)
        except (TypeError, ValueError):
            return None
        if x < 0:
            return None
        return ("%." + str(nd) + "f") % x

    metrics = [{"label": "显卡数", "value": str(len(gpus))}]
    fp8 = _fmt(first.get("tflops_fp8"))
    bf16 = _fmt(first.get("tflops_bf16"))
    bw = _fmt(first.get("bw_gbs"), 1)
    fp32 = _fmt(first.get("best_fp32_tflops") or first.get("tflops_fp32"))
    if fp32:
        metrics.append({"label": "FP32", "value": fp32 + " TFLOPS"})
    if bf16:
        metrics.append({"label": "BF16", "value": bf16 + " TFLOPS"})
    if fp8:
        metrics.append({"label": "FP8", "value": fp8 + " TFLOPS"})
    if bw:
        metrics.append({"label": "显存带宽", "value": bw + " GB/s"})
    metrics.append({"label": "校验错误 / 坏字", "value": "%d / %d" % (errs, bad)})
    thr = sum(int(g.get("thermal_throttle_samples") or 0) for g in gpus)
    pw_thr = sum(int(g.get("power_throttle_samples") or 0) for g in gpus)
    if thr or pw_thr:
        metrics.append({"label": "降频采样", "value": "热 %d / 功耗 %d" % (thr, pw_thr)})
    bits = []
    if fp8:
        bits.append("FP8 %s TFLOPS" % fp8)
    if bf16:
        bits.append("BF16 %s TFLOPS" % bf16)
    if bw:
        bits.append("显存带宽 %s GB/s" % bw)
    summary = "%d 张卡" % len(gpus) + (" · " + " · ".join(bits) if bits else "")
    if not ok:
        summary += " · 存在校验错误或 FAIL"
    per_gpu = [{
        "index": g.get("index"), "name": g.get("name"),
        "verdict": g.get("verdict"),
        "fp32": g.get("best_fp32_tflops") or g.get("tflops_fp32"),
        "bf16": g.get("tflops_bf16"), "fp8": g.get("tflops_fp8"),
        "bw_gbs": g.get("bw_gbs"), "errors": g.get("errors"),
        "mem_bad_words": g.get("mem_bad_words"),
        "peak_temp_c": g.get("peak_temp_c"),
        "elapsed_s": g.get("elapsed_s"),
    } for g in gpus]
    try:
        el_max = max(float(g.get("elapsed_s") or 0) for g in gpus)
    except (TypeError, ValueError):
        el_max = 0.0
    return _item("gpu", "GPU 压测 / FP8·BF16 跑分", "pass" if ok else "fail",
                 summary, metrics=metrics,
                 details={"mode": first.get("mode") or data.get("mode"),
                          "gpus": per_gpu,
                          "elapsed": round(el_max, 1) if el_max else None},
                 duration=time.time() - t0)


def _cpu_item(job, opts, prog_base):
    t0 = time.time()
    sec = opts["cpu_seconds"]
    job.set(prog_base, "CPU 单核跑分…")
    single = B.cpu_single(sec, cancel=job.cancelled)
    _check(job)
    job.set(prog_base + 0.03, "CPU 多核跑分…")
    multi, minfo = B.cpu_multi(sec * 1.3, cancel=job.cancelled)
    _check(job)
    sc = B.score_cpu(single, multi)
    try:
        temp = COL.cpu_temp()
    except Exception:
        temp = None
    if temp is None:
        status = "pass"
        temp_txt = "无温度传感器"
    elif temp >= 85:
        status = "fail"
        temp_txt = "%.1f°C（≥85°C 散热异常）" % temp
    elif temp >= 70:
        status = "warn"
        temp_txt = "%.1f°C（≥70°C 偏高）" % temp
    else:
        status = "pass"
        temp_txt = "%.1f°C" % temp
    metrics = [
        {"label": "单核评分", "value": str(sc["single"])},
        {"label": "多核评分", "value": str(sc["multi"])},
        {"label": "CPU 综合", "value": str(sc["cpu"])},
        {"label": "温度", "value": temp_txt},
    ]
    summary = "单核 %s / 多核 %s（综合 %s） · %s" % (
        sc["single"], sc["multi"], sc["cpu"], temp_txt)
    return _item("cpu", "CPU 跑分与温度", status, summary, metrics=metrics,
                 details={"single": round(single), "multi": round(multi),
                          "multi_mode": minfo.get("mode"), "score": sc,
                          "temp": temp},
                 duration=time.time() - t0)


def _mem_item(job, opts, prog_base):
    t0 = time.time()
    job.set(prog_base, "内存带宽…")
    mb, info = B.mem_bandwidth(opts["mem_seconds"])
    _check(job)
    score = B.score_mem(mb)
    status = "pass"
    if not mb or mb <= 0:
        status = "fail"
    elif score < 100:
        status = "warn"
    metrics = [
        {"label": "拷贝带宽", "value": "%.0f MB/s" % mb},
        {"label": "评分", "value": str(score)},
    ]
    summary = "%.0f MB/s（%s 分）" % (mb, score)
    return _item("mem", "内存带宽", status, summary, metrics=metrics,
                 details={"mb_s": mb, "score": score, "info": info},
                 duration=time.time() - t0)


def _disk_item(job, opts, prog_base):
    t0 = time.time()
    disks = DK.list_disks()
    if not disks:
        return _item("disk", "硬盘 SMART 与读写测速", "skip", "未检测到物理磁盘",
                     duration=time.time() - t0)
    chosen = None
    if opts.get("disk_node"):
        for d in disks:
            if d["node"] == opts["disk_node"]:
                chosen = d
                break
        if chosen is None:
            return _item("disk", "硬盘 SMART 与读写测速", "fail",
                         "找不到指定磁盘：%s" % opts["disk_node"], duration=time.time() - t0)
    work = None
    if chosen:
        work, _m = DK.writable_dir(chosen["node"])
        if not work:
            return _item("disk", "硬盘 SMART 与读写测速", "warn",
                         "%s 没有当前用户可写的目录，无法测速" % chosen["node"],
                         duration=time.time() - t0)
    else:
        for d in sorted(disks, key=lambda x: x.get("size") or 0, reverse=True):
            w, _m = DK.writable_dir(d["node"])
            if w:
                chosen = d
                work = w
                break
    if not chosen or not work:
        return _item("disk", "硬盘 SMART 与读写测速", "warn",
                     "所有磁盘都没有当前用户可写的测试目录（可试 sudo hwbox）",
                     duration=time.time() - t0)
    node = chosen["node"]
    job.set(prog_base, "硬盘 SMART（%s）…" % node)
    try:
        s = DK.smart(node)
        smart_lvl, smart_msg = DK.smart_verdict(s)
    except Exception as e:
        s, smart_lvl, smart_msg = {}, "unknown", str(e)
    _check(job)
    # 写盘测试前先看剩余空间：不够就别硬写，以免把分区写满导致系统异常
    try:
        free_mb = shutil.disk_usage(work).free / 1048576.0
    except OSError:
        free_mb = None
    need_mb = opts["disk_mb"] + min(64, opts["disk_mb"]) + 32
    if free_mb is not None and free_mb < need_mb:
        status = "fail" if smart_lvl == "bad" else "warn"
        summary = "%s 可写分区剩余 %.0f MB，不足 %d MB，跳过读写测速" % (
            node, free_mb, need_mb)
        if smart_lvl in ("warn", "bad"):
            summary += " · SMART %s：%s" % (
                "异常" if smart_lvl == "bad" else "注意", smart_msg)
        elif smart_lvl == "unknown":
            summary += " · SMART 未读取（%s）" % smart_msg
        return _item("disk", "硬盘 SMART 与读写测速", status, summary,
                     metrics=[{"label": "SMART", "value": smart_msg}],
                     details={"node": node, "model": chosen.get("model"),
                              "work_dir": work, "smart_level": smart_lvl,
                              "smart_msg": smart_msg,
                              "skipped_speed": "low_space"},
                     duration=time.time() - t0)
    job.set(prog_base + 0.02, "硬盘顺序读写（%s，%d MB）…" % (node, opts["disk_mb"]))
    seq = B.disk_seq(work, size_mb=opts["disk_mb"], cancel=job.cancelled,
                     on_progress=lambda what, p: job.set(
                         prog_base + 0.02 + p * 0.06, "硬盘%s中…" % what))
    if seq.get("cancelled"):
        raise Cancelled()
    job.set(prog_base + 0.08, "硬盘 4K 随机读写（%s）…" % node)
    rnd = B.disk_rand(work, size_mb=min(64, opts["disk_mb"]),
                      cancel=job.cancelled)
    _check(job)
    status = "pass"
    if seq.get("error") or rnd.get("error"):
        status = "fail"
    elif smart_lvl == "bad":
        status = "fail"
    elif smart_lvl == "warn" or smart_lvl == "unknown":
        status = "warn"
    metrics = []
    if seq.get("write") is not None:
        metrics.append({"label": "顺序写", "value": "%.0f MB/s" % seq["write"]})
    if seq.get("read") is not None:
        metrics.append({"label": "顺序读", "value": "%.0f MB/s" % seq["read"]})
    if rnd.get("write_iops") is not None:
        metrics.append({"label": "4K 随机写", "value": "%d IOPS" % int(rnd["write_iops"])})
    if rnd.get("read_iops") is not None:
        metrics.append({"label": "4K 随机读", "value": "%d IOPS" % int(rnd["read_iops"])})
    metrics.append({"label": "SMART", "value": smart_msg})
    if seq.get("error"):
        summary = "顺序读写失败：%s" % seq.get("error")
    elif rnd.get("error"):
        summary = "4K 随机失败：%s" % rnd.get("error")
    else:
        summary = "%s 顺序读 %.0f / 写 %.0f MB/s · 4K 随机读 %d / 写 %d IOPS" % (
            node, seq.get("read") or 0, seq.get("write") or 0,
            int(rnd.get("read_iops") or 0), int(rnd.get("write_iops") or 0))
    if smart_lvl in ("warn", "bad"):
        summary += " · SMART %s：%s" % ("异常" if smart_lvl == "bad" else "注意", smart_msg)
    elif smart_lvl == "unknown":
        summary += " · SMART 未读取（%s）" % smart_msg
    return _item("disk", "硬盘 SMART 与读写测速", status, summary,
                 metrics=metrics,
                 details={"node": node, "model": chosen.get("model"),
                          "work_dir": work, "smart_level": smart_lvl,
                          "smart_msg": smart_msg, "seq": seq, "rand": rnd},
                 duration=time.time() - t0)


def _pcie_item(job, opts, prog_base):
    t0 = time.time()
    job.set(prog_base, "PCIe 链路与拓扑…")
    topo = PCIE.topology(force=True)
    sm = topo.get("summary") or {}
    total = sm.get("total") or 0
    if not total:
        return _item("pcie", "PCIe 链路 / 拓扑", "skip",
                     "未读到 PCIe sysfs 信息（非 Linux 或无 /sys/bus/pci）",
                     duration=time.time() - t0)
    deg = sm.get("degraded_list") or []
    status = "warn" if deg else "pass"
    metrics = [
        {"label": "PCI 设备", "value": str(total)},
        {"label": "带链路信息", "value": str(sm.get("with_link") or 0)},
        {"label": "链路降级", "value": str(len(deg))},
    ]
    key_devs = []
    for d in topo.get("devices") or []:
        if d["category"] in ("gpu", "net", "nvme") and d.get("has_link"):
            key_devs.append({
                "bdf": d["bdf"], "name": d["name"], "category": d["category"],
                "current": "%s / x%s" % (d["link_speed"] or "—", d["link_width"] or "—"),
                "max": "%s / x%s" % (d["max_speed"] or "—", d["max_width"] or "—"),
                "degraded": d["degraded"],
                "replay_timeout": d.get("replay_timeout"),
            })
            if len(key_devs) >= 8:
                break
    gpus = [d for d in key_devs if d["category"] == "gpu"]
    if gpus:
        g = gpus[0]
        summary = "GPU %s 链路 %s（上限 %s）" % (
            g["bdf"].split(":")[-2] + ":" + g["bdf"].split(":")[-1], g["current"], g["max"])
        gd = PCIE.find(g["bdf"])
        if gd and gd.get("speed_reduced"):
            summary += "；当前速率低于上限（空闲省电也可能降速）"
    else:
        summary = "%d 个 PCI 设备，%d 个带链路信息" % (total, sm.get("with_link") or 0)
    if deg:
        summary += "；%d 个链路降级：%s" % (len(deg), "；".join(
            "%s %s（上限 %s）" % (x.get("bdf"), x.get("current"), x.get("max"))
            for x in deg[:3]))
    return _item("pcie", "PCIe 链路 / 拓扑", status, summary, metrics=metrics,
                 details={"summary": sm, "devices": key_devs,
                          "degraded": deg},
                 duration=time.time() - t0)


def _dcgm_item(job, opts, prog_base):
    t0 = time.time()
    job.set(prog_base, "DCGM 指标 / Replay 计数…")
    dc = DCGM.sample(force=True)
    if not dc.get("installed"):
        return _item("dcgm", "DCGM 指标 / Replay 计数", "skip",
                     dc.get("error") or "未安装 DCGM（dcgmi）——需要 NVIDIA datacenter-gpu-manager",
                     metrics=[{"label": "数据源", "value": "不可用"}],
                     duration=time.time() - t0)
    if not dc.get("ready"):
        return _item("dcgm", "DCGM 指标 / Replay 计数", "warn",
                     "DCGM 已安装但未就绪：%s" % (dc.get("error") or "未知原因"),
                     duration=time.time() - t0)
    gpus = dc.get("gpus") or []
    if not gpus:
        return _item("dcgm", "DCGM 指标 / Replay 计数", "warn",
                     "DCGM 未返回 GPU 指标", duration=time.time() - t0)
    try:
        from . import alerts as AL
        replay_warn = float(AL.load_config().get("pcie_replay_warn") or 1000)
    except Exception:
        replay_warn = 1000.0
    status = "pass"
    metrics = []
    rows = []
    for g in gpus:
        gid = g.get("gpu")
        rep = g.get("replay")
        lgen, lwidth = g.get("link_gen"), g.get("link_width")
        mlgen, mlwidth = g.get("max_link_gen"), g.get("max_link_width")
        link_txt = ""
        width_low = bool(mlwidth is not None and lwidth is not None and lwidth < mlwidth)
        gen_low = bool(mlgen is not None and lgen is not None and lgen < mlgen)
        if lgen is not None or lwidth is not None:
            link_txt = "Gen%s x%s" % (lgen if lgen is not None else "?",
                                      lwidth if lwidth is not None else "?")
            # 与 sysfs 口径一致：只有协商宽度缩水才算链路降级；
            # 链路代数/速率会被 PCIe 空闲省电动态降低，只做提示不算故障。
            if width_low:
                status = "warn"
        if isinstance(rep, (int, float)) and rep >= replay_warn > 0:
            status = "warn"
        row = {
            "gpu": gid, "temp": g.get("temp"), "power": g.get("power"),
            "gpu_util": g.get("gpu_util"), "mem_used": g.get("mem_used"),
            "mem_total": g.get("mem_total"), "replay": rep,
            "link_gen": lgen, "link_width": lwidth,
            "max_link_gen": mlgen, "max_link_width": mlwidth,
            "link_width_low": width_low, "link_gen_low": gen_low,
            "nvlink_replay": g.get("nvlink_replay"),
            "ecc_sbe": g.get("ecc_sbe"), "ecc_dbe": g.get("ecc_dbe"),
        }
        rows.append(row)
        if gid == gpus[0].get("gpu"):
            metrics.append({"label": "GPU 温度", "value": (
                "%.0f°C" % g["temp"]) if isinstance(g.get("temp"), (int, float)) else "—"})
            metrics.append({"label": "功耗", "value": (
                "%.0fW" % g["power"]) if isinstance(g.get("power"), (int, float)) else "—"})
            metrics.append({"label": "GPU 利用率", "value": (
                "%.0f%%" % g["gpu_util"]) if isinstance(g.get("gpu_util"), (int, float)) else "—"})
            metrics.append({"label": "PCIe Replay 计数", "value": (
                "%d" % int(rep)) if isinstance(rep, (int, float)) else "—"})
            if link_txt:
                metrics.append({"label": "PCIe 链路", "value": link_txt})
    first = rows[0]
    rep_txt = ("%d" % int(first["replay"])) if isinstance(first.get("replay"), (int, float)) else "—"
    summary = "%d 张卡 · 温度 %s · 功耗 %s · Replay %s" % (
        len(rows),
        ("%.0f°C" % first["temp"]) if isinstance(first.get("temp"), (int, float)) else "—",
        ("%.0fW" % first["power"]) if isinstance(first.get("power"), (int, float)) else "—",
        rep_txt)
    if first.get("link_gen") is not None:
        summary += " · PCIe Gen%s x%s" % (first["link_gen"], first.get("link_width"))
    if status == "warn":
        summary += " · 存在需关注项（PCIe 链路宽度降级或 Replay 计数偏高）"
    elif any(r.get("link_gen_low") for r in rows):
        summary += " · PCIe 链路代数低于上限（可能空闲省电降速）"
    src = dc.get("source") or ""
    if "NVML" in src:
        metrics.insert(0, {"label": "数据源", "value": "NVML 直采"})
        summary += " · 数据源：内置 NVML 直采"
        if dc.get("dcgm_error"):
            summary += "（DCGM 未就绪：%s）" % dc.get("dcgm_error")
    return _item("dcgm", "DCGM 指标 / Replay 计数", status, summary,
                 metrics=metrics, details={"gpus": rows, "fields": dc.get("fields"),
                                           "source": src},
                 duration=time.time() - t0)


def _nic_item(job, opts, prog_base):
    t0 = time.time()
    job.set(prog_base, "网卡链路与打流测速…")
    try:
        ifaces = [i for i in COL.net_ifaces() if i.get("name") != "lo"]
    except Exception:
        ifaces = []
    up = [i for i in ifaces if i.get("state") == "up"]
    pmap = PCIE.iface_pci_map()
    iface_rows = []
    for i in up:
        bdf = pmap.get(i["name"], "")
        link = ""
        if bdf:
            d = PCIE.find(bdf)
            if d and d.get("has_link"):
                link = "%s / x%s" % (d.get("link_speed") or "—", d.get("link_width") or "—")
        iface_rows.append({"name": i["name"], "speed": i.get("speed"),
                           "pci": bdf, "pcie_link": link,
                           "ipv4": (COL.net_addrs().get(i["name"]) or {}).get("ipv4", [])})
    metrics = [{"label": "Up 接口", "value": str(len(up))}]
    if not ifaces:
        return _item("nic", "网卡链路与打流测速", "skip", "未检测到网卡接口",
                     metrics=metrics, details={"ifaces": []}, duration=time.time() - t0)
    if not up:
        return _item("nic", "网卡链路与打流测速", "fail",
                     "没有处于 up 状态的网卡", metrics=metrics,
                     details={"ifaces": iface_rows}, duration=time.time() - t0)
    # 优先拿有 PCIe 地址的物理网卡做摘要，避免选中 docker0 / veth 之类虚拟口
    first = sorted(up, key=lambda i: (0 if pmap.get(i["name"]) else 1,
                                      i["name"]))[0]
    metrics.append({"label": "接口", "value": first["name"]})
    metrics.append({"label": "链路速率", "value": (
        "%s Mb/s" % first["speed"]) if first.get("speed") else "—"})
    summary = "%d 个网卡 up（%s%s）" % (
        len(up), first["name"],
        " %s Mb/s" % first["speed"] if first.get("speed") else "")
    details = {"ifaces": iface_rows, "peer": opts["nic_peer"], "port": opts["nic_port"]}
    if not opts["nic_peer"]:
        return _item("nic", "网卡链路与打流测速", "skip",
                     summary + "；未配置测速对端（未跑吞吐）",
                     metrics=metrics, details=details,
                     duration=time.time() - t0)
    job.set(prog_base + 0.02, "网卡打流测速 → %s:%d…" % (
        opts["nic_peer"], opts["nic_port"]))
    res = NB.run_client(
        opts["nic_peer"], port=opts["nic_port"], seconds=opts["nic_seconds"],
        iface=opts["nic_iface"],
        on_progress=lambda m: job.set(job.progress, m),
        cancel=job.cancelled)
    if res.get("cancelled"):
        raise Cancelled()
    if res.get("error"):
        msg = "打流失败：%s" % res["error"]
        if res.get("partial") and res.get("bytes"):
            msg += "（中断前已发送 %.1f MB / %.2f Gbps）" % (
                res["bytes"] / 1048576.0, res.get("gbps") or 0)
        return _item("nic", "网卡链路与打流测速", "fail", msg, metrics=metrics,
                     details=dict(details, transfer=res),
                     duration=time.time() - t0)
    metrics.append({"label": "吞吐", "value": "%.2f Gbps" % res["gbps"]})
    metrics.append({"label": "吞吐（MB/s）", "value": "%.0f MB/s" % res["mb_s"]})
    metrics.append({"label": "对端", "value": "%s:%s" % (res["host"], res["port"])})
    summary += " · 对端 %s 吞吐 %.2f Gbps（%.0f MB/s）" % (
        res["host"], res["gbps"], res["mb_s"])
    details["transfer"] = res
    return _item("nic", "网卡链路与打流测速", "pass", summary,
                 metrics=metrics, details=details, duration=time.time() - t0)


def run_acceptance(job, body=None):
    opts = normalize_opts(body)
    t_start = time.time()
    items = []
    try:
        # 进度按顺序推进，每项内部只做粗粒度更新，避免进度倒退
        job.set(0.02, "准备验收：" + COL.hostname())
        items.append(_cpu_item(job, opts, 0.05))
        job.set(0.26, "CPU 项完成")
        items.append(_mem_item(job, opts, 0.28))
        job.set(0.33, "内存项完成")
        items.append(_disk_item(job, opts, 0.35))
        job.set(0.55, "硬盘项完成")
        items.append(_gpu_item(job, opts, 0.56, 0.18))
        job.set(0.76, "GPU 项完成")
        items.append(_pcie_item(job, opts, 0.77))
        items.append(_dcgm_item(job, opts, 0.81))
        items.append(_nic_item(job, opts, 0.85))
        _check(job)
    except Cancelled:
        return {"cancelled": True}

    rank = {"pass": 0, "skip": 0, "warn": 1, "fail": 2}
    worst = "pass"
    for it in items:
        if rank.get(it["status"], 0) > rank.get(worst, 0):
            worst = it["status"]
    n_pass = sum(1 for x in items if x["status"] == "pass")
    n_warn = sum(1 for x in items if x["status"] == "warn")
    n_fail = sum(1 for x in items if x["status"] == "fail")
    n_skip = sum(1 for x in items if x["status"] == "skip")
    if worst == "pass" and n_skip > 0:
        # 有项目因缺硬件 / 缺工具 / 没配对端而没跑，总体不能算“通过”，
        # 否则容易让人误以为所有检查都验证过了。
        overall = "incomplete"
    else:
        overall = {"pass": "pass", "warn": "warn", "fail": "fail"}.get(worst, "pass")
    label = {"pass": "通过", "warn": "有注意项", "fail": "未通过",
             "incomplete": "部分完成"}[overall]
    summary = "%s（通过 %d · 注意 %d · 失败 %d · 跳过 %d）" % (
        label, n_pass, n_warn, n_fail, n_skip)
    job.set(0.90, "汇总结果并生成验收报告…")
    result = {
        "ts": time.time(),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "host": COL.hostname(),
        "version": VERSION,
        "overall": overall,
        "summary": summary,
        "items": items,
        "options": opts,
        "elapsed": round(time.time() - t_start, 1),
        "report": {},
    }
    ST.save_acceptance(result)
    try:
        from . import report as R
        from . import report_html as RH
        txt = R.build_text()
        html = RH.build_html()
        txt_path, html_path = ST.write_acceptance_reports(txt, html)
        result["report"] = {"txt": txt_path, "html": html_path}
        ST.save_acceptance(result)
    except Exception as e:
        result["report_error"] = str(e)[:200]
    try:
        from . import alerts as AL
        AL.notify_acceptance(result)
    except Exception:
        pass
    job.set(1.0, "验收完成：%s" % label)
    return result
