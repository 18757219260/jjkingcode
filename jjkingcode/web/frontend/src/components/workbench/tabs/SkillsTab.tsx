import { useState } from 'react';
import { RefreshCw, Search, Sparkles } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { SkillItem } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { EmptyState, ErrorNotice, Loading } from '@/components/Feedback';

export function SkillsTab() {
  const chat = useActiveChat();
  const config = useConfigStore((state) => state.bySession[chat.activeSessionId ?? '']);
  const query = useOwnedQuery<{ skills: SkillItem[]; message: string }>(
    '/api/skills' + (chat.activeSessionId ? `?session_id=${encodeURIComponent(chat.activeSessionId)}` : ''),
    { watch: JSON.stringify([config?.optional_features]) });
  const [search, setSearch] = useState('');
  const [error, setError] = useState<string | null>(null);
  const items = query.data?.skills.filter((skill) => `${skill.name} ${skill.description}`.toLowerCase().includes(search.toLowerCase())) ?? [];
  return <section className="space-y-4 p-4" aria-label="技能中心">
    <div className="flex items-center justify-between gap-2">
      <div className="flex items-baseline gap-2">
        <h2 className="font-serif text-lg font-bold tracking-tight text-foreground">技能</h2>
        {query.data && <span className="text-xs tabular-nums text-muted-foreground">{items.length} 项</span>}
      </div>
      <Button size="icon" variant="ghost" className="h-8 w-8 text-muted-foreground hover:text-foreground" aria-label="刷新技能" onClick={query.refresh}><RefreshCw className="size-4" /></Button>
    </div>
    <div className="relative">
      <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
      <Input type="search" aria-label="搜索技能" placeholder="搜索技能名称或用途" className="h-9 bg-background/70 pl-8 text-sm shadow-none" value={search} onChange={(event) => setSearch(event.target.value)} />
    </div>
    <ErrorNotice message={query.error ?? error} onRetry={query.refresh} />
    {query.loading && !query.data && <Loading />}
    {!query.loading && !items.length && <EmptyState>未找到匹配技能。</EmptyState>}
    {items.length > 0 && (
      <div className="divide-y divide-border/75 border-y border-border/75">
        {items.map((skill) => {
          const active = chat.activeSkill === skill.name;
          return (
            <article key={skill.name} className="space-y-2.5 py-3.5 transition-colors duration-150 hover:bg-background/50 px-1 -mx-1 rounded-md" data-skill-name={skill.name}>
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 space-y-0.5">
                  <h3 className="flex min-w-0 items-center gap-2 text-base font-semibold text-foreground">
                    <Sparkles className="size-4 shrink-0 text-seal" />
                    <span className="break-all font-mono text-sm font-semibold">{skill.name}</span>
                  </h3>
                  <p className="text-xs text-muted-foreground">{skill.source}</p>
                </div>
                <Button
                  size="sm"
                  variant={active ? 'default' : 'outline'}
                  className={`h-8 shrink-0 px-3 text-xs ${active ? 'ink-primary-btn' : ''}`}
                  aria-pressed={active}
                  disabled={!skill.available || chat.busy || chat.submitting}
                  onClick={async () => {
                    setError(null);
                    const identity = useChatStore.getState().identityVersion;
                    try {
                      const sid = await chat.ensureSession();
                      if (identity !== useChatStore.getState().identityVersion || useChatStore.getState().activeSessionId !== sid) return;
                      useChatStore.getState().setActiveSkill(active ? null : skill.name);
                      useWorkbenchStore.getState().setMobileView('chat');
                      requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
                    } catch (cause) { setError(cause instanceof Error ? cause.message : '无法选择技能。'); }
                  }}
                >
                  {active ? '已选（点击取消）' : '使用此技能'}
                </Button>
              </div>
              <p className="text-sm leading-relaxed text-muted-foreground">{skill.description}</p>
              {!skill.available && <p className="text-xs text-destructive">{skill.user_invocable ? `缺少工具：${skill.unavailable_tools.join('、')}` : '此技能无法直接使用'}</p>}
            </article>
          );
        })}
      </div>
    )}
  </section>;
}
