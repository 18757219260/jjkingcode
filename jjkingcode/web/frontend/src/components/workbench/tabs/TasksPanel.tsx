import { useEffect, useState } from 'react';
import { CheckCircle2, Circle, Clock, Plus, Trash2, XCircle } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { ErrorNotice, Loading } from '@/components/Feedback';

export interface SessionTaskItem {
  id: string;
  subject: string;
  description: string;
  status: 'pending' | 'in_progress' | 'completed' | 'cancelled';
  active_form: string;
  owner: string;
  blocks: string[];
  blocked_by: string[];
  created_at: string;
  updated_at: string;
}

const STATUS_LABELS: Record<SessionTaskItem['status'], string> = {
  pending: '待办',
  in_progress: '进行中',
  completed: '已完成',
  cancelled: '已取消',
};

function StatusIcon({ status }: { status: SessionTaskItem['status'] }) {
  if (status === 'completed') return <CheckCircle2 className="size-4 shrink-0 text-agri" />;
  if (status === 'in_progress') return <Clock className="size-4 shrink-0 text-seal" />;
  if (status === 'cancelled') return <XCircle className="size-4 shrink-0 text-muted-foreground/70" />;
  return <Circle className="size-4 shrink-0 text-muted-foreground/70" />;
}

export function TasksPanel({
  sid,
  watch,
  compactEmpty = false,
  onCountChange,
}: {
  sid: string;
  watch?: string;
  compactEmpty?: boolean;
  onCountChange?: (count: number) => void;
}) {
  const tasksVersion = useWorkbenchStore((s) => s.tasksVersion);
  const bumpTasksVersion = useWorkbenchStore((s) => s.bumpTasksVersion);
  const [tasks, setTasks] = useState<SessionTaskItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [subject, setSubject] = useState('');
  const [confirmClear, setConfirmClear] = useState(false);

  const load = async () => {
    if (!sid) return;
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<{ tasks: SessionTaskItem[] }>(
        `/api/sessions/${encodeURIComponent(sid)}/tasks`,
      );
      const list = data.tasks ?? [];
      setTasks(list);
      onCountChange?.(list.length);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法加载任务清单。');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [sid, watch, tasksVersion]);

  const mutate = async (fn: () => Promise<unknown>, fallbackErr: string) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      bumpTasksVersion();
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : fallbackErr);
    } finally {
      setBusy(false);
    }
  };

  const handleCreate = (event: React.FormEvent) => {
    event.preventDefault();
    const title = subject.trim();
    if (!title || !sid) return;
    void mutate(async () => {
      await apiRequest(`/api/sessions/${encodeURIComponent(sid)}/tasks`, {
        method: 'POST',
        body: JSON.stringify({ subject: title }),
      });
      setSubject('');
    }, '创建任务失败。');
  };

  const handleStatus = (tid: string, status: SessionTaskItem['status']) => {
    void mutate(
      () =>
        apiRequest(`/api/sessions/${encodeURIComponent(sid)}/tasks/${encodeURIComponent(tid)}`, {
          method: 'PATCH',
          body: JSON.stringify({ status }),
        }),
      '更新任务状态失败。',
    );
  };

  const handleDelete = (tid: string) => {
    void mutate(
      () =>
        apiRequest(`/api/sessions/${encodeURIComponent(sid)}/tasks/${encodeURIComponent(tid)}`, {
          method: 'DELETE',
        }),
      '删除任务失败。',
    );
  };

  const handleClear = () => {
    void mutate(async () => {
      await apiRequest(`/api/sessions/${encodeURIComponent(sid)}/tasks`, { method: 'DELETE' });
      setConfirmClear(false);
    }, '清空任务失败。');
  };

  const completedCount = tasks.filter((t) => t.status === 'completed').length;
  const pct = tasks.length ? Math.round((completedCount / tasks.length) * 100) : 0;

  return (
    <div className="space-y-3 px-4 py-3.5">
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <h3 className="text-sm font-semibold text-foreground">任务清单</h3>
          {tasks.length > 0 && (
            <div className="flex items-center gap-2">
              <span className="text-xs tabular-nums text-muted-foreground">
                {completedCount} / {tasks.length}
              </span>
              <div className="h-1 w-20 overflow-hidden rounded-full bg-muted">
                <div
                  className="h-full bg-agri transition-[width] duration-200 ease-out"
                  style={{ width: `${pct}%` }}
                />
              </div>
            </div>
          )}
        </div>

        {tasks.length > 0 && !confirmClear && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-xs text-muted-foreground hover:text-destructive"
            onClick={() => setConfirmClear(true)}
          >
            清空
          </Button>
        )}
        {confirmClear && (
          <div className="flex items-center gap-1">
            <Button
              type="button"
              size="sm"
              variant="destructive"
              disabled={busy}
              className="h-7 px-2.5 text-xs"
              onClick={handleClear}
            >
              确认清空
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-7 px-2 text-xs"
              onClick={() => setConfirmClear(false)}
            >
              取消
            </Button>
          </div>
        )}
      </div>

      <form onSubmit={handleCreate} className="flex items-center gap-2">
        <Input
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
          placeholder="新建任务标题…"
          aria-label="新建任务标题"
          className="h-8 flex-1 text-xs"
        />
        <Button
          type="submit"
          size="sm"
          variant="outline"
          disabled={busy || !subject.trim()}
          className="h-8 gap-1 px-2.5 text-xs"
        >
          <Plus className="size-3.5" />
          添加
        </Button>
      </form>

      <ErrorNotice message={error} onRetry={() => void load()} />

      {loading && tasks.length === 0 ? (
        <Loading text="正在加载任务清单…" />
      ) : tasks.length === 0 ? (
        <p className={`text-xs text-muted-foreground ${compactEmpty ? 'py-1' : 'py-6 text-center'}`}>
          {compactEmpty
            ? '暂无拆分任务，Agent 执行时会自动更新，也可上方手动添加。'
            : '当前会话暂无任务，可在上方输入添加或由 Agent 执行长任务时自动生成。'}
        </p>
      ) : (
        <ul className="divide-y divide-border/60 border-t border-border/60">
          {tasks.map((task) => {
            const hasNote =
              Boolean(task.description) &&
              task.description !== '(created via Web UI)' &&
              task.description !== '(created via Web command)';
            return (
              <li key={task.id} className="group flex items-start gap-2.5 py-2.5">
                <button
                  type="button"
                  disabled={busy}
                  aria-label={`切换任务 #${task.id} 完成状态`}
                  className="mt-0.5 shrink-0 cursor-pointer text-muted-foreground transition-opacity duration-150 hover:opacity-80 disabled:cursor-not-allowed"
                  onClick={() => handleStatus(task.id, task.status === 'completed' ? 'pending' : 'completed')}
                >
                  <StatusIcon status={task.status} />
                </button>

                <div className="min-w-0 flex-1 space-y-0.5">
                  <div
                    className={`text-[13px] leading-snug ${
                      task.status === 'completed'
                        ? 'text-muted-foreground line-through'
                        : 'font-medium text-foreground'
                    }`}
                  >
                    <span className="mr-1.5 text-xs tabular-nums text-muted-foreground">#{task.id}</span>
                    {task.subject}
                  </div>
                  {hasNote && (
                    <p className="text-xs leading-relaxed text-muted-foreground">{task.description}</p>
                  )}
                  {task.blocked_by.length > 0 && (
                    <p className="text-xs text-muted-foreground">
                      阻塞于 #{task.blocked_by.join(', #')}
                    </p>
                  )}
                </div>

                <div className="flex shrink-0 items-center gap-1">
                  <Select
                    disabled={busy}
                    value={task.status}
                    onValueChange={(v) => handleStatus(task.id, v as SessionTaskItem['status'])}
                  >
                    <SelectTrigger
                      aria-label={`任务 #${task.id} 状态`}
                      className="h-7 w-[4.75rem] border-transparent bg-transparent px-2 text-xs text-muted-foreground shadow-none hover:border-border/80 hover:bg-muted/40 focus:border-border"
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {(['pending', 'in_progress', 'completed', 'cancelled'] as const).map((st) => (
                        <SelectItem key={st} value={st} className="text-xs">
                          {STATUS_LABELS[st]}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Button
                    type="button"
                    size="icon-xs"
                    variant="ghost"
                    disabled={busy}
                    aria-label={`删除任务 #${task.id}`}
                    className="h-7 w-7 text-muted-foreground opacity-60 transition-opacity duration-150 hover:text-destructive hover:opacity-100 group-hover:opacity-100"
                    onClick={() => handleDelete(task.id)}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
