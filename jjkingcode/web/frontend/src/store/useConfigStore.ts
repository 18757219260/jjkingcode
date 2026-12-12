import { create } from 'zustand';
import type { GatewayCatalogue, JsonValue } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { useChatStore } from './useChatStore';

export interface CustomVisionDeclaration {
  provider: 'custom' | 'lmstudio';
  endpoint: string;
  model: string;
  image_input: boolean;
  with_tools: boolean;
}

export interface VisionStatus {
  native: boolean | null;
  fallback_model: string | null;
  available: boolean;
  ocr_available: boolean;
  custom_image_input: boolean;
  custom_with_tools?: boolean;
  custom_declaration_active?: boolean;
}

export type ThinkingMode = 'effort' | 'toggle' | 'fixed_on' | 'none';
export type ReasoningEffort = 'off' | 'on' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';

export interface ThinkingCapabilityView {
  mode: ThinkingMode;
  options: ReasoningEffort[];
  default: ReasoningEffort | null;
  effective: ReasoningEffort | null;
  supports_thought_stream: boolean;
  source: string;
}

export interface SafeConfig {
  model?: string; image_vision_model?: string; custom_image_input?: boolean;
  custom_base_url?: string; ollama_base_url?: string;
  custom_vision_declaration?: CustomVisionDeclaration | null;
  vision_status?: VisionStatus;
  thinking_capability?: ThinkingCapabilityView;
  speech_backend?: string;
  speech_reuse_llm_keys?: string[];
  speech_cloud_consent_target?: string;
  speech_keyterm_packs?: string[];
  speech_custom_keyterms?: string[];
  speech_send_custom_keyterms_to_cloud?: boolean;
  permission_mode?: string; max_tokens?: number;
  thinking?: boolean; show_thinking?: boolean; thinking_budget?: number;
  reasoning_effort?: '' | ReasoningEffort;
  tool_profile?: string; optional_features?: JsonValue;
  max_model_requests_per_run?: number;
  model_limits?: Record<string, { context_window: number; max_output_tokens: number }>;
  api_keys_configured: Record<string, boolean>;
}
export interface ProviderInfo {
  provider: string; models: string[]; vision_models?: string[]; context_limit: number;
  needs_api_key: boolean; has_api_key: boolean; configured_in_app?: boolean;
}
interface State {
  bySession: Record<string, SafeConfig>;
  errors: Record<string, string>;
  models: ProviderInfo[];
  catalogues: Record<string, GatewayCatalogue>;
  refreshGateway: (sid: string, provider: 'requesty' | 'runcrate') => Promise<void>;
  reset: () => void;
  fetchConfig: (sid: string) => Promise<void>;
  updateConfig: (sid: string, key: string, value: JsonValue) => Promise<void>;
  fetchModels: () => Promise<void>;
}

const writes = new Map<string, Promise<void>>();
const revisions = new Map<string, number>();
export const useConfigStore = create<State>((set) => ({
  bySession: {}, errors: {}, models: [], catalogues: {},
  reset() { writes.clear(); revisions.clear(); set({ bySession: {}, errors: {}, models: [], catalogues: {} }); },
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
        set((state) => ({ bySession: { ...state.bySession, [sid]: config }, errors: { ...state.errors, [sid]: '' },
          ...(key.endsWith('_api_key') ? { catalogues: {} } : {}) }));
        if (key.endsWith('_api_key') || key === 'custom_base_url') {
          void useConfigStore.getState().fetchModels().catch(() => {});
        }
      }
    });
    writes.set(sid, work);
    try { await work; }
    finally { if (writes.get(sid) === work) writes.delete(sid); }
  },
  async refreshGateway(sid, provider) {
    const uid = useChatStore.getState().userId;
    const identity = useChatStore.getState().identityVersion;
    await writes.get(sid)?.catch(() => {});
    const revision = revisions.get(sid) ?? 0;
    const result = await apiRequest<GatewayCatalogue>('/api/models/refresh', {
      method: 'POST', body: JSON.stringify({ session_id: sid, provider }),
    });
    if (uid !== useChatStore.getState().userId || identity !== useChatStore.getState().identityVersion
      || revision !== (revisions.get(sid) ?? 0)) return;
    set((state) => ({ catalogues: { ...state.catalogues, [`${sid}:${provider}`]: result } }));
    void useConfigStore.getState().fetchConfig(sid).catch(() => {});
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
