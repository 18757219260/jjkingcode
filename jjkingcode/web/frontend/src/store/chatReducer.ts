import type {
  ClientPromptCmd, MessageView, PendingPermission, RunStateData,
  RunStatusData, ServerEvent, ToolCallView, TurnDoneData,
  InteractiveMenuData, InputRequestData, InteractionView, InteractionResponse, BudgetView,
} from '@/generated/protocol';

export type ChatMessage = MessageView & { thinking?: string };
export type ToolCallItem = ToolCallView;
export type { PendingPermission } from '@/generated/protocol';
export type RunStatus = RunStatusData['state'];
export type Delivery = 'sending' | 'unknown' | 'rejected';
export type PendingPrompt = {
  command: ClientPromptCmd;
  draft: string;
  displayText: string;
  delivery: Delivery;
  echoed: boolean;
};

export type Interaction = { id: string; submitted: boolean } & (
  { kind: 'menu'; data: InteractiveMenuData } | { kind: 'input'; data: InputRequestData }
);

export type InputDraft = Record<string, string | number | boolean | string[]>;
export type InteractionReply = {
  values: InputDraft;
  delivery: 'draft' | 'submitting' | 'unknown' | 'rejected';
  attempt?: InteractionResponse;
  error?: string;
};

export interface SessionView {
  connected: boolean;
  ready: boolean;
  error: string | null;
  eventStream: string | null;
  eventCursor: number;
  state: RunStateData | null;
  messages: ChatMessage[];
  streamingContent: string;
  streamingMessageId: string | null;
  streamingThinking: string;
  toolCalls: ToolCallItem[];
  pendingPermission: PendingPermission | null;
  approvalSubmitting: string | null;
  stopSubmitting: boolean;
  activeSkill: string | null;
  draft: string;
  guideVisible: boolean;
  notices: string[];
  interactions: Interaction[];
  userInteractions: InteractionView[];
  interactionReplies: Record<string, InteractionReply>;
  outbox: Record<string, PendingPrompt>;
  receipts: Record<string, 'accepted' | 'rejected'>;
  terminalRuns: Record<string, true>;
  runSequences: Record<string, number>;
  resourceVersion: number;
  usage: TurnDoneData | null;
  budget: BudgetView | null;
}

export const terminalStatuses = new Set<RunStatus>([
  'completed', 'failed', 'cancelled', 'interrupted',
]);

export function emptySession(): SessionView {
  return {
    connected: false, ready: false, error: null, eventStream: null, eventCursor: 0,
    state: null, messages: [], streamingContent: '', streamingMessageId: null,
    streamingThinking: '', toolCalls: [], pendingPermission: null,
    approvalSubmitting: null, stopSubmitting: false, activeSkill: null,
    draft: '', guideVisible: false, notices: [], interactions: [], userInteractions: [], interactionReplies: {}, outbox: {}, receipts: {}, terminalRuns: {},
    runSequences: {}, resourceVersion: 0, usage: null, budget: null,
  };
}

export function isBusy(view: SessionView): boolean {
  return !!view.state?.busy && (!view.state.run_status || !terminalStatuses.has(view.state.run_status));
}

function stateFor(event: ServerEvent): RunStateData {
  return {
    session_id: event.session_id, run_id: event.run_id, busy: true,
    pending_permission: null, event_stream: event.event_stream,
    event_cursor: event.event_cursor ?? 0, replay_after: 0, replay_truncated: false,
    run_status: null, run_sequence: event.run_sequence ?? 0, request_key: null,
  };
}

function notice(view: SessionView, message: string): SessionView {
  return { ...view, notices: [...view.notices, message].slice(-20) };
}

function upsert(messages: ChatMessage[], message: ChatMessage): ChatMessage[] {
  const index = messages.findIndex((item) => item.id === message.id);
  if (index < 0) return [...messages, message];
  return messages.map((item, position) => position === index ? message : item);
}

function rememberTerminal(runs: Record<string, true>, id: string): Record<string, true> {
  return Object.fromEntries([...Object.entries(runs), [id, true] as const].slice(-200));
}

export function applyUserInteraction(view: SessionView, interaction: InteractionView): SessionView {
  const previous = view.userInteractions.find((item) => item.interaction_id === interaction.interaction_id);
  // An older pending projection must not reopen an already consumed card.
  if (previous && previous.status !== 'pending' && interaction.status === 'pending') return view;
  const userInteractions = [...view.userInteractions.filter((item) => item.interaction_id !== interaction.interaction_id),
    { ...interaction, values: null }].sort((a, b) => a.created_at - b.created_at).slice(-20);
  const interactionReplies = { ...view.interactionReplies };
  const reply = interactionReplies[interaction.interaction_id];
  if (interaction.status !== 'pending' && reply?.attempt?.request_key === interaction.response_request_key) {
    delete interactionReplies[interaction.interaction_id];
  }
  const retained = new Set(userInteractions.map((item) => item.interaction_id));
  for (const id of Object.keys(interactionReplies)) if (!retained.has(id)) delete interactionReplies[id];
  return { ...view, userInteractions, interactionReplies };
}

export function receiveEvent(previous: SessionView, event: ServerEvent): SessionView {
  if (event.type === 'ui_snapshot') {
    if (event.event_cursor === null) throw new Error('Snapshot has no watermark');
    if (previous.ready && previous.eventStream === event.event_stream && event.event_cursor <= previous.eventCursor) {
      if (event.event_cursor < previous.eventCursor) return previous;
      const snapshot = event.data;
      const hasNewAck = snapshot.acknowledged_keys.some((key) => key in previous.outbox);
      if (!hasNewAck && JSON.stringify(snapshot.user_interactions) === JSON.stringify(previous.userInteractions)
          && JSON.stringify(snapshot.budget ?? null) === JSON.stringify(previous.budget)
          && snapshot.state.run_status === previous.state?.run_status && snapshot.state.busy === previous.state?.busy && snapshot.state.run_id === previous.state?.run_id) {
        return previous;
      }
    }
    const snapshot = event.data;
    const outbox = { ...previous.outbox };
    const receipts = { ...previous.receipts };
    let activeSkill = previous.activeSkill;
    for (const key of snapshot.acknowledged_keys) {
      receipts[key] = 'accepted';
      if (outbox[key]?.command.skill_name === activeSkill) activeSkill = null;
      delete outbox[key];
    }
    const state = snapshot.state;
    const rid = state.run_id;
    const declared = snapshot.user_interactions ?? [];
    const ids = new Set(declared.map((item) => item.interaction_id));
    const restored = declared.reduce(applyUserInteraction, {
      ...previous, userInteractions: previous.userInteractions.filter((item) => ids.has(item.interaction_id)),
      interactionReplies: Object.fromEntries(Object.entries(previous.interactionReplies).filter(([id]) => ids.has(id))),
    });
    return {
      ...restored, ready: true, error: null,
      eventStream: event.event_stream, eventCursor: event.event_cursor,
      messages: snapshot.messages, streamingContent: snapshot.current_output,
      streamingMessageId: snapshot.current_message_id, streamingThinking: '',
      toolCalls: snapshot.tool_calls, pendingPermission: state.pending_permission,
      budget: snapshot.budget ?? null,
      approvalSubmitting: state.pending_permission?.request_id === previous.approvalSubmitting
        ? previous.approvalSubmitting : null,
      state, stopSubmitting: false, outbox, activeSkill,
      receipts: Object.fromEntries(Object.entries(receipts).slice(-256)),
      guideVisible: snapshot.acknowledged_keys.length ? false : previous.guideVisible,
      terminalRuns: rid && state.run_status && terminalStatuses.has(state.run_status)
        ? rememberTerminal(previous.terminalRuns, rid) : previous.terminalRuns,
      runSequences: rid ? { ...previous.runSequences, [rid]: state.run_sequence } : previous.runSequences,
      notices: snapshot.truncated
        ? [...previous.notices, '部分实时输出超出保留窗口；请以最终历史和运行日志为准。'].slice(-20)
        : previous.notices,
    };
  }
  if (!previous.ready) throw new Error('Incremental event arrived before snapshot');
  if (event.type === 'watermark') {
    if (event.data.head_cursor > previous.eventCursor) throw new Error('Event stream has a gap');
    return previous;
  }
  let view = previous;
  if (event.event_cursor !== null) {
    if (event.event_stream !== previous.eventStream) throw new Error('Runtime instance changed');
    if (event.event_cursor <= previous.eventCursor) return previous;
    if (event.event_cursor !== previous.eventCursor + 1) throw new Error('Event stream has a gap');
    view = { ...view, eventCursor: event.event_cursor };
  }
  const rid = event.run_id;
  if (rid && event.run_sequence !== null) {
    if (event.run_sequence < (view.runSequences[rid] ?? 0)) return view;
    view = { ...view, runSequences: { ...view.runSequences, [rid]: event.run_sequence } };
  }
  const startsRun = rid && !view.terminalRuns[rid] && view.state?.run_id !== rid && (
    (event.type === 'message' && event.data.message.role === 'user') ||
    (event.type === 'run_status' && !terminalStatuses.has(event.data.state))
  );
  if (startsRun) {
    view = {
      ...view, state: stateFor(event), toolCalls: [], pendingPermission: null,
      streamingContent: '', streamingMessageId: null, streamingThinking: '', usage: null,
    };
  }
  switch (event.type) {
    case 'history_reset':
      return { ...view, messages: [], streamingContent: '', streamingMessageId: null,
        streamingThinking: '', toolCalls: [], pendingPermission: null, approvalSubmitting: null,
        interactions: [], userInteractions: [], interactionReplies: {}, notices: [], usage: null };
    case 'message': {
      const message = event.data.message;
      const outbox = { ...view.outbox };
      const key = event.data.request_key;
      if (key && outbox[key]) outbox[key] = { ...outbox[key], echoed: true };
      const answer = message.role === 'assistant';
      return {
        ...view, outbox,
        messages: upsert(view.messages, answer && view.streamingThinking
          ? { ...message, thinking: view.streamingThinking } : message),
        streamingContent: answer && message.id === view.streamingMessageId ? '' : view.streamingContent,
      };
    }
    case 'text_chunk':
      if ((rid && view.terminalRuns[rid]) || view.messages.some((message) => message.id === event.data.message_id)) {
        return view;
      }
      return {
        ...view, streamingMessageId: event.data.message_id,
        streamingContent: (view.streamingMessageId === event.data.message_id ? view.streamingContent : '') + event.data.text,
      };
    case 'thinking_chunk':
      return { ...view, streamingThinking: event.data.text };
    case 'tool_start': {
      const item: ToolCallView = { ...event.data, run_id: event.run_id, status: 'running', result: '' };
      return { ...view, toolCalls: [...view.toolCalls.filter((tool) => tool.tool_call_id !== item.tool_call_id), item] };
    }
    case 'tool_end': {
      const call = event.data;
      let next = {
        ...view,
        toolCalls: view.toolCalls.map((tool) => tool.tool_call_id === call.tool_call_id
          ? { ...tool, status: call.status === 'error' ? 'error' as const
            : call.status === 'not_executed' ? 'stopped' as const
            : call.status === 'denied' || !call.permitted ? 'denied' as const : 'done' as const,
            result: call.result } : tool),
      };
      if (call.name === 'AgriCommit' && call.permitted) {
        try {
          if (JSON.parse(call.result).status === 'saved') next = { ...next, resourceVersion: next.resourceVersion + 1 };
        } catch { /* Non-JSON tool output is still shown as plain text. */ }
      }
      return next;
    }
    case 'tool_stopped':
      return {
        ...view,
        toolCalls: view.toolCalls.map((tool) => tool.tool_call_id === event.data.tool_call_id
          ? { ...tool, status: 'stopped', result: event.data.result } : tool),
      };
    case 'permission_request':
      return { ...view, pendingPermission: event.data, approvalSubmitting: null };
    case 'permission_response':
      return view.pendingPermission?.request_id === event.data.request_id
        ? { ...view, pendingPermission: null, approvalSubmitting: null } : view;
    case 'run_status': {
      if (!rid) throw new Error('Run status has no run identity');
      if (view.terminalRuns[rid]) return view;
      const done = terminalStatuses.has(event.data.state);
      const current = view.state ?? stateFor(event);
      return {
        ...view,
        state: current.run_id === rid ? {
          ...current, run_status: event.data.state, run_sequence: event.run_sequence ?? current.run_sequence,
          busy: !done,
        } : current,
        terminalRuns: done ? rememberTerminal(view.terminalRuns, rid) : view.terminalRuns,
        pendingPermission: done && view.pendingPermission?.run_id === rid ? null : view.pendingPermission,
        stopSubmitting: done ? false : view.stopSubmitting,
        resourceVersion: done ? view.resourceVersion + 1 : view.resourceVersion,
      };
    }
    case 'status': {
      if (rid && view.terminalRuns[rid]) return view;
      const current = view.state ?? stateFor(event);
      if (event.data.state === 'stopped') return view;
      const idle = event.data.state === 'idle';
      return {
        ...view,
        state: { ...current, run_id: rid ?? (idle ? current.run_id : null), busy: !idle,
          run_status: event.data.state === 'stopping' ? 'stopping' : current.run_status },
        stopSubmitting: idle ? false : view.stopSubmitting,
      };
    }
    case 'prompt_accepted': {
      const { request_key: key, accepted } = event.data;
      const pending = view.outbox[key];
      if (!pending) return view;
      const outbox = { ...view.outbox };
      if (accepted) delete outbox[key];
      else outbox[key] = { ...pending, delivery: 'rejected' };
      return {
        ...view, outbox,
        receipts: { ...view.receipts, [key]: accepted ? 'accepted' : 'rejected' },
        activeSkill: accepted && view.activeSkill === pending.command.skill_name ? null : view.activeSkill,
        guideVisible: accepted ? false : view.guideVisible,
        draft: !accepted && !view.draft ? pending.draft : view.draft,
        notices: accepted ? view.notices : [...view.notices, '此会话已有活动任务，本条消息未重复执行。'].slice(-20),
      };
    }
    case 'action_result': {
      const next = event.data.ok ? view : notice(view, event.data.message);
      return {
        ...next,
        approvalSubmitting: event.data.action === 'approve' && !event.data.ok ? null : next.approvalSubmitting,
        stopSubmitting: event.data.action === 'stop' && !event.data.ok ? false : next.stopSubmitting,
      };
    }
    case 'turn_done':
      return { ...view, usage: event.data, budget: event.data.budget ?? view.budget, resourceVersion: view.resourceVersion + 1 };
    case 'artifact_ready':
    case 'process_exit':
      return { ...view, resourceVersion: view.resourceVersion + 1 };
    case 'run_warning':
      return notice(view, event.data.message);
    case 'error': {
      const next = notice({ ...view, budget: event.data.budget ?? view.budget }, event.data.message);
      const key = event.data.request_key;
      const pending = key ? next.outbox[key] : undefined;
      return pending && key ? {
        ...next, draft: next.draft || pending.draft,
        outbox: { ...next.outbox, [key]: { ...pending, delivery: event.data.delivery } },
      } : next;
    }
    case 'command_result': {
      const previous = view.messages.at(-1);
      const alreadyShown = previous?.role !== 'user' && previous?.content === event.data.output;
      return { ...view, resourceVersion: view.resourceVersion + 1,
        messages: alreadyShown ? view.messages : [...view.messages, {
          id: `command:${event.event_stream}:${event.event_cursor ?? event.ts}`,
          role: 'system', content: event.data.output, created_at: event.ts, tool_calls: [],
        }] };
    }
    case 'run_state':
      return view;
    case 'user_interaction':
      if (event.data.interaction.session_id !== event.session_id) throw new Error('交互不属于当前会话。');
      return applyUserInteraction(view, event.data.interaction);
    case 'interactive_menu':
      return { ...view, interactions: [...view.interactions, {
        id: `${event.event_stream}:${event.event_cursor}`, submitted: false,
        kind: 'menu' as const, data: event.data,
      }].slice(-20) };
    case 'input_request':
      return { ...view, interactions: [...view.interactions, {
        id: `${event.event_stream}:${event.event_cursor}`, submitted: false,
        kind: 'input' as const, data: event.data,
      }].slice(-20) };
    default:
      return view;
  }
}
