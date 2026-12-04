import { useEffect, useRef } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useAuthStore } from '@/store/useAuthStore';
import { useChatStore } from '@/store/useChatStore';
import { emptySession, isBusy } from '@/store/chatReducer';
import { useProjectStore } from '@/store/useProjectStore';
import { useSessionStore } from '@/store/useSessionStore';
import { useConfigStore } from '@/store/useConfigStore';
import { AppLayout } from '@/components/layout/AppLayout';
import { ErrorNotice, Loading } from '@/components/Feedback';

function OwnedWorkspace() {
  const defaultProjectId = useAuthStore((state) => state.defaultProjectId);
  const activeProjectId = useProjectStore((state) => state.activeProjectId);
  const sid = useChatStore((state) => state.activeSessionId);
  const sessionVersion = useChatStore((state) => state.sessionVersion);
  const busy = useChatStore((state) => sid ? isBusy(state.sessions[sid] ?? emptySession()) : false);
  const resourceVersion = useChatStore((state) => sid ? state.sessions[sid]?.resourceVersion ?? 0 : 0);
  const sessionIds = useSessionStore(useShallow((state) => state.sessions.map((item) => item.id)));
  const sessionLoading = useSessionStore((state) => state.loading);
  const sessionError = useSessionStore((state) => state.error);
  const restoredForProject = useRef<string | null>(null);

  useEffect(() => {
    void useProjectStore.getState().fetchProjects(defaultProjectId);
  }, [defaultProjectId]);

  useEffect(() => {
    if (!activeProjectId) return;
    if (restoredForProject.current === activeProjectId || sessionLoading || sessionError || !sessionIds.length) return;
    restoredForProject.current = activeProjectId;
    try {
      const saved = sessionStorage.getItem(`cc.last-session.${activeProjectId}`);
      if (!useChatStore.getState().activeSessionId && saved && sessionIds.includes(saved)) {
        useChatStore.getState().connectSession(saved);
      } else if (!useChatStore.getState().activeSessionId && sessionIds[0]) {
        useChatStore.getState().connectSession(sessionIds[0]);
      }
    } catch { /* Browsing state is optional; messages are not stored here. */ }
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
  const { ready, loading, error, checkAuth } = useAuthStore();
  useEffect(() => { void checkAuth(); }, [checkAuth]);
  if (loading && !ready) {
    return <main className="flex h-dvh items-center justify-center"><Loading text="加载中…" /></main>;
  }
  if (!ready) {
    return (
      <main className="flex h-dvh items-center justify-center p-6">
        <div className="w-full max-w-md space-y-4">
          <ErrorNotice message={error ?? '无法连接服务，请重试。'} onRetry={() => { void checkAuth(); }} />
        </div>
      </main>
    );
  }
  return <OwnedWorkspace />;
}
