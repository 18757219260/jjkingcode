"""Programmatic daemon lifecycle, without a command-line management surface."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import signal
import threading

from . import discovery
from .auth import load_or_create_token

logger = logging.getLogger(__name__)
DEFAULT_DATA_DIR = Path.home() / ".jjkingcode"
DEFAULT_RUN_DIR = DEFAULT_DATA_DIR / "run"
DEFAULT_UNIX_SOCKET = DEFAULT_RUN_DIR / "daemon.sock"
DEFAULT_TOKEN_PATH = DEFAULT_DATA_DIR / "daemon_token"
DEFAULT_PID_FILE = DEFAULT_RUN_DIR / "daemon.pid"
DEFAULT_SERVE_LIMITS = {
    "max_model_requests_per_run": 50,
}


def apply_serve_defaults(config: dict) -> dict:
    for key, default in DEFAULT_SERVE_LIMITS.items():
        if config.get(key) is None:
            config[key] = default
    return config


def parse_listen(spec: str) -> tuple[str, object]:
    if spec.startswith("unix://"):
        return "unix", Path(spec[len("unix://"):]).expanduser()
    if spec.startswith("tcp://"):
        address = spec[len("tcp://"):]
        if ":" not in address:
            raise ValueError("tcp listen must be tcp://host:port")
        host, port = address.rsplit(":", 1)
        if not host:
            raise ValueError("tcp listen host empty")
        try:
            port = int(port)
        except ValueError as exc:
            raise ValueError("tcp listen port not int") from exc
        if not 0 <= port <= 65535:
            raise ValueError("tcp listen port out of range")
        return "tcp", (host, port)
    raise ValueError("use unix://path or tcp://host:port")


def _read_pidfile(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def serve(*, listen: str | None = None, data_dir: str | Path | None = None,
          token_path: str | Path | None = None, audit_enabled: bool = True,
          unauthenticated_metrics: bool = False, config: dict | None = None) -> int:
    """Run the existing daemon server; callers control whether it is started."""
    from .server import make_tcp_server, make_unix_server
    from . import schema
    from jjkingcode import VERSION
    from jjkingcode.common import health
    from jjkingcode.common.bootstrap import bootstrap
    from jjkingcode.common.features import feature_enabled

    transport, address = parse_listen(listen or f"unix://{DEFAULT_UNIX_SOCKET}")
    if transport == "unix" and os.name == "nt":
        raise ValueError("Unix sockets unavailable; use tcp://host:port")
    directory = Path(data_dir or DEFAULT_DATA_DIR).expanduser()
    pid_file = directory / "run" / "daemon.pid"
    existing = _read_pidfile(pid_file)
    if existing and discovery.pid_alive(existing):
        logger.error("daemon already running", extra={"pid": existing})
        return 1
    if config is None:
        from jjkingcode.common.config import load_config
        config = load_config()
    else:
        config = dict(config)
    if not config.get("log_file"):
        log_dir = directory / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        config["log_file"] = str(log_dir / "daemon.log")
    if config.get("log_level", "warn") == "warn":
        config["log_level"] = "info"
    bootstrap(apply_serve_defaults(config))
    prev_db_path = schema._db_path
    if data_dir is not None:
        schema.set_db_path(directory / "sessions.db")
    schema.init_schema()
    health.install_config(config)

    token_record = None
    options = {"data_dir": directory, "audit_enabled": audit_enabled,
               "unauthenticated_metrics": unauthenticated_metrics, "config": config}
    if transport == "unix":
        server = make_unix_server(address, **options)
        actual_address = str(address)
    else:
        default_token = (directory / "daemon_token") if data_dir is not None else DEFAULT_TOKEN_PATH
        token_file = Path(token_path or default_token).expanduser()
        token = load_or_create_token(token_file)
        host, port = address
        server = make_tcp_server(host, port, token=token, **options)
        actual_address = f"{host}:{server.server_address[1]}"
        if token_file.resolve() != DEFAULT_TOKEN_PATH.resolve():
            token_record = str(token_file)

    scheduler = None
    previous_signals = {}
    try:
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()))
        info = discovery.make_info(pid=os.getpid(), transport=transport,
            address=actual_address, version=VERSION, token_path=token_record)
        try:
            discovery.write(info)
        except OSError:
            logger.exception("daemon discovery write failed")
        if feature_enabled(config, "proactive"):
            from . import proactive_scheduler
            scheduler = proactive_scheduler
            scheduler.start(owned_by_daemon=True)

        def watch_shutdown():
            server.daemon_state.shutdown_event.wait()
            if scheduler is not None:
                scheduler.stop()
            server.shutdown()

        threading.Thread(target=watch_shutdown, daemon=True, name="daemon-shutdown-watch").start()

        def signal_shutdown(_signo, _frame):
            server.daemon_state.shutdown()

        if threading.current_thread() is threading.main_thread():
            for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
                signum = getattr(signal, name, None)
                if signum is not None:
                    previous_signals[signum] = signal.signal(signum, signal_shutdown)
        logger.info("daemon listening", extra={"transport": transport, "address": actual_address})
        server.serve_forever(poll_interval=0.5)
    finally:
        if scheduler is not None:
            scheduler.stop()
        server.server_close()
        if transport == "unix":
            Path(address).unlink(missing_ok=True)
        pid_file.unlink(missing_ok=True)
        try:
            discovery.clear()
        except OSError:
            logger.exception("daemon discovery cleanup failed")
        for signum, handler in previous_signals.items():
            signal.signal(signum, handler)
        if data_dir is not None:
            schema.set_db_path(prev_db_path)
    return 0
