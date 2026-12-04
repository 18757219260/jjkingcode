import { describe, expect, it } from 'vitest';
import type { InteractionView, ServerEvent, UiSnapshotData } from '@/generated/protocol';
import { emptySession, receiveEvent } from './chatReducer';

function frame<T extends ServerEvent['type']>(type: T, data: Extract<ServerEvent, { type: T }>['data'], cursor: number | null, runId: string | null = 'run-1') {
  return { version: '1.0.0', type, data, ts: 1, session_id: 'session-1', event_stream: 'stream-1',
    event_cursor: cursor, run_id: runId, run_sequence: null } as Extract<ServerEvent, { type: T }>;
}
function initial(output = '') {
  const snapshot: UiSnapshotData = { session_id: 'session-1', event_stream: 'stream-1', event_cursor: 0,
    messages: [], tool_calls: [], user_interactions: [], current_output: output, current_message_id: 'run-1:assistant', truncated: false, acknowledged_keys: [],
    state: { session_id: 'session-1', event_stream: 'stream-1', event_cursor: 0, run_id: 'run-1', busy: true,
      run_status: 'running', run_sequence: 0, replay_after: 0, replay_truncated: false, pending_permission: null, request_key: null } };
  return receiveEvent(emptySession(), frame('ui_snapshot', snapshot, 0));
}

describe('ordered public chat projection', () => {
  it('ignores an already consumed text delta', () => {
    const delta = frame('text_chunk', { text: 'A', message_id: 'run-1:assistant' }, 1);
    const view = receiveEvent(initial(), delta);
    expect(receiveEvent(view, delta).streamingContent).toBe('A');
  });
  it('rejects gaps and runtime changes instead of silently mixing output', () => {
    const delta = frame('text_chunk', { text: 'A', message_id: 'run-1:assistant' }, 2);
    expect(() => receiveEvent(initial(), delta)).toThrow('遗漏');
    expect(() => receiveEvent(initial(), { ...delta, event_stream: 'new-instance', event_cursor: 1 })).toThrow('服务已重启');
  });
  it('replaces a live answer with its persisted message, without duplicate text', () => {
    const view = receiveEvent(initial('saved answer'), frame('message', { request_key: null,
      message: { id: 'run-1:assistant', role: 'assistant', content: 'saved answer', created_at: 1, tool_calls: [] } }, 1));
    expect(view.messages).toHaveLength(1);
    expect(view.streamingContent).toBe('');
    expect(view.messages[0].content).toBe('saved answer');
  });
  it('cannot resurrect a terminal run with a late running event', () => {
    const done = receiveEvent(initial(), frame('run_status', { state: 'completed', message: '', skill_name: null }, 1));
    const late = receiveEvent(done, frame('run_status', { state: 'running', message: '', skill_name: null }, 2));
    expect(late.state?.run_status).toBe('completed');
    expect(late.state?.busy).toBe(false);
    expect(late.eventCursor).toBe(2);
  });
  it('matches repeated tools by UUID, never by name', () => {
    let view = initial();
    view = receiveEvent(view, frame('tool_start', { name: 'Read', tool_call_id: 'first', inputs: {}, skill_name: null }, 1));
    view = receiveEvent(view, frame('tool_start', { name: 'Read', tool_call_id: 'second', inputs: {}, skill_name: null }, 2));
    view = receiveEvent(view, frame('tool_end', { name: 'Read', tool_call_id: 'first', result: 'done', permitted: true }, 3));
    expect(view.toolCalls.map((item) => item.status)).toEqual(['done', 'running']);
    expect(view.toolCalls[0].run_id).toBe('run-1');
  });
  it('distinguishes failed execution from a permitted tool operation', () => {
    let view = initial();
    view = receiveEvent(view, frame('tool_start', { name: 'Bash', tool_call_id: 'failed', inputs: {}, skill_name: null }, 1));
    view = receiveEvent(view, frame('tool_end', { name: 'Bash', tool_call_id: 'failed', result: 'exit 7', permitted: true,
      status: 'error', error_code: 'process_failed' }, 2));
    expect(view.toolCalls[0].status).toBe('error');
  });

  it('does not clear a new approval when an old resolution arrives', () => {
    let view = initial();
    view = receiveEvent(view, frame('permission_request', { session_id: 'session-1', run_id: 'run-1', request_id: 'old', description: 'old' }, 1));
    view = receiveEvent(view, frame('permission_request', { session_id: 'session-1', run_id: 'run-1', request_id: 'new', description: 'new' }, 2));
    view = receiveEvent(view, frame('permission_response', { request_id: 'old', granted: false }, 3));
    expect(view.pendingPermission?.request_id).toBe('new');
  });
  it('uses a watermark to detect a lost final event even when no later delta arrives', () => {
    expect(() => receiveEvent(initial(), frame('watermark', { head_cursor: 4 }, null))).toThrow('遗漏');
  });
  it('clears only visible history on an explicit server reset', () => {
    const view = receiveEvent(initial('old answer'), frame('history_reset', {}, 1));
    expect(view.messages).toEqual([]);
    expect(view.streamingContent).toBe('');
    expect(view.eventCursor).toBe(1);
  });
  it('restores an authoritative snapshot and its current exact approval', () => {
    const view = initial();
    const snapshot: UiSnapshotData = { session_id: 'session-1', event_stream: 'stream-1', event_cursor: 40,
      messages: [], tool_calls: [], user_interactions: [], current_output: 'restored output', current_message_id: 'run-1:assistant',
      truncated: false, acknowledged_keys: [], state: { ...view.state!, event_cursor: 40, replay_after: 25,
        busy: true, run_status: 'waiting_approval', run_sequence: 3,
        pending_permission: { description: 'Run the saved file', request_id: 'current-request', session_id: 'session-1', run_id: 'run-1' } } };
    const restored = receiveEvent(view, frame('ui_snapshot', snapshot, 40));
    expect(restored.eventCursor).toBe(40);
    expect(restored.streamingContent).toBe('restored output');
    expect(restored.state?.busy).toBe(true);
    expect(restored.pendingPermission?.request_id).toBe('current-request');
    expect(receiveEvent(restored, frame('text_chunk', { text: 'stale', message_id: 'run-1:assistant' }, 26))).toBe(restored);
  });
  it('reopens a submitted interaction only from a fresh authoritative snapshot', () => {
    const submitted: InteractionView = {
      interaction_id: 'ask-1', session_id: 'session-1', origin_run_id: 'run-1', status: 'submitted',
      question: '填写地块', title: '地块', version: 1, schema_sha256: 'schema', source_sha256: null,
      skill_name: null, created_at: 1, expires_at: 100, form: null, values: { plot: 'Old value' },
      response_run_id: 'run-2', response_request_key: 'reply-1',
    };
    const pending: InteractionView = {
      ...submitted, status: 'pending', values: null, response_run_id: null, response_request_key: null,
    };
    let view = receiveEvent(initial(), frame('user_interaction', { interaction: submitted }, 1));
    view = receiveEvent(view, frame('user_interaction', { interaction: pending }, 2));
    expect(view.userInteractions[0]).toEqual(submitted);

    const snapshot: UiSnapshotData = {
      session_id: 'session-1', event_stream: 'stream-1', event_cursor: 2,
      messages: [], tool_calls: [], user_interactions: [pending], current_output: '', current_message_id: null,
      truncated: false, acknowledged_keys: [], state: { ...view.state!, event_cursor: 2 },
    };
    expect(receiveEvent(view, frame('ui_snapshot', snapshot, 2)).userInteractions[0]).toEqual(submitted);
    const fresh = { ...snapshot, event_cursor: 3, state: { ...snapshot.state, event_cursor: 3 } };
    expect(receiveEvent(view, frame('ui_snapshot', fresh, 3)).userInteractions[0]).toEqual(pending);
  });
  it('ignores stale run sequences and cannot terminate a newer observed run', () => {
    let view = receiveEvent(initial(), { ...frame('run_status', { state: 'running', message: '', skill_name: null }, 1), run_sequence: 3 });
    view = receiveEvent(view, { ...frame('run_status', { state: 'completed', message: '', skill_name: null }, 2), run_sequence: 1 });
    expect(view.state?.busy).toBe(true);
    view = receiveEvent(view, { ...frame('run_status', { state: 'completed', message: '', skill_name: null }, 3), run_sequence: 10 });
    expect(view.state?.busy).toBe(false);
    view = receiveEvent(view, { ...frame('run_status', { state: 'running', message: '', skill_name: null }, 4), run_sequence: 9 });
    expect(view.state?.busy).toBe(false);
  });
  it('deduplicates identical snapshot without reconstructing session view', () => {
    const view = initial();
    const snapshot: UiSnapshotData = {
      session_id: 'session-1', event_stream: 'stream-1', event_cursor: 0,
      messages: [], tool_calls: [], user_interactions: [], current_output: '', current_message_id: 'run-1:assistant',
      truncated: false, acknowledged_keys: [], state: { ...view.state! }
    };
    const next = receiveEvent(view, frame('ui_snapshot', snapshot, 0));
    expect(next).toBe(view);
  });
  it('preserves multi-step interleaved text and tool order and appends thinking deltas', () => {
    let view = initial();
    view = receiveEvent(view, frame('thinking_chunk', { text: '第一步思考：' }, 1));
    view = receiveEvent(view, frame('thinking_chunk', { text: '核对输入。' }, 2));
    expect(view.streamingThinking).toBe('第一步思考：核对输入。');
    view = receiveEvent(view, frame('text_chunk', { text: '先检查本地目录。', message_id: 'run-1:assistant' }, 3));
    view = receiveEvent(view, frame('message', {
      request_key: null,
      message: { id: 'run-1:assistant', role: 'assistant', content: '先检查本地目录。', created_at: 1, tool_calls: [] },
    }, 4));
    expect(view.streamingContent).toBe('');
    expect(view.streamingMessageId).toBeNull();
    expect(view.streamingThinking).toBe('');

    view = receiveEvent(view, frame('tool_start', { name: 'Read', tool_call_id: 'tool-1', inputs: {}, skill_name: null }, 5));
    view = receiveEvent(view, frame('tool_end', { name: 'Read', tool_call_id: 'tool-1', result: 'ok', permitted: true }, 6));
    view = receiveEvent(view, frame('message', {
      request_key: null,
      message: {
        id: 'session-1:answer:2', role: 'assistant', content: '', created_at: 2,
        tool_calls: [{ name: 'Read', tool_call_id: 'tool-1', run_id: 'run-1', inputs: {}, status: 'done', result: 'ok' }],
      },
    }, 7));
    view = receiveEvent(view, frame('text_chunk', { text: '最终结论：已完成。', message_id: 'session-1:answer:3' }, 8));
    view = receiveEvent(view, frame('message', {
      request_key: null,
      message: { id: 'session-1:answer:3', role: 'assistant', content: '最终结论：已完成。', created_at: 3, tool_calls: [] },
    }, 9));

    expect(view.messages).toHaveLength(3);
    expect(view.messages[0].content).toBe('先检查本地目录。');
    expect(view.messages[0].thinking).toBe('第一步思考：核对输入。');
    expect(view.messages[1].tool_calls.map((t) => t.tool_call_id)).toEqual(['tool-1']);
    expect(view.messages[1].thinking).toBeUndefined();
    expect(view.messages[2].content).toBe('最终结论：已完成。');
    expect(view.messages[2].thinking).toBeUndefined();
    expect(view.streamingContent).toBe('');
    expect(view.streamingThinking).toBe('');
  });

  it('deduplicates repeated notices and clears notices on new run, turn_done, or rollback snapshot', () => {
    let view = initial();
    view = receiveEvent(view, frame('error', { message: '鉴权失败', code: null, request_key: null, delivery: 'rejected' }, 1));
    view = receiveEvent(view, frame('error', { message: '鉴权失败', code: null, request_key: null, delivery: 'rejected' }, 2));
    expect(view.notices).toEqual(['鉴权失败']);

    view = receiveEvent(view, frame('turn_done', { input_tokens: 1, output_tokens: 1 }, 3));
    expect(view.notices).toEqual([]);

    view = receiveEvent(view, frame('error', { message: '旧提示', code: null, request_key: null, delivery: 'rejected' }, 4));
    expect(view.notices).toEqual(['旧提示']);

    view = receiveEvent(
      view,
      { ...frame('run_status', { state: 'running', message: '', skill_name: null }, 5, 'run-2') },
    );
    expect(view.notices).toEqual([]);
  });

  it('attaches turn_done usage to its assistant message without leaking onto command_result', () => {
    let view = initial();
    view = receiveEvent(view, frame('message', {
      request_key: null,
      message: { id: 'msg:10', role: 'assistant', content: '模型回复', created_at: 1, tool_calls: [] },
    }, 1));
    view = receiveEvent(view, frame('turn_done', {
      input_tokens: 162,
      output_tokens: 62,
      cache_read_tokens: 11650,
      cache_write_tokens: 2,
      message_id: 'msg:10',
    }, 2));
    expect(view.messages[0].usage).toEqual({
      input_tokens: 162,
      output_tokens: 62,
      cache_read_tokens: 11650,
      cache_write_tokens: 2,
      message_id: 'msg:10',
    });

    view = receiveEvent(view, frame('command_result', { command: '/agents', output: 'Sub-agent tasks (0):' }, 3, null));
    expect(view.messages).toHaveLength(2);
    expect(view.messages[0].usage?.cache_read_tokens).toBe(11650);
    expect(view.messages[1].usage).toBeNull();
  });
});
