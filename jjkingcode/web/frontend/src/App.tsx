import { useEffect, useRef } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useBootstrapStore } from '@/store/useBootstrapStore';
import { useChatStore } from '@/store/useChatStore';
import { emptySession, isBusy } from '@/store/chatReducer';
import { useProjectStore } from '@/store/useProjectStore';
import { useSessionStore } from '@/store/useSessionStore';
import { useConfigStore } from '@/store/useConfigStore';
import { AppLayout } from '@/components/layout/AppLayout';
import { ErrorNotice, Loading } from '@/components/Feedback';

function WorkspaceShell() {
  const defaultProjectId = useBootstrapStore((state) => state.defaultProjectId);
  const activeProjectId = useProjectStore((state) => state.activeProjectId);
  const sid = useChatStore((state) => state.activeSessionId);
  const sessionVersion = useChatStore((state) => state.sessionVersion);
  const busy = useChatStore((state) => sid ? isBusy(state.sessions[sid] ?? emptySession()) : false);
  const resourceVersion = useChatStore((state) => sid ? state.sessions[sid]?.resourceVersion ?? 0 : 0);
  const sessionIds = useSessionStore(useShallow((state) => state.sessions.map((item) => item.id)));
  const sessionLoading = useSessionStore((state) => state.loading);
  const sessionError = useSessionStore((state) => state.error);
  const restoration = useRef<{ projectId: string | null; done: boolean }>({ projectId: null, done: false });

  useEffect(() => {
    void useProjectStore.getState().fetchProjects(defaultProjectId);
  }, [defaultProjectId]);

  useEffect(() => {
    if (restoration.current.projectId !== activeProjectId) {
      restoration.current = { projectId: activeProjectId, done: false };
    }
    if (!activeProjectId || restoration.current.done || sessionLoading || sessionError || !sessionIds.length) return;
    restoration.current.done = true;
    if (useChatStore.getState().activeSessionId) return;
    let saved: string | null = null;
    try {
      saved = sessionStorage.getItem(`cc.last-session.${activeProjectId}`);
    } catch { /* Browsing state is optional; messages are not stored here. */ }
    useChatStore.getState().connectSession(saved && sessionIds.includes(saved) ? saved : sessionIds[0]);
  }, [activeProjectId, sessionIds, sessionLoading, sessionError]);

  useEffect(() => {
    if (!activeProjectId) return;
    void useSessionStore.getState().fetchSessionsAndFolders(activeProjectId);
    if (!busy) return;
    const timer = setInterval(() => {
      void useSessionStore.getState().fetchSessionsAndFolders(activeProjectId);
    }, 5000);
    return () => clearInterval(timer);
  }, [activeProjectId, sessionVersion, resourceVersion, busy]);

  useEffect(() => {
    if (sid) {
      void useConfigStore.getState().fetchConfig(sid);
      if (activeProjectId) {
        try { sessionStorage.setItem(`cc.last-session.${activeProjectId}`, sid); } catch { /* Optional metadata only. */ }
      }
    }
  }, [sid, activeProjectId]);

  return <AppLayout />;
}

export function App() {
  const { ready, loading, error, bootstrap } = useBootstrapStore();
  useEffect(() => { void bootstrap(); }, [bootstrap]);
  if (loading && !ready) {
    return <main className="flex h-dvh items-center justify-center"><Loading text="加载中…" /></main>;
  }
  if (!ready) {
    return (
      <main className="flex h-dvh items-center justify-center p-6">
        <div className="w-full max-w-md space-y-4">
          <ErrorNotice message={error ?? '无法连接服务，请重试。'} onRetry={() => { void bootstrap(); }} />
        </div>
      </main>
    );
  }
  return <WorkspaceShell />;
}
