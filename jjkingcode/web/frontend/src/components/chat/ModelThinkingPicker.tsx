import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronRight, Search, Settings2, Sparkles } from 'lucide-react';
import { useActiveChat } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';

export type ReasoningEffort = 'off' | 'low' | 'medium' | 'high';

const EFFORT_OPTIONS: Array<{
  value: ReasoningEffort;
  label: string;
  badge: string;
  desc: string;
}> = [
  { value: 'off', label: '关闭', badge: 'Off', desc: '直接回答，不深度思考' },
  { value: 'low', label: '低', badge: '4K', desc: '简单思考，响应更快' },
  { value: 'medium', label: '中', badge: '10K', desc: '均衡思考（推荐）' },
  { value: 'high', label: '高', badge: '24K', desc: '深度复杂思考' },
];

const PROVIDER_TITLES: Record<string, string> = {
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  gemini: 'Google Gemini',
  deepseek: 'DeepSeek',
  qwen: 'Qwen 通义',
  kimi: 'Kimi',
  minimax: 'MiniMax',
  zhipu: '智谱 GLM',
  ollama: 'Ollama 本地',
  requesty: 'Requesty',
  runcrate: 'Runcrate',
  custom: '自定义模型',
};

function shortModelName(modelId: string | undefined): string {
  if (!modelId) return '选择模型';
  const idx = modelId.indexOf('/');
  return idx >= 0 ? modelId.slice(idx + 1) : modelId;
}

function resolveEffort(
  effort: string | undefined,
  thinking: boolean | undefined,
): ReasoningEffort {
  if (effort === 'off' || effort === 'low' || effort === 'medium' || effort === 'high') {
    return effort;
  }
  if (thinking === false) return 'off';
  return 'medium';
}

function effortBadge(level: ReasoningEffort): string {
  return EFFORT_OPTIONS.find((item) => item.value === level)?.label ?? '中';
}

export function ModelThinkingPicker() {
  const chat = useActiveChat();
  const sid = chat.activeSessionId;
  const config = useConfigStore((state) => (sid ? state.bySession[sid] : undefined));
  const models = useConfigStore((state) => state.models);
  const catalogues = useConfigStore((state) => state.catalogues);

  const [open, setOpen] = useState(false);
  const [view, setView] = useState<'root' | 'model' | 'effort'>('root');
  const [filterText, setFilterText] = useState('');
  const [updating, setUpdating] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    setView('root');
    setFilterText('');
    const store = useConfigStore.getState();
    void store.fetchModels().catch(() => {});
    if (sid) {
      void store.fetchConfig(sid).catch(() => {});
    }
  }, [open, sid]);

  useEffect(() => {
    if (!open) return;
    const onMouseDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const currentModel = config?.model ?? '';
  const currentEffort = resolveEffort(config?.reasoning_effort, config?.thinking);

  const providerGroups = useMemo(() => {
    const groups: Array<{ provider: string; label: string; models: string[] }> = [];
    const seenProviders = new Set<string>();

    for (const info of models) {
      const configured =
        (info.configured_in_app ?? info.has_api_key) ||
        config?.api_keys_configured?.[info.provider] === true;
      if (!configured) continue;

      const catKey = sid ? `${sid}:${info.provider}` : '';
      const catModels = (catKey && catalogues[catKey]?.models.map((m) => m.id)) || [];
      const list = Array.from(
        new Set([
          ...info.models.map((m) => (m.includes('/') ? m : `${info.provider}/${m}`)),
          ...catModels.map((m) =>
            m.startsWith(`${info.provider}/`) ? m : `${info.provider}/${m}`,
          ),
        ]),
      );
      if (list.length > 0) {
        seenProviders.add(info.provider);
        groups.push({
          provider: info.provider,
          label: PROVIDER_TITLES[info.provider] ?? info.provider,
          models: list,
        });
      }
    }

    // Also include configured gateway catalogues or custom active model when provider has key configured
    for (const gw of ['requesty', 'runcrate'] as const) {
      if (seenProviders.has(gw)) continue;
      if (config?.api_keys_configured?.[gw] !== true) continue;
      const catKey = sid ? `${sid}:${gw}` : '';
      const catModels = (catKey && catalogues[catKey]?.models.map((m) => m.id)) || [];
      if (catModels.length > 0) {
        seenProviders.add(gw);
        groups.push({
          provider: gw,
          label: PROVIDER_TITLES[gw] ?? gw,
          models: catModels.map((m) => (m.startsWith(`${gw}/`) ? m : `${gw}/${m}`)),
        });
      }
    }

    const currentProv = currentModel.includes('/') ? currentModel.split('/', 1)[0] : '';
    const currentProvConfigured = Boolean(
      currentProv &&
      (models.some(
        (m) =>
          m.provider === currentProv &&
          ((m.configured_in_app ?? m.has_api_key) || config?.api_keys_configured?.[currentProv] === true),
      ) ||
        config?.api_keys_configured?.[currentProv] === true),
    );
    if (
      currentModel &&
      currentProvConfigured &&
      !groups.some((g) => g.models.includes(currentModel))
    ) {
      const prov = currentProv || 'custom';
      groups.unshift({
        provider: prov,
        label: PROVIDER_TITLES[prov] ?? prov,
        models: [currentModel],
      });
    }

    return groups;
  }, [models, catalogues, config?.api_keys_configured, sid, currentModel]);

  const hasConfiguredModel = Boolean(
    currentModel &&
    providerGroups.some(
      (g) => g.models.includes(currentModel) || currentModel.startsWith(`${g.provider}/`),
    ),
  );
  const triggerModelLabel = hasConfiguredModel ? shortModelName(currentModel) : '未配置模型';

  const totalModels = providerGroups.reduce((sum, g) => sum + g.models.length, 0);
  const filteredGroups = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return providerGroups;
    return providerGroups
      .map((g) => ({
        ...g,
        models: g.models.filter(
          (m) => m.toLowerCase().includes(q) || g.label.toLowerCase().includes(q),
        ),
      }))
      .filter((g) => g.models.length > 0);
  }, [providerGroups, filterText]);

  const applySetting = async (key: 'model' | 'reasoning_effort', value: string) => {
    if (updating) return;
    setUpdating(true);
    try {
      const targetSid = sid ?? (await chat.ensureSession());
      await useConfigStore.getState().updateConfig(targetSid, key, value);
      setOpen(false);
    } finally {
      setUpdating(false);
    }
  };

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        aria-label="切换模型与思考强度"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="inline-flex h-7 @sm:h-8 max-w-[8rem] @sm:max-w-[16rem] min-w-0 items-center gap-1 @sm:gap-1.5 whitespace-nowrap rounded-lg px-1.5 @sm:px-2 text-xs @sm:text-[13px] text-foreground/85 transition-colors hover:bg-muted/60 hover:text-foreground cursor-pointer"
      >
        <span className="truncate font-medium">{triggerModelLabel}</span>
        <span className="shrink-0 font-normal text-muted-foreground">{effortBadge(currentEffort)}</span>
        <ChevronDown className={`size-3.5 shrink-0 text-muted-foreground transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="模型与思考强度"
          className="absolute right-0 bottom-full z-50 mb-2 w-72 rounded-xl border bg-popover p-1.5 text-popover-foreground shadow-lg"
        >
          {view === 'root' && (
            <div className="space-y-0.5 text-xs">
              <button
                type="button"
                className="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-accent hover:text-accent-foreground cursor-pointer"
                onClick={() => setView('model')}
              >
                <span className="font-medium">模型</span>
                <span className="flex min-w-0 items-center gap-1 text-muted-foreground">
                  <span className="truncate font-mono">{triggerModelLabel}</span>
                  <ChevronRight className="size-3.5 shrink-0" />
                </span>
              </button>
              <button
                type="button"
                className="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-accent hover:text-accent-foreground cursor-pointer"
                onClick={() => setView('effort')}
              >
                <span className="font-medium">思考强度</span>
                <span className="flex items-center gap-1 text-muted-foreground">
                  <span>{effortBadge(currentEffort)}</span>
                  <ChevronRight className="size-3.5 shrink-0" />
                </span>
              </button>
            </div>
          )}

          {view === 'model' && (
            <div className="space-y-1.5 text-xs">
              <div className="flex items-center justify-between border-b px-1.5 pb-1.5">
                <button
                  type="button"
                  className="text-muted-foreground hover:text-foreground cursor-pointer"
                  onClick={() => setView('root')}
                >
                  ← 返回
                </button>
                <span className="font-semibold">选择模型</span>
                <button
                  type="button"
                  title="模型与密钥设置"
                  className="text-muted-foreground hover:text-foreground cursor-pointer"
                  onClick={() => {
                    setOpen(false);
                    useWorkbenchStore.getState().setSettingsOpen(true);
                  }}
                >
                  <Settings2 className="size-3.5" />
                </button>
              </div>
              {totalModels > 8 && (
                <div className="relative px-1">
                  <Search className="pointer-events-none absolute top-2 left-3 size-3 text-muted-foreground" />
                  <input
                    type="text"
                    value={filterText}
                    onChange={(e) => setFilterText(e.target.value)}
                    placeholder="筛选模型…"
                    aria-label="筛选模型"
                    className="h-7 w-full rounded-md border bg-background pr-2 pl-7 text-xs outline-none focus:border-ring"
                  />
                </div>
              )}
              <div className="max-h-60 space-y-1.5 overflow-y-auto px-0.5">
                {filteredGroups.length === 0 ? (
                  <div className="px-2 py-3 text-center text-muted-foreground">
                    暂无可用模型，请先在设置中添加密钥。
                  </div>
                ) : (
                  filteredGroups.map((group) => (
                    <div key={group.provider} className="space-y-0.5">
                      <div className="px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                        {group.label}
                      </div>
                      {group.models.map((m) => {
                        const active = m === currentModel;
                        return (
                          <button
                            key={m}
                            type="button"
                            disabled={updating}
                            onClick={() => void applySetting('model', m)}
                            className={`flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left font-mono text-xs transition-colors cursor-pointer ${
                              active
                                ? 'bg-accent font-semibold text-accent-foreground'
                                : 'hover:bg-muted/60'
                            }`}
                          >
                            <span className="truncate">{shortModelName(m)}</span>
                            {active && <Check className="size-3.5 shrink-0 text-primary" />}
                          </button>
                        );
                      })}
                    </div>
                  ))
                )}
              </div>
              <button
                type="button"
                className="flex w-full items-center justify-center gap-1 rounded-lg border-t pt-1.5 pb-0.5 text-[11px] text-muted-foreground hover:text-foreground cursor-pointer"
                onClick={() => {
                  setOpen(false);
                  useWorkbenchStore.getState().setSettingsOpen(true);
                }}
              >
                <Sparkles className="size-3" />
                <span>管理模型与密钥…</span>
              </button>
            </div>
          )}

          {view === 'effort' && (
            <div className="space-y-1 text-xs">
              <div className="flex items-center justify-between border-b px-1.5 pb-1.5">
                <button
                  type="button"
                  className="text-muted-foreground hover:text-foreground cursor-pointer"
                  onClick={() => setView('root')}
                >
                  ← 返回
                </button>
                <span className="font-semibold">思考强度</span>
                <span className="w-8" />
              </div>
              <div className="space-y-0.5">
                {EFFORT_OPTIONS.map((opt) => {
                  const active = opt.value === currentEffort;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      disabled={updating}
                      onClick={() => void applySetting('reasoning_effort', opt.value)}
                      className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left transition-colors cursor-pointer ${
                        active
                          ? 'bg-accent text-accent-foreground'
                          : 'hover:bg-muted/60'
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 font-medium">
                          <span>{opt.label}</span>
                          <span className="rounded bg-muted px-1 py-0.2 font-mono text-[10px] text-muted-foreground">
                            {opt.badge}
                          </span>
                        </div>
                        <div className="text-[11px] text-muted-foreground">{opt.desc}</div>
                      </div>
                      {active && <Check className="size-3.5 shrink-0 text-primary" />}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
