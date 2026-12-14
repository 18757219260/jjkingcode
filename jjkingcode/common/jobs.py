"""SQLite job registry with bounded step history and a rolling result preview."""
from __future__ import annotations

import json
import logging
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

_JOBS_PATH = Path.home() / ".jjkingcode" / "jobs.json"
_MAX_JOBS = 100          # keep last N jobs on disk
_MAX_STEPS = 30          # max steps to record per job
_RESULT_PREVIEW = 500    # max characters for rolling result preview
_lock = threading.RLock()


# ── Data model ──────────────────────────────────────────────────────────────

class Job:
    __slots__ = (
        "id", "title", "prompt", "status", "source",
        "steps", "step_count", "current_step",
        "result", "error",
        "created_at", "started_at", "done_at", "duration_s",
        "retry_of",
    )

    def __init__(self, id: str, title: str, prompt: str,
                 status: str = "queued", source: str = "console",
                 steps: list | None = None, step_count: int = 0,
                 current_step: str = "",
                 result: str = "", error: str = "",
                 created_at: str = "", started_at: str = "", done_at: str = "",
                 duration_s: float = 0.0, retry_of: str = ""):
        self.id = id
        self.title = title
        self.prompt = prompt
        self.status = status          # queued|running|done|failed|cancelled
        self.source = source          # telegram|slack|console
        self.steps = steps or []      # list of step dicts: {name, preview, status}
        self.step_count = step_count  # total steps completed
        self.current_step = current_step
        self.result = result
        self.error = error
        self.created_at = created_at or _now()
        self.started_at = started_at
        self.done_at = done_at
        self.duration_s = duration_s
        self.retry_of = retry_of      # id of original job if this is a retry

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__slots__}

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        return cls(**{k: d[k] for k in cls.__slots__ if k in d})

    # ── Formatting ──────────────────────────────────────────────────────────

    def status_icon(self) -> str:
        return {
            "queued":    "⏳",
            "running":   "🔄",
            "done":      "✅",
            "failed":    "❌",
            "cancelled": "🚫",
        }.get(self.status, "❓")

    def age_str(self) -> str:
        """Human-readable age, e.g. '2m ago', 'just now'."""
        ts = self.done_at or self.started_at or self.created_at
        if not ts:
            return ""
        try:
            dt = datetime.fromisoformat(ts)
            secs = (datetime.now() - dt).total_seconds()
            if secs < 10:
                return "just now"
            if secs < 120:
                return f"{int(secs)}s ago"
            if secs < 7200:
                return f"{int(secs // 60)}m ago"
            return f"{int(secs // 3600)}h ago"
        except Exception:
            return ""

    def one_liner(self) -> str:
        icon = self.status_icon()
        age = self.age_str()
        steps_info = f" ({self.step_count} steps)" if self.step_count else ""
        dur = f" {self.duration_s:.0f}s" if self.duration_s else ""
        cur = f" — {self.current_step}" if self.status == "running" and self.current_step else ""
        err = f" — {self.error[:50]}" if self.status == "failed" and self.error else ""
        return f"{icon} #{self.id}  [{age}]  \"{self.title}\"{steps_info}{dur}{cur}{err}"

    def detail_card(self) -> str:
        lines = [
            f"{self.status_icon()} Job #{self.id} — {self.status.upper()}",
            f"'{self.prompt[:100]}'",
            "─" * 36,
        ]
        if self.started_at:
            lines.append(f"Started: {self.age_str()}  |  Source: {self.source}")
        if self.duration_s:
            lines.append(f"Duration: {self.duration_s:.1f}s")
        if self.steps:
            lines.append("")
            lines.append("Steps:")
            for s in self.steps[-_MAX_STEPS:]:
                icon = "✅" if s.get("status") == "done" else ("🔄" if s.get("status") == "running" else "○")
                preview = s.get("preview", "")
                lines.append(f"  {icon} {s['name']}" + (f": {preview[:40]}" if preview else ""))
        if self.result:
            lines.append("")
            lines.append("Result:")
            lines.append(self.result[:400])
        if self.error:
            lines.append("")
            lines.append(f"Error: {self.error[:200]}")
        if self.status == "failed":
            lines.append("")
            lines.append(f"↩ Retry with: !retry {self.id}")
        return "\n".join(lines)


# ── Storage ──────────────────────────────────────────────────────────────────
#
# JSON is an import source only. SQLite remains authoritative after migration.

_MIGRATION_KEY = "jobs_migrated_from_json"
_migration = threading.local()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _jobs_conn():
    from jjkingcode.daemon.schema import get_conn
    conn = get_conn()
    if getattr(_migration, 'conn', None) is not conn:
        _ensure_migrated(conn)
        _migration.conn = conn
    return conn


def _legacy_job(entry) -> Job | None:
    if not isinstance(entry, dict) or not entry.get('id'):
        return None
    try:
        job = Job.from_dict(entry)
    except (TypeError, ValueError):
        return None
    if not isinstance(job.steps, list) or not all(
        isinstance(step, dict) and isinstance(step.get('name'), str)
        and isinstance(step.get('preview', ''), str) for step in job.steps
    ):
        return None
    if type(job.step_count) is not int or not 0 <= job.step_count < 2**63:
        return None
    if not isinstance(job.duration_s, (int, float)) or not 0 <= job.duration_s < 2**63:
        return None
    for key in Job.__slots__:
        if key not in ('steps', 'step_count', 'duration_s') and not isinstance(getattr(job, key), str):
            return None
    return job


def _ensure_migrated(conn) -> None:
    """Import legacy jobs once per database without replacing newer SQLite records."""
    check = "SELECT 1 FROM schema_meta WHERE key=?"
    if conn.execute(check, (_MIGRATION_KEY,)).fetchone():
        return
    try:
        legacy = json.loads(_JOBS_PATH.read_text(encoding='utf-8'))
        if not isinstance(legacy, list):
            raise ValueError('Expected a list of jobs')
    except FileNotFoundError:
        legacy = []
    except (OSError, ValueError):
        logging.getLogger(__name__).warning('Cannot read job history; migration deferred')
        return
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute(check, (_MIGRATION_KEY,)).fetchone():
            return
        skipped = 0
        for entry in legacy:
            job = _legacy_job(entry)
            if job is None:
                skipped += 1
                continue
            if not conn.execute('SELECT 1 FROM jobs WHERE id=?', (job.id,)).fetchone():
                _persist(job, conn)
        if skipped:
            logging.getLogger(__name__).warning('Skipped %d invalid legacy job records', skipped)
        conn.execute(
            "INSERT INTO schema_meta (key, value, updated_at) VALUES (?, '1', strftime('%Y-%m-%dT%H:%M:%SZ','now'))",
            (_MIGRATION_KEY,),
        )


def _row_to_job(row) -> Job:
    return Job(
        id=row["id"],
        title=row["title"] or "",
        prompt=row["prompt"] or "",
        status=row["status"],
        source=row["source"] or "",
        steps=json.loads(row["steps_json"]) if row["steps_json"] else [],
        step_count=row["step_count"] or 0,
        current_step=row["current_step"] or "",
        result=row["result"] or "",
        error=row["error"] or "",
        created_at=row["created_at"] or "",
        started_at=row["started_at"] or "",
        done_at=row["done_at"] or "",
        duration_s=row["duration_s"] or 0.0,
        retry_of=row["retry_of"] or "",
    )


def _persist(job: Job, conn=None) -> None:
    """INSERT or UPDATE the row for *job*.  Caller passes *conn* during
    migration to avoid re-entering ``get_conn`` from inside a transaction."""
    from jjkingcode.daemon.schema import get_conn
    c = conn if conn is not None else get_conn()
    c.execute(
        "INSERT INTO jobs (id, title, prompt, source, status, created_at, "
        "  started_at, done_at, duration_s, steps_json, step_count, "
        "  current_step, result, error, retry_of) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET "
        "  title=excluded.title, prompt=excluded.prompt, "
        "  source=excluded.source, status=excluded.status, "
        "  started_at=excluded.started_at, done_at=excluded.done_at, "
        "  duration_s=excluded.duration_s, steps_json=excluded.steps_json, "
        "  step_count=excluded.step_count, current_step=excluded.current_step,"
        "  result=excluded.result, error=excluded.error, "
        "  retry_of=excluded.retry_of",
        (job.id, job.title, job.prompt, job.source, job.status,
         job.created_at, job.started_at, job.done_at, job.duration_s,
         json.dumps(job.steps, ensure_ascii=False),
         job.step_count, job.current_step, job.result,
         job.error, job.retry_of),
    )
    if conn is None:
        c.commit()


def _prune_to_max(conn=None) -> None:
    """Keep at most ``_MAX_JOBS`` rows by pruning oldest finished/inactive jobs."""
    from jjkingcode.daemon.schema import get_conn
    c = conn if conn is not None else get_conn()
    excess = c.execute(
        "SELECT COUNT(*) FROM jobs"
    ).fetchone()[0] - _MAX_JOBS
    if excess > 0:
        c.execute(
            "DELETE FROM jobs WHERE id IN ("
            "  SELECT id FROM jobs WHERE status NOT IN ('queued', 'running') "
            "  ORDER BY created_at, rowid LIMIT ?"
            ")",
            (excess,),
        )
        if conn is None:
            c.commit()


@contextmanager
def _job_transaction():
    conn = _jobs_conn()
    with _lock, conn:
        # Acquire the SQLite writer lock before reading the current state.
        conn.execute("BEGIN IMMEDIATE")
        yield conn


# ── Public API ───────────────────────────────────────────────────────────────

def create(prompt: str, source: str = "console", retry_of: str = "") -> Job:
    """Create a new job in 'queued' state."""
    job = Job(
        id=uuid.uuid4().hex[:6],
        title=prompt[:60].replace("\n", " "),
        prompt=prompt,
        status="queued",
        source=source,
        retry_of=retry_of,
    )
    with _job_transaction() as conn:
        while conn.execute("SELECT 1 FROM jobs WHERE id=?", (job.id,)).fetchone():
            job.id = uuid.uuid4().hex[:6]
        _persist(job, conn)
        _prune_to_max(conn)
    return job


def start(job_id: str) -> None:
    """Mark job as running."""
    with _job_transaction() as conn:
        conn.execute("UPDATE jobs SET status='running', started_at=? WHERE id=? AND status='queued'",
                     (_now(), job_id))


def add_step(job_id: str, tool_name: str, preview: str = "") -> None:
    """Record a tool invocation (ToolStart event)."""
    with _job_transaction() as conn:
        job = _get_job(conn, job_id)
        if not job or job.status not in ("queued", "running"):
            return
        previous = job.steps[-1] if job.steps else None
        if previous and previous.get('status') == 'running':
            previous['status'] = 'done'
            job.step_count += 1
        elif job.current_step:
            # Older rows can have an active step outside the retained history.
            job.step_count += 1
        job.steps.append({'name': tool_name, 'preview': preview[:80], 'status': 'running'})
        del job.steps[:-_MAX_STEPS]
        job.current_step = f"{tool_name}: {preview[:40]}" if preview else tool_name
        _persist(job, conn)


def finish_step(job_id: str, tool_name: str, result_preview: str = "") -> None:
    """Record tool completion (ToolEnd event)."""
    with _job_transaction() as conn:
        job = _get_job(conn, job_id)
        if not job or job.status not in ("queued", "running"):
            return
        step = next((s for s in reversed(job.steps) if s.get('status') == 'running'), None)
        if step is not None:
            if step['name'] != tool_name:
                return
            step['status'] = 'done'
            if result_preview:
                step['result'] = result_preview[:80]
        elif not job.current_step or job.current_step.partition(': ')[0] != tool_name:
            return
        job.step_count += 1
        job.current_step = ""
        _persist(job, conn)


def stream_result(job_id: str, chunk: str) -> None:
    """Append a chunk to the rolling result preview."""
    if not chunk:
        return
    conn = _jobs_conn()
    with _lock, conn:
        conn.execute(
            "UPDATE jobs SET result = substr(coalesce(result, '') || ?, ?) "
            "WHERE id = ? AND status IN ('queued', 'running')",
            (chunk[-_RESULT_PREVIEW:], -_RESULT_PREVIEW, job_id),
        )


def _finish(job_id: str, status: str, *, result: str = "", error: str = "") -> None:
    with _job_transaction() as conn:
        job = _get_job(conn, job_id)
        if not job or job.status not in ("queued", "running"):
            return
        job.status = status
        job.done_at = _now()
        if result:
            job.result = result[-_RESULT_PREVIEW:]
        job.error = error[:300]
        if job.started_at:
            try:
                elapsed = datetime.fromisoformat(job.done_at) - datetime.fromisoformat(job.started_at)
                job.duration_s = max(0.0, elapsed.total_seconds())
            except (ValueError, TypeError):
                pass
        running = [step for step in job.steps if step.get("status") == "running"]
        for step in running:
            step["status"] = status
        if status == "done":
            job.step_count += len(running) or int(bool(job.current_step))
        job.current_step = ""
        _persist(job, conn)
        _prune_to_max(conn)


def complete(job_id: str, result_preview: str = "") -> None:
    _finish(job_id, "done", result=result_preview)


def fail(job_id: str, error: str) -> None:
    _finish(job_id, "failed", error=error)


def cancel(job_id: str) -> None:
    _finish(job_id, "cancelled")


# ── Query ────────────────────────────────────────────────────────────────────

def get(job_id: str) -> Optional[Job]:
    return _get_job(_jobs_conn(), job_id)


def _get_job(conn, job_id: str) -> Optional[Job]:
    row = conn.execute(
        "SELECT * FROM jobs WHERE id=?", (job_id,)
    ).fetchone()
    return _row_to_job(row) if row is not None else None


def list_recent(n: int = 10) -> list[Job]:
    """Return last N jobs, newest first."""
    rows = _jobs_conn().execute(
        "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?", (n,)
    ).fetchall()
    return [_row_to_job(r) for r in rows]


def list_running() -> list[Job]:
    rows = _jobs_conn().execute(
        "SELECT * FROM jobs WHERE status='running' ORDER BY started_at"
    ).fetchall()
    return [_row_to_job(r) for r in rows]


# ── Dashboard formatting ──────────────────────────────────────────────────────

def format_dashboard(n: int = 8) -> str:
    jobs = list_recent(n)
    if not jobs:
        return "📊 No jobs yet. Send me something to do!"

    running = [j for j in jobs if j.status == "running"]
    recent = [j for j in jobs if j.status != "running"]

    lines = ["📊 Job Dashboard"]
    lines.append("─" * 36)

    if running:
        for j in running:
            lines.append(j.one_liner())

    if recent:
        if running:
            lines.append("")
        for j in recent[:6]:
            lines.append(j.one_liner())

    lines.append("")
    lines.append("!job <id>  !retry <id>  !cancel")
    return "\n".join(lines)


def format_detail(job_id: str) -> str:
    job = get(job_id)
    if not job:
        return f"❓ Job #{job_id} not found."
    return job.detail_card()
