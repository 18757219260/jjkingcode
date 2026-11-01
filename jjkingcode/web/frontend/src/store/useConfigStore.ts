import { create } from 'zustand';
import type { JsonValue } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { useChatStore } from './useChatStore';

export interface SafeConfig {
  model?: string; permission_mode?: string; max_tokens?: number;
  thinking?: boolean; verbose?: boolean; thinking_budget?: number;
  tool_profile?: string; optional_features?: JsonValue; input_suggest?: boolean;
  api_keys_configured: Record<string, boolean>;
}
export interface ProviderInfo {
  provider: string; models: string[]; context_limit: number;
  needs_api_key: boolean; has_api_key: boolean;
}
interface State {
  bySession: Record<string, SafeConfig>;
  errors: Record<string, string>;
  models: ProviderInfo[];
  reset: () => void;
  fetchConfig: (sid: string) => Promise<void>;
  updateConfig: (sid: string, key: string, value: JsonValue) => Promise<void>;
  fetchModels: () => Promise<void>;
}

const writes = new Map<string, Promise<void>>();
const revisions = new Map<string, number>();
export const useConfigStore = create<State>((set) => ({
  bySession: {}, errors: {}, models: [],
  reset() { writes.clear(); revisions.clear(); set({ bySession: {}, errors: {}, models: [] }); },
  async fetchConfig(sid) {
    const uid = useChatStore.getState().userId;
    const identity = useChatStore.getState().identityVersion;
    await writes.get(sid)?.catch(() => {});
    const revision = (revisions.get(sid) ?? 0) + 1;
    revisions.set(sid, revision);
    try {
      const config = await apiRequest<SafeConfig>(`/api/config?sid=${encodeURIComponent(sid)}`);
      if (uid === useChatStore.getState().userId && identity === useChatStore.getState().identityVersion && revisions.get(sid) === revision) {
        set((state) => ({ bySession: { ...state.bySession, [sid]: config }, errors: { ...state.errors, [sid]: '' } }));
      }
    } catch (error) {
      if (uid === useChatStore.getState().userId && identity === useChatStore.getState().identityVersion && revisions.get(sid) === revision) {
        set((state) => ({ errors: { ...state.errors, [sid]: error instanceof Error ? error.message : '配置读取失败。' } }));
      }
    }
  },
  async updateConfig(sid, key, value) {
    const uid = useChatStore.getState().userId;
    const identity = useChatStore.getState().identityVersion;
    const work = (writes.get(sid) ?? Promise.resolve()).catch(() => {}).then(async () => {
      if (uid !== useChatStore.getState().userId || identity !== useChatStore.getState().identityVersion) return;
      revisions.set(sid, (revisions.get(sid) ?? 0) + 1);
      const config = await apiRequest<SafeConfig>('/api/config', {
        method: 'PATCH', body: JSON.stringify({ session_id: sid, config: { [key]: value } }),
      });
      if (uid === useChatStore.getState().userId && identity === useChatStore.getState().identityVersion) {
        set((state) => ({ bySession: { ...state.bySession, [sid]: config }, errors: { ...state.errors, [sid]: '' } }));
      }
    });
    writes.set(sid, work);
    try { await work; }
    finally { if (writes.get(sid) === work) writes.delete(sid); }
  },
  async fetchModels() {
    const uid = useChatStore.getState().userId;
    const identity = useChatStore.getState().identityVersion;
    const result = await apiRequest<{ providers: ProviderInfo[] }>('/api/models');
    if (uid === useChatStore.getState().userId && identity === useChatStore.getState().identityVersion) set({ models: result.providers });
  },
}));

const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.userId !== previous.userId) useConfigStore.getState().reset();
});
if (import.meta.hot) import.meta.hot.dispose(unsubscribe);
