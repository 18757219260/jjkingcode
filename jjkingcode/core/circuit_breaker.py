"""
circuit_breaker.py — Per-provider circuit breaker for JjKingCode API calls.

States:
  CLOSED    — normal, tracking failures in a rolling window
  OPEN      — failing fast; no calls until cooldown expires
  HALF_OPEN — one probe call allowed; success → CLOSED, failure → OPEN

Config keys (all optional):
  circuit_failure_threshold  int   failures in window to trip open  (default 5)
  circuit_window_seconds     int   rolling failure-count window (s)  (default 60)
  circuit_cooldown_seconds   int   open → half-open wait time   (s)  (default 120)
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum


class CircuitOpenError(Exception):
    """Raised by providers.stream() when the circuit is open."""


class State(Enum):
    CLOSED    = "closed"
    OPEN      = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreaker:
    provider:   str
    threshold:  int   = 5
    window:     float = 60.0
    cooldown:   float = 120.0

    # Internal mutable state — not init params
    _state:         State        = field(default=State.CLOSED, init=False, repr=False)
    _failure_times: list[float]  = field(default_factory=list,  init=False, repr=False)
    _opened_at:     float | None = field(default=None,           init=False, repr=False)
    _probe_inflight: bool = field(default=False, init=False, repr=False)
    _probe_owner: int | None = field(default=None, init=False, repr=False)
    _lock:          threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    # ── Read-only properties ──────────────────────────────────────────────

    @property
    def state(self) -> State:
        with self._lock:
            return self._resolve_state()

    def _resolve_state(self) -> State:
        """Promote OPEN → HALF_OPEN if cooldown has elapsed. Lock must be held."""
        if self._state is State.OPEN:
            if self._opened_at is not None and \
               (time.monotonic() - self._opened_at) >= self.cooldown:
                self._state = State.HALF_OPEN
        return self._state

    # ── Control ───────────────────────────────────────────────────────────

    def allow_request(self) -> bool:
        """Return True if a request should be attempted."""
        with self._lock:
            state = self._resolve_state()
            if state is State.HALF_OPEN:
                if self._probe_inflight:
                    return False
                self._probe_inflight = True
                self._probe_owner = threading.get_ident()
                return True
            return state is State.CLOSED

    def release_probe(self) -> None:
        """Release a cancelled/local-error probe without blaming the provider."""
        with self._lock:
            if self._probe_owner == threading.get_ident():
                self._probe_inflight = False
                self._probe_owner = None

    def record_success(self) -> None:
        """Call after a successful API response (AssistantTurn received)."""
        with self._lock:
            was_open = self._state in (State.OPEN, State.HALF_OPEN)
            self._state = State.CLOSED
            self._probe_inflight = False
            self._probe_owner = None
            self._failure_times.clear()
            self._opened_at = None
        if was_open:
            from jjkingcode.common import logging_utils as _log
            _log.info("circuit_closed", provider=self.provider)

    def record_failure(self) -> None:
        """Call after a provider exception."""
        from jjkingcode.common import logging_utils as _log
        with self._lock:
            now = time.monotonic()
            probe_failure = self._probe_owner == threading.get_ident()
            if probe_failure:
                self._probe_inflight = False
                self._probe_owner = None
            self._failure_times.append(now)
            # Evict failures older than the rolling window
            cutoff = now - self.window
            self._failure_times = [t for t in self._failure_times if t >= cutoff]

            if self._state is State.HALF_OPEN and probe_failure:
                # Probe call failed — reopen immediately
                self._state    = State.OPEN
                self._opened_at = now
                _log.error("circuit_reopened", provider=self.provider)

            elif self._state is State.CLOSED and len(self._failure_times) >= self.threshold:
                self._state    = State.OPEN
                self._opened_at = now
                _log.error("circuit_opened",
                           provider=self.provider,
                           failures=len(self._failure_times),
                           window_s=self.window,
                           cooldown_s=self.cooldown)


# ── Per-provider registry ──────────────────────────────────────────────────

_registry: dict[tuple[str, str, bytes], CircuitBreaker] = {}
_registry_lock = threading.Lock()


def get_breaker(provider: str, config: dict | None = None, *, endpoint: str = '', api_key: str = '') -> CircuitBreaker:
    """Isolate failures by route and credential; fingerprints stay in memory."""
    import hashlib
    cfg = config or {}
    key = (provider, endpoint.rstrip('/'), hashlib.sha256(api_key.encode()).digest())
    with _registry_lock:
        if key not in _registry:
            if len(_registry) >= 512:
                # Bounded registry; do not evict a blocked or probing circuit.
                for old_key, breaker in list(_registry.items()):
                    if breaker.state is State.CLOSED:
                        del _registry[old_key]
                        break
                else:
                    raise CircuitOpenError('熔断状态容量已满，请稍后重试。')
            _registry[key] = CircuitBreaker(
                provider   = provider,
                threshold  = int(cfg.get("circuit_failure_threshold", 5)),
                window     = float(cfg.get("circuit_window_seconds",    60)),
                cooldown   = float(cfg.get("circuit_cooldown_seconds", 120)),
            )
        return _registry[key]


def reset_breaker(provider: str) -> None:
    """Administrative compatibility: reset all credential scopes for provider."""
    with _registry_lock:
        for key in list(_registry):
            if key[0] == provider:
                del _registry[key]
