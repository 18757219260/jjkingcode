import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from './useChatStore';
import type { ServerEvent } from '@/generated/protocol';

class FakeSocket {
  static OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 0;
  sent: Array<Record<string, unknown>> = [];
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  constructor(readonly url: string) { FakeSocket.all.push(this); }
  send(value: string) { this.sent.push(JSON.parse(value)); }
  open() { this.readyState = 1; this.onopen?.(new Event('open')); }
  emit(value: unknown) { this.onmessage?.({ data: JSON.stringify(value) } as MessageEvent); }
  close(code = 1000) { this.readyState = 3; this.onclose?.({ code } as CloseEvent); }
}

function snapshot(sid: string): ServerEvent {
  return { version: '1.0.0', type: 'ui_snapshot', ts: 1, session_id: sid, event_stream: `stream-${sid}`,
    event_cursor: 0, run_id: null, run_sequence: 0, data: {
      session_id: sid, event_stream: `stream-${sid}`, event_cursor: 0, messages: [], tool_calls: [], user_interactions: [],
      current_output: '', current_message_id: null, truncated: false, acknowledged_keys: [],
      state: { session_id: sid, event_stream: `stream-${sid}`, event_cursor: 0, run_id: null,
        run_status: null, run_sequence: 0, busy: false, pending_permission: null,
        request_key: null, replay_after: 0, replay_truncated: false },
    } };
}
function connect(sid: string) {
  useChatStore.getState().connectSession(sid);
  const socket = FakeSocket.all.at(-1)!;
  socket.open(); socket.emit(snapshot(sid));
  return socket;
}
const text = (sid: string, value: string): ServerEvent => ({ version: '1.0.0', type: 'text_chunk', ts: 1,
  session_id: sid, event_stream: `stream-${sid}`, event_cursor: 1, run_id: 'run-1', run_sequence: null,
  data: { text: value, message_id: 'run-1:assistant' } });

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('WebSocket', FakeSocket);
  FakeSocket.all = [];
  document.cookie = 'ccsrf=offline-csrf-token-0123456789; Path=/';
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.useRealTimers(); });

describe('file-version prompt snapshots', () => {
  it('keeps a file-only prompt raw and preserves its original reference on retry', async () => {
    const socket = connect('A');
    const reference = { kind: 'data' as const, id: 'file-1', sha256: 'a'.repeat(64) };
    const key = await useChatStore.getState().sendPrompt('', [], '资料：source.csv', [reference]);
    reference.sha256 = 'b'.repeat(64);
    expect(socket.sent.at(-1)).toMatchObject({ type: 'prompt', prompt: '', request_key: key,
      file_refs: [{ kind: 'data', id: 'file-1', sha256: 'a'.repeat(64) }] });
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => snapshot('A') } as Response);
    await useChatStore.getState().retryPrompt(key);
    expect(socket.sent.at(-1)).toMatchObject({ request_key: key, file_refs: [{ sha256: 'a'.repeat(64) }] });
  });
  it('does not treat different object key order as a new pending file request', async () => {
    const socket = connect('A');
    const reference = { kind: 'data' as const, id: 'file-1', sha256: 'a'.repeat(64) };
    const key = await useChatStore.getState().sendPrompt('同一任务', [], undefined, [reference]);
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => snapshot('A') } as Response);
    const retry = await useChatStore.getState().sendPrompt('同一任务', [], undefined, [{ sha256: reference.sha256, id: reference.id, kind: reference.kind }]);
    expect(retry).toBe(key);
    expect(Object.keys(useChatStore.getState().sessions.A.outbox)).toEqual([key]);
    expect(socket.sent.at(-1)).toMatchObject({ request_key: key });
  });
});

describe('map-context prompt snapshots', () => {
  it('sends map-only input raw and retries the original immutable reference', async () => {
    const socket = connect('A');
    const reference = { packet_id: 'packet-1', sha256: 'a'.repeat(64) };
    const key = await useChatStore.getState().sendPrompt('', [], '地图：范围', [], reference);
    reference.sha256 = 'b'.repeat(64);
    expect(socket.sent.at(-1)).toMatchObject({ prompt: '', request_key: key, map_context: { packet_id: 'packet-1', sha256: 'a'.repeat(64) } });
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => snapshot('A') } as Response);
    await useChatStore.getState().retryPrompt(key);
    expect(socket.sent.at(-1)).toMatchObject({ request_key: key, map_context: { sha256: 'a'.repeat(64) } });
  });
  it('includes the map version in deduplication without changing legacy empty-field requests', async () => {
    const socket = connect('A');
    const reference = { packet_id: 'packet-1', sha256: 'a'.repeat(64) };
    const key = await useChatStore.getState().sendPrompt('同一任务', [], undefined, [], reference);
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => snapshot('A') } as Response);
    expect(await useChatStore.getState().sendPrompt('同一任务', [], undefined, [], { sha256: reference.sha256, packet_id: reference.packet_id })).toBe(key);
    expect(Object.keys(useChatStore.getState().sessions.A.outbox)).toHaveLength(1);
    const different = await useChatStore.getState().sendPrompt('同一任务', [], undefined, [], { ...reference, sha256: 'b'.repeat(64) });
    expect(different).not.toBe(key);
    const plain = await useChatStore.getState().sendPrompt('无地图任务');
    expect(useChatStore.getState().sessions.A.outbox[plain].command).not.toHaveProperty('map_context');
    expect(socket.sent.at(-1)).not.toHaveProperty('map_context');
  });
});

describe('connection ownership', () => {
  it('rejects the old socket in an A -> B -> A sequence', () => {
    const oldA = connect('A');
    connect('B');
    const newA = connect('A');
    oldA.emit(text('A', 'OLD_PRIVATE_OUTPUT'));
    expect(useChatStore.getState().sessions.A.eventCursor).toBe(0);
    newA.emit(text('A', 'fresh'));
    expect(useChatStore.getState().sessions.A.streamingContent).toBe('fresh');
    expect(useChatStore.getState().sessions.A.streamingContent).not.toContain('PRIVATE');
  });
  it('clears all cached conversations on identity change and ignores old replies', () => {
    const old = connect('A');
    old.emit(text('A', 'private user one'));
    useChatStore.getState().bindUser(2);
    old.emit(text('A', 'late user one'));
    expect(useChatStore.getState().sessions).toEqual({});
    expect(useChatStore.getState().activeSessionId).toBeNull();
  });
  it('sends explicit CSRF and session identity in the first frame', () => {
    const socket = connect('A');
    expect(socket.sent[0]).toMatchObject({ type: 'subscribe', session_id: 'A', csrf_token: 'offline-csrf-token-0123456789' });
    expect(new URL(socket.url).search).toBe('');
  });
  it('keeps an empty selected-Skill prompt raw, with an idempotency key', async () => {
    const socket = connect('A');
    useChatStore.getState().setActiveSkill('contract-helper');
    const key = await useChatStore.getState().sendPrompt('');
    expect(socket.sent.at(-1)).toMatchObject({ type: 'prompt', session_id: 'A', prompt: '', skill_name: 'contract-helper', request_key: key });
    expect(key.length).toBeGreaterThan(8);
  });
  it('does not clear pending permission or manufacture success when responding false', async () => {
    const socket = connect('A');
    socket.emit({ version: '1.0.0', type: 'permission_request', ts: 1, session_id: 'A', event_stream: 'stream-A',
      event_cursor: 1, run_id: null, run_sequence: null,
      data: { session_id: 'A', run_id: null, request_id: 'request-1', description: 'Confirm exact input' } });
    await useChatStore.getState().respondPermission('request-1', false);
    expect(socket.sent.at(-1)).toMatchObject({ type: 'approve', run_id: null, request_id: 'request-1', granted: false });
    expect(useChatStore.getState().sessions.A.pendingPermission?.request_id).toBe('request-1');
    expect(useChatStore.getState().sessions.A.approvalSubmitting).toBe('request-1');
  });
  it('continues HTTP snapshot polling while WebSocket is unavailable until the run finishes', async () => {
    const socket = connect('A');
    socket.close();
    const busy = snapshot('A');
    const done = snapshot('A');
    if (busy.type !== 'ui_snapshot' || done.type !== 'ui_snapshot') throw new Error('fixture');
    busy.data.state = { ...busy.data.state, busy: true, run_id: 'run-http', run_status: 'running' };
    done.event_cursor = done.data.event_cursor = 1;
    done.data.state = { ...done.data.state, event_cursor: 1, busy: false, run_id: 'run-http', run_status: 'completed', run_sequence: 1 };
    done.data.messages = [{ id: 'run-http:assistant', role: 'assistant', content: 'HTTP completed answer', created_at: 1, tool_calls: [] }];
    let snapshots = 0;
    vi.mocked(fetch).mockImplementation(async (input, options) => {
      const body = options?.method === 'POST' ? { session_id: 'A', run_id: 'run-http' }
        : ++snapshots === 1 ? snapshot('A') : snapshots === 2 ? busy : done;
      expect(new URL(String(input)).pathname).toMatch(/^\/api\/(prompt|sessions\/A\/snapshot)$/);
      return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => body } as Response;
    });
    await useChatStore.getState().sendPrompt('HTTP fallback input');
    expect(useChatStore.getState().sessions.A.state?.busy).toBe(true);
    await vi.advanceTimersByTimeAsync(2500);
    expect(useChatStore.getState().sessions.A.state?.busy).toBe(false);
    expect(useChatStore.getState().sessions.A.messages.at(-1)?.content).toBe('HTTP completed answer');
    expect(vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(1);
  });
  it('stops HTTP fallback polling after an owned WebSocket snapshot restores the connection', async () => {
    const socket = connect('A');
    socket.close();
    vi.mocked(fetch).mockImplementation(async () => ({ ok: true, status: 200,
      headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => snapshot('A') } as Response));
    await vi.advanceTimersByTimeAsync(2100);
    expect(fetch).toHaveBeenCalledTimes(1);
    const recovered = FakeSocket.all.at(-1)!;
    recovered.open(); recovered.emit(snapshot('A'));
    await vi.advanceTimersByTimeAsync(6000);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(useChatStore.getState().sessions.A.connected).toBe(true);
  });
  it('cancels old HTTP fallback timers on conversation and identity changes', async () => {
    connect('A').close();
    connect('B');
    await vi.advanceTimersByTimeAsync(2500);
    expect(fetch).not.toHaveBeenCalled();
    FakeSocket.all.at(-1)!.close();
    useChatStore.getState().bindUser(2);
    await vi.advanceTimersByTimeAsync(5000);
    expect(fetch).not.toHaveBeenCalled();
    expect(useChatStore.getState().sessions).toEqual({});
  });
  it('does not let an older HTTP snapshot overwrite a recovered WebSocket runtime', async () => {
    connect('A').close();
    let resolve!: (value: Response) => void;
    vi.mocked(fetch).mockReturnValueOnce(new Promise<Response>((done) => { resolve = done; }));
    const pending = useChatStore.getState().synchronise();
    await vi.advanceTimersByTimeAsync(1300);
    const recovered = FakeSocket.all.at(-1)!;
    const fresh = snapshot('A');
    if (fresh.type !== 'ui_snapshot') throw new Error('fixture');
    fresh.event_stream = fresh.data.event_stream = fresh.data.state.event_stream = 'restarted-runtime';
    recovered.open(); recovered.emit(fresh);
    const old = snapshot('A');
    resolve({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => old } as Response);
    await pending;
    expect(useChatStore.getState().sessions.A.eventStream).toBe('restarted-runtime');
    expect(useChatStore.getState().sessions.A.connected).toBe(true);
  });
  it('ignores a late HTTP snapshot after navigation to a new conversation', async () => {
    connect('A');
    let resolve!: (value: Response) => void;
    vi.mocked(fetch).mockReturnValueOnce(new Promise<Response>((done) => { resolve = done; }));
    const pending = useChatStore.getState().synchronise();
    connect('B');
    const old = snapshot('A');
    if (old.type !== 'ui_snapshot') throw new Error('fixture');
    old.data.messages = [{ id: 'private', role: 'assistant', content: 'old private response', created_at: 1, tool_calls: [] }];
    resolve({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => old } as Response);
    await pending;
    expect(useChatStore.getState().activeSessionId).toBe('B');
    expect(useChatStore.getState().sessions.B.messages).toEqual([]);
    expect(useChatStore.getState().sessions.A.messages).toEqual([]);
    expect(useChatStore.getState().sessions.B.state?.busy).toBe(false);
  });
  it('does not trigger store subscribers when receiving duplicate watermark or identical state', () => {
    connect('A');
    const subscriber = vi.fn();
    const unsub = useChatStore.subscribe(subscriber);
    const socket = FakeSocket.all.at(-1)!;
    socket.emit({ version: '1.0.0', type: 'watermark', session_id: 'A', event_stream: 'stream-A', event_cursor: 0, run_id: null, run_sequence: null, ts: 1, data: { head_cursor: 0 } });
    expect(subscriber).not.toHaveBeenCalled();
    unsub();
  });
});
