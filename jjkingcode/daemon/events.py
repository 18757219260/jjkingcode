"""SQLite event log with bounded replay and live queues for daemon SSE clients."""
from __future__ import annotations

import json
import queue
import threading
import time
from datetime import datetime, timezone
from typing import Iterable, Optional

RING_CAP = 1000
HEARTBEAT_INTERVAL_S = 15.0

DEFAULT_RETENTION_HOURS = 24
DEFAULT_RETENTION_ROWS = 100_000

# How often (in publishes) we run the prune sweep.  Cheap heuristic that
# avoids running an O(N) DELETE on every publish.
PRUNE_EVERY_N_PUBLISHES = 100

REPLAY_PAGE_SIZE = 256
SUBSCRIBER_QUEUE_DEPTH = 4096


# ── Helpers ────────────────────────────────────────────────────────────────

def _epoch_to_iso(ts: float) -> str:
    """ISO 8601 with microsecond precision, ``Z`` suffix.

    Microseconds matter for retention: at high publish rates two events
    can otherwise end up with identical second-precision timestamps and
    the time-based prune would treat them as a single bucket.  String
    comparison still sorts correctly because all timestamps share the
    same width.
    """
    return (datetime.fromtimestamp(ts, tz=timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%S.%fZ"))


def _iso_to_epoch(ts: str) -> float:
    """Best-effort ISO 8601 (with trailing ``Z``) → unix timestamp."""
    if not ts:
        return time.time()
    try:
        cleaned = ts.rstrip("Z")
        dt = datetime.fromisoformat(cleaned).replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return time.time()


# ── EventBus ──────────────────────────────────────────────────────────────

class EventBus:
    """Retention uses hours and rows. The ring_cap argument is for compatibility."""

    def __init__(self, ring_cap: int = RING_CAP, *,
                 retention_hours: float = DEFAULT_RETENTION_HOURS,
                 retention_rows: int = DEFAULT_RETENTION_ROWS,
                 prune_every_n: int = PRUNE_EVERY_N_PUBLISHES) -> None:
        self._ring_cap = ring_cap
        self._retention_hours = retention_hours
        self._retention_rows = retention_rows
        self._prune_every_n = prune_every_n
        self._subscribers: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._publishes_since_prune = 0

    # ── publish ────────────────────────────────────────────────────────────

    def publish(self, ev_type: str, data: dict, *,
                originator: Optional[dict] = None) -> int:
        from .schema import get_conn

        ts_epoch = time.time()
        payload = {"data": data}
        if originator is not None:
            payload["originator"] = originator
        payload_json = json.dumps(payload, separators=(",", ":"))

        conn = get_conn()
        with conn:
            cur = conn.execute(
                "INSERT INTO daemon_events (ts, kind, payload_json) VALUES (?, ?, ?)",
                (_epoch_to_iso(ts_epoch), ev_type, payload_json),
            )
            ev_id = int(cur.lastrowid)

        with self._lock:
            if self._subscribers:
                evt = {"id": ev_id, "ts": ts_epoch, "type": ev_type, **json.loads(payload_json)}
                for q in self._subscribers:
                    try:
                        q.put_nowait(evt)
                    except queue.Full:
                        # SSE repairs a cursor jump from the durable log, even for the last event.
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            pass
                        q.put_nowait(evt)
            self._publishes_since_prune += 1
            should_prune = self._publishes_since_prune >= self._prune_every_n
            if should_prune:
                self._publishes_since_prune = 0

        if should_prune:
            try:
                self._prune_old_events()
            except Exception:
                # Pruning failure must not affect publish; janitor will
                # retry on the next cycle.
                pass

        return ev_id

    # ── replay ─────────────────────────────────────────────────────────────

    def replay_since(self, since: int) -> Iterable[dict]:
        """Yield events with id > since.

        If retention has evicted events the caller would expect, a synthetic
        ``gap`` event is yielded first so SSE clients know to resync.
        """
        from .schema import get_conn
        conn = get_conn()

        # Freeze the head so concurrent publishers cannot keep a replay alive forever.
        head = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='daemon_events'").fetchone()
        upper = int(head[0]) if head else 0
        cursor = max(0, since)
        while cursor < upper:
            rows = conn.execute(
                "SELECT id, ts, kind, payload_json FROM daemon_events "
                "WHERE id > ? AND id <= ? ORDER BY id LIMIT ?",
                (cursor, upper, REPLAY_PAGE_SIZE),
            ).fetchall()
            if not rows:
                if cursor:
                    yield self._gap(cursor + 1, upper)
                return
            for row in rows:
                ev_id = int(row["id"])
                if cursor and ev_id > cursor + 1:
                    yield self._gap(cursor + 1, ev_id - 1)
                cursor = ev_id
                try:
                    payload = json.loads(row["payload_json"])
                except (TypeError, ValueError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                evt = {"id": ev_id, "ts": _iso_to_epoch(row["ts"]),
                       "type": str(row["kind"]), "data": payload.get("data", {})}
                if "originator" in payload:
                    evt["originator"] = payload["originator"]
                yield evt

    @staticmethod
    def _gap(first: int, last: int) -> dict:
        return {"id": last, "ts": time.time(), "type": "gap",
                "data": {"missed_from": first, "missed_to": last, "reason": "retention_prune"}}

    # ── subscribe / unsubscribe ────────────────────────────────────────────

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=SUBSCRIBER_QUEUE_DEPTH)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    # ── internal: retention ────────────────────────────────────────────────

    def _prune_old_events(self) -> None:
        from .schema import get_conn
        conn = get_conn()

        with conn:
            # Time-based prune.
            cutoff = time.time() - self._retention_hours * 3600
            conn.execute(
                "DELETE FROM daemon_events WHERE ts < ?",
                (_epoch_to_iso(cutoff),),
            )
            # Row-count cap — keep the newest N.
            excess = conn.execute(
                "SELECT COUNT(*) FROM daemon_events"
            ).fetchone()[0] - self._retention_rows
            if excess > 0:
                conn.execute(
                    "DELETE FROM daemon_events WHERE id IN ("
                    "  SELECT id FROM daemon_events ORDER BY id LIMIT ?"
                    ")",
                    (int(excess),),
                )



# ── Module-level singleton ────────────────────────────────────────────────

_BUS: Optional[EventBus] = None
_BUS_LOCK = threading.Lock()


def get_bus() -> EventBus:
    global _BUS
    with _BUS_LOCK:
        if _BUS is None:
            _BUS = EventBus()
        return _BUS


def reset_bus_for_tests() -> None:
    """Drop the singleton AND truncate the daemon_events table.

    Tests rely on ``id`` starting from 1 after this — we therefore also
    clear ``sqlite_sequence`` so the AUTOINCREMENT counter resets.  Spike
    tests that call ``events.reset_bus_for_tests()`` keep passing because
    the next publish produces id == 1 just as the in-memory implementation
    used to.
    """
    global _BUS
    with _BUS_LOCK:
        _BUS = EventBus()
    try:
        from .schema import get_conn
        conn = get_conn()
        conn.execute("DELETE FROM daemon_events")
        # AUTOINCREMENT counter lives in sqlite_sequence; drop the row so
        # next insert restarts at 1.  Best-effort; absent if no inserts yet.
        try:
            conn.execute("DELETE FROM sqlite_sequence WHERE name='daemon_events'")
        except Exception:
            pass
        conn.commit()
    except Exception:
        # Test that didn't init schema yet (e.g. monkeypatched DB path):
        # nothing to truncate.  Ignore.
        pass


# ── SSE wire format ───────────────────────────────────────────────────────

def format_sse(evt: dict) -> bytes:
    """Render an event as one SSE message frame."""
    return (
        f"id: {evt['id']}\n"
        f"event: {evt['type']}\n"
        f"data: {json.dumps(evt, separators=(',', ':'))}\n\n"
    ).encode("utf-8")


def heartbeat_frame() -> bytes:
    return b":\n\n"
