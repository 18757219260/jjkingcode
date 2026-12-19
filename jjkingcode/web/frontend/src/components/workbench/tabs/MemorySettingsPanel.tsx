import { useEffect, useMemo, useState } from 'react';
import { Loader2, Pencil, Plus, Search, Sparkles, Trash2 } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice, Loading } from '@/components/Feedback';

interface MemoryItem {
  name: string;
  scope: 'user' | 'project';
  content: string;
  created: string;
  last_verified: string;
  stale: boolean;
}

export function MemorySettingsPanel({ sid }: { sid: string }) {
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [editing, setEditing] = useState(false);
  const [originalName, setOriginalName] = useState<string | null>(null);
  const [originalScope, setOriginalScope] = useState<'user' | 'project' | null>(null);
  const [name, setName] = useState('');
  const [scope, setScope] = useState<'user' | 'project'>('user');
  const [content, setContent] = useState('');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const qs = sid ? `?session_id=${encodeURIComponent(sid)}` : '';
      const res = await apiRequest<{ memories: MemoryItem[] }>(`/api/platform/memories${qs}`);
      setItems(res.memories ?? []);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法加载记忆列表。');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [sid]);

  const filteredItems = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (item) => item.name.toLowerCase().includes(q) || item.content.toLowerCase().includes(q),
    );
  }, [items, query]);

  const closeForm = () => {
    setEditing(false);
    setOriginalName(null);
    setOriginalScope(null);
  };

  const startNew = () => {
    setOriginalName(null);
    setOriginalScope(null);
    setName('');
    setScope('user');
    setContent('');
    setError(null);
    setEditing(true);
  };

  const startEdit = (item: MemoryItem) => {
    setOriginalName(item.name);
    setOriginalScope(item.scope);
    setName(item.name);
    setScope(item.scope);
    setContent(item.content);
    setError(null);
    setEditing(true);
  };

  const handleSave = async (event: React.FormEvent) => {
    event.preventDefault();
    const trimmedName = name.trim();
    const trimmedContent = content.trim();
    if (!trimmedName || !trimmedContent) return;
    if (/[\\/]/.test(trimmedName)) {
      setError('标题不能包含斜杠（/ 或 \\）。');
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest('/api/platform/memories', {
        method: 'POST',
        body: JSON.stringify({
          name: trimmedName,
          scope,
          content: trimmedContent,
          session_id: sid || null,
          ...(originalName ? { original_name: originalName, original_scope: originalScope } : {}),
        }),
      });
      closeForm();
      setNotice(`已保存「${trimmedName}」`);
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (item: MemoryItem) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const params = new URLSearchParams({ scope: item.scope });
      if (sid) params.set('session_id', sid);
      await apiRequest(`/api/platform/memories/${encodeURIComponent(item.name)}?${params.toString()}`, {
        method: 'DELETE',
      });
      if (originalName === item.name && originalScope === item.scope) {
        closeForm();
      }
      setNotice(`已删除「${item.name}」`);
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '删除失败。');
    } finally {
      setBusy(false);
    }
  };

  const handleConsolidate = async () => {
    if (!sid) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{ saved: string[] }>('/api/platform/memories/consolidate', {
        method: 'POST',
        body: JSON.stringify({ session_id: sid }),
      });
      setNotice(res.saved?.length ? `已整理 ${res.saved.length} 条记忆：${res.saved.join('、')}` : '当前对话暂无新增可沉淀记忆。');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '整理记忆失败。');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/80 pb-3.5">
        <h3 className="font-serif text-lg font-bold tracking-tight text-foreground">记忆</h3>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy || !sid}
            className="h-8 gap-1.5 text-xs shadow-none cursor-pointer"
            onClick={() => void handleConsolidate()}
          >
            {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
            从对话整理
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={busy}
            className="h-8 gap-1 text-xs cursor-pointer"
            onClick={startNew}
          >
            <Plus className="size-3.5" />
            新建
          </Button>
        </div>
      </div>

      <ErrorNotice message={error} />
      {notice && <p className="text-xs font-medium text-agri">{notice}</p>}

      {editing && (
        <form onSubmit={(e) => void handleSave(e)} className="space-y-3 rounded-xl bg-muted/35 p-4">
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={120}
            aria-label="记忆标题"
            placeholder="标题，例如：梅雨期追肥控制"
            className="h-9 bg-card text-sm"
          />
          <Textarea
            value={content}
            onChange={(e) => setContent(e.target.value)}
            rows={4}
            maxLength={32768}
            aria-label="记忆正文"
            placeholder="写下希望 Agent 长期记住的规则、偏好或经验…"
            className="bg-card text-[13px] leading-relaxed"
          />
          <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
            <div
              role="group"
              aria-label="记忆作用范围"
              className="inline-flex rounded-lg bg-muted p-0.5 text-xs"
            >
              {([
                { value: 'user', label: '全局' },
                { value: 'project', label: '当前项目' },
              ] as const).map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  aria-pressed={scope === opt.value}
                  onClick={() => setScope(opt.value)}
                  className={`rounded-md px-2.5 py-1 transition-colors duration-150 cursor-pointer ${
                    scope === opt.value
                      ? 'bg-card font-medium text-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-1.5">
              <Button type="button" size="sm" variant="ghost" onClick={closeForm} className="h-8 text-xs cursor-pointer">
                取消
              </Button>
              <Button
                type="submit"
                size="sm"
                disabled={busy || !name.trim() || !content.trim()}
                className="h-8 px-3.5 text-xs cursor-pointer"
              >
                保存
              </Button>
            </div>
          </div>
        </form>
      )}

      {(items.length > 0 || query) && (
        <div className="relative">
          <Search className="pointer-events-none absolute top-2.5 left-3 size-3.5 text-muted-foreground" />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="筛选记忆"
            placeholder="筛选标题或内容…"
            className="h-8.5 pl-8.5 text-xs"
          />
        </div>
      )}

      {loading ? (
        <Loading text="正在读取记忆…" />
      ) : filteredItems.length === 0 ? (
        <p className="py-10 text-center text-xs text-muted-foreground">
          {query.trim() ? '未找到匹配的记忆。' : '暂无持久记忆，点击右上角「新建」或「从对话整理」添加。'}
        </p>
      ) : (
        <ul className="divide-y divide-border/70">
          {filteredItems.map((item) => (
            <li key={`${item.scope}:${item.name}`} className="group py-3.5 first:pt-1">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                    <span className="text-sm font-semibold text-foreground">{item.name}</span>
                    <span className="text-xs text-muted-foreground">
                      {item.scope === 'project' ? '当前项目' : '全局'}
                      {item.stale && <span className="text-amber-700 dark:text-amber-400"> · 建议复核</span>}
                    </span>
                  </div>
                  {item.content && (
                    <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-muted-foreground">
                      {item.content}
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 items-center gap-0.5 opacity-60 transition-opacity duration-150 group-hover:opacity-100 focus-within:opacity-100">
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    title="编辑记忆"
                    aria-label={`编辑记忆 ${item.name}`}
                    disabled={busy}
                    className="size-7 cursor-pointer"
                    onClick={() => startEdit(item)}
                  >
                    <Pencil className="size-3.5" />
                  </Button>
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    title="删除记忆"
                    aria-label={`删除记忆 ${item.name}`}
                    disabled={busy}
                    className="size-7 hover:text-destructive cursor-pointer"
                    onClick={() => void handleDelete(item)}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
