"""Versioned public Web transport contracts; native Agent events stay internal."""
from __future__ import annotations

import json
import time
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter
from .interaction_protocol import InteractionView

PROTOCOL_VERSION = "1.0.0"
Identifier = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9_-]+$")]
RequestKey = Annotated[str, Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
RunStatus = Literal["queued", "running", "waiting_approval", "stopping", "completed", "failed", "cancelled", "interrupted"]


class PublicModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True,
                              json_schema_serialization_defaults_required=True)


def _optional_extensions(schema: dict) -> None:
    # Additive fields remain optional for clients replaying older wire events.
    schema['required'] = [key for key in schema.get('required', [])
                          if key not in (
                              'budget', 'status', 'error_code', 'project_other_active_sessions',
                              'thinking', 'current_thinking', 'usage',
                              'cache_read_tokens', 'cache_write_tokens', 'message_id',
                              'image_tokens', 'audio_tokens', 'model_responses',
                          )]


def _optional_subagent(schema: dict) -> None:
    # Tool calls recorded before live sub-agent views omit this field.
    schema['required'] = [key for key in schema.get('required', []) if key != 'subagent']


class FileReference(PublicModel):
    kind: Literal["data", "artifact"]
    id: Identifier
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class MapContextRef(PublicModel):
    packet_id: Identifier
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SubagentStep(PublicModel):
    id: str
    name: str
    summary: str = ""
    status: Literal["running", "done", "denied", "stopped", "error"] = "running"


class SubagentView(PublicModel):
    """Bounded live view of a child agent started by one Agent tool call."""
    task_id: str
    name: str
    agent_type: str = "general-purpose"
    status: Literal["pending", "running", "completed", "failed", "cancelled"] = "pending"
    steps: list[SubagentStep] = Field(default_factory=list, max_length=200)
    hidden_steps: int = Field(default=0, ge=0)
    text: str = ""
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    turns: int = Field(default=0, ge=0)


class ToolCallView(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_subagent)
    name: str
    tool_call_id: str
    run_id: str | None = None
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    status: Literal["running", "done", "denied", "stopped", "error"] = "running"
    result: str = ""
    subagent: SubagentView | None = None


class TurnDoneData(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_extensions)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    image_tokens: int | None = Field(default=None, ge=0)
    audio_tokens: int | None = Field(default=None, ge=0)
    model_responses: int | None = Field(default=None, ge=0)
    message_id: str | None = None


class MessageView(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_extensions)
    id: str
    role: Literal["user", "assistant", "system"]
    content: str
    thinking: str = ""
    created_at: float | None = None
    tool_calls: list[ToolCallView] = Field(default_factory=list)
    usage: TurnDoneData | None = None


class PendingPermission(PublicModel):
    request_id: str
    description: str
    run_id: str | None = None
    session_id: str


class EmptyData(PublicModel):
    pass


class MessageData(PublicModel):
    message: MessageView
    request_key: str | None = None


class TextChunkData(PublicModel):
    text: str
    message_id: str


class ThinkingChunkData(PublicModel):
    text: str = ""


class ToolStartData(PublicModel):
    name: str
    tool_call_id: str
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    skill_name: str | None = None


class ActiveProjectSession(PublicModel):
    session_id: str
    title: str
    run_id: str | None = None


class ToolEndData(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_extensions)
    name: str
    tool_call_id: str
    result: str = ""
    permitted: bool
    status: Literal['success', 'error', 'denied', 'not_executed'] = 'success'
    error_code: str | None = None


class ToolStoppedData(PublicModel):
    name: str
    tool_call_id: str
    result: str = ""


class SubagentEventData(PublicModel):
    tool_call_id: str
    subagent: SubagentView


class PermissionRequestData(PendingPermission):
    pass


class PermissionResponseData(PublicModel):
    granted: bool
    request_id: str


class StatusData(PublicModel):
    state: Literal["running", "idle", "stopping", "stopped"]


class ErrorData(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_extensions)
    message: str
    code: str | None = None
    request_key: str | None = None
    delivery: Literal["rejected", "unknown"] = "unknown"


class RunStatusData(PublicModel):
    state: RunStatus
    message: str = ""
    skill_name: str | None = None


class RunWarningData(PublicModel):
    message: str


class ProcessExitData(PublicModel):
    tool_call_id: str
    exit_code: int | None = None
    reason: str
    termination_confirmed: bool
    output_truncated: bool = False


class ArtifactReadyData(PublicModel):
    artifact_id: str
    filename: str
    kind: str
    size_bytes: int
    tool_call_id: str = ""


class CommandResultData(PublicModel):
    command: str
    output: str


class MenuItem(PublicModel):
    label: str
    cmd: str


class InteractiveMenuData(PublicModel):
    title: str = "可选操作"
    items: list[MenuItem] = Field(default_factory=list)


class InputRequestData(PublicModel):
    prompt: str
    command: str = ""
    placeholder: str = ""
    request_id: str | None = None


class PromptAcceptedData(PublicModel):
    accepted: bool
    session_id: str
    request_key: str
    run_id: str | None = None
    busy: bool
    active_run_id: str | None = None
    run_status: RunStatus | None = None
    run_sequence: int = 0


class RunStateData(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_extensions)
    session_id: str
    run_id: str | None = None
    busy: bool = False
    pending_permission: PendingPermission | None = None
    event_stream: str
    event_cursor: int = Field(ge=0)
    replay_after: int = Field(default=0, ge=0)
    replay_truncated: bool = False
    run_status: RunStatus | None = None
    run_sequence: int = Field(default=0, ge=0)
    request_key: str | None = None
    project_other_active_sessions: list[ActiveProjectSession] = Field(default_factory=list)


class GatewayRefreshRequest(PublicModel):
    session_id: Identifier
    provider: Literal['requesty', 'runcrate']


class GatewayModelView(PublicModel):
    id: str = Field(min_length=1, max_length=256)
    context_window: int | None = None
    max_output_tokens: int | None = None
    image_input: bool | None = None
    with_tools: bool | None = None
    supports_reasoning: bool | None = None
    supported_efforts: list[str] | None = None
    source: Literal['gateway'] = 'gateway'


class GatewayCatalogue(PublicModel):
    provider: Literal['requesty', 'runcrate']
    models: list[GatewayModelView] = Field(max_length=5000)
    source: Literal['gateway'] = 'gateway'
    fetched_at: float
    cached: bool = False
    inference_verified: Literal[False] = False


class UiSnapshotData(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_extensions)
    session_id: str
    event_stream: str
    event_cursor: int = Field(ge=0)
    messages: list[MessageView]
    state: RunStateData
    tool_calls: list[ToolCallView] = Field(default_factory=list)
    current_output: str = ""
    current_thinking: str = ""
    current_message_id: str | None = None
    truncated: bool = False
    acknowledged_keys: list[str] = Field(default_factory=list)
    user_interactions: list[InteractionView] = Field(default_factory=list)


class WatermarkData(PublicModel):
    head_cursor: int = Field(ge=0)


class ActionResultData(PublicModel):
    action: Literal["approve", "stop"]
    ok: bool
    run_id: str | None
    request_id: str | None = None
    message: str = ""


class BaseServerEnvelope(PublicModel):
    version: Literal["1.0.0"] = PROTOCOL_VERSION
    ts: float = Field(default_factory=time.time)
    session_id: str
    event_stream: str
    event_cursor: int | None = Field(default=None, ge=0)
    run_id: str | None = None
    run_sequence: int | None = Field(default=None, ge=0)


class HistoryResetEvent(BaseServerEnvelope):
    type: Literal["history_reset"] = "history_reset"
    data: EmptyData


class MessageEvent(BaseServerEnvelope):
    type: Literal["message"] = "message"
    data: MessageData


class TextChunkEvent(BaseServerEnvelope):
    type: Literal["text_chunk"] = "text_chunk"
    data: TextChunkData


class ThinkingChunkEvent(BaseServerEnvelope):
    type: Literal["thinking_chunk"] = "thinking_chunk"
    data: ThinkingChunkData


class ToolStartEvent(BaseServerEnvelope):
    type: Literal["tool_start"] = "tool_start"
    data: ToolStartData


class ToolEndEvent(BaseServerEnvelope):
    type: Literal["tool_end"] = "tool_end"
    data: ToolEndData


class ToolStoppedEvent(BaseServerEnvelope):
    type: Literal["tool_stopped"] = "tool_stopped"
    data: ToolStoppedData


class SubagentEventEvent(BaseServerEnvelope):
    type: Literal["subagent_event"] = "subagent_event"
    data: SubagentEventData


class PermissionRequestEvent(BaseServerEnvelope):
    type: Literal["permission_request"] = "permission_request"
    data: PermissionRequestData


class PermissionResponseEvent(BaseServerEnvelope):
    type: Literal["permission_response"] = "permission_response"
    data: PermissionResponseData


class TurnDoneEvent(BaseServerEnvelope):
    type: Literal["turn_done"] = "turn_done"
    data: TurnDoneData


class StatusEvent(BaseServerEnvelope):
    type: Literal["status"] = "status"
    data: StatusData


class ErrorEvent(BaseServerEnvelope):
    type: Literal["error"] = "error"
    data: ErrorData


class RunStatusEvent(BaseServerEnvelope):
    type: Literal["run_status"] = "run_status"
    data: RunStatusData


class RunWarningEvent(BaseServerEnvelope):
    type: Literal["run_warning"] = "run_warning"
    data: RunWarningData


class ProcessExitEvent(BaseServerEnvelope):
    type: Literal["process_exit"] = "process_exit"
    data: ProcessExitData


class ArtifactReadyEvent(BaseServerEnvelope):
    type: Literal["artifact_ready"] = "artifact_ready"
    data: ArtifactReadyData


class CommandResultEvent(BaseServerEnvelope):
    type: Literal["command_result"] = "command_result"
    data: CommandResultData


class InteractiveMenuEvent(BaseServerEnvelope):
    type: Literal["interactive_menu"] = "interactive_menu"
    data: InteractiveMenuData


class InputRequestEvent(BaseServerEnvelope):
    type: Literal["input_request"] = "input_request"
    data: InputRequestData


class UserInteractionData(PublicModel):
    interaction: InteractionView


class UserInteractionEvent(BaseServerEnvelope):
    type: Literal["user_interaction"] = "user_interaction"
    data: UserInteractionData


class PromptAcceptedEvent(BaseServerEnvelope):
    type: Literal["prompt_accepted"] = "prompt_accepted"
    data: PromptAcceptedData


class RunStateEvent(BaseServerEnvelope):
    type: Literal["run_state"] = "run_state"
    data: RunStateData


class UiSnapshotEvent(BaseServerEnvelope):
    type: Literal["ui_snapshot"] = "ui_snapshot"
    data: UiSnapshotData


class WatermarkEvent(BaseServerEnvelope):
    type: Literal["watermark"] = "watermark"
    data: WatermarkData


class ActionResultEvent(BaseServerEnvelope):
    type: Literal["action_result"] = "action_result"
    data: ActionResultData


ServerEvent = Annotated[Union[
    HistoryResetEvent, MessageEvent, TextChunkEvent, ThinkingChunkEvent, ToolStartEvent, ToolEndEvent,
    ToolStoppedEvent, PermissionRequestEvent, PermissionResponseEvent,
    TurnDoneEvent, StatusEvent, ErrorEvent, RunStatusEvent, RunWarningEvent,
    ProcessExitEvent, ArtifactReadyEvent, CommandResultEvent, InteractiveMenuEvent,
    InputRequestEvent, PromptAcceptedEvent, RunStateEvent, UiSnapshotEvent,
    WatermarkEvent, ActionResultEvent, UserInteractionEvent, SubagentEventEvent,
], Field(discriminator="type")]
SERVER_EVENT = TypeAdapter(ServerEvent)


class ClientSubscribeCmd(PublicModel):
    type: Literal["subscribe"]
    session_id: Identifier
    csrf_token: str = Field(min_length=16, max_length=256)
    event_stream: str | None = None
    event_cursor: int = Field(default=0, ge=0)
    pending_request_keys: list[RequestKey] = Field(default_factory=list, max_length=128)


MAX_ATTACHMENT_IDS = 10
MAX_FILE_REFS = 20


class ClientPromptCmd(PublicModel):
    type: Literal["prompt"]
    session_id: Identifier
    prompt: str = Field(default="", max_length=32768)
    request_key: RequestKey
    attachment_ids: list[Identifier] = Field(default_factory=list, max_length=MAX_ATTACHMENT_IDS)
    file_refs: list[FileReference] = Field(default_factory=list, max_length=MAX_FILE_REFS)
    map_context: MapContextRef | None = None
    skill_name: str | None = Field(default=None, min_length=1, max_length=160)


class ClientApproveCmd(PublicModel):
    type: Literal["approve"]
    session_id: Identifier
    run_id: Identifier | None
    granted: bool
    request_id: Identifier


class ClientStopCmd(PublicModel):
    type: Literal["stop"]
    session_id: Identifier
    run_id: Identifier | None


class ClientPingCmd(PublicModel):
    type: Literal["ping"]
    session_id: Identifier


ClientCommand = Annotated[Union[
    ClientPromptCmd, ClientApproveCmd, ClientStopCmd, ClientPingCmd,
], Field(discriminator="type")]
CLIENT_COMMAND = TypeAdapter(ClientCommand)
CLIENT_MESSAGE = TypeAdapter(Annotated[Union[
    ClientSubscribeCmd, ClientPromptCmd, ClientApproveCmd, ClientStopCmd, ClientPingCmd,
], Field(discriminator="type")])


def parse_client_message(raw: str | bytes | dict):
    """Validate explicit commands; ownership and permissions remain server-side."""
    return CLIENT_MESSAGE.validate_python(json.loads(raw) if isinstance(raw, (str, bytes)) else raw)
