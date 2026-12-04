"""In-memory per-run model request guard and model limit validation."""
from __future__ import annotations

import threading


class QuotaExceeded(Exception):
    def __init__(self, reason: str, *, key=None, scope=None, unit=None, limit=None):
        super().__init__(reason)
        self.reason, self.key, self.scope, self.unit, self.limit = reason, key, scope, unit, limit


class RunRequestCounter:
    """In-memory per-run model request counter preventing runaway loops."""

    def __init__(self, limit: int = 50):
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("max_model_requests_per_run 必须在 1–500 之间")
        self.limit = limit
        self.count = 0
        self._lock = threading.Lock()

    def consume(self) -> int:
        with self._lock:
            if self.count >= self.limit:
                raise QuotaExceeded(
                    f"已达本次任务模型请求上限（{self.count}/{self.limit} 次），已停止执行以防止死循环。",
                    key="max_model_requests_per_run",
                    scope="run",
                    unit="requests",
                    limit=self.limit,
                )
            self.count += 1
            return self.count


def validate_runtime_limits(config: dict) -> None:
    cap = config.get("max_model_requests_per_run", 50)
    if cap is None or type(cap) is not int or not 1 <= cap <= 500:
        raise ValueError("max_model_requests_per_run 必须在 1–500 之间")

    mapping = config.get("model_limits", {})
    if not isinstance(mapping, dict) or len(mapping) > 100:
        raise ValueError("model_limits 必须是有界模型配置")
    for model, values in mapping.items():
        if (
            not isinstance(model, str)
            or not model
            or len(model) > 256
            or not isinstance(values, dict)
            or set(values) != {"context_window", "max_output_tokens"}
        ):
            raise ValueError("model_limits 模型配置字段不正确")
        for key in ("context_window", "max_output_tokens"):
            value = values[key]
            if type(value) is not int or not 1 <= value <= 10**7:
                raise ValueError(f"model_limits.{key} 数值无效")
        if values["max_output_tokens"] > values["context_window"]:
            raise ValueError("模型输出限制不能大于上下文限制")


validate_budget_config = validate_runtime_limits
