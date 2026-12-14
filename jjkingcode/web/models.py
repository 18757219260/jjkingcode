"""SQLAlchemy ORM models for the JjKingCode local single-user Web UI (v2).

Schema:
    schema_meta            — internal DB schema version marker
    projects               — local workspace directories registered in workbench
    folders                — project-scoped folders for grouping chat sessions
    chat_sessions          — agent conversations belonging to a project
    messages               — turn-by-turn message history within a session
    web_runs               — observed native agent / script runs
    web_user_interactions  — interactive AskUserQuestion records
    web_run_events         — per-run structured event stream
    web_artifacts          — published immutable output snapshots
    web_artifact_resources — child assets of a viz artifact
    api_credentials        — provider API keys encrypted at rest (global to local user)
    web_upload_intents     — resumable upload sessions
    web_upload_parts       — uploaded chunks
    web_map_packets        — map AOI/viewport packets
    web_data_assets        — uploaded/pinned immutable input assets
    web_pending_approvals     — approval audit records
    web_compaction_checkpoints — anchored context compaction checkpoints
"""
from __future__ import annotations

import time

try:
    from sqlalchemy import (
        Boolean, Float, ForeignKey, Index, Integer, String, Text,
        UniqueConstraint,
    )
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "SQLAlchemy is required for the web UI. "
        "Install it with: pip install 'jjkingcode[web]'"
    ) from exc


class Base(DeclarativeBase):
    pass


class SchemaMeta(Base):
    __tablename__ = "schema_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class Project(Base):
    """A registered local workspace folder."""
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    root_path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False)
    last_opened_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False, index=True)

    folders: Mapped[list["Folder"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    sessions: Mapped[list["ChatSessionRow"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class Folder(Base):
    """Project-scoped folder for grouping chat sessions (flat hierarchy)."""
    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_project_folder_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False)

    project: Mapped["Project"] = relationship(back_populates="folders")
    sessions: Mapped[list["ChatSessionRow"]] = relationship(back_populates="folder")


class ChatSessionRow(Base):
    """Persistent metadata for a chat session belonging to a Project."""
    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), default="New chat", nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False)
    last_active: Mapped[float] = mapped_column(Float, default=time.time, nullable=False, index=True)
    config_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    folder_id: Mapped[int | None] = mapped_column(
        ForeignKey("folders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    project: Mapped["Project"] = relationship(back_populates="sessions")
    folder: Mapped["Folder | None"] = relationship(back_populates="sessions")
    messages: Mapped[list["Message"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="Message.id",
    )
    runs: Mapped[list["WebRun"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    map_packets: Mapped[list["MapPacket"]] = relationship(cascade="all, delete-orphan")
    user_interactions: Mapped[list["UserInteraction"]] = relationship(cascade="all, delete-orphan")
    pending_approvals: Mapped[list["PendingApproval"]] = relationship(cascade="all, delete-orphan")
    turn_checkpoints: Mapped[list["WebTurnCheckpoint"]] = relationship(
        cascade="all, delete-orphan", order_by="WebTurnCheckpoint.id"
    )
    compaction_checkpoints: Mapped[list["WebCompactionCheckpoint"]] = relationship(
        cascade="all, delete-orphan", order_by="WebCompactionCheckpoint.id"
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    thinking: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_calls_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False)

    session: Mapped[ChatSessionRow] = relationship(back_populates="messages")


class WebRun(Base):
    """An observed native Agent turn, not a second job scheduler."""
    __tablename__ = "web_runs"
    __table_args__ = (Index("uq_web_run_request", "session_id", "request_key", unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True
    )
    skill_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    kind: Mapped[str] = mapped_column(String(24), default="agent", server_default="agent")
    workspace_layout: Mapped[str] = mapped_column(String(16), default="project", server_default="project")
    parent_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    request_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    termination_confirmed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    sequence: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time)
    finished_at: Mapped[float | None] = mapped_column(Float, nullable=True)

    user_interactions: Mapped[list["UserInteraction"]] = relationship(cascade="all, delete-orphan")
    session: Mapped["ChatSessionRow"] = relationship(back_populates="runs")
    events: Mapped[list["RunEvent"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="RunEvent.sequence"
    )
    artifacts: Mapped[list["Artifact"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class UserInteraction(Base):
    """Immutable input declaration and one idempotent response."""
    __tablename__ = "web_user_interactions"
    __table_args__ = (UniqueConstraint("origin_run_id", "tool_call_key", name="uq_interaction_call"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True)
    origin_run_id: Mapped[str] = mapped_column(ForeignKey("web_runs.id", ondelete="CASCADE"), index=True)
    tool_call_key: Mapped[str] = mapped_column(String(64))
    tool_call_id: Mapped[str] = mapped_column(String(200))
    tool_path_json: Mapped[str] = mapped_column(Text)
    skill_context_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    question: Mapped[str] = mapped_column(Text)
    schema_json: Mapped[str] = mapped_column(Text)
    schema_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    values_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_request_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    response_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    response_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    expires_at: Mapped[float] = mapped_column(Float)


class RunEvent(Base):
    __tablename__ = "web_run_events"
    __table_args__ = (UniqueConstraint("run_id", "sequence", name="uq_run_event_sequence"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("web_runs.id", ondelete="CASCADE"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(40))
    data_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[float] = mapped_column(Float, default=time.time)

    run: Mapped["WebRun"] = relationship(back_populates="events")


class Artifact(Base):
    __tablename__ = "web_artifacts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("web_runs.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(240))
    content_type: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(32), default="download")
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_name: Mapped[str] = mapped_column(String(100), unique=True)
    scope_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[float] = mapped_column(Float, default=time.time)

    run: Mapped["WebRun"] = relationship(back_populates="artifacts")
    resources: Mapped[list["ArtifactResource"]] = relationship(cascade="all, delete-orphan")


class ArtifactResource(Base):
    """A frozen file owned through its parent visualization artifact."""
    __tablename__ = "web_artifact_resources"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("web_artifacts.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(240))
    content_type: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(32))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_name: Mapped[str] = mapped_column(String(100), unique=True)


class ApiCredential(Base):
    """Local provider API key encrypted at rest via AES-256-GCM."""
    __tablename__ = "api_credentials"
    __table_args__ = (
        UniqueConstraint("provider", name="uq_provider"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False)


class UploadIntent(Base):
    """A resumable transfer, not an attachment until finalization succeeds."""
    __tablename__ = "web_upload_intents"
    __table_args__ = (UniqueConstraint("request_key", name="uq_upload_request"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(160), index=True)
    request_key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    filename: Mapped[str] = mapped_column(String(240))
    content_type: Mapped[str] = mapped_column(String(160))
    size_bytes: Mapped[int] = mapped_column(Integer)
    expected_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_hashes_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_size: Mapped[int] = mapped_column(Integer)
    chunk_count: Mapped[int] = mapped_column(Integer)
    asset_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(16), default="uploading", index=True)
    error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, index=True)


class UploadPart(Base):
    __tablename__ = "web_upload_parts"

    intent_id: Mapped[str] = mapped_column(ForeignKey("web_upload_intents.id", ondelete="CASCADE"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))


class MapPacket(Base):
    """An explicit map quote, indexed beside two immutable input assets."""
    __tablename__ = "web_map_packets"
    __table_args__ = (UniqueConstraint("session_id", "request_key", name="uq_map_packet_request"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True)
    request_key: Mapped[str] = mapped_column(String(128))
    sha256: Mapped[str] = mapped_column(String(64))
    aoi_asset_id: Mapped[str] = mapped_column(String(32))
    aoi_sha256: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(100))
    feature_count: Mapped[int] = mapped_column(Integer)
    vertex_count: Mapped[int] = mapped_column(Integer)
    size_bytes: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class DataAsset(Base):
    """An immutable upload/input asset; independent of farming attachments."""
    __tablename__ = "web_data_assets"
    __table_args__ = (
        Index("ix_web_data_assets_session_scope", "session_id", "scope"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(160), index=True)
    filename: Mapped[str] = mapped_column(String(240))
    content_type: Mapped[str] = mapped_column(String(160))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    scope: Mapped[str] = mapped_column(String(16), default="upload")
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class PendingApproval(Base):
    """Approval audit/index row; only a live native request can authorize execution."""
    __tablename__ = "web_pending_approvals"
    __table_args__ = (
        UniqueConstraint("continuation_token", name="uq_pending_approval_token"),
        Index("ix_pending_approvals_session", "session_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    continuation_token: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    turn: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    step: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    call_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    arguments_json: Mapped[str] = mapped_column(Text, nullable=False)
    modified_arguments_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    reason: Mapped[str] = mapped_column(Text, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(32), default="high")
    policy: Mapped[str] = mapped_column(String(32), default="ask")
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)

    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    decided_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class WebTurnCheckpoint(Base):
    """Per-user-turn workspace and agri state checkpoint for rollback."""
    __tablename__ = "web_turn_checkpoints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_message_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    prompt_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    workspace_root: Mapped[str] = mapped_column(Text, default="", nullable=False)
    workspace_layout: Mapped[str] = mapped_column(String(16), default="project", nullable=False)
    started_at: Mapped[float] = mapped_column(Float, nullable=False)
    finished_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    file_changes_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    pre_draft_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    agri_record_ids_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    scan_truncated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class WebCompactionCheckpoint(Base):
    """Anchored context compaction snapshot for session recovery and rollback."""
    __tablename__ = "web_compaction_checkpoints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    anchor_message_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    messages_json: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), default="auto", nullable=False)
    focus: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False)


class WebPreference(Base):
    """Persistent Web UI preferences (e.g., last-selected default model)."""
    __tablename__ = "web_preferences"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, nullable=False)
