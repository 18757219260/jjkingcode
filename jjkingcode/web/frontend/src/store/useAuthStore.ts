import { create } from 'zustand';
import { apiRequest } from '@/lib/api';
import type { UserInfo } from '@/types/session';
import { useChatStore } from './useChatStore';

const LOCAL_USER: UserInfo = { id: 1, username: 'local', is_admin: true };

interface BootstrapResponse {
  ok?: boolean;
  has_users?: boolean;
  no_auth?: boolean;
  default_project_id?: string;
  default_project_path?: string;
}

interface AuthState {
  user: UserInfo | null;
  loading: boolean;
  ready: boolean;
  noAuth: boolean;
  defaultProjectId: string | null;
  defaultProjectPath: string | null;
  error: string | null;
  checkAuth: () => Promise<void>;
}

let generation = 0;

export const useAuthStore = create<AuthState>((set) => ({
  user: null,
  loading: true,
  ready: false,
  noAuth: true,
  defaultProjectId: null,
  defaultProjectPath: null,
  error: null,
  async checkAuth() {
    const ticket = ++generation;
    set({ loading: true, error: null });
    try {
      const bootstrap = await apiRequest<BootstrapResponse>('/api/auth/bootstrap');
      if (ticket !== generation) return;
      useChatStore.getState().bindUser(LOCAL_USER.id);
      set({
        user: LOCAL_USER,
        ready: true,
        noAuth: bootstrap.no_auth ?? true,
        defaultProjectId: bootstrap.default_project_id ?? null,
        defaultProjectPath: bootstrap.default_project_path ?? null,
        loading: false,
        error: null,
      });
    } catch (error) {
      if (ticket !== generation) return;
      set({
        loading: false,
        ready: false,
        error: error instanceof Error ? error.message : '无法连接服务，请重试。',
      });
    }
  },
}));
