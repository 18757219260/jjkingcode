import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { Check, CornerDownLeft, Cpu, Eye, Sparkles, Terminal } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { useConfigStore } from '@/store/useConfigStore';
import type { SkillItem } from '@/types/workbench';
import { shortModelName, useConfiguredModelGroups, type ProviderModelGroup } from './configuredModels';

export interface SlashCommandMeta {
  name: string;
  description: string;
  subcommands: string[];
  subcommand_details?: { name: string; description: string }[];
  argument_hint?: string;
  takes_args?: boolean;
  alias_of?: string | null;
  ui_action?: string | null;
  category?: string;
  category_order?: number;
}

export interface SlashItem {
  id: string;
  kind: 'command' | 'skill' | 'subcommand' | 'option' | 'view';
  label: string;
  name: string;
  hint?: string;
  description: string;
  /** Text placed in the input by Tab (and by Enter when there is no submitText). */
  insertText: string;
  /** When set, Enter/click runs this command immediately. */
  submitText?: string;
  keepOpen?: boolean;
  group: string;
  active?: boolean;
}

export interface SlashContext {
  modelGroups: ProviderModelGroup[];
  currentModel: string;
  permissionMode?: string;
}

interface CatalogEntry {
  commands: SlashCommandMeta[];
  skills: SkillItem[];
}

// Commands whose argument list comes from live session data rather than the catalog.
const DYNAMIC_OPTION_COMMANDS = new Set(['model']);
// Fallback for older catalogs without takes_args.
const LEGACY_ARG_COMMANDS = new Set(['model', 'config', 'permissions', 'memory', 'mcp', 'plugin', 'tasks', 'task', 'compact', 'plan', 'btw', 'goal', 'export']);
// Running the bare command opens its Web UI panel or shows current state; offered as the first option.
const VIEW_LABELS: Record<string, string> = {
  plan: '进入规划模式并打开「执行计划」面板',
  goal: '打开长任务目标设置弹窗',
  export: '直接下载当前会话 Markdown',
  model: '查看当前模型与可选列表',
  permissions: '查看当前权限模式与授权',
  thinking: '在开启与关闭之间切换',
  memory: '打开「记忆管理」面板',
  mcp: '打开「MCP 服务」管理面板',
  plugin: '打开「插件管理」面板',
  tasks: '打开「任务清单」面板',
  task: '打开「任务清单」面板',
};
// Destructive subcommands are only completed; the user must press Enter again.
const CONFIRM_SUBCOMMANDS = new Set(['tasks clear', 'task clear', 'plugin disable-all']);

const EMPTY_CONTEXT: SlashContext = { modelGroups: [], currentModel: '' };
const catalogCache = new Map<string, CatalogEntry>();

export function clearSlashCommandCache() {
  catalogCache.clear();
}

function topLevelItems(query: string, catalog: CatalogEntry): SlashItem[] {
  const scoreMatch = (name: string, desc: string) => {
    if (!query) return 0;
    const lower = name.toLowerCase();
    if (lower.startsWith(query)) return 0;
    if (lower.includes(query)) return 1;
    if (desc.toLowerCase().includes(query)) return 2;
    return -1;
  };
  const visible = catalog.commands.filter((cmd) => {
    if (!cmd.alias_of) return true;
    // Aliases only appear when typed and their target is not already listed.
    return Boolean(query) && cmd.name.startsWith(query) && !cmd.alias_of.startsWith(query);
  });

  const cmds = visible
    .map((cmd) => ({ cmd, rank: scoreMatch(cmd.name, cmd.description) }))
    .filter((entry) => entry.rank >= 0)
    // Browsing (no query) groups by category; searching keeps one list ranked by match quality.
    .sort((a, b) => (query ? 0 : (a.cmd.category_order ?? 99) - (b.cmd.category_order ?? 99))
      || a.rank - b.rank || a.cmd.name.localeCompare(b.cmd.name))
    .map(({ cmd }): SlashItem => {
      const hasOptions = cmd.subcommands.length > 0 || DYNAMIC_OPTION_COMMANDS.has(cmd.name);
      const needsFreeArgOnly = cmd.name === 'btw';
      const takesArgs = cmd.takes_args ?? (hasOptions || LEGACY_ARG_COMMANDS.has(cmd.name));
      const hint = cmd.argument_hint || (cmd.subcommands.length > 0 ? cmd.subcommands.slice(0, 3).join(' | ') : undefined);
      return {
        id: `cmd:${cmd.name}`,
        kind: 'command',
        label: `/${cmd.name}`,
        name: cmd.name,
        hint: hint || undefined,
        description: cmd.alias_of ? `${cmd.description}（/${cmd.alias_of} 的别名）` : cmd.description,
        insertText: takesArgs ? `/${cmd.name} ` : `/${cmd.name}`,
        submitText: hasOptions || needsFreeArgOnly ? undefined : `/${cmd.name}`,
        keepOpen: hasOptions,
        group: (!query && cmd.category) || '命令',
      };
    });

  const skills = catalog.skills
    .filter((skill) => skill.available !== false)
    .map((skill) => ({ skill, rank: scoreMatch(skill.name, skill.description) }))
    .filter((entry) => entry.rank >= 0)
    .sort((a, b) => a.rank - b.rank || a.skill.name.localeCompare(b.skill.name))
    .map(({ skill }): SlashItem => ({
      id: `skill:${skill.name}`,
      kind: 'skill',
      label: `/${skill.name}`,
      name: skill.name,
      hint: skill.argument_hint || '任务描述',
      description: skill.description,
      insertText: `/${skill.name} `,
      group: '技能',
    }));

  return [...cmds, ...skills].slice(0, 40);
}

function viewItem(name: string): SlashItem[] {
  const description = VIEW_LABELS[name];
  if (!description) return [];
  return [{
    id: `view:${name}`, kind: 'view', label: `/${name}`, name, description,
    insertText: `/${name}`, submitText: `/${name}`, group: '查看',
  }];
}

function modelItems(query: string, context: SlashContext): SlashItem[] {
  const items: SlashItem[] = query ? [] : viewItem('model');
  for (const group of context.modelGroups) {
    const matchesGroup = group.label.toLowerCase().includes(query) || group.provider.includes(query);
    for (const model of group.models) {
      if (query && !matchesGroup && !model.toLowerCase().includes(query)) continue;
      const active = model === context.currentModel;
      items.push({
        id: `model:${model}`,
        kind: 'option',
        label: shortModelName(model),
        name: model,
        description: active ? '当前模型' : '',
        insertText: `/model ${model}`,
        submitText: active ? undefined : `/model ${model}`,
        group: group.label,
        active,
      });
    }
  }
  return items.slice(0, 80);
}

export function buildSlashItems(draft: string, catalog: CatalogEntry | null, context: SlashContext = EMPTY_CONTEXT): SlashItem[] {
  if (!catalog || !draft.startsWith('/')) return [];

  // Top-level: `/query` with no spaces or newlines yet
  const topMatch = /^\/([^\s]*)$/.exec(draft);
  if (topMatch) return topLevelItems(topMatch[1].toLowerCase(), catalog);

  // Argument completion: `/cmd prefix`
  const subMatch = /^\/([a-z0-9_-]+)[ \t]+([^\s]*)$/i.exec(draft);
  if (!subMatch) return [];
  const cmdName = subMatch[1].toLowerCase();
  const subQuery = subMatch[2].toLowerCase();
  const cmd = catalog.commands.find((c) => c.name.toLowerCase() === cmdName);
  if (!cmd) return [];
  if (cmdName === 'model') return modelItems(subQuery, context);
  if (cmd.subcommands.length === 0) return [];

  const details = new Map((cmd.subcommand_details ?? []).map((item) => [item.name, item.description]));
  const subs = cmd.subcommands
    .filter((sub) => !subQuery || sub.toLowerCase().includes(subQuery))
    .sort((a, b) => Number(!a.toLowerCase().startsWith(subQuery)) - Number(!b.toLowerCase().startsWith(subQuery)))
    .map((sub): SlashItem => {
      const description = details.get(sub) || cmd.description;
      const needsArgs = description.includes('<');
      const confirm = CONFIRM_SUBCOMMANDS.has(`${cmd.name} ${sub}`);
      const active = cmd.name === 'permissions' && sub === context.permissionMode;
      return {
        id: `sub:${cmd.name}:${sub}`,
        kind: 'subcommand',
        label: `/${cmd.name} ${sub}`,
        name: sub,
        description: active ? `${description}（当前）` : description,
        insertText: needsArgs ? `/${cmd.name} ${sub} ` : `/${cmd.name} ${sub}`,
        submitText: needsArgs || confirm || active ? undefined : `/${cmd.name} ${sub}`,
        group: '子命令',
        active,
      };
    });
  return [...(subQuery ? [] : viewItem(cmd.name)), ...subs];
}

export function useSlashCommandCatalog(draft: string, sessionId: string | null) {
  const config = useConfigStore((state) => state.bySession[sessionId ?? '']);
  const modelsLoaded = useConfigStore((state) => state.models.length > 0);
  const { groups: modelGroups, currentModel } = useConfiguredModelGroups(sessionId);
  const cacheKey = `${sessionId ?? ''}`;
  const wantsMenu = draft.startsWith('/');
  const wantsModels = /^\/model(\s|$)/i.test(draft);
  const [catalog, setCatalog] = useState<CatalogEntry | null>(() => catalogCache.get(cacheKey) ?? null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!wantsModels) return;
    const store = useConfigStore.getState();
    if (!modelsLoaded) void store.fetchModels().catch(() => {});
    if (sessionId && !store.bySession[sessionId]) void store.fetchConfig(sessionId).catch(() => {});
  }, [wantsModels, modelsLoaded, sessionId]);

  useEffect(() => {
    const cached = catalogCache.get(cacheKey) ?? null;
    setCatalog(cached);
    if (!wantsMenu || cached) return;

    let cancelled = false;
    setLoading(true);
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '';
    Promise.all([
      apiRequest<{ commands: SlashCommandMeta[] }>(`/api/platform/commands${qs}`).catch(() => ({ commands: [] })),
      apiRequest<{ skills: SkillItem[] }>(`/api/skills${qs}`).catch(() => ({ skills: [] })),
    ])
      .then(([cmdRes, skillRes]) => {
        if (cancelled) return;
        const next: CatalogEntry = {
          commands: Array.isArray(cmdRes.commands) ? cmdRes.commands : [],
          skills: Array.isArray(skillRes.skills) ? skillRes.skills : [],
        };
        catalogCache.set(cacheKey, next);
        setCatalog(next);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [wantsMenu, cacheKey, sessionId]);

  const permissionMode = config?.permission_mode;
  const items = useMemo(
    () => buildSlashItems(draft, catalog, { modelGroups, currentModel, permissionMode }),
    [draft, catalog, modelGroups, currentModel, permissionMode],
  );
  return { items, loading };
}

interface SlashCommandMenuProps {
  open: boolean;
  loading: boolean;
  items: SlashItem[];
  activeIndex: number;
  onHoverIndex: (index: number) => void;
  onSelect: (item: SlashItem) => void;
}

function ItemIcon({ item }: { item: SlashItem }) {
  if (item.kind === 'skill') return <Sparkles className="size-3.5 shrink-0 text-seal" />;
  if (item.kind === 'option') return <Cpu className="size-3.5 shrink-0 text-muted-foreground" />;
  if (item.kind === 'view') return <Eye className="size-3.5 shrink-0 text-muted-foreground" />;
  return <Terminal className="size-3.5 shrink-0 text-muted-foreground" />;
}

export function SlashCommandMenu({
  open,
  loading,
  items,
  activeIndex,
  onHoverIndex,
  onSelect,
}: SlashCommandMenuProps) {
  const activeRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    activeRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [activeIndex, open]);

  if (!open) return null;
  if (!loading && items.length === 0) return null;

  return (
    <div
      className="absolute right-0 bottom-full left-0 z-50 mb-2 overflow-hidden rounded-xl border bg-popover text-popover-foreground shadow-lg"
    >
      <div
        id="slash-command-menu"
        role="listbox"
        aria-label="命令与技能补全"
        className="max-h-80 overflow-y-auto p-1.5"
      >
        {loading && items.length === 0 ? (
          <div className="px-3 py-2 text-xs text-muted-foreground">加载中…</div>
        ) : (
          items.map((item, idx) => {
            const isActive = idx === activeIndex;
            const header = idx === 0 || items[idx - 1].group !== item.group;
            return (
              <Fragment key={item.id}>
                {header && (
                  <div className={`px-2.5 pb-1 text-[11px] font-medium tracking-wide text-muted-foreground ${idx === 0 ? 'pt-0.5' : 'pt-2'}`}>
                    {item.group}
                  </div>
                )}
                <button
                  ref={isActive ? activeRef : undefined}
                  type="button"
                  role="option"
                  aria-selected={isActive}
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseEnter={() => onHoverIndex(idx)}
                  onClick={() => onSelect(item)}
                  className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                    isActive ? 'bg-accent text-accent-foreground' : 'text-foreground hover:bg-muted/60'
                  }`}
                >
                  <ItemIcon item={item} />
                  <span className={`shrink-0 font-mono ${item.active ? 'font-bold' : 'font-semibold'}`}>{item.label}</span>
                  {item.hint && (
                    <span className="max-w-[38%] shrink-0 truncate rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground" title={item.hint}>
                      {item.hint}
                    </span>
                  )}
                  <span className="min-w-0 flex-1 truncate text-muted-foreground">{item.description}</span>
                  {item.active && <Check className="size-3.5 shrink-0 text-primary" aria-label="当前" />}
                  {isActive && (
                    <span className="inline-flex shrink-0 items-center gap-0.5 text-[10px] text-muted-foreground">
                      <CornerDownLeft className="size-3" />
                      {item.submitText ? '执行' : '补全'}
                    </span>
                  )}
                </button>
              </Fragment>
            );
          })
        )}
      </div>
      <div className="flex items-center gap-3 border-t bg-muted/30 px-3 py-1 text-[10px] text-muted-foreground">
        <span>↑↓ 选择</span>
        <span>↵ 执行/进入</span>
        <span>Tab 补全</span>
        <span>Esc 关闭</span>
      </div>
    </div>
  );
}
