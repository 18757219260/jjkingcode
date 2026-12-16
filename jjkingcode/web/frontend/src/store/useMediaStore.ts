import { create } from 'zustand';
import type { JsonValue } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { claimMicrophone } from '@/lib/microphone';
import { useChatStore } from './useChatStore';

export interface AttachmentInfo {
  id: string; session_id: string; filename: string; content_type: string; size: number;
  status: string; text: string | null; metadata: Record<string, JsonValue>;
}
export interface TextSnapshot {
  value: string; start: number; end: number; direction: 'forward' | 'backward' | 'none'; scrollTop: number;
}
export interface MediaEditor {
  draft: string; saved: string; revision: number; open: boolean; saving: boolean;
  processing: boolean; undo: TextSnapshot | null; restore: TextSnapshot | null;
  replacement: string | null;
}
interface SessionMedia {
  attachments: AttachmentInfo[]; selected: Record<string, number>; editors: Record<string, MediaEditor>;
  uploading: number; recording: boolean; error: string | null;
}
interface State {
  sessions: Record<string, SessionMedia>;
  upload: (file: File, sid: string) => Promise<void>;
  acceptUploaded: (sid: string, attachment: AttachmentInfo, identity: number) => void;
  selectAttachment: (sid: string, aid: string) => void;
  removeAttachment: (sid: string, aid: string) => void;
  clearSession: (sid: string) => void;
  toggleReference: (sid: string, aid: string) => void;
  openEditor: (sid: string, aid: string) => void;
  setDraft: (sid: string, aid: string, text: string) => void;
  save: (sid: string, aid: string) => Promise<void>;
  process: (sid: string, aid: string, action: 'transcribe' | 'extract', cloudConsent: boolean, before?: TextSnapshot, visionTarget?: string) => Promise<void>;
  useRecognition: (sid: string, aid: string, before: TextSnapshot) => void;
  undoRecognition: (sid: string, aid: string) => void;
  acknowledgeSelection: (sid: string, aid: string) => void;
  refresh: (sid: string, aid: string) => Promise<void>;
  startRecording: (sid: string) => Promise<void>;
  stopRecording: () => void;
  markSent: (sid: string, key: string, selection: Record<string, number>) => void;
  reset: () => void;
}
const emptyMedia = (): SessionMedia => ({ attachments: [], selected: {}, editors: {}, uploading: 0, recording: false, error: null });
export const EMPTY_MEDIA = emptyMedia();
let selectionRevision = 0;
const controllers = new Set<AbortController>();
const sent = new Map<string, { sid: string; identity: number; selection: Record<string, number> }>();
let recording: { recorder: MediaRecorder; stream: MediaStream; sid: string; identity: number;
  chunks: Blob[]; bytes: number; cancelled: boolean; release: () => void; timer: ReturnType<typeof setTimeout> } | null = null;

const AUDIO_EXT_RE = /\.(webm|ogg|wav|mp3|m4a|mp4)$/i;
const MAX_AUDIO_UPLOAD_BYTES = 100 * 1024 * 1024;
const MAX_NON_AUDIO_UPLOAD_BYTES = 32 * 1024 * 1024;
export const MAX_MEDIA_ATTACHMENTS = 10;

export function isAudioAttachment(info: Pick<AttachmentInfo, 'filename' | 'content_type'>): boolean {
  return info.content_type.startsWith('audio/') || info.content_type.startsWith('video/') || AUDIO_EXT_RE.test(info.filename);
}

export function referenceReady(info: AttachmentInfo): boolean {
  if ((info.content_type.startsWith('image/') || /\.(png|jpe?g|webp|gif|svg)$/i.test(info.filename)) && info.metadata.review_required !== true) return true;
  if (isAudioAttachment(info)) return true;
  return typeof info.text === 'string' && !!info.text.trim() && ['text_extracted', 'extracted', 'transcript_reviewed'].includes(info.status)
    && (info.metadata.review_required !== true || info.status === 'transcript_reviewed');
}
function editFor(info: AttachmentInfo): MediaEditor {
  return { draft: info.text ?? '', saved: info.text ?? '', revision: 0, open: false, saving: false,
    processing: false, undo: null, restore: null, replacement: null };
}
function media(sid: string) { return useMediaStore.getState().sessions[sid] ?? emptyMedia(); }
function patch(sid: string, change: (value: SessionMedia) => SessionMedia) {
  useMediaStore.setState((state) => ({ sessions: { ...state.sessions, [sid]: change(state.sessions[sid] ?? emptyMedia()) } }));
}
function edit(sid: string, aid: string, change: (value: MediaEditor) => MediaEditor) {
  patch(sid, (state) => {
    const attachment = state.attachments.find((item) => item.id === aid);
    if (!attachment) return state;
    return { ...state, editors: { ...state.editors, [aid]: change(state.editors[aid] ?? editFor(attachment)) } };
  });
}
function remember(sid: string, attachment: AttachmentInfo) {
  patch(sid, (value) => ({ ...value, attachments: [...value.attachments.filter((item) => item.id !== attachment.id), attachment] }));
}
function unselect(sid: string, aid: string) {
  patch(sid, (value) => { const selected = { ...value.selected }; delete selected[aid]; return { ...value, selected }; });
}
function select(sid: string, aid: string) {
  patch(sid, (value) => Object.keys(value.selected).length < MAX_MEDIA_ATTACHMENTS || aid in value.selected
    ? { ...value, selected: { ...value.selected, [aid]: ++selectionRevision } }
    : { ...value, error: `每条消息最多引用 ${MAX_MEDIA_ATTACHMENTS} 个附件。` });
}
function cancelRecording() {
  const active = recording;
  if (!active) return;
  active.cancelled = true;
  clearTimeout(active.timer);
  if (active.recorder.state !== 'inactive') active.recorder.stop();
  active.stream.getTracks().forEach((track) => track.stop());
  active.release();
  patch(active.sid, (value) => ({ ...value, recording: false }));
  if (recording === active) recording = null;
}
function mimeFor(file: File): string {
  const suffix = file.name.toLowerCase().split('.').pop() ?? '';
  const known: Record<string, string> = { txt: 'text/plain', csv: 'text/csv', json: 'application/json',
    pdf: 'application/pdf', xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    xls: 'application/vnd.ms-excel',
    docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif', bmp: 'image/bmp',
    webm: 'audio/webm', ogg: 'audio/ogg',
    wav: 'audio/wav', mp3: 'audio/mpeg', m4a: 'audio/mp4', mp4: 'video/mp4' };
  if (!known[suffix]) throw new Error('不支持该附件格式。');
  return file.type.split(';')[0] || known[suffix];
}

export const useMediaStore = create<State>((set, get) => ({
  sessions: {},
  reset() {
    cancelRecording();
    for (const controller of controllers) controller.abort();
    controllers.clear(); sent.clear(); set({ sessions: {} });
  },
  acceptUploaded(sid, attachment, identity) {
    if (identity !== useChatStore.getState().identityVersion || attachment.session_id !== sid) return;
    const previous = media(sid).attachments.find((value) => value.id === attachment.id);
    if (previous && (previous.text !== attachment.text || previous.status !== attachment.status)) unselect(sid, attachment.id);
    remember(sid, attachment);
    if (!previous && (attachment.content_type.startsWith('image/') || /\.(png|jpe?g|webp|gif|svg)$/i.test(attachment.filename) || isAudioAttachment(attachment) || referenceReady(attachment))) {
      select(sid, attachment.id);
    }
  },
  selectAttachment(sid, aid) {
    const value = media(sid);
    if (aid in value.selected) return;
    select(sid, aid);
  },
  removeAttachment(sid, aid) {
    patch(sid, (value) => {
      const selected = { ...value.selected };
      delete selected[aid];
      const editors = { ...value.editors };
      delete editors[aid];
      return {
        ...value,
        selected,
        editors,
        attachments: value.attachments.filter((item) => item.id !== aid),
      };
    });
  },
  clearSession(sid) {
    patch(sid, (value) => ({ ...value, attachments: [], selected: {}, editors: {}, error: null }));
  },
  async upload(file, sid) {
    const identity = useChatStore.getState().identityVersion;
    const contentType = mimeFor(file);
    const isAudio = isAudioAttachment({ filename: file.name, content_type: contentType });
    const maxBytes = isAudio ? MAX_AUDIO_UPLOAD_BYTES : MAX_NON_AUDIO_UPLOAD_BYTES;
    const limitMB = maxBytes / (1024 * 1024);
    if (!file.size || file.size > maxBytes) throw new Error(`附件不能为空且不能超过 ${limitMB} MB。`);
    const controller = new AbortController(); controllers.add(controller);
    patch(sid, (value) => ({ ...value, uploading: value.uploading + 1, error: null }));
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = '';
      for (let index = 0; index < bytes.length; index += 0x8000) binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
      const result = await apiRequest<{ attachment: AttachmentInfo }>('/api/attachments', {
        method: 'POST', signal: controller.signal, body: JSON.stringify({ session_id: sid, filename: file.name,
          content_type: contentType, data_base64: btoa(binary) }),
      });
      if (identity === useChatStore.getState().identityVersion) {
        remember(sid, result.attachment);
        if (result.attachment.content_type.startsWith('image/') || /\.(png|jpe?g|webp|gif|svg)$/i.test(result.attachment.filename) || isAudioAttachment(result.attachment) || referenceReady(result.attachment)) {
          select(sid, result.attachment.id);
        }
      }
    } catch (cause) {
      if (identity === useChatStore.getState().identityVersion) patch(sid, (value) => ({ ...value, error: cause instanceof Error ? cause.message : '上传失败。' }));
    } finally {
      controllers.delete(controller);
      if (identity === useChatStore.getState().identityVersion) patch(sid, (value) => ({ ...value, uploading: Math.max(0, value.uploading - 1) }));
    }
  },
  toggleReference(sid, aid) {
    const value = media(sid);
    if (aid in value.selected) return unselect(sid, aid);
    const info = value.attachments.find((item) => item.id === aid);
    const editor = value.editors[aid];
    if (!info || !referenceReady(info) || (editor && (editor.processing || editor.saving || editor.draft !== editor.saved))) {
      patch(sid, (state) => ({ ...state, error: '请先提取或编辑保存文字后再引用。' }));
      return;
    }
    select(sid, aid);
  },
  openEditor(sid, aid) { edit(sid, aid, (value) => ({ ...value, open: !value.open })); },
  setDraft(sid, aid, text) {
    edit(sid, aid, (value) => ({ ...value, draft: text, revision: value.revision + 1, undo: null, restore: null, replacement: null }));
    unselect(sid, aid);
  },
  async save(sid, aid) {
    const identity = useChatStore.getState().identityVersion;
    const current = media(sid).editors[aid];
    if (!current || current.processing || current.saving || !current.draft.trim()) return;
    const text = current.draft, revision = current.revision;
    edit(sid, aid, (value) => ({ ...value, saving: true, undo: null, replacement: null }));
    try {
      const result = await apiRequest<{ attachment: AttachmentInfo }>(`/api/attachments/${encodeURIComponent(aid)}/transcript`, {
        method: 'POST', body: JSON.stringify({ text }),
      });
      if (identity !== useChatStore.getState().identityVersion) return;
      remember(sid, result.attachment);
      const savedText = result.attachment.text ?? '';
      edit(sid, aid, (value) => ({ ...value, saved: savedText,
        draft: value.revision === revision ? savedText : value.draft }));
      const editor = media(sid).editors[aid];
      if (editor.draft === editor.saved && referenceReady(result.attachment)) select(sid, aid);
    } catch (cause) {
      if (identity === useChatStore.getState().identityVersion) patch(sid, (value) => ({ ...value, error: cause instanceof Error ? cause.message : '保存失败。' }));
    } finally {
      if (identity === useChatStore.getState().identityVersion) edit(sid, aid, (value) => ({ ...value, saving: false }));
    }
  },
  async process(sid, aid, action, cloudConsent, before, visionTarget) {
    const identity = useChatStore.getState().identityVersion;
    const info = media(sid).attachments.find((item) => item.id === aid);
    if (!info) return;
    const editor = media(sid).editors[aid] ?? editFor(info);
    if (editor.processing || editor.saving) return;
    const snapshot = before ?? { value: editor.draft, start: 0, end: 0, direction: 'none' as const, scrollTop: 0 };
    edit(sid, aid, (value) => ({ ...value, processing: true, open: true, undo: null, replacement: null }));
    unselect(sid, aid);
    try {
      const result = await apiRequest<{ attachment: AttachmentInfo }>(`/api/attachments/${encodeURIComponent(aid)}/${action}`, {
        method: 'POST', body: JSON.stringify({ cloud_consent: cloudConsent,
          ...(visionTarget ? { [action === 'transcribe' ? 'backend' : 'vision_target']: visionTarget } : {}) }),
      });
      if (identity !== useChatStore.getState().identityVersion) return;
      remember(sid, result.attachment);
      const recognizedText = result.attachment.text;
      if (recognizedText) edit(sid, aid, (value) => ({
        ...value, saved: recognizedText,
        ...(value.revision === editor.revision
          ? { draft: recognizedText, undo: snapshot, replacement: null, revision: value.revision + 1 }
          : { replacement: recognizedText }),
      }));
    } catch (cause) {
      if (identity === useChatStore.getState().identityVersion) patch(sid, (value) => ({ ...value, error: cause instanceof Error ? cause.message : '处理失败，原文件已保留。' }));
    } finally {
      if (identity === useChatStore.getState().identityVersion) edit(sid, aid, (value) => ({ ...value, processing: false }));
    }
  },
  useRecognition(sid, aid, before) {
    edit(sid, aid, (value) => value.replacement === null ? value : ({ ...value, draft: value.replacement,
      undo: before, replacement: null, revision: value.revision + 1 }));
    unselect(sid, aid);
  },
  undoRecognition(sid, aid) {
    edit(sid, aid, (value) => value.undo === null ? value : ({ ...value,
      draft: value.undo.value, restore: value.undo, undo: null, replacement: null, revision: value.revision + 1 }));
    unselect(sid, aid);
  },
  acknowledgeSelection(sid, aid) { edit(sid, aid, (value) => ({ ...value, restore: null })); },
  async refresh(sid, aid) {
    const identity = useChatStore.getState().identityVersion;
    const result = await apiRequest<{ attachment: AttachmentInfo }>(`/api/attachments/${encodeURIComponent(aid)}/metadata`);
    if (identity === useChatStore.getState().identityVersion) remember(sid, result.attachment);
  },
  async startRecording(sid) {
    if (recording) return;
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') throw new Error('当前浏览器不支持录音，请上传音频文件。');
    const identity = useChatStore.getState().identityVersion;
    const navigation = useChatStore.getState().navigationVersion;
    const release = claimMicrophone();
    let stream: MediaStream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (cause) { release(); throw cause; }
    if (identity !== useChatStore.getState().identityVersion || navigation !== useChatStore.getState().navigationVersion || useChatStore.getState().activeSessionId !== sid) {
      stream.getTracks().forEach((track) => track.stop()); release(); return;
    }
    const mime = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4'].find((type) => MediaRecorder.isTypeSupported(type));
    let recorder: MediaRecorder;
    try { recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined); }
    catch (cause) { stream.getTracks().forEach((track) => track.stop()); release(); throw cause; }
    const active = { recorder, stream, sid, identity, chunks: [] as Blob[], bytes: 0, cancelled: false, release,
      timer: setTimeout(() => { if (recorder.state !== 'inactive') recorder.stop(); }, 120 * 60 * 1000) };
    recording = active;
    patch(sid, (value) => ({ ...value, recording: true, error: null }));
    recorder.ondataavailable = (event) => {
      if (active.cancelled || identity !== useChatStore.getState().identityVersion) return;
      active.bytes += event.data.size;
      if (active.bytes > MAX_AUDIO_UPLOAD_BYTES) {
        active.cancelled = true;
        patch(sid, (value) => ({ ...value, error: '录音超过 100 MB，未上传，请分段录制。' }));
        if (recorder.state !== 'inactive') recorder.stop();
      } else active.chunks.push(event.data);
    };
    recorder.onstop = () => {
      clearTimeout(active.timer); stream.getTracks().forEach((track) => track.stop()); release();
      if (recording === active) recording = null;
      if (identity !== useChatStore.getState().identityVersion) return;
      patch(sid, (value) => ({ ...value, recording: false }));
      if (!active.cancelled && active.bytes) {
        const type = recorder.mimeType.split(';')[0] || 'audio/webm';
        const suffix = type.includes('mp4') ? 'm4a' : type.includes('ogg') ? 'ogg' : 'webm';
        const file = new File(active.chunks, `recording-${Date.now()}.${suffix}`, { type });
        // Runtime deferral breaks the media/upload store cycle; this is not a
        // code-splitting boundary (the upload queue is also used by chat input).
        void import('./useUploadStore').then(({ useUploadStore }) => {
          if (identity === useChatStore.getState().identityVersion) useUploadStore.getState().enqueue([file], sid, 'media');
        }).catch(() => {
          if (identity === useChatStore.getState().identityVersion) patch(sid, (value) => ({ ...value, error: '录音无法加入上传列表，请重试。' }));
        });
      }
    };
    try { recorder.start(250); }
    catch (cause) { cancelRecording(); throw cause; }
  },
  stopRecording() { if (recording?.recorder.state !== 'inactive') recording?.recorder.stop(); },
  markSent(sid, key, selection) {
    if (!key) return;
    sent.set(key, { sid, identity: useChatStore.getState().identityVersion, selection });
    clearAcceptedSelections();
  },
}));

function clearAcceptedSelections() {
  const state = useChatStore.getState();
  for (const [key, snapshot] of sent) {
    if (snapshot.identity !== state.identityVersion) { sent.delete(key); continue; }
    const receipt = state.sessions[snapshot.sid]?.receipts[key];
    const settled = receipt === 'accepted' || receipt === 'rejected' || !state.sessions[snapshot.sid]?.outbox[key];
    if (!settled) continue;
    patch(snapshot.sid, (value) => {
      const selected = { ...value.selected };
      const clearedIds = new Set<string>();
      for (const [id, nonce] of Object.entries(snapshot.selection)) {
        if (selected[id] === nonce) {
          delete selected[id];
          clearedIds.add(id);
        }
      }
      if (clearedIds.size === 0) return value;
      const editors = { ...value.editors };
      for (const id of clearedIds) delete editors[id];
      return {
        ...value,
        selected,
        attachments: value.attachments.filter((item) => !clearedIds.has(item.id)),
        editors,
      };
    });
    sent.delete(key);
  }
}
const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) useMediaStore.getState().reset();
  else {
    if (state.activeSessionId !== previous.activeSessionId) cancelRecording();
    clearAcceptedSelections();
  }
});
if (import.meta.hot) import.meta.hot.dispose(() => { unsubscribe(); useMediaStore.getState().reset(); });
