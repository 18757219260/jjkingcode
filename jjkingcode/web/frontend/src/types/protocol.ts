/**
 * Strict TypeScript discriminated union definitions matching protocol.py (v1.0.0).
 */

export const PROTOCOL_VERSION = '1.0.0' as const;

export interface BaseServerEnvelope {
  version?: string;
  ts?: number;
  session_id?: string;
  event_stream?: string;
  event_cursor?: number;
  run_id?: string;
  run_sequence?: number;
}

export interface TextChunkEvent extends BaseServerEnvelope {
  type: 'text_chunk';
  data: { text: string };
}

export interface ThinkingChunkEvent extends BaseServerEnvelope {
  type: 'thinking_chunk';
  data: { text: string };
}

export interface ToolStartEvent extends BaseServerEnvelope {
  type: 'tool_start';
  data: {
    name: string;
    tool_call_id: string;
    inputs: Record<string, any>;
    skill_name?: string;
  };
}

export interface ToolEndEvent extends BaseServerEnvelope {
  type: 'tool_end';
  data: {
    name: string;
    tool_call_id?: string;
    result?: string;
    error?: boolean;
  };
}

export interface ToolStoppedEvent extends BaseServerEnvelope {
  type: 'tool_stopped';
  data: {
    name: string;
    tool_call_id?: string;
    reason: string;
  };
}

export interface PermissionRequestEvent extends BaseServerEnvelope {
  type: 'permission_request';
  data: {
    request_id: string;
    tool_name: string;
    action?: string;
    description?: string;
  };
}

export interface PermissionResponseEvent extends BaseServerEnvelope {
  type: 'permission_response';
  data: {
    granted: boolean;
    request_id: string;
  };
}

export interface TurnDoneEvent extends BaseServerEnvelope {
  type: 'turn_done';
  data: {
    turn_id?: string;
    input_tokens?: number;
    output_tokens?: number;
  };
}

export interface StatusEvent extends BaseServerEnvelope {
  type: 'status';
  data: {
    state: string;
    message?: string;
  };
}

export interface ErrorEvent extends BaseServerEnvelope {
  type: 'error';
  data: {
    message: string;
    code?: string;
    details?: Record<string, any>;
  };
}

export interface RunStatusEvent extends BaseServerEnvelope {
  type: 'run_status';
  data: {
    state: string;
    message?: string;
    run_sequence?: number;
    skill_name?: string;
  };
}

export interface RunWarningEvent extends BaseServerEnvelope {
  type: 'run_warning';
  data: {
    message: string;
  };
}

export interface ProcessExitEvent extends BaseServerEnvelope {
  type: 'process_exit';
  data: {
    tool_call_id?: string;
    exit_code?: number;
  };
}

export interface ArtifactReadyEvent extends BaseServerEnvelope {
  type: 'artifact_ready';
  data: {
    artifact_id: string;
    title?: string;
    type?: string;
  };
}

export interface CommandResultEvent extends BaseServerEnvelope {
  type: 'command_result';
  data: {
    command?: string;
    output?: string;
  };
}

export interface PromptAcceptedEvent extends BaseServerEnvelope {
  type: 'prompt_accepted';
  data: {
    accepted: boolean;
    session_id: string;
    request_key?: string;
    run_id?: string;
    busy: boolean;
    active_run_id?: string;
    run_status?: string;
    run_sequence: number;
  };
}

export interface RunStateEvent extends BaseServerEnvelope {
  type: 'run_state';
  data: {
    session_id: string;
    run_id?: string;
    busy: boolean;
    run_status?: string;
    run_sequence: number;
    event_stream?: string;
    event_cursor: number;
    replay_after: number;
    replay_truncated: boolean;
    pending_permission?: any;
    request_key?: string;
  };
}

export interface UiSnapshotData {
  session_id: string;
  event_stream: string;
  event_cursor: number;
  messages: Array<{
    role: 'user' | 'assistant' | 'system';
    content: string;
    thinking?: string;
    created_at?: number;
    model?: string;
    tool_calls?: any[];
  }>;
  active_run?: {
    run_id: string;
    status: string;
    sequence?: number;
    skill_name?: string;
  } | null;
  pending_permission?: {
    request_id: string;
    tool_name: string;
    description?: string;
    action?: string;
  } | null;
  tool_calls: Array<{
    id: string;
    name: string;
    inputs?: any;
    result?: string;
    error?: boolean;
    done?: boolean;
    stopped?: boolean;
  }>;
  current_output: string;
  truncated: boolean;
  artifacts: Array<{
    id: string;
    type: string;
    title?: string;
    path?: string;
  }>;
}

export interface UiSnapshotEvent extends BaseServerEnvelope {
  type: 'ui_snapshot';
  data: UiSnapshotData;
}

export type ServerEvent =
  | TextChunkEvent
  | ThinkingChunkEvent
  | ToolStartEvent
  | ToolEndEvent
  | ToolStoppedEvent
  | PermissionRequestEvent
  | PermissionResponseEvent
  | TurnDoneEvent
  | StatusEvent
  | ErrorEvent
  | RunStatusEvent
  | RunWarningEvent
  | ProcessExitEvent
  | ArtifactReadyEvent
  | CommandResultEvent
  | PromptAcceptedEvent
  | RunStateEvent
  | UiSnapshotEvent;

export interface ClientSubscribeCmd {
  type: 'subscribe';
  session_id: string;
  event_stream?: string;
  event_cursor?: number;
}

export interface ClientPromptCmd {
  type: 'prompt';
  prompt: string;
  request_key?: string;
  attachment_ids?: string[];
  skill_name?: string;
}

export interface ClientApproveCmd {
  type: 'approve';
  granted: boolean;
  request_id: string;
}

export interface ClientStopCmd {
  type: 'stop';
  run_id?: string;
}

export interface ClientPingCmd {
  type: 'ping';
}

export type ClientCommand =
  | ClientSubscribeCmd
  | ClientPromptCmd
  | ClientApproveCmd
  | ClientStopCmd
  | ClientPingCmd;
