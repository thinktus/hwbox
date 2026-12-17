"""健康评估：终端界面与图形界面共用同一套判定逻辑。

两边必须给出完全一致的结论，所以这里不涉及任何渲染，
只返回结构化结果，由各自的界面层负责上色与排版。
"""

from . import collect as COL
from . import disk as DK
from . import util as U

import re

# 排序权重：越严重越靠前
_ORDER = {"bad": 0, "warn": 1, "ok": 2}


def evaluate(disks=None, mem=None, cpu_temp=None, check_smart=True,
             include_services=True):
    """体检结论列表，每项 {"level", "text"}。

    level: bad / warn / ok
    """
    out = []
    disks = disks if disks is not None else DK.list_disks()
    mem = mem if mem is not None else COL.mem_info()
    if cpu_temp is None:
        cpu_temp = COL.cpu_temp()

    _check_disks(out, disks, check_smart)
    _check_capacity(out, disks)
    _check_temp(out, cpu_temp)
    _check_mem(out, mem)
    _check_load(out)
    _check_gpu(out)
    if include_services:
        _check_services(out)

    out.sort(key=lambda x: _ORDER.get(x["level"], 3))
    return out


def summary(items):
    """把列表压成一句总评：("ok"|"warn"|"bad", "文案")"""
    if not items:
        return "ok", "没有发现异常"
    bad = [x for x in items if x["level"] == "bad"]
    warn = [x for x in items if x["level"] == "warn"]
    if bad:
        return "bad", "发现 %d 项严重问题，%d 项需关注" % (len(bad), len(warn))
    if warn:
        return "warn", "%d 项需要关注，其余正常" % len(warn)
    return "ok", "各项检查均通过"


# ============================================================
#  单项检查
# ============================================================
def _check_disks(out, disks, check_smart):
    if not disks:
        return
    if not check_smart:
        out.append({"level": "ok", "text": "共 %d 块磁盘" % len(disks)})
        return

    bad, warn, unknown = [], [], []
    for d in disks:
        s = DK.smart(d["node"])
        lvl, msg = DK.smart_verdict(s)
        item = "%s %s" % (d["node"], msg)
        if lvl == "bad":
            bad.append(item)
        elif lvl == "warn":
            warn.append(item)
        elif lvl == "unknown":
            unknown.append(d["node"])

    if bad:
        out.append({"level": "bad", "text": "磁盘故障：" + "；".join(bad)})
    if warn:
        out.append({"level": "warn", "text": "磁盘需关注：" + "；".join(warn)})
    if unknown:
        # 读不到必须单独说清：混在「正常 N 块」里会把读不到 SMART 的盘静默吞掉
        if not DK.smartctl_available():
            why = "未安装 smartmontools"
        elif DK.smart(unknown[0]).get("need_auth"):
            why = "执行一次 hwbox --authorize（或页面上的授权按钮）即可读取"
        elif len(unknown) == len(disks):
            why = "这些盘不提供 SMART 数据"
        else:
            why = "这些盘不提供 SMART 数据或读取失败"
        shown = "、".join(unknown[:4]) + ("…" if len(unknown) > 4 else "")
        out.append({"level": "warn",
                    "text": "无法读取 SMART（%d 块：%s）：%s"
                            % (len(unknown), shown, why)})
    if not (bad or warn or unknown):
        out.append({"level": "ok", "text": "磁盘 SMART 正常（%d 块）" % len(disks)})


def _check_capacity(out, disks):
    tight = []
    for d in disks:
        mu = DK.usage(DK.primary_mount(d["node"]))
        if mu and mu["pct"] >= 85:
            tight.append("%s 已用 %.0f%%" % (d["node"], mu["pct"]))
    if tight:
        out.append({"level": "warn", "text": "空间紧张：" + "，".join(tight)})


def _check_temp(out, cpu_temp):
    if cpu_temp is None:
        return
    if cpu_temp >= 85:
        out.append({"level": "bad", "text": "处理器温度 %.0f°C，散热异常" % cpu_temp})
    elif cpu_temp >= 70:
        out.append({"level": "warn", "text": "处理器温度 %.0f°C，偏高" % cpu_temp})
    else:
        out.append({"level": "ok", "text": "处理器温度 %.0f°C" % cpu_temp})


def _check_mem(out, mem):
    total, used = mem.get("total"), mem.get("used")
    if not total or not used:
        return
    pct = used * 100.0 / total
    if pct >= 90:
        out.append({"level": "warn",
                    "text": "内存占用 %.0f%%，接近上限（%s / %s）"
                            % (pct, U.fmt_bytes(used), U.fmt_bytes(total))})
    elif pct >= 80:
        out.append({"level": "warn",
                    "text": "内存占用 %.0f%%" % pct})
    else:
        out.append({"level": "ok",
                    "text": "内存占用 %.0f%%（%s / %s）"
                            % (pct, U.fmt_bytes(used), U.fmt_bytes(total))})


def _check_load(out):
    la = COL.loadavg()
    if not la:
        return
    threads = COL.cpu_info().get("threads") or 1
    try:
        n = float(la["5"])
    except (KeyError, TypeError, ValueError):
        return
    if n > threads * 1.5:
        out.append({"level": "warn",
                    "text": "5 分钟负载 %.2f，超过线程数 %d" % (n, threads)})
    elif n > threads:
        out.append({"level": "warn", "text": "5 分钟负载 %.2f，接近满载" % n})
    else:
        out.append({"level": "ok", "text": "系统负载 %.2f / %d 线程" % (n, threads)})


def _check_services(out):
    try:
        bad = COL.failed_units()
    except Exception:
        return
    if bad is None:
        # 非 systemd 或 systemctl 执行失败：没有结论就不乱报「无失败单元」
        return
    if bad:
        names = "、".join(str(u) for u in bad[:3])
        out.append({"level": "warn",
                    "text": "%d 个 systemd 单元启动失败：%s" % (len(bad), names)})
    else:
        out.append({"level": "ok", "text": "systemd 无失败单元"})


def _check_gpu(out):
    """有 NVIDIA 显卡、但没有能用的驱动。

    机器照常开机，所以不算「故障」，只是显卡现在用不了（CUDA、温度、显存全读不到）——
    归「需关注」。AMD / Intel 的驱动在内核里，没有「装驱动」这一步，这里不判。
    """
    try:
        cards = COL.gpu_list()
    except Exception:
        return
    nv = [c for c in cards
          if (c.get("pci_id") or "").lower().startswith("10de:")
          or "nvidia" in (c.get("name") or "").lower()]
    if not nv:
        return
    try:
        if COL.gpu_nvidia():
            out.append({"level": "ok", "text": "NVIDIA 驱动正常（nvidia-smi 可用）"})
            return
    except Exception:
        return
    # lspci 给的是「AD107M [GeForce RTX 4060 Max-Q / Mobile]」：方括号里才是大家认的名字
    raw = (nv[0].get("name") or "").replace("NVIDIA Corporation ", "").strip()
    m = re.search(r"\[([^\]]+)\]", raw)
    name = (m.group(1) if m else raw) or "NVIDIA 显卡"
    out.append({"level": "warn",
                "text": "检测到 %s，但没有能用的 NVIDIA 驱动：装驱动并重启后"
                        "才能跑 CUDA、看显卡温度" % name})
