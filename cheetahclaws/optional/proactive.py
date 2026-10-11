"""Opt-in proactive polling for terminal and web sessions."""
from __future__ import annotations

import threading
import time

from cheetahclaws import runtime
from cheetahclaws.daemon import API_VERSION, API_VERSION_HEADER
from cheetahclaws.features import feature_enabled
from cheetahclaws.ui.render import info, err


def _proactive_daemon_running() -> bool:
    try:
        import os
        from cheetahclaws.daemon import discovery
        info_d = discovery.locate()
        if info_d is None:
            return False
        peer_pid = info_d.get("pid")
        return isinstance(peer_pid, int) and peer_pid != os.getpid()
    except Exception:
        return False


def _proactive_rpc(method: str, params: dict | None = None) -> dict | None:
    try:
        import http.client
        import json
        import os
        from cheetahclaws.daemon import discovery

        info_d = discovery.locate()
        if info_d is None:
            return None
        address = info_d.get("address") or ""
        if ":" not in address:
            return None
        host, port_s = address.rsplit(":", 1)
        token_path = os.path.join(os.path.expanduser("~"), ".cheetahclaws", "daemon_token")
        try:
            with open(token_path, "r", encoding="utf-8") as f:
                token = f.read().strip()
        except OSError:
            return None
        envelope = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        conn = http.client.HTTPConnection(host, int(port_s), timeout=3.0)
        try:
            conn.request(
                "POST", "/rpc", body=json.dumps(envelope).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    API_VERSION_HEADER: API_VERSION,
                },
            )
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status != 200:
                return None
            return json.loads(raw).get("result")
        finally:
            conn.close()
    except Exception:
        return None


def _watcher_loop(config: dict, ctx) -> None:
    try:
        while feature_enabled(config, "proactive"):
            if ctx.proactive_stop.wait(timeout=1):
                break
            if not feature_enabled(config, "proactive"):
                break
            if not ctx.proactive_enabled or _proactive_daemon_running():
                continue
            try:
                now = time.time()
                if now - ctx.last_interaction_time >= ctx.proactive_interval:
                    ctx.last_interaction_time = now
                    if ctx.run_query:
                        ctx.run_query(
                            f"(System Automated Event) You have been inactive for {ctx.proactive_interval} seconds. "
                            "Review your previous messages and complete any pending work. "
                            "If there is none, say 'No pending tasks'."
                        )
            except Exception as exc:
                from cheetahclaws import logging_utils
                logging_utils.error("proactive_watcher_error", error=str(exc)[:200])
    finally:
        if not feature_enabled(config, "proactive"):
            ctx.proactive_enabled = False
        if ctx.proactive_thread is threading.current_thread():
            ctx.proactive_thread = None


def start_watcher(config: dict) -> bool:
    if not feature_enabled(config, "proactive"):
        return False
    ctx = runtime.get_ctx(config)
    if ctx.proactive_thread is not None and ctx.proactive_thread.is_alive():
        return False
    ctx.last_interaction_time = time.time()
    ctx.proactive_stop.clear()
    thread = threading.Thread(target=_watcher_loop, args=(config, ctx), daemon=True)
    ctx.proactive_thread = thread
    thread.start()
    return True


def stop_watcher(config: dict) -> None:
    ctx = runtime.get_ctx(config)
    ctx.proactive_enabled = False
    ctx.proactive_stop.set()


def cmd_proactive(args: str, state, config) -> bool:
    args = args.strip().lower()
    ctx = runtime.get_ctx(config)
    daemon_up = _proactive_daemon_running()

    if not args:
        if daemon_up:
            result = _proactive_rpc("proactive.get")
            if result is not None:
                enabled = result.get("enabled", False)
                interval = int(result.get("interval_s", 300))
                info(f"Proactive background polling: {'ON' if enabled else 'OFF'} (daemon, {interval}s)")
                return True
        info(f"Proactive background polling: {'ON' if ctx.proactive_enabled else 'OFF'} ({ctx.proactive_interval}s)")
        return True

    if args == "off":
        if daemon_up and _proactive_rpc("proactive.set", {"enabled": False, "interval_s": 300}) is not None:
            info("Proactive background polling: OFF (daemon)")
            return True
        ctx.proactive_enabled = False
        info("Proactive background polling: OFF")
        return True

    multiplier = 1
    value = args
    if args.endswith("m"):
        multiplier, value = 60, args[:-1]
    elif args.endswith("h"):
        multiplier, value = 3600, args[:-1]
    elif args.endswith("s"):
        value = args[:-1]
    try:
        interval = int(value) * multiplier
    except ValueError:
        err(f"Invalid duration: '{args}'. Use '5m', '30s', '1h', or 'off'.")
        return True
    if interval < 1:
        err("Interval must be >= 1 second.")
        return True

    if daemon_up:
        result = _proactive_rpc("proactive.set", {"enabled": True, "interval_s": interval})
        if result is not None:
            info(f"Proactive background polling: ON (daemon, {int(result.get('interval_s', interval))}s)")
            return True
    ctx.proactive_interval = interval
    ctx.proactive_enabled = True
    ctx.last_interaction_time = time.time()
    start_watcher(config)
    info(f"Proactive background polling: ON ({interval}s)")
    return True
