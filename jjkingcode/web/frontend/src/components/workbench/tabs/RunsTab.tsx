import { useEffect, useState } from 'react';
import { Check, ChevronDown, Clock, ListChecks, MessageSquareDiff, RefreshCw, X } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { useActiveChat } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useWorkbenchStore, type RunsSubTab } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice, Loading } from '@/components/Feedback';
import { MarkdownContent } from '@/components/chat/MarkdownContent';
import { TrajectoryView } from '@/components/trajectory/TrajectoryView';
import { SegmentedTabs } from '../SegmentedTabs';
import { TasksPanel, type SessionTaskItem } from './TasksPanel';

interface SessionPlanResponse {
  exists: boolean;
  active: boolean;
  content: string;
  updated_at: number | null;
}

export function RunsTab() {
  const { activeSessionId, resourceVersion, busy: chatBusy } = useActiveChat();
  const permissionMode = useConfigStore((s) =>
    activeSessionId ? s.bySession[activeSessionId]?.permission_mode : undefined,
  );
  const mode = useWorkbenchStore((s) => s.runsSubTab);
  const setMode = useWorkbenchStore((s) => s.setRunsSubTab);
  const tasksVersion = useWorkbenchStore((s) => s.tasksVersion);
  const bumpTasksVersion = useWorkbenchStore((s) => s.bumpTasksVersion);

  const planQuery = useOwnedQuery<SessionPlanResponse>(
    activeSessionId ? `/api/sessions/${encodeURIComponent(activeSessionId)}/plan` : null,
    { watch: `${resourceVersion}:${permissionMode ?? ''}` },
  );
  const tasksQuery = useOwnedQuery<{ tasks: SessionTaskItem[] }>(
    activeSessionId ? `/api/sessions/${encodeURIComponent(activeSessionId)}/tasks` : null,
    { watch: `${resourceVersion}:${tasksVersion}` },
  );

  const hasPlan = Boolean(planQuery.data?.exists || planQuery.data?.active);
  const planActive = Boolean(planQuery.data?.active);
  const tasksList = tasksQuery.data?.tasks ?? [];
  const taskCount = tasksList.length;
  const completedTasks = tasksList.filter((t) => t.status === 'completed').length;
  const showPlanTasksTab = hasPlan || taskCount > 0 || mode === 'plan';

  const [planCollapsed, setPlanCollapsed] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [revising, setRevising] = useState(false);
  const [feedback, setFeedback] = useState('');

  useEffect(() => {
    setRevising(false);
    setFeedback('');
    setActionError(null);
    setPlanCollapsed(false);
  }, [activeSessionId]);

  useEffect(() => {
    if (planActive) setPlanCollapsed(false);
  }, [planActive]);

  const handlePlanApprove = async () => {
    if (!activeSessionId || actionBusy || chatBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await apiRequest(`/api/sessions/${encodeURIComponent(activeSessionId)}/plan/approve`, {
        method: 'POST',
        body: JSON.stringify({ start_execution: true }),
      });
      await useConfigStore.getState().fetchConfig(activeSessionId);
      planQuery.refresh();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '批准计划失败。');
    } finally {
      setActionBusy(false);
    }
  };

  const handlePlanExit = async () => {
    if (!activeSessionId || actionBusy || chatBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await apiRequest(`/api/sessions/${encodeURIComponent(activeSessionId)}/plan/exit`, {
        method: 'POST',
        body: '{}',
      });
      await useConfigStore.getState().fetchConfig(activeSessionId);
      planQuery.refresh();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '退出规划模式失败。');
    } finally {
      setActionBusy(false);
    }
  };

  const handlePlanRevise = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!activeSessionId || !feedback.trim() || actionBusy || chatBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await apiRequest(`/api/sessions/${encodeURIComponent(activeSessionId)}/plan/revise`, {
        method: 'POST',
        body: JSON.stringify({ feedback: feedback.trim() }),
      });
      setFeedback('');
      setRevising(false);
      await useConfigStore.getState().fetchConfig(activeSessionId);
      planQuery.refresh();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '提交修改意见失败。');
    } finally {
      setActionBusy(false);
    }
  };

  const handleRefreshAll = () => {
    planQuery.refresh();
    tasksQuery.refresh();
    bumpTasksVersion();
  };

  if (!showPlanTasksTab) {
    return (
      <section className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden p-3" aria-label="执行时间线">
        <TrajectoryView embedded />
      </section>
    );
  }

  const planTabLabel = taskCount > 0 ? `计划与任务 ${completedTasks}/${taskCount}` : '计划与任务';
  const options: Array<{ id: RunsSubTab; label: string; icon: React.ReactNode }> = [
    { id: 'timeline', label: '执行时间线', icon: <Clock className="size-3.5" /> },
    { id: 'plan', label: planTabLabel, icon: <ListChecks className="size-3.5" /> },
  ];

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-col gap-2.5 overflow-hidden p-3" aria-label="时间线与计划任务">
      <div className="flex shrink-0 items-center justify-between gap-2">
        <SegmentedTabs
          ariaLabel="时间线与计划任务切换"
          value={mode}
          onChange={setMode}
          options={options}
        />
        <div className="flex items-center gap-2">
          {planActive && (
            <span className="text-xs font-medium text-seal">规划中</span>
          )}
          {mode === 'plan' && (
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label="刷新计划与任务"
              onClick={handleRefreshAll}
            >
              <RefreshCw className="size-3.5" />
            </Button>
          )}
        </div>
      </div>

      {mode === 'timeline' ? (
        <div className="min-h-0 min-w-0 flex-1 overflow-hidden">
          <TrajectoryView embedded />
        </div>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto rounded-xl border border-border/80 bg-card divide-y divide-border/70">
          {hasPlan && (
            <div>
              <div className="flex items-center justify-between gap-2 px-4 py-2.5">
                <button
                  type="button"
                  aria-expanded={!planCollapsed}
                  className="flex min-w-0 items-center gap-1.5 text-left text-sm font-semibold text-foreground cursor-pointer"
                  onClick={() => setPlanCollapsed((prev) => !prev)}
                >
                  <ChevronDown
                    className={`size-4 shrink-0 text-muted-foreground transition-transform duration-150 ease-out ${
                      planCollapsed ? '-rotate-90' : ''
                    }`}
                  />
                  <span>执行计划</span>
                  {planActive && (
                    <span className="ml-1 text-xs font-medium text-seal">· 只读规划中</span>
                  )}
                </button>
                {planQuery.data?.updated_at && (
                  <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                    {new Date(planQuery.data.updated_at * 1000).toLocaleTimeString('zh-CN', {
                      hour: '2-digit',
                      minute: '2-digit',
                    })}
                  </span>
                )}
              </div>

              {!planCollapsed && (
                <div className="px-4 pb-3.5">
                  <ErrorNotice message={planQuery.error ?? actionError} />
                  {planQuery.loading && !planQuery.data ? (
                    <Loading text="正在读取执行计划…" />
                  ) : planQuery.data?.content ? (
                    <MarkdownContent content={planQuery.data.content} />
                  ) : (
                    <p className="text-[13px] text-muted-foreground">
                      已进入只读规划模式，等待 Agent 写入执行方案。
                    </p>
                  )}
                </div>
              )}

              {activeSessionId && (planActive || (!planCollapsed && Boolean(planQuery.data?.content))) && (
                <div className="border-t border-border/60 bg-background/50 px-4 py-2.5">
                  {revising ? (
                    <form onSubmit={(e) => void handlePlanRevise(e)} className="space-y-2">
                      <Textarea
                        value={feedback}
                        onChange={(e) => setFeedback(e.target.value)}
                        rows={2}
                        placeholder="输入修改意见，Agent 将保持只读模式修订计划…"
                        aria-label="计划修改意见"
                        className="text-xs"
                      />
                      <div className="flex items-center gap-2">
                        <Button
                          type="submit"
                          size="sm"
                          disabled={actionBusy || chatBusy || !feedback.trim()}
                          className="h-8 text-xs"
                        >
                          发送修订意见
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-8 text-xs"
                          onClick={() => setRevising(false)}
                        >
                          取消
                        </Button>
                      </div>
                    </form>
                  ) : (
                    <div className="flex flex-wrap items-center gap-2">
                      {planQuery.data?.content && (
                        <Button
                          type="button"
                          size="sm"
                          disabled={actionBusy || chatBusy}
                          className="ink-primary-btn h-8 gap-1.5 text-xs"
                          onClick={() => void handlePlanApprove()}
                        >
                          <Check className="size-3.5" />
                          批准并开始执行
                        </Button>
                      )}
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={actionBusy || chatBusy}
                        className="h-8 gap-1.5 text-xs"
                        onClick={() => setRevising(true)}
                      >
                        <MessageSquareDiff className="size-3.5" />
                        提意见修改
                      </Button>
                      {planActive && (
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          disabled={actionBusy || chatBusy}
                          className="ml-auto h-8 gap-1 text-xs text-muted-foreground hover:text-foreground"
                          onClick={() => void handlePlanExit()}
                        >
                          <X className="size-3.5" />
                          退出规划
                        </Button>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {activeSessionId && (
            <TasksPanel
              sid={activeSessionId}
              watch={`${resourceVersion}`}
              compactEmpty={hasPlan}
            />
          )}
        </div>
      )}
    </section>
  );
}
