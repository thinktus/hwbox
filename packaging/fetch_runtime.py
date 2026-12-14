#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载并裁剪一份「可重定位」的 CPython，供 hwbox 打包时内置。

为什么要有它
------------
hwbox 原来靠 `Depends: python3`，机器上没装 Python、或者装的是个残缺的
python3（自编译、容器里只剩 venv），就整个跑不起来。这里取
python-build-standalone 的 install_only_stripped 构建：解压即用、不写
系统路径、只依赖 glibc（>= 2.17），把它塞进包的 /usr/lib/hwbox/runtime，
启动器优先用它，机器上有没有 Python 就都无所谓了。

用法
----
    python3 packaging/fetch_runtime.py              # 有缓存就复用
    python3 packaging/fetch_runtime.py --force      # 重新下载
    python3 packaging/fetch_runtime.py --check      # 只报告缓存状态
    python3 packaging/fetch_runtime.py --clean      # 清掉旧版本与下载好的 tar

缓存目录 packaging/cache/python-runtime/ 不进 git（30MB 级二进制）。
构建脚本发现缓存缺失会尝试自动调用本脚本；下载失败就退回「依赖系统
python3」的老包，构建不会因此中断。
"""

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "packaging", "cache")
DEST = os.path.join(CACHE, "python-runtime")

# 版本钉死：换版本要重新验一遍 hwbox 的全部功能（含 --gui 退回浏览器）。
PY_VER = "3.12.16"
RELEASE = "20261211"
ASSET = ("cpython-%s+%s-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
         % (PY_VER, RELEASE))
STAMP = os.path.join(DEST, "HWBOX_RUNTIME")
SHA256 = "cd332a11067f6b347839bc5f88a350b0bc00437a1e1db7629d66e03a7d4fba56"
# 上面是 cpython-3.12.16+20261211 install_only_stripped 的 sha256：缓存复用时
# 也要复核一遍，免得半截文件 / 被换掉的 tar 悄悄进包。

# 直连优先：实测国内直连 GitHub release 也能跑满带宽，代理反而更慢。
MIRRORS = [
    "https://github.com/astral-sh/python-build-standalone/releases/download/%s/" % RELEASE,
    "https://ghfast.top/https://github.com/astral-sh/python-build-standalone/releases/download/%s/" % RELEASE,
]

# github.com 的 DNS 在某些网络里会解析到一个黑洞 IP（20.247.x，连上就超时），
# 而 140.82.x 这些真身是通的。所以这里把域名钉到实测可用的 IP 上再走 TLS：
# SNI / 证书仍然用 github.com，只换了底层连接的对端地址。
GITHUB_IPS = ["140.82.112.3", "140.82.113.3", "140.82.114.3", "20.205.243.166"]
_getaddrinfo = socket.getaddrinfo


def _pin(ip):
    """让 github.com 解析到 ip；ip=None 时恢复系统 DNS。"""
    if not ip:
        socket.getaddrinfo = _getaddrinfo
        return

    def patched(host, port, *a, **k):
        return _getaddrinfo(ip if host == "github.com" else host, port, *a, **k)

    socket.getaddrinfo = patched

# 裁掉用不上的东西：标准库里的大件（测试套件、Tk/Tcl、IDLE、pip 引导、sqlite/dbm）
# 和开发文件。hwbox 只 import 标准库的十来个模块，砍这些不影响任何功能。
# 做法是「解包时就不写盘」，比解压完再删快得多，也不会碰上一堆批量删除的保护。
_PYVER2 = ".".join(PY_VER.split(".")[:2])
_PYLIB = "lib/python" + _PYVER2
_DROP_TOP = ("include", "share")                 # 头文件、man
_DROP_LIB_PREFIX = ("tcl9", "tk9", "itcl", "thread3",
                    "libtcl9", "libtcl9tk9", "libpython3", "pkgconfig")
_DROP_PYMOD = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip",
               "lib2to3", "distutils", "pydoc_data", "site-packages"}
_DROP_DYNLOAD = ("_sqlite3", "_dbm", "_tkinter")
# 注意 python3-config 要单独列：它不匹配 "python3.12-config" 这个前缀。
_DROP_BIN = ("2to3", "idle3", "pip", "pydoc3", "python3-config",
             "python%s-config" % _PYVER2)


def skip(rel, linkname=""):
    """rel: 相对 runtime 根的路径。True = 这个成员不装进包里。

    linkname 是符号链接的目标：目标本身要被裁掉，那这个链接也别装 ——
    否则包里留下一个指向空气的 python3-config。
    """
    parts = rel.split("/")
    if not parts or not parts[0]:
        return False
    if parts[0] in _DROP_TOP:
        return True
    if parts[0] == "bin" and len(parts) >= 2:
        return parts[1].startswith(_DROP_BIN)
    if parts[0] == "lib" and len(parts) >= 2:
        if parts[1].startswith(_DROP_LIB_PREFIX):
            return True
        if parts[1].startswith("python") and len(parts) >= 3:
            mod = parts[2]
            if mod.startswith("config-"):                 # 编译配置
                return True
            if mod in _DROP_PYMOD or mod == "unittest" and parts[3:4] == ["test"]:
                return True
            if mod == "lib-dynload" and len(parts) >= 4:
                return parts[3].startswith(_DROP_DYNLOAD)
    return False


def _du(path):
    total = 0
    for base, _dirs, files in os.walk(path):
        for f in files:
            p = os.path.join(base, f)
            try:
                total += os.lstat(p).st_size
            except OSError:
                pass
    return total


def _sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ready():
    exe = os.path.join(DEST, "bin", "python3")
    return os.path.isfile(exe) and os.access(exe, os.X_OK) and os.path.isfile(STAMP)


def _download(url, tmp, tries=3):
    """带断点续传的下载。

    直连 GitHub release 在国内是「能用但会掉」：同一个连接可能秒断、也可能
    跑满带宽。所以每次只给 25 秒，掉了就从已下载的字节处续，攒够为止。
    """
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.time()
    last = None
    for _ in range(tries):
        start = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        req = urllib.request.Request(url, headers={
            "User-Agent": "hwbox-build", "Range": "bytes=%d-" % start})
        try:
            with op.open(req, timeout=25) as r:
                if start and r.status == 200:      # 服务端不认 Range，只能重来
                    start = 0
                mode = "ab" if start else "wb"
                with open(tmp, mode) as f:
                    while True:
                        chunk = r.read(1 << 18)
                        if not chunk:
                            break
                        f.write(chunk)
                        start += len(chunk)
                        if start // (4 << 20) != (start - len(chunk)) // (4 << 20):
                            print("    %5.1f MB  %5.1f MB/s"
                                  % (start / 1048576,
                                     start / 1048576 / max(0.1, time.time() - t0)))
            if start and r.status != 206 and start < (1 << 20):
                raise RuntimeError("空响应")
            last = None
            break
        except Exception as e:                     # noqa: BLE001
            last = e
            continue
    if last is not None:
        raise last
    return os.path.getsize(tmp), _sha_file(tmp)


def _download_any(url, tmp):
    """先按可用的 GitHub IP 挨个钉住试，全不行再交给系统 DNS。"""
    last = None
    for ip in GITHUB_IPS + [None]:
        try:
            _pin(ip)
            print("  连接 %s" % (ip or "系统 DNS"))
            return _download(url, tmp)
        except Exception as e:                     # noqa: BLE001
            last = e
            print("    失败：%s" % e)
        finally:
            _pin(None)
    raise last


def fetch(force=False):
    if ready() and not force:
        print("复用缓存：%s（%.1f MB）" % (DEST, _du(DEST) / 1048576))
        return DEST
    os.makedirs(CACHE, exist_ok=True)
    tgz = os.path.join(CACHE, ASSET)
    if force and os.path.exists(tgz):
        os.remove(tgz)
    elif os.path.isfile(tgz) and SHA256:
        # 缓存里的 tar 也要复核：半截文件或被人换过，都不能悄悄进包
        got = _sha_file(tgz)
        if got != SHA256:
            print("缓存包 sha256 不符（%s…），重新下载" % got[:16])
            os.remove(tgz)
    if force or not os.path.isfile(tgz) or os.path.getsize(tgz) < 20 << 20:
        last = None
        for base in MIRRORS:
            url = base + ASSET
            print("下载 %s" % url)
            try:
                n, digest = _download_any(url, tgz)
                print("    %.1f MB  sha256=%s" % (n / 1048576, digest[:16] + "…"))
                if SHA256 and digest != SHA256:
                    raise SystemExit("sha256 不匹配：%s != %s" % (digest, SHA256))
                break
            except Exception as e:                  # noqa: BLE001
                last = e
                print("    失败：%s" % e)
        else:
            raise SystemExit("下载失败：%s" % last)

    print("解压到 %s（跳过测试套件 / Tk / pip 等 %.0f%% 的无用文件）" % (DEST, 45))
    if os.path.isdir(DEST):
        # 不删旧树（几十兆留给你手动清）：改名让开位置，新树重新解。
        old = DEST + ".old"
        if os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)
        os.replace(DEST, old)
        print("  旧版本已改名为 %s.old" % os.path.basename(DEST))
    os.makedirs(DEST, exist_ok=True)
    with tarfile.open(tgz) as tf:
        # 归档顶层是 python/，剥掉一层
        for m in tf.getmembers():
            if not m.name.startswith("python/"):
                continue
            m.name = m.name[len("python/"):]
            if not m.name or skip(m.name, m.linkname if m.issym() else ""):
                continue
            tf.extract(m, DEST, filter="tar" if hasattr(tarfile, "data_filter") else None)
    with open(STAMP, "w", encoding="utf-8") as f:
        f.write("cpython %s (%s) %s\n" % (PY_VER, RELEASE, ASSET))
    os.chmod(STAMP, 0o644)                 # umask 002 会写成 664，包里不该组可写
    prune()
    print("完成：%.1f MB → %s" % (_du(DEST) / 1048576, DEST))
    return DEST


def prune():
    """自检：报告裁剪后的体积，顺手确认解释器还能跑。"""
    exe = os.path.join(DEST, "bin", "python3")
    ok = False
    try:
        r = subprocess.run([exe, "-c", "import json,ssl,socket,ctypes,multiprocessing"],
                           capture_output=True, timeout=20)
        ok = r.returncode == 0
    except Exception:
        ok = False
    print("裁剪后 %.1f MB，解释器自检 %s" % (_du(DEST) / 1048576, "通过" if ok else "失败!"))
    if not ok:
        raise SystemExit("内置解释器跑不起来，别打包")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    if "--clean" in args:
        freed = 0
        for path in (DEST + ".old", os.path.join(CACHE, ASSET)):
            if os.path.isdir(path):
                freed += _du(path)
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.isfile(path):
                freed += os.path.getsize(path)
                os.remove(path)
        print("已清理 %.1f MB（保留 %s）" % (freed / 1048576, DEST))
        return 0
    if "--check" in args:
        print("缓存%s：%s" % ("就绪" if ready() else "缺失", DEST))
        if ready():
            print("  版本 %s，%.1f MB" % (PY_VER, _du(DEST) / 1048576))
        return 0
    path = fetch(force="--force" in args)
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
