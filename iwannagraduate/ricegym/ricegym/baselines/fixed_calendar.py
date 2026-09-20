"""A strict, user-configured fixed-calendar water and nitrogen policy."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import yaml


_MONTH_DAY = re.compile(r"^(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")


class IncompleteBaselineCalendarError(ValueError):
    """Raised when a calendar has missing or otherwise unusable inputs."""


@dataclass(frozen=True)
class CalendarEvent:
    name: str
    month_day: str
    nitrogen_kg_ha: float
    irrigation_cm: float
    purpose: str = ""

    @property
    def action(self) -> np.ndarray:
        return np.array(
            [self.nitrogen_kg_ha, self.irrigation_cm], dtype=np.float32
        )


class FixedCalendarPolicy:
    """Apply explicit actions on the environment's seven-day decision dates.

    The policy has no agronomic defaults. A calendar must be validated before
    this class can be constructed.
    """

    DECISION_START = "05-20"
    WINDOW_DAYS = 7

    def __init__(
        self,
        events: Sequence[CalendarEvent],
        *,
        nitrogen_max: float,
        irrigation_max: float,
        decision_start: str = DECISION_START,
        window_days: int = WINDOW_DAYS,
    ) -> None:
        if not events:
            raise IncompleteBaselineCalendarError("Fixed calendar must contain events")
        start_errors: list[str] = []
        parsed_start = self._parse_month_day(
            decision_start, "decision_start", start_errors
        )
        if isinstance(window_days, bool) or not isinstance(window_days, int) or window_days <= 0:
            start_errors.append("window_days must be a positive integer")
        if start_errors or parsed_start is None:
            raise IncompleteBaselineCalendarError(
                "Fixed calendar is invalid:\n- " + "\n- ".join(start_errors)
            )
        self._validate_events(
            events,
            nitrogen_max,
            irrigation_max,
            parsed_start,
            window_days,
        )
        self.events = tuple(events)
        self.nitrogen_max = float(nitrogen_max)
        self.irrigation_max = float(irrigation_max)
        self.decision_start = parsed_start
        self.window_days = window_days
        self._actions = {event.month_day: event.action for event in self.events}

    @classmethod
    def from_yaml(
        cls,
        path: str | Path,
        *,
        nitrogen_max: float,
        irrigation_max: float,
        decision_start: str = DECISION_START,
        window_days: int = WINDOW_DAYS,
    ) -> "FixedCalendarPolicy":
        calendar_path = Path(path)
        with calendar_path.open("r", encoding="utf-8") as handle:
            payload = yaml.safe_load(handle) or {}
        return cls.from_mapping(
            payload,
            nitrogen_max=nitrogen_max,
            irrigation_max=irrigation_max,
            source=calendar_path,
            decision_start=decision_start,
            window_days=window_days,
        )

    @classmethod
    def from_mapping(
        cls,
        payload: Mapping[str, Any],
        *,
        nitrogen_max: float,
        irrigation_max: float,
        source: str | Path = "calendar",
        decision_start: str = DECISION_START,
        window_days: int = WINDOW_DAYS,
    ) -> "FixedCalendarPolicy":
        errors: list[str] = []
        raw_events = payload.get("events") if isinstance(payload, Mapping) else None
        if not isinstance(raw_events, list) or not raw_events:
            raise IncompleteBaselineCalendarError(
                f"{source}: events must be a non-empty list"
            )

        events: list[CalendarEvent] = []
        seen_dates: set[str] = set()
        previous_date: str | None = None
        for index, raw_event in enumerate(raw_events):
            prefix = f"{source}: events[{index}]"
            if not isinstance(raw_event, Mapping):
                errors.append(f"{prefix} must be a mapping")
                continue
            name = raw_event.get("name")
            month_day = raw_event.get("month_day")
            purpose = raw_event.get("purpose", "")
            if not isinstance(name, str) or not name.strip():
                errors.append(f"{prefix}.name must be a non-empty string")
                name = f"event_{index}"
            parsed_month_day = cls._parse_month_day(month_day, f"{prefix}.month_day", errors)
            if parsed_month_day is not None:
                if parsed_month_day in seen_dates:
                    errors.append(f"{prefix}.month_day duplicates {parsed_month_day}")
                if previous_date is not None and parsed_month_day <= previous_date:
                    errors.append(f"{prefix}.month_day must be strictly ascending")
                seen_dates.add(parsed_month_day)
                previous_date = parsed_month_day

            nitrogen = cls._parse_amount(
                raw_event.get("nitrogen_kg_ha"),
                f"{prefix}.nitrogen_kg_ha",
                nitrogen_max,
                errors,
            )
            irrigation = cls._parse_amount(
                raw_event.get("irrigation_cm"),
                f"{prefix}.irrigation_cm",
                irrigation_max,
                errors,
            )
            if parsed_month_day is not None and nitrogen is not None and irrigation is not None:
                events.append(
                    CalendarEvent(
                        name=name.strip(),
                        month_day=parsed_month_day,
                        nitrogen_kg_ha=nitrogen,
                        irrigation_cm=irrigation,
                        purpose=str(purpose),
                    )
                )

        if errors:
            raise IncompleteBaselineCalendarError(
                f"{source} is not executable:\n- " + "\n- ".join(errors)
            )
        return cls(
            events,
            nitrogen_max=nitrogen_max,
            irrigation_max=irrigation_max,
            decision_start=decision_start,
            window_days=window_days,
        )

    @staticmethod
    def _parse_month_day(
        value: Any, field: str, errors: list[str]
    ) -> str | None:
        if not isinstance(value, str) or _MONTH_DAY.fullmatch(value) is None:
            errors.append(f"{field} must use MM-DD format")
            return None
        try:
            datetime.strptime(f"2000-{value}", "%Y-%m-%d")
        except ValueError:
            errors.append(f"{field} is not a valid calendar date")
            return None
        return value

    @staticmethod
    def _parse_amount(
        value: Any,
        field: str,
        maximum: float,
        errors: list[str],
    ) -> float | None:
        if value is None:
            errors.append(f"{field} is blank; fill in an explicit number")
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{field} must be a finite non-negative number")
            return None
        numeric = float(value)
        if not math.isfinite(numeric) or numeric < 0:
            errors.append(f"{field} must be a finite non-negative number")
            return None
        if numeric > maximum:
            errors.append(f"{field}={numeric} exceeds per-window limit {maximum}")
            return None
        return numeric

    @staticmethod
    def _validate_events(
        events: Sequence[CalendarEvent],
        nitrogen_max: float,
        irrigation_max: float,
        decision_start: str,
        window_days: int,
    ) -> None:
        errors: list[str] = []
        seen: set[str] = set()
        previous: str | None = None
        for event in events:
            parsed = FixedCalendarPolicy._parse_month_day(
                event.month_day, f"event {event.name}.month_day", errors
            )
            if parsed is not None:
                if parsed in seen:
                    errors.append(f"event {event.name} has duplicate month_day {parsed}")
                if previous is not None and parsed <= previous:
                    errors.append(f"event {event.name} dates are not ascending")
                start = datetime.strptime(
                    f"2000-{decision_start}", "%Y-%m-%d"
                ).date()
                event_date = datetime.strptime(f"2000-{parsed}", "%Y-%m-%d").date()
                offset = (event_date - start).days
                if offset < 0 or offset % window_days:
                    errors.append(
                        f"event {event.name}.month_day={parsed} is not a {window_days}-day "
                        f"decision window from {decision_start}"
                    )
                seen.add(parsed)
                previous = parsed
            FixedCalendarPolicy._parse_amount(
                event.nitrogen_kg_ha,
                f"event {event.name}.nitrogen_kg_ha",
                nitrogen_max,
                errors,
            )
            FixedCalendarPolicy._parse_amount(
                event.irrigation_cm,
                f"event {event.name}.irrigation_cm",
                irrigation_max,
                errors,
            )
        if errors:
            raise IncompleteBaselineCalendarError("Fixed calendar is invalid:\n- " + "\n- ".join(errors))

    def reset(self) -> None:
        """Reset policy state before a new episode."""
        return None

    def action(self, observation: np.ndarray, *, info: Mapping[str, Any]) -> np.ndarray:
        del observation
        current_date = info.get("date")
        if isinstance(current_date, datetime):
            month_day = current_date.strftime("%m-%d")
        elif isinstance(current_date, date):
            month_day = current_date.strftime("%m-%d")
        elif isinstance(current_date, str):
            try:
                month_day = date.fromisoformat(current_date).strftime("%m-%d")
            except ValueError as exc:
                raise ValueError(
                    "RiceGym info['date'] must use YYYY-MM-DD format"
                ) from exc
        else:
            raise ValueError("RiceGym info['date'] is required for fixed-calendar policy")
        action = self._actions.get(month_day)
        if action is None:
            return np.zeros(2, dtype=np.float32)
        return action.copy()
