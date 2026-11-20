import { useEffect, useState } from 'react';
import { useChatStore } from '@/store/useChatStore';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { ScrollArea } from '@/components/ui/scroll-area';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import {
  Clock,
  RotateCw,
  Cpu,
  Wrench,
  ShieldAlert,
  ChevronDown,
  ChevronRight,
  User,
  Sparkles,
} from 'lucide-react';

import type { TrajectorySnapshot } from '@/generated/protocol';
import { parseTrajectory } from '@/lib/trajectoryProtocol';
export type { TrajectoryRecord, TrajectoryTurn, TrajectorySnapshot } from '@/generated/protocol';

export function TrajectoryView() {
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const query = useOwnedQuery<TrajectorySnapshot>(
    activeSessionId ? `/api/session/${encodeURIComponent(activeSessionId)}/trajectory` : null,
    { parse: (raw) => parseTrajectory(raw, activeSessionId) },
  );
  const { data, loading, error, refresh: fetchTrajectory } = query;
  const [selectedLane, setSelectedLane] = useState<'all' | 0 | 1 | 2>('all');
  const [expandedTurns, setExpandedTurns] = useState<Record<number, boolean>>({});
  const [expandedRecords, setExpandedRecords] = useState<Record<string, boolean>>({});

  useEffect(() => {
    setExpandedTurns({});
    setExpandedRecords({});
    setSelectedLane('all');
  }, [query.scope]);

  const toggleTurn = (turnNum: number) => {
    setExpandedTurns((prev) => ({ ...prev, [turnNum]: !prev[turnNum] }));
  };

  const toggleRecord = (recId: string) => {
    setExpandedRecords((prev) => ({ ...prev, [recId]: !prev[recId] }));
  };

  if (!activeSessionId) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-sm text-muted-foreground">
        请先选择或新建一个对话以查看执行轨迹
      </div>
    );
  }

  const stats = data?.stats || {
    total_duration_ms: 0,
    total_turns: 0,
    total_steps: 0,
    total_tool_calls: 0,
    tokens: { input: 0, output: 0, reasoning: 0, cache_read: 0 },
    approvals: { total: 0, pending: 0, approved: 0, rejected: 0 },
  };

  const allRecords = (data?.turns || []).flatMap((t) => t.records);

  return (
    <div className="flex h-full flex-col bg-background text-foreground">
      {/* 1. Top Toolbar (DeepSeek-Harness Timeline Overview) */}
      <div className="border-b bg-card/60 px-4 py-2.5 backdrop-blur-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Badge variant="outline" className="gap-1 px-2.5 py-1 text-xs">
              <Clock className="size-3 text-muted-foreground" />
              Duration: {(stats.total_duration_ms / 1000).toFixed(2)}s
            </Badge>
            <Badge variant="outline" className="gap-1 px-2.5 py-1 text-xs">
              <RotateCw className="size-3 text-muted-foreground" />
              Turns: {stats.total_turns}
            </Badge>
            <Badge variant="outline" className="gap-1 px-2.5 py-1 text-xs">
              <Wrench className="size-3 text-muted-foreground" />
              Calls: {stats.total_tool_calls}
            </Badge>
            {stats.tokens.reasoning > 0 && (
              <Badge variant="secondary" className="gap-1 px-2.5 py-1 text-xs text-purple-600 dark:text-purple-400">
                <Sparkles className="size-3" />
                Think Tokens: {stats.tokens.reasoning}
              </Badge>
            )}
            {stats.approvals.pending > 0 && (
              <Badge variant="destructive" className="animate-pulse gap-1 px-2.5 py-1 text-xs">
                <ShieldAlert className="size-3" />
                待审批: {stats.approvals.pending}
              </Badge>
            )}
          </div>

          <div className="flex items-center gap-2">
            <div className="flex rounded-md border p-0.5 text-xs">
              <button
                className={`rounded px-2 py-0.5 transition-colors ${selectedLane === 'all' ? 'bg-primary text-primary-foreground font-medium' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane('all')}
              >
                全车道
              </button>
              <button
                className={`rounded px-2 py-0.5 transition-colors ${selectedLane === 0 ? 'bg-blue-600 text-white font-medium' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane(0)}
              >
                Input
              </button>
              <button
                className={`rounded px-2 py-0.5 transition-colors ${selectedLane === 1 ? 'bg-purple-600 text-white font-medium' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane(1)}
              >
                Model
              </button>
              <button
                className={`rounded px-2 py-0.5 transition-colors ${selectedLane === 2 ? 'bg-amber-600 text-white font-medium' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane(2)}
              >
                Tools
              </button>
            </div>
            <Button variant="ghost" size="icon" className="size-7" onClick={fetchTrajectory} disabled={loading} title="刷新轨迹">
              <RotateCw className={`size-3.5 ${loading ? 'animate-spin' : ''}`} />
            </Button>
          </div>
        </div>

        {/* 2. 3-Lane Gantt Visual Preview (Mirroring DeepSeek-Harness timeline.ts) */}
        <div className="mt-2.5 rounded border bg-background/80 p-2 font-mono text-[10px]">
          <div className="grid grid-cols-12 gap-1.5 items-center">
            <span className="col-span-1 text-muted-foreground font-semibold">Input</span>
            <div className="col-span-11 flex h-4 items-center gap-1 rounded bg-muted/40 px-1 overflow-hidden">
              {allRecords.filter((r) => r.lane === 0).map((r, i) => (
                <div
                  key={i}
                  className="h-2.5 rounded bg-blue-500/80 px-1 text-[9px] text-white flex items-center justify-center min-w-[20px] max-w-[120px] truncate cursor-pointer hover:bg-blue-600"
                  title={`${r.title}: ${r.summary}`}
                  onClick={() => toggleRecord(r.record_id)}
                >
                  #{r.index}
                </div>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-12 gap-1.5 items-center mt-1">
            <span className="col-span-1 text-muted-foreground font-semibold">Model</span>
            <div className="col-span-11 flex h-4 items-center gap-1 rounded bg-muted/40 px-1 overflow-hidden">
              {allRecords.filter((r) => r.lane === 1).map((r, i) => (
                <div
                  key={i}
                  className="h-2.5 rounded bg-purple-500/80 px-1 text-[9px] text-white flex items-center justify-center min-w-[24px] max-w-[150px] truncate cursor-pointer hover:bg-purple-600"
                  title={`${r.title} (${r.duration_ms}ms): ${r.summary}`}
                  onClick={() => toggleRecord(r.record_id)}
                >
                  #{r.index} {r.metrics?.reasoning_tokens ? `💭${r.metrics.reasoning_tokens}` : ''}
                </div>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-12 gap-1.5 items-center mt-1">
            <span className="col-span-1 text-muted-foreground font-semibold">Tools</span>
            <div className="col-span-11 flex h-4 items-center gap-1 rounded bg-muted/40 px-1 overflow-hidden">
              {allRecords.filter((r) => r.lane === 2).map((r, i) => {
                const isAppr = r.kind === 'approval';
                const bg = isAppr ? (r.approval_status === 'granted' ? 'bg-emerald-600' : 'bg-rose-500') : (r.is_error ? 'bg-destructive' : 'bg-amber-500/80 hover:bg-amber-600');
                return (
                  <div
                    key={i}
                    className={`h-2.5 rounded px-1 text-[9px] text-white flex items-center justify-center min-w-[28px] max-w-[160px] truncate cursor-pointer ${bg}`}
                    title={`${r.title} (${r.duration_ms}ms): ${r.summary}`}
                    onClick={() => toggleRecord(r.record_id)}
                  >
                    #{r.index} {r.title.replace('ToolCall: ', '')} {r.duration_ms ? `${r.duration_ms}ms` : ''}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>

      {/* 3. Event Record List */}
      <ScrollArea className="flex-1 p-3">
        {loading && !data && (
          <div className="flex h-32 items-center justify-center text-xs text-muted-foreground">加载中...</div>
        )}
        {error && (
          <div className="m-3 rounded border border-destructive/50 bg-destructive/10 p-3 text-xs text-destructive">
            {error}
          </div>
        )}

        {data?.recording_error && (
          <div className="m-3 rounded border p-3 text-xs text-muted-foreground">
            轨迹记录不可用或已达到容量上限；下方记录可能不完整，任务状态请以聊天和任务面板为准。
          </div>
        )}
        <p className="px-3 py-1 text-xs text-muted-foreground">仅记录执行元数据，不保存输入正文、思维链或工具载荷。</p>
        {data?.turns.map((t) => {
          const isTurnOpen = expandedTurns[t.turn] ?? t.turn === data.turns[data.turns.length - 1]?.turn;
          const filteredRecords = selectedLane === 'all' ? t.records : t.records.filter((r) => r.lane === selectedLane);

          if (filteredRecords.length === 0) return null;

          return (
            <div key={t.turn} className="mb-3 rounded-lg border bg-card/40 shadow-sm overflow-hidden">
              {/* Turn Header */}
              <div
                className="flex items-center justify-between border-b bg-muted/30 px-3 py-2 cursor-pointer hover:bg-muted/50 transition-colors"
                onClick={() => toggleTurn(t.turn)}
              >
                <div className="flex items-center gap-2">
                  {isTurnOpen ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
                  <span className="font-semibold text-xs">Turn #{t.turn}</span>
                  <Badge variant="outline" className="text-[10px] py-0 px-1.5">
                    {filteredRecords.length} records
                  </Badge>
                </div>
                <span className="text-[11px] text-muted-foreground">
                  {new Date(t.started_at).toLocaleTimeString()}
                </span>
              </div>

              {/* Turn Records */}
              {isTurnOpen && (
                <div className="divide-y divide-border/50">
                  {filteredRecords.map((r) => {
                    const isOpen = expandedRecords[r.record_id] ?? false;
                    const isAppr = r.kind === 'approval';

                    return (
                      <div key={r.record_id} className="p-2.5 text-xs hover:bg-muted/20 transition-colors">
                        <div className="flex items-start justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="font-mono text-muted-foreground text-[11px]">#{r.index}</span>

                            {r.lane === 0 && (
                              <Badge className="bg-blue-600 hover:bg-blue-700 text-white text-[10px] py-0 px-1.5 gap-1">
                                <User className="size-2.5" /> USER
                              </Badge>
                            )}
                            {r.lane === 1 && (
                              <Badge className="bg-purple-600 hover:bg-purple-700 text-white text-[10px] py-0 px-1.5 gap-1">
                                <Cpu className="size-2.5" /> ASSISTANT
                              </Badge>
                            )}
                            {r.lane === 2 && !isAppr && (
                              <Badge className="bg-amber-600 hover:bg-amber-700 text-white text-[10px] py-0 px-1.5 gap-1">
                                <Wrench className="size-2.5" /> TOOL
                              </Badge>
                            )}
                            {isAppr && (
                              <Badge className="bg-rose-600 hover:bg-rose-700 text-white text-[10px] py-0 px-1.5 gap-1">
                                <ShieldAlert className="size-2.5" /> APPROVAL
                              </Badge>
                            )}

                            <span className="font-medium truncate max-w-[200px]" title={r.title}>
                              {r.title}
                            </span>
                          </div>

                          <div className="flex items-center gap-2">
                            {r.duration_ms > 0 && (
                              <span className="font-mono text-[10px] text-muted-foreground">
                                {r.duration_ms}ms
                              </span>
                            )}
                            {r.details.exit_code != null && (
                              <Badge variant={r.details.exit_code === 0 ? 'outline' : 'destructive'} className="text-[10px] py-0 px-1">
                                exit: {r.details.exit_code}
                              </Badge>
                            )}
                            <Button
                              variant="ghost"
                              size="icon"
                              className="size-5 text-muted-foreground hover:text-foreground"
                              onClick={() => toggleRecord(r.record_id)}
                            >
                              {isOpen ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
                            </Button>
                          </div>
                        </div>

                        {/* Summary Line */}
                        <div
                          className="mt-1 text-muted-foreground truncate cursor-pointer hover:text-foreground"
                          onClick={() => toggleRecord(r.record_id)}
                        >
                          {r.summary}
                        </div>

                        {/* Approval Action Banner */}
                        {isAppr && r.approval_status === 'pending' && (
                          <div className="mt-2 rounded border border-rose-500/40 bg-rose-500/10 p-2 text-xs">
                            审批以聊天中的当前权限卡为准；历史轨迹不提供执行授权。
                          </div>
                        )}

                        {/* Expanded Details Drawer */}
                        {isOpen && (
                          <div className="mt-2 space-y-2 rounded border bg-muted/30 p-2 font-mono text-[11px]">
                            输入和输出载荷未存入轨迹；此处仅展示执行元数据。
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </ScrollArea>
    </div>
  );
}
