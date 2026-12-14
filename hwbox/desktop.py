"""把 hwbox 的界面放进一个真正的窗口，而不是浏览器标签。

三级回退，越靠前越稳：

  1. Chromium 内核浏览器的 --app 模式 —— 独立窗口、没有地址栏和标签页，
     剪贴板、下载、缩放都是浏览器自己的成熟实现，最不容易出怪毛病。
     要求机器上有 Chrome / Edge / Chromium / Brave 之一。
  2. GTK + WebKit2 —— 更「原生」，但 WebKitGTK 在软件渲染的机器（虚拟机、
     没有 GPU 加速的桌面）上，窗口放大后 viewport 不跟着变，右边和下边留白、
     点那儿也没反应。所以放在第二档。需要 python3-gi + gir1.2-webkit2-4.1。
  3. 默认浏览器 —— 最差，但一定能开。

窗口方式可以强制指定：`--window gtk|chrome|browser`，或者环境变量
HWBOX_WINDOW=gtk|chrome|browser。哪一级在这台机器上有毛病，就换一级。
"""

import os
import shutil
import subprocess
import webbrowser

CHROME_CANDIDATES = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "microsoft-edge", "microsoft-edge-stable", "brave-browser",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/snap/bin/chromium",
]


def has_display():
    """有没有图形环境。

    服务器上（SSH 进来、没有 DISPLAY）Chromium / WebKit 都开不出窗口：
    --app 进程起来就退，webbrowser 也只会静默失败。以前不看这一条，结果是
    「窗口方式」报告一个根本不存在的窗口，然后进程挂在那里等 Ctrl+C。
    """
    if os.name == "nt":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _webkit_env():
    """WebKitGTK 的加速合成在软件渲染（虚拟机、无 GPU 加速的桌面）上很容易出问题：
    窗口放大后 web 进程的 viewport 不跟着变，右边和下边留一大片白，点那儿也没反应。
    关掉合成模式就退回普通绘制，尺寸跟着窗口走。必须在 import WebKit2 之前设。"""
    if os.name != "nt":
        os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")


def _load_webkit():
    """import gi + Gtk + WebKit2；缺任何一个返回 None。"""
    _webkit_env()
    try:
        import gi
    except Exception:
        return None
    try:
        gi.require_version("Gtk", "3.0")
    except Exception:
        return None
    for ver in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", ver)
            from gi.repository import Gtk, WebKit2
            return Gtk, WebKit2
        except Exception:
            continue
    return None


def _gtk_window(url, title="hwbox 硬件检测"):
    mods = _load_webkit()
    if not mods:
        return False
    Gtk, WebKit2 = mods
    debug = os.environ.get("HWBOX_DEBUG") == "1"

    def run():
        win = Gtk.Window()
        win.set_title(title)
        win.set_default_size(1340, 900)
        win.set_position(Gtk.WindowPosition.CENTER)

        view = WebKit2.WebView()
        view.set_hexpand(True)
        view.set_vexpand(True)
        try:
            view.get_settings().set_property("enable-developer-extras", False)
        except Exception:
            pass

        # target=_blank（报告页的「新窗口打开」）在独立窗口里没有宿主处理，
        # 默认点了就是没反应 —— 改成在同一个窗口里打开。
        def on_create(v, action):
            try:
                req = action.get_request()
                uri = req.get_uri() if req else ""
                if uri:
                    v.load_uri(uri)
            except Exception:
                pass
            return None

        try:
            view.connect("create", on_create)
        except Exception:
            pass

        # 万一还有 window.confirm/alert（前端已经换掉了），给个真对话框，
        # 不然 WebKit 会一直等宿主的答复，整个页面卡住。
        def on_script_dialog(v, dialog):
            try:
                dlg = Gtk.MessageDialog(
                    transient_for=win, modal=True,
                    message_type=Gtk.MessageType.QUESTION,
                    buttons=Gtk.ButtonsType.OK_CANCEL,
                    text=dialog.get_message() or "")
                resp = dlg.run()
                dlg.destroy()
                dialog.confirm_set_confirmed(resp == Gtk.ResponseType.OK)
            except Exception:
                try:
                    dialog.confirm_set_confirmed(False)
                except Exception:
                    pass
            return True

        try:
            view.connect("script-dialog", on_script_dialog)
        except Exception:
            pass

        if debug:
            def on_console(v, msg, line, src):
                print("[js] %s:%s %s" % (src, line, msg), flush=True)
            for sig in ("console-message", "console-message-sent"):
                try:
                    view.connect(sig, on_console)
                    break
                except Exception:
                    continue

        # 报告页的「下载 PDF / 下载 HTML」走 Content-Disposition，独立窗口里
        # 默认没有下载宿主，点了会静悄悄什么都不发生 —— 直接存到 ~/Downloads。
        def on_download(v, download):
            try:
                name = download.get_suggested_filename() or "hwbox-report"
                folder = os.path.join(os.path.expanduser("~"), "Downloads")
                if not os.path.isdir(folder):
                    folder = os.path.expanduser("~")
                dest = os.path.join(folder, name)
                stem, ext = os.path.splitext(dest)
                i = 1
                while os.path.exists(dest):
                    dest = "%s-%d%s" % (stem, i, ext)
                    i += 1
                download.set_destination(dest)
                print("下载保存到：%s" % dest, flush=True)
            except Exception:
                pass
            return True

        try:
            view.connect("download-started", on_download)
        except Exception:
            pass

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.pack_start(view, True, True, 0)
        win.add(box)

        # 窗口尺寸一变就让 web 视图重新分配并重画一遍。上面关掉合成是主药，
        # 这里再补一刀：有些驱动上 web 进程要等到下一次 queue_resize 才认新尺寸。
        def on_alloc(w, alloc):
            try:
                view.queue_resize()
                view.queue_draw()
            except Exception:
                pass

        try:
            win.connect("size-allocate", on_alloc)
        except Exception:
            pass

        view.load_uri(url)
        win.connect("destroy", Gtk.main_quit)
        win.show_all()
        Gtk.main()

    try:
        run()
        return True
    except Exception:
        return False


def _find_chrome():
    for c in CHROME_CANDIDATES:
        p = shutil.which(c) if not os.path.isabs(c) else (c if os.path.exists(c) else None)
        if p:
            return p
    return ""


def _want():
    """用户指定的窗口方式：auto / gtk / chrome / browser。"""
    v = (os.environ.get("HWBOX_WINDOW") or "auto").strip().lower()
    return v if v in ("gtk", "chrome", "browser") else "auto"


def _chrome_profile():
    """给 --app 窗口一个专用配置目录。

    不加这个参数时，机器上已经有 Chrome 在跑，新进程会把 URL 交给老进程然后
    自己退出 —— 父进程以为窗口关了，服务跟着停，页面就变成「连不上」。
    独立 profile 保证每次都是一个自己的进程，p.wait() 才等得住。
    """
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or base
    path = os.path.join(base, "hwbox", "chrome-profile")
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return ""
    return path


def available():
    """返回当前能用的最高档：app / webkit / browser。

    auto 下优先 Chromium 内核的 --app 窗口：它没有 WebKit 在软件渲染机器上
    「窗口放大后 viewport 不跟着变、右下留白、点了没反应」那类毛病，剪贴板
    和下载也都是原生支持的。没有 Chromium 才退回 GTK + WebKit。
    """
    want = _want()
    if want == "browser":
        return "browser"
    if not has_display():
        return "browser"
    if want == "gtk":
        return "webkit" if _load_webkit() else "browser"
    if want == "chrome":
        return "app" if _find_chrome() else "browser"

    # root 下 Chromium 内核的 --app 窗口常常起不来：实测在带 sudo 的桌面会话里
    # Edge 的渲染进程反复崩溃（STATUS_ACCESS_VIOLATION），只剩一个空壳窗口 —— 看着
    # 就是「花屏 / 白屏」。GTK + WebKit 在 root 下反而正常，所以 root 优先它。
    is_root = False
    try:
        is_root = os.geteuid() == 0
    except AttributeError:
        pass
    if is_root and _load_webkit():
        return "webkit"
    if _find_chrome():
        return "app"
    if _load_webkit():
        return "webkit"
    return "browser"


def open_window(url):
    """开窗口并等它关掉。返回实际用的方式：webkit / app / browser。

    browser 模式没法等（浏览器是共用进程），调用方自己决定什么时候退出。
    """
    mode = available()

    if mode == "app":
        exe = _find_chrome()
        argv = [exe, "--app=" + url, "--window-size=1340,900",
                "--no-first-run", "--no-default-browser-check",
                "--disable-features=Translate"]
        prof = _chrome_profile()
        if prof:
            argv.append("--user-data-dir=" + prof)
        if os.name != "nt":
            argv.append("--class=hwbox")
            # sudo 起来的时候是 root，Chrome 不加 --no-sandbox 直接拒绝启动
            try:
                if os.geteuid() == 0:
                    argv.append("--no-sandbox")
            except AttributeError:
                pass
        try:
            p = subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            try:
                p.wait(timeout=3)          # 3 秒就退了 = 没开成
            except subprocess.TimeoutExpired:
                p.wait()                   # 正常：窗口开着，等它关掉
                return "app"
        except Exception:
            pass

    if mode == "webkit" and _gtk_window(url):
        return "webkit"

    try:
        if webbrowser.open(url):
            return "browser"
    except Exception:
        pass
    return "none"


MODE_TEXT = {
    "none": "没有图形环境（网页服务照跑）",
    "webkit": "独立窗口（GTK + WebKit）",
    "app": "应用窗口（Chromium 内核 --app）",
    "browser": "默认浏览器标签页",
}
