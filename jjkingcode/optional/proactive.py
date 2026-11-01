"""Opt-in proactive polling for terminal and web sessions."""
from __future__ import annotations

import shlex
import threading
import time

from jjkingcode.core import runtime
from jjkingcode.common.features import feature_enabled
from jjkingcode.tools.command_output import emit as info, emit as err


def _is_agri_session(config: dict | None) -> bool:
    if not config:
        return False
    return config.get("domain") == "agri" or config.get("tool_profile") in ("agriculture", "agri")


def _has_pending_work(config: dict) -> tuple[bool, list[str]]:
    """Check task store and jobs registry for active or pending tasks."""
    descriptions: list[str] = []
    try:
        from jjkingcode.task.store import list_tasks
        from jjkingcode.task.types import TaskStatus
        tasks = list_tasks(config=config)
        for t in tasks:
            if t.status in (TaskStatus.PENDING, TaskStatus.IN_PROGRESS):
                descriptions.append(f"Task #{t.id}: {t.subject} ({t.status.value})")
    except Exception:
        pass

    try:
        from jjkingcode.common import jobs
        recent_jobs = jobs.list_recent(5)
        for j in recent_jobs:
            if j.status in ("queued", "running"):
                descriptions.append(f"Job #{j.id}: {j.title} ({j.status})")
    except Exception:
        pass

    return bool(descriptions), descriptions


def _proactive_daemon_running() -> bool:
    try:
        import os
        from jjkingcode.daemon import discovery
        info_d = discovery.locate()
        if info_d is None:
            return False
        peer_pid = info_d.get("pid")
        return isinstance(peer_pid, int) and peer_pid != os.getpid()
    except Exception:
        return False


def _proactive_rpc(method: str, params: dict | None = None) -> dict | None:
    try:
        from jjkingcode.daemon.client import call_rpc
        ok, payload = call_rpc(method, params)
        if ok and isinstance(payload, dict):
            return payload.get("result")
        return None
    except Exception:
        return None


def tickle_daemon() -> None:
    """Notify daemon of interaction so its proactive scheduler resets last_tick_at."""
    try:
        if _proactive_daemon_running():
            _proactive_rpc("proactive.tickle")
    except Exception:
        pass


def _watcher_loop(config: dict, ctx) -> None:
    try:
        while feature_enabled(config, "proactive"):
            if ctx.proactive_stop.wait(timeout=1):
                break
            if not feature_enabled(config, "proactive"):
                break
            if not ctx.proactive_enabled:
                continue

            # In auto/daemon mode, yield to foreign daemon if running
            if getattr(ctx, "proactive_target", "auto") != "local" and _proactive_daemon_running():
                continue

            # If the session is currently executing a turn, don't interrupt or consider it inactive
            is_turn_busy = any(
                getattr(ctx, attr, False)
                for attr in ("in_web_turn", "in_telegram_turn", "in_wechat_turn", "in_slack_turn", "in_qq_turn")
            )
            now = time.time()
            if is_turn_busy:
                ctx.last_interaction_time = now
                continue

            try:
                if now - ctx.last_interaction_time >= ctx.proactive_interval:
                    ctx.last_interaction_time = now

                    # Task-aware smart throttling: in agri sessions or unless forced,
                    # verify there are real pending tasks before triggering LLM query
                    has_work, pending_items = _has_pending_work(config)
                    if _is_agri_session(config) and not getattr(ctx, "proactive_force", False):
                        if not has_work:
                            continue

                    # Determine prompt to run
                    prompt = getattr(ctx, "proactive_custom_prompt", "")
                    if not prompt:
                        if has_work:
                            items_summary = "; ".join(pending_items)
                            prompt = (
                                f"(System Automated Event) You have been inactive for {ctx.proactive_interval} seconds. "
                                f"Active/pending work detected: {items_summary}. "
                                "Check execution progress and report status."
                            )
                        else:
                            prompt = (
                                f"(System Automated Event) You have been inactive for {ctx.proactive_interval} seconds. "
                                "Review your previous messages and complete any pending work. "
                                "If there is none, say 'No pending tasks'."
                            )

                    if ctx.run_query:
                        ctx.run_query(prompt)
            except Exception as exc:
                from jjkingcode.common import logging_utils
                logging_utils.error("proactive_watcher_error", error=str(exc)[:200])
    finally:
        if not feature_enabled(config, "proactive"):
            ctx.proactive_enabled = False
        if ctx.proactive_thread is threading.current_thread():
            ctx.proactive_thread = None


def start_watcher(config: dict, force: bool = False) -> bool:
    if not feature_enabled(config, "proactive"):
        return False
    ctx = runtime.get_ctx(config)
    if _is_agri_session(config) and not force and not getattr(ctx, "proactive_force", False):
        return False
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
    ctx.proactive_force = False
    ctx.proactive_custom_prompt = ""
    ctx.proactive_target = "auto"
    ctx.proactive_stop.set()


def cmd_proactive(args: str, state, config) -> bool:
    raw_args = args.strip()
    ctx = runtime.get_ctx(config)
    daemon_up = _proactive_daemon_running()

    if not raw_args:
        target_desc = getattr(ctx, "proactive_target", "auto")
        force_desc = " [force]" if getattr(ctx, "proactive_force", False) else ""
        custom_desc = f" (prompt: '{ctx.proactive_custom_prompt}')" if getattr(ctx, "proactive_custom_prompt", "") else ""
        if daemon_up and target_desc != "local":
            result = _proactive_rpc("proactive.get")
            if result is not None:
                enabled = result.get("enabled", False)
                interval = int(result.get("interval_s", 300))
                info(f"Proactive background polling: {'ON' if enabled else 'OFF'} (daemon, {interval}s){force_desc}{custom_desc}")
                return True
            err("Daemon is running but unreachable via RPC.")
            return True
        info(f"Proactive background polling: {'ON' if ctx.proactive_enabled else 'OFF'} ({ctx.proactive_interval}s, {target_desc}){force_desc}{custom_desc}")
        return True

    # Parse flags
    tokens = raw_args.split()
    if tokens[0].lower() == "off":
        if daemon_up and getattr(ctx, "proactive_target", "auto") != "local":
            if _proactive_rpc("proactive.set", {"enabled": False, "interval_s": 300}) is not None:
                info("Proactive background polling: OFF (daemon)")
                return True
            err("Daemon is running but unreachable via RPC.")
            return True
        stop_watcher(config)
        info("Proactive background polling: OFF")
        return True

    is_force = False
    target = "auto"
    clean_tokens = []
    for t in tokens:
        if t == "--force":
            is_force = True
        elif t == "--local":
            target = "local"
        elif t == "--daemon":
            target = "daemon"
        else:
            clean_tokens.append(t)

    if _is_agri_session(config) and not is_force:
        err("Proactive polling is disabled in agricultural sessions by default to prevent unprompted event pollution. Use --force to override.")
        return True

    duration_str = clean_tokens[0] if clean_tokens else ""
    custom_prompt = " ".join(clean_tokens[1:]) if len(clean_tokens) > 1 else ""

    interval = ctx.proactive_interval
    if duration_str:
        multiplier = 1
        value = duration_str.lower()
        if value.endswith("m"):
            multiplier, value = 60, value[:-1]
        elif value.endswith("h"):
            multiplier, value = 3600, value[:-1]
        elif value.endswith("s"):
            value = value[:-1]
        try:
            interval = int(value) * multiplier
        except ValueError:
            err(f"Invalid duration: '{duration_str}'. Use '5m', '30s', '1h', or 'off'.")
            return True
        if interval < 1:
            err("Interval must be >= 1 second.")
            return True

    if target != "local" and daemon_up:
        result = _proactive_rpc("proactive.set", {"enabled": True, "interval_s": interval})
        if result is not None:
            ctx.proactive_interval = interval
            ctx.proactive_enabled = True
            ctx.proactive_force = is_force
            ctx.proactive_target = target
            ctx.proactive_custom_prompt = custom_prompt
            ctx.last_interaction_time = time.time()
            force_tag = " [forced]" if is_force else ""
            custom_tag = f" with custom prompt" if custom_prompt else ""
            info(f"Proactive background polling: ON (daemon, {interval}s){force_tag}{custom_tag}")
            return True
        ctx.proactive_enabled = False
        err("Daemon is running but unreachable via RPC. Use --local to run in current session.")
        return True

    ctx.proactive_interval = interval
    ctx.proactive_enabled = True
    ctx.proactive_force = is_force
    ctx.proactive_target = target
    ctx.proactive_custom_prompt = custom_prompt
    ctx.last_interaction_time = time.time()
    start_watcher(config, force=is_force)
    force_tag = " [forced]" if is_force else ""
    custom_tag = f" with custom prompt" if custom_prompt else ""
    info(f"Proactive background polling: ON ({interval}s, {target}){force_tag}{custom_tag}")
    return True
