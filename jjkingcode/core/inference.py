"""Request guard and stream completion boundary shared by provider adapters."""
from __future__ import annotations

import functools
import inspect

from jjkingcode.core import quota


class PartialResponseError(Exception):
    """A response started but did not finish; never replay automatically."""

    def __init__(self, message, *, service_failure=True):
        super().__init__(message)
        self.service_failure = service_failure


class RequestBudget:
    def __init__(self, model, system, messages, tools, config):
        self.model, self.system, self.messages, self.tools, self.config = model, system, messages, tools, config
        self.response_started = False
        self.metrics = None

    def finish_metrics(self, result=None, status='interrupted'):
        metrics, self.metrics = self.metrics, None
        if metrics is not None:
            try:
                metrics.finish(result, status)
            except Exception:
                pass  # Optional diagnostics must never alter a paid request's outcome.

    def start(self, kwargs, *, output_key="max_tokens", options=False):
        cancel = self.config.get("_cancel_check")
        if callable(cancel) and cancel():
            raise InterruptedError("模型请求已取消")
        source = kwargs.setdefault("options", {}) if options else kwargs
        output_key = "num_predict" if options else output_key
        maximum = source.get(output_key) or self.config.get("max_tokens") or 4096
        configured = self.config.get("max_tokens")
        if configured is not None:
            if type(configured) is not int or configured < 1:
                raise ValueError("模型输出上限必须是正整数")
            maximum = min(maximum, configured)

        quota.validate_runtime_limits(self.config)
        counter = self.config.get("_run_request_counter")
        if not isinstance(counter, quota.RunRequestCounter):
            counter = quota.RunRequestCounter(self.config.get("max_model_requests_per_run", 50))
            self.config["_run_request_counter"] = counter
        counter.consume()

        source[output_key] = int(maximum)
        self.response_started = False
        writer = self.config.get('_trace_writer')
        if writer is not None:
            self.finish_metrics(status='retried')
            try:
                from jjkingcode.core.request_metrics import RequestMetrics
                self.metrics = RequestMetrics(self, kwargs, writer)
            except Exception:
                self.metrics = None


def accounted_adapter(provider):
    def decorate(func):
        signature = inspect.signature(func)

        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            from jjkingcode.core.providers import (
                PROVIDERS,
                AssistantTurn,
                configured_model_limits,
                detect_provider,
            )

            bound = signature.bind(*args, **kwargs)
            config = dict(bound.arguments["config"])
            route = config.get("_provider_name", provider)
            base_url = bound.arguments.get("base_url")
            if base_url and "_provider_name" not in config:
                route = next(
                    (
                        name
                        for name, entry in PROVIDERS.items()
                        if entry.get("base_url") and entry["base_url"].rstrip("/") == base_url.rstrip("/")
                    ),
                    "custom",
                )
            raw_model = bound.arguments["model"]
            model = config.get("_budget_model") or (
                raw_model if raw_model.startswith(f"{route}/") else f"{route}/{raw_model}"
            )
            limits = configured_model_limits(config, model)
            if limits.get("context_window"):
                config["context_window"] = limits["context_window"]
            elif not config.get("context_window") and detect_provider(model) in ("requesty", "runcrate"):
                config["context_window"] = 32768
            tracker = RequestBudget(
                model,
                bound.arguments["system"],
                bound.arguments["messages"],
                bound.arguments["tool_schemas"],
                config,
            )
            config["_request_budget"] = tracker
            bound.arguments["config"] = config
            completed = False
            try:
                for event in func(*bound.args, **bound.kwargs):
                    if isinstance(event, AssistantTurn):
                        completed = True
                        tracker.finish_metrics(event)
                    else:
                        tracker.response_started = True
                        if tracker.metrics is not None and getattr(event, 'text', ''):
                            tracker.metrics.first_token()
                    yield event
                if not completed:
                    raise PartialResponseError("模型响应未完成，未自动重播。")
            except Exception as error:
                tracker.finish_metrics(status='failed')
                if tracker.response_started and not isinstance(error, quota.QuotaExceeded):
                    from jjkingcode.tools.error_classifier import classify

                    raise PartialResponseError(
                        "模型流已中断；保留已收到内容，未自动重播。",
                        service_failure=classify(error).counts_for_circuit,
                    ) from None
                raise
            finally:
                tracker.finish_metrics()

        return wrapped

    return decorate
