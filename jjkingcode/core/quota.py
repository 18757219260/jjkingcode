"""Persistent application-side LLM budgets, reservations and usage estimates.

Dollar amounts are estimates, not provider billing hard limits. Unresolved
attempts retain their reservation; clearing history never resets the ledger.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from jjkingcode.core.quota_store import Ledger, LimitReached


class QuotaExceeded(Exception):
    def __init__(self, reason: str, *, key=None, scope=None, unit=None, limit=None):
        super().__init__(reason)
        self.reason, self.key, self.scope, self.unit, self.limit = reason, key, scope, unit, limit


class BudgetStorageError(QuotaExceeded):
    def __init__(self):
        super().__init__('预算账本无法读取或保存；已停止新模型请求，未按零用量继续。', key='storage')


def _ledger(config=None):
    config = config or {}
    path = config.get('_quota_path')
    if path is None:
        from jjkingcode.common.config import CONFIG_DIR
        path = CONFIG_DIR / 'quota' / 'usage.sqlite3'
    return Ledger(Path(path))


def _identity(config, session_id=None):
    return (str(config.get('_authenticated_user_id', 'local')),
            str(session_id if session_id is not None else config.get('_session_id', 'default')),
            str(config.get('_web_run_id') or config.get('_budget_run_id') or 'standalone'))


def validate_budget_config(config):
    for key in ('session_token_budget', 'daily_token_budget', 'max_model_requests_per_run'):
        val = config.get(key)
        if val is not None and (type(val) is not int or not 0 <= val <= 10**12):
            raise ValueError(f'{key} 必须是非负整数')
    cap = config.get('max_model_requests_per_run', 50)
    if cap is None or not 1 <= cap <= 500:
        raise ValueError('max_model_requests_per_run 必须在 1–500 之间')
    for key in ('session_cost_budget', 'daily_cost_budget'):
        val = config.get(key)
        if val is not None and (type(val) not in (int, float) or not math.isfinite(val) or not 0 <= val <= 10**9):
            raise ValueError(f'{key} 必须是有限非负数')
    for field, keys in (('model_pricing', ('input', 'output')),
                        ('model_limits', ('context_window', 'max_output_tokens'))):
        mapping = config.get(field, {})
        if not isinstance(mapping, dict) or len(mapping) > 100:
            raise ValueError(f'{field} 必须是有界模型配置')
        for model, values in mapping.items():
            if not isinstance(model, str) or not model or len(model) > 256 or not isinstance(values, dict) or set(values) != set(keys):
                raise ValueError(f'{field} 模型配置字段不正确')
            for key in keys:
                value = values[key]
                if field == 'model_pricing':
                    valid = type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 10**6
                else:
                    valid = type(value) is int and 1 <= value <= 10**7
                if not valid:
                    raise ValueError(f'{field}.{key} 数值无效')
            if field == 'model_limits' and values['max_output_tokens'] > values['context_window']:
                raise ValueError('模型输出限制不能大于上下文限制')


def model_price(model, config):
    """Return ((input, output) USD/million, source); never price gateways by basename."""
    from jjkingcode.core.providers import COSTS, bare_model, detect_provider, lookup_model_key
    explicit = config.get('model_pricing', {}).get(model)
    if explicit is not None:
        return (float(explicit['input']), float(explicit['output'])), 'user_estimate'
    provider = detect_provider(model)
    if provider in ('ollama', 'lmstudio'):
        return (0.0, 0.0), 'local_inference'
    if provider in ('requesty', 'runcrate', 'openrouter', 'custom', 'litellm', 'nim'):
        return None, 'unknown'
    rates = COSTS.get(bare_model(model)) or COSTS.get(lookup_model_key(model))
    return (rates, 'bundled_estimate') if rates is not None else (None, 'unknown')


@dataclass(frozen=True)
class Attempt:
    ledger: Ledger
    id: str
    max_tokens: int

    def settle(self, in_tokens, out_tokens, cache_read_tokens=0, cache_write_tokens=0):
        values = (in_tokens, out_tokens, cache_read_tokens, cache_write_tokens)
        if any(type(v) is not int or v < 0 for v in values):
            raise BudgetStorageError()
        try:
            self.ledger.finish(self.id, usage=values)
        except (sqlite3.Error, OSError, ValueError):
            raise BudgetStorageError() from None

    def abandon(self, *, rejected=False):
        try:
            self.ledger.finish(self.id, rejected=rejected)
        except (sqlite3.Error, OSError, ValueError):
            raise BudgetStorageError() from None


def reserve_attempt(config, model, input_tokens, max_tokens, *, input_multiplier=1.0):
    validate_budget_config(config)
    if type(input_tokens) is not int or input_tokens < 0 or type(max_tokens) is not int or max_tokens < 1:
        raise ValueError('推理 Token 预估或输出上限无效')
    ledger = _ledger(config)
    rates, _ = model_price(model, config)
    try:
        ident, output = ledger.reserve(*_identity(config), model, input_tokens, max_tokens, rates, config, input_multiplier)
        return Attempt(ledger, ident, output)
    except LimitReached as exc:
        scope = 'run' if exc.key == 'max_model_requests_per_run' else exc.key.split('_', 1)[0]
        unit = 'usd' if 'cost' in exc.key else ('requests' if exc.key == 'max_model_requests_per_run' else 'tok')
        raise QuotaExceeded(str(exc), key=exc.key, scope=scope, unit=unit, limit=exc.limit) from None
    except (sqlite3.Error, OSError, ValueError):
        raise BudgetStorageError() from None


def get_usage(session_id: str, config=None) -> dict:
    config = config or {}
    try:
        result = _ledger(config).usage(*_identity(config, session_id))
    except (sqlite3.Error, OSError, ValueError):
        raise BudgetStorageError() from None
    result['cost_known'] = result['unknown_cost_requests'] == 0
    result['accounting_scope'] = 'llm_only'
    return result


def check_quota(session_id: str, config: dict, projected_tokens=0, projected_cost=0.0):
    validate_budget_config(config)
    usage = get_usage(session_id, config)
    rates, _ = model_price(config.get('model', ''), config)
    for scope in ('session', 'daily'):
        cost_limit = config.get(f'{scope}_cost_budget') or 0
        unknown = usage['unknown_cost_requests' if scope == 'session' else 'daily_unknown_cost_requests']
        if cost_limit and (rates is None or unknown):
            raise QuotaExceeded('费用未知；请核对历史用量和完整模型单价，或使用 Token / 次数限制。',
                                key=f'{scope}_cost_budget', scope=scope, unit='usd', limit=cost_limit)
        for kind, projection, unit in (('token', projected_tokens, 'tok'), ('cost', projected_cost, 'usd')):
            key = f'{scope}_{kind}_budget'
            limit = config.get(key) or 0
            used = usage[f'{scope}_{"tokens" if kind == "token" else "cost"}']
            if limit and used + projection >= limit:
                raise QuotaExceeded(f'{key} 已达限；调整额度后重试。', key=key, scope=scope, unit=unit, limit=limit)


def output_room(session_id: str, config: dict, projected_tokens=0, projected_cost=0.0):
    usage = get_usage(session_id, config)
    rooms = []
    rates, _ = model_price(config.get('model', ''), config)
    for scope in ('session', 'daily'):
        limit = config.get(f'{scope}_token_budget')
        if limit:
            rooms.append(limit - usage[f'{scope}_tokens'] - projected_tokens)
        limit = config.get(f'{scope}_cost_budget')
        if limit:
            unknown = usage['unknown_cost_requests' if scope == 'session' else 'daily_unknown_cost_requests']
            if rates is None or unknown:
                raise QuotaExceeded('费用未知：请核对历史用量及完整模型单价。', key=f'{scope}_cost_budget')
            if rates[1]:
                rooms.append(math.floor((limit - usage[f'{scope}_cost'] - projected_cost) * 1_000_000 / rates[1]))
    return max(0, min(rooms)) if rooms else None


def record_usage(session_id, model, in_tokens, out_tokens, cache_read_tokens=0, cache_write_tokens=0, *, config=None):
    """Compatibility for external callers; adapters settle their own attempt instead."""
    cfg = {**(config or {}), '_session_id': session_id}
    values = (in_tokens, out_tokens, cache_read_tokens, cache_write_tokens)
    if any(type(v) is not int or v < 0 for v in values):
        raise BudgetStorageError()
    rates, _ = model_price(model, cfg)
    try:
        _ledger(cfg).record(*_identity(cfg), model, values, rates)
    except (sqlite3.Error, OSError, ValueError):
        raise BudgetStorageError() from None


def reset_session(session_id: str):
    """History reset deliberately does not erase paid or unresolved usage."""


BUDGET_KEYS = {
    ('tokens', 'session'): 'session_token_budget', ('cost', 'session'): 'session_cost_budget',
    ('tokens', 'daily'): 'daily_token_budget', ('cost', 'daily'): 'daily_cost_budget',
}


def parse_budget(s: str) -> tuple[str, float]:
    raw = s.strip().lower().replace(',', '').replace(' ', '')
    if not raw:
        raise ValueError('empty budget')
    is_cost = False
    if raw.startswith('$'):
        is_cost, raw = True, raw[1:]
    elif raw.endswith('usd'):
        is_cost, raw = True, raw[:-3]
    elif raw.endswith('$'):
        is_cost, raw = True, raw[:-1]
    mult = 1.0
    if raw.endswith('k'):
        mult, raw = 1000, raw[:-1]
    elif raw.endswith('m'):
        mult, raw = 1000000, raw[:-1]
    num = float(raw) * mult
    if not math.isfinite(num) or num <= 0:
        raise ValueError('budget must be finite and positive')
    if is_cost:
        return 'cost', round(num, 4) or num
    if int(num) < 1:
        raise ValueError('token budget must be at least one')
    return 'tokens', int(num)


def fmt_amount(value: float, unit: str) -> str:
    if unit == 'usd':
        return f'${value:,.2f}'
    value = int(value)
    if value >= 1000000:
        return f'{value / 1000000:.1f}m'.replace('.0m', 'm')
    if value >= 1000:
        return f'{value / 1000:.1f}k'.replace('.0k', 'k')
    return str(value)


def usage_vs_limits(session_id: str, config: dict) -> list[dict]:
    u = get_usage(session_id, config)
    rows = []
    for key, label, scope, unit, used in (
        ('session_cost_budget', 'Session cost', 'session', 'usd', u['session_cost']),
        ('session_token_budget', 'Session tokens', 'session', 'tok', u['session_tokens']),
        ('daily_cost_budget', 'Daily cost', 'daily', 'usd', u['daily_cost']),
        ('daily_token_budget', 'Daily tokens', 'daily', 'tok', u['daily_tokens']),
    ):
        limit = config.get(key) or None
        rows.append(dict(key=key, label=label, scope=scope, unit=unit, used=used,
                         limit=limit, pct=used / limit * 100 if limit else None))
    return rows


def warnings(session_id: str, config: dict) -> list[tuple[str, str]]:
    return [('crit' if r['pct'] >= 95 else 'warn',
             f"{r['label']} at {r['pct']:.0f}% ({fmt_amount(r['used'], r['unit'])} / {fmt_amount(r['limit'], r['unit'])})")
            for r in usage_vs_limits(session_id, config)
            if r['limit'] and r['pct'] is not None and 80 <= r['pct'] < 100]
