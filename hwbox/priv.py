"""需要 root 的两类数据（DMI 内存条、SMART 健康）怎么让普通用户也能看。

这两样东西在 Linux 上绕不开权限：dmidecode 要读 /dev/mem，smartctl 要发
SG_IO / NVMe 管理命令。以前的做法是让用户「用 sudo hwbox 重新启动」，在
SSH 场景里等于没法用。现在的策略是：能直读就直读，能静默提权就静默提权，
实在不行才让用户授权一次，授权结果缓存下来，之后普通用户启动也能直接看。

尝试顺序（每一步都很短，不会卡界面）：

  1. 直接执行   —— 已经是 root、smartctl 带了 capabilities、用户在 disk 组
  2. sudo -n    —— 配了 NOPASSWD 的机器静默通过，绝不弹密码
  3. 本地缓存   —— ~/.cache/hwbox/ 下上一次授权的结果
  4. 授权       —— 由界面发起：输一次 sudo 密码，或走 pkexec 系统授权框

缓存只放硬件快照（DMI 文本、smartctl JSON），目录 0700、文件 0600。
密码只在请求里用一次，不落盘、不写日志、不留在进程里。
"""

import os
import re
import shutil
import stat
import subprocess
import time

from . import util as U

# sudo -n 的探测结果缓存多久：太短会反复试，太长会在 NOPASSWD 刚配上时漏判
_SUDO_N = {"ts": 0.0, "ok": False}
_SUDO_N_TTL = 20.0


# ============================================================
#  缓存目录
# ============================================================
def cache_path():
    """缓存目录的预期路径（只算路径，不创建目录）。"""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache")
    return os.path.join(base, "hwbox")


def cache_dir(create=True):
    """缓存目录。create=False 时只检查现有目录，不产生 mkdir 副作用（GET 接口用）。"""
    path = cache_path()
    if not create:
        return path if os.path.isdir(path) else ""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
    except Exception:
        return ""
    # 早先版本建出来的目录可能带着 umask 的组/其他权限，这里统一收紧
    try:
        if (os.stat(path).st_mode & 0o077) != 0:
            os.chmod(path, 0o700)
    except Exception:
        pass
    return path


_CACHE_NAME_OK = re.compile(r"[^A-Za-z0-9._-]+")


def _cache_path(name, create=True):
    d = cache_dir(create=create)
    if not d or not name:
        return ""
    return os.path.join(d, _CACHE_NAME_OK.sub("_", os.path.basename(name)))


def read_cache(name):
    """返回 (文本, 时间戳)；没有缓存返回 ("", 0)。只读，不创建缓存目录。"""
    p = _cache_path(name, create=False)
    if not p:
        return "", 0.0
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
        return txt, os.path.getmtime(p)
    except Exception:
        return "", 0.0


def write_cache(name, text):
    """写缓存（原子替换 + 0600）。失败就算了，不能因为缓存影响主流程。"""
    p = _cache_path(name, create=True)
    if not p or not text:
        return False
    tmp = p + ".tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, p)
        return True
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        return False


def has_smart_cache():
    """缓存里有没有任何一块盘的 SMART 快照（只读，不创建缓存目录）。"""
    d = cache_dir(create=False)
    if not d:
        return False
    try:
        return any(n.startswith("smart-") for n in os.listdir(d))
    except Exception:
        return False


def clear_cache():
    d = cache_dir(create=False)
    if not d:
        return
    try:
        names = os.listdir(d)
    except Exception:
        return
    for n in names:
        if n.startswith(("dmi-", "smart-")):
            try:
                os.unlink(os.path.join(d, n))
            except Exception:
                pass


# ============================================================
#  提权探测
# ============================================================
def sudo_n_ok(force=False):
    """sudo -n 能不能免密通过。结果缓存 20 秒，避免每块盘都试一遍。"""
    if U.is_root():
        return True
    now = time.time()
    if not force and _SUDO_N["ts"] and now - _SUDO_N["ts"] < _SUDO_N_TTL:
        return _SUDO_N["ok"]
    ok = False
    if shutil.which("sudo"):
        rc, _, _ = _exec(["sudo", "-n", "true"], timeout=4)
        ok = rc == 0
    _SUDO_N.update(ts=now, ok=ok)
    return ok


_NNP = {}


def _no_new_privs():
    """内核有没有把提权这条路堵死（systemd 沙箱 / 容器常给 NoNewPrivs=1）。

    置位后 setuid 位完全不起作用：sudo、pkexec 都是「文件在、跑不动」。
    结果不会变，缓存一次就够。
    """
    if "v" in _NNP:
        return _NNP["v"]
    val = False
    try:
        with open("/proc/self/status", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("NoNewPrivs:"):
                    val = line.split(":", 1)[1].strip() == "1"
                    break
    except OSError:
        pass
    _NNP["v"] = val
    return val


def _has_cap_setuid(path):
    """sudo 不一定用 setuid 位，也可能是挂 cap_setuid 文件能力（部分加固发行版）。"""
    try:
        raw = os.getxattr(path, "security.capability")
    except (OSError, AttributeError):
        return False
    if len(raw) < 8:
        return False
    # struct vfs_cap_data: magic_etc(u32) + permitted[0](u32) + inheritable[0](u32)...
    permitted = raw[4] | (raw[5] << 8) | (raw[6] << 16) | (raw[7] << 24)
    return bool(permitted & (1 << 7))          # CAP_SETUID = 7


def sudo_ok():
    """sudo 能不能真的提权。

    文件在 ≠ 能用，跟 pkexec 一个道理：容器里常见的两种情况是
      · NoNewPrivs=1 —— setuid 一律不生效；
      · sudo 不是 setuid root（镜像里被 chmod / chown 掉）。
    这两种下输多少遍密码都只会换来一句 sudo 自己的报错，所以先判掉，
    别在界面上问一个永远用不上的密码。
    """
    if U.is_root():
        return True
    if _no_new_privs():
        return False
    p = shutil.which("sudo")
    if not p:
        return False
    try:
        st = os.stat(p)
    except OSError:
        return False
    if (st.st_mode & stat.S_ISUID) and st.st_uid == 0:
        return True
    return _has_cap_setuid(p)


def pkexec_ok():
    """有没有「能用」的 pkexec。

    真正能不能弹框还取决于当前会话有没有 polkit 代理；但容器 / WSL 里最常见
    的坑是 pkexec 文件在、却没有 setuid root 位 —— 执行只会得到
    「pkexec must be setuid root」，那跟没有一样，不能让上层把它当成一条出路。
    """
    if U.is_root():
        return True
    if _no_new_privs():
        return False
    p = shutil.which("pkexec")
    if not p:
        return False
    try:
        st = os.stat(p)
    except OSError:
        return False
    return bool(st.st_mode & stat.S_ISUID) and st.st_uid == 0


def can_authorize():
    return U.is_root() or sudo_n_ok() or pkexec_ok()


def why_no_elevation():
    """一条也提不了权时，给用户一句能看懂的原因。"""
    if _no_new_privs():
        return "这台机器禁了提权（NoNewPrivs=1，容器 / 沙箱里常见）"
    if shutil.which("sudo") and not sudo_ok():
        return "sudo 提不了权（不是 setuid root）"
    if shutil.which("pkexec") and not pkexec_ok():
        return "pkexec 弹不出授权框（没有 setuid root 位）"
    return "没有可用的 sudo / pkexec"


def elevate_hint():
    """提不了权时下一步怎么办 —— 别在禁提权的机器上还劝人「用 sudo 重开」。"""
    if _no_new_privs():
        return "这条限制来自内核 / 容器，得在宿主机上装，或用 root 身份直接启动"
    return "用 sudo hwbox 重新启动再试"


def elevation(password=None):
    """「装包 / 跑要 root 的工具」用的提权前缀，返回 (argv 前缀, 是否喂密码, 方式)。

    顺序：已经是 root → sudo -n（NOPASSWD）→ 用户给的密码走 sudo -S → pkexec。
    拿不到任何方式返回 (None, False, "")。
    """
    if U.is_root():
        return [], False, "root"
    if sudo_ok():
        # 每次真正要提权时都重新探一次：缓存里的「能免密」可能在 sudo 凭证过期后变假，
        # 那样任务会直接以「sudo: a password is required」失败，而不是弹一次密码框
        if sudo_n_ok(force=True):
            return ["sudo", "-n"], False, "sudo -n"
        if password:
            return ["sudo", "-S", "-p", ""], True, "sudo 密码"
    if pkexec_ok():
        return ["pkexec"], False, "pkexec"
    return None, False, ""


def password_needed(force=False):
    """普通用户、没配 NOPASSWD、sudo 真的能用 —— 这种机器才值得在界面里问一次密码。"""
    if U.is_root() or sudo_n_ok(force=force):
        return False
    return sudo_ok()


def status():
    return {
        "root": U.is_root(),
        "sudo_n": sudo_n_ok(),
        "sudo": sudo_ok(),
        "pkexec": pkexec_ok(),
        "no_new_privs": _no_new_privs(),
        "can_authorize": can_authorize(),
        "why_not": "" if can_authorize() else why_no_elevation(),
        "cache_dir": cache_dir(create=False) or cache_path(),
    }


def _exec(argv, timeout=10, input_text=None):
    """跑命令，返回 (rc, stdout, stderr)。不抛异常、不读终端。"""
    env = dict(os.environ)
    env.setdefault("LC_ALL", "C.UTF-8")
    env["LANG"] = env.get("LANG") or "C.UTF-8"
    try:
        kw = {"stdin": subprocess.DEVNULL} if input_text is None else {"input": input_text}
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, text=True, errors="replace",
                           env=env, **kw)
        return p.returncode, p.stdout or "", p.stderr or ""
    except FileNotFoundError:
        return 127, "", "找不到命令：%s" % argv[0]
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时（%d 秒）" % timeout
    except Exception as e:                       # noqa: BLE001
        return 1, "", str(e)


def _err_hint(err):
    """把 sudo / pkexec 的失败翻成人话。"""
    low = (err or "").lower()
    if "incorrect password" in low or "sorry, try again" in low or "密码" in err:
        return "sudo 密码不正确"
    if "no authentication agent" in low:
        return "当前会话没有图形授权代理（SSH 常见），请改用密码方式"
    if "not in the sudoers" in low or "不在 sudoers" in err:
        return "当前用户不在 sudoers 里，无权提权"
    if "permission denied" in low or "operation not permitted" in low:
        return "权限不足"
    if "not installed" in low or "command not found" in low:
        return "系统里没有这个命令"
    first = ""
    for line in (err or "").splitlines():
        line = line.strip()
        if line and "password for" not in line.lower():
            first = line
            break
    return first or "提权失败"


# ============================================================
#  读数据：直读 → 免密 sudo → 缓存
# ============================================================
def probe(argv, timeout=10, cache="", accept=None, sudo=True):
    """尽力拿到命令输出。

    返回 {"text", "source", "ts", "need_auth", "error"}：
      source = "live"（直接跑通）/ "sudo"（sudo -n 跑通）/
               "cache"（上次授权留下的）/ ""（拿不到）
    """
    accept = accept or (lambda rc, out: rc == 0 and bool((out or "").strip()))
    out = {"text": "", "source": "", "ts": 0.0, "need_auth": False, "error": ""}

    # 1. 直接跑
    rc, so, se = _exec(argv, timeout=timeout)
    if accept(rc, so):
        out.update(text=so, source="live")
        if cache and not U.is_root():
            write_cache(cache, so)
        return out

    # 2. sudo -n（绝不弹密码；没配 NOPASSWD 就几毫秒返回）
    if sudo and sudo_n_ok():
        rc2, so2, se2 = _exec(["sudo", "-n"] + list(argv), timeout=timeout + 6)
        if accept(rc2, so2):
            out.update(text=so2, source="sudo")
            if cache:
                write_cache(cache, so2)
            return out
        se = se2 or se

    # 3. 本地缓存
    if cache:
        txt, ts = read_cache(cache)
        if txt and accept(0, txt):
            out.update(text=txt, source="cache", ts=ts)
            return out

    out["need_auth"] = True
    out["error"] = _err_hint(se)
    return out


# ============================================================
#  授权：把结果抓下来写进缓存
# ============================================================
def _prefix(password=None, use_pkexec=False):
    """返回 (前缀 argv, 方式名, 需要喂密码)。拿不到提权手段返回 (None, "", False)。"""
    if U.is_root():
        return [], "root", False
    if password is not None:
        if not shutil.which("sudo"):
            return None, "", False
        return ["sudo", "-S", "-p", "", "--"], "sudo", True
    if use_pkexec and pkexec_ok():
        return ["pkexec"], "pkexec", False
    return None, "", False


def _authorize(argv, password=None, use_pkexec=False, timeout=15, accept=None):
    """执行一条特权命令，成功则返回 (stdout, 方式名)；失败抛 RuntimeError。

    accept 用来判断「输出可用」：smartctl 在硬盘有告警时会用非 0 退出码带上
    完整数据，只看 rc 会把这种情况误判成提权失败。
    """
    pre, how, feed = _prefix(password, use_pkexec)
    if pre is None:
        raise RuntimeError("没有可用的提权方式：装 sudo 或 pkexec，或改用 sudo hwbox 启动")
    stdin = (str(password).strip() + "\n") if feed else None
    rc, out, err = _exec(pre + list(argv), timeout=timeout, input_text=stdin)
    if accept is not None:
        if not accept(rc, out):
            raise RuntimeError(_err_hint(err))
    elif rc != 0:
        raise RuntimeError(_err_hint(err))
    if how != "pkexec":
        # sudo 认证成功后续 sudo -n 在时间戳有效期内也能用；pkexec 不能当成 sudo 免密
        _SUDO_N.update(ts=time.time(), ok=True)
    return out, how


def authorize_memory(password=None, use_pkexec=False):
    """读一次 DMI 内存表并写缓存。返回 {"ok", "method", "slots", "error"}。"""
    try:
        out, how = _authorize(["dmidecode", "-t", "memory"], password, use_pkexec, 15,
                              accept=lambda rc, o: "Memory Device" in (o or ""))
    except RuntimeError as e:
        return {"ok": False, "method": "", "slots": 0, "error": str(e)}
    if "Memory Device" not in out:
        return {"ok": False, "method": how, "slots": 0,
                "error": "dmidecode 没有返回内存设备（这台机器可能不支持 DMI）"}
    write_cache("dmi-memory.txt", out)
    from . import collect as COL      # 延迟导入，避免循环依赖
    return {"ok": True, "method": how, "slots": len(COL._parse_dmi_memory(out)),
            "error": ""}


def _smart_json_usable(rc, out=""):
    """smartctl 设备打不开时也会输出合法 JSON，靠 exit_status 的低两位判断。"""
    import json as _json
    try:
        j = _json.loads(out)
    except Exception:
        return False
    st = (j.get("smartctl") or {}).get("exit_status")
    if st is None:
        return True
    try:
        return (int(st) & 3) == 0
    except (TypeError, ValueError):
        return True


def authorize_smart(nodes, password=None, use_pkexec=False):
    """逐块盘读一次 SMART 并写缓存。返回 {"ok", "method", "done", "failed", "error"}。"""
    done, failed, how = [], [], ""
    last_err = ""
    for node in nodes:
        dev = "/dev/%s" % node
        try:
            out, how = _authorize(["smartctl", "-a", "-j", dev], password,
                                  use_pkexec, 20, accept=_smart_json_usable)
        except RuntimeError as e:
            last_err = str(e)
            failed.append({"node": node, "error": str(e)})
            # 密码错 / 没提权手段：后面的盘不用再试了
            if any(k in str(e) for k in ("密码", "sudoers", "提权方式", "授权代理")):
                break
            continue
        if _smart_json_usable(0, out):
            write_cache("smart-%s.json" % node, out)
            done.append(node)
        else:
            failed.append({"node": node, "error": "设备打不开或不支持 SMART"})
    ok = bool(done)
    return {
        "ok": ok,
        "method": how,
        "done": done,
        "failed": failed,
        "error": "" if ok else (last_err or "一块盘也没读到（设备可能不支持 SMART）"),
    }
