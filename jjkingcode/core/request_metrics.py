"""Per-attempt diagnostics. Never retain prompt text or serialized message bodies."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone


_KEY = os.urandom(32)
_SECTIONS = ('Active Tool Surface', 'Environment', 'Available Slash Commands', 'Web execution workspace',
             'Installed skills', 'Memory', 'Active Session Goal', 'Plan Mode (ACTIVE)')
_SECTION_BREAK = re.compile(r'^# (' + '|'.join(map(re.escape, _SECTIONS)) + r')$', re.M)
SECTIONS = ('base', *_SECTIONS)
COUNTS = ('system_chars', 'tools_chars', 'tool_count', 'history_chars', 'history_count',
          'shared_messages', 'shared_history_chars', 'shared_system_chars', 'shared_tools_chars',
          'ttft_ms', 'duration_ms', 'prompt_tokens', 'completion_tokens', 'total_tokens',
          'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens', 'cache_hit_pct', 'estimated_cny')


def _digest(value: str) -> str:
    # The random key prevents dictionary attacks on short inputs in exported traces.
    return hashlib.blake2b(value.encode(), key=_KEY, digest_size=12).hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _blocks(text):
    return tuple((_digest(text[i:i + 256]), len(text[i:i + 256])) for i in range(0, len(text), 256))


def _common(old, new):
    count = chars = 0
    for a, b in zip(old, new):
        if a != b:
            break
        count += 1
        chars += b[1]
    return count, chars


def estimate_flash_cny(hit, miss, output, timestamp):
    """DeepSeek Flash weekday schedule; holidays/discounts are not a billing oracle."""
    local = datetime.fromtimestamp(timestamp, timezone(timedelta(hours=8)))
    peak = local.weekday() < 5 and (9 <= local.hour < 12 or 14 <= local.hour < 18)
    return round((hit * 0.02 + miss + output * 4) * (2 if peak else 1) / 1_000_000, 8)


class RequestMetrics:
    def __init__(self, budget, payload, writer):
        cfg = budget.config
        self.writer = writer
        self.raw = None
        system = budget.system or ''
        tools = payload.get('tools', budget.tools) or []
        tools_text = _json(tools)
        messages = payload.get('messages', budget.messages) or []
        if messages and messages[0].get('role') == 'system':
            messages = messages[1:]
        history = []
        for msg in messages:
            body = _json(msg)
            history.append((_digest(body), len(body)))
        parts = _SECTION_BREAK.split(system)
        sections = {'base': _digest(parts[0])}
        sections.update({name: _digest(text) for name, text in zip(parts[1::2], parts[2::2])})
        now = (_blocks(system), _blocks(tools_text), history)
        prior = writer.exchange_prefix(now)
        shared, chars = _common(prior[2], history)
        self.data = {
            'turn': cfg.get('_trace_turn', 0), 'step': cfg.get('_trace_step', 0),
            'model': budget.model, 'skill': (cfg.get('_interaction_skill') or {}).get('name', ''),
            'system_chars': len(system), 'system_hash': _digest(system), 'sections': sections,
            'tool_count': len(tools), 'tools_chars': len(tools_text), 'tools_hash': _digest(tools_text),
            'history_count': len(history), 'history_chars': sum(size for _, size in history),
            'shared_messages': shared, 'shared_history_chars': chars,
            'shared_system_chars': _common(prior[0], now[0])[1],
            'shared_tools_chars': _common(prior[1], now[1])[1],
        }
        self.timestamp = time.time()
        self.start = time.perf_counter()

    def first_token(self):
        if 'ttft_ms' not in self.data:
            self.data['ttft_ms'] = round((time.perf_counter() - self.start) * 1000, 2)

    def finish(self, result=None, status='interrupted'):
        data = self.data
        data['duration_ms'] = round((time.perf_counter() - self.start) * 1000, 2)
        data['status'] = 'completed' if result is not None else status
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens'):
            count = getattr(self.raw, key, None)
            if type(count) is int and count >= 0:
                data[key] = count
        if result is not None:
            hit = result.cache_read_tokens or 0
            miss = result.in_tokens or 0
            prompt = hit + miss + (result.cache_write_tokens or 0)
            if prompt:
                data['cache_hit_pct'] = round(100 * hit / prompt, 3)
            if (data['model'] == 'deepseek/deepseek-flash' and data.get('prompt_tokens') == prompt
                    and data.get('completion_tokens') == result.out_tokens and 0 <= hit <= prompt
                    and not result.cache_write_tokens
                    and ('prompt_cache_hit_tokens' in data or hit)
                    and data.get('prompt_cache_hit_tokens', hit) == hit
                    and data.get('prompt_cache_miss_tokens', miss) == miss):
                data['estimated_cny'] = estimate_flash_cny(hit, miss, result.out_tokens, self.timestamp)
        self.writer.emit('request/header', data)
