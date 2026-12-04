import { create } from 'zustand';
import { apiRequest, ApiError } from '@/lib/api';
import { useChatStore } from './useChatStore';
import type { FileDocument, ArtifactItem } from '@/types/workbench';

export interface FileDraft {
  key: string; sid: string; rid: string; path: string; text: string; baseText: string;
  baseSha: string | null; revision: number; document: FileDocument; saving: boolean;
  error: string | null; conflict: boolean;
}
export interface ExecutionSpec {
  path: string; runtime: 'python' | 'node' | 'shell'; args: string[];
  include_paths: string[]; sha256: string; timeout: number; review_file?: string;
}
interface ExecutionReply { accepted: boolean; run_id: string; session_id: string }
interface State {
  documents: Record<string, FileDraft>;
  activeBySession: Record<string, string>;
  executionRequests: Record<string, { key: string; state: 'sending' | 'unknown' | 'accepted' }>;
  reset: () => void;
  open: (sid: string, rid: string, path: string, force?: boolean) => Promise<string>;
  create: (sid: string, rid: string, path: string) => string;
  setText: (key: string, text: string) => void;
  save: (key: string) => Promise<void>;
  closeDraft: (key: string) => void;
  publish: (key: string) => Promise<ArtifactItem | null>;
  execute: (rid: string, spec: ExecutionSpec) => Promise<ExecutionReply | null>;
}
const revisions = new Map<string, number>();
const maxBytes = 1024 * 1024;
export const draftDirty = (draft: FileDraft) => draft.baseSha === null || draft.text !== draft.baseText;
export const fileKey = (sid: string, rid: string, path: string) => JSON.stringify([sid, rid, path]);
function requireCapacity(documents: Record<string, FileDraft>, current?: FileDraft) {
  if (!current || !draftDirty(current)) {
    if (Object.values(documents).filter(draftDirty).length >= 20) throw new Error('最多保留 20 份未保存草稿，请先保存或关闭部分文件。');
  }
}
function put(draft: FileDraft, activate = true) {
  useFileStore.setState((state) => {
    const documents = { ...state.documents, [draft.key]: draft };
    const clean = Object.values(documents).filter((item) => !draftDirty(item) && item.key !== draft.key);
    for (const old of clean.slice(0, Math.max(0, clean.length - 5))) delete documents[old.key];
    return { documents, activeBySession: activate ? { ...state.activeBySession, [draft.sid]: draft.key } : state.activeBySession };
  });
}
function update(key: string, fn: (draft: FileDraft) => FileDraft) {
  useFileStore.setState((state) => state.documents[key] ? { documents: { ...state.documents, [key]: fn(state.documents[key]) } } : {});
}

export const useFileStore = create<State>((set, get) => ({
  documents: {}, activeBySession: {}, executionRequests: {},
  reset() { revisions.clear(); set({ documents: {}, activeBySession: {}, executionRequests: {} }); },
  async open(sid, rid, path, force = false) {
    const key = fileKey(sid, rid, path);
    const existing = get().documents[key];
    if (existing && draftDirty(existing) && !force) {
      set({ activeBySession: { ...get().activeBySession, [sid]: key } }); return key;
    }
    const identity = useChatStore.getState().identityVersion;
    const navigation = useChatStore.getState().navigationVersion;
    const ticket = (revisions.get(sid) ?? 0) + 1;
    revisions.set(sid, ticket);
    const before = existing?.revision;
    const document = await apiRequest<FileDocument>(`/api/runs/${encodeURIComponent(rid)}/file?path=${encodeURIComponent(path)}`);
    if (identity !== useChatStore.getState().identityVersion || revisions.get(sid) !== ticket
        || navigation !== useChatStore.getState().navigationVersion) return key;
    const current = get().documents[key];
    if (current && current.revision !== before && draftDirty(current)) {
      update(key, (value) => ({ ...value, error: '读取期间你有新编辑，已保留你的修改。' })); return key;
    }
    put({ key, sid, rid, path, text: document.text ?? '', baseText: document.text ?? '', baseSha: document.sha256,
      revision: 0, document, saving: false, error: null, conflict: false },
      revisions.get(sid) === ticket && navigation === useChatStore.getState().navigationVersion);
    return key;
  },
  create(sid, rid, path) {
    if (!path || path.length > 1024 || path.startsWith('/') || path.includes('\\') || path.split('/').some((part) => !part || part === '.' || part === '..')) {
      throw new Error('请输入有效的相对文件路径。');
    }
    const key = fileKey(sid, rid, path);
    if (get().documents[key]) { set({ activeBySession: { ...get().activeBySession, [sid]: key } }); return key; }
    requireCapacity(get().documents);
    put({ key, sid, rid, path, text: '', baseText: '', baseSha: null, revision: 0, saving: false, error: null, conflict: false,
      document: { path, text: '', sha256: '', size_bytes: 0, editable: true, reason: '' } });
    return key;
  },
  setText(key, text) {
    const draft = get().documents[key];
    if (!draft || text === draft.text) return;
    if (draft.baseSha === null || text !== draft.baseText) requireCapacity(get().documents, draft);
    if (text.length > maxBytes || (text.length > maxBytes / 4 && new TextEncoder().encode(text).byteLength > maxBytes)) {
      throw new Error('文本不能超过 1 MB，原内容已保留。');
    }
    update(key, (value) => ({ ...value, text, revision: value.revision + 1 }));
  },
  async save(key) {
    const draft = get().documents[key];
    if (!draft || draft.saving) return;
    const identity = useChatStore.getState().identityVersion;
    update(key, (value) => ({ ...value, saving: true, error: null }));
    try {
      const result = await apiRequest<{ sha256: string; size_bytes: number; saved: boolean }>(`/api/runs/${encodeURIComponent(draft.rid)}/file`, {
        method: 'PUT', body: JSON.stringify({ path: draft.path, text: draft.text, sha256: draft.baseSha }),
      });
      if (identity !== useChatStore.getState().identityVersion) return;
      update(key, (value) => ({ ...value, baseText: draft.text, baseSha: result.sha256, conflict: false,
        document: { ...value.document, text: draft.text, sha256: result.sha256, size_bytes: result.size_bytes } }));
    } catch (cause) {
      if (identity === useChatStore.getState().identityVersion) update(key, (value) => ({ ...value,
        conflict: cause instanceof ApiError && cause.status === 409,
        error: cause instanceof Error ? cause.message : '保存未确认，草稿已保留。' }));
    } finally { if (identity === useChatStore.getState().identityVersion) update(key, (value) => ({ ...value, saving: false })); }
  },
  closeDraft(key) {
    const documents = { ...get().documents };
    delete documents[key];
    const activeBySession = Object.fromEntries(Object.entries(get().activeBySession).filter(([, value]) => value !== key));
    set({ documents, activeBySession });
  },
  async publish(key) {
    const draft = get().documents[key];
    if (!draft || draftDirty(draft) || !draft.baseSha) throw new Error('请先保存文件再发布结果。');
    const identity = useChatStore.getState().identityVersion;
    const result = await apiRequest<ArtifactItem>(`/api/runs/${encodeURIComponent(draft.rid)}/publish`, {
      method: 'POST', body: JSON.stringify({ path: draft.path, sha256: draft.baseSha }),
    });
    return identity === useChatStore.getState().identityVersion ? result : null;
  },
  async execute(rid, spec) {
    const signature = JSON.stringify([rid, spec]);
    const old = get().executionRequests[signature];
    if (old?.state === 'sending') throw new Error('正在运行中，请勿重复点击。');
    const key = old?.state === 'unknown' ? old.key : crypto.randomUUID();
    const identity = useChatStore.getState().identityVersion;
    set({ executionRequests: { ...get().executionRequests, [signature]: { key, state: 'sending' } } });
    try {
      const result = await apiRequest<ExecutionReply>(`/api/runs/${encodeURIComponent(rid)}/execute`, {
        method: 'POST', body: JSON.stringify({ ...spec, request_key: key }),
      });
      if (identity !== useChatStore.getState().identityVersion) return null;
      set({ executionRequests: { ...get().executionRequests, [signature]: { key, state: 'accepted' } } });
      return result;
    } catch (cause) {
      if (identity === useChatStore.getState().identityVersion) {
        const requests = { ...get().executionRequests };
        if (cause instanceof ApiError && cause.status < 500) delete requests[signature];
        else requests[signature] = { key, state: 'unknown' };
        set({ executionRequests: requests });
      }
      throw cause;
    }
  },
}));

const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) useFileStore.getState().reset();
});
const beforeUnload = (event: BeforeUnloadEvent) => {
  if (Object.values(useFileStore.getState().documents).some(draftDirty)) {
    event.preventDefault(); event.returnValue = '';
  }
};
window.addEventListener('beforeunload', beforeUnload);
if (import.meta.hot) import.meta.hot.dispose(() => { unsubscribe(); window.removeEventListener('beforeunload', beforeUnload); });
