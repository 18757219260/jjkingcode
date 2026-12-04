"""Start the single FastAPI/Uvicorn Web workbench (local single-user, loopback only)."""
from __future__ import annotations

import argparse
import ipaddress


def is_loopback_host(host: str) -> bool:
    candidate = (host or "").strip().strip("[]")
    if candidate.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="农业科研 Agent Web 工作台（本机单用户）")
    parser.add_argument("--host", default="127.0.0.1", help="仅允许本机回环地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=None,
                        help="默认8080；未指定且被占用时选择空闲端口")
    parser.add_argument("--project", default=None, help="默认打开的本地项目目录")
    args = parser.parse_args(argv)
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("port 必须在0至65535之间")
    if not is_loopback_host(args.host):
        parser.error("本地工作台免登录模式下仅允许本机回环地址（127.0.0.1 / localhost / ::1）")
    if args.project:
        import os
        os.environ["JJKINGCODE_PROJECT_DIR"] = args.project
    from jjkingcode.web.asgi import start_server
    start_server(port=args.port, host=args.host)


if __name__ == "__main__":
    main()
