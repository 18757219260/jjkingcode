"""Start the single FastAPI/Uvicorn Web workbench."""
from __future__ import annotations

import argparse
import ipaddress


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="农业科研 Agent Web 工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None,
                        help="默认8080；未指定且被占用时选择空闲端口")
    parser.add_argument("--no-auth", action="store_true", help="仅限本机调试，关闭登录认证")
    args = parser.parse_args(argv)
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("port 必须在0至65535之间")
    if args.no_auth:
        try:
            local = ipaddress.ip_address(args.host).is_loopback
        except ValueError:
            local = args.host == "localhost"
        if not local:
            parser.error("--no-auth 仅允许本机回环地址")
    from jjkingcode.web.asgi import start_server
    start_server(port=args.port, host=args.host, no_auth=args.no_auth)


if __name__ == "__main__":
    main()
