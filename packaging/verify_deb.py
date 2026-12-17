#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对打好的 deb 做安装前校验：结构、控制文件、脚本语法、模拟安装后能否运行。"""

import io
import lzma
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "packaging"))
from build_deb import read_ar, VERSION  # noqa: E402

DEB = os.path.join(ROOT, "dist", "hwbox_%s_amd64.deb" % VERSION)
PY = sys.executable
FAIL = []


def check(name, ok, detail=""):
    print("  %-30s %s%s" % (name, "通过" if ok else "失败", ("  " + detail) if detail else ""))
    if not ok:
        FAIL.append(name)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("校验 %s" % os.path.basename(DEB))
    print("-" * 60)

    members = dict(read_ar(DEB))
    check("ar 三件套齐全",
          all(k in members for k in ("debian-binary", "control.tar.xz", "data.tar.xz")))
    check("debian-binary 为 2.0", members["debian-binary"].strip() == b"2.0")

    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(members["control.tar.xz"]))) as tf:
        ctrl = tf.extractfile("./control").read().decode()
        postinst = tf.extractfile("./postinst").read().decode()
        postrm = tf.extractfile("./postrm").read().decode()
        md5sums = tf.extractfile("./md5sums").read().decode()

    fields = {}
    for line in ctrl.splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    for f in ("Package", "Version", "Architecture", "Maintainer", "Description",
              "Depends", "Section", "Priority"):
        check("control 含 %s" % f, f in fields, fields.get(f, ""))

    check("终端版声明", fields.get("Package") == "hwbox")
    dep = fields.get("Depends", "").replace(" ", "")
    check("不再依赖系统 python3", "python3" not in dep, dep)
    check("依赖 glibc", dep.startswith("libc6"), dep)

    # 脚本语法
    for label, text in (("postinst", postinst), ("postrm", postrm)):
        fd, path = tempfile.mkstemp(suffix=".sh")
        os.close(fd)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        r = subprocess.run(["sh", "-n", path], capture_output=True, text=True)
        check("%s 语法" % label, r.returncode == 0, r.stderr.strip()[:80])
        os.remove(path)

    # md5 清单是否覆盖包内文件
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(members["data.tar.xz"]))) as tf:
        mem = tf.getmembers()
        names = sorted(i.name[2:] for i in mem if i.isfile())
    listed = sorted(l.split("  ", 1)[1] for l in md5sums.strip().splitlines())
    check("md5sums 覆盖全部文件", listed == names,
          "" if listed == names else "差 %d 项" % abs(len(listed) - len(names)))

    # 悬空符号链接：目标被裁掉、链接还留着，装出来就是坏链
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(members["data.tar.xz"]))) as tf:
        links = [(i.name, i.linkname) for i in tf.getmembers() if i.issym()]
        names = {i.name for i in tf.getmembers()}
    def _clean(path):
        return os.path.normpath(path[2:] if path.startswith("./") else path)

    clean_names = {_clean(n) for n in names}
    dangling = [(n, t) for n, t in links
                if _clean(os.path.join(os.path.dirname(n), t)) not in clean_names]
    check("无悬空符号链接", not dangling,
          ", ".join("%s → %s" % (n, t) for n, t in dangling[:3]))

    check("启动器可执行位",
          all(i.mode & 0o777 == 0o755 for i in mem
              if i.name in ("./usr/bin/hwbox", "./usr/bin/hwbox-gui")))
    check("无绝对路径条目", all(i.name.startswith("./") for i in mem))

    # ---------------- 模拟安装 ----------------
    tmp = tempfile.mkdtemp(prefix="hwbox_install_")
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(members["data.tar.xz"]))) as tf:
        tf.extractall(tmp)
    app = os.path.join(tmp, "usr/lib/hwbox/hwbox.py")

    need = ["usr/bin/hwbox", "usr/bin/hwbox-gui",
            "usr/share/applications/hwbox.desktop",
            "usr/share/applications/hwbox-gui.desktop",
            "usr/share/icons/hicolor/scalable/apps/hwbox.svg",
            "usr/share/pixmaps/hwbox.png",
            "usr/lib/hwbox/hwbox/tools.py",
            "usr/lib/hwbox/hwbox/report_html.py",
            "usr/lib/hwbox/hwbox/desktop.py",
            "usr/lib/hwbox/hwbox/state.py",
            "usr/lib/hwbox/hwbox/pcie.py",
            "usr/lib/hwbox/hwbox/dcgm.py",
            "usr/lib/hwbox/hwbox/nvml.py",
            "usr/lib/hwbox/hwbox/netbench.py",
            "usr/lib/hwbox/hwbox/alerts.py",
            "usr/lib/hwbox/hwbox/accept.py",
            "usr/lib/hwbox/hwbox/web/index.html",
            "usr/lib/hwbox/hwbox/web/app.js",
            "usr/lib/hwbox/hwbox/web/style.css",
            "usr/lib/hwbox/hwbox/gpustress.py",
            "usr/lib/hwbox/hwbox/bin/gpustress"]
    miss = [p for p in need if not os.path.exists(os.path.join(tmp, p))]
    check("安装布局完整", not miss, "缺 " + ", ".join(miss) if miss else "")
    gps = os.path.join(tmp, "usr/lib/hwbox/hwbox/bin/gpustress")
    check("内置 gpustress 可执行", os.access(gps, os.X_OK))
    leftovers = [p for p in ("usr/lib/hwbox/hwbox/bin/gpu_burn",
                             "usr/lib/hwbox/hwbox/bin/compare.fatbin")
                 if os.path.exists(os.path.join(tmp, p))]
    check("安装包不含 gpu-burn", not leftovers,
          "残留 " + ", ".join(leftovers) if leftovers else "")

    env = dict(os.environ, HWBOX_DEMO="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run([PY, app, "--version"], capture_output=True, text=True, env=env)
    check("安装后能启动", r.returncode == 0, r.stdout.strip() or r.stderr.strip()[:120])

    # ---- 自带解释器 ----
    rt = os.path.join(tmp, "usr/lib/hwbox/runtime/bin/python3")
    check("内置解释器存在", os.path.isfile(rt) and os.access(rt, os.X_OK), rt)
    if os.path.isfile(rt):
        r = subprocess.run([rt, "-V"], capture_output=True, text=True, env=env)
        check("内置解释器可运行", r.returncode == 0,
              (r.stdout or r.stderr).strip().replace("\n", " "))
        r = subprocess.run([rt, app, "--version"], capture_output=True, text=True, env=env)
        check("内置解释器跑得动 hwbox", r.returncode == 0,
              r.stdout.strip() or r.stderr.strip()[:120])
        r = subprocess.run([rt, "-c", "import hwbox.modelbench as MB; print(MB.pyenv())"],
                           capture_output=True, text=True, env=env,
                           cwd=os.path.join(tmp, "usr/lib/hwbox"))
        check("认识出「随包自带」", "'bundled': True" in r.stdout,
              r.stdout.strip()[:90] or r.stderr.strip()[:90])
        # 真·没有 python3 的机器：PATH 里放一圈软链，唯独没有解释器
        bare = os.path.join(tmp, "barebin")
        os.makedirs(bare, exist_ok=True)
        for t in ("sh", "readlink", "dirname", "uname", "cat", "head", "sed",
                  "ls", "id", "which", "awk", "tr", "grep", "sort", "cut"):
            src = shutil.which(t)
            if src:
                os.symlink(src, os.path.join(bare, t))
        launcher = os.path.join(tmp, "usr/bin/hwbox")
        env2 = {"PATH": bare, "HWBOX_DEMO": "1", "TERM": "dumb",
                "PYTHONIOENCODING": "utf-8", "HOME": tmp}
        r = subprocess.run(["/bin/sh", launcher, "--version"],
                           capture_output=True, text=True, env=env2)
        check("无 python3 环境能启动", r.returncode == 0,
              (r.stdout or r.stderr).strip()[:120])
        r = subprocess.run(["/bin/sh", launcher, "--demo", "--dump", "--no-color"],
                           capture_output=True, text=True, env=env2)
        check("无 python3 环境渲染界面",
              r.returncode == 0 and len(r.stdout) > 2000, "%d 字符" % len(r.stdout))

    r = subprocess.run([PY, app, "--demo", "--dump", "--no-color"],
                       capture_output=True, text=True, env=env)
    pages = r.stdout.count("═") + r.stdout.count("─")
    check("终端界面渲染", r.returncode == 0 and len(r.stdout) > 2000,
          "%d 字符" % len(r.stdout))

    r = subprocess.run([PY, app, "--demo", "--report",
                        os.path.join(tmp, "r.txt")],
                       capture_output=True, text=True, env=env)
    ok = r.returncode == 0 and os.path.exists(os.path.join(tmp, "r.txt"))
    check("文本报告生成", ok, "" if ok else r.stderr[:120])

    html_path = os.path.join(tmp, "r.html")
    r = subprocess.run([PY, app, "--demo", "--report", html_path],
                       capture_output=True, text=True, env=env)
    body = ""
    if os.path.exists(html_path):
        with open(html_path, encoding="utf-8") as f:
            body = f.read()
    check("排版报告生成", r.returncode == 0 and "<h2>存储" in body,
          "%d 字符" % len(body))

    shutil.rmtree(tmp, ignore_errors=True)

    print("-" * 60)
    print("结果：%s" % ("全部通过" if not FAIL else "失败项 " + "、".join(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
