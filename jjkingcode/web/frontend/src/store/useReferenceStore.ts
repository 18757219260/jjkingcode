import { create } from 'zustand';
import type { FileReference } from '@/generated/protocol';
import { useChatStore } from './useChatStore';

export interface SelectedFile { reference: FileReference; filename: string; size: number; revision: number }
export type FileSelection = Record<string, SelectedFile>;
export const EMPTY_FILE_SELECTION: FileSelection = {};
export const MAX_FILE_REFERENCES = 20;
interface State {
  sessions: Record<string, FileSelection>;
  error: string | null;
  add: (sid: string, reference: FileReference, filename: string, size: number) => boolean;
  remove: (sid: string, key: string) => void;
  clearSession: (sid: string) => void;
  markSent: (sid: string, key: string, selection: FileSelection) => void;
  reset: () => void;
}
let revision = 0;
const sent = new Map<string, { sid: string; identity: number; selection: FileSelection }>();
export const referenceKey = (reference: FileReference) => `${reference.kind}:${reference.id}`;

export const useReferenceStore = create<State>((set, get) => ({
  sessions: {}, error: null,
  add(sid, reference, filename, size) {
    const chat = useChatStore.getState();
    if (chat.activeSessionId !== sid) { set({ error: '对话已切换，请重新选择引用。' }); return false; }
    const key = referenceKey(reference), selection = get().sessions[sid] ?? {};
    if (!(key in selection) && Object.keys(selection).length >= MAX_FILE_REFERENCES) {
      set({ error: `每条消息最多引用 ${MAX_FILE_REFERENCES} 个文件，请先取消部分引用。` }); return false;
    }
    set({ sessions: { ...get().sessions, [sid]: { ...selection, [key]: {
      reference: { ...reference }, filename, size, revision: ++revision,
    } } }, error: null });
    return true;
  },
  remove(sid, key) {
    const selection = { ...(get().sessions[sid] ?? {}) }; delete selection[key];
    set({ sessions: { ...get().sessions, [sid]: selection }, error: null });
  },
  clearSession(sid) {
    const sessions = { ...get().sessions };
    delete sessions[sid];
    set({ sessions, error: null });
  },
  markSent(sid, key, selection) {
    if (!key || !Object.keys(selection).length) return;
    sent.set(key, { sid, identity: useChatStore.getState().identityVersion, selection });
    clearAccepted();
  },
  reset() { sent.clear(); set({ sessions: {}, error: null }); },
}));

function clearAccepted() {
  const chat = useChatStore.getState();
  for (const [key, original] of sent) {
    if (chat.identityVersion !== original.identity) { sent.delete(key); continue; }
    const receipt = chat.sessions[original.sid]?.receipts[key];
    const settled = receipt === 'accepted' || receipt === 'rejected' || !chat.sessions[original.sid]?.outbox[key];
    if (!settled) continue;
    const state = useReferenceStore.getState(), selected = { ...(state.sessions[original.sid] ?? {}) };
    for (const [id, value] of Object.entries(original.selection)) if (selected[id]?.revision === value.revision) delete selected[id];
    useReferenceStore.setState({ sessions: { ...state.sessions, [original.sid]: selected } });
    sent.delete(key);
  }
}
const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) useReferenceStore.getState().reset();
  else clearAccepted();
});
if (import.meta.hot) import.meta.hot.dispose(() => { unsubscribe(); useReferenceStore.getState().reset(); });
