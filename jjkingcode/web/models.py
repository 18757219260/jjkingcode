"""SQLAlchemy ORM models for the JjKingCode web UI.

Schema:
    users           — login accounts (bcrypt password hash)
    chat_sessions   — agent conversations (owned by a user)
    messages        — turn-by-turn message history within a session
    api_credentials — per-user provider API keys (stored opaquely; see notes)

All timestamps are stored as Unix epoch seconds (Float) so the DB layer stays
free of timezone gotchas; the UI converts to local time client-side.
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


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True,
                                          nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time,
                                              nullable=False)

    pending_approvals: Mapped[list["PendingApproval"]] = relationship(cascade="all, delete-orphan")
    sessions: Mapped[list["ChatSessionRow"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    credentials: Mapped[list["ApiCredential"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    runs: Mapped[list["WebRun"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Folder(Base):
    """User-scoped folder for grouping chat sessions (flat hierarchy)."""
    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_user_folder_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time,
                                              nullable=False)

    sessions: Mapped[list["ChatSessionRow"]] = relationship(
        back_populates="folder"
    )


class ChatSessionRow(Base):
    """Persistent metadata for a chat session.

    The runtime ChatSession (api.py) hydrates from this on demand and
    writes back when messages or config change.
    """
    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"),
                                          index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="New chat", nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time,
                                              nullable=False)
    last_active: Mapped[float] = mapped_column(Float, default=time.time,
                                               nullable=False, index=True)
    config_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    folder_id: Mapped[int | None] = mapped_column(
        ForeignKey("folders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    user: Mapped[User] = relationship(back_populates="sessions")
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


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    model_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_calls_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time,
                                              nullable=False)

    session: Mapped[ChatSessionRow] = relationship(back_populates="messages")


class WebRun(Base):
    """An observed native Agent turn, not a second job scheduler."""
    __tablename__ = "web_runs"
    __table_args__ = (Index("uq_web_run_request", "user_id", "session_id", "request_key", unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id"), index=True)
    skill_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    kind: Mapped[str] = mapped_column(String(24), default="agent", server_default="agent")
    workspace_layout: Mapped[str] = mapped_column(String(16), default="legacy", server_default="legacy")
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

    user: Mapped["User"] = relationship(back_populates="runs")
    user_interactions: Mapped[list["UserInteraction"]] = relationship(cascade="all, delete-orphan")
    session: Mapped["ChatSessionRow"] = relationship(back_populates="runs")
    events: Mapped[list["RunEvent"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="RunEvent.sequence"
    )
    artifacts: Mapped[list["Artifact"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class UserInteraction(Base):
    """Immutable input declaration and one owned, idempotent response."""
    __tablename__ = "web_user_interactions"
    __table_args__ = (UniqueConstraint("origin_run_id", "tool_call_key", name="uq_interaction_call"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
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
    run_id: Mapped[str] = mapped_column(ForeignKey("web_runs.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(40))
    data_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[float] = mapped_column(Float, default=time.time)

    run: Mapped["WebRun"] = relationship(back_populates="events")


class Artifact(Base):
    __tablename__ = "web_artifacts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("web_runs.id"), index=True)
    filename: Mapped[str] = mapped_column(String(240))
    content_type: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(32), default="download")
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_name: Mapped[str] = mapped_column(String(100), unique=True)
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
    """Per-user provider API key encrypted at rest via AES-256-GCM.

    Encryption uses an HKDF-SHA256 key derived from `web_secret` and binds
    `(user_id, provider)` as AAD (`enc:v1:` prefix); legacy plaintext rows are
    read transparently. Still restrict web.db file mode to 0600 in db.py.
    """
    __tablename__ = "api_credentials"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_user_provider"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"),
                                          nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, default=time.time,
                                              nullable=False)

    user: Mapped[User] = relationship(back_populates="credentials")


class UploadIntent(Base):
    """A resumable transfer, not an attachment until finalization succeeds."""
    __tablename__ = "web_upload_intents"
    __table_args__ = (UniqueConstraint("user_id", "request_key", name="uq_upload_request"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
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
    asset_id: Mapped[str] = mapped_column(String(36), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="uploading", index=True)
    error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, index=True)


class UploadPart(Base):
    __tablename__ = "web_upload_parts"

    intent_id: Mapped[str] = mapped_column(ForeignKey("web_upload_intents.id"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))


class MapPacket(Base):
    """An explicit map quote, indexed beside two immutable input assets."""
    __tablename__ = "web_map_packets"
    __table_args__ = (UniqueConstraint("user_id", "session_id", "request_key", name="uq_map_packet_request"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id"), index=True)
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
    """An owned immutable upload/input; independent of farming attachments."""
    __tablename__ = "web_data_assets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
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
        Index("ix_pending_approvals_user_session", "user_id", "session_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    continuation_token: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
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
