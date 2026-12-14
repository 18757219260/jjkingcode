import { create } from 'zustand';
import type { SpeechClientMessage } from '@/generated/protocol';
import { getCsrfToken } from '@/lib/api';
import {
  type SpeechBackend,
  SPEECH_MAX_SECONDS,
  SPEECH_MAX_SEGMENTS,
  SPEECH_MAX_TEXT_CHARS,
  SPEECH_SAMPLE_RATE,
  parseSpeechEvent,
  readySpeechBackend,
} from '@/lib/speechProtocol';
import { openSpeechCapture } from '@/audio/liveCapture';
import type { SpeechCapture } from '@/audio/liveCapture';
import type { TextSnapshot } from './useMediaStore';
import { useChatStore } from './useChatStore';

type Phase = 'idle' | 'preparing' | 'connecting' | 'listening' | 'stopping' | 'error';
const STARTUP_AUDIO_LIMIT = 10 * SPEECH_SAMPLE_RATE * 2; // Ten seconds of mono PCM16, memory only.
const CATCH_UP_INTERVAL_MS = 50; // Pace the worklet's ~100 ms frames; don't flood the server queue.
interface StartupAudio {
  frames: ArrayBuffer[];
  bytes: number;
  timer?: ReturnType<typeof setTimeout>;
}
interface State {
  phase: Phase;
  buffering: boolean;
  sessionId: string | null;
  error: string | null;
  transcript: string;
  replacement: string | null;
  canUndo: boolean;
  restore: TextSnapshot | null;
  start: (sid: string, before: TextSnapshot, confirmedBackend: string | SpeechBackend, confirmedTarget?: string) => Promise<void>;
  stop: () => Promise<void>;
  cancel: () => void;
  manualEdit: () => void;
  undo: () => void;
  insertRecognition: (before: TextSnapshot) => void;
  acknowledgeSelection: () => void;
  reset: () => void;
}
interface Take {
  sid: string; identity: number; navigation: number; before: TextSnapshot; expected: string;
  auto: boolean; speechId: string | null; capture: SpeechCapture | null; socket: WebSocket | null;
  captureAbort: AbortController; startupAudio: StartupAudio | null; stopInput?: 'flushed' | 'sent';
  segments: Map<number, string>; finals: Set<number>; timer?: ReturnType<typeof setTimeout>;
  limit?: ReturnType<typeof setTimeout>; completion: Promise<void> | null;
  resolve?: () => void; reject?: (error: Error) => void;
}
let active: Take | null = null;
let last: Take | null = null;
let writing = false;

function draft(sid: string): string { return useChatStore.getState().sessions[sid]?.draft ?? ''; }
function current(take: Take): boolean {
  const state = useChatStore.getState();
  return active === take && state.activeSessionId === take.sid && state.identityVersion === take.identity && state.navigationVersion === take.navigation;
}
function recognized(take: Take): string {
  return [...take.segments].sort(([a], [b]) => a - b).map(([, text]) => text).join('');
}
function write(value: string) {
  writing = true;
  try { useChatStore.getState().setDraft(value); }
  finally { writing = false; }
}
function dispose(take: Take) {
  clearTimeout(take.timer); clearTimeout(take.limit);
  if (take.startupAudio) clearTimeout(take.startupAudio.timer);
  take.startupAudio = null;
  take.captureAbort.abort();
  take.capture?.close(); take.capture = null;
  if (take.socket) {
    take.socket.onopen = null; take.socket.onmessage = null; take.socket.onclose = null; take.socket.onerror = null;
    take.socket.close(); take.socket = null;
  }
}
function finish(take: Take, error?: string) {
  if (!current(take)) return;
  dispose(take); active = null; last = take;
  useVoiceInputStore.setState({ phase: error ? 'error' : 'idle', buffering: false, error: error ?? null,
    canUndo: take.auto && draft(take.sid) === take.expected && take.expected !== take.before.value });
  if (error) take.reject?.(new Error(error)); else take.resolve?.();
}
function send(take: Take, command: SpeechClientMessage) {
  if (take.socket?.readyState !== WebSocket.OPEN) throw new Error('语音连接已断开，已输入文字已保留。');
  take.socket.send(JSON.stringify(command));
}

function sendFrame(take: Take, frame: ArrayBuffer): boolean {
  const socket = take.socket;
  if (socket?.readyState === WebSocket.OPEN && socket.bufferedAmount <= 64000) {
    try { socket.send(frame); return true; } catch { /* The connection failed before it could enqueue the frame. */ }
  }
  finish(take, '语音传输过慢已停止，已输入文字已保留。');
  return false;
}
function watchStop(take: Take) {
  clearTimeout(take.timer);
  take.timer = setTimeout(() => finish(take, '停止语音超时，已输入文字已保留，请检查后发送。'), 12000);
}
function stopWhenDrained(take: Take) {
  if (!current(take) || !take.speechId || take.stopInput !== 'flushed' || take.startupAudio?.frames.length) return;
  try {
    send(take, { type: 'stop', speech_id: take.speechId });
    take.stopInput = 'sent';
    watchStop(take); // Finalization timeout starts after the buffered input was sent.
  } catch (error) { finish(take, error instanceof Error ? error.message : '停止语音失败。'); }
}
function drainStartupAudio(take: Take) {
  if (!current(take) || !take.speechId) return;
  const audio = take.startupAudio;
  if (audio) {
    audio.timer = undefined;
    const frame = audio.frames.shift();
    if (frame) {
      audio.bytes -= frame.byteLength;
      if (!sendFrame(take, frame)) return;
      if (audio.frames.length) {
        audio.timer = setTimeout(() => drainStartupAudio(take), CATCH_UP_INTERVAL_MS);
        return;
      }
    }
  }
  stopWhenDrained(take);
}

export const useVoiceInputStore = create<State>((set, get) => ({
  phase: 'idle', buffering: false, sessionId: null, error: null, transcript: '', replacement: null, canUndo: false, restore: null,
  async start(sid, before, confirmedBackend, confirmedTarget) {
    if (active) throw new Error('请先停止当前语音输入。');
    const state = useChatStore.getState();
    if (state.activeSessionId !== sid || state.userId === null) throw new Error('请先打开一个对话。');
    if (draft(sid) !== before.value) throw new Error('草稿已变化，请重新点击语音按钮。');
    const take: Take = { sid, identity: state.identityVersion, navigation: state.navigationVersion, before,
      expected: before.value, auto: true, speechId: null, capture: null, socket: null, captureAbort: new AbortController(),
      startupAudio: null, segments: new Map(), finals: new Set(), completion: null };
    active = take; last = null;
    set({ phase: 'preparing', buffering: false, sessionId: sid, error: null, transcript: '', replacement: null, canUndo: false, restore: null });
    try {
      const backend = typeof confirmedBackend === 'string' ? await readySpeechBackend(sid, 'live') : confirmedBackend;
      if (!current(take)) return;
      if (!backend.ready || (typeof confirmedBackend === 'string' && backend.id !== confirmedBackend)) throw new Error('语音服务已变更，请重新确认。');
      const cloudConsent = backend.cloud;
      if (cloudConsent && (!confirmedTarget || backend.target_fingerprint !== confirmedTarget || backend.cloud_consent_granted !== true)) {
        throw new Error('云端语音设置已变更，请重新点击麦克风确认。');
      }
      if (backend.cloud === false) take.startupAudio = { frames: [], bytes: 0 };
      const capture = await openSpeechCapture((frame) => {
        if (!current(take)) return;
        const phase = get().phase;
        if (phase !== 'connecting' && phase !== 'listening' && phase !== 'stopping') return;
        const audio = take.startupAudio;
        if (audio && (!take.speechId || audio.frames.length)) {
          if (!frame.byteLength || audio.bytes + frame.byteLength > STARTUP_AUDIO_LIMIT) {
            finish(take, '本地语音缓存已满，已停止，请重新点击麦克风。'); return;
          }
          audio.frames.push(frame); audio.bytes += frame.byteLength;
          if (phase === 'connecting' && !get().buffering) set({ buffering: true });
        } else if (take.speechId) {
          sendFrame(take, frame);
        }
      }, (message) => { finish(take, message); }, take.captureAbort.signal);
      if (!current(take)) { capture.close(); return; }
      take.capture = capture;
      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const connection = new WebSocket(`${protocol}//${location.host}/ws/speech`);
      take.socket = connection;
      set({ phase: 'connecting' });
      take.timer = setTimeout(() => finish(take, '语音连接超时，已输入文字已保留。'), 12000);
      connection.onopen = () => {
        if (!current(take)) { connection.close(); return; }
        try {
          send(take, { type: 'start', version: 1, session_id: sid, request_key: crypto.randomUUID(),
            csrf_token: getCsrfToken() ?? '', backend: backend.id, cloud_consent: cloudConsent,
            ...(cloudConsent ? { target_fingerprint: confirmedTarget } : {}),
            sample_rate: SPEECH_SAMPLE_RATE, channels: 1, format: 'pcm_s16le' });
        } catch (error) { finish(take, error instanceof Error ? error.message : '无法连接语音服务。'); }
      };
      connection.onmessage = (message) => {
        if (!current(take)) return;
        try {
          const event = parseSpeechEvent(JSON.parse(message.data));
          if (event.session_id !== sid || (take.speechId && event.speech_id !== take.speechId)) throw new Error('语音结果与当前输入不匹配。');
          if (event.type === 'error') { finish(take, event.message); return; }
          if (event.type === 'ready') {
            const stopping = get().phase === 'stopping';
            if (take.speechId || (!stopping && get().phase !== 'connecting')) throw new Error('语音连接状态异常，请重试。');
            take.speechId = event.speech_id; clearTimeout(take.timer);
            if (stopping) {
              watchStop(take);
            } else {
              set({ phase: 'listening', buffering: false });
              if (!take.startupAudio) capture.start(); // Cloud does not capture until ready.
              take.limit = setTimeout(() => { void get().stop().catch(() => {}); }, Math.min(event.max_seconds, SPEECH_MAX_SECONDS) * 1000);
            }
            drainStartupAudio(take);
          } else if (event.type === 'result') {
            if (!take.speechId) throw new Error('语音尚未就绪，请稍候。');
            if (take.finals.has(event.segment_id)) return;
            take.segments.set(event.segment_id, event.text);
            if (event.final) take.finals.add(event.segment_id);
            const text = recognized(take);
            if (take.segments.size > SPEECH_MAX_SEGMENTS || text.length > SPEECH_MAX_TEXT_CHARS) throw new Error('识别文字过长，请分段说。');
            if (take.auto && draft(sid) === take.expected) {
              const value = take.before.value.slice(0, take.before.start) + text + take.before.value.slice(take.before.end);
              if (value.length > SPEECH_MAX_TEXT_CHARS) throw new Error('输入文字过长，请分段发送。');
              take.expected = value; write(value);
              const cursor = take.before.start + text.length;
              set({ transcript: text, canUndo: value !== take.before.value,
                restore: { value, start: cursor, end: cursor, direction: 'none', scrollTop: take.before.scrollTop } });
            } else {
              take.auto = false;
              set({ transcript: text, replacement: text, canUndo: false });
            }
          } else if (event.type === 'end') {
            finish(take, event.reason === 'failed' ? '语音识别中断，已输入文字已保留，请检查。' : undefined);
          }
        } catch (error) { finish(take, error instanceof Error ? error.message : '语音数据异常，请重试。'); }
      };
      connection.onerror = () => finish(take, '语音连接失败，已输入文字已保留。');
      connection.onclose = () => finish(take, '语音连接断开，已输入文字已保留。');
      if (take.startupAudio) capture.start();
    } catch (error) {
      if (current(take)) finish(take, error instanceof Error ? error.message : '无法开启语音输入。');
    }
  },
  async stop() {
    const take = active;
    if (!take) return;
    if (take.completion) return take.completion;
    if (!take.speechId && !(take.startupAudio && take.capture && get().phase === 'connecting')) {
      get().cancel(); throw new Error('语音尚未就绪，已取消。');
    }
    set({ phase: 'stopping', buffering: false });
    clearTimeout(take.limit);
    take.completion = new Promise<void>((resolve, reject) => { take.resolve = resolve; take.reject = reject; });
    // A disconnect can reject while the worklet is still flushing.
    void take.completion.catch(() => {});
    if (take.speechId) watchStop(take); // Otherwise keep the existing connection deadline.
    try {
      await take.capture?.stop();
      if (current(take)) {
        take.stopInput = 'flushed';
        stopWhenDrained(take);
      }
    } catch (error) { finish(take, error instanceof Error ? error.message : '停止语音失败。'); }
    return take.completion;
  },
  cancel() {
    const take = active;
    if (!take) return;
    if (take.speechId && take.socket?.readyState === WebSocket.OPEN) {
      try { send(take, { type: 'cancel', speech_id: take.speechId }); } catch { /* Close also cancels server-side ASR. */ }
    }
    dispose(take); active = null; last = take;
    take.reject?.(new Error('语音已取消，已输入文字已保留。'));
    set({ phase: 'idle', buffering: false, canUndo: take.auto && draft(take.sid) === take.expected && take.expected !== take.before.value });
  },
  manualEdit() {
    const take = active ?? last;
    if (take) take.auto = false;
    set({ canUndo: false, restore: null, replacement: active ? recognized(active) || null : null });
  },
  undo() {
    const take = active ?? last;
    if (!take || !get().canUndo || !take.auto || useChatStore.getState().activeSessionId !== take.sid || draft(take.sid) !== take.expected) return;
    get().cancel();
    write(take.before.value);
    take.auto = false;
    set({ canUndo: false, replacement: null, restore: take.before });
  },
  insertRecognition(before) {
    const text = get().replacement;
    if (!text || get().sessionId !== useChatStore.getState().activeSessionId) return;
    const value = before.value.slice(0, before.start) + text + before.value.slice(before.end);
    if (value.length > SPEECH_MAX_TEXT_CHARS) { set({ error: '输入文字过长，请分段发送。' }); return; }
    get().cancel(); write(value);
    if (last) { last.before = before; last.expected = value; last.auto = true; }
    const cursor = before.start + text.length;
    set({ replacement: null, canUndo: true, restore: { value, start: cursor, end: cursor, direction: 'none', scrollTop: before.scrollTop } });
  },
  acknowledgeSelection: () => set({ restore: null }),
  reset() {
    get().cancel(); last = null;
    set({ phase: 'idle', buffering: false, sessionId: null, error: null, transcript: '', replacement: null, canUndo: false, restore: null });
  },
}));

const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion || state.navigationVersion !== previous.navigationVersion || state.activeSessionId !== previous.activeSessionId) {
    useVoiceInputStore.getState().reset();
  } else if (!writing && (active || last)) {
    const take = active ?? last!;
    if (draft(take.sid) !== take.expected) useVoiceInputStore.getState().manualEdit();
  }
});
if (import.meta.hot) import.meta.hot.dispose(() => { unsubscribe(); useVoiceInputStore.getState().reset(); });
