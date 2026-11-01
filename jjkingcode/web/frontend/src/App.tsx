import { useEffect, useRef } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useAuthStore } from '@/store/useAuthStore';
import { useChatStore } from '@/store/useChatStore';
import { emptySession, isBusy } from '@/store/chatReducer';
import { useSessionStore } from '@/store/useSessionStore';
import { useConfigStore } from '@/store/useConfigStore';
import { AppLayout } from '@/components/layout/AppLayout';
import { LoginModal } from '@/components/auth/LoginModal';
import { Loading } from '@/components/Feedback';

function OwnedWorkspace() {
  const user = useAuthStore((state) => state.user)!;
  const identity = useChatStore((state) => state.identityVersion);
  const sid = useChatStore((state) => state.activeSessionId);
  const sessionVersion = useChatStore((state) => state.sessionVersion);
  const busy = useChatStore((state) => sid ? isBusy(state.sessions[sid] ?? emptySession()) : false);
  const resourceVersion = useChatStore((state) => sid ? state.sessions[sid]?.resourceVersion ?? 0 : 0);
  const sessionIds = useSessionStore(useShallow((state) => state.sessions.map((item) => item.id)));
  const sessionLoading = useSessionStore((state) => state.loading);
  const sessionError = useSessionStore((state) => state.error);
  const restored = useRef(false);
  useEffect(() => {
    if (restored.current || sessionLoading || sessionError || !sessionIds.length) return;
    restored.current = true;
    try {
      const saved = sessionStorage.getItem(`cc.last-session.${user.id}`);
      if (!useChatStore.getState().activeSessionId && saved && sessionIds.includes(saved)) {
        useChatStore.getState().connectSession(saved);
      }
    } catch { /* Browsing state is optional; messages are not stored here. */ }
  }, [user.id, identity, sessionIds, sessionLoading, sessionError]);
  useEffect(() => {
    void useSessionStore.getState().fetchSessionsAndFolders();
    if (!busy) return;
    const timer = setInterval(() => { void useSessionStore.getState().fetchSessionsAndFolders(); }, 5000);
    return () => clearInterval(timer);
  }, [user.id, sessionVersion, resourceVersion, busy]);
  useEffect(() => {
    if (sid) {
      void useConfigStore.getState().fetchConfig(sid);
      try { sessionStorage.setItem(`cc.last-session.${user.id}`, sid); } catch { /* Optional metadata only. */ }
    }
  }, [sid, user.id]);
  return <AppLayout />;
}

export function App() {
  const { user, loading, checkAuth } = useAuthStore();
  const identity = useChatStore((state) => state.identityVersion);
  useEffect(() => { void checkAuth(); }, [checkAuth]);
  if (loading && !user) return <main className="flex h-dvh items-center justify-center"><Loading text="正在连接工作台…" /></main>;
  return user ? <OwnedWorkspace key={`${user.id}:${identity}`} /> : <LoginModal />;
}
