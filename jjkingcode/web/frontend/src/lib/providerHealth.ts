export const SLOW_PROVIDER_LATENCY_MS = 3000;

export interface ProviderCheckResult {
  ok: boolean;
  status: string;
  http_status?: number | null;
  latency_ms: number;
  message: string;
  checked_at: number;
}

export type ProviderHealthTone = 'ok' | 'warn' | 'error' | 'muted';

export interface ProviderHealthView {
  tone: ProviderHealthTone;
  dotClass: string;
  textClass: string;
  sidebarLabel: string;
  rowStatusLabel: string;
  tooltip: string;
  openSettingsOnClick: boolean;
}

const PROVIDER_SHORT_NAMES: Record<string, string> = {
  deepseek: 'DeepSeek',
  qwen: 'Qwen',
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  gemini: 'Gemini',
  kimi: 'Kimi',
  minimax: 'MiniMax',
  zhipu: 'GLM',
  requesty: 'Requesty',
  runcrate: 'Runcrate',
  ollama: 'Ollama',
  lmstudio: 'LM Studio',
  openrouter: 'OpenRouter',
  nim: 'NIM',
  litellm: 'LiteLLM',
  custom: '自定义',
};

export function providerShortName(provider: string): string {
  return PROVIDER_SHORT_NAMES[provider] ?? provider;
}

export function providerNeedsApiKey(provider: string): boolean {
  return Boolean(provider) && !['ollama', 'lmstudio', 'custom'].includes(provider);
}

export function resolveProviderHealth(params: {
  provider: string;
  model?: string;
  configured: boolean;
  customBaseUrl?: string;
  checking: boolean;
  result?: ProviderCheckResult | null;
}): ProviderHealthView {
  const { provider, model, configured, customBaseUrl, checking, result } = params;
  if (!provider) {
    return {
      tone: 'error',
      dotClass: 'bg-destructive',
      textClass: 'text-destructive',
      sidebarLabel: '未配置模型',
      rowStatusLabel: '未配置模型',
      tooltip: '尚未配置可用对话模型，点击打开设置添加模型提供商。',
      openSettingsOnClick: true,
    };
  }

  const short = providerShortName(provider);
  const modelSuffix = model ? ` (${model})` : '';

  if (provider === 'custom' && !(customBaseUrl ?? '').trim()) {
    return {
      tone: 'error',
      dotClass: 'bg-destructive',
      textClass: 'text-destructive',
      sidebarLabel: `${short} · 未配地址`,
      rowStatusLabel: '未配置接口地址',
      tooltip: `自定义模型未填写 Base URL${modelSuffix}，点击打开设置。`,
      openSettingsOnClick: true,
    };
  }

  if (providerNeedsApiKey(provider) && !configured) {
    return {
      tone: 'error',
      dotClass: 'bg-destructive',
      textClass: 'text-destructive',
      sidebarLabel: `${short} · 未配密钥`,
      rowStatusLabel: '未配置 API 密钥',
      tooltip: `${short} 尚未配置 API 密钥${modelSuffix}，点击打开设置。`,
      openSettingsOnClick: true,
    };
  }

  if (checking) {
    return {
      tone: 'warn',
      dotClass: 'bg-ochre',
      textClass: 'text-ochre',
      sidebarLabel: `${short} · 检测中`,
      rowStatusLabel: '检测中…',
      tooltip: `正在检测 ${short}${modelSuffix} 连通性…`,
      openSettingsOnClick: false,
    };
  }

  if (result?.status === 'unsupported') {
    return {
      tone: 'muted',
      dotClass: 'bg-muted-foreground/45',
      textClass: 'text-muted-foreground',
      sidebarLabel: `${short} · 未检测`,
      rowStatusLabel: result.message || '暂不支持检测',
      tooltip: `${result.message || '暂不支持检测'}${modelSuffix}`,
      openSettingsOnClick: false,
    };
  }

  if (result?.ok === true) {
    const latency = Number.isFinite(result.latency_ms) ? result.latency_ms : 0;
    if (latency >= SLOW_PROVIDER_LATENCY_MS) {
      return {
        tone: 'warn',
        dotClass: 'bg-ochre',
        textClass: 'text-ochre',
        sidebarLabel: `${short} · 较慢`,
        rowStatusLabel: `较慢 · ${latency}ms`,
        tooltip: `${short}${modelSuffix} 响应较慢（${latency}ms），点击重新检测`,
        openSettingsOnClick: false,
      };
    }
    return {
      tone: 'ok',
      dotClass: 'bg-agri',
      textClass: 'text-agri',
      sidebarLabel: `${short} · 连通`,
      rowStatusLabel: latency > 0 ? `连通 · ${latency}ms` : '连通正常',
      tooltip: `${short}${modelSuffix} 连通正常（${latency}ms），点击重新检测`,
      openSettingsOnClick: false,
    };
  }

  if (result && !result.ok) {
    if (result.status === 'rate_limited') {
      return {
        tone: 'warn',
        dotClass: 'bg-ochre',
        textClass: 'text-ochre',
        sidebarLabel: `${short} · 限流`,
        rowStatusLabel: result.message || '当前限流 (HTTP 429)',
        tooltip: `${short}${modelSuffix}：${result.message || '当前限流'}，点击重新检测`,
        openSettingsOnClick: false,
      };
    }
    const reason = result.message || '连接不可用';
    return {
      tone: 'error',
      dotClass: 'bg-destructive',
      textClass: 'text-destructive',
      sidebarLabel: `${short} · 不可用`,
      rowStatusLabel: reason,
      tooltip: `${short}${modelSuffix} 不可用：${reason}，点击重新检测`,
      openSettingsOnClick: false,
    };
  }

  return {
    tone: 'muted',
    dotClass: 'bg-muted-foreground/45',
    textClass: 'text-muted-foreground',
    sidebarLabel: `${short} · 未检测`,
    rowStatusLabel: '',
    tooltip: `${short}${modelSuffix} 尚未检测，点击检测连通性`,
    openSettingsOnClick: false,
  };
}
