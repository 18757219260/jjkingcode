import { useEffect, useId, useState } from 'react';
import {
  Bot,
  Sliders,
  Code,
  User,
  Settings,
  Sparkles,
  Check,
  Plus,
  Trash2,
  Copy,
  Cpu,
  X,
  Layers,
  Wrench,
} from 'lucide-react';
import type { JsonValue } from '@/generated/protocol';
import { useConfigStore } from '@/store/useConfigStore';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useAuthStore } from '@/store/useAuthStore';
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
import { BudgetSettings } from './BudgetSettings';
import { SpeechSettings } from './SpeechSettings';

export const permissionLabels: Record<string, string> = {
  auto: '自动权限判断',
  'accept-edits': '自动接受文件编辑',
  'accept-all': '自动接受工具操作',
  manual: '手动确认',
  plan: '只规划、不执行',
};

export const credentials = [
  ['anthropic', 'Anthropic', 'anthropic_api_key'],
  ['openai', 'OpenAI', 'openai_api_key'],
  ['gemini', 'Gemini', 'gemini_api_key'],
  ['kimi', 'Kimi', 'kimi_api_key'],
  ['qwen', 'Qwen 模型', 'qwen_api_key'],
  ['deepseek', 'DeepSeek', 'deepseek_api_key'],
  ['minimax', 'MiniMax', 'minimax_api_key'],
  ['requesty', 'Requesty', 'requesty_api_key'],
  ['runcrate', 'Runcrate', 'runcrate_api_key'],
  ['custom', '自定义模型', 'custom_api_key'],
  ['zhipu', '智谱', 'zhipu_api_key'],
  ['dashscope', '阿里云DashScope语音识别', 'dashscope_api_key'],
] as const;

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
  { id: 'account', label: '账号与余额', icon: User },
  { id: 'general', label: '通用设置', icon: Settings },
  { id: 'models', label: '模型', icon: Cpu },
  { id: 'plugins', label: '内置插件', icon: Sliders },
  { id: 'agent', label: 'Agent 预设', icon: Bot },
  { id: 'advanced', label: '高级设置', icon: Code },
] as const;

function MediaCredentialForm({
  label,
  onSave,
}: {
  label: string;
  onSave: (val: string) => Promise<void>;
}) {
  const [val, setVal] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return <div className="space-y-2">
    <form className="flex flex-wrap items-end gap-2" onSubmit={async (event) => {
      event.preventDefault();
      if (saving || !val.trim()) return;
      setSaving(true); setError(null);
      try {
        await onSave(val.trim());
        setVal('');
      } catch {
        setError('媒体密钥保存失败，请核对连接后重试。');
      } finally { setSaving(false); }
    }}>
      <label className="grid min-w-0 flex-1 gap-1 text-xs font-medium">
        {label}
        <Input type="password" autoComplete="new-password" data-1p-ignore="true" data-lpignore="true" data-form-type="other"
          aria-label={`${label}密钥`} value={val} onChange={(event) => setVal(event.target.value)} />
      </label>
      <Button type="submit" size="sm" disabled={saving || !val.trim()}>保存</Button>
    </form>
    <ErrorNotice message={error} />
  </div>;
}

function routedModel(provider: string, input: string): string {
  const value = input.trim();
  if (!value || !provider) return '';
  const otherGateway = provider === 'requesty' ? 'runcrate/' : provider === 'runcrate' ? 'requesty/' : null;
  if (value === `${provider}/` || (otherGateway && (value.startsWith(otherGateway) || value.startsWith(`${provider}/${provider}/`)))) {
    throw new Error('请填写所选供应商的完整模型 ID，不要重复或混用网关前缀。');
  }
  return value.startsWith(`${provider}/`) ? value : `${provider}/${value}`;
}

function SettingsForm({ sid }: { sid: string }) {
  const config = useConfigStore((state) => state.bySession[sid]);
  const modelDirectory = useConfigStore((state) => state.models);
  const gatewayCatalogues = useConfigStore((state) => state.catalogues);
  const imageModelListId = useId();
  const error = useConfigStore((state) => state.errors[sid]);
  const user = useAuthStore((state) => state.user);
  const uid = useChatStore((state) => state.userId);
  const capabilities = useOwnedQuery<Capabilities>(
    `/api/platform/capabilities?session_id=${encodeURIComponent(sid)}`,
    { watch: JSON.stringify(config) }
  );

  const [localError, setLocalError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [model, setModel] = useState('');
  const [maxTokens, setMaxTokens] = useState('');
  const [features, setFeatures] = useState('');
  const [activeTab, setActiveTab] = useState<
    'account' | 'general' | 'models' | 'plugins' | 'agent' | 'advanced'
  >('models');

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

  const [configViewerOpen, setConfigViewerOpen] = useState(false);
  const [copiedConfig, setCopiedConfig] = useState(false);

  useEffect(() => {
    void useConfigStore.getState().fetchConfig(sid);
    void useConfigStore
      .getState()
      .fetchModels()
      .catch((cause) =>
        setLocalError(cause instanceof Error ? cause.message : '无法读取模型清单。')
      );
  }, [sid]);

  useEffect(() => {
    const configured = ['requesty', 'runcrate'].filter((provider) => config?.api_keys_configured[provider]);
    if (configured.length) setAddedProviders((current) => Array.from(new Set([...current, ...configured])));
  }, [config?.api_keys_configured.requesty, config?.api_keys_configured.runcrate]);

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
      setLocalError(cause instanceof Error ? cause.message : '配置保存失败。');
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
      const nextModel = routedModel(addProvider, addModel);
      await useConfigStore.getState().updateConfig(sid, keyName, addKey.trim());
      setAddKey('');

      if (nextModel) {
        await useConfigStore.getState().updateConfig(sid, 'model', nextModel);
        setModel(nextModel);
      }
      if (addProvider === 'custom' && addBaseUrl.trim()) {
        await useConfigStore.getState().updateConfig(sid, 'custom_base_url', addBaseUrl.trim());
      }

      const nextProviders = Array.from(new Set([...addedProviders, addProvider]));
      setAddedProviders(nextProviders);
      try {
        localStorage.setItem('jjkingcode_added_providers', JSON.stringify(nextProviders));
      } catch {
        // ignore
      }

      setIsAdding(false);
      setAddKey('');
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '添加服务商失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleStartEdit = (p: string) => {
    setEditingProvider(p);
    setEditKey('');
    setEditModel('');
    setEditBaseUrl(String((config as unknown as Record<string, unknown>)?.custom_base_url ?? ''));
  };

  const handleSaveEdit = async () => {
    if (!editingProvider) return;
    setSaving(true);
    setLocalError(null);
    try {
      const preset = providerPresets[editingProvider];
      const keyName = preset?.keyName ?? `${editingProvider}_api_key`;

      const nextModel = routedModel(editingProvider, editModel);
      if (editKey.trim()) {
        await useConfigStore.getState().updateConfig(sid, keyName, editKey.trim());
        setEditKey('');
      }
      if (nextModel) {
        await useConfigStore.getState().updateConfig(sid, 'model', nextModel);
        setModel(nextModel);
      }
      if (editingProvider === 'custom' && editBaseUrl.trim()) {
        await useConfigStore.getState().updateConfig(sid, 'custom_base_url', editBaseUrl.trim());
      }

      setEditingProvider(null);
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '更新服务商配置失败。');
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
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '密钥未能清除，请重试。');
    } finally { setSaving(false); }
  };

  if (!config) {
    return (
      <div className="p-8">
        <ErrorNotice message={error ?? localError} />
        <Loading text="正在读取当前会话配置…" />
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
      <aside className="w-44 sm:w-52 shrink-0 bg-muted/20 p-3 space-y-1 select-none flex flex-col justify-between overflow-y-auto">
        <div className="space-y-1">
          <div className="px-3 py-2 text-sm font-bold text-foreground">设置</div>
          {navItems.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => setActiveTab(id)}
              className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs transition-colors cursor-pointer ${
                activeTab === id
                  ? 'bg-accent font-semibold text-accent-foreground shadow-2xs'
                  : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground'
              }`}
            >
              <Icon
                className={`size-4 shrink-0 ${
                  activeTab === id ? 'text-primary' : 'text-muted-foreground'
                }`}
              />
              <span className="truncate">{label}</span>
            </button>
          ))}
        </div>
        <div className="rounded-xl border bg-background/50 p-2.5 text-[11px] text-muted-foreground space-y-1">
          <div className="font-medium text-foreground">会话隔离保障</div>
          <p className="text-[10px] leading-tight text-muted-foreground/80">
            模型与密钥配置严格作用于会话，切换不受影响。
          </p>
        </div>
      </aside>

      {/* Right Content Area */}
      <main className="flex-1 overflow-y-auto p-5 sm:p-6 space-y-5">
        <ErrorNotice message={error ?? localError ?? capabilities.error} />

        {/* Header Bar */}
        <div className="flex items-start justify-between gap-4 border-b pb-3">
          <div>
            <h3 className="text-base font-bold text-foreground">
              {navItems.find((item) => item.id === activeTab)?.label ?? '模型'}
            </h3>
            <p className="text-xs text-muted-foreground mt-0.5">
              {activeTab === 'models'
                ? '填入各提供商的 API 密钥即可使用其模型。'
                : activeTab === 'general'
                ? '调整工具操作授权、单次生成 Token 上限及交互偏好。'
                : activeTab === 'account'
                ? '当前用户身份信息及工作环境隔离状态。'
                : activeTab === 'plugins'
                ? '平台已挂载的农业时空智能与地理计算扩展工具集。'
                : activeTab === 'agent'
                ? '按农业作业与代码工程任务定制的智能体预设。'
                : '配置私有反向代理接口与实验性功能参数。'}
            </p>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setConfigViewerOpen(true)}
            className="h-7 text-xs rounded-lg text-muted-foreground hover:text-foreground cursor-pointer shrink-0"
          >
            打开配置文件
          </Button>
        </div>

        {/* Models & Providers Tab */}
        <div className={activeTab === 'models' ? 'space-y-4' : 'hidden'}>
          {/* Active Model Indicator if set */}
          {model && (
            <div className="flex items-center justify-between rounded-xl bg-muted/30 px-3.5 py-2 text-xs border border-border/50">
              <span className="text-muted-foreground">当前会话生效模型：</span>
              <span className="font-mono font-semibold text-foreground bg-background px-2 py-0.5 rounded border border-border/40 text-[11px]">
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
                      <label className="block text-xs font-medium text-foreground">
                        新 API 密钥（留空保持现有密钥）
                        <Input
                          type="password"
                          autoComplete="new-password"
                          data-1p-ignore="true"
                          data-lpignore="true"
                          data-form-type="other"
                          value={editKey}
                          onChange={(e) => setEditKey(e.target.value)}
                          placeholder="输入新密钥将覆盖现有配置"
                          className="h-8 text-xs font-mono mt-1"
                        />
                      </label>
                      <label className="block text-xs font-medium text-foreground">
                        默认生效模型（留空不切换）
                        <Input
                          value={editModel}
                          onChange={(e) => setEditModel(e.target.value)}
                          placeholder="从目录选择或输入完整模型 ID"
                          className="h-8 text-xs font-mono mt-1"
                        />
                      </label>
                      {modelsFor(p).length > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          <span className="text-[10px] text-muted-foreground mr-1 self-center">
                            目录候选:
                          </span>
                          {modelsFor(p).map((m) => (
                            <button
                              key={m}
                              type="button"
                              onClick={() => setEditModel(m)}
                              className={`px-2 py-0.5 text-[10px] rounded transition-all cursor-pointer ${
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

              return (
                <div
                  key={p}
                  className="flex items-center justify-between rounded-xl border bg-card px-4 py-3 sm:py-3.5 shadow-2xs hover:border-border transition-all"
                >
                  <div className="flex items-center gap-2.5">
                    <span className="font-semibold text-sm text-foreground">
                      {preset?.name ?? p}
                    </span>
                    <span className={`inline-block size-2 rounded-full ${configured ? 'bg-emerald-500' : 'bg-muted-foreground'}`} />
                    <span className="text-xs text-muted-foreground font-medium">
                      {configured ? '已配置（未验证推理）' : '未配置'}
                    </span>
                    {isCurrentModelProvider && (
                      <span className="text-[11px] font-mono bg-muted text-muted-foreground px-2 py-0.5 rounded">
                        {model}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => handleStartEdit(p)}
                      className="h-7 px-3 text-xs rounded-lg text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      编辑
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => void handleRemoveProvider(p)}
                      className="h-7 px-3 text-xs rounded-lg text-rose-500 hover:text-rose-600 hover:bg-rose-500/10 cursor-pointer"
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
                      placeholder="例如 zai-coding-cn 或 local-vllm"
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
                    placeholder="输入 API 密钥，保存后自动隐匿"
                    className="h-8 text-xs font-mono mt-1"
                  />
                </label>

                <label className="block text-xs font-medium text-foreground">
                  默认生效模型（可选）
                  <Input
                    value={addModel}
                    onChange={(e) => setAddModel(e.target.value)}
                    placeholder="从目录选择或输入完整模型 ID，留空不切换"
                    className="h-8 text-xs font-mono mt-1"
                  />
                </label>

                {addModelChoices.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                    <span className="text-[10px] text-muted-foreground mr-1">目录候选:</span>
                    {addModelChoices.map((m) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => setAddModel(m)}
                        className={`px-2 py-0.5 text-[10px] rounded transition-all cursor-pointer ${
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
            <button
              type="button"
              onClick={() => {
                setAddProvider('');
                setAddKey('');
                setAddModel('');
                setAddBaseUrl('');
                setIsAdding(true);
              }}
              className="w-full rounded-xl border-2 border-dashed border-border/80 hover:border-primary/60 hover:bg-primary/5 py-3.5 px-4 flex items-center justify-center gap-1.5 text-sm font-medium text-muted-foreground hover:text-foreground transition-all cursor-pointer group shadow-2xs"
            >
              <Plus className="size-4 text-muted-foreground group-hover:text-primary transition-colors" />
              <span>添加模型提供商</span>
            </button>
          )}
          <BudgetSettings sid={sid} config={config} />
        </div>

        {/* General Settings Tab */}
        <div className={activeTab === 'general' ? 'space-y-5' : 'hidden'}>
          <div className="rounded-xl border bg-card p-4 space-y-4 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">执行权限与配置档案</h4>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="grid gap-1.5 text-xs font-medium text-foreground">
                权限模式
                <Select
                  value={config.permission_mode}
                  onValueChange={(value) => {
                    void update('permission_mode', value);
                  }}
                  disabled={saving}
                >
                  <SelectTrigger aria-label="权限模式" className="h-9 text-xs">
                    <SelectValue placeholder="未设置" />
                  </SelectTrigger>
                  <SelectContent>
                    {capabilities.data?.permission_modes.map((value) => (
                      <SelectItem key={value} value={value}>
                        {permissionLabels[value] ?? value}（{value}）
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </label>
              <div className="grid gap-1.5 text-xs font-medium text-foreground">
                <span>工具状态</span>
                <div className="flex h-9 items-center rounded-md border bg-muted/30 px-3 text-xs text-muted-foreground">
                  <span className="inline-block size-2 rounded-full bg-emerald-500 mr-2" />
                  全量工具已就绪（无条件注入）
                </div>
              </div>
            </div>
          </div>

          <div className="rounded-xl border bg-card p-4 space-y-3 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">生成输出上限</h4>
            <form
              className="flex items-end gap-2"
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

          <div className="rounded-xl border bg-card p-4 space-y-3 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">交互与输出偏好</h4>
            <div className="grid gap-3 sm:grid-cols-3 text-xs">
              {(['thinking', 'verbose', 'input_suggest'] as const).map((key) => (
                <label
                  key={key}
                  className="flex items-center gap-2.5 rounded-lg border p-2.5 hover:bg-muted/40 cursor-pointer transition-colors"
                >
                  <Checkbox
                    checked={config[key] === true}
                    disabled={saving}
                    onCheckedChange={(value) => {
                      void update(key, value === true);
                    }}
                  />
                  <span className="font-medium text-foreground">
                    {{ thinking: '公开思考摘要', verbose: '详细输出', input_suggest: '输入建议' }[key]}
                  </span>
                </label>
              ))}
            </div>
          </div>
        </div>

        {/* Account Tab */}
        <div className={activeTab === 'account' ? 'space-y-5' : 'hidden'}>
          <div className="rounded-xl border bg-card p-4 space-y-3 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">用户身份</h4>
            <div className="grid gap-2 sm:grid-cols-2 text-xs">
              <div className="rounded-lg bg-muted/40 p-2.5">
                <span className="text-muted-foreground block text-[10px]">用户名</span>
                <span className="font-semibold">{user?.username ?? '未知用户'}</span>
              </div>
              <div className="rounded-lg bg-muted/40 p-2.5">
                <span className="text-muted-foreground block text-[10px]">用户 ID</span>
                <span className="font-semibold">{uid ?? '未登录'}</span>
              </div>
            </div>
          </div>

          <div className="rounded-xl border bg-card p-4 space-y-3 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">当前会话信息</h4>
            <div className="text-xs space-y-1.5">
              <div className="text-muted-foreground">
                会话 ID：
                <code className="text-foreground font-mono bg-muted px-1.5 py-0.5 rounded">
                  {sid}
                </code>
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

        {/* Plugins Tab */}
        <div className={activeTab === 'plugins' ? 'space-y-4' : 'hidden'}>
          <div className="grid gap-3 sm:grid-cols-2">
            {[
              {
                title: '农事时空决策引擎',
                desc: '水稻/小麦全生育期水肥药处方模型与田块结构化建档',
                tag: '核心内置',
              },
              {
                title: '矢量地理信息工具 (GIS)',
                desc: 'GeoJSON / Shapefile / KML 矢量地块解析、坐标投影转换与拓扑校验',
                tag: '已挂载',
              },
              {
                title: '遥感影像栅格解译',
                desc: '高分辨率多光谱 COG / GeoTIFF 像素切片与波段植被指数计算',
                tag: '已挂载',
              },
              {
                title: '沙箱代码执行与终端',
                desc: '受限工作区脚本运行环境、Python 农事算法计算引擎',
                tag: '运行中',
              },
            ].map((tool) => (
              <div
                key={tool.title}
                className="rounded-xl border bg-card p-3.5 space-y-1.5 shadow-2xs"
              >
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-xs text-foreground">{tool.title}</span>
                  <span className="rounded-full bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-600 dark:text-emerald-400">
                    {tool.tag}
                  </span>
                </div>
                <p className="text-[11px] text-muted-foreground leading-relaxed">{tool.desc}</p>
              </div>
            ))}
          </div>
        </div>

        {/* Agent Presets Tab */}
        <div className={activeTab === 'agent' ? 'space-y-4' : 'hidden'}>
          <div className="space-y-3">
            {[
              {
                name: '农事规划智能体 (默认)',
                desc: '面向水稻/小麦农事决策，提供精准施肥、灌溉、病虫害防控策略与田块级操作规范。',
                active: true,
              },
              {
                name: '全栈地理信息工程师',
                desc: '面向多源遥感解译、矢量地图图层编辑与空间分析算法设计。',
                active: false,
              },
              {
                name: '代码与系统诊断专家',
                desc: '专精高质量代码重构、测试驱动开发 (TDD) 与运行时性能调优。',
                active: false,
              },
            ].map((preset) => (
              <div
                key={preset.name}
                className="flex items-center justify-between rounded-xl border bg-card p-3.5 shadow-2xs"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-xs text-foreground">{preset.name}</span>
                    {preset.active && (
                      <span className="rounded-full bg-primary/10 px-2 py-0.5 text-[10px] font-medium text-primary">
                        生效中
                      </span>
                    )}
                  </div>
                  <p className="text-[11px] text-muted-foreground mt-0.5">{preset.desc}</p>
                </div>
                <Button
                  variant={preset.active ? 'secondary' : 'outline'}
                  size="sm"
                  className="h-7 text-xs px-3 shrink-0"
                >
                  {preset.active ? '当前预设' : '切换'}
                </Button>
              </div>
            ))}
          </div>
        </div>

        {/* Advanced Tab */}
        <div className={activeTab === 'advanced' ? 'space-y-5' : 'hidden'}>
          <div className="rounded-xl border bg-card p-4 space-y-4 shadow-xs">
            <h4 className="font-semibold text-sm text-foreground">反向代理与本地模型接口</h4>
            {(['custom_base_url', 'ollama_base_url'] as const).map((key) => (
              <form
                key={key}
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
                    aria-label={key}
                    placeholder="例如 https://api.openai-proxy.com/v1 或 http://localhost:11434"
                    className="h-9 text-xs font-mono"
                  />
                </label>
                <Button type="submit" size="sm" variant="outline" disabled={saving} className="h-9">
                  应用
                </Button>
              </form>
            ))}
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
                  setLocalError('可选功能配置不是有效 JSON。');
                }
              }}
            >
              应用可选功能
            </Button>
          </div>
        </div>

        <details className="space-y-3 rounded-xl border bg-card p-4">
          <summary className="flex cursor-pointer items-center justify-between text-sm font-semibold">
            <span>识图模型</span>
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
                <div className="text-[11px] text-muted-foreground break-all">
                  {canBindCustom
                    ? `自定义能力声明绑定目标：${customProvider} · ${customEndpoint} · ${customBareModel}`
                    : '选择 custom/... 或 lmstudio/... 模型并配置有效端点 URL 后，可为该具体端点与模型单独声明识图与工具能力。'}
                </div>
                {currentDecl && !declMatches && (
                  <div className="text-[11px] text-amber-600 dark:text-amber-400">
                    已有声明绑定至 {currentDecl.provider}/{currentDecl.model}，未作用于当前模型或端点。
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
                  <span>支持图片输入（仅纯识图 / 无工具）</span>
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
                  <span>支持图片 + 工具调用（允许主对话带图调工具）</span>
                </label>
              </div>
            );
          })()}
          <p className="text-xs text-muted-foreground">当前模型能看图时直接使用；否则可选择备用模型。目录候选不代表已确认看图能力。密钥在对应供应商连接中管理，外发时仍需确认目标。</p>
        </details>
        <details className="space-y-3 rounded-xl border bg-card p-4">
          <summary className="flex cursor-pointer items-center justify-between text-sm font-semibold">
            <span>语音识别设置</span>
            <span className="text-xs font-normal text-muted-foreground">
              {config.speech_backend && config.speech_backend !== 'whisper_local'
                ? config.speech_backend === 'none'
                  ? '当前：已关闭'
                  : `当前：${config.speech_backend}`
                : '当前：本地 Whisper（默认）'}
            </span>
          </summary>
          <SpeechSettings sid={sid} watch={JSON.stringify(config)} saving={saving} update={update} />
          {credentials.filter(([provider]) => provider === 'dashscope').map(([, label, key]) => (
            <MediaCredentialForm key={key} label={label} onSave={(val) => useConfigStore.getState().updateConfig(sid, key, val)} />
          ))}
        </details>
      </main>

      {/* Config File Viewer Dialog */}
      <Dialog open={configViewerOpen} onOpenChange={setConfigViewerOpen}>
        <DialogContent className="sm:max-w-xl rounded-2xl">
          <DialogHeader>
            <DialogTitle className="text-base font-bold flex items-center gap-2">
              <Code className="size-4 text-primary" />
              当前会话配置 (JSON)
            </DialogTitle>
            <DialogDescription className="text-xs text-muted-foreground">
              当前会话（{sid}）的完整参数快照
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
        setError(cause instanceof Error ? cause.message : '无法建立设置会话。')
      );
    }
  }, [settingsOpen, activeSessionId, ensureSession]);

  return (
    <Dialog open={settingsOpen} onOpenChange={setSettingsOpen}>
      <DialogContent className="max-h-[85vh] sm:max-w-4xl p-0 gap-0 overflow-hidden flex flex-col rounded-2xl">
        <DialogHeader className="border-b px-5 py-3">
          <div className="flex items-center justify-between">
            <div>
              <DialogTitle className="text-base font-bold flex items-center gap-2">
                <Settings className="size-4 text-primary" />
                连接与执行设置
              </DialogTitle>
              <DialogDescription className="text-xs text-muted-foreground mt-0.5">
                与当前会话绑定，不覆盖其他会话的模型和权限。
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>
        <ErrorNotice message={error} />
        {activeSessionId ? (
          <SettingsForm key={`${identity}:${activeSessionId}`} sid={activeSessionId} />
        ) : (
          <div className="p-8">
            <Loading text="正在初始化设置…" />
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
