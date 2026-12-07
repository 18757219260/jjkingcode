import { useEffect, useId, useState } from 'react';
import {
  Check,
  ChevronRight,
  Code,
  Copy,
  Plus,
  Settings,
  X,
} from 'lucide-react';
import type { JsonValue } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { useConfigStore } from '@/store/useConfigStore';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { Capabilities } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from '@/components/ui/dialog';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { ErrorNotice, Loading } from '@/components/Feedback';
import { GatewayModels } from './GatewayModels';
import { ModelLimitsSettings } from './ModelLimitsSettings';
import { SpeechSettings } from './SpeechSettings';

export interface ProviderMeta {
  name: string;
  desc: string;
  keyName: string;
}

// Display labels and credential fields only. Model IDs come from the shared directory.
export const providerPresets: Record<string, ProviderMeta> = {
  deepseek: { name: 'DeepSeek', desc: '官方模型接口', keyName: 'deepseek_api_key' },
  qwen: { name: 'Qwen 通义千问', desc: '官方模型接口', keyName: 'qwen_api_key' },
  anthropic: { name: 'Anthropic', desc: '官方模型接口', keyName: 'anthropic_api_key' },
  openai: { name: 'OpenAI', desc: '官方模型接口', keyName: 'openai_api_key' },
  gemini: { name: 'Google Gemini', desc: '官方模型接口', keyName: 'gemini_api_key' },
  kimi: { name: '月之暗面 Kimi', desc: '官方模型接口', keyName: 'kimi_api_key' },
  minimax: { name: 'MiniMax', desc: '官方模型接口', keyName: 'minimax_api_key' },
  zhipu: { name: '智谱 GLM', desc: '官方模型接口', keyName: 'zhipu_api_key' },
  requesty: { name: 'Requesty', desc: '模型目录需主动刷新', keyName: 'requesty_api_key' },
  runcrate: { name: 'Runcrate', desc: '保留完整上游模型路径', keyName: 'runcrate_api_key' },
  custom: { name: '自定义模型', desc: 'OpenAI 兼容接口', keyName: 'custom_api_key' },
};

const navItems = [
  { id: 'basic', label: '基础配置', icon: Settings },
  { id: 'advanced', label: '高级', icon: Code },
] as const;

function routedModel(provider: string, input: string): string {
  const value = input.trim();
  if (!value || !provider) return '';
  const otherGateway = provider === 'requesty' ? 'runcrate/' : provider === 'runcrate' ? 'requesty/' : null;
  if (value === `${provider}/` || (otherGateway && (value.startsWith(otherGateway) || value.startsWith(`${provider}/${provider}/`)))) {
    throw new Error('请填写完整的模型 ID，不要重复加前缀。');
  }
  return value.startsWith(`${provider}/`) ? value : `${provider}/${value}`;
}

function SettingsForm({ sid }: { sid: string }) {
  const config = useConfigStore((state) => state.bySession[sid]);
  const modelDirectory = useConfigStore((state) => state.models);
  const gatewayCatalogues = useConfigStore((state) => state.catalogues);
  const imageModelListId = useId();
  const error = useConfigStore((state) => state.errors[sid]);
  const capabilities = useOwnedQuery<Capabilities>(
    `/api/platform/capabilities?session_id=${encodeURIComponent(sid)}`,
    { watch: JSON.stringify(config) }
  );

  const [localError, setLocalError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [model, setModel] = useState('');
  const [maxTokens, setMaxTokens] = useState('');
  const [features, setFeatures] = useState('');
  const [activeTab, setActiveTab] = useState<'basic' | 'advanced'>('basic');

  // Provider Management State
  const [addedProviders, setAddedProviders] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem('jjkingcode_added_providers');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed;
      }
    } catch {
      // ignore
    }
    return [];
  });

  const [isAdding, setIsAdding] = useState(false);
  const [addProvider, setAddProvider] = useState('');
  const [addCustomName, setAddCustomName] = useState('');
  const [addKey, setAddKey] = useState('');
  const [addModel, setAddModel] = useState('');
  const [addBaseUrl, setAddBaseUrl] = useState('');

  const [editingProvider, setEditingProvider] = useState<string | null>(null);
  const [editKey, setEditKey] = useState('');
  const [editModel, setEditModel] = useState('');
  const [editBaseUrl, setEditBaseUrl] = useState('');
  const [checkingProvider, setCheckingProvider] = useState<Record<string, boolean>>({});
  const [checkResults, setCheckResults] = useState<
    Record<string, { ok: boolean; status: string; latency_ms: number; message: string }>
  >({});

  const [customProviderLabel, setCustomProviderLabel] = useState<string>(() => {
    try { return localStorage.getItem('jjkingcode_custom_provider_name') || ''; }
    catch { return ''; }
  });

  const [configViewerOpen, setConfigViewerOpen] = useState(false);
  const [copiedConfig, setCopiedConfig] = useState(false);
  const [copiedSid, setCopiedSid] = useState(false);

  const [amapKeyInput, setAmapKeyInput] = useState('');
  const [amapSecInput, setAmapSecInput] = useState('');
  const [tiandituKeyInput, setTiandituKeyInput] = useState('');
  const [mapKeyNotice, setMapKeyNotice] = useState<string | null>(null);

  useEffect(() => {
    void useConfigStore.getState().fetchConfig(sid);
    void useConfigStore
      .getState()
      .fetchModels()
      .catch((cause) =>
        setLocalError(cause instanceof Error ? cause.message : '无法加载模型列表。')
      );
  }, [sid]);

  useEffect(() => {
    if (!config?.api_keys_configured) return;
    const configured = Object.keys(providerPresets).filter((provider) => config.api_keys_configured[provider]);
    if (configured.length) {
      setAddedProviders((current) => Array.from(new Set([...current, ...configured])));
    }
  }, [config?.api_keys_configured]);

  useEffect(() => {
    setModel(config?.model ?? '');
    setMaxTokens(String(config?.max_tokens ?? ''));
    setFeatures(JSON.stringify(config?.optional_features ?? {}, null, 2));
  }, [config]);

  const update = async (key: string, value: JsonValue) => {
    setSaving(true);
    setLocalError(null);
    try {
      await useConfigStore.getState().updateConfig(sid, key, value);
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleConfirmAdd = async () => {
    if (!addProvider || !addKey.trim()) return;
    setSaving(true);
    setLocalError(null);
    try {
      const preset = providerPresets[addProvider];
      const keyName = preset?.keyName ?? `${addProvider}_api_key`;
      let nextModel = routedModel(addProvider, addModel);
      if (!nextModel) {
        const currentProv = model.includes('/') ? model.split('/', 1)[0] : '';
        const hasActiveConfiguredModel = Boolean(
          currentProv && config?.api_keys_configured?.[currentProv] === true,
        );
        if (!hasActiveConfiguredModel) {
          const fallbackChoices = modelsFor(addProvider);
          if (fallbackChoices.length > 0) {
            nextModel = routedModel(addProvider, fallbackChoices[0]);
          }
        }
      }
      await useConfigStore.getState().updateConfig(sid, keyName, addKey.trim());
      setAddKey('');

      if (nextModel) {
        await useConfigStore.getState().updateConfig(sid, 'model', nextModel);
        setModel(nextModel);
      }
      if (addProvider === 'custom' && addBaseUrl.trim()) {
        await useConfigStore.getState().updateConfig(sid, 'custom_base_url', addBaseUrl.trim());
      }
      if (addProvider === 'custom' && addCustomName.trim()) {
        const trimmedLabel = addCustomName.trim();
        setCustomProviderLabel(trimmedLabel);
        try { localStorage.setItem('jjkingcode_custom_provider_name', trimmedLabel); } catch { /* ignore */ }
      }

      const nextProviders = Array.from(new Set([...addedProviders, addProvider]));
      setAddedProviders(nextProviders);
      try {
        localStorage.setItem('jjkingcode_added_providers', JSON.stringify(nextProviders));
      } catch {
        // ignore
      }

      setCheckResults((prev) => {
        if (!(addProvider in prev)) return prev;
        const next = { ...prev };
        delete next[addProvider];
        return next;
      });
      setIsAdding(false);
      setAddKey('');
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '添加失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleStartEdit = (p: string) => {
    setEditingProvider(p);
    setEditKey('');
    const currentBare = model.startsWith(`${p}/`)
      ? model.slice(p.length + 1)
      : (modelsFor(p).includes(model) ? model : '');
    setEditModel(currentBare);
    setEditBaseUrl(String((config as unknown as Record<string, unknown>)?.custom_base_url ?? ''));
  };

  const handleSaveEdit = async () => {
    if (!editingProvider) return;
    const targetProvider = editingProvider;
    setSaving(true);
    setLocalError(null);
    try {
      const preset = providerPresets[targetProvider];
      const keyName = preset?.keyName ?? `${targetProvider}_api_key`;

      const nextModel = routedModel(targetProvider, editModel);
      if (editKey.trim()) {
        await useConfigStore.getState().updateConfig(sid, keyName, editKey.trim());
        setEditKey('');
        setCheckResults((prev) => {
          if (!(targetProvider in prev)) return prev;
          const next = { ...prev };
          delete next[targetProvider];
          return next;
        });
      }
      if (nextModel) {
        await useConfigStore.getState().updateConfig(sid, 'model', nextModel);
        setModel(nextModel);
      }
      if (targetProvider === 'custom' && editBaseUrl.trim()) {
        await useConfigStore.getState().updateConfig(sid, 'custom_base_url', editBaseUrl.trim());
      }

      setEditingProvider(null);
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '更新失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleRemoveProvider = async (p: string) => {
    setSaving(true); setLocalError(null);
    try {
      const preset = providerPresets[p];
      await useConfigStore.getState().updateConfig(sid, preset?.keyName ?? `${p}_api_key`, '');
      const nextProviders = addedProviders.filter((item) => item !== p);
      setAddedProviders(nextProviders);
      try { localStorage.setItem('jjkingcode_added_providers', JSON.stringify(nextProviders)); } catch { /* names only */ }
      setCheckResults((prev) => {
        if (!(p in prev)) return prev;
        const next = { ...prev };
        delete next[p];
        return next;
      });
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '清除失败，请重试。');
    } finally { setSaving(false); }
  };

  const handleCheckProvider = async (p: string) => {
    setCheckingProvider((prev) => ({ ...prev, [p]: true }));
    try {
      const res = await apiRequest<{ ok: boolean; status: string; latency_ms: number; message: string }>(
        '/api/providers/check',
        {
          method: 'POST',
          body: JSON.stringify({ session_id: sid, provider: p }),
        },
      );
      setCheckResults((prev) => ({ ...prev, [p]: res }));
    } catch (cause) {
      setCheckResults((prev) => ({
        ...prev,
        [p]: {
          ok: false,
          status: 'error',
          latency_ms: 0,
          message: cause instanceof Error ? cause.message : '检测失败',
        },
      }));
    } finally {
      setCheckingProvider((prev) => ({ ...prev, [p]: false }));
    }
  };

  if (!config) {
    return (
      <div className="p-8">
        <ErrorNotice message={error ?? localError} />
        <Loading text="加载中…" />
      </div>
    );
  }

  const modelsFor = (provider: string) => modelDirectory.find((item) => item.provider === provider)?.models ?? [];
  const addModelChoices = modelsFor(addProvider);
  const modelIdFor = (provider: string, id: string) => id.startsWith(`${provider}/`) ? id : `${provider}/${id}`;
  const imageModelCandidates = [...new Set([
    ...modelDirectory.flatMap(({ provider, models }) => models.map((id) => modelIdFor(provider, id))),
    ...Object.entries(gatewayCatalogues).filter(([key]) => key.startsWith(`${sid}:`))
      .flatMap(([, catalogue]) => catalogue.models.map(({ id }) => modelIdFor(catalogue.provider, id))),
  ])];

  return (
    <div className="flex flex-1 min-h-0 overflow-hidden divide-x divide-border">
      {/* Left Navigation Sidebar */}
      <aside className="w-36 sm:w-44 shrink-0 bg-background/85 p-3 space-y-1 select-none overflow-y-auto">
        {navItems.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setActiveTab(id)}
            className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs transition-colors duration-150 cursor-pointer ${
              activeTab === id
                ? 'bg-card font-semibold text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.06)] ring-1 ring-border/75 dark:shadow-none'
                : 'text-muted-foreground hover:bg-card/60 hover:text-foreground'
            }`}
          >
            <Icon
              className={`size-4 shrink-0 ${
                activeTab === id ? 'text-seal' : 'text-muted-foreground'
              }`}
            />
            <span className="truncate">{label}</span>
          </button>
        ))}
      </aside>

      {/* Right Content Area */}
      <main className="flex-1 overflow-y-auto bg-card p-5 sm:p-6 space-y-5">
        <ErrorNotice message={error ?? localError ?? capabilities.error} />

        {/* Header Bar */}
        <div className="flex items-start justify-between gap-4 border-b border-border/80 pb-3.5">
          <div>
            <h3 className="font-serif text-lg font-bold tracking-tight text-foreground">
              {navItems.find((item) => item.id === activeTab)?.label ?? '基础配置'}
            </h3>
            <p className="text-xs text-muted-foreground mt-0.5">
              {activeTab === 'basic'
                ? '配置模型、密钥、识图、语音识别与地图底图设置。'
                : '配置代理接口、可选功能与当前对话环境。'}
            </p>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setConfigViewerOpen(true)}
            className="h-8 text-xs rounded-lg shadow-none text-muted-foreground hover:text-foreground cursor-pointer shrink-0"
          >
            查看配置
          </Button>
        </div>

        {/* Basic Settings Tab */}
        {activeTab === 'basic' && (
        <div className="space-y-4">
          {/* Active Model Indicator if set */}
          {model && (
            <div className="flex items-center justify-between rounded-lg bg-background/85 px-3.5 py-2.5 text-xs border border-border/75">
              <span className="text-muted-foreground">当前使用模型</span>
              <span className="font-mono font-semibold text-foreground text-xs">
                {model}
              </span>
            </div>
          )}

          {/* Added Providers List */}
          <div className="space-y-2.5">
            {addedProviders.map((p) => {
              const preset = providerPresets[p];
              const isEditingThis = editingProvider === p;
              const configured = config.api_keys_configured[p] === true;
              const isCurrentModelProvider =
                model && (model.startsWith(`${p}/`) || modelsFor(p).includes(model));

              if (isEditingThis) {
                return (
                  <div
                    key={p}
                    className="rounded-2xl border-2 border-primary/40 bg-card p-4 shadow-2xs space-y-3.5 animate-in fade-in-50"
                  >
                    <div className="flex items-center justify-between border-b pb-2">
                      <span className="font-semibold text-xs text-foreground">
                        编辑 {preset?.name ?? p}
                      </span>
                      <button
                        type="button"
                        onClick={() => { setEditingProvider(null); setEditKey(''); }}
                        className="text-muted-foreground hover:text-foreground text-xs"
                      >
                        ✕
                      </button>
                    </div>

                    <div className="space-y-2">
                      {configured && (
                        <div className="flex items-center gap-2 rounded-lg bg-agri/10 px-2.5 py-1.5 text-xs text-agri">
                          <span className="inline-block size-2 rounded-full bg-agri" />
                          <span>已配置 API 密钥（留空保持不变）</span>
                        </div>
                      )}
                      <label className="block text-xs font-medium text-foreground">
                        新 API 密钥（留空不改）
                        <Input
                          type="password"
                          autoComplete="new-password"
                          data-1p-ignore="true"
                          data-lpignore="true"
                          data-form-type="other"
                          value={editKey}
                          onChange={(e) => setEditKey(e.target.value)}
                          placeholder={configured ? '已配置——输入新密钥可替换' : '输入新密钥'}
                          className="h-8 text-xs font-mono mt-1"
                        />
                      </label>
                      <label className="block text-xs font-medium text-foreground">
                        默认模型（留空不改）
                        <Input
                          value={editModel}
                          onChange={(e) => setEditModel(e.target.value)}
                          placeholder="选择或输入模型 ID"
                          className="h-8 text-xs font-mono mt-1"
                        />
                      </label>
                      {modelsFor(p).length > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          <span className="text-[11px] text-muted-foreground mr-1 self-center">
                            可选模型：
                          </span>
                          {modelsFor(p).map((m) => (
                            <button
                              key={m}
                              type="button"
                              onClick={() => setEditModel(m)}
                              className={`px-2 py-0.5 text-[11px] rounded transition-colors duration-150 cursor-pointer ${
                                editModel === m
                                  ? 'bg-primary text-primary-foreground font-medium'
                                  : 'bg-muted/70 text-foreground hover:bg-muted'
                              }`}
                            >
                              {m}
                            </button>
                          ))}
                        </div>
                      )}
                      {(p === 'requesty' || p === 'runcrate') &&
                        <GatewayModels sid={sid} provider={p} onSelect={setEditModel} />}
                      {p === 'custom' && (
                        <label className="block text-xs font-medium text-foreground">
                          API 基础地址 (Base URL)
                          <Input
                            type="url"
                            value={editBaseUrl}
                            onChange={(e) => setEditBaseUrl(e.target.value)}
                            placeholder="例如 https://api.openai-proxy.com/v1"
                            className="h-8 text-xs font-mono mt-1"
                          />
                        </label>
                      )}
                    </div>

                    <div className="flex justify-end gap-2 pt-2 border-t">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => { setEditingProvider(null); setEditKey(''); }}
                        className="h-7 text-xs"
                      >
                        取消
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        disabled={saving}
                        onClick={handleSaveEdit}
                        className="h-7 text-xs"
                      >
                        保存更改
                      </Button>
                    </div>
                  </div>
                );
              }

              const checkResult = checkResults[p];
              const isChecking = Boolean(checkingProvider[p]);

              return (
                <div
                  key={p}
                  className="flex items-center justify-between gap-2 rounded-xl border border-border/80 bg-background/55 px-4 py-3 transition-colors duration-150 hover:border-border"
                >
                  <div className="flex flex-wrap items-center gap-2.5 min-w-0">
                    <span className="font-semibold text-sm text-foreground">
                      {p === 'custom' && customProviderLabel ? customProviderLabel : (preset?.name ?? p)}
                    </span>
                    <span className={`inline-block size-2 rounded-full ${configured ? 'bg-agri' : 'bg-muted-foreground'}`} />
                    <span className="text-xs text-muted-foreground font-medium">
                      {configured ? '已配置' : '未配置'}
                    </span>
                    {isCurrentModelProvider && (
                      <span className="text-xs font-mono text-muted-foreground">
                        {model}
                      </span>
                    )}
                    {checkResult && (
                      <span
                        className={`text-xs font-medium tabular-nums ${
                          checkResult.ok
                            ? 'text-agri'
                            : 'text-destructive'
                        }`}
                      >
                        {checkResult.ok ? `连通 · ${checkResult.latency_ms}ms` : checkResult.message}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {configured && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={isChecking || saving}
                        onClick={() => void handleCheckProvider(p)}
                        className="h-7 px-2.5 text-xs rounded-lg shadow-none text-muted-foreground hover:text-foreground cursor-pointer"
                      >
                        {isChecking ? '检测中…' : '测连通'}
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => handleStartEdit(p)}
                      className="h-7 px-2.5 text-xs rounded-lg shadow-none text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      编辑
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => void handleRemoveProvider(p)}
                      className="h-7 px-2.5 text-xs rounded-lg text-destructive hover:text-destructive hover:bg-destructive/10 cursor-pointer"
                    >
                      删除
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Add Provider Card or Inline Form */}
          {isAdding ? (
            <div className="rounded-2xl border-2 border-primary/30 bg-card p-4 sm:p-5 shadow-xs space-y-3.5 animate-in fade-in-50">
              <div className="flex items-center justify-between border-b pb-2.5">
                <div className="flex items-center gap-2">
                  <Plus className="size-4 text-primary" />
                  <span className="font-semibold text-sm text-foreground">添加模型提供商</span>
                </div>
                <button
                  type="button"
                  onClick={() => { setIsAdding(false); setAddKey(''); }}
                  className="text-muted-foreground hover:text-foreground text-xs p-1"
                >
                  <X className="size-4" />
                </button>
              </div>

              <div className="space-y-3">
                <label className="block text-xs font-medium text-foreground">
                  服务提供商
                  <Select
                    value={addProvider}
                    onValueChange={(val) => {
                      setAddProvider(val);
                      setAddModel('');
                    }}
                  >
                    <SelectTrigger aria-label="服务提供商" className="h-9 text-xs mt-1">
                      <SelectValue placeholder="选择服务商" />
                    </SelectTrigger>
                    <SelectContent>
                      {Object.entries(providerPresets).map(([key, item]) => (
                        <SelectItem key={key} value={key}>
                          {item.name}（{item.desc}）
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </label>

                {addProvider === 'custom' && (
                  <label className="block text-xs font-medium text-foreground">
                    提供商显示标识
                    <Input
                      value={addCustomName}
                      onChange={(e) => setAddCustomName(e.target.value)}
                      placeholder="例如 my-provider 或 local-vllm"
                      className="h-8 text-xs font-mono mt-1"
                    />
                  </label>
                )}

                <label className="block text-xs font-medium text-foreground">
                  API 密钥
                  <Input
                    type="password"
                    autoComplete="new-password"
                    data-1p-ignore="true"
                    data-lpignore="true"
                    data-form-type="other"
                    value={addKey}
                    onChange={(e) => setAddKey(e.target.value)}
                    placeholder="输入 API 密钥"
                    className="h-8 text-xs font-mono mt-1"
                  />
                </label>

                <label className="block text-xs font-medium text-foreground">
                  默认生效模型（可选）
                  <Input
                    value={addModel}
                    onChange={(e) => setAddModel(e.target.value)}
                    placeholder="选择或输入模型 ID（留空不切换）"
                    className="h-8 text-xs font-mono mt-1"
                  />
                </label>

                {addModelChoices.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                    <span className="text-[11px] text-muted-foreground mr-1">可选模型：</span>
                    {addModelChoices.map((m) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => setAddModel(m)}
                        className={`px-2 py-0.5 text-[11px] rounded transition-colors duration-150 cursor-pointer ${
                          addModel === m
                            ? 'bg-primary text-primary-foreground font-medium'
                            : 'bg-muted/70 text-foreground hover:bg-muted'
                        }`}
                      >
                        {m}
                      </button>
                    ))}
                  </div>
                )}

                {addProvider === 'custom' && (
                  <label className="block text-xs font-medium text-foreground">
                    API 基础地址 (Base URL)
                    <Input
                      type="url"
                      value={addBaseUrl}
                      onChange={(e) => setAddBaseUrl(e.target.value)}
                      placeholder="例如 https://api.openai-proxy.com/v1"
                      className="h-8 text-xs font-mono mt-1"
                    />
                  </label>
                )}
              </div>

              <div className="flex justify-end gap-2 pt-2 border-t">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => { setIsAdding(false); setAddKey(''); }}
                  className="h-8 text-xs"
                >
                  取消
                </Button>
                <Button
                  type="button"
                  size="sm"
                  disabled={!addProvider || !addKey.trim() || saving}
                  onClick={handleConfirmAdd}
                  className="h-8 text-xs"
                >
                  确认添加
                </Button>
              </div>
            </div>
          ) : (
            <div className="grid gap-2.5 sm:grid-cols-2">
              <button
                type="button"
                onClick={() => {
                  setAddProvider('');
                  setAddCustomName('');
                  setAddKey('');
                  setAddModel('');
                  setAddBaseUrl('');
                  setIsAdding(true);
                }}
                className="w-full rounded-xl border border-dashed border-border hover:border-foreground/40 hover:bg-background/80 py-3 px-4 flex items-center justify-center gap-1.5 text-sm font-medium text-muted-foreground hover:text-foreground transition-[color,background-color,border-color] duration-150 cursor-pointer group"
              >
                <Plus className="size-4 text-muted-foreground group-hover:text-seal transition-colors duration-150" />
                <span>添加模型提供商</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setAddProvider('custom');
                  setAddCustomName('');
                  setAddKey('');
                  setAddModel('');
                  setAddBaseUrl('');
                  setIsAdding(true);
                }}
                className="w-full rounded-xl border border-dashed border-border hover:border-foreground/40 hover:bg-background/80 py-3 px-4 flex items-center justify-center gap-1.5 text-sm font-medium text-muted-foreground hover:text-foreground transition-[color,background-color,border-color] duration-150 cursor-pointer group"
              >
                <Plus className="size-4 text-muted-foreground group-hover:text-seal transition-colors duration-150" />
                <span>添加自定义提供商</span>
              </button>
            </div>
          )}
          <div className="rounded-xl border border-border/80 bg-background/55 p-4 space-y-3">
            <h4 className="font-semibold text-sm text-foreground">对话与输出偏好</h4>
            <label className="flex items-center gap-2.5 py-1 text-xs cursor-pointer">
              <Checkbox
                checked={config.show_thinking !== false}
                disabled={saving}
                onCheckedChange={(value) => {
                  void update('show_thinking', value === true);
                }}
              />
              <span className="font-medium text-foreground">展示思考过程</span>
            </label>
            <form
              className="flex items-end gap-2 border-t pt-3"
              onSubmit={(event) => {
                event.preventDefault();
                const value = Number(maxTokens);
                if (!Number.isSafeInteger(value) || value <= 0) {
                  setLocalError('输出上限须为正整数。');
                  return;
                }
                void update('max_tokens', value);
              }}
            >
              <label className="grid flex-1 gap-1.5 text-xs font-medium text-foreground">
                最大生成 Token 数
                <Input
                  type="number"
                  min={1}
                  value={maxTokens}
                  aria-label="最大生成Token数"
                  onChange={(event) => setMaxTokens(event.target.value)}
                  className="h-9 text-xs"
                />
              </label>
              <Button type="submit" size="sm" variant="outline" disabled={saving} className="h-9">
                应用上限
              </Button>
            </form>
          </div>

          <ModelLimitsSettings sid={sid} config={config} />

          <details className="group space-y-3 rounded-xl border border-border/80 bg-background/55 p-4">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 text-sm font-semibold [&::-webkit-details-marker]:hidden">
              <span className="flex items-center gap-1.5">
                <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span>识图模型</span>
              </span>
              <span className="text-xs font-normal text-muted-foreground">
                {config.vision_status?.native === true
                  ? '当前：主模型直读'
                  : config.vision_status?.available
                  ? `当前：备用模型 (${config.vision_status.fallback_model})`
                  : config.vision_status?.ocr_available
                  ? '当前：仅本地 OCR'
                  : '当前：能力未确认'}
              </span>
            </summary>
            <form className="flex items-end gap-2" onSubmit={(event) => {
              event.preventDefault();
              void update('image_vision_model', String(new FormData(event.currentTarget).get('model') ?? '').trim());
            }}>
              <label className="grid flex-1 gap-1 text-xs font-medium">
                备用识图模型（留空清除）
                <Input key={config.image_vision_model ?? ''} name="model" list={imageModelListId}
                  defaultValue={config.image_vision_model ?? ''} placeholder="从模型目录选择，或输入供应商/完整模型 ID" maxLength={512} />
              </label>
              <datalist id={imageModelListId}>
                {imageModelCandidates.map((id) => <option key={id} value={id} />)}
              </datalist>
              <Button type="submit" size="sm" variant="outline" disabled={saving}>保存识图模型</Button>
            </form>
            {(() => {
              const candidateCustomModel = [config.model, config.image_vision_model].find(
                (item): item is string =>
                  typeof item === 'string' && (item.startsWith('custom/') || item.startsWith('lmstudio/')),
              );
              const customProvider: 'custom' | 'lmstudio' | null = candidateCustomModel?.startsWith('lmstudio/')
                ? 'lmstudio'
                : candidateCustomModel?.startsWith('custom/')
                ? 'custom'
                : null;
              const customBareModel =
                customProvider && candidateCustomModel
                  ? candidateCustomModel.slice(customProvider.length + 1).trim()
                  : '';
              const customEndpoint =
                customProvider === 'lmstudio'
                  ? 'http://localhost:1234/v1'
                  : (config.custom_base_url ?? '').trim().replace(/\/+$/, '');
              const canBindCustom = Boolean(
                customProvider && customBareModel && /^https?:\/\/[^/\s]+/i.test(customEndpoint),
              );
              const currentDecl = config.custom_vision_declaration ?? null;
              const declMatches = Boolean(
                canBindCustom &&
                  currentDecl &&
                  currentDecl.provider === customProvider &&
                  currentDecl.endpoint.replace(/\/+$/, '') === customEndpoint &&
                  currentDecl.model === customBareModel,
              );
              const declImage = declMatches && currentDecl?.image_input === true;
              const declWithTools = declImage && currentDecl?.with_tools === true;

              return (
                <div className="space-y-2 rounded-lg border p-2.5 text-xs">
                  <div className="text-xs text-muted-foreground break-all">
                    {canBindCustom
                      ? `当前绑定：${customProvider} · ${customEndpoint} · ${customBareModel}`
                      : '使用自定义或本地模型并填好接口地址后，可在此设置是否支持看图和工具调用。'}
                  </div>
                  {currentDecl && !declMatches && (
                    <div className="text-xs text-amber-600 dark:text-amber-400">
                      已有设置绑定到 {currentDecl.provider}/{currentDecl.model}，对当前模型未生效。
                    </div>
                  )}
                  <label className="flex items-center gap-2 cursor-pointer">
                    <Checkbox
                      aria-label="声明支持图片输入"
                      checked={declImage}
                      disabled={saving || !canBindCustom}
                      onCheckedChange={(value) => {
                        if (!customProvider || !customBareModel || !canBindCustom) return;
                        const next = value === true
                          ? {
                              provider: customProvider,
                              endpoint: customEndpoint,
                              model: customBareModel,
                              image_input: true,
                              with_tools: declWithTools,
                            }
                          : null;
                        void update('custom_vision_declaration', next);
                      }}
                    />
                    <span>支持看图（不支持同时调工具）</span>
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer">
                    <Checkbox
                      aria-label="声明支持图片与工具调用"
                      checked={declWithTools}
                      disabled={saving || !canBindCustom || !declImage}
                      onCheckedChange={(value) => {
                        if (!customProvider || !customBareModel || !canBindCustom || !declImage) return;
                        void update('custom_vision_declaration', {
                          provider: customProvider,
                          endpoint: customEndpoint,
                          model: customBareModel,
                          image_input: true,
                          with_tools: value === true,
                        });
                      }}
                    />
                    <span>支持看图并调用工具</span>
                  </label>
                </div>
              );
            })()}
            <p className="text-xs text-muted-foreground">当前模型不支持看图时，可指定备用识图模型。</p>
          </details>

          <details className="group space-y-3 rounded-xl border border-border/80 bg-background/55 p-4">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 text-sm font-semibold [&::-webkit-details-marker]:hidden">
              <span className="flex items-center gap-1.5">
                <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span>语音识别设置</span>
              </span>
            </summary>
            <SpeechSettings sid={sid} watch={JSON.stringify(config)} saving={saving} update={update} />
          </details>

          <details className="group space-y-3 rounded-xl border border-border/80 bg-background/55 p-4">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 text-sm font-semibold [&::-webkit-details-marker]:hidden">
              <span className="flex items-center gap-1.5">
                <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span>地图底图密钥（高德 / 天地图）</span>
              </span>
            </summary>
            <div className="space-y-3 text-xs">
              <div className="flex flex-wrap gap-2">
                <span className="rounded bg-muted px-2 py-0.5">
                  高德 Key：{config.api_keys_configured?.amap ? '已配置' : '未配置'}
                </span>
                <span className="rounded bg-muted px-2 py-0.5">
                  高德安全密钥：{config.api_keys_configured?.amap_security ? '已配置' : '未配置'}
                </span>
                <span className="rounded bg-muted px-2 py-0.5">
                  天地图 Key：{config.api_keys_configured?.tianditu ? '已配置' : '未配置'}
                </span>
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                <label className="grid gap-1">
                  <span>高德 Web JS Key</span>
                  <Input
                    type="password"
                    autoComplete="new-password"
                    placeholder="已配置时留空保持不变"
                    value={amapKeyInput}
                    onChange={(e) => { setAmapKeyInput(e.target.value); setMapKeyNotice(null); }}
                    className="h-8 text-xs font-mono"
                  />
                </label>
                <label className="grid gap-1">
                  <span>高德安全密钥 (Security JsCode)</span>
                  <Input
                    type="password"
                    autoComplete="new-password"
                    placeholder="已配置时留空保持不变"
                    value={amapSecInput}
                    onChange={(e) => { setAmapSecInput(e.target.value); setMapKeyNotice(null); }}
                    className="h-8 text-xs font-mono"
                  />
                </label>
              </div>
              <label className="grid gap-1">
                <span>天地图 Key (tk)</span>
                <Input
                  type="password"
                  autoComplete="new-password"
                  placeholder="已配置时留空保持不变"
                  value={tiandituKeyInput}
                  onChange={(e) => { setTiandituKeyInput(e.target.value); setMapKeyNotice(null); }}
                  className="h-8 text-xs font-mono"
                />
              </label>
              {mapKeyNotice && <p className="text-emerald-600">{mapKeyNotice}</p>}
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  size="sm"
                  className="h-8 text-xs"
                  disabled={saving || (!amapKeyInput.trim() && !amapSecInput.trim() && !tiandituKeyInput.trim())}
                  onClick={async () => {
                    setMapKeyNotice(null);
                    if (amapKeyInput.trim()) await update('amap_key', amapKeyInput.trim());
                    if (amapSecInput.trim()) await update('amap_security_key', amapSecInput.trim());
                    if (tiandituKeyInput.trim()) await update('tianditu_key', tiandituKeyInput.trim());
                    setAmapKeyInput('');
                    setAmapSecInput('');
                    setTiandituKeyInput('');
                    setMapKeyNotice('地图密钥已保存，重新打开地图生效。');
                  }}
                >
                  保存地图密钥
                </Button>
                {(config.api_keys_configured?.amap || config.api_keys_configured?.amap_security) && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-8 text-xs"
                    disabled={saving}
                    onClick={async () => {
                      await update('amap_key', '');
                      await update('amap_security_key', '');
                      setMapKeyNotice('已清除高德密钥。');
                    }}
                  >
                    清除高德密钥
                  </Button>
                )}
                {config.api_keys_configured?.tianditu && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-8 text-xs"
                    disabled={saving}
                    onClick={async () => {
                      await update('tianditu_key', '');
                      setMapKeyNotice('已清除天地图密钥。');
                    }}
                  >
                    清除天地图密钥
                  </Button>
                )}
              </div>
            </div>
          </details>
        </div>
        )}

        {/* Advanced Tab */}
        {activeTab === 'advanced' && (
        <div className="space-y-5">
          <div className="rounded-xl border bg-card p-4 space-y-4 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">反向代理与本地模型接口</h4>
            {(['custom_base_url', 'ollama_base_url'] as const).map((key) => {
              const currentUrl = String((config as unknown as Record<string, unknown>)?.[key] ?? '');
              return (
              <form
                key={`${key}:${currentUrl}`}
                className="flex items-end gap-2"
                onSubmit={(event) => {
                  event.preventDefault();
                  const form = new FormData(event.currentTarget);
                  void update(key, String(form.get('url') ?? '').trim());
                }}
              >
                <label className="grid flex-1 gap-1 text-xs font-medium text-foreground">
                  {key === 'custom_base_url'
                    ? '自定义模型接口 (custom_base_url)'
                    : 'Ollama 本地服务地址 (ollama_base_url)'}
                  <Input
                    name="url"
                    type="url"
                    defaultValue={currentUrl}
                    aria-label={key}
                    placeholder="例如 https://api.openai-proxy.com/v1 或 http://localhost:11434"
                    className="h-9 text-xs font-mono"
                  />
                </label>
                <Button type="submit" size="sm" variant="outline" disabled={saving} className="h-9">
                  应用
                </Button>
              </form>
              );
            })}
          </div>

          <div className="rounded-xl border bg-card p-4 space-y-3 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">可选功能配置（JSON）</h4>
            <Textarea
              value={features}
              onChange={(event) => setFeatures(event.target.value)}
              className="font-mono text-xs min-h-28"
              aria-label="可选功能JSON"
            />
            <Button
              size="sm"
              variant="outline"
              disabled={saving}
              onClick={() => {
                try {
                  void update('optional_features', JSON.parse(features) as JsonValue);
                } catch {
                  setLocalError('JSON 格式不正确。');
                }
              }}
            >
              应用可选功能
            </Button>
          </div>

          <div className="rounded-xl border bg-card p-4 space-y-3 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">对话与运行环境</h4>
            <div className="text-xs space-y-2">
              <div className="flex flex-wrap items-center gap-2 text-muted-foreground">
                <span>对话 ID：</span>
                <code className="text-foreground font-mono bg-muted px-1.5 py-0.5 rounded">
                  {sid}
                </code>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-6 px-2 text-[11px] gap-1"
                  onClick={() => {
                    void navigator.clipboard.writeText(sid);
                    setCopiedSid(true);
                    setTimeout(() => setCopiedSid(false), 2000);
                  }}
                >
                  {copiedSid ? <Check className="size-3" /> : <Copy className="size-3" />}
                  {copiedSid ? '已复制' : '复制'}
                </Button>
              </div>
              <div className="text-muted-foreground">
                执行环境状态：
                <span className="text-foreground">
                  {capabilities.data?.execution?.message ?? '本机环境运行中'}
                </span>
              </div>
            </div>
          </div>
        </div>
        )}
      </main>

      {/* Config File Viewer Dialog */}
      <Dialog open={configViewerOpen} onOpenChange={setConfigViewerOpen}>
        <DialogContent className="sm:max-w-xl rounded-2xl">
          <DialogHeader>
            <DialogTitle className="text-base font-bold flex items-center gap-2">
              <Code className="size-4 text-primary" />
              当前配置 (JSON)
            </DialogTitle>
            <DialogDescription className="text-xs text-muted-foreground">
              当前对话（{sid}）的完整参数
            </DialogDescription>
          </DialogHeader>
          <div className="relative mt-2">
            <pre className="rounded-xl bg-muted/60 p-4 text-xs font-mono overflow-x-auto max-h-96 text-foreground">
              {JSON.stringify(config, null, 2)}
            </pre>
            <Button
              size="sm"
              variant="outline"
              className="absolute top-2 right-2 text-xs h-7 gap-1"
              onClick={() => {
                void navigator.clipboard.writeText(JSON.stringify(config, null, 2));
                setCopiedConfig(true);
                setTimeout(() => setCopiedConfig(false), 2000);
              }}
            >
              <Copy className="size-3" />
              {copiedConfig ? '已复制' : '复制配置'}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function SettingsDialog() {
  const { settingsOpen, setSettingsOpen } = useWorkbenchStore();
  const { activeSessionId, ensureSession } = useActiveChat();
  const identity = useChatStore((state) => state.identityVersion);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (settingsOpen && !activeSessionId) {
      void ensureSession().catch((cause) =>
        setError(cause instanceof Error ? cause.message : '无法打开设置，请重试。')
      );
    }
  }, [settingsOpen, activeSessionId, ensureSession]);

  return (
    <Dialog open={settingsOpen} onOpenChange={setSettingsOpen}>
      <DialogContent className="max-h-[85vh] sm:max-w-4xl p-0 gap-0 overflow-hidden flex flex-col rounded-2xl bg-card">
        <DialogHeader className="border-b border-border/80 px-5 py-3.5">
          <div className="flex items-center justify-between">
            <div>
              <DialogTitle className="font-serif text-lg font-bold tracking-tight flex items-center gap-2">
                <Settings className="size-4 text-seal" />
                系统设置
              </DialogTitle>
              <DialogDescription className="text-xs text-muted-foreground mt-0.5">
                配置仅对当前对话生效。
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>
        <ErrorNotice message={error} />
        {activeSessionId ? (
          <SettingsForm key={`${identity}:${activeSessionId}`} sid={activeSessionId} />
        ) : (
          <div className="p-8">
            <Loading text="加载中…" />
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
