import { useEffect, useMemo, useRef, useState } from 'react';
import { Sparkles, Terminal } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { useConfigStore } from '@/store/useConfigStore';
import type { SkillItem } from '@/types/workbench';

export interface SlashCommandMeta {
  name: string;
  description: string;
  subcommands: string[];
}

export interface SlashItem {
  id: string;
  kind: 'command' | 'skill' | 'subcommand';
  label: string;
  name: string;
  hint?: string;
  description: string;
  insertText: string;
  keepOpen?: boolean;
}

interface CatalogEntry {
  commands: SlashCommandMeta[];
  skills: SkillItem[];
}

const ARG_COMMANDS = new Set([
  'model',
  'config',
  'permissions',
  'memory',
  'mcp',
  'plugin',
  'tasks',
  'task',
]);

const catalogCache = new Map<string, CatalogEntry>();

export function clearSlashCommandCache() {
  catalogCache.clear();
}

export function buildSlashItems(draft: string, catalog: CatalogEntry | null): SlashItem[] {
  if (!catalog || !draft.startsWith('/')) return [];

  // Top-level: `/query` with no spaces or newlines yet
  const topMatch = /^\/([^\s]*)$/.exec(draft);
  if (topMatch) {
    const query = topMatch[1].toLowerCase();
    const scoreMatch = (name: string, desc: string) => {
      if (!query) return 0;
      const lower = name.toLowerCase();
      if (lower.startsWith(query)) return 0;
      if (lower.includes(query)) return 1;
      if (desc.toLowerCase().includes(query)) return 2;
      return -1;
    };

    const cmds = catalog.commands
      .map((cmd) => ({ cmd, rank: scoreMatch(cmd.name, cmd.description) }))
      .filter((entry) => entry.rank >= 0)
      .sort((a, b) => a.rank - b.rank || a.cmd.name.localeCompare(b.cmd.name))
      .map(({ cmd }): SlashItem => {
        const takesArgs = cmd.subcommands.length > 0 || ARG_COMMANDS.has(cmd.name);
        return {
          id: `cmd:${cmd.name}`,
          kind: 'command',
          label: `/${cmd.name}`,
          name: cmd.name,
          hint: cmd.subcommands.length > 0 ? cmd.subcommands.slice(0, 3).join(' | ') : undefined,
          description: cmd.description,
          insertText: takesArgs ? `/${cmd.name} ` : `/${cmd.name}`,
          keepOpen: cmd.subcommands.length > 0,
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
        hint: skill.argument_hint || undefined,
        description: skill.description,
        insertText: `/${skill.name} `,
        keepOpen: false,
      }));

    return [...cmds, ...skills].slice(0, 30);
  }

  // Subcommand completion: `/cmd subprefix`
  const subMatch = /^\/([a-z0-9_-]+)[ \t]+([^\s]*)$/i.exec(draft);
  if (subMatch) {
    const cmdName = subMatch[1].toLowerCase();
    const subQuery = subMatch[2].toLowerCase();
    const cmd = catalog.commands.find((c) => c.name.toLowerCase() === cmdName);
    if (!cmd || cmd.subcommands.length === 0) return [];
    return cmd.subcommands
      .filter((sub) => !subQuery || sub.toLowerCase().includes(subQuery))
      .map((sub): SlashItem => ({
        id: `sub:${cmd.name}:${sub}`,
        kind: 'subcommand',
        label: `/${cmd.name} ${sub}`,
        name: sub,
        description: cmd.description,
        insertText: `/${cmd.name} ${sub} `,
        keepOpen: false,
      }));
  }

  return [];
}

export function useSlashCommandCatalog(draft: string, sessionId: string | null) {
  const config = useConfigStore((state) => state.bySession[sessionId ?? '']);
  const featuresKey = JSON.stringify(config?.optional_features ?? null);
  const cacheKey = `${sessionId ?? ''}|${featuresKey}`;
  const wantsMenu = draft.startsWith('/');
  const [catalog, setCatalog] = useState<CatalogEntry | null>(() => catalogCache.get(cacheKey) ?? null);
  const [loading, setLoading] = useState(false);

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

  const items = useMemo(() => buildSlashItems(draft, catalog), [draft, catalog]);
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

  const commands = items.filter((item) => item.kind === 'command');
  const skills = items.filter((item) => item.kind === 'skill');
  const subcommands = items.filter((item) => item.kind === 'subcommand');

  const renderGroup = (title: string, groupItems: SlashItem[], startIdx: number) => {
    if (groupItems.length === 0) return null;
    return (
      <div className="py-0.5">
        <div className="px-2.5 py-1 text-[11px] font-medium tracking-wide text-muted-foreground">
          {title}
        </div>
        {groupItems.map((item, offset) => {
          const idx = startIdx + offset;
          const isActive = idx === activeIndex;
          return (
            <button
              key={item.id}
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
              {item.kind === 'skill' ? (
                <Sparkles className="size-3.5 shrink-0 text-seal" />
              ) : (
                <Terminal className="size-3.5 shrink-0 text-muted-foreground" />
              )}
              <span className="shrink-0 font-mono font-semibold">{item.label}</span>
              {item.hint && (
                <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                  {item.hint}
                </span>
              )}
              <span className="min-w-0 flex-1 truncate text-muted-foreground">{item.description}</span>
            </button>
          );
        })}
      </div>
    );
  };

  return (
    <div
      id="slash-command-menu"
      role="listbox"
      aria-label="命令与技能补全"
      className="absolute right-0 bottom-full left-0 z-50 mb-2 max-h-72 overflow-y-auto rounded-xl border bg-popover p-1.5 text-popover-foreground shadow-lg"
    >
      {loading && items.length === 0 ? (
        <div className="px-3 py-2 text-xs text-muted-foreground">加载中…</div>
      ) : (
        <>
          {renderGroup('子命令', subcommands, 0)}
          {renderGroup('命令', commands, subcommands.length)}
          {renderGroup('技能', skills, subcommands.length + commands.length)}
        </>
      )}
    </div>
  );
}
