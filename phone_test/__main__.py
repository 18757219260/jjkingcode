"""CLI entrypoint for launching jjkingcode with mobile UI & remote HTTPS tunnel."""
from __future__ import annotations

import argparse
import errno
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phone_test.gateway import allow_public_origin, build_phone_app, generate_passcode
from phone_test.tunnel import CloudflaredTunnel

DEFAULT_PORT = 8080


def _detect_lan_ips() -> list[str]:
    ips: list[str] = []
    for target in (("223.5.5.5", 53), ("8.8.8.8", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(target)
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
        except OSError:
            pass
        finally:
            sock.close()
    return ips


def _wait_local_health(port: int, stop_event: threading.Event, timeout: float = 30.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{port}/health"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not stop_event.is_set():
        try:
            with opener.open(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError, TimeoutError):
            pass
        stop_event.wait(0.25)
    return False


def _bind_listener(host: str, port: int | None) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, DEFAULT_PORT if port is None else port), family=family)
    except OSError as exc:
        if port is not None or exc.errno != errno.EADDRINUSE:
            raise
        return socket.create_server((host, 0), family=family)


def _print_banner(
    *,
    port: int,
    passcode: str | None,
    public_url: str | None = None,
    lan_urls: list[str] | None = None,
) -> None:
    lines = [
        "",
        "============================================================",
        "  jjkingcode 手机远程访问已就绪",
        "============================================================",
    ]
    if public_url:
        share_url = f"{public_url}/chat?key={passcode}" if passcode else f"{public_url}/chat"
        lines.append(f"  [一键分享链接] 发给师兄师姐直接点开：")
        lines.append(f"    {share_url}")
        lines.append("")
        lines.append(f"  [公网入口] {public_url}")
        if passcode:
            lines.append(f"  [访问口令] {passcode}")
    if lan_urls:
        for lan_url in lan_urls:
            lan_share = f"{lan_url}/chat?key={passcode}" if passcode else f"{lan_url}/chat"
            lines.append(f"  [局域网链接] {lan_share}")
    lines.append(f"  [本机直连]   http://127.0.0.1:{port}/chat（本机免密）")
    if not passcode:
        lines.append("  [安全警告]   已启用 --no-auth，任何拿到链接的人都可直接访问！")
    lines.extend([
        "------------------------------------------------------------",
        "  提示：首次生成隧道后等待 3-5 秒再打开链接。",
        "  提示：保持电脑开机且不要休眠；按 Ctrl+C 同时关闭服务与隧道。",
        "============================================================",
        "",
    ])
    print("\n".join(lines), flush=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m phone_test",
        description="临时手机访问与外网 HTTPS 穿透启动器（不修改 jjkingcode 主代码）",
    )
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认 8080，占用时自动选空闲端口）")
    parser.add_argument("--passcode", default=None, help="访问口令（默认读取 JJKINGCODE_PHONE_PASSCODE 或随机 6 位）")
    parser.add_argument("--no-auth", action="store_true", help="关闭访问口令校验（不建议用于公网分享）")
    parser.add_argument("--no-tunnel", action="store_true", help="不启动 cloudflared 公网隧道，仅本机或局域网访问")
    parser.add_argument("--lan", action="store_true", help="监听 0.0.0.0，允许同一 Wi-Fi/局域网设备直接访问")
    parser.add_argument("--protocol", choices=("http2", "quic", "auto"), default="http2", help="cloudflared 传输协议（默认 http2）")
    parser.add_argument("--project", default=None, help="默认打开的本地项目目录（设置 JJKINGCODE_PROJECT_DIR）")
    parser.add_argument("--db", default=None, help="指定独立数据库路径（设置 JJKINGCODE_WEB_DB）")
    args = parser.parse_args(argv)
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("port 必须在 0 至 65535 之间")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.project:
        os.environ["JJKINGCODE_PROJECT_DIR"] = args.project
    if args.db:
        os.environ["JJKINGCODE_WEB_DB"] = args.db

    if args.no_auth:
        passcode: str | None = None
        print("[警告] 已启用 --no-auth：远端访问将跳过口令验证！", file=sys.stderr, flush=True)
    else:
        raw_code = args.passcode or os.environ.get("JJKINGCODE_PHONE_PASSCODE") or generate_passcode()
        passcode = raw_code.strip()
        if not passcode:
            print("[错误] 口令不能为空。", file=sys.stderr, flush=True)
            return 2

    bind_host = "0.0.0.0" if args.lan else "127.0.0.1"
    listener = _bind_listener(bind_host, args.port)
    run_port = listener.getsockname()[1]

    inner_app, wrapped_app = build_phone_app(passcode=passcode)

    lan_urls: list[str] = []
    if args.lan:
        for ip in _detect_lan_ips():
            origin = f"http://{ip}:{run_port}"
            allow_public_origin(inner_app, origin)
            lan_urls.append(origin)

    stop_event = threading.Event()
    tunnel_holder: list[CloudflaredTunnel] = []

    def tunnel_worker() -> None:
        if not _wait_local_health(run_port, stop_event, timeout=30.0):
            if not stop_event.is_set():
                print("[提示] 本地服务启动超时或未能通过健康检查，未启动公网隧道。", file=sys.stderr, flush=True)
            return
        if stop_event.is_set():
            return
        if args.no_tunnel:
            _print_banner(port=run_port, passcode=passcode, public_url=None, lan_urls=lan_urls)
            return
        try:
            print(f"[隧道] 正在通过 cloudflared ({args.protocol}) 建立公网 HTTPS 入口…", flush=True)
            tunnel = CloudflaredTunnel(run_port, protocol=args.protocol)
            tunnel_holder.append(tunnel)
            public_url = tunnel.start(timeout=30.0)
            if stop_event.is_set():
                tunnel.stop()
                return
            allow_public_origin(inner_app, public_url)
            _print_banner(port=run_port, passcode=passcode, public_url=public_url, lan_urls=lan_urls)
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] 公网隧道启动失败：{exc}", file=sys.stderr, flush=True)
            _print_banner(port=run_port, passcode=passcode, public_url=None, lan_urls=lan_urls)

    worker_thread = threading.Thread(target=tunnel_worker, daemon=True)
    worker_thread.start()

    previous_server_flag = os.environ.get("JJKINGCODE_WEB_SERVER")
    if previous_server_flag == "1":
        listener.close()
        raise RuntimeError("recursive Web server launch")
    os.environ["JJKINGCODE_WEB_SERVER"] = "1"

    import uvicorn

    config = uvicorn.Config(
        wrapped_app,
        host=bind_host,
        port=run_port,
        workers=1,
        ws_max_size=256 * 1024,
        timeout_graceful_shutdown=20,
    )
    server = uvicorn.Server(config)

    try:
        server.run(sockets=[listener])
    except RuntimeError as exc:
        if "此数据库已有 Web 实例运行" in str(exc):
            print(
                "\n[启动失败] 已有 jjkingcode Web 实例正在使用当前数据库。\n"
                "请先停止原有服务，或加上 --db /tmp/phone_test.db 以独立临时库启动。",
                file=sys.stderr,
                flush=True,
            )
            return 1
        raise
    except SystemExit as exc:
        if not getattr(server, "started", False):
            print(
                "\n[启动失败] 服务未能完成初始化（常见原因：已有 jjkingcode Web 实例占用数据库锁）。\n"
                "若原有 Web 正在运行，请先关闭它，或加上 --db /tmp/phone_test.db 测试启动。",
                file=sys.stderr,
                flush=True,
            )
            return int(exc.code) if isinstance(exc.code, int) else 1
        raise
    finally:
        stop_event.set()
        for t in tunnel_holder:
            t.stop()
        try:
            listener.close()
        except OSError:
            pass
        if previous_server_flag is None:
            os.environ.pop("JJKINGCODE_WEB_SERVER", None)
        else:
            os.environ["JJKINGCODE_WEB_SERVER"] = previous_server_flag

    if not getattr(server, "started", False):
        print(
            "\n[启动失败] 服务未能启动（如果已有 jjkingcode Web 实例正在运行，请先关闭它或使用 --db /tmp/phone_test.db）。",
            file=sys.stderr,
            flush=True,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())