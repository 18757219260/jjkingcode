"""Budget boundary shared by existing streaming adapters, including direct callers."""
from __future__ import annotations

import functools
import inspect
import json

from jjkingcode.core import quota


class PartialResponseError(Exception):
    """A response started but did not finish; never replay automatically."""
    def __init__(self, message, *, service_failure=True):
        super().__init__(message)
        self.service_failure = service_failure


class RequestBudget:
    def __init__(self, model, system, messages, tools, config):
        self.model, self.system, self.messages, self.tools, self.config = model, system, messages, tools, config
        self.attempt = None
        self.response_started = False
        self.usage_received = False

    def start(self, kwargs, *, output_key='max_tokens', options=False, cache=False):
        from jjkingcode.core.compaction import estimate_tokens
        cancel = self.config.get('_cancel_check')
        if callable(cancel) and cancel():
            raise InterruptedError('模型请求已取消')
        source = kwargs.setdefault('options', {}) if options else kwargs
        output_key = 'num_predict' if options else output_key
        maximum = source.get(output_key) or self.config.get('max_tokens') or 4096
        configured = self.config.get('max_tokens')
        if configured is not None:
            if type(configured) is not int or configured < 1:
                raise ValueError('模型输出上限必须是正整数')
            maximum = min(maximum, configured)
        # Include the actual filtered schema as well as the CJK-aware history estimate.
        inp = estimate_tokens(self.messages) + estimate_tokens([
            {'role': 'system', 'content': self.system},
            {'role': 'system', 'content': json.dumps(self.tools if not self.config.get('no_tools') else [], ensure_ascii=False)},
        ])
        inp += sum((len(image) + 1) // 2 for message in self.messages
                   for image in message.get('images', []) if isinstance(image, str))
        self.attempt = quota.reserve_attempt(self.config, self.model, inp, int(maximum),
                                             input_multiplier=1.25 if cache else 1.0)
        source[output_key] = self.attempt.max_tokens
        self.response_started = False
        self.usage_received = False

    def reject(self, error):
        if self.attempt is None:
            return
        # Explicit 4xx rejection means no generation; a 5xx/disconnect may have
        # consumed tokens, even when no content reached this client.
        status = getattr(error, 'status_code', None)
        if status is None:
            status = getattr(getattr(error, 'response', None), 'status_code', None)
        from urllib.error import HTTPError
        if isinstance(error, HTTPError):
            status = error.code
        local_rejection = isinstance(error, (ValueError, TypeError)) or type(error).__name__ in (
            'InvalidURL', 'UnsupportedProtocol', 'LocalProtocolError',
        )
        rejected = not self.response_started and (local_rejection or (type(status) is int and 400 <= status < 500))
        self.attempt.abandon(rejected=rejected)
        self.attempt = None

    def finish(self, event):
        if self.attempt is None:
            raise RuntimeError('模型响应缺少预算票据')
        values = (event.in_tokens, event.out_tokens, event.cache_read_tokens, event.cache_write_tokens)
        if self.usage_received or any(values):
            self.attempt.settle(*values)
        else:
            # Missing usage is unknown, not a free completion.
            self.attempt.abandon()
        self.attempt = None


def accounted_adapter(provider):
    def decorate(func):
        signature = inspect.signature(func)
        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            from jjkingcode.core.providers import AssistantTurn, configured_model_limits, detect_provider
            import uuid
            bound = signature.bind(*args, **kwargs)
            config = dict(bound.arguments['config'])
            config.setdefault('_budget_run_id', uuid.uuid4().hex)
            from jjkingcode.core.providers import PROVIDERS
            route = config.get('_provider_name', provider)
            base_url = bound.arguments.get('base_url')
            if base_url and '_provider_name' not in config:
                route = next((name for name, entry in PROVIDERS.items()
                              if entry.get('base_url') and entry['base_url'].rstrip('/') == base_url.rstrip('/')), 'custom')
            raw_model = bound.arguments['model']
            model = config.get('_budget_model') or (raw_model if raw_model.startswith(f'{route}/') else f'{route}/{raw_model}')
            limits = configured_model_limits(config, model)
            if limits.get('context_window'):
                config['context_window'] = limits['context_window']
            elif detect_provider(model) in ('requesty', 'runcrate'):
                config['context_window'] = 32768
            tracker = RequestBudget(model, bound.arguments['system'], bound.arguments['messages'],
                                    bound.arguments['tool_schemas'], config)
            config['_request_budget'] = tracker
            bound.arguments['config'] = config
            completed = False
            try:
                for event in func(*bound.args, **bound.kwargs):
                    if isinstance(event, AssistantTurn):
                        tracker.finish(event)
                        completed = True
                    else:
                        tracker.response_started = True
                    yield event
                if not completed:
                    raise PartialResponseError('模型响应未完成；用量待核实，未自动重播。')
            except Exception as error:
                tracker.reject(error)
                if tracker.response_started and not isinstance(error, quota.QuotaExceeded):
                    from jjkingcode.tools.error_classifier import classify
                    raise PartialResponseError('模型流已中断；保留已收到内容与预算预留，未自动重播。',
                                               service_failure=classify(error).counts_for_circuit) from None
                raise
            finally:
                if tracker.attempt is not None:
                    tracker.attempt.abandon()
        return wrapped
    return decorate
