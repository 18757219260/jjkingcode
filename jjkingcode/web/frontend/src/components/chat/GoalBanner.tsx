import { useEffect, useState } from 'react';
import { Check, Flag, Pause, Pencil, Play, Plus, Trash2 } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { useActiveChat } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import type { SessionGoal } from '@/store/useConfigStore';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { ErrorNotice } from '@/components/Feedback';

const STATUS_META: Record<SessionGoal['status'], { label: string; tone: string }> = {
  active: { label: '推进中', tone: 'border-seal/40 bg-seal/10 text-seal' },
  paused: { label: '已暂停', tone: 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400' },
  completed: { label: '已完成', tone: 'border-agri/40 bg-agri/10 text-agri' },
};

export function GoalBanner({ sessionId, watch }: { sessionId: string; watch: string }) {
  const goalVersion = useWorkbenchStore((s) => s.goalVersion);
  const bumpGoalVersion = useWorkbenchStore((s) => s.bumpGoalVersion);
  const setGoalDialogOpen = useWorkbenchStore((s) => s.setGoalDialogOpen);
  const chat = useActiveChat();
  const [goal, setGoal] = useState<SessionGoal | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    apiRequest<{ goal: SessionGoal | null }>(`/api/sessions/${encodeURIComponent(sessionId)}/goal`)
      .then((res) => {
        if (!cancelled) setGoal(res.goal ?? null);
      })
      .catch(() => {
        if (!cancelled) setGoal(null);
      });
    return () => {
      cancelled = true;
    };
  }, [sessionId, watch, goalVersion]);

  if (!goal) return null;

  const meta = STATUS_META[goal.status] ?? STATUS_META.active;
  const reachedBudget = goal.status === 'paused' && goal.pause_reason === 'budget_reached';

  const act = async (path: string, method: 'POST' | 'DELETE' = 'POST', body?: object) => {
    setBusy(true);
    try {
      await apiRequest(path, {
        method,
        ...(body !== undefined ? { body: JSON.stringify(body) } : method === 'POST' ? { body: '{}' } : {}),
      });
      bumpGoalVersion();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="region"
      aria-label="当前会话目标"
      className="mx-auto mt-2 w-full max-w-3xl px-2.5 sm:px-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/85 bg-card/95 px-3 py-2 text-xs shadow-[0_1px_4px_rgba(25,24,21,0.05)]">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <Flag className="size-3.5 shrink-0 text-seal" />
          <Badge variant="outline" className={`shrink-0 text-[10px] ${meta.tone}`}>
            {meta.label}
          </Badge>
          <span className="truncate font-medium text-foreground" title={goal.text}>
            {goal.text}
          </span>
          <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
            {goal.auto_turns_used}/{goal.max_auto_turns} 轮
          </span>
          {reachedBudget && (
            <span className="shrink-0 text-[11px] text-amber-600">已达上限，等确认</span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {goal.status === 'active' && (
            <Button
              type="button"
              size="xs"
              variant="outline"
              disabled={busy}
              className="h-6 gap-1 px-2 text-[11px]"
              onClick={() => void act(`/api/sessions/${encodeURIComponent(sessionId)}/goal/pause`)}
            >
              <Pause className="size-3" />
              暂停
            </Button>
          )}
          {goal.status === 'paused' && (
            <Button
              type="button"
              size="xs"
              variant="outline"
              disabled={busy || chat.busy}
              className="h-6 gap-1 px-2 text-[11px]"
              onClick={() =>
                void act(
                  `/api/sessions/${encodeURIComponent(sessionId)}/goal/${reachedBudget ? 'continue' : 'resume'}`,
                  'POST',
                  reachedBudget ? { extra_turns: 5, start_turn: true } : { extra_turns: 5, start_turn: true },
                )
              }
            >
              {reachedBudget ? <Plus className="size-3" /> : <Play className="size-3" />}
              {reachedBudget ? '继续 +5 轮' : '恢复推进'}
            </Button>
          )}
          {goal.status !== 'completed' && (
            <Button
              type="button"
              size="xs"
              variant="ghost"
              disabled={busy}
              className="h-6 gap-1 px-2 text-[11px] text-agri hover:text-agri"
              onClick={() => void act(`/api/sessions/${encodeURIComponent(sessionId)}/goal/complete`)}
            >
              <Check className="size-3" />
              完成
            </Button>
          )}
          <Button
            type="button"
            size="icon-xs"
            variant="ghost"
            aria-label="编辑目标"
            disabled={busy}
            className="h-6 w-6"
            onClick={() => setGoalDialogOpen(true)}
          >
            <Pencil className="size-3" />
          </Button>
          <Button
            type="button"
            size="icon-xs"
            variant="ghost"
            aria-label="清除目标"
            disabled={busy}
            className="h-6 w-6 hover:text-destructive"
            onClick={() => void act(`/api/sessions/${encodeURIComponent(sessionId)}/goal`, 'DELETE')}
          >
            <Trash2 className="size-3" />
          </Button>
        </div>
      </div>
    </div>
  );
}

export function GoalDialog() {
  const open = useWorkbenchStore((s) => s.goalDialogOpen);
  const setOpen = useWorkbenchStore((s) => s.setGoalDialogOpen);
  const bumpGoalVersion = useWorkbenchStore((s) => s.bumpGoalVersion);
  const chat = useActiveChat();
  const [text, setText] = useState('');
  const [maxTurns, setMaxTurns] = useState('5');
  const [startTurn, setStartTurn] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    if (!chat.activeSessionId) {
      setText('');
      setMaxTurns('5');
      return;
    }
    apiRequest<{ goal: SessionGoal | null }>(`/api/sessions/${encodeURIComponent(chat.activeSessionId)}/goal`)
      .then((res) => {
        if (res.goal) {
          setText(res.goal.text);
          setMaxTurns(String(res.goal.max_auto_turns));
          setStartTurn(false);
        } else {
          setText('');
          setMaxTurns('5');
          setStartTurn(true);
        }
      })
      .catch(() => {});
  }, [open, chat.activeSessionId]);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    const limit = Number(maxTurns);
    if (!text.trim()) {
      setError('请填写目标描述。');
      return;
    }
    if (!Number.isInteger(limit) || limit < 1 || limit > 20) {
      setError('自动推进上限须为 1–20 的整数。');
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const sid = chat.activeSessionId ?? (await chat.ensureSession());
      await apiRequest(`/api/sessions/${encodeURIComponent(sid)}/goal`, {
        method: 'PUT',
        body: JSON.stringify({ text: text.trim(), max_auto_turns: limit, start_turn: startTurn }),
      });
      bumpGoalVersion();
      setOpen(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存目标失败。');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="sm:max-w-lg rounded-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base font-bold">
            <Flag className="size-4 text-seal" />
            长任务目标（/goal）
          </DialogTitle>
          <DialogDescription className="text-xs text-muted-foreground">
            设定可验收目标后，Agent 每轮完成后会自动检查进展并在轮次上限内继续推进，到达上限自动暂停等待你确认。
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3">
          <ErrorNotice message={error} />
          <label className="grid gap-1.5 text-xs font-medium">
            目标与完成判据
            <Textarea
              value={text}
              onChange={(e) => setText(e.target.value)}
              rows={4}
              placeholder="例如：完成全部地块数据校验脚本重构，并让 pytest 全部通过。"
              aria-label="目标与完成判据"
              className="text-xs"
            />
          </label>
          <label className="grid gap-1.5 text-xs font-medium">
            最大自动推进轮次（1–20）
            <Input
              type="number"
              min={1}
              max={20}
              value={maxTurns}
              onChange={(e) => setMaxTurns(e.target.value)}
              aria-label="最大自动推进轮次"
              className="h-9 w-32 text-xs"
            />
          </label>
          <label className="flex items-center gap-2 text-xs cursor-pointer">
            <Checkbox checked={startTurn} onCheckedChange={(v) => setStartTurn(v === true)} />
            <span>保存后立即开始首轮推进</span>
          </label>
          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" onClick={() => setOpen(false)}>取消</Button>
            <Button type="submit" size="sm" disabled={saving || !text.trim()}>保存目标</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
