#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hwbox —— Linux 硬件检测工具箱

两种界面，同一套采集层：
  hwbox          终端界面（SSH 上去直接跑）
  hwbox --gui    图形界面（本地 Web 服务 + 独立窗口）

纯 Python3 标准库，不依赖任何第三方包。
"""

import argparse
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BANNER = r"""
  _                     _
 | |__  __      __ ___ | |__    _____  __
 | '_ \ \ \ /\ / // _ \| '_ \  / _ \ \/ /
 | | | | \ V  V /| (_) | |_) || (_) >  <
 |_| |_|  \_/\_/  \___/|_.__/  \___/_/\_\

"""


def lan_ips():
    """本机的局域网 IPv4，用来在服务模式下打印「别人该打开哪个地址」。"""
    found = []
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))       # 不发包，只是让内核选出口网卡
        found.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    seen, out = set(), []
    for ip in found:
        if not ip or ip.startswith("127.") or ip in seen:
            continue
        seen.add(ip)
        out.append(ip)
    return out or ["127.0.0.1"]


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="hwbox", description="Linux 硬件检测工具箱（终端版 / 图形版）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  hwbox                    终端界面
  hwbox --gui              打开图形界面窗口
  sudo hwbox               以 root 运行，可读 SMART 与内存条信息
  sudo hwbox --gui         图形界面 + 完整健康数据
  hwbox --report out.txt   直接生成文本报告
  hwbox --report out.html  生成排版版报告（可打印成 PDF）
  hwbox --serve            网页服务：本机 http://127.0.0.1:27182/，
                           局域网 http://本机IP:27182/（不用口令）
  hwbox --demo --gui       用示例数据预览图形界面（任何系统可用）
""")
    ap.add_argument("--demo", action="store_true", help="使用示例数据")
    ap.add_argument("--gui", action="store_true", help="打开图形界面窗口")
    ap.add_argument("--serve", action="store_true",
                    help="以网页服务方式运行，局域网内其它机器也能直接打开")
    ap.add_argument("--host", default="", help="监听地址（默认 --serve 时 0.0.0.0，--gui 时 127.0.0.1）")
    ap.add_argument("--token", default="",
                    help="可选：给网页加一道口令（默认不加）")
    ap.add_argument("--port", type=int, default=0,
                    help="监听端口（默认 27182；被占用时自动往后顺延）")
    ap.add_argument("--no-window", action="store_true",
                    help="图形界面只起服务，不自动打开窗口")
    ap.add_argument("--window", default="auto",
                    choices=["auto", "gtk", "chrome", "browser"],
                    help="窗口方式：auto / gtk（GTK+WebKit）/ chrome（Chromium 内核）/ browser")
    ap.add_argument("--dump", action="store_true", help="把所有页面打印到标准输出（开发用）")
    ap.add_argument("--report", metavar="FILE", help="直接生成文本报告并退出")
    ap.add_argument("--no-serial", action="store_true", help="报告中隐藏序列号")
    ap.add_argument("--no-color", action="store_true", help="不使用颜色")
    ap.add_argument("-v", "--version", action="store_true", help="显示版本")
    args = ap.parse_args(argv)

    if args.version:
        print("hwbox %s" % __import__("hwbox").VERSION)
        return 0

    if args.demo or os.environ.get("HWBOX_DEMO") == "1":
        os.environ["HWBOX_DEMO"] = "1"
        from hwbox import demo
        demo.enable()

    if args.window and args.window != "auto":
        os.environ["HWBOX_WINDOW"] = args.window

    # 图形界面 / 网页服务：不依赖终端能力，先于 ui 初始化处理
    if args.gui or args.serve:
        from hwbox import desktop
        from hwbox import server as S

        host = args.host or ("0.0.0.0" if args.serve else "127.0.0.1")
        remote = host not in ("127.0.0.1", "localhost", "")
        token = args.token                      # 不主动生成，默认不设口令
        httpd, url = S.serve(port=args.port, open_ui=False, host=host, token=token,
                             watchdog=not (args.serve or args.no_window))
        port = httpd.server_address[1]

        lines = [BANNER,
                 "  数据来源  %s" % ("示例数据" if os.environ.get("HWBOX_DEMO") == "1"
                                     else "本机硬件")]
        if remote:
            lines.append("  监听地址  %s:%d" % (host, port))
            lines.append("  本机访问  %s" % url)
            lines.append("")
            for ip in lan_ips():
                addr = "http://%s:%d/" % (ip, port)
                lines.append("  局域网    %s"
                             % (addr + ("?t=" + token if token else "")))
            if token:
                lines.append("\n  上面带 ?t= 的就是口令地址，口令只在本次运行有效")
            else:
                lines.append("\n  同一网段的机器直接开上面那个地址，不用口令")
                lines.append("  想拦一下就在启动时加 --token 你的口令")
        else:
            lines += ["  %s  %s" % ("服务地址" if args.serve else "图形界面", url)]
            if args.serve:
                lines.append("  只监听本机；要让别人看，加 --host 0.0.0.0")
            elif args.no_window:
                lines.append("  窗口方式  没开（--no-window），浏览器里打开上面这个地址")
            else:
                lines.append("  窗口方式  %s"
                             % desktop.MODE_TEXT.get(desktop.available(), "—"))
        print("\n".join(lines) + "\n", flush=True)
        try:
            if args.serve or args.no_window:
                while True:
                    time.sleep(0.5)
            else:
                if desktop.open_window(url) == "browser":
                    # 浏览器是共用进程，没法知道用户什么时候关标签页，只能等 Ctrl+C
                    while True:
                        time.sleep(0.5)
        except KeyboardInterrupt:
            print()
        finally:
            try:
                httpd.shutdown()
            except Exception:
                pass
        return 0

    from hwbox import ui as UI

    if args.no_color or os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        UI.set_color(False)

    if args.report:
        ext = os.path.splitext(args.report)[1].lower()
        if ext in (".html", ".htm"):
            from hwbox import report_html
            path = report_html.build(args.report, hide_serial=args.no_serial)
        else:
            from hwbox import report
            path = report.build(args.report, hide_serial=args.no_serial)
        print("报告已保存：%s" % path)
        return 0

    if args.dump:
        from hwbox import app
        app.dump_all()
        return 0

    from hwbox import app as A
    try:
        A.App().run()
    except KeyboardInterrupt:
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
