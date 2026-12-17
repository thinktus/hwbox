#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 hwbox 打成 Debian 安装包（以及一个免安装的 tar.gz）。

本脚本只用标准库，在 Windows 上也能完整构造 deb：
  deb = ar 归档，内含 debian-binary、control.tar.xz、data.tar.xz

用法：
    python packaging/build_deb.py            # 打包
    python packaging/build_deb.py --verify   # 打包并校验结构
"""

import hashlib
import io
import lzma
import os
import re
import sys
import tarfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _read_version():
    """版本号只维护在 hwbox/__init__.py 一处，打包脚本也从那里读。"""
    path = os.path.join(ROOT, "hwbox", "__init__.py")
    with open(path, encoding="utf-8") as f:
        m = re.search(r'^VERSION\s*=\s*["\']([^"\']+)', f.read(), re.M)
    if not m:
        raise SystemExit("读不到 hwbox/__init__.py 里的 VERSION")
    return m.group(1)


PKG = "hwbox"
VERSION = _read_version()
# 随包内置 cpuburn / gpustress 二进制（x86-64 ELF），不能再标 all：
# 否则 ARM 机器也会收到跑不起来的 x86 二进制。
ARCH = "amd64"
MAINTAINER = "hwbox <hwbox@localhost>"
SECTION = "utils"
DESCRIPTION = "Linux 硬件检测工具箱（终端界面 + 图形界面，自带 Python）"
LONG_DESC = """hwbox 把服务器上零散的硬件信息、健康状态和性能数据集中到一处：
CPU 型号与拓扑、内存条明细、磁盘 SMART、分区与容量、传感器读数、
网络接口、整机跑分，并能一键导出文本报告。
采集全部走 /proc、/sys 与系统自带命令，不依赖第三方 Python 包。
包内自带一份可重定位的 CPython（/usr/lib/hwbox/runtime），装到没有
Python 的机器上也能直接运行；系统里另装了带 GTK 的 python3 时，图形
界面会优先用它开原生窗口，没有就退回浏览器窗口。"""

DIST = os.path.join(ROOT, "dist")

# 内置解释器：由 packaging/fetch_runtime.py 下载裁剪到 packaging/cache/python-runtime。
# 有它就「不依赖系统 python3」，没有就退回老做法（Depends: python3）。
RUNTIME_SRC = os.path.join(ROOT, "packaging", "cache", "python-runtime")
RUNTIME_DST = "usr/lib/hwbox/runtime"

# 需要打进包里的文件（源路径 → 安装路径）
LAYOUT = {
    "hwbox.py": "usr/lib/hwbox/hwbox.py",
    "hwbox/__init__.py": "usr/lib/hwbox/hwbox/__init__.py",
    "hwbox/accept.py": "usr/lib/hwbox/hwbox/accept.py",
    "hwbox/alerts.py": "usr/lib/hwbox/hwbox/alerts.py",
    "hwbox/app.py": "usr/lib/hwbox/hwbox/app.py",
    "hwbox/bench.py": "usr/lib/hwbox/hwbox/bench.py",
    "hwbox/collect.py": "usr/lib/hwbox/hwbox/collect.py",
    "hwbox/dcgm.py": "usr/lib/hwbox/hwbox/dcgm.py",
    "hwbox/nvml.py": "usr/lib/hwbox/hwbox/nvml.py",
    "hwbox/demo.py": "usr/lib/hwbox/hwbox/demo.py",
    "hwbox/gpustress.py": "usr/lib/hwbox/hwbox/gpustress.py",
    "hwbox/disk.py": "usr/lib/hwbox/hwbox/disk.py",
    "hwbox/health.py": "usr/lib/hwbox/hwbox/health.py",
    "hwbox/modelbench.py": "usr/lib/hwbox/hwbox/modelbench.py",
    "hwbox/netbench.py": "usr/lib/hwbox/hwbox/netbench.py",
    "hwbox/pages.py": "usr/lib/hwbox/hwbox/pages.py",
    "hwbox/pcie.py": "usr/lib/hwbox/hwbox/pcie.py",
    "hwbox/priv.py": "usr/lib/hwbox/hwbox/priv.py",
    "hwbox/report.py": "usr/lib/hwbox/hwbox/report.py",
    "hwbox/report_html.py": "usr/lib/hwbox/hwbox/report_html.py",
    "hwbox/desktop.py": "usr/lib/hwbox/hwbox/desktop.py",
    "hwbox/server.py": "usr/lib/hwbox/hwbox/server.py",
    "hwbox/state.py": "usr/lib/hwbox/hwbox/state.py",
    "hwbox/tools.py": "usr/lib/hwbox/hwbox/tools.py",
    "hwbox/toolsmap.py": "usr/lib/hwbox/hwbox/toolsmap.py",
    "hwbox/ui.py": "usr/lib/hwbox/hwbox/ui.py",
    "hwbox/util.py": "usr/lib/hwbox/hwbox/util.py",
    # 随包内置的烤机二进制 + 内嵌 Linux 版 gpustress：离线也能烤，不再联网编译
    "hwbox/bin/cpuburn": "usr/lib/hwbox/hwbox/bin/cpuburn",
    "hwbox/bin/gpustress": "usr/lib/hwbox/hwbox/bin/gpustress",
    "hwbox/web/index.html": "usr/lib/hwbox/hwbox/web/index.html",
    "hwbox/web/style.css": "usr/lib/hwbox/hwbox/web/style.css",
    "hwbox/web/app.js": "usr/lib/hwbox/hwbox/web/app.js",
    "hwbox/web/logo.svg": "usr/lib/hwbox/hwbox/web/logo.svg",
    "packaging/hwbox.svg": "usr/share/icons/hicolor/scalable/apps/hwbox.svg",
    "packaging/hwbox.png": "usr/share/pixmaps/hwbox.png",
}

# 生成的两个启动器
# 优先级：/usr/lib/hwbox/runtime/bin/python3（随包自带）→ 系统 python3。
# 图形窗口要 GTK+WebKit（python3-gi），那是按系统解释器的 ABI 编的包，自带
# 解释器里不可能有；所以 --gui 时先找带 gi 的系统 python3，找不到就用自带
# 解释器跑，desktop.py 会自己退回 Chromium --app 窗口或浏览器标签页。
LAUNCHER_TUI = """#!/bin/sh
# hwbox 终端界面（也带 --gui）
# LIB 从启动器自身位置推出来（/usr/bin/hwbox → /usr/lib/hwbox），
# 这样把解开的包整体挪到别处也能跑。
SELF=$(readlink -f "$0" 2>/dev/null) || SELF=$0
LIB=$(dirname "$(dirname "$SELF")")/lib/hwbox
[ -f "$LIB/hwbox.py" ] || LIB=/usr/lib/hwbox
RT="$LIB/runtime/bin/python3"

if [ "$1" = "--gui" ]; then
    for p in python3 /usr/bin/python3 /usr/local/bin/python3; do
        if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import gi' >/dev/null 2>&1; then
            exec "$p" "$LIB/hwbox.py" "$@"
        fi
    done
fi

# 自带解释器：机器上没装 Python 也能跑
if [ -x "$RT" ]; then
    # -E：不吃外面的 PYTHONPATH / PYTHONHOME，免得系统环境把自带解释器带歪
    exec "$RT" -E "$LIB/hwbox.py" "$@"
fi
exec python3 "$LIB/hwbox.py" "$@"
"""

LAUNCHER_GUI = """#!/bin/sh
# hwbox 图形界面：起本地服务并开一个独立窗口
# GTK + WebKit 窗口需要系统 python3-gi；PATH 里的 python3 可能是某个自带
# 解释器（开发环境捆绑的 Python），没装 gi。挑一个能 import gi 的来跑，
# 否则用自带解释器 + Chromium --app 窗口（root 下尤其明显）。
SELF=$(readlink -f "$0" 2>/dev/null) || SELF=$0
LIB=$(dirname "$(dirname "$SELF")")/lib/hwbox
[ -f "$LIB/hwbox.py" ] || LIB=/usr/lib/hwbox
RT="$LIB/runtime/bin/python3"

for p in python3 /usr/bin/python3 /usr/local/bin/python3; do
    if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import gi' >/dev/null 2>&1; then
        exec "$p" "$LIB/hwbox.py" --gui "$@"
    fi
done

if [ -x "$RT" ]; then
    exec "$RT" -E "$LIB/hwbox.py" --gui "$@"
fi
exec python3 "$LIB/hwbox.py" --gui "$@"
"""

DESKTOP_TUI = """[Desktop Entry]
Type=Application
Name=hwbox
Name[zh_CN]=hwbox 终端版
GenericName=Hardware Inspector
Comment=Linux hardware inspection in the terminal
Comment[zh_CN]=在终端里查看整机硬件、健康状态与跑分
Exec=hwbox
Icon=hwbox
Terminal=true
Categories=System;Monitor;
Keywords=hardware;smart;disk;sensor;benchmark;
"""

DESKTOP_GUI = """[Desktop Entry]
Type=Application
Name=hwbox GUI
Name[zh_CN]=hwbox 图形版
GenericName=Hardware Inspector
Comment=Linux hardware inspector with a graphical window
Comment[zh_CN]=图形化的整机硬件检测与跑分
Exec=hwbox --gui
Icon=hwbox
Terminal=false
Categories=System;Monitor;
Keywords=hardware;smart;disk;sensor;benchmark;
"""

CONTROL = """Package: {pkg}
Version: {ver}
Architecture: {arch}
Maintainer: {maint}
Installed-Size: {size}
Section: {section}
Priority: optional
Depends: {depends}
Recommends: smartmontools, pciutils, dmidecode, iproute2, procps, util-linux
Suggests: lm-sensors, x11-xserver-utils, python3-gi, gir1.2-webkit2-4.1
Homepage: https://example.invalid/hwbox
Description: {desc}
{long}
"""

POSTINST = """#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    # 刷新桌面数据库与图标缓存，让菜单里立刻出现 hwbox
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database -q /usr/share/applications || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
    fi
fi
exit 0
"""

POSTRM = """#!/bin/sh
set -e
if [ "$1" = "remove" ] || [ "$1" = "purge" ]; then
    # 运行过程中 Python 会在包里生成 __pycache__，dpkg 清单里没有它们
    rm -rf /usr/lib/hwbox/hwbox/__pycache__ 2>/dev/null || true
    rmdir /usr/lib/hwbox/hwbox 2>/dev/null || true
    rmdir /usr/lib/hwbox 2>/dev/null || true
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database -q /usr/share/applications || true
    fi
fi
exit 0
"""


# ============================================================
#  ar / tar 构造
# ============================================================
def _tarinfo(name, mode, size=0, mtime=None, typ=tarfile.REGTYPE):
    ti = tarfile.TarInfo(name)
    ti.type = typ
    ti.mode = mode
    ti.size = size
    ti.mtime = int(mtime or time.time())
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    return ti


def _dirs_of(path):
    """收集某文件路径上所有需要显式创建的目录（含 ./ 前缀）。"""
    parts = path.split("/")
    out = []
    for i in range(1, len(parts)):
        out.append("./" + "/".join(parts[:i]))
    return out


def _is_link(data):
    """符号链接条目用 ("->", 目标) 表示；其余是 str/bytes 内容。"""
    return isinstance(data, tuple) and len(data) == 2 and data[0] == "->"


def build_data_tar(entries):
    """entries: [(安装路径, 内容bytes | ("->", 链接目标), 权限)] → 未压缩 tar bytes"""
    buf = io.BytesIO()
    dirs = set()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for path, data, mode in sorted(entries, key=lambda x: x[0]):
            for d in _dirs_of(path):
                if d not in dirs:
                    dirs.add(d)
                    tf.addfile(_tarinfo(d, 0o755, typ=tarfile.DIRTYPE))
            if _is_link(data):
                ti = _tarinfo("./" + path, mode, typ=tarfile.SYMTYPE)
                ti.linkname = data[1]
                tf.addfile(ti)
                continue
            raw = data if isinstance(data, bytes) else data.encode("utf-8")
            ti = _tarinfo("./" + path, mode, len(raw))
            tf.addfile(ti, io.BytesIO(raw))
    return buf.getvalue()


def build_control_tar(files):
    """files: [(名字, 内容, 权限)] → 未压缩 tar bytes（条目名为 ./xxx）"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        tf.addfile(_tarinfo("./", 0o755, typ=tarfile.DIRTYPE))
        for name, data, mode in files:
            raw = data.encode("utf-8") if isinstance(data, str) else data
            tf.addfile(_tarinfo("./" + name, mode, len(raw)), io.BytesIO(raw))
    return buf.getvalue()


def _ar_header(name, size):
    # 标准 ar 头 60 字节：名称 16、mtime 12、uid 6、gid 6、mode 8、size 10、魔数 2
    h = "{:<16}{:<12}{:<6}{:<6}{:<8}{:<10}`\n".format(
        name, int(time.time()), 0, 0, "100644", size)
    return h.encode("ascii")


def build_ar(members):
    """members: [(名字, bytes)] → deb 文件 bytes"""
    out = io.BytesIO()
    out.write(b"!<arch>\n")
    for name, data in members:
        if len(data) % 2:
            data = data + b"\n"          # ar 要求 2 字节对齐
        out.write(_ar_header(name, len(data)))
        out.write(data)
    return out.getvalue()


def read_ar(path):
    """解析 deb，返回 [(名字, data)]，供校验用。"""
    with open(path, "rb") as f:
        blob = f.read()
    assert blob[:8] == b"!<arch>\n", "不是 ar 归档"
    pos, out = 8, []
    while pos + 60 <= len(blob):
        hdr = blob[pos:pos + 60]
        name = hdr[0:16].decode("ascii").strip().rstrip("/")
        size = int(hdr[48:58].decode("ascii").strip())
        data = blob[pos + 60:pos + 60 + size]
        out.append((name, data))
        pos += 60 + size + (size % 2)
    return out


# ============================================================
#  打包
# ============================================================
def _walk_runtime():
    """内置解释器整棵树 → 条目。

    保留权限位；符号链接按链接存（bin/python3 → python3.12、libpython3.12.so →
    .so.1.0 这类，复制实体要多背 20MB），dpkg 解包时会原样重建。
    """
    out = []
    if not os.path.isdir(RUNTIME_SRC):
        return out
    for base, dirs, files in os.walk(RUNTIME_SRC):
        dirs.sort()
        for name in sorted(files) + sorted(dirs):
            full = os.path.join(base, name)
            rel = os.path.relpath(full, RUNTIME_SRC).replace(os.sep, "/")
            dst = RUNTIME_DST + "/" + rel
            if os.path.islink(full):
                out.append((dst, ("->", os.readlink(full)), 0o777))
                continue
            if not os.path.isfile(full):
                continue
            with open(full, "rb") as f:
                data = f.read()
            mode = os.lstat(full).st_mode & 0o777 or 0o644
            out.append((dst, data, mode))
    return out


def collect_entries():
    entries = []
    missing = []
    for src, dst in LAYOUT.items():
        full = os.path.join(ROOT, src)
        if not os.path.exists(full):
            missing.append(src)
            continue
        with open(full, "rb") as f:
            data = f.read()
        # 可执行文件保留 +x
        mode = 0o755 if src in ("hwbox/bin/cpuburn", "hwbox/bin/gpustress") else 0o644
        entries.append((dst, data, mode))
    if missing:
        raise SystemExit("缺少文件：\n  " + "\n  ".join(missing))

    entries.extend(_walk_runtime())

    entries.append(("usr/bin/hwbox", LAUNCHER_TUI, 0o755))
    entries.append(("usr/bin/hwbox-gui", LAUNCHER_GUI, 0o755))
    entries.append(("usr/share/applications/hwbox.desktop", DESKTOP_TUI, 0o644))
    entries.append(("usr/share/applications/hwbox-gui.desktop", DESKTOP_GUI, 0o644))
    return entries


def ensure_runtime():
    """缓存里没有内置解释器就试着拉一份；拉不到就让包退回依赖系统 python3。"""
    if os.path.isdir(os.path.join(RUNTIME_SRC, "bin")):
        return True
    print("内置解释器缓存缺失，尝试下载（约 30MB，只需一次）…")
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import fetch_runtime as FR                       # noqa: PLC0415
        FR.fetch()
    except BaseException as e:                           # noqa: BLE001
        print("  跳过内置解释器：%s" % e)
        print("  本次打出的包会退回「Depends: python3」")
        return False
    return os.path.isdir(os.path.join(RUNTIME_SRC, "bin"))


def build():
    os.makedirs(DIST, exist_ok=True)
    ensure_runtime()
    entries = collect_entries()
    has_rt = any(p.startswith(RUNTIME_DST + "/") for p, _d, _m in entries)
    print("内置解释器：%s" % ("有（不依赖系统 python3）" if has_rt else "无（退回依赖 python3）"))

    installed_size = sum(len(d) if isinstance(d, bytes) else
                         0 if _is_link(d) else len(d.encode())
                         for _, d, _ in entries)
    installed_kb = max(1, installed_size // 1024)

    # 自带解释器就不必再要求系统 python3；缺缓存时退回老依赖，包照样能打出来。
    depends = "libc6 (>= 2.17)" if has_rt else "python3 (>= 3.8)"
    ctrl = CONTROL.format(pkg=PKG, ver=VERSION, arch=ARCH, maint=MAINTAINER,
                          size=installed_kb, section=SECTION, depends=depends,
                          desc=DESCRIPTION,
                          long="\n".join(" " + l for l in LONG_DESC.splitlines()))
    lines = []
    for path, data, _mode in sorted(entries, key=lambda x: x[0]):
        if _is_link(data):                 # 符号链接没有内容可校验
            continue
        raw = data if isinstance(data, bytes) else data.encode("utf-8")
        lines.append("%s  %s" % (hashlib.md5(raw).hexdigest(), path))
    md5sums = "\n".join(lines) + "\n"

    control_files = [
        ("control", ctrl, 0o644),
        ("postinst", POSTINST, 0o755),
        ("postrm", POSTRM, 0o755),
        ("md5sums", md5sums, 0o644),
    ]

    data_xz = lzma.compress(build_data_tar(entries), preset=6)
    ctrl_xz = lzma.compress(build_control_tar(control_files), preset=6)

    deb = build_ar([("debian-binary", b"2.0\n"),
                    ("control.tar.xz", ctrl_xz),
                    ("data.tar.xz", data_xz)])

    deb_path = os.path.join(DIST, "%s_%s_%s.deb" % (PKG, VERSION, ARCH))
    with open(deb_path, "wb") as f:
        f.write(deb)

    # 免安装 tar.gz：解压后跑 ./install.sh 或直接 python3 hwbox.py
    tgz_path = os.path.join(DIST, "%s-%s.tar.gz" % (PKG, VERSION))
    with tarfile.open(tgz_path, "w:gz") as tf:
        for src in sorted(LAYOUT):
            if not src.startswith(("hwbox.py", "hwbox/")):
                continue
            full = os.path.join(ROOT, src)
            tf.add(full, arcname="hwbox-%s/%s" % (VERSION, src))
        # 图标与桌面项也带进 tar.gz，install.sh 才能给免安装版创建应用菜单入口
        for src in ("packaging/hwbox.svg", "packaging/hwbox.png"):
            full = os.path.join(ROOT, src)
            if os.path.isfile(full):
                tf.add(full, arcname="hwbox-%s/%s" % (VERSION, src))
        for name, content in (("hwbox.desktop", DESKTOP_TUI),
                              ("hwbox-gui.desktop", DESKTOP_GUI)):
            raw = content.encode("utf-8")
            ti = tarfile.TarInfo("hwbox-%s/packaging/%s" % (VERSION, name))
            ti.size, ti.mode, ti.mtime = len(raw), 0o644, int(time.time())
            tf.addfile(ti, io.BytesIO(raw))
        if has_rt:
            # runtime 整棵树递归加入（符号链接原样保留）
            tf.add(RUNTIME_SRC, arcname="hwbox-%s/runtime" % VERSION)
        install_sh = INSTALL_SH.replace("@VER@", VERSION)
        raw = install_sh.encode("utf-8")
        ti = tarfile.TarInfo("hwbox-%s/install.sh" % VERSION)
        ti.size, ti.mode, ti.mtime = len(raw), 0o755, int(time.time())
        tf.addfile(ti, io.BytesIO(raw))

    return deb_path, tgz_path, len(entries), installed_kb


INSTALL_SH = r"""#!/bin/sh
# hwbox @VER@ 免安装版
#   ./install.sh            装到 /usr/local（需要 sudo）
#   PREFIX=~/.local ./install.sh   装到用户目录
# 包内自带解释器（runtime/），机器上没装 Python 也能跑。
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
PREFIX=${PREFIX:-/usr/local}
LIBDIR="$PREFIX/lib/hwbox"
BINDIR="$PREFIX/bin"
APPDIR="$PREFIX/share/applications"
ICONDIR="$PREFIX/share/icons/hicolor/scalable/apps"
PIXDIR="$PREFIX/share/pixmaps"

echo "安装到 $PREFIX ..."
sudo=""
if ! ( mkdir -p "$LIBDIR" "$BINDIR" "$APPDIR" "$ICONDIR" "$PIXDIR" \
        && [ -w "$LIBDIR" ] && [ -w "$BINDIR" ] && [ -w "$APPDIR" ] \
        && [ -w "$ICONDIR" ] && [ -w "$PIXDIR" ] ) 2>/dev/null; then
    sudo="sudo"
    $sudo mkdir -p "$LIBDIR" "$BINDIR" "$APPDIR" "$ICONDIR" "$PIXDIR"
fi

# 重复安装先清掉旧的代码与解释器目录：否则 cp 会合并出 runtime/runtime 嵌套，
# 旧版本删掉的文件也会一直留着
$sudo rm -rf "$LIBDIR/hwbox" "$LIBDIR/runtime"
$sudo cp -r "$HERE/hwbox" "$LIBDIR/"
$sudo cp "$HERE/hwbox.py" "$LIBDIR/hwbox.py"
if [ -d "$HERE/runtime" ]; then
    echo "复制内置 Python 解释器（约 70MB，稍等）..."
    # -RP：保留符号链接与权限位；不用 -a 保留时间戳（受限文件系统上会 EPERM 中断安装）
    $sudo cp -RP "$HERE/runtime" "$LIBDIR/runtime"
fi

$sudo tee "$BINDIR/hwbox" >/dev/null <<EOF
#!/bin/sh
LIB=$LIBDIR
RT="\$LIB/runtime/bin/python3"
# 图形窗口要 GTK/WebKit（python3-gi），自带解释器里没有；有系统 python3+gi 就用它
if [ "\$1" = "--gui" ]; then
    for p in python3 /usr/bin/python3 /usr/local/bin/python3; do
        if command -v "\$p" >/dev/null 2>&1 && "\$p" -c 'import gi' >/dev/null 2>&1; then
            exec "\$p" "\$LIB/hwbox.py" "\$@"
        fi
    done
fi
# 其余情况用随包解释器：机器上没有 Python 也能跑（图形界面会自动退回浏览器窗口）
if [ -x "\$RT" ]; then exec "\$RT" -E "\$LIB/hwbox.py" "\$@"; fi
exec python3 "\$LIB/hwbox.py" "\$@"
EOF

# hwbox-gui 必须是「带 --gui 参数的包装脚本」，软链到 hwbox 只会跑出终端界面
$sudo tee "$BINDIR/hwbox-gui" >/dev/null <<EOF
#!/bin/sh
exec "$BINDIR/hwbox" --gui "\$@"
EOF
$sudo chmod 755 "$BINDIR/hwbox" "$BINDIR/hwbox-gui"

# 桌面入口与图标（有素材才装；tar.gz 里已带上 packaging/ 下的文件）
if [ -f "$HERE/packaging/hwbox.svg" ] && [ -f "$HERE/packaging/hwbox.png" ]; then
    $sudo cp "$HERE/packaging/hwbox.svg" "$ICONDIR/hwbox.svg"
    $sudo cp "$HERE/packaging/hwbox.png" "$PIXDIR/hwbox.png"
    for d in hwbox hwbox-gui; do
        if [ -f "$HERE/packaging/$d.desktop" ]; then
            sed "s|^Exec=hwbox|Exec=$BINDIR/hwbox|" "$HERE/packaging/$d.desktop" \
                | $sudo tee "$APPDIR/$d.desktop" >/dev/null
        fi
    done
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$APPDIR" >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t -f "$PREFIX/share/icons/hicolor" >/dev/null 2>&1 || true
    fi
fi

# 卸载脚本：记下本次安装的前缀，之后不需要再留解压目录
$sudo tee "$LIBDIR/uninstall.sh" >/dev/null <<EOF
#!/bin/sh
set -e
LIBDIR="$LIBDIR"
BINDIR="$BINDIR"
APPDIR="$APPDIR"
if [ -w "\$(dirname "\$LIBDIR")" ] && [ -w "\$BINDIR" ]; then S=""; else S="sudo"; fi
\$S rm -rf "\$LIBDIR"
\$S rm -f "\$BINDIR/hwbox" "\$BINDIR/hwbox-gui"
\$S rm -f "\$APPDIR/hwbox.desktop" "\$APPDIR/hwbox-gui.desktop"
\$S rm -f "$ICONDIR/hwbox.svg" "$PIXDIR/hwbox.png"
echo "已卸载 hwbox（$PREFIX）。"
EOF
$sudo chmod 755 "$LIBDIR/uninstall.sh"

echo "完成。运行 hwbox 打开终端界面，hwbox-gui 打开图形界面。"
echo "卸载运行：$LIBDIR/uninstall.sh"
"""

def verify(deb_path):
    print("\n结构校验")
    print("-" * 52)
    members = dict(read_ar(deb_path))
    need = ["debian-binary", "control.tar.xz", "data.tar.xz"]
    for n in need:
        print("  %-16s %s" % (n, "存在" if n in members else "缺失!"))
    print("  debian-binary    %r" % members["debian-binary"])

    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(members["control.tar.xz"]))) as tf:
        names = [i.name for i in tf.getmembers()]
        ctrl = tf.extractfile("./control").read().decode()
    print("  control 条目     %s" % ", ".join(names))
    for line in ctrl.splitlines()[:7]:
        print("    " + line)

    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(members["data.tar.xz"]))) as tf:
        mem = tf.getmembers()
    bad = [i.name for i in mem if not i.name.startswith("./")]
    exe = [(i.name, oct(i.mode)) for i in mem if i.name in ("./usr/bin/hwbox", "./usr/bin/hwbox-gui")]
    print("  data 条目 %d 个，前缀异常 %d 个" % (len(mem), len(bad)))
    print("  启动器权限       %s" % exe)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    deb, tgz, nfiles, kb = build()
    print("打包完成")
    print("  %-46s %6.1f KB" % (os.path.basename(deb), os.path.getsize(deb) / 1024))
    print("  %-46s %6.1f KB" % (os.path.basename(tgz), os.path.getsize(tgz) / 1024))
    print("  共 %d 个文件，安装后约 %d KB" % (nfiles, kb))
    if "--verify" in sys.argv:
        verify(deb)
    return 0


if __name__ == "__main__":
    sys.exit(main())
