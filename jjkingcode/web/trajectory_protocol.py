"""Metadata-only trajectory contract shared by HTTP and the workbench."""
from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field

from .protocol import PublicModel


class TrajectoryModel(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)


class TrajectoryMetrics(TrajectoryModel):
    ttft_ms: float = Field(default=0, ge=0)
    decode_ms: float = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


class TrajectoryDetails(TrajectoryModel):
    exit_code: int | None = None


class TrajectoryRecord(TrajectoryModel):
    record_id: str = Field(max_length=200)
    index: int = Field(ge=1)
    lane: Literal[0, 1, 2]
    kind: Literal['system', 'user', 'context', 'message', 'tool', 'approval', 'compaction']
    turn: int = Field(ge=0)
    step: int = Field(ge=0)
    title: str = Field(max_length=256)
    summary: str = Field(max_length=256)
    started_at: float = Field(ge=0)
    duration_ms: float = Field(ge=0)
    is_error: bool = False
    approval_status: Literal['pending', 'granted', 'denied', 'expired'] | None = None
    metrics: TrajectoryMetrics | None = None
    details: TrajectoryDetails


class TrajectoryTurn(TrajectoryModel):
    turn: int = Field(ge=0)
    started_at: float = Field(ge=0)
    completed_at: float = Field(ge=0)
    records: list[TrajectoryRecord] = Field(max_length=5000)


class TrajectoryTokens(TrajectoryModel):
    input: int = Field(ge=0)
    output: int = Field(ge=0)
    reasoning: int = Field(ge=0)
    cache_read: int = Field(ge=0)


class TrajectoryApprovals(TrajectoryModel):
    total: int = Field(ge=0)
    pending: int = Field(ge=0)
    approved: int = Field(ge=0)
    rejected: int = Field(ge=0)


class TrajectoryStats(TrajectoryModel):
    total_duration_ms: float = Field(ge=0)
    total_turns: int = Field(ge=0)
    total_steps: int = Field(ge=0)
    total_tool_calls: int = Field(ge=0)
    tokens: TrajectoryTokens
    approvals: TrajectoryApprovals


class TrajectorySnapshot(TrajectoryModel):
    session_id: str = Field(max_length=160)
    created_at: float = Field(ge=0)
    status: Literal['empty', 'active', 'completed', 'cancelled', 'failed', 'awaiting_input',
                    'quota_paused', 'interrupted', 'unknown']
    recording_error: Literal['trace_limit_reached', 'trace_unavailable', 'invalid_trace_identity'] | None = None
    metadata_only: Literal[True] = True
    stats: TrajectoryStats
    turns: list[TrajectoryTurn] = Field(max_length=5000)
