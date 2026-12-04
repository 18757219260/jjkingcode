import { useEffect, useState } from 'react';
import { Clock, FileText, RefreshCw } from 'lucide-react';
import { useActiveChat } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { ErrorNotice, Loading } from '@/components/Feedback';
import { MarkdownContent } from '@/components/chat/MarkdownContent';
import { TrajectoryView } from '@/components/trajectory/TrajectoryView';
import { SegmentedTabs } from '../SegmentedTabs';

interface SessionPlanResponse {
  exists: boolean;
  active: boolean;
  content: string;
  updated_at: number | null;
}

export function RunsTab() {
  const { activeSessionId, resourceVersion } = useActiveChat();
  const permissionMode = useConfigStore((s) =>
    activeSessionId ? s.bySession[activeSessionId]?.permission_mode : undefined,
  );
  const planQuery = useOwnedQuery<SessionPlanResponse>(
    activeSessionId ? `/api/sessions/${encodeURIComponent(activeSessionId)}/plan` : null,
    { watch: `${resourceVersion}:${permissionMode ?? ''}` },
  );

  const hasPlan = Boolean(planQuery.data?.exists || planQuery.data?.active);
  const [mode, setMode] = useState<'timeline' | 'plan'>('timeline');

  useEffect(() => {
    setMode('timeline');
  }, [activeSessionId]);

  useEffect(() => {
    if (!hasPlan && mode === 'plan') {
      setMode('timeline');
    }
  }, [hasPlan, mode]);

  if (!hasPlan) {
    return (
      <section className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden p-3" aria-label="执行时间线">
        <TrajectoryView embedded />
      </section>
    );
  }

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-col gap-2.5 overflow-hidden p-3" aria-label="时间线与执行计划">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2">
        <SegmentedTabs
          ariaLabel="时间线与计划切换"
          value={mode}
          onChange={setMode}
          options={[
            { id: 'timeline', label: '执行时间线', icon: <Clock className="size-3.5" /> },
            { id: 'plan', label: '执行计划', icon: <FileText className="size-3.5" /> },
          ]}
        />
        <div className="flex items-center gap-1.5">
          {planQuery.data?.active && (
            <Badge variant="outline" className="border-seal/40 text-xs text-seal">
              规划中
            </Badge>
          )}
          {mode === 'plan' && (
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label="刷新计划"
              onClick={planQuery.refresh}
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
        <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border bg-card p-4">
          <ErrorNotice message={planQuery.error} onRetry={planQuery.refresh} />
          {planQuery.loading && !planQuery.data ? (
            <Loading text="正在读取执行计划…" />
          ) : planQuery.data?.content ? (
            <div className="space-y-3">
              {planQuery.data.updated_at && (
                <p className="text-xs text-muted-foreground">
                  最近更新：{new Date(planQuery.data.updated_at * 1000).toLocaleString('zh-CN')}
                </p>
              )}
              <MarkdownContent content={planQuery.data.content} />
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">当前正处于规划模式，计划文档尚未写入内容。</p>
          )}
        </div>
      )}
    </section>
  );
}
