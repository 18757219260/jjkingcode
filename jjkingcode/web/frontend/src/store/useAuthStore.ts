import { create } from 'zustand';
import { ApiError, apiRequest } from '@/lib/api';
import type { UserInfo } from '@/types/session';
import { useChatStore } from './useChatStore';

interface AuthState {
  user: UserInfo | null;
  loading: boolean;
  hasUsers: boolean;
  noAuth: boolean;
  error: string | null;
  checkAuth: () => Promise<void>;
  login: (username: string, password: string) => Promise<void>;
  register: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

let generation = 0;

export const useAuthStore = create<AuthState>((set) => {
  const bind = (user: UserInfo | null) => {
    useChatStore.getState().bindUser(user?.id ?? null);
    set({ user });
  };
  const authenticate = async (path: string, username: string, password: string) => {
    const ticket = ++generation;
    const response = await apiRequest<{ ok: boolean; user: UserInfo }>(path, {
      method: 'POST', body: JSON.stringify({ username, password }),
    });
    if (ticket !== generation) return;
    bind(response.user);
    set({ hasUsers: true, loading: false, error: null });
  };
  return {
    user: null, loading: true, hasUsers: true, noAuth: false, error: null,
    async checkAuth() {
      const ticket = ++generation;
      set({ loading: true, error: null });
      try {
        const bootstrap = await apiRequest<{ has_users: boolean; no_auth: boolean }>('/api/auth/bootstrap');
        if (ticket !== generation) return;
        set({ hasUsers: bootstrap.has_users, noAuth: bootstrap.no_auth });
        const identity = await apiRequest<{ user: UserInfo }>('/api/auth/whoami');
        if (ticket === generation) bind(identity.user);
      } catch (error) {
        if (ticket !== generation) return;
        bind(null);
        if (!(error instanceof ApiError && error.status === 401)) {
          set({ error: error instanceof Error ? error.message : '无法连接工作台服务。' });
        }
      } finally {
        if (ticket === generation) set({ loading: false });
      }
    },
    login: (username, password) => authenticate('/api/auth/login', username, password),
    register: (username, password) => authenticate('/api/auth/register', username, password),
    async logout() {
      const ticket = ++generation;
      try {
        await apiRequest('/api/auth/logout', { method: 'POST' });
      } finally {
        if (ticket === generation) {
          bind(null);
          set({ loading: false });
        }
      }
    },
  };
});
