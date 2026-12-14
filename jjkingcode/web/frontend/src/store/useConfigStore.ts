import { create } from 'zustand';
import type { GatewayCatalogue, JsonValue } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import type { ProviderCheckResult } from '@/lib/providerHealth';
import { useChatStore } from './useChatStore';
import { useMapStore } from './useMapStore';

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
  providerChecks: Record<string, ProviderCheckResult>;
  checkingProviders: Record<string, boolean>;
  refreshGateway: (sid: string, provider: 'requesty' | 'runcrate') => Promise<void>;
  checkProvider: (sid: string, provider: string, opts?: { force?: boolean }) => Promise<ProviderCheckResult | null>;
  clearProviderCheck: (provider?: string) => void;
  reset: () => void;
  fetchConfig: (sid: string) => Promise<void>;
  updateConfig: (sid: string, key: string, value: JsonValue) => Promise<void>;
  updateConfigPatch: (sid: string, patch: Record<string, JsonValue>) => Promise<void>;
  fetchModels: () => Promise<void>;
}

const MAP_KEY_FIELDS = new Set(['amap_key', 'amap_security_key', 'tianditu_key']);
const writes = new Map<string, Promise<void>>();
const revisions = new Map<string, number>();
const inflightChecks = new Map<string, Promise<ProviderCheckResult | null>>();

function touchedProvidersFromPatch(patch: Record<string, JsonValue>): {
  invalidate: Set<string>;
  cleared: Set<string>;
} {
  const invalidate = new Set<string>();
  const cleared = new Set<string>();
  for (const [key, val] of Object.entries(patch)) {
    if (key.endsWith('_api_key')) {
      const prov = key.slice(0, -'_api_key'.length);
      if (prov) {
        invalidate.add(prov);
        if (val === '') cleared.add(prov);
      }
    } else if (key === 'custom_base_url') {
      invalidate.add('custom');
      if (val === '') cleared.add('custom');
    } else if (key === 'ollama_base_url') {
      invalidate.add('ollama');
    }
  }
  return { invalidate, cleared };
}

export const useConfigStore = create<State>((set, get) => ({
  bySession: {}, errors: {}, models: [], catalogues: {}, providerChecks: {}, checkingProviders: {},
  reset() {
    writes.clear();
    revisions.clear();
    inflightChecks.clear();
    set({ bySession: {}, errors: {}, models: [], catalogues: {}, providerChecks: {}, checkingProviders: {} });
  },
  clearProviderCheck(provider) {
    set((state) => {
      if (!provider) return { providerChecks: {} };
      if (!(provider in state.providerChecks)) return state;
      const next = { ...state.providerChecks };
      delete next[provider];
      return { providerChecks: next };
    });
  },
  async checkProvider(sid, provider, opts) {
    if (!sid || !provider) return null;
    if (!opts?.force) {
      const existing = get().providerChecks[provider];
      if (existing) return existing;
      const inflight = inflightChecks.get(provider);
      if (inflight) return inflight;
    }
    const uid = useChatStore.getState().userId;
    const identity = useChatStore.getState().identityVersion;
    set((state) => ({ checkingProviders: { ...state.checkingProviders, [provider]: true } }));
    let task!: Promise<ProviderCheckResult | null>;
    task = (async (): Promise<ProviderCheckResult | null> => {
      try {
        const res = await apiRequest<{
          ok?: boolean;
          status?: string;
          http_status?: number | null;
          latency_ms?: number;
          message?: string;
        }>('/api/providers/check', {
          method: 'POST',
          body: JSON.stringify({ session_id: sid, provider }),
        });
        if (uid !== useChatStore.getState().userId || identity !== useChatStore.getState().identityVersion) {
          return null;
        }
        const normalized: ProviderCheckResult =
          typeof res?.ok === 'boolean'
            ? {
                ok: res.ok,
                status: typeof res.status === 'string' ? res.status : res.ok ? 'ok' : 'error',
                http_status: res.http_status ?? null,
                latency_ms: typeof res.latency_ms === 'number' ? res.latency_ms : 0,
                message: typeof res.message === 'string' ? res.message : '',
                checked_at: Date.now(),
              }
            : {
                ok: false,
                status: 'error',
                http_status: null,
                latency_ms: 0,
                message: '检测响应异常',
                checked_at: Date.now(),
              };
        set((state) => ({
          providerChecks: { ...state.providerChecks, [provider]: normalized },
        }));
        return normalized;
      } catch (error) {
        if (uid !== useChatStore.getState().userId || identity !== useChatStore.getState().identityVersion) {
          return null;
        }
        const failed: ProviderCheckResult = {
          ok: false,
          status: 'error',
          http_status: null,
          latency_ms: 0,
          message: error instanceof Error ? error.message : '检测失败',
          checked_at: Date.now(),
        };
        set((state) => ({
          providerChecks: { ...state.providerChecks, [provider]: failed },
        }));
        return failed;
      } finally {
        if (inflightChecks.get(provider) === task) inflightChecks.delete(provider);
        set((state) => {
          if (!(provider in state.checkingProviders)) return state;
          const next = { ...state.checkingProviders };
          delete next[provider];
          return { checkingProviders: next };
        });
      }
    })();
    inflightChecks.set(provider, task);
    return task;
  },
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
    return get().updateConfigPatch(sid, { [key]: value });
  },
  async updateConfigPatch(sid, patch) {
    const uid = useChatStore.getState().userId;
    const identity = useChatStore.getState().identityVersion;
    const work = (writes.get(sid) ?? Promise.resolve()).catch(() => {}).then(async () => {
      if (uid !== useChatStore.getState().userId || identity !== useChatStore.getState().identityVersion) return;
      revisions.set(sid, (revisions.get(sid) ?? 0) + 1);
      const config = await apiRequest<SafeConfig>('/api/config', {
        method: 'PATCH', body: JSON.stringify({ session_id: sid, config: patch }),
      });
      if (uid === useChatStore.getState().userId && identity === useChatStore.getState().identityVersion) {
        const keys = Object.keys(patch);
        const touchesApiKey = keys.some((k) => k.endsWith('_api_key'));
        const touchesModelDir = touchesApiKey || keys.includes('custom_base_url');
        const touchesMapKey = keys.some((k) => MAP_KEY_FIELDS.has(k));
        const { invalidate, cleared } = touchedProvidersFromPatch(patch);
        set((state) => {
          const nextBySession: Record<string, SafeConfig> = { ...state.bySession };
          if (touchesMapKey || touchesApiKey || cleared.size > 0) {
            for (const [otherSid, otherConfig] of Object.entries(nextBySession)) {
              if (otherSid !== sid) {
                const otherModel = String(otherConfig.model ?? '');
                const otherProv = otherModel.includes('/') ? otherModel.split('/', 1)[0] : '';
                const syncClearedModel =
                  cleared.size > 0 && otherProv && cleared.has(otherProv) && 'model' in config;
                nextBySession[otherSid] = {
                  ...otherConfig,
                  api_keys_configured: config.api_keys_configured,
                  ...(syncClearedModel ? { model: config.model } : {}),
                };
              }
            }
          }
          nextBySession[sid] = config;
          let nextChecks = state.providerChecks;
          if (invalidate.size > 0) {
            nextChecks = { ...state.providerChecks };
            for (const prov of invalidate) delete nextChecks[prov];
          }
          return {
            bySession: nextBySession,
            errors: { ...state.errors, [sid]: '' },
            providerChecks: nextChecks,
            ...(touchesApiKey ? { catalogues: {} } : {}),
          };
        });
        if (touchesModelDir) {
          void useConfigStore.getState().fetchModels().catch(() => {});
        }
        if (touchesMapKey) {
          useMapStore.getState().invalidateBasemaps();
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
