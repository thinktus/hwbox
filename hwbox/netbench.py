"""内置网卡打流测速：纯标准库 TCP 吞吐测试。

一台机器运行 `hwbox --bw-server`（默认监听 0.0.0.0:5201，收数据直接丢弃），
另一台机器在「网络」页填对端地址点「开始测速」，或调用 /api/job/nic。
也可以同机测回环（明确标注不经过物理链路），用来验证协议栈与配置。

只依赖 socket，不需要 iperf3；iperf3 仍保留在外部工具清单里可选用。
"""

import socket
import threading
import time

from . import collect as COL

DEFAULT_PORT = 5201
CHUNK = 1 << 20
BUF_READ = 1 << 18


def _bind_ip(iface):
    """按网卡名找本机 IPv4，用于指定从哪张卡发出去；找不到返回空串。"""
    if not iface:
        return ""
    try:
        addrs = COL.net_addrs()
    except Exception:
        addrs = {}
    a = addrs.get(iface) or {}
    v4 = a.get("ipv4") or []
    if v4:
        return v4[0]
    return ""


def run_client(host, port=DEFAULT_PORT, seconds=5.0, iface="", on_progress=None,
               cancel=None):
    """向 host:port 连续发送数据，返回吞吐结果 dict。不抛异常。"""
    host = str(host or "").strip()
    try:
        port = int(port)
    except (TypeError, ValueError):
        return {"error": "端口不合法"}
    if not host:
        return {"error": "缺少对端地址"}
    if not (1 <= port <= 65535):
        return {"error": "端口必须在 1~65535"}
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return {"error": "时长不合法"}
    seconds = max(1.0, min(120.0, seconds))
    bind_ip = _bind_ip(iface)
    if iface and not bind_ip:
        return {"error": "网卡 %s 没有 IPv4 地址，无法指定出口" % iface}

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(5.0)
        if bind_ip:
            s.bind((bind_ip, 0))
        t_conn = time.perf_counter()
        s.connect((host, port))
        connect_s = time.perf_counter() - t_conn
    except Exception as e:
        try:
            s.close()
        except Exception:
            pass
        return {"error": "连接 %s:%d 失败：%s" % (host, port, e)}
    s.settimeout(2.0)
    buf = b"\0" * CHUNK
    sent = 0
    t0 = time.perf_counter()
    err = ""
    cancelled = False
    try:
        while True:
            if cancel and cancel():
                cancelled = True
                break
            el = time.perf_counter() - t0
            if el >= seconds:
                break
            try:
                s.sendall(buf)
            except socket.timeout:
                continue
            except OSError as e:
                err = "发送中断：%s" % e
                break
            sent += CHUNK
            if on_progress and sent % (64 * CHUNK) == 0:
                mb = sent / 1048576.0 / max(1e-6, el)
                on_progress("已发送 %.0f MB · 当前 %.1f Gbps" % (
                    sent / 1048576.0, mb * 8 / 1000.0))
    finally:
        try:
            s.close()
        except Exception:
            pass
    el = max(1e-6, time.perf_counter() - t0)
    if cancelled:
        return {"cancelled": True}
    mb_s = sent / 1048576.0 / el
    gbps = sent * 8.0 / el / 1e9
    out = {
        "host": host, "port": port, "iface": iface or "", "bind_ip": bind_ip,
        "seconds": round(el, 2), "bytes": sent,
        "mb_s": round(mb_s, 1), "gbps": round(gbps, 2),
        "connect_ms": round(connect_s * 1000.0, 1),
    }
    if err:
        # 中途断流不算成功：哪怕已经发了一部分数据，测试时长没跑满、
        # 吞吐不可信，必须按失败处理，不能当成功结果记录。
        out.update({"error": err, "partial": True, "error_tail": err})
        return out
    if on_progress:
        on_progress("完成：%s / %.2f Gbps" % (
            ("%.0f MB/s" % mb_s), gbps))
    return out


def _conn_worker(conn, addr):
    try:
        conn.settimeout(5.0)
        while True:
            data = conn.recv(BUF_READ)
            if not data:
                break
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def serve(port=DEFAULT_PORT, host="0.0.0.0"):
    """阻塞式吞吐服务端：接收数据并丢弃，按 Ctrl+C 退出。"""
    try:
        port = int(port)
    except (TypeError, ValueError):
        print("端口不合法")
        return 2
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((host, port))
        srv.listen(8)
    except OSError as e:
        print("监听 %s:%d 失败：%s" % (host, port, e))
        return 1
    print("hwbox 网卡测速服务端已监听 %s:%d（Ctrl+C 退出）" % (host, port), flush=True)
    try:
        while True:
            conn, addr = srv.accept()
            threading.Thread(target=_conn_worker, args=(conn, addr),
                             daemon=True).start()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        try:
            srv.close()
        except Exception:
            pass
    return 0
