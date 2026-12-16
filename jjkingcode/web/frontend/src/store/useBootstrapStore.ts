import { create } from 'zustand';
import { apiRequest } from '@/lib/api';

interface BootstrapResponse {
  ok?: boolean;
  default_project_id?: string;
  default_project_path?: string;
}

interface BootstrapState {
  loading: boolean;
  ready: boolean;
  defaultProjectId: string | null;
  defaultProjectPath: string | null;
  error: string | null;
  bootstrap: () => Promise<void>;
}

let generation = 0;

export const useBootstrapStore = create<BootstrapState>((set) => ({
  loading: true,
  ready: false,
  defaultProjectId: null,
  defaultProjectPath: null,
  error: null,
  async bootstrap() {
    const ticket = ++generation;
    set({ loading: true, error: null });
    try {
      const response = await apiRequest<BootstrapResponse>('/api/bootstrap');
      if (ticket !== generation) return;
      set({
        ready: true,
        defaultProjectId: response.default_project_id ?? null,
        defaultProjectPath: response.default_project_path ?? null,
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
