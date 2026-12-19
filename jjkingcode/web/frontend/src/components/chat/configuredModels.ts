import { useMemo } from 'react';
import { useConfigStore } from '@/store/useConfigStore';

export const PROVIDER_TITLES: Record<string, string> = {
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  gemini: 'Google Gemini',
  deepseek: 'DeepSeek',
  qwen: 'Qwen 通义',
  kimi: 'Kimi',
  minimax: 'MiniMax',
  zhipu: '智谱 GLM',
  openrouter: 'OpenRouter',
  nim: 'NVIDIA NIM',
  litellm: 'LiteLLM',
  ollama: 'Ollama 本地',
  lmstudio: 'LM Studio',
  requesty: 'Requesty',
  runcrate: 'Runcrate',
  custom: '自定义模型',
};

export interface ProviderModelGroup {
  provider: string;
  label: string;
  models: string[];
}

export function shortModelName(modelId: string | undefined): string {
  if (!modelId) return '选择模型';
  const idx = modelId.indexOf('/');
  return idx >= 0 ? modelId.slice(idx + 1) : modelId;
}

/**
 * Models the user can actually switch to: providers with a configured key,
 * plus their live gateway catalogues and the active model.
 */
export function useConfiguredModelGroups(sid: string | null): {
  groups: ProviderModelGroup[];
  currentModel: string;
} {
  const config = useConfigStore((state) => (sid ? state.bySession[sid] : undefined));
  const models = useConfigStore((state) => state.models);
  const catalogues = useConfigStore((state) => state.catalogues);
  const currentModel = config?.model ?? '';
  const keys = config?.api_keys_configured;

  const groups = useMemo(() => {
    const result: ProviderModelGroup[] = [];
    const seenProviders = new Set<string>();

    for (const info of models) {
      const configured = (info.configured_in_app ?? info.has_api_key) || keys?.[info.provider] === true;
      if (!configured) continue;

      const catKey = sid ? `${sid}:${info.provider}` : '';
      const catModels = (catKey && catalogues[catKey]?.models.map((m) => m.id)) || [];
      const list = Array.from(
        new Set([
          ...info.models.map((m) => (m.includes('/') ? m : `${info.provider}/${m}`)),
          ...catModels.map((m) => (m.startsWith(`${info.provider}/`) ? m : `${info.provider}/${m}`)),
        ]),
      );
      if (list.length > 0) {
        seenProviders.add(info.provider);
        result.push({ provider: info.provider, label: PROVIDER_TITLES[info.provider] ?? info.provider, models: list });
      }
    }

    // Configured gateway catalogues are only known after a refresh.
    for (const gw of ['requesty', 'runcrate'] as const) {
      if (seenProviders.has(gw)) continue;
      if (keys?.[gw] !== true) continue;
      const catKey = sid ? `${sid}:${gw}` : '';
      const catModels = (catKey && catalogues[catKey]?.models.map((m) => m.id)) || [];
      if (catModels.length > 0) {
        seenProviders.add(gw);
        result.push({
          provider: gw,
          label: PROVIDER_TITLES[gw] ?? gw,
          models: catModels.map((m) => (m.startsWith(`${gw}/`) ? m : `${gw}/${m}`)),
        });
      }
    }

    const currentProv = currentModel.includes('/') ? currentModel.split('/', 1)[0] : '';
    const currentProvConfigured = Boolean(
      currentProv && (
        models.some((m) => m.provider === currentProv
          && ((m.configured_in_app ?? m.has_api_key) || keys?.[currentProv] === true))
        || keys?.[currentProv] === true
      ),
    );
    if (currentModel && currentProvConfigured && !result.some((g) => g.models.includes(currentModel))) {
      const prov = currentProv || 'custom';
      result.unshift({ provider: prov, label: PROVIDER_TITLES[prov] ?? prov, models: [currentModel] });
    }
    return result;
  }, [models, catalogues, keys, sid, currentModel]);

  return { groups, currentModel };
}
