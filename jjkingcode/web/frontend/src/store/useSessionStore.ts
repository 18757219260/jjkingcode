import { create } from 'zustand';
import { apiRequest } from '@/lib/api';
import type { Session, Folder } from '@/types/session';
import { useChatStore } from './useChatStore';
import { useProjectStore } from './useProjectStore';

interface SessionState {
  sessions: Session[];
  folders: Folder[];
  activeFolderId: number | null;
  searchQuery: string;
  loading: boolean;
  error: string | null;
  reset: () => void;
  setSearchQuery: (query: string) => void;
  setActiveFolderId: (id: number | null) => void;
  setActiveSessionId: (id: string | null) => void;
  fetchSessionsAndFolders: (projectId?: string | null) => Promise<void>;
  createSession: (title?: string, folderId?: number | null) => Promise<string | null>;
  renameSession: (id: string, title: string) => Promise<void>;
  deleteSession: (id: string) => Promise<void>;
  moveSession: (id: string, folderId: number | null) => Promise<void>;
  createFolder: (name: string) => Promise<void>;
  renameFolder: (id: number, name: string) => Promise<void>;
  deleteFolder: (id: number) => Promise<void>;
  batchDelete: (ids: string[]) => Promise<void>;
}

let revision = 0;
let scopeVersion = 0;
let controller: AbortController | null = null;
const initial = {
  sessions: [] as Session[],
  folders: [] as Folder[],
  activeFolderId: null,
  searchQuery: '',
  loading: false,
  error: null,
};

// Pending mutations can complete on the server, but only their original
// workspace may apply the replies. This also covers switching away and back.
function captureScope() {
  const version = scopeVersion;
  return () => version === scopeVersion;
}

async function requestInScope<T>(stillCurrent: () => boolean, path: string, options: RequestInit) {
  try {
    const response = await apiRequest<T>(path, options);
    return stillCurrent() ? response : undefined;
  } catch (error) {
    if (stillCurrent()) throw error;
    return undefined;
  }
}

async function mutate(path: string, options: RequestInit): Promise<boolean> {
  const stillCurrent = captureScope();
  await requestInScope(stillCurrent, path, options);
  return stillCurrent();
}

export const useSessionStore = create<SessionState>((set, get) => ({
  ...initial,
  reset() {
    scopeVersion++;
    revision++;
    controller?.abort();
    controller = null;
    set(initial);
  },
  setSearchQuery: (searchQuery) => set({ searchQuery }),
  setActiveFolderId: (activeFolderId) => set({ activeFolderId }),
  setActiveSessionId(id) {
    if (id) useChatStore.getState().connectSession(id);
    else useChatStore.getState().disconnect();
  },
  async fetchSessionsAndFolders(explicitProjectId) {
    const activeProjectId = useProjectStore.getState().activeProjectId;
    const projectId = explicitProjectId ?? activeProjectId;
    if (useChatStore.getState().userId === null || projectId !== activeProjectId) return;
    const ticket = ++revision;
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    set({ loading: true, error: null });
    try {
      const [sessions, folders] = await Promise.all([
        apiRequest<{ sessions: Session[] }>(`/api/sessions${qs}`, { signal }),
        apiRequest<{ folders: Folder[] }>(`/api/folders${qs}`, { signal }),
      ]);
      if (ticket === revision) {
        set({ sessions: sessions.sessions, folders: folders.folders, loading: false });
      }
    } catch (error) {
      if (ticket !== revision) return;
      set({ loading: false, error: error instanceof Error ? error.message : '加载对话列表失败。' });
    }
  },
  async createSession(title = 'New chat', folderId = get().activeFolderId) {
    const stillCurrent = captureScope();
    const projectId = useProjectStore.getState().activeProjectId;
    const navigation = useChatStore.getState().navigationVersion;
    const response = await requestInScope<{ session: { id: string } }>(stillCurrent, '/api/sessions', {
      method: 'POST',
      body: JSON.stringify({ title, ...(projectId ? { project_id: projectId } : {}) }),
    });
    if (!response || !stillCurrent()) return null;
    const id = response.session.id;
    if (useChatStore.getState().navigationVersion === navigation) {
      useChatStore.getState().connectSession(id);
    }
    if (folderId !== null) {
      await get().moveSession(id, folderId);
    } else {
      await get().fetchSessionsAndFolders(projectId);
    }
    return stillCurrent() ? id : null;
  },
  async renameSession(id, title) {
    if (!await mutate(`/api/sessions/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify({ title }) })) return;
    await get().fetchSessionsAndFolders();
  },
  async deleteSession(id) {
    const stillCurrent = captureScope();
    const result = await requestInScope<{ ok: boolean }>(stillCurrent, `/api/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' });
    if (!result || !stillCurrent()) return;
    if (!result.ok) throw new Error('无法删除该对话，可能仍有任务在运行。');
    useChatStore.getState().evictSession(id);
    await get().fetchSessionsAndFolders();
  },
  async moveSession(id, folderId) {
    if (!await mutate(`/api/sessions/${encodeURIComponent(id)}/folder`, {
      method: 'PATCH', body: JSON.stringify({ folder_id: folderId }),
    })) return;
    await get().fetchSessionsAndFolders();
  },
  async createFolder(name) {
    const projectId = useProjectStore.getState().activeProjectId;
    if (!await mutate('/api/folders', {
      method: 'POST',
      body: JSON.stringify({ name, ...(projectId ? { project_id: projectId } : {}) }),
    })) return;
    await get().fetchSessionsAndFolders(projectId);
  },
  async renameFolder(id, name) {
    if (!await mutate(`/api/folders/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) })) return;
    await get().fetchSessionsAndFolders();
  },
  async deleteFolder(id) {
    const stillCurrent = captureScope();
    const result = await requestInScope<{ ok: boolean }>(stillCurrent, `/api/folders/${id}`, { method: 'DELETE' });
    if (!result || !stillCurrent()) return;
    if (!result.ok) throw new Error('无法删除该文件夹。');
    if (get().activeFolderId === id) set({ activeFolderId: null });
    await get().fetchSessionsAndFolders();
  },
  async batchDelete(ids) {
    const stillCurrent = captureScope();
    const result = await requestInScope<{ deleted: number; failed: string[] }>(stillCurrent, '/api/sessions/batch_delete', {
      method: 'POST', body: JSON.stringify({ ids }),
    });
    if (!result || !stillCurrent()) return;
    const failed = new Set(result.failed);
    for (const id of ids) {
      if (!failed.has(id)) useChatStore.getState().evictSession(id);
    }
    await get().fetchSessionsAndFolders();
    if (result.failed.length) throw new Error(`${result.failed.length} 个对话无法删除，可能仍有任务在运行。`);
  },
}));

const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) useSessionStore.getState().reset();
});
const unsubscribeProject = useProjectStore.subscribe((state, previous) => {
  if (state.activeProjectId !== previous.activeProjectId) {
    useChatStore.getState().clearSessions();
    useSessionStore.getState().reset();
  }
});
if (import.meta.hot) {
  import.meta.hot.dispose(() => {
    unsubscribe();
    unsubscribeProject();
  });
}
