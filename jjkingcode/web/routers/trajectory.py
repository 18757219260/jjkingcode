"""Deterministic execution trace and trajectory routes.

Provides endpoints for:
- GET /api/session/{id}/trace.jsonl (bounded, sanitized event ledger)
- GET /api/session/{id}/trajectory (3-lane metadata projection)
- POST /api/approvals/{id}/decide (decide a live native permission request)
- GET /api/approvals/pending (owned, unexpired audit records)
"""
from __future__ import annotations

import json
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, JsonValue, model_validator

from jjkingcode.web import db
from jjkingcode.web.protocol import Identifier, PublicModel
from jjkingcode.web.trajectory_protocol import TrajectorySnapshot
from jjkingcode.web.routers.context import owned_chat
from jjkingcode.web.security import require_user

router = APIRouter(tags=["trajectory"])


class ApprovalDecideReq(PublicModel):
    continuation_token: str = Field(min_length=1, max_length=128)
    outcome: Literal["allowed-once", "rejected"] = "allowed-once"
    modified_arguments: dict[str, JsonValue] | None = None
    comment: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def bounded_arguments(self):
        if self.modified_arguments is not None and len(json.dumps(self.modified_arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 64 * 1024:
            raise ValueError("Modified approval arguments exceed the byte budget")
        return self


@router.get("/api/session/{session_id}/trace.jsonl")
def get_session_trace_jsonl(
    session_id: Identifier,
    after_seq: int = Query(0, ge=0),
    limit: int = Query(1000, ge=1, le=5000),
    download: bool = Query(False),
    uid: int = Depends(require_user),
    request: Request = None,
):
    """Retrieve raw append-only .trace.jsonl events for a session."""
    chat = owned_chat(session_id, uid, request)
    tw = getattr(chat, "_trace_writer", None)
    if tw is None:
        raise HTTPException(404, detail="Session trace log not found")
    # Read through the same bounded sanitizer as the projection. Never stream
    # raw legacy records (which may contain private payloads or approval tokens).
    records = tw.read_all()
    if not records:
        raise HTTPException(404, detail="Session trace log not found")
    events = [record for record in records[1:] if record.get("seq", 0) > after_seq][:limit]
    lines = [json.dumps(record, ensure_ascii=False) + "\n" for record in [records[0], *events]]

    media_type = "application/x-ndjson; charset=utf-8"
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="session.trace.jsonl"'

    return StreamingResponse(iter(lines), media_type=media_type, headers=headers)


@router.get("/api/session/{session_id}/trajectory", response_model=TrajectorySnapshot)
def get_session_trajectory(
    session_id: Identifier,
    uid: int = Depends(require_user),
    request: Request = None,
    response: Response = None,
):
    """Retrieve 3-lane projected trajectory model (Lane 0: Input, Lane 1: Model, Lane 2: Tools)."""
    chat = owned_chat(session_id, uid, request)
    tw = getattr(chat, "_trace_writer", None)
    if tw is None:
        raise HTTPException(404, detail="Session trace log not found")
    if response is not None:
        response.headers["Cache-Control"] = "private, no-store"
    return tw.project_trajectory()


@router.get("/api/approvals/pending")
def list_pending_approvals(
    session_id: Optional[str] = Query(None),
    uid: int = Depends(require_user),
):
    """List pending human-in-the-loop approvals for the current user."""
    approvals = db.repo.list_pending_approvals(uid, session_id=session_id, status="pending")
    return {"approvals": approvals}


@router.post("/api/approvals/{approval_id}/decide")
def post_decide_approval(
    approval_id: Identifier,
    body: ApprovalDecideReq,
    uid: int = Depends(require_user),
    request: Request = None,
):
    """Consume one owned live decision; execution stays in the native Agent."""
    record = db.repo.get_pending_approval(approval_id, user_id=uid)
    if not record or record.get("continuation_token") != body.continuation_token:
        raise HTTPException(404, detail="Invalid or expired approval token")

    if record.get("status") != "pending" or record.get("expires_at", 0) < time.time():
        raise HTTPException(409, detail="Approval request has already been decided or has expired")

    chat = owned_chat(record["session_id"], uid, request)
    resumed = chat.resume_continuation(
        continuation_token=body.continuation_token,
        outcome=body.outcome,
        modified_arguments=body.modified_arguments,
        decided_by=f"user_{uid}",
        comment=body.comment,
    )

    if resumed is None:
        raise HTTPException(409, detail="Approval request is no longer live")

    return {
        "ok": True,
        "approval_id": approval_id,
        "outcome": body.outcome,
        "status": "decided",
    }
