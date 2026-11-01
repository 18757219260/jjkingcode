import { useState } from 'react';
import { RefreshCw, Sparkles } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { SkillItem } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { EmptyState, ErrorNotice, Loading } from '@/components/Feedback';

export function SkillsTab() {
  const chat = useActiveChat();
  const config = useConfigStore((state) => state.bySession[chat.activeSessionId ?? '']);
  const query = useOwnedQuery<{ skills: SkillItem[]; message: string }>(
    '/api/skills' + (chat.activeSessionId ? `?session_id=${encodeURIComponent(chat.activeSessionId)}` : ''),
    { watch: JSON.stringify([config?.tool_profile, config?.optional_features]) });
  const [search, setSearch] = useState('');
  const [error, setError] = useState<string | null>(null);
  const items = query.data?.skills.filter((skill) => `${skill.name} ${skill.description}`.toLowerCase().includes(search.toLowerCase())) ?? [];
  return <section className="space-y-4 p-4" aria-label="技能中心">
    <div className="flex items-center justify-between"><h2 className="font-semibold">技能中心</h2>
      <Button size="icon" variant="ghost" aria-label="刷新技能" onClick={query.refresh}><RefreshCw /></Button></div>
    <p className="text-xs leading-relaxed text-muted-foreground">原生发现全部已安装 Skill。只核对声明工具，不执行脚本检测；依赖与云连接仍由实际执行确认。</p>
    <Input type="search" aria-label="搜索技能" placeholder="搜索技能名称或用途" value={search} onChange={(event) => setSearch(event.target.value)} />
    <ErrorNotice message={query.error ?? error} onRetry={query.refresh} />
    {query.loading && !query.data && <Loading />}
    {!query.loading && !items.length && <EmptyState>没有匹配的已安装 Skill。不会扫描仓库根目录兜底。</EmptyState>}
    {items.map((skill) => <article key={skill.name} className="space-y-3 rounded-lg border bg-card p-4" data-skill-name={skill.name}>
      <div className="flex items-start justify-between gap-2"><h3 className="flex min-w-0 items-center gap-2 text-sm font-semibold"><Sparkles className="size-4 shrink-0 text-primary" /><span className="break-all">{skill.name}</span></h3>
        <Badge variant="secondary">{skill.source}</Badge></div>
      <p className="text-sm leading-relaxed text-muted-foreground">{skill.description}</p>
      <p className="text-xs text-muted-foreground">上下文：{skill.context} · 工具：{skill.tools.join('、') || '沿用父级工具范围'}</p>
      {!skill.available && <p className="text-xs text-destructive">{skill.user_invocable ? `缺少工具：${skill.unavailable_tools.join('、')}` : '此技能不允许用户直接指定'}</p>}
      <Button size="sm" variant={chat.activeSkill === skill.name ? 'secondary' : 'outline'} aria-pressed={chat.activeSkill === skill.name}
        disabled={!skill.available || chat.busy || chat.submitting} onClick={async () => {
          setError(null);
          const identity = useChatStore.getState().identityVersion;
          try {
            const sid = await chat.ensureSession();
            if (identity !== useChatStore.getState().identityVersion || useChatStore.getState().activeSessionId !== sid) return;
            useChatStore.getState().setActiveSkill(chat.activeSkill === skill.name ? null : skill.name);
            useWorkbenchStore.getState().setMobileView('chat');
            requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
          } catch (cause) { setError(cause instanceof Error ? cause.message : '无法选择技能。'); }
        }}>{chat.activeSkill === skill.name ? '本次已选定（点击恢复自动）' : '本次使用'}</Button>
    </article>)}
  </section>;
}
