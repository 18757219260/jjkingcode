import { useEffect, useRef, useState } from 'react';
import {
  Activity,
  Brain,
  Check,
  ChevronRight,
  Code,
  Copy,
  FileCode2,
  Loader2,
  Pencil,
  Plug,
  Plus,
  Puzzle,
  Settings,
  Trash2,
  X,
} from 'lucide-react';
import type { JsonValue } from '@/generated/protocol';
import { providerNeedsApiKey, resolveProviderHealth } from '@/lib/providerHealth';
import { useConfigStore } from '@/store/useConfigStore';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore, type SettingsTabKey } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { focusDialogContainer } from '@/lib/dialogFocus';
import type { Capabilities } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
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
import { ProviderIcon } from './ProviderIcon';
import { SpeechSettings } from './SpeechSettings';
import { McpSettingsPanel } from './McpSettingsPanel';
import { PluginSettingsPanel } from './PluginSettingsPanel';
import { MemorySettingsPanel } from './MemorySettingsPanel';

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

const navItems: ReadonlyArray<{ id: SettingsTabKey; label: string; icon: typeof Settings }> = [
  { id: 'basic', label: '基础配置', icon: Settings },
  { id: 'advanced', label: '高级', icon: Code },
  { id: 'mcp', label: 'MCP 服务', icon: Plug },
  { id: 'plugins', label: '插件', icon: Puzzle },
  { id: 'memory', label: '记忆', icon: Brain },
];

// MCP servers, plugins and memories live in user/project config, not in the session.
const SETTINGS_SCOPE_NOTE: Record<SettingsTabKey, string> = {
  basic: '配置仅对当前对话生效。',
  advanced: '配置仅对当前对话生效。',
  mcp: 'MCP 服务保存在本机配置中，对所有对话生效。',
  plugins: '插件保存在本机用户目录，安装后立即对所有对话生效。',
  memory: '记忆在多个对话之间共享。',
};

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
  const error = useConfigStore((state) => state.errors[sid]);
  const capabilities = useOwnedQuery<Capabilities>(
    `/api/platform/capabilities?session_id=${encodeURIComponent(sid)}`,
    { watch: JSON.stringify(config) }
  );
  const [localError, setLocalError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [maxTokens, setMaxTokens] = useState('');
  const activeTab = useWorkbenchStore((state) => state.settingsTab);
  const setActiveTab = useWorkbenchStore((state) => state.setSettingsTab);
  const [providerFormMode, setProviderFormMode] = useState<'closed' | 'add' | 'edit'>('closed');
  const [editingProvider, setEditingProvider] = useState<string | null>(null);
  const [chatProvider, setChatProvider] = useState('');
  const [chatModel, setChatModel] = useState('');
  const [chatKey, setChatKey] = useState('');
  const [chatBaseUrl, setChatBaseUrl] = useState('');
  const [visionProvider, setVisionProvider] = useState('');
  const [visionModel, setVisionModel] = useState('');
  const [visionKey, setVisionKey] = useState('');
  const [visionBaseUrl, setVisionBaseUrl] = useState('');
  const syncedChatRef = useRef<string | null>(null);
  const syncedVisionRef = useRef<string | null>(null);
  const syncedBaseUrlRef = useRef<string | null>(null);
  const formModeRef = useRef<'closed' | 'add' | 'edit'>('closed');
  formModeRef.current = providerFormMode;

  const checkResults = useConfigStore((state) => state.providerChecks);
  const checkingProvider = useConfigStore((state) => state.checkingProviders);
  const checkProviderStore = useConfigStore((state) => state.checkProvider);
  const clearProviderCheck = useConfigStore((state) => state.clearProviderCheck);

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
    setMaxTokens(String(config?.max_tokens ?? ''));
  }, [config]);

  const modelIdFor = (provider: string, id: string) => (id.startsWith(`${provider}/`) ? id : `${provider}/${id}`);
  const bareModelFor = (provider: string, id: string) =>
    id.startsWith(`${provider}/`) ? id.slice(provider.length + 1) : id;
  const providerDisplayName = (provider: string) =>
    providerPresets[provider]?.name ??
    (provider === 'ollama' ? 'Ollama 本地模型' : provider === 'lmstudio' ? 'LM Studio' : provider);
  const isFreeformChatProvider = (provider: string) =>
    provider === 'custom' || provider === 'lmstudio' || provider === 'requesty' || provider === 'runcrate';

  const savedChatRaw = (config?.model ?? '').trim();
  const savedChatProvider = savedChatRaw.includes('/') ? savedChatRaw.split('/', 1)[0] : '';

  const chatModelsFor = (provider: string): string[] => {
    if (!provider) return [];
    const catalog = modelDirectory.find((item) => item.provider === provider)?.models ?? [];
    const gw = gatewayCatalogues[`${sid}:${provider}`]?.models.map((m) => m.id) ?? [];
    const combined = [...catalog, ...gw].map((id) => modelIdFor(provider, id));
    if (savedChatProvider === provider && savedChatRaw && !combined.includes(savedChatRaw)) {
      combined.push(savedChatRaw);
    }
    return Array.from(new Set(combined));
  };

  const hasOllamaInDir = modelDirectory.some((item) => item.provider === 'ollama');
  const chatProviders = Array.from(
    new Set([
      ...Object.keys(providerPresets),
      ...(hasOllamaInDir || savedChatProvider === 'ollama' ? ['ollama'] : []),
      ...(savedChatProvider ? [savedChatProvider] : []),
    ]),
  );

  const configuredChatProviders = Array.from(
    new Set([
      ...Object.keys(providerPresets).filter((p) => config?.api_keys_configured?.[p] === true),
      ...(savedChatProvider && config?.api_keys_configured?.[savedChatProvider] === true
        ? [savedChatProvider]
        : []),
    ]),
  ).sort((a, b) => (a === savedChatProvider ? -1 : b === savedChatProvider ? 1 : 0));

  const visibleChatRows = Array.from(
    new Set([
      ...(savedChatProvider ? [savedChatProvider] : []),
      ...configuredChatProviders,
    ]),
  );

  useEffect(() => {
    if (!config) return;
    const rawBaseUrl = String(config.custom_base_url ?? '');
    if (syncedBaseUrlRef.current !== rawBaseUrl) {
      syncedBaseUrlRef.current = rawBaseUrl;
      setChatBaseUrl(rawBaseUrl);
      setVisionBaseUrl(rawBaseUrl);
    }
    if (savedChatRaw !== syncedChatRef.current) {
      syncedChatRef.current = savedChatRaw;
      if (formModeRef.current === 'closed' && savedChatRaw && savedChatProvider) {
        setChatProvider(savedChatProvider);
        setChatModel(
          isFreeformChatProvider(savedChatProvider)
            ? bareModelFor(savedChatProvider, savedChatRaw)
            : savedChatRaw,
        );
        return;
      }
    }
    if (formModeRef.current === 'closed' && !chatProvider && chatProviders.length > 0) {
      const preferred =
        chatProviders.find((p) => config.api_keys_configured?.[p] === true) ?? chatProviders[0];
      setChatProvider(preferred);
      setChatModel(isFreeformChatProvider(preferred) ? '' : (chatModelsFor(preferred)[0] ?? ''));
    } else if (chatProvider && !chatModel && !isFreeformChatProvider(chatProvider)) {
      const firstModel = chatModelsFor(chatProvider)[0] ?? '';
      if (firstModel) setChatModel(firstModel);
    }
  }, [config?.model, config?.custom_base_url, modelDirectory]);

  const savedVisionRaw = (config?.image_vision_model ?? '').trim();
  const savedVisionProvider = savedVisionRaw.includes('/') ? savedVisionRaw.split('/', 1)[0] : '';

  const visionModelsFor = (provider: string): string[] => {
    if (!provider) return [];
    const entry = modelDirectory.find((item) => item.provider === provider);
    const catalog = entry ? (entry.vision_models ?? entry.models) : [];
    const gw = gatewayCatalogues[`${sid}:${provider}`]?.models.map((m) => m.id) ?? [];
    const combined = [...catalog, ...gw].map((id) => modelIdFor(provider, id));
    if (savedVisionProvider === provider && savedVisionRaw && !combined.includes(savedVisionRaw)) {
      combined.push(savedVisionRaw);
    }
    return Array.from(new Set(combined));
  };

  const visionProviders = Array.from(
    new Set([
      ...modelDirectory
        .filter(({ provider, models, vision_models }) => {
          const isSupported = provider in providerPresets || provider === 'ollama' || provider === 'lmstudio';
          if (!isSupported) return false;
          const hasVisionModels = (vision_models ?? models).length > 0;
          const gwHasModels = (gatewayCatalogues[`${sid}:${provider}`]?.models.length ?? 0) > 0;
          return hasVisionModels || gwHasModels || provider === 'custom' || provider === 'requesty' || provider === 'runcrate';
        })
        .map((item) => item.provider),
      ...(savedVisionProvider ? [savedVisionProvider] : []),
      'custom',
    ]),
  );

  useEffect(() => {
    if (!config) return;
    if (savedVisionRaw !== syncedVisionRef.current) {
      syncedVisionRef.current = savedVisionRaw;
      if (savedVisionRaw && savedVisionProvider) {
        setVisionProvider(savedVisionProvider);
        setVisionModel(
          savedVisionProvider === 'custom' ? bareModelFor('custom', savedVisionRaw) : savedVisionRaw,
        );
        return;
      }
    }
    if (!visionProvider && visionProviders.length > 0) {
      const preferred =
        visionProviders.find((p) => config.api_keys_configured?.[p] === true) ?? visionProviders[0];
      setVisionProvider(preferred);
      setVisionModel(preferred === 'custom' ? '' : (visionModelsFor(preferred)[0] ?? ''));
    } else if (visionProvider && !visionModel && visionProvider !== 'custom') {
      const firstModel = visionModelsFor(visionProvider)[0] ?? '';
      if (firstModel) setVisionModel(firstModel);
    }
  }, [config?.image_vision_model, modelDirectory, gatewayCatalogues]);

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

  const updatePatch = async (patch: Record<string, JsonValue>): Promise<boolean> => {
    setSaving(true);
    setLocalError(null);
    try {
      await useConfigStore.getState().updateConfigPatch(sid, patch);
      return true;
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '保存失败。');
      return false;
    } finally {
      setSaving(false);
    }
  };

  const closeProviderForm = () => {
    setProviderFormMode('closed');
    setEditingProvider(null);
    setChatKey('');
  };

  const openAddProvider = () => {
    const nextProvider =
      chatProviders.find((p) => p !== 'custom' && config?.api_keys_configured?.[p] !== true) ??
      chatProviders[0] ??
      '';
    setEditingProvider(null);
    setProviderFormMode('add');
    setChatProvider(nextProvider);
    setChatKey('');
    setChatBaseUrl(String(config?.custom_base_url ?? ''));
    setChatModel(isFreeformChatProvider(nextProvider) ? '' : (chatModelsFor(nextProvider)[0] ?? ''));
  };

  const openEditProvider = (targetProvider: string) => {
    setEditingProvider(targetProvider);
    setProviderFormMode('edit');
    setChatProvider(targetProvider);
    setChatKey('');
    setChatBaseUrl(String(config?.custom_base_url ?? ''));
    if (targetProvider === savedChatProvider && savedChatRaw) {
      setChatModel(
        isFreeformChatProvider(targetProvider)
          ? bareModelFor(targetProvider, savedChatRaw)
          : savedChatRaw,
      );
      return;
    }
    setChatModel(isFreeformChatProvider(targetProvider) ? '' : (chatModelsFor(targetProvider)[0] ?? ''));
  };

  const handleQuickActivate = async (targetProvider: string) => {
    const candidates = chatModelsFor(targetProvider);
    if (isFreeformChatProvider(targetProvider) || candidates.length === 0) {
      openEditProvider(targetProvider);
      return;
    }
    await update('model', candidates[0]);
  };

  const handleChatProviderChange = (nextProvider: string) => {
    setChatProvider(nextProvider);
    setChatKey('');
    if (nextProvider === savedChatProvider && savedChatRaw) {
      setChatModel(
        isFreeformChatProvider(nextProvider) ? bareModelFor(nextProvider, savedChatRaw) : savedChatRaw,
      );
      return;
    }
    setChatModel(isFreeformChatProvider(nextProvider) ? '' : (chatModelsFor(nextProvider)[0] ?? ''));
  };

  const handleSaveChat = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!chatProvider) return;
    setSaving(true);
    setLocalError(null);
    try {
      const fullModelId = routedModel(chatProvider, chatModel);
      if (!fullModelId) {
        throw new Error('请选择或输入对话模型。');
      }
      if (chatProvider === 'custom') {
        const trimmedUrl = chatBaseUrl.trim();
        if (!trimmedUrl) {
          throw new Error('请填写自定义模型接口地址。');
        }
        if (trimmedUrl !== (config?.custom_base_url ?? '').trim()) {
          await useConfigStore.getState().updateConfig(sid, 'custom_base_url', trimmedUrl);
        }
      }
      if (chatKey.trim()) {
        const keyName = providerPresets[chatProvider]?.keyName ?? `${chatProvider}_api_key`;
        await useConfigStore.getState().updateConfig(sid, keyName, chatKey.trim());
        setChatKey('');
      }
      await useConfigStore.getState().updateConfig(sid, 'model', fullModelId);
      closeProviderForm();
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleRemoveProvider = async (targetProvider: string) => {
    setSaving(true);
    setLocalError(null);
    try {
      const keyName = providerPresets[targetProvider]?.keyName ?? `${targetProvider}_api_key`;
      const patch: Record<string, JsonValue> = {};
      if (!['ollama', 'lmstudio'].includes(targetProvider)) {
        patch[keyName] = '';
      }
      if (targetProvider === 'custom') {
        patch.custom_base_url = '';
      }
      if (targetProvider === savedChatProvider) {
        const fallback = configuredChatProviders.find(
          (candidate) => candidate !== targetProvider && chatModelsFor(candidate).length > 0,
        );
        patch.model = fallback ? chatModelsFor(fallback)[0] : '';
      }
      await useConfigStore.getState().updateConfigPatch(sid, patch);
      setChatKey('');
      if (editingProvider === targetProvider) {
        closeProviderForm();
      }
      clearProviderCheck(targetProvider);
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '清除失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleCheckProvider = async (p: string) => {
    await checkProviderStore(sid, p, { force: true });
  };

  if (!config) {
    return (
      <div className="p-8">
        <ErrorNotice message={error ?? localError} />
        <Loading text="加载中…" />
      </div>
    );
  }

  const handleVisionProviderChange = (nextProvider: string) => {
    setVisionProvider(nextProvider);
    setVisionKey('');
    if (nextProvider === savedVisionProvider && savedVisionRaw) {
      setVisionModel(nextProvider === 'custom' ? bareModelFor('custom', savedVisionRaw) : savedVisionRaw);
      return;
    }
    setVisionModel(nextProvider === 'custom' ? '' : (visionModelsFor(nextProvider)[0] ?? ''));
  };

  const handleSaveVision = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!visionProvider) return;
    setSaving(true);
    setLocalError(null);
    try {
      const fullModelId = routedModel(visionProvider, visionModel);
      if (!fullModelId) {
        throw new Error('请选择或输入识图模型。');
      }
      if (visionProvider === 'custom') {
        const trimmedUrl = visionBaseUrl.trim();
        if (!trimmedUrl) {
          throw new Error('请填写自定义模型接口地址。');
        }
        if (trimmedUrl !== (config?.custom_base_url ?? '').trim()) {
          await useConfigStore.getState().updateConfig(sid, 'custom_base_url', trimmedUrl);
        }
      }
      if (visionKey.trim()) {
        const keyName = providerPresets[visionProvider]?.keyName ?? `${visionProvider}_api_key`;
        await useConfigStore.getState().updateConfig(sid, keyName, visionKey.trim());
        setVisionKey('');
      }
      await useConfigStore.getState().updateConfig(sid, 'image_vision_model', fullModelId);
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setSaving(false);
    }
  };

  const chatModelOptions = isFreeformChatProvider(chatProvider) ? [] : chatModelsFor(chatProvider);
  const chatNeedsKey = Boolean(chatProvider && !['ollama', 'lmstudio', 'custom'].includes(chatProvider));
  const chatHasKey = Boolean(chatProvider && config?.api_keys_configured?.[chatProvider] === true);
  const saveChatDisabled =
    saving ||
    !chatProvider ||
    !chatModel.trim() ||
    (chatProvider === 'custom' && !chatBaseUrl.trim()) ||
    (chatNeedsKey && !chatHasKey && !chatKey.trim());

  const visionModelOptions = visionProvider === 'custom' ? [] : visionModelsFor(visionProvider);
  const visionNeedsKey = Boolean(visionProvider && !['ollama', 'lmstudio', 'custom'].includes(visionProvider));
  const visionHasKey = Boolean(visionProvider && config?.api_keys_configured?.[visionProvider] === true);
  const saveVisionDisabled =
    saving ||
    !visionProvider ||
    !visionModel.trim() ||
    (visionProvider === 'custom' && !visionBaseUrl.trim()) ||
    (visionNeedsKey && !visionHasKey && !visionKey.trim());

  const sectionCardClass =
    'group rounded-xl border border-border/80 bg-background/55 px-4 py-3.5 transition-[background-color,border-color,box-shadow] duration-150 hover:border-border open:bg-card open:shadow-[0_1px_3px_rgba(25,24,21,0.05)] dark:open:shadow-none';
  const sectionSummaryClass =
    'flex cursor-pointer list-none items-center justify-between gap-3 text-sm font-semibold select-none [&::-webkit-details-marker]:hidden';
  const sectionBodyClass = 'mt-3.5 space-y-3 border-t border-border/60 pt-3.5';

  return (
    <div className="flex flex-1 min-h-0 flex-col sm:flex-row overflow-hidden divide-y sm:divide-y-0 sm:divide-x divide-border">
      {/* Navigation: horizontal strip on mobile, sidebar on desktop */}
      <aside className="flex sm:block sm:w-44 shrink-0 gap-1 overflow-x-auto sm:overflow-y-auto bg-background/85 px-3 py-2 sm:p-3 sm:space-y-1 select-none">
        {navItems.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setActiveTab(id)}
            className={`flex shrink-0 sm:w-full items-center gap-2 sm:gap-2.5 rounded-lg px-2.5 sm:px-3 py-1.5 sm:py-2 text-left text-xs transition-colors duration-150 cursor-pointer ${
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
            <span className="whitespace-nowrap sm:truncate">{label}</span>
          </button>
        ))}
      </aside>

      {/* Right Content Area */}
      <main className="flex-1 min-w-0 overflow-y-auto bg-card p-4 sm:p-6 space-y-5">
        <ErrorNotice message={error ?? localError ?? capabilities.error} />

        {/* Header Bar — shown only for session config tabs; management panels own their header actions */}
        {(activeTab === 'basic' || activeTab === 'advanced') && (
        <div className="flex items-start justify-between gap-4 border-b border-border/80 pb-3.5">
          <div>
            <h3 className="font-serif text-lg font-bold tracking-tight text-foreground">
              {navItems.find((item) => item.id === activeTab)?.label ?? '基础配置'}
            </h3>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setConfigViewerOpen(true)}
            className="h-8 gap-1.5 text-xs rounded-lg shadow-none text-muted-foreground hover:text-foreground cursor-pointer shrink-0"
          >
            <FileCode2 className="size-3.5" />
            查看配置
          </Button>
        </div>
        )}

        {/* Basic Settings Tab */}
        {activeTab === 'basic' && (
        <div className="space-y-4">
          <section aria-label="模型提供商列表" className="space-y-2.5">
            {visibleChatRows.map((p) => {
              const isCurrentRow = p === savedChatProvider;
              const isRowConfigured = config.api_keys_configured?.[p] === true;
              const isEditingThis = providerFormMode === 'edit' && editingProvider === p;
              const checkResult = checkResults[p];
              const isChecking = Boolean(checkingProvider[p]);
              const canCheckRow =
                isRowConfigured || !providerNeedsApiKey(p) || (p === 'custom' && Boolean(config.custom_base_url?.trim()));
              const health = resolveProviderHealth({
                provider: p,
                model: isCurrentRow ? savedChatRaw : undefined,
                configured: isRowConfigured,
                customBaseUrl: config.custom_base_url,
                checking: isChecking,
                result: checkResult ?? null,
              });

              if (isEditingThis) {
                return (
                  <form
                    key={p}
                    onSubmit={(event) => void handleSaveChat(event)}
                    className="rounded-xl border border-border bg-card p-4 shadow-[0_1px_3px_rgba(25,24,21,0.06)] dark:shadow-none space-y-3"
                  >
                    <div className="flex items-center justify-between border-b border-border/60 pb-2.5">
                      <span className="text-sm font-semibold text-foreground">
                        编辑 {providerDisplayName(p)}
                      </span>
                      <button
                        type="button"
                        aria-label="关闭编辑"
                        onClick={closeProviderForm}
                        className="text-muted-foreground hover:text-foreground p-1 cursor-pointer"
                      >
                        <X className="size-4" />
                      </button>
                    </div>
                    <label className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
                      模型
                      {!isFreeformChatProvider(p) && chatModelOptions.length > 0 ? (
                        <Select
                          disabled={saving}
                          value={chatModel}
                          onValueChange={(value) => setChatModel(value)}
                        >
                          <SelectTrigger aria-label="对话模型选择" className="h-9 w-full min-w-0 font-mono text-xs">
                            <SelectValue placeholder="选择模型" />
                          </SelectTrigger>
                          <SelectContent>
                            {chatModelOptions.map((fullId) => (
                              <SelectItem key={fullId} value={fullId} className="font-mono text-xs">
                                {bareModelFor(p, fullId)}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      ) : (
                        <Input
                          aria-label="对话模型选择"
                          value={chatModel}
                          onChange={(event) => setChatModel(event.target.value)}
                          placeholder="输入模型 ID"
                          maxLength={512}
                          className="h-9 text-xs font-mono"
                        />
                      )}
                    </label>
                    {(p === 'requesty' || p === 'runcrate') && (
                      <GatewayModels sid={sid} provider={p} onSelect={setChatModel} />
                    )}
                    {p === 'custom' && (
                      <label className="grid gap-1.5 text-xs font-medium text-foreground">
                        接口地址 (Base URL)
                        <Input
                          type="url"
                          aria-label="对话接口地址"
                          placeholder="https://api.openai-proxy.com/v1"
                          value={chatBaseUrl}
                          onChange={(event) => setChatBaseUrl(event.target.value)}
                          className="h-9 text-xs font-mono"
                        />
                      </label>
                    )}
                    {!['ollama', 'lmstudio'].includes(p) && (
                      <label className="grid gap-1.5 text-xs font-medium text-foreground">
                        {chatHasKey
                          ? 'API 密钥（已配置，留空复用）'
                          : p === 'custom'
                          ? 'API 密钥（可选）'
                          : 'API 密钥 *'}
                        <Input
                          type="password"
                          autoComplete="new-password"
                          data-1p-ignore="true"
                          data-lpignore="true"
                          data-form-type="other"
                          aria-label="对话 API 密钥"
                          placeholder={chatHasKey ? '留空复用已保存密钥，或输入新密钥替换' : '输入 API Key'}
                          value={chatKey}
                          onChange={(event) => setChatKey(event.target.value)}
                          className="h-9 text-xs font-mono"
                        />
                      </label>
                    )}
                    <div className="flex flex-wrap items-center gap-2 pt-0.5">
                      <Button type="submit" size="sm" className="h-8 text-xs" disabled={saveChatDisabled}>
                        保存并设为当前
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-8 text-xs"
                        disabled={saving}
                        onClick={closeProviderForm}
                      >
                        取消
                      </Button>
                    </div>
                  </form>
                );
              }

              return (
                <div
                  key={p}
                  className={`flex items-center justify-between gap-3 rounded-xl border px-3.5 py-2.5 transition-colors duration-150 ${
                    isCurrentRow
                      ? 'border-border bg-card shadow-[0_1px_2px_rgba(25,24,21,0.04)] dark:shadow-none'
                      : 'border-border/80 bg-background/55 hover:border-border'
                  }`}
                >
                  <div className="flex items-center gap-3 min-w-0 flex-1">
                    <ProviderIcon provider={p} active={isCurrentRow} tone={health.tone} />
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="truncate font-semibold text-sm text-foreground">
                          {providerDisplayName(p)}
                        </span>
                        <span
                          className={`inline-block size-2 shrink-0 rounded-full ${health.dotClass}`}
                          title={health.tooltip}
                        />
                        <span
                          className={`text-xs font-medium shrink-0 ${
                            isCurrentRow && !isRowConfigured && providerNeedsApiKey(p)
                              ? 'text-destructive'
                              : 'text-muted-foreground'
                          }`}
                        >
                          {isCurrentRow
                            ? isRowConfigured || !providerNeedsApiKey(p)
                              ? '当前'
                              : '未配密钥'
                            : '已配置'}
                        </span>
                      </div>
                      {((isCurrentRow && savedChatRaw) || health.rowStatusLabel) && (
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
                          {isCurrentRow && savedChatRaw && (
                            <span className="truncate font-mono text-muted-foreground">
                              {savedChatRaw}
                            </span>
                          )}
                          {health.rowStatusLabel && (
                            <span className={`font-medium tabular-nums ${health.textClass}`}>
                              {health.rowStatusLabel}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    {!isCurrentRow && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={saving}
                        onClick={() => void handleQuickActivate(p)}
                        className="h-7 gap-1 px-2.5 text-xs rounded-lg shadow-none cursor-pointer"
                      >
                        <Check className="size-3.5" />
                        启用
                      </Button>
                    )}
                    {canCheckRow && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        aria-label="测连通"
                        title={isChecking ? '正在检测连通性…' : '测连通'}
                        disabled={isChecking || saving}
                        onClick={() => void handleCheckProvider(p)}
                        className="size-7 rounded-lg text-muted-foreground hover:text-foreground cursor-pointer"
                      >
                        {isChecking ? (
                          <Loader2 className="size-3.5 animate-spin text-ochre" />
                        ) : (
                          <Activity className="size-3.5" />
                        )}
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label="编辑"
                      title="编辑配置"
                      disabled={saving}
                      onClick={() => openEditProvider(p)}
                      className="size-7 rounded-lg text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      <Pencil className="size-3.5" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label="删除"
                      title="删除供应商"
                      disabled={saving}
                      onClick={() => void handleRemoveProvider(p)}
                      className="size-7 rounded-lg text-muted-foreground hover:text-destructive hover:bg-destructive/10 cursor-pointer"
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                </div>
              );
            })}
            {visibleChatRows.length === 0 && providerFormMode !== 'add' && (
              <div className="rounded-xl border border-dashed border-border/80 bg-background/40 px-4 py-3 text-center text-xs text-muted-foreground">
                尚未配置模型提供商，点击下方按钮添加后即可开始对话。
              </div>
            )}

            {providerFormMode === 'add' ? (
              <form
                onSubmit={(event) => void handleSaveChat(event)}
                className="rounded-xl border border-border bg-card p-4 shadow-[0_1px_3px_rgba(25,24,21,0.06)] dark:shadow-none space-y-3"
              >
                <div className="flex items-center justify-between border-b border-border/60 pb-2.5">
                  <div className="flex items-center gap-1.5">
                    <Plus className="size-4 text-seal" />
                    <span className="text-sm font-semibold text-foreground">添加模型提供商</span>
                  </div>
                  <button
                    type="button"
                    aria-label="关闭添加"
                    onClick={closeProviderForm}
                    className="text-muted-foreground hover:text-foreground p-1 cursor-pointer"
                  >
                    <X className="size-4" />
                  </button>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
                    供应商
                    <Select
                      disabled={saving}
                      value={chatProvider}
                      onValueChange={handleChatProviderChange}
                    >
                      <SelectTrigger aria-label="对话供应商" className="h-9 w-full min-w-0 text-xs">
                        <SelectValue placeholder="选择供应商" />
                      </SelectTrigger>
                      <SelectContent>
                        {chatProviders.map((provider) => (
                          <SelectItem key={provider} value={provider}>
                            {providerDisplayName(provider)}
                            {config.api_keys_configured?.[provider] ? ' · 已配密钥' : ''}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </label>
                  <label className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
                    模型
                    {!isFreeformChatProvider(chatProvider) && chatModelOptions.length > 0 ? (
                      <Select
                        disabled={saving}
                        value={chatModel}
                        onValueChange={(value) => setChatModel(value)}
                      >
                        <SelectTrigger aria-label="对话模型选择" className="h-9 w-full min-w-0 font-mono text-xs">
                          <SelectValue placeholder="选择模型" />
                        </SelectTrigger>
                        <SelectContent>
                          {chatModelOptions.map((fullId) => (
                            <SelectItem key={fullId} value={fullId} className="font-mono text-xs">
                              {bareModelFor(chatProvider, fullId)}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    ) : (
                      <Input
                        aria-label="对话模型选择"
                        value={chatModel}
                        onChange={(event) => setChatModel(event.target.value)}
                        placeholder="输入模型 ID"
                        maxLength={512}
                        className="h-9 text-xs font-mono"
                      />
                    )}
                  </label>
                </div>
                {(chatProvider === 'requesty' || chatProvider === 'runcrate') && (
                  <GatewayModels sid={sid} provider={chatProvider} onSelect={setChatModel} />
                )}
                {chatProvider === 'custom' && (
                  <label className="grid gap-1.5 text-xs font-medium text-foreground">
                    接口地址 (Base URL)
                    <Input
                      type="url"
                      aria-label="对话接口地址"
                      placeholder="https://api.openai-proxy.com/v1"
                      value={chatBaseUrl}
                      onChange={(event) => setChatBaseUrl(event.target.value)}
                      className="h-9 text-xs font-mono"
                    />
                  </label>
                )}
                {chatProvider && !['ollama', 'lmstudio'].includes(chatProvider) && (
                  <label className="grid gap-1.5 text-xs font-medium text-foreground">
                    {chatHasKey
                      ? 'API 密钥（已配置，留空复用）'
                      : chatProvider === 'custom'
                      ? 'API 密钥（可选）'
                      : 'API 密钥 *'}
                    <Input
                      type="password"
                      autoComplete="new-password"
                      data-1p-ignore="true"
                      data-lpignore="true"
                      data-form-type="other"
                      aria-label="对话 API 密钥"
                      placeholder={chatHasKey ? '留空复用已保存密钥，或输入新密钥替换' : '输入 API Key'}
                      value={chatKey}
                      onChange={(event) => setChatKey(event.target.value)}
                      className="h-9 text-xs font-mono"
                    />
                  </label>
                )}
                <div className="flex flex-wrap items-center gap-2 pt-0.5">
                  <Button type="submit" size="sm" className="h-8 text-xs" disabled={saveChatDisabled}>
                    保存并设为当前
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-8 text-xs"
                    disabled={saving}
                    onClick={closeProviderForm}
                  >
                    取消
                  </Button>
                </div>
              </form>
            ) : (
              <button
                type="button"
                onClick={openAddProvider}
                className="w-full rounded-xl border border-dashed border-border hover:border-foreground/40 hover:bg-background/80 py-2.5 px-4 flex items-center justify-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground transition-[color,background-color,border-color] duration-150 cursor-pointer group"
              >
                <Plus className="size-3.5 text-muted-foreground group-hover:text-seal transition-colors duration-150" />
                <span>添加模型提供商</span>
              </button>
            )}
          </section>

          <div className="space-y-3 border-t border-border/60 pt-4">

          <details className={sectionCardClass}>
            <summary className={sectionSummaryClass}>
              <span className="flex items-center gap-1.5">
                <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span>识图模型</span>
              </span>
              <span className="max-w-[55%] truncate text-xs font-normal text-muted-foreground">
                {config.image_vision_model
                  ? config.image_vision_model
                  : config.vision_status?.native === true
                  ? '主模型直读'
                  : '未设置'}
              </span>
            </summary>
            <form className={sectionBodyClass} onSubmit={(event) => void handleSaveVision(event)}>
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
                  供应商
                  <Select
                    disabled={saving}
                    value={visionProvider}
                    onValueChange={handleVisionProviderChange}
                  >
                    <SelectTrigger aria-label="识图供应商" className="h-9 w-full min-w-0 text-xs">
                      <SelectValue placeholder="选择供应商" />
                    </SelectTrigger>
                    <SelectContent>
                      {visionProviders.map((provider) => (
                        <SelectItem key={provider} value={provider}>
                          {providerDisplayName(provider)}
                          {config.api_keys_configured?.[provider] ? ' · 已配密钥' : ''}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </label>
                <label className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
                  模型
                  {visionModelOptions.length > 0 && visionProvider !== 'custom' ? (
                    <Select
                      disabled={saving}
                      value={visionModel}
                      onValueChange={(value) => setVisionModel(value)}
                    >
                      <SelectTrigger aria-label="识图模型选择" className="h-9 w-full min-w-0 font-mono text-xs">
                        <SelectValue placeholder="选择模型" />
                      </SelectTrigger>
                      <SelectContent>
                        {visionModelOptions.map((fullId) => (
                          <SelectItem key={fullId} value={fullId} className="font-mono text-xs">
                            {bareModelFor(visionProvider, fullId)}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  ) : (
                    <Input
                      aria-label="识图模型选择"
                      value={visionModel}
                      onChange={(event) => setVisionModel(event.target.value)}
                      placeholder="输入模型 ID"
                      maxLength={512}
                      className="h-9 text-xs font-mono"
                    />
                  )}
                </label>
              </div>
              {visionProvider === 'custom' && (
                <label className="grid gap-1.5 text-xs font-medium text-foreground">
                  接口地址 (Base URL)
                  <Input
                    type="url"
                    aria-label="识图接口地址"
                    placeholder="https://api.example.com/v1"
                    value={visionBaseUrl}
                    onChange={(event) => setVisionBaseUrl(event.target.value)}
                    className="h-9 text-xs font-mono"
                  />
                </label>
              )}
              {visionProvider && !['ollama', 'lmstudio'].includes(visionProvider) && (
                <label className="grid gap-1.5 text-xs font-medium text-foreground">
                  {visionHasKey
                    ? 'API 密钥（已配置，留空复用）'
                    : visionProvider === 'custom'
                    ? 'API 密钥（可选）'
                    : 'API 密钥 *'}
                  <Input
                    type="password"
                    autoComplete="new-password"
                    data-1p-ignore="true"
                    data-lpignore="true"
                    data-form-type="other"
                    aria-label="识图 API 密钥"
                    placeholder={visionHasKey ? '留空复用已保存密钥，或输入新密钥' : '输入 API Key'}
                    value={visionKey}
                    onChange={(event) => setVisionKey(event.target.value)}
                    className="h-9 text-xs font-mono"
                  />
                </label>
              )}
              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                <Button type="submit" size="sm" className="h-8 text-xs" disabled={saveVisionDisabled}>
                  保存识图模型
                </Button>
                {config.image_vision_model && (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-8 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
                    disabled={saving}
                    onClick={() => {
                      void update('image_vision_model', '');
                    }}
                  >
                    清除
                  </Button>
                )}
              </div>
            </form>
          </details>

          <details className={sectionCardClass}>
            <summary className={sectionSummaryClass}>
              <span className="flex items-center gap-1.5">
                <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span>语音识别</span>
              </span>
              <span className="max-w-[55%] truncate text-xs font-normal text-muted-foreground">
                {config.speech_backend === 'none'
                  ? '已关闭'
                  : config.speech_backend && config.speech_backend !== 'xasr_local'
                  ? config.speech_backend
                  : '本地语音'}
              </span>
            </summary>
            <div className={sectionBodyClass}>
              <SpeechSettings sid={sid} watch={JSON.stringify(config)} saving={saving} update={update} />
            </div>
          </details>

          <details className={sectionCardClass}>
            <summary className={sectionSummaryClass}>
              <span className="flex items-center gap-1.5">
                <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span>地图底图密钥</span>
              </span>
              <span className="text-xs font-normal text-muted-foreground">
                {config.api_keys_configured?.amap || config.api_keys_configured?.tianditu ? '已配置' : '未配置'}
              </span>
            </summary>
            <div className={`${sectionBodyClass} text-xs`}>
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="grid min-w-0 gap-1.5 font-medium text-foreground">
                  <span>高德 Web JS Key{config.api_keys_configured?.amap ? '（已配置）' : ''}</span>
                  <Input
                    type="password"
                    autoComplete="new-password"
                    placeholder="已配置时留空保持不变"
                    value={amapKeyInput}
                    onChange={(e) => { setAmapKeyInput(e.target.value); setMapKeyNotice(null); }}
                    className="h-9 text-xs font-mono"
                  />
                </label>
                <label className="grid min-w-0 gap-1.5 font-medium text-foreground">
                  <span>高德安全密钥{config.api_keys_configured?.amap_security ? '（已配置）' : ''}</span>
                  <Input
                    type="password"
                    autoComplete="new-password"
                    placeholder="已配置时留空保持不变"
                    value={amapSecInput}
                    onChange={(e) => { setAmapSecInput(e.target.value); setMapKeyNotice(null); }}
                    className="h-9 text-xs font-mono"
                  />
                </label>
              </div>
              <label className="grid gap-1.5 font-medium text-foreground">
                <span>天地图 Key (tk){config.api_keys_configured?.tianditu ? '（已配置）' : ''}</span>
                <Input
                  type="password"
                  autoComplete="new-password"
                  placeholder="已配置时留空保持不变"
                  value={tiandituKeyInput}
                  onChange={(e) => { setTiandituKeyInput(e.target.value); setMapKeyNotice(null); }}
                  className="h-9 text-xs font-mono"
                />
              </label>
              {mapKeyNotice && <p className="text-agri font-medium">{mapKeyNotice}</p>}
              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                <Button
                  type="button"
                  size="sm"
                  className="h-8 text-xs"
                  disabled={saving || (!amapKeyInput.trim() && !amapSecInput.trim() && !tiandituKeyInput.trim())}
                  onClick={async () => {
                    setMapKeyNotice(null);
                    const patch: Record<string, JsonValue> = {};
                    if (amapKeyInput.trim()) patch.amap_key = amapKeyInput.trim();
                    if (amapSecInput.trim()) patch.amap_security_key = amapSecInput.trim();
                    if (tiandituKeyInput.trim()) patch.tianditu_key = tiandituKeyInput.trim();
                    if (Object.keys(patch).length === 0) return;
                    const ok = await updatePatch(patch);
                    if (ok) {
                      setAmapKeyInput('');
                      setAmapSecInput('');
                      setTiandituKeyInput('');
                      setMapKeyNotice('地图密钥已保存，底图将自动生效。');
                    }
                  }}
                >
                  保存地图密钥
                </Button>
                {(config.api_keys_configured?.amap || config.api_keys_configured?.amap_security) && (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-8 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
                    disabled={saving}
                    onClick={async () => {
                      setMapKeyNotice(null);
                      const ok = await updatePatch({ amap_key: '', amap_security_key: '' });
                      if (ok) {
                        setMapKeyNotice('已清除高德密钥。');
                      }
                    }}
                  >
                    清除高德密钥
                  </Button>
                )}
                {config.api_keys_configured?.tianditu && (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-8 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
                    disabled={saving}
                    onClick={async () => {
                      setMapKeyNotice(null);
                      const ok = await updatePatch({ tianditu_key: '' });
                      if (ok) {
                        setMapKeyNotice('已清除天地图密钥。');
                      }
                    }}
                  >
                    清除天地图密钥
                  </Button>
                )}
              </div>
            </div>
          </details>
          </div>
        </div>
        )}

        {/* Advanced Tab */}
        {activeTab === 'advanced' && (
        <div className="space-y-4">
          <details open className={sectionCardClass}>
            <summary className={sectionSummaryClass}>
              <span className="flex items-center gap-1.5">
                <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span>对话与限制</span>
              </span>
              <span className="text-xs font-normal text-muted-foreground">
                Token {config.max_tokens ?? 4096} · 请求 {config.max_model_requests_per_run ?? 50}
              </span>
            </summary>
            <div className={sectionBodyClass}>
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
                className="flex items-end gap-2 border-t border-border/60 pt-3"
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
              <div className="border-t border-border/60 pt-3">
                <ModelLimitsSettings sid={sid} config={config} />
              </div>
            </div>
          </details>

          <div className="rounded-xl border border-border/80 bg-background/55 p-4 space-y-4">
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

          <div className="rounded-xl border border-border/80 bg-background/55 p-4 space-y-3">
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

        {activeTab === 'mcp' && <McpSettingsPanel />}
        {activeTab === 'plugins' && <PluginSettingsPanel />}
        {activeTab === 'memory' && <MemorySettingsPanel sid={sid} />}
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
  const { settingsOpen, setSettingsOpen, settingsTab } = useWorkbenchStore();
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
      {/* Focus the dialog itself so the Enter that ran /plugin or /memory cannot click the first tab. */}
      <DialogContent className="max-h-[85vh] sm:max-w-4xl p-0 gap-0 overflow-hidden flex flex-col rounded-2xl bg-card" onOpenAutoFocus={focusDialogContainer}>
        <DialogHeader className="border-b border-border/80 px-5 py-3.5">
          <div className="flex items-center justify-between">
            <div>
              <DialogTitle className="font-serif text-lg font-bold tracking-tight flex items-center gap-2">
                <Settings className="size-4 text-seal" />
                系统设置
              </DialogTitle>
              <DialogDescription className="text-xs text-muted-foreground mt-0.5">
                {SETTINGS_SCOPE_NOTE[settingsTab]}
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
