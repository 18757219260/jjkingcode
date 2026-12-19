import { useEffect, useState } from 'react';
import { Gauge, Loader2, Minimize2, RefreshCw } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { focusDialogContainer } from '@/lib/dialogFocus';
import { useActiveChat } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { ErrorNotice, Loading } from '@/components/Feedback';

interface ContextCategory {
  key: string;
  label: string;
  tokens: number;
  ratio: number | null;
}

interface ContextSummary {
  model: string;
  provider: string;
  prompt_tokens: number;
  limit: number;
  ratio: number | null;
  calibrated: boolean;
  reserve: number;
  safety: number;
  threshold: number;
  free_space: number;
  categories: ContextCategory[];
}

const BAR_COLORS: Record<string, string> = {
  system: 'bg-slate-500',
  tools: 'bg-sky-500',
  memory: 'bg-emerald-500',
  skills: 'bg-amber-500',
  messages: 'bg-seal',
};

export function ContextUsageDialog() {
  const open = useWorkbenchStore((s) => s.contextDialogOpen);
  const setOpen = useWorkbenchStore((s) => s.setContextDialogOpen);
  const chat = useActiveChat();
  const sid = chat.activeSessionId;

  const [data, setData] = useState<ContextSummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [compacting, setCompacting] = useState(false);
  const [focus, setFocus] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = async () => {
    if (!sid) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiRequest<ContextSummary>(`/api/sessions/${encodeURIComponent(sid)}/context`);
      setData(res);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法读取上下文用量。');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    setNotice(null);
    setFocus('');
    if (sid) void load();
  }, [open, sid]);

  const handleCompact = async () => {
    if (!sid || compacting || chat.busy) return;
    setCompacting(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{
        ok: boolean;
        message: string;
        before_tokens: number;
        after_tokens: number;
        context: ContextSummary;
      }>(`/api/sessions/${encodeURIComponent(sid)}/compact`, {
        method: 'POST',
        body: JSON.stringify({ focus: focus.trim() }),
      });
      setData(res.context);
      setFocus('');
      setNotice(
        `${res.message}（${res.before_tokens.toLocaleString()} → ${res.after_tokens.toLocaleString()} Token）`,
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '压缩上下文失败。');
    } finally {
      setCompacting(false);
    }
  };

  const pct = data && data.limit ? Math.min(100, Math.round((data.prompt_tokens / data.limit) * 100)) : 0;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="sm:max-w-lg rounded-2xl">
        <DialogHeader>
          <div className="flex items-center justify-between pr-6">
            <DialogTitle className="flex items-center gap-2 text-base font-bold">
              <Gauge className="size-4 text-seal" />
              上下文用量
            </DialogTitle>
            {sid && (
              <Button type="button" size="icon-xs" variant="ghost" aria-label="刷新上下文" onClick={() => void load()}>
                <RefreshCw className="size-3.5" />
              </Button>
            )}
          </div>
          <DialogDescription className="text-xs text-muted-foreground">
            {data ? `${data.model || '未选择模型'}${data.calibrated ? '（真实用量校准）' : '（估算）'}` : '查看当前对话上下文预算分布'}
          </DialogDescription>
        </DialogHeader>

        <ErrorNotice message={error} />
        {notice && <p className="text-xs font-medium text-agri">{notice}</p>}

        {!sid ? (
          <p className="py-4 text-xs text-muted-foreground">请先开始一个对话后再查看上下文用量。</p>
        ) : loading && !data ? (
          <Loading text="正在计算上下文分布…" />
        ) : data ? (
          <div className="space-y-4">
            <div className="space-y-1.5">
              <div className="flex items-baseline justify-between text-xs">
                <span className="font-semibold tabular-nums text-foreground">
                  {data.prompt_tokens.toLocaleString()}
                  {data.limit ? ` / ${data.limit.toLocaleString()} Token` : ' Token'}
                </span>
                {data.limit > 0 && (
                  <span className="font-mono text-muted-foreground">{pct}%</span>
                )}
              </div>
              {data.limit > 0 && (
                <div className="flex h-3 w-full overflow-hidden rounded-full bg-muted">
                  {data.categories.map((cat) => {
                    const width = Math.max(0, ((cat.tokens / data.limit) * 100));
                    if (width <= 0) return null;
                    return (
                      <div
                        key={cat.key}
                        title={`${cat.label}: ${cat.tokens.toLocaleString()} Token`}
                        className={`h-full ${BAR_COLORS[cat.key] ?? 'bg-primary'}`}
                        style={{ width: `${Math.min(100, width)}%` }}
                      />
                    );
                  })}
                </div>
              )}
            </div>

            <div className="divide-y divide-border/60 rounded-xl border border-border/80 bg-background/55 text-xs">
              {data.categories.map((cat) => (
                <div key={cat.key} className="flex items-center justify-between px-3 py-2">
                  <span className="flex items-center gap-2 text-foreground">
                    <span className={`inline-block size-2.5 rounded-sm ${BAR_COLORS[cat.key] ?? 'bg-primary'}`} />
                    {cat.label}
                  </span>
                  <span className="font-mono tabular-nums text-muted-foreground">
                    {cat.tokens.toLocaleString()}
                    {cat.ratio !== null ? ` (${(cat.ratio * 100).toFixed(1)}%)` : ''}
                  </span>
                </div>
              ))}
            </div>

            {data.limit > 0 && (
              <div className="grid grid-cols-2 gap-2 rounded-xl bg-muted/45 p-3 text-xs">
                <div>输出预留：<span className="font-mono font-medium">{data.reserve.toLocaleString()}</span></div>
                <div>安全余量：<span className="font-mono font-medium">{data.safety.toLocaleString()}</span></div>
                <div>自动压缩阈值：<span className="font-mono font-medium">{data.threshold.toLocaleString()}</span></div>
                <div>剩余空间：<span className="font-mono font-medium">{data.free_space.toLocaleString()}</span></div>
              </div>
            )}

            <div className="space-y-2 border-t border-border/70 pt-3">
              <div className="flex items-center gap-2">
                <Input
                  value={focus}
                  onChange={(e) => setFocus(e.target.value)}
                  placeholder="可选：压缩时重点保留的内容…"
                  aria-label="压缩保留重点"
                  className="h-8 flex-1 text-xs"
                />
                <Button
                  type="button"
                  size="sm"
                  disabled={compacting || chat.busy}
                  className="h-8 gap-1.5 text-xs"
                  onClick={() => void handleCompact()}
                >
                  {compacting ? <Loader2 className="size-3.5 animate-spin" /> : <Minimize2 className="size-3.5" />}
                  立即压缩
                </Button>
              </div>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

export function ClearSessionDialog() {
  const open = useWorkbenchStore((s) => s.clearDialogOpen);
  const setOpen = useWorkbenchStore((s) => s.setClearDialogOpen);
  const chat = useActiveChat();
  const [clearing, setClearing] = useState(false);

  const handleConfirm = async () => {
    if (!chat.activeSessionId || clearing) return;
    setClearing(true);
    try {
      await apiRequest(`/api/sessions/${encodeURIComponent(chat.activeSessionId)}/clear`, {
        method: 'POST',
        body: '{}',
      });
      setOpen(false);
    } finally {
      setClearing(false);
    }
  };

  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      {/* Focus the dialog itself, not 取消: the Enter that ran /clear must not also dismiss it. */}
      <AlertDialogContent className="outline-none" onOpenAutoFocus={focusDialogContainer}>
        <AlertDialogHeader>
          <AlertDialogTitle>清空当前对话消息？</AlertDialogTitle>
          <AlertDialogDescription>
            这将清空当前会话的聊天记录和上下文，但保留该会话条目、工作区文件和已保存的农事数据。
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={clearing}>取消</AlertDialogCancel>
          <AlertDialogAction disabled={clearing || chat.busy} onClick={() => void handleConfirm()}>
            {clearing ? '清空中…' : '确认清空'}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
