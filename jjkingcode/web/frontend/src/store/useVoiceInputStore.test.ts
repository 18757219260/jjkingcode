import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from './useChatStore';
import { emptySession } from './chatReducer';
import { useVoiceInputStore } from './useVoiceInputStore';
import { openSpeechCapture } from '@/audio/liveCapture';
import type { SpeechCapture } from '@/audio/liveCapture';
import type { TextSnapshot } from './useMediaStore';

vi.mock('@/audio/liveCapture', () => ({ openSpeechCapture: vi.fn() }));

class FakeSocket {
  static OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 0;
  bufferedAmount = 0;
  sent: Array<string | ArrayBuffer> = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(readonly url: string) { FakeSocket.all.push(this); }
  send(value: string | ArrayBuffer) { this.sent.push(value); }
  open() { this.readyState = 1; this.onopen?.(); }
  emit(value: unknown) { this.onmessage?.({ data: JSON.stringify(value) } as MessageEvent); }
  close() { this.readyState = 3; this.onclose?.(); }
}
const fingerprint = `dashscope|${'a'.repeat(64)}`;
const snapshot: TextSnapshot = { value: '前待替换后', start: 1, end: 4, direction: 'forward', scrollTop: 13 };
let capture: SpeechCapture;
let frame: (data: ArrayBuffer) => void;
function result(socket: FakeSocket, text: string, final = false, segment = 0) {
  socket.emit({ type: 'result', session_id: 's', speech_id: 'speech-1', segment_id: segment, text, final });
}
async function listening(before = snapshot) {
  await useVoiceInputStore.getState().start('s', before, 'dashscope', fingerprint);
  const socket = FakeSocket.all.at(-1)!;
  socket.open();
  socket.emit({ type: 'ready', version: 1, session_id: 's', speech_id: 'speech-1', max_seconds: 900, sample_rate: 16000 });
  return socket;
}
async function connectingLocal() {
  vi.mocked(fetch).mockResolvedValueOnce({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => ({ selected: 'fixture_local', backends: [{ id: 'fixture_local', label: '本地语音', cloud: false, ready: true }] }) } as Response);
  await useVoiceInputStore.getState().start('s', snapshot, 'fixture_local');
  const socket = FakeSocket.all.at(-1)!; socket.open();
  return socket;
}
function ready(socket: FakeSocket) {
  socket.emit({ type: 'ready', version: 1, session_id: 's', speech_id: 'speech-1', max_seconds: 900, sample_rate: 16000 });
}
const draft = () => useChatStore.getState().sessions.s.draft;

beforeEach(() => {
  vi.useFakeTimers(); vi.stubGlobal('WebSocket', FakeSocket); FakeSocket.all = [];
  document.cookie = 'ccsrf=offline-csrf-token-0123456789; Path=/';
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: { ...emptySession(), draft: snapshot.value } } });
  useVoiceInputStore.getState().reset();
  capture = { start: vi.fn(), close: vi.fn(), stop: vi.fn(async () => {}) };
  vi.mocked(openSpeechCapture).mockImplementation(async (onFrame) => { frame = onFrame; return capture; });
  vi.mocked(fetch).mockResolvedValue({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => ({ live: { selected: 'dashscope', backends: [{ id: 'dashscope', label: '语音服务', cloud: true, ready: true,
      target_fingerprint: fingerprint, cloud_consent_granted: true }] } }) } as Response);
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.useRealTimers(); });

describe('live voice draft ownership', () => {
  it('uses an independent endpoint and explicit consent; capture starts only after ready', async () => {
    await useVoiceInputStore.getState().start('s', snapshot, 'dashscope', fingerprint);
    expect(capture.start).not.toHaveBeenCalled();
    const socket = FakeSocket.all.at(-1)!; socket.open();
    expect(new URL(socket.url).pathname).toBe('/ws/speech');
    expect(new URL(socket.url).search).toBe('');
    expect(JSON.parse(String(socket.sent[0]))).toMatchObject({ type: 'start', session_id: 's', backend: 'dashscope', cloud_consent: true,
      target_fingerprint: fingerprint, csrf_token: 'offline-csrf-token-0123456789', sample_rate: 16000, channels: 1, format: 'pcm_s16le' });
    frame(new ArrayBuffer(3200)); // Even a stray capture callback must not queue pre-ready cloud audio.
    ready(socket);
    expect(socket.sent).toHaveLength(1);
    expect(capture.start).toHaveBeenCalledTimes(1);
    const pcm = new ArrayBuffer(3200); frame(pcm);
    expect(socket.sent.at(-1)).toBe(pcm);
  });
  it('replaces partials and deduplicates final segments without losing text around the selection', async () => {
    const socket = await listening();
    result(socket, '施'); expect(draft()).toBe('前施后');
    result(socket, '施肥'); expect(draft()).toBe('前施肥后');
    result(socket, '施肥2斤。', true); result(socket, '错误的重复final', true);
    result(socket, '第二段。', true, 1000);
    expect(draft()).toBe('前施肥2斤。第二段。后');
    expect(useVoiceInputStore.getState().restore?.start).toBe('前施肥2斤。第二段。'.length);
  });
  it('keeps manual edits and offers recognition separately, never restoring an old undo', async () => {
    const socket = await listening(); result(socket, '部分');
    useVoiceInputStore.getState().manualEdit();
    useChatStore.getState().setDraft('手动编辑的新草稿');
    result(socket, '完整语音。', true);
    expect(draft()).toBe('手动编辑的新草稿');
    expect(useVoiceInputStore.getState().replacement).toBe('完整语音。');
    useVoiceInputStore.getState().undo();
    expect(draft()).toBe('手动编辑的新草稿');
  });
  it('undo cancels capture and restores original text and selection, ignoring late callbacks', async () => {
    const socket = await listening(); const late = socket.onmessage!;
    result(socket, '识别文本', true); useVoiceInputStore.getState().undo();
    expect(draft()).toBe(snapshot.value);
    expect(useVoiceInputStore.getState().restore).toEqual(snapshot);
    expect(capture.close).toHaveBeenCalled();
    late({ data: JSON.stringify({ type: 'result', session_id: 's', speech_id: 'speech-1', segment_id: 1, text: '迟到', final: true }) } as MessageEvent);
    expect(draft()).toBe(snapshot.value);
  });
  it('waits for worklet flush and final server text before finishing a stop', async () => {
    const socket = await listening(); result(socket, '部分');
    let flushed!: () => void;
    vi.mocked(capture.stop).mockReturnValue(new Promise<void>((resolve) => { flushed = resolve; }));
    const pending = useVoiceInputStore.getState().stop();
    expect(socket.sent).toHaveLength(1);
    flushed(); await Promise.resolve(); await Promise.resolve();
    expect(JSON.parse(String(socket.sent.at(-1)))).toMatchObject({ type: 'stop', speech_id: 'speech-1' });
    result(socket, '最终结果。', true);
    socket.emit({ type: 'end', session_id: 's', speech_id: 'speech-1', reason: 'stopped' });
    await pending;
    expect(draft()).toBe('前最终结果。后');
    expect(useVoiceInputStore.getState().phase).toBe('idle');
  });
  it('does not replay audio after an unexpected disconnect', async () => {
    const socket = await listening(); result(socket, '保留已填'); socket.close();
    expect(useVoiceInputStore.getState().phase).toBe('error');
    expect(draft()).toBe('前保留已填后');
    await vi.advanceTimersByTimeAsync(30000);
    expect(FakeSocket.all).toHaveLength(1);
    expect(capture.close).toHaveBeenCalled();
  });
  it('times out stopping without swallowing the error or deleting the draft', async () => {
    await listening(); result(FakeSocket.all[0], '保留');
    const pending = useVoiceInputStore.getState().stop();
    const assertion = expect(pending).rejects.toThrow('超时');
    await vi.advanceTimersByTimeAsync(12001); await assertion;
    expect(draft()).toBe('前保留后');
    expect(useVoiceInputStore.getState().phase).toBe('error');
  });
  it('invalidates callbacks across A -> B -> A even for the same user', async () => {
    const socket = await listening(); const late = socket.onmessage!;
    useChatStore.setState({ activeSessionId: 'b', navigationVersion: 100 });
    useChatStore.setState({ activeSessionId: 's', navigationVersion: 101 });
    late({ data: JSON.stringify({ type: 'result', session_id: 's', speech_id: 'speech-1', segment_id: 0, text: 'OLD', final: true }) } as MessageEvent);
    expect(draft()).toBe(snapshot.value);
    expect(useVoiceInputStore.getState().sessionId).toBeNull();
  });
  it('drops all recognition state on identity change', async () => {
    const socket = await listening(); result(socket, 'PRIVATE');
    useChatStore.getState().bindUser(2);
    expect(useVoiceInputStore.getState().transcript).toBe('');
    expect(useVoiceInputStore.getState().sessionId).toBeNull();
    expect(capture.close).toHaveBeenCalled();
  });
  it('closes a late microphone acquisition after cancellation', async () => {
    let resolve!: (value: SpeechCapture) => void;
    vi.mocked(openSpeechCapture).mockReturnValue(new Promise<SpeechCapture>((done) => { resolve = done; }));
    const pending = useVoiceInputStore.getState().start('s', snapshot, 'dashscope', fingerprint);
    await vi.waitFor(() => expect(openSpeechCapture).toHaveBeenCalled());
    useVoiceInputStore.getState().cancel(); resolve(capture); await pending;
    expect(capture.close).toHaveBeenCalled(); expect(FakeSocket.all).toHaveLength(0);
  });
  it('fails safely when the output socket cannot keep up', async () => {
    const socket = await listening(); socket.bufferedAmount = 64001; frame(new ArrayBuffer(3200));
    expect(useVoiceInputStore.getState().phase).toBe('error');
    expect(socket.sent.filter((value) => value instanceof ArrayBuffer)).toHaveLength(0);
    expect(capture.close).toHaveBeenCalled();
  });
  it('does not acquire a microphone or start cloud transport without a configured key', async () => {
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => ({ live: { selected: 'dashscope', backends: [{ id: 'dashscope', label: '语音服务', cloud: true, ready: false }] } }) } as Response);
    await useVoiceInputStore.getState().start('s', snapshot, 'dashscope', fingerprint);
    expect(openSpeechCapture).not.toHaveBeenCalled(); expect(FakeSocket.all).toHaveLength(0);
    expect(useVoiceInputStore.getState().error).toContain('未就绪');
  });
  it('does not open a microphone after the same backend switches to a different confirmed target', async () => {
    await useVoiceInputStore.getState().start('s', snapshot, 'dashscope', `dashscope|${'b'.repeat(64)}`);
    expect(openSpeechCapture).not.toHaveBeenCalled();
    expect(FakeSocket.all).toHaveLength(0);
    expect(useVoiceInputStore.getState().error).toContain('已变更');
  });
  it('keeps speech captured during local startup and sends it before later frames', async () => {
    const socket = await connectingLocal();
    expect(capture.start).toHaveBeenCalledOnce();
    const first = new ArrayBuffer(3200), second = new ArrayBuffer(3200), live = new ArrayBuffer(3200);
    frame(first); frame(second);
    expect(socket.sent).toHaveLength(1); // Only the start message before ready.
    ready(socket);
    expect(capture.start).toHaveBeenCalledOnce();
    frame(live);
    expect(socket.sent.slice(1)).toEqual([first]); // No startup burst or live frames jumping the queue.
    await vi.advanceTimersByTimeAsync(250);
    expect(socket.sent[1]).toBe(first);
    expect(socket.sent[2]).toBe(second);
    expect(socket.sent[3]).toBe(live);
    expect(socket.sent).toHaveLength(4);
  });
  it('can stop collecting a short utterance before ready without discarding it', async () => {
    const socket = await connectingLocal();
    const early = new ArrayBuffer(3200), tail = new ArrayBuffer(640);
    frame(early);
    vi.mocked(capture.stop).mockImplementation(async () => frame(tail));
    const finished = useVoiceInputStore.getState().stop();
    void finished.catch(() => {});
    await Promise.resolve();
    expect(capture.stop).toHaveBeenCalledOnce();
    expect(socket.sent).toHaveLength(1);
    ready(socket);
    await vi.advanceTimersByTimeAsync(250);
    expect(socket.sent[1]).toBe(early);
    expect(socket.sent[2]).toBe(tail);
    expect(JSON.parse(String(socket.sent[3]))).toMatchObject({ type: 'stop', speech_id: 'speech-1' });
    result(socket, '开头和尾字。', true);
    socket.emit({ type: 'end', session_id: 's', speech_id: 'speech-1', reason: 'stopped' });
    await finished;
    expect(draft()).toBe('前开头和尾字。后');
  });
  it('discards unsent local startup audio on navigation or when its memory bound is reached', async () => {
    const obsolete = await connectingLocal();
    frame(new ArrayBuffer(3200));
    const emitLate = obsolete.onmessage!;
    useChatStore.setState({ navigationVersion: 100 });
    emitLate({ data: JSON.stringify({ type: 'ready', version: 1, session_id: 's', speech_id: 'speech-old', max_seconds: 900, sample_rate: 16000 }) } as MessageEvent);
    expect(obsolete.sent).toHaveLength(1);
    expect(capture.close).toHaveBeenCalled();

    const capped = await connectingLocal();
    for (let i = 0; i < 130; i++) frame(new ArrayBuffer(3200));
    expect(useVoiceInputStore.getState().phase).toBe('error');
    expect(useVoiceInputStore.getState().error).toContain('缓存');
    expect(capped.sent).toHaveLength(1);
    expect(draft()).toBe(snapshot.value);
  });
  it('allows local X-ASR live start with cloud_consent=false', async () => {
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => ({
        selected: 'xasr_local',
        backends: [{ id: 'xasr_local', label: '本地 X-ASR', cloud: false, ready: true, live: true, transcribe: true }],
        live: { selected: 'xasr_local', backends: [{ id: 'xasr_local', label: '本地 X-ASR', cloud: false, ready: true }] },
      }) } as Response);
    await useVoiceInputStore.getState().start('s', snapshot, 'xasr_local');
    const socket = FakeSocket.all.at(-1)!; socket.open();
    expect(JSON.parse(String(socket.sent[0]))).toMatchObject({
      type: 'start',
      session_id: 's',
      backend: 'xasr_local',
      cloud_consent: false,
      csrf_token: 'offline-csrf-token-0123456789',
    });
  });
});
