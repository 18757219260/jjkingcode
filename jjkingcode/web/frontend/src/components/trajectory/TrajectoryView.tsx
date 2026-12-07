import { useEffect, useMemo, useRef, useState } from 'react';
import { useChatStore } from '@/store/useChatStore';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Cpu,
  RotateCw,
  Search,
  ShieldAlert,
  Sparkles,
  User,
  Wrench,
  X,
} from 'lucide-react';

import type { TrajectorySnapshot } from '@/generated/protocol';
import { parseTrajectory } from '@/lib/trajectoryProtocol';
import {
  buildWaterfall,
  enrichTurns,
  formatDuration,
  toMs,
  type BadgeTone,
  type EnrichedRecord,
} from './enrichTrajectory';

export type { TrajectoryRecord, TrajectoryTurn, TrajectorySnapshot } from '@/generated/protocol';
export { formatDuration } from './enrichTrajectory';

function barColorClass(tone: BadgeTone, approvalStatus?: string | null): string {
  if (tone === 'user') return 'bg-mineral/85 hover:bg-mineral';
  if (tone === 'assistant') return 'bg-[#5c4f73]/85 hover:bg-[#5c4f73] dark:bg-[#8d7eb0]/85 dark:hover:bg-[#8d7eb0]';
  if (tone === 'approval') {
    return approvalStatus === 'granted'
      ? 'bg-agri hover:bg-agri/90'
      : 'bg-seal hover:bg-seal/90';
  }
  if (tone === 'error') return 'bg-destructive hover:bg-destructive/90';
  return 'bg-ochre/85 hover:bg-ochre';
}

function CopyButton({ text, label = '复制' }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className="h-5 gap-1 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
      onClick={(e) => {
        e.stopPropagation();
        void navigator.clipboard?.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
    >
      {copied ? <Check className="size-3 text-emerald-600" /> : <Copy className="size-3" />}
      <span>{copied ? '已复制' : label}</span>
    </Button>
  );
}

function ScrollablePayloadBox({
  title,
  text,
  mono = false,
  tone = 'default',
  maxHeightClass = 'max-h-60',
  suffix,
}: {
  title: string;
  text: string;
  mono?: boolean;
  tone?: 'default' | 'purple';
  maxHeightClass?: string;
  suffix?: string;
}) {
  const [expandedFull, setExpandedFull] = useState(false);

  const lineCount = useMemo(() => (text ? text.split('\n').length : 0), [text]);
  const charCount = text.length;
  const collapsible = lineCount > 12 || charCount > 600;
  const displayText = suffix ? `${text}\n${suffix}` : text;

  const borderTone = tone === 'purple' ? 'border-[#5c4f73]/30 dark:border-[#8d7eb0]/30' : 'border-border';
  const titleTone = tone === 'purple' ? 'text-[#5c4f73] dark:text-[#a698c7]' : 'text-muted-foreground';
  const textTone = tone === 'purple' ? 'text-muted-foreground' : 'text-foreground';

  return (
    <div className={`min-w-0 max-w-full overflow-hidden rounded border ${borderTone} bg-background/85`}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-muted/30 px-2.5 py-1">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className={`text-[11px] font-medium ${titleTone}`}>{title}</span>
          <span className="font-mono text-[10px] text-muted-foreground">
            {lineCount} 行 · {charCount.toLocaleString()} 字符
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {collapsible && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-5 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
              onClick={(e) => {
                e.stopPropagation();
                setExpandedFull((prev) => !prev);
              }}
            >
              {expandedFull ? '收起' : '展开全部'}
            </Button>
          )}
          <CopyButton text={text} />
        </div>
      </div>

      <pre
        className={`trajectory-scrollbox w-full max-w-full whitespace-pre-wrap break-words [overflow-wrap:anywhere] p-2.5 leading-relaxed ${
          mono ? 'font-mono text-[11px]' : 'font-sans text-xs'
        } ${textTone} ${expandedFull ? 'overflow-x-hidden' : `${maxHeightClass} overflow-y-auto overflow-x-hidden`}`}
      >
        {displayText}
      </pre>
    </div>
  );
}

function RecordBadge({ item }: { item: EnrichedRecord }) {
  const { badgeTone, badgeLabel } = item;
  if (badgeTone === 'user') {
    return (
      <Badge className="w-12 shrink-0 justify-center gap-1 rounded-sm bg-mineral px-1.5 py-0 text-[10px] text-white hover:bg-mineral/90">
        <User className="size-2.5" /> {badgeLabel}
      </Badge>
    );
  }
  if (badgeTone === 'assistant') {
    return (
      <Badge className="w-12 shrink-0 justify-center gap-1 rounded-sm bg-[#5c4f73] px-1.5 py-0 text-[10px] text-white hover:bg-[#5c4f73]/90 dark:bg-[#7b6c9b]">
        <Cpu className="size-2.5" /> {badgeLabel}
      </Badge>
    );
  }
  if (badgeTone === 'approval') {
    return (
      <Badge className="w-12 shrink-0 justify-center gap-1 rounded-sm bg-seal px-1.5 py-0 text-[10px] text-white hover:bg-seal/90">
        <ShieldAlert className="size-2.5" /> {badgeLabel}
      </Badge>
    );
  }
  if (badgeTone === 'error') {
    return (
      <Badge variant="destructive" className="w-12 shrink-0 justify-center gap-1 rounded-sm px-1.5 py-0 text-[10px]">
        <Wrench className="size-2.5" /> {badgeLabel}
      </Badge>
    );
  }
  if (badgeTone === 'context' || badgeTone === 'compaction' || badgeTone === 'system') {
    return (
      <Badge variant="secondary" className="w-12 shrink-0 justify-center rounded-sm px-1.5 py-0 text-[10px]">
        {badgeLabel}
      </Badge>
    );
  }
  return (
    <Badge className="w-12 shrink-0 justify-center gap-1 rounded-sm bg-ochre px-1.5 py-0 text-[10px] text-white hover:bg-ochre/90">
      <Wrench className="size-2.5" /> {badgeLabel}
    </Badge>
  );
}

export function TrajectoryView({
  embedded = false,
  focusTimestamp,
}: {
  embedded?: boolean;
  focusTimestamp?: number;
} = {}) {
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const session = useChatStore((s) => (activeSessionId ? s.sessions[activeSessionId] : undefined));
  const sessionWatch = session
    ? `${session.messages.length}:${session.state?.busy ? 1 : 0}:${session.resourceVersion}`
    : undefined;

  const query = useOwnedQuery<TrajectorySnapshot>(
    activeSessionId ? `/api/session/${encodeURIComponent(activeSessionId)}/trajectory` : null,
    {
      parse: (raw) => parseTrajectory(raw, activeSessionId),
      watch: sessionWatch,
    },
  );
  const { data, loading, error, refresh: fetchTrajectory } = query;

  const [selectedLane, setSelectedLane] = useState<'all' | 0 | 1 | 2>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [expandedTurns, setExpandedTurns] = useState<Record<number, boolean>>({});
  const [expandedRecords, setExpandedRecords] = useState<Record<string, boolean>>({});
  const [selectedRecordId, setSelectedRecordId] = useState<string | null>(null);
  const [showAllTurns, setShowAllTurns] = useState(false);

  const rowRefs = useRef<Record<string, HTMLDivElement | null>>({});

  useEffect(() => {
    setExpandedTurns({});
    setExpandedRecords({});
    setSelectedRecordId(null);
    setSelectedLane('all');
    setSearchQuery('');
    setShowAllTurns(false);
  }, [query.scope, focusTimestamp]);

  const toggleTurn = (turnNum: number) => {
    setExpandedTurns((prev) => ({ ...prev, [turnNum]: !prev[turnNum] }));
  };

  const toggleRecord = (recId: string) => {
    setExpandedRecords((prev) => ({ ...prev, [recId]: !prev[recId] }));
    setSelectedRecordId(recId);
  };

  const rawTurns = data?.turns || [];
  let matchedTurn: number | null = null;
  if (focusTimestamp !== undefined && rawTurns.length > 0) {
    const targetMs = toMs(focusTimestamp);
    let bestDiff = Infinity;
    for (const t of rawTurns) {
      const diff = Math.abs(toMs(t.started_at) - targetMs);
      if (diff <= 15_000 && diff < bestDiff) {
        bestDiff = diff;
        matchedTurn = t.turn;
      }
    }
  }

  const enrichedAllTurns = useMemo(
    () =>
      enrichTurns(
        rawTurns,
        session?.messages ?? [],
        session
          ? {
              busy: !!session.state?.busy,
              streamingContent: session.streamingContent,
              streamingThinking: session.streamingThinking,
              toolCalls: session.toolCalls,
            }
          : undefined,
      ),
    [
      rawTurns,
      session?.messages,
      session?.state?.busy,
      session?.streamingContent,
      session?.streamingThinking,
      session?.toolCalls,
    ],
  );

  if (!activeSessionId) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-sm text-muted-foreground">
        请选择或新建对话查看过程记录。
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

  const visibleTurns =
    matchedTurn !== null && !showAllTurns
      ? enrichedAllTurns.filter((et) => et.turn.turn === matchedTurn)
      : enrichedAllTurns;

  const visibleRecords = visibleTurns.flatMap((et) => et.records);
  const waterfallBars = buildWaterfall(visibleRecords);
  const needle = searchQuery.trim().toLowerCase();
  const totalDurationLabel = formatDuration(stats.total_duration_ms) || '0ms';
  const totalTokens = stats.tokens.input + stats.tokens.output;

  const focusFromWaterfall = (bar: { recordId: string; turn: number }) => {
    setSelectedLane('all');
    setSearchQuery('');
    setExpandedTurns((prev) => ({ ...prev, [bar.turn]: true }));
    setExpandedRecords((prev) => ({ ...prev, [bar.recordId]: true }));
    setSelectedRecordId(bar.recordId);
    requestAnimationFrame(() => {
      rowRefs.current[bar.recordId]?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
    });
  };

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-background text-foreground">
      {/* Top Toolbar */}
      <div className={`${embedded ? 'rounded-lg border' : 'border-b'} shrink-0 bg-card/60 px-3 py-2.5 backdrop-blur-sm`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums text-muted-foreground">
            <span
              className="inline-flex items-center gap-1"
              title="各轮次实际执行耗时累计（不含轮次间等待时间）"
            >
              <Clock className="size-3.5 text-muted-foreground" />
              <span>耗时 <strong className="font-medium text-foreground">{totalDurationLabel}</strong></span>
            </span>
            <span className="inline-flex items-center gap-1">
              <RotateCw className="size-3 text-muted-foreground" />
              <span>轮次 <strong className="font-medium text-foreground">{stats.total_turns}</strong></span>
            </span>
            <span className="inline-flex items-center gap-1">
              <Wrench className="size-3 text-muted-foreground" />
              <span>工具调用 <strong className="font-medium text-foreground">{stats.total_tool_calls}</strong></span>
            </span>
            {totalTokens > 0 && (
              <span>Token <strong className="font-medium text-foreground">{totalTokens.toLocaleString()}</strong></span>
            )}
            {stats.tokens.reasoning > 0 && (
              <span className="inline-flex items-center gap-1 font-medium text-[#5c4f73] dark:text-[#a698c7]">
                <Sparkles className="size-3" />
                思考 {stats.tokens.reasoning} Tokens
              </span>
            )}
            {stats.approvals.pending > 0 && (
              <span className="inline-flex items-center gap-1 font-medium text-destructive animate-pulse">
                <ShieldAlert className="size-3.5" />
                待确认 {stats.approvals.pending}
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2 size-3 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="筛选工具、内容…"
                aria-label="筛选执行轨迹"
                className="h-7 w-36 pr-6 pl-6 text-xs sm:w-44"
              />
              {searchQuery && (
                <button
                  type="button"
                  aria-label="清除筛选"
                  onClick={() => setSearchQuery('')}
                  className="absolute top-1/2 right-1.5 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                >
                  <X className="size-3" />
                </button>
              )}
            </div>

            <div className="flex rounded-lg border border-border/75 bg-muted/60 p-0.5 text-xs">
              <button
                type="button"
                className={`rounded-md px-2 py-0.5 transition-colors duration-150 ${selectedLane === 'all' ? 'bg-primary font-medium text-primary-foreground' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane('all')}
              >
                全部
              </button>
              <button
                type="button"
                className={`rounded-md px-2 py-0.5 transition-colors duration-150 ${selectedLane === 0 ? 'bg-mineral font-medium text-white' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane(0)}
              >
                输入
              </button>
              <button
                type="button"
                className={`rounded-md px-2 py-0.5 transition-colors duration-150 ${selectedLane === 1 ? 'bg-[#5c4f73] font-medium text-white dark:bg-[#7b6c9b]' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane(1)}
              >
                模型
              </button>
              <button
                type="button"
                className={`rounded-md px-2 py-0.5 transition-colors duration-150 ${selectedLane === 2 ? 'bg-ochre font-medium text-white' : 'text-muted-foreground hover:text-foreground'}`}
                onClick={() => setSelectedLane(2)}
              >
                工具
              </button>
            </div>
            <Button variant="ghost" size="icon" className="size-7" onClick={fetchTrajectory} disabled={loading} title="刷新轨迹">
              <RotateCw className={`size-3.5 ${loading ? 'animate-spin' : ''}`} />
            </Button>
          </div>
        </div>

        {/* 3-Lane Proportional Chronological Waterfall */}
        <div className="mt-2 space-y-1 rounded border bg-background/80 p-2 font-mono text-[11px]">
          {([
            [0, 'Input'],
            [1, 'Model'],
            [2, 'Tools'],
          ] as const).map(([lane, label]) => {
            const bars = waterfallBars.filter((b) => b.lane === lane);
            return (
              <div key={lane} className="grid grid-cols-12 items-center gap-1.5">
                <span className="col-span-2 font-semibold text-muted-foreground sm:col-span-1">{label}</span>
                <div className="relative col-span-10 h-4 overflow-hidden rounded bg-muted/40 sm:col-span-11">
                  {bars.map((bar) => {
                    const isSelected = selectedRecordId === bar.recordId;
                    const rec = visibleRecords.find((er) => er.record.record_id === bar.recordId);
                    return (
                      <button
                        key={bar.recordId}
                        type="button"
                        data-waterfall-id={bar.recordId}
                        title={bar.tooltip}
                        aria-label={bar.tooltip}
                        onClick={() => focusFromWaterfall(bar)}
                        style={{ left: `${bar.leftPct}%`, width: `${bar.widthPct}%` }}
                        className={`absolute top-0.5 bottom-0.5 rounded-xs transition-opacity ${barColorClass(
                          bar.tone,
                          rec?.record.approval_status,
                        )} ${isSelected ? 'ring-1 ring-foreground ring-offset-1' : 'opacity-90 hover:opacity-100'}`}
                      />
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>

        {matchedTurn !== null && (
          <div className="mt-2 flex items-center justify-between text-xs text-muted-foreground">
            <span>{showAllTurns ? '显示全部轮次' : `当前任务 · 第 ${matchedTurn} 轮`}</span>
            <Button type="button" size="sm" variant="ghost" className="h-6 px-2 text-xs" onClick={() => setShowAllTurns((v) => !v)}>
              {showAllTurns ? '仅看当前轮次' : '查看全部轮次'}
            </Button>
          </div>
        )}
      </div>

      {/* Event Record List */}
      <div className={`trajectory-scrollbox min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden ${embedded ? 'mt-2.5 pr-1' : 'p-3'}`}>
        {loading && !data && (
          <div className="flex h-32 items-center justify-center text-xs text-muted-foreground">加载中…</div>
        )}
        {error && (
          <div className="m-2 rounded border border-destructive/50 bg-destructive/10 p-3 text-xs text-destructive">
            {error}
          </div>
        )}
        {data?.recording_error && (
          <div className="mb-2 rounded border p-3 text-xs text-muted-foreground">
            部分历史记录已省略。
          </div>
        )}
        {visibleTurns.map((et) => {
          const t = et.turn;
          const defaultOpen = matchedTurn === t.turn || t.turn === visibleTurns[visibleTurns.length - 1]?.turn.turn;
          const isTurnOpen = needle ? true : (expandedTurns[t.turn] ?? defaultOpen);
          const filteredRecords = et.records.filter((item) => {
            if (selectedLane !== 'all' && item.record.lane !== selectedLane) return false;
            if (needle && !item.searchHaystack.includes(needle)) return false;
            return true;
          });
          if (filteredRecords.length === 0) return null;
          const turnDur = formatDuration(et.durationMs);

          return (
            <div key={t.turn} className="mb-2.5 w-full min-w-0 overflow-hidden rounded-lg border bg-card/40 shadow-2xs">
              <div
                className="flex cursor-pointer items-center justify-between gap-2 border-b bg-muted/30 px-3 py-1.5 transition-colors hover:bg-muted/50"
                onClick={() => toggleTurn(t.turn)}
              >
                <div className="flex min-w-0 items-center gap-2">
                  {isTurnOpen ? <ChevronDown className="size-3.5 shrink-0" /> : <ChevronRight className="size-3.5 shrink-0" />}
                  <span className="shrink-0 text-xs font-semibold">第 {t.turn} 轮</span>
                  <Badge variant="outline" className="shrink-0 px-1.5 py-0 text-[10px]">
                    {filteredRecords.length} 条
                  </Badge>
                  {turnDur && (
                    <span className="truncate font-mono text-[11px] text-muted-foreground">{turnDur}</span>
                  )}
                </div>
                <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
                  {new Date(toMs(t.started_at)).toLocaleTimeString()}
                </span>
              </div>

              {isTurnOpen && (
                <div className="min-w-0 divide-y divide-border/50">
                  {filteredRecords.map((item) => {
                    const r = item.record;
                    const isOpen = expandedRecords[r.record_id] ?? false;
                    const isSelected = selectedRecordId === r.record_id;
                    const isAppr = r.kind === 'approval';
                    const dur = formatDuration(r.duration_ms);
                    const stepTokens = (r.metrics?.input_tokens ?? 0) + (r.metrics?.output_tokens ?? 0);
                    const legacyTruncationSuffix =
                      item.toolOutput &&
                      item.traceOutputChars != null &&
                      item.toolOutput.length < item.traceOutputChars &&
                      !item.toolOutput.includes('已截断') &&
                      !item.toolOutput.includes('truncated')
                        ? `[... 已截断，仅保留前 ${item.toolOutput.length.toLocaleString()} / ${item.traceOutputChars.toLocaleString()} 字符]`
                        : undefined;

                    return (
                      <div
                        key={r.record_id}
                        ref={(el) => { rowRefs.current[r.record_id] = el; }}
                        className={`min-w-0 max-w-full overflow-hidden px-2.5 py-1.5 text-xs transition-colors ${isSelected ? 'bg-muted/35' : 'hover:bg-muted/20'}`}
                      >
                        <div
                          className="flex min-w-0 cursor-pointer items-center gap-2"
                          onClick={() => toggleRecord(r.record_id)}
                        >
                          <span className="w-6 shrink-0 font-mono text-[11px] text-muted-foreground">#{r.index}</span>
                          <RecordBadge item={item} />

                          {/* Dense single-line ReAct summary */}
                          <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden">
                            {r.kind === 'tool' ? (
                              <>
                                <span className="shrink-0 font-mono font-semibold text-foreground">
                                  {item.toolName}
                                </span>
                                {item.toolInputPreview ? (
                                  <span className="min-w-0 truncate font-mono text-[11px] text-muted-foreground">
                                    {item.toolInputPreview}
                                  </span>
                                ) : (
                                  item.cleanSummary && (
                                    <span className="min-w-0 truncate text-[11px] text-muted-foreground">
                                      {item.cleanSummary}
                                    </span>
                                  )
                                )}
                                {item.toolOutputPreview && (
                                  <>
                                    <span className="shrink-0 text-muted-foreground/70">→</span>
                                    <span className="min-w-0 truncate text-[11px] text-foreground/80">
                                      {item.toolOutputPreview}
                                    </span>
                                  </>
                                )}
                              </>
                            ) : (
                              <>
                                {item.inlineTag && (
                                  <Badge variant="outline" className="shrink-0 rounded-sm px-1 py-0 text-[10px] text-[#5c4f73] dark:text-[#a698c7]">
                                    {item.inlineTag}
                                  </Badge>
                                )}
                                <span className="min-w-0 truncate text-foreground/90">
                                  {item.inlineText}
                                </span>
                              </>
                            )}
                          </div>

                          <div className="flex shrink-0 items-center gap-1.5">
                            {stepTokens > 0 && (
                              <span className="hidden font-mono text-[10px] text-muted-foreground sm:inline">
                                {stepTokens.toLocaleString()} tok
                              </span>
                            )}
                            {dur && (
                              <span className="font-mono text-[11px] text-muted-foreground">
                                {dur}
                              </span>
                            )}
                            {r.details.exit_code != null && (
                              <Badge variant={r.details.exit_code === 0 ? 'outline' : 'destructive'} className="px-1 py-0 text-[10px]">
                                退出 {r.details.exit_code}
                              </Badge>
                            )}
                            <span className="text-muted-foreground">
                              {isOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                            </span>
                          </div>
                        </div>

                        {isAppr && r.approval_status === 'pending' && (
                          <div className="mt-1.5 rounded border border-seal/40 bg-seal/8 p-2 text-xs">
                            请在对话中确认此操作。
                          </div>
                        )}

                        {isOpen && (
                          <div className="mt-2 min-w-0 max-w-full space-y-2 overflow-hidden rounded-md border bg-muted/25 p-2.5 text-xs">
                            {r.kind === 'user' && (
                              <ScrollablePayloadBox
                                title="用户输入"
                                text={item.fullText || item.inlineText}
                              />
                            )}

                            {r.kind === 'message' && (
                              <>
                                {item.fullThinking && (
                                  <ScrollablePayloadBox
                                    title="思考过程"
                                    text={item.fullThinking}
                                    tone="purple"
                                  />
                                )}
                                {item.fullText && (
                                  <ScrollablePayloadBox
                                    title="回复内容"
                                    text={item.fullText}
                                  />
                                )}
                                {!item.fullThinking && !item.fullText && (
                                  <div className="text-foreground break-words [overflow-wrap:anywhere]">{item.inlineText}</div>
                                )}
                              </>
                            )}

                            {r.kind === 'tool' && (
                              <>
                                {item.toolInputs !== undefined && (
                                  <ScrollablePayloadBox
                                    title="输入参数 (JSON)"
                                    text={JSON.stringify(item.toolInputs, null, 2)}
                                    mono
                                    maxHeightClass="max-h-48"
                                  />
                                )}
                                {item.toolOutput !== undefined && item.toolOutput !== '' ? (
                                  <ScrollablePayloadBox
                                    title="输出结果"
                                    text={item.toolOutput}
                                    mono
                                    maxHeightClass="max-h-72"
                                    suffix={legacyTruncationSuffix}
                                  />
                                ) : (
                                  item.toolInputs === undefined && (
                                    <div className="text-foreground break-words [overflow-wrap:anywhere]">{item.cleanSummary || item.toolName}</div>
                                  )
                                )}
                              </>
                            )}

                            {r.kind !== 'user' && r.kind !== 'message' && r.kind !== 'tool' && (
                              <div className="text-foreground break-words [overflow-wrap:anywhere]">
                                {item.cleanSummary || item.inlineText}
                              </div>
                            )}

                            <div className="flex flex-wrap gap-x-3 gap-y-1 border-t border-border/50 pt-1.5 font-mono text-[11px] text-muted-foreground">
                              <span>轮次 #{r.turn}.{r.step}</span>
                              {dur && <span>耗时 {dur}</span>}
                              {r.metrics?.ttft_ms != null && r.metrics.ttft_ms > 0 && (
                                <span>首字 {formatDuration(r.metrics.ttft_ms)}</span>
                              )}
                              {r.details.exit_code != null && <span>退出码 {r.details.exit_code}</span>}
                              {r.approval_status && <span>确认：{r.approval_status}</span>}
                              {r.metrics?.input_tokens != null && <span>输入 {r.metrics.input_tokens}</span>}
                              {r.metrics?.output_tokens != null && <span>输出 {r.metrics.output_tokens}</span>}
                              {r.metrics?.reasoning_tokens != null && r.metrics.reasoning_tokens > 0 && (
                                <span>思考 {r.metrics.reasoning_tokens}</span>
                              )}
                            </div>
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
      </div>
    </div>
  );
}
