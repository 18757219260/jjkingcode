"""Transactional LLM attempt ledger. Network calls never run inside a transaction."""
from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class LimitReached(Exception):
    def __init__(self, key: str, limit=None, reason: str = ""):
        self.key, self.limit = key, limit
        super().__init__(reason or f"{key} 已达限；请调整预算后重试。")


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, session TEXT NOT NULL,
                run TEXT NOT NULL, day TEXT NOT NULL, model TEXT NOT NULL,
                status TEXT NOT NULL, tokens INTEGER NOT NULL, cost REAL,
                input_rate REAL, output_rate REAL, created REAL NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS attempts_session ON attempts(owner,session)")
            db.execute("CREATE INDEX IF NOT EXISTS attempts_day ON attempts(day)")
            db.execute("CREATE INDEX IF NOT EXISTS attempts_run ON attempts(owner,session,run)")
            db.execute("CREATE TABLE IF NOT EXISTS imports (day TEXT PRIMARY KEY)")
            db.execute('''CREATE TABLE IF NOT EXISTS run_limits (
                owner TEXT NOT NULL, session TEXT NOT NULL, run TEXT NOT NULL,
                max_requests INTEGER NOT NULL, PRIMARY KEY(owner, session, run))''')
            self._import_daily(db)
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def _import_daily(self, db):
        day = time.strftime('%Y-%m-%d', time.gmtime())
        if db.execute("SELECT 1 FROM imports WHERE day=?", (day,)).fetchone():
            return
        path = self.path.parent / f'{day}.json'
        if path.exists():
            if path.stat().st_size > 16384:
                raise ValueError('旧每日预算文件超过读取限制')
            data = json.loads(path.read_text(encoding='utf-8'))
            tokens, cost = data.get('tokens'), data.get('cost')
            if type(tokens) is not int or tokens < 0 or type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                raise ValueError('旧每日预算文件无效；未重置为零')
            db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                'legacy-' + day, '__legacy__', '', '', day, '', 'settled', tokens,
                cost, None, None, time.time(),
            ))
        db.execute("INSERT INTO imports VALUES (?)", (day,))

    @staticmethod
    def _totals(db, owner, session, run):
        day = time.strftime('%Y-%m-%d', time.gmtime())
        def aggregate(where, args):
            return db.execute(f"""SELECT COALESCE(SUM(tokens),0) AS tokens,
                COALESCE(SUM(cost),0) AS cost,
                COALESCE(SUM(CASE WHEN status IN ('reserved','unknown') THEN tokens ELSE 0 END),0) AS reserved_tokens,
                COALESCE(SUM(CASE WHEN status IN ('reserved','unknown') THEN cost ELSE 0 END),0) AS reserved_cost,
                COALESCE(SUM(CASE WHEN status IN ('reserved','unknown') THEN 1 ELSE 0 END),0) AS unresolved,
                COALESCE(SUM(CASE WHEN cost IS NULL AND status != 'rejected' THEN 1 ELSE 0 END),0) AS unknown_cost
                FROM attempts WHERE {where}""", args).fetchone()
        sess = aggregate('owner=? AND session=?', (owner, session))
        daily = aggregate('day=?', (day,))
        requests = db.execute('SELECT COUNT(*) FROM attempts WHERE owner=? AND session=? AND run=?',
                              (owner, session, run)).fetchone()[0] if run else 0
        run_limit = db.execute('SELECT max_requests FROM run_limits WHERE owner=? AND session=? AND run=?',
                               (owner, session, run)).fetchone() if run else None
        return {
            'session_tokens': sess['tokens'], 'session_cost': sess['cost'],
            'daily_tokens': daily['tokens'], 'daily_cost': daily['cost'],
            'reserved_tokens': sess['reserved_tokens'], 'reserved_cost': sess['reserved_cost'],
            'unknown_requests': sess['unresolved'], 'unknown_cost_requests': sess['unknown_cost'],
            'daily_unknown_cost_requests': daily['unknown_cost'], 'run_requests': requests,
            'run_limit': run_limit[0] if run_limit else None,
        }

    def usage(self, owner, session, run=''):
        with self.transaction() as db:
            return self._totals(db, owner, session, run)

    def reserve(self, owner, session, run, model, input_tokens, max_tokens, rates, limits, input_multiplier=1.0):
        with self.transaction() as db:
            used = self._totals(db, owner, session, run)
            db.execute('INSERT OR IGNORE INTO run_limits VALUES (?,?,?,?)',
                       (owner, session, run, limits.get('max_model_requests_per_run', 50)))
            cap = db.execute('SELECT max_requests FROM run_limits WHERE owner=? AND session=? AND run=?',
                             (owner, session, run)).fetchone()[0]
            if used['run_requests'] >= cap:
                raise LimitReached('max_model_requests_per_run', cap)
            room = max_tokens
            for scope in ('session', 'daily'):
                token_limit = limits.get(f'{scope}_token_budget') or 0
                if token_limit:
                    token_room = token_limit - used[f'{scope}_tokens'] - input_tokens
                    if token_room < 1:
                        raise LimitReached(f'{scope}_token_budget', token_limit)
                    room = min(room, token_room)
                cost_limit = limits.get(f'{scope}_cost_budget') or 0
                if cost_limit:
                    unknown = used['unknown_cost_requests' if scope == 'session' else 'daily_unknown_cost_requests']
                    if rates is None or unknown:
                        reason = ('历史请求的费用未知，尚未对账；请保留 Token / 次数限制并人工核实。'
                                  if unknown else '费用未知：请为完整模型配置估算单价，或使用 Token / 请求次数限额。')
                        raise LimitReached(f'{scope}_cost_budget', cost_limit, reason)
                    ic, oc = rates
                    remaining = cost_limit - used[f'{scope}_cost'] - input_tokens * ic * input_multiplier / 1_000_000
                    if remaining < 0:
                        room = 0
                    elif oc:
                        room = min(room, math.floor(remaining * 1_000_000 / oc))
                if room < 1:
                    key = f'{scope}_cost_budget' if cost_limit else f'{scope}_token_budget'
                    raise LimitReached(key, limits.get(key))
            ident = uuid.uuid4().hex
            cost = None if rates is None else (input_tokens * rates[0] * input_multiplier + room * rates[1]) / 1_000_000
            db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', (
                ident, owner, session, run, time.strftime('%Y-%m-%d', time.gmtime()), model,
                'reserved', input_tokens + room, cost,
                rates[0] if rates else None, rates[1] if rates else None, time.time(),
            ))
            return ident, room

    def record(self, owner, session, run, model, usage, rates):
        """Compatibility accounting after a caller has already received usage."""
        inp, out, read, write = usage
        cost = None if rates is None else ((inp + read * 0.1 + write * 1.25) * rates[0] + out * rates[1]) / 1_000_000
        with self.transaction() as db:
            db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', (
                uuid.uuid4().hex, owner, session, run, time.strftime('%Y-%m-%d', time.gmtime()),
                model, 'settled', sum(usage), cost,
                rates[0] if rates else None, rates[1] if rates else None, time.time(),
            ))

    def finish(self, ident, *, usage=None, rejected=False):
        with self.transaction() as db:
            row = db.execute('SELECT * FROM attempts WHERE id=?', (ident,)).fetchone()
            if row is None:
                raise ValueError('预算票据不存在')
            if row['status'] in ('settled', 'rejected'):
                return
            if usage is None:
                db.execute('UPDATE attempts SET status=?, tokens=?, cost=? WHERE id=?', (
                    'rejected' if rejected else 'unknown', 0 if rejected else row['tokens'],
                    0.0 if rejected else row['cost'], ident,
                ))
            else:
                inp, out, read, write = usage
                cost = None if row['input_rate'] is None else (
                    (inp + read * 0.1 + write * 1.25) * row['input_rate'] + out * row['output_rate']
                ) / 1_000_000
                db.execute("UPDATE attempts SET status='settled', tokens=?, cost=? WHERE id=?",
                           (sum(usage), cost, ident))
