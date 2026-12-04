import type { TrajectoryRecord, TrajectoryTurn, ToolCallView } from '@/generated/protocol';
import type { ChatMessage } from '@/store/chatReducer';

export type BadgeTone =
  | 'user'
  | 'assistant'
  | 'tool'
  | 'error'
  | 'approval'
  | 'system'
  | 'context'
  | 'compaction';

export interface EnrichedRecord {
  record: TrajectoryRecord;
  badgeLabel: string;
  badgeTone: BadgeTone;
  toolName?: string;
  inlineText: string;
  inlineTag?: string;
  toolInputPreview?: string;
  toolOutputPreview?: string;
  fullText?: string;
  fullThinking?: string;
  toolInputs?: Record<string, unknown>;
  toolOutput?: string;
  traceOutputChars?: number;
  cleanSummary: string;
  searchHaystack: string;
}

export interface EnrichedTurn {
  turn: TrajectoryTurn;
  records: EnrichedRecord[];
  durationMs: number;
}

export interface WaterfallBar {
  recordId: string;
  index: number;
  turn: number;
  lane: 0 | 1 | 2;
  leftPct: number;
  widthPct: number;
  tone: BadgeTone;
  tooltip: string;
  label: string;
}

export interface LiveChatOverlay {
  busy: boolean;
  streamingContent: string;
  streamingThinking: string;
  toolCalls: ToolCallView[];
}

interface ChatStep {
  content: string;
  thinking: string;
  toolCalls: ToolCallView[];
}

interface ChatTurn {
  userText: string;
  createdAtMs: number | null;
  steps: ChatStep[];
  allToolCalls: ToolCallView[];
}

const TOOL_STATUS_ZH: Record<string, string> = {
  success: '成功',
  error: '失败',
  denied: '已拒绝',
  not_executed: '未执行',
  pending_approval: '待确认',
  unknown: '未知',
};

export function toMs(ts: number): number {
  return ts < 1e11 ? ts * 1000 : ts;
}

export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return '';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(2)}s`;
  const totalSec = Math.round(ms / 1000);
  const hours = Math.floor(totalSec / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  if (hours > 0) {
    return secs > 0 ? `${hours}h ${mins}m ${secs}s` : mins > 0 ? `${hours}h ${mins}m` : `${hours}h`;
  }
  return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
}

export function collapseLine(text: string, maxLen = 160): string {
  const collapsed = text.replace(/\s+/g, ' ').trim();
  if (!collapsed) return '';
  return collapsed.length > maxLen ? `${collapsed.slice(0, maxLen - 1)}…` : collapsed;
}

export function compactJson(value: unknown, maxLen = 140): string {
  if (!value || (typeof value === 'object' && Object.keys(value as Record<string, unknown>).length === 0)) {
    return '';
  }
  try {
    const raw = JSON.stringify(value);
    if (!raw || raw === '{}') return '';
    return raw.length > maxLen ? `${raw.slice(0, maxLen - 1)}…` : raw;
  } catch {
    return '';
  }
}

export function formatCleanSummary(raw: string, record: TrajectoryRecord): string {
  const cleaned = raw.replace(/\s*\(payload omitted\)/gi, '').trim();
  if (!cleaned || /^payload omitted$/i.test(cleaned)) {
    if (record.kind === 'context') return '模型请求';
    if (record.kind === 'compaction') return '上下文压缩';
    return '';
  }
  const toolMatch = /^([a-z_]+);\s*(\d+)\s*chars$/i.exec(cleaned);
  if (toolMatch) {
    const statusLabel = TOOL_STATUS_ZH[toolMatch[1].toLowerCase()] ?? toolMatch[1];
    return `${statusLabel} · ${toolMatch[2]} 字符`;
  }
  const charsMatch = /^(\d+)\s*chars$/i.exec(cleaned);
  if (charsMatch) {
    return `${charsMatch[1]} 字符`;
  }
  return cleaned;
}

export function extractChatTurns(
  messages: ChatMessage[],
  live?: LiveChatOverlay,
): ChatTurn[] {
  const turns: ChatTurn[] = [];
  let current: ChatTurn | null = null;

  const flushCurrent = () => {
    if (!current) return;
    const isSlashOnly =
      current.userText.trim().startsWith('/') &&
      current.steps.length === 0 &&
      current.allToolCalls.length === 0;
    if (!isSlashOnly) {
      turns.push(current);
    }
    current = null;
  };

  for (const msg of messages) {
    if (msg.role === 'system') continue;
    if (msg.role === 'user') {
      flushCurrent();
      current = {
        userText: msg.content ?? '',
        createdAtMs: msg.created_at != null ? toMs(msg.created_at) : null,
        steps: [],
        allToolCalls: [],
      };
      continue;
    }

    if (msg.role === 'assistant') {
      if (!current) {
        current = {
          userText: '',
          createdAtMs: msg.created_at != null ? toMs(msg.created_at) : null,
          steps: [],
          allToolCalls: [],
        };
      }
      const content = msg.content ?? '';
      const thinking = msg.thinking ?? '';
      const msgTools = Array.isArray(msg.tool_calls) ? msg.tool_calls : [];
      const prev = current.steps[current.steps.length - 1];

      // web/api.py flushes assistant text (_flush_step_text) before tool_calls
      // (_flush_step_tools) for the same model step when both are produced.
      if (
        prev &&
        prev.content.trim() !== '' &&
        prev.toolCalls.length === 0 &&
        content.trim() === '' &&
        msgTools.length > 0
      ) {
        if (!prev.thinking && thinking) {
          prev.thinking = thinking;
        }
        prev.toolCalls = [...msgTools];
        current.allToolCalls.push(...msgTools);
      } else {
        current.steps.push({
          content,
          thinking,
          toolCalls: [...msgTools],
        });
        if (msgTools.length > 0) {
          current.allToolCalls.push(...msgTools);
        }
      }
    }
  }
  flushCurrent();

  if (live?.busy && turns.length > 0) {
    const last = turns[turns.length - 1];
    const knownIds = new Set(last.allToolCalls.map((tc) => tc.tool_call_id));
    const unseenTools = live.toolCalls.filter((tc) => !knownIds.has(tc.tool_call_id));
    if (unseenTools.length > 0) {
      last.allToolCalls.push(...unseenTools);
    }
    if (live.streamingContent.trim() || live.streamingThinking.trim() || unseenTools.length > 0) {
      last.steps.push({
        content: live.streamingContent,
        thinking: live.streamingThinking,
        toolCalls: unseenTools,
      });
    }
  }

  return turns;
}

function isDirectScriptTurn(turn: TrajectoryTurn): boolean {
  const userRec = turn.records.find((r) => r.kind === 'user');
  const hasMessage = turn.records.some((r) => r.kind === 'message');
  return Boolean(userRec && /^0\s*chars\b/i.test(userRec.summary) && !hasMessage);
}

function alignPromptTurns(
  turns: TrajectoryTurn[],
  chatTurns: ChatTurn[],
): Map<number, ChatTurn> {
  const mapping = new Map<number, ChatTurn>();
  const promptTurns = turns.filter((t) => !isDirectScriptTurn(t));
  if (promptTurns.length === 0 || chatTurns.length === 0) {
    return mapping;
  }

  if (promptTurns.length === chatTurns.length) {
    for (let i = 0; i < promptTurns.length; i++) {
      mapping.set(promptTurns[i].turn, chatTurns[i]);
    }
    return mapping;
  }

  // Monotonic timestamp matching within ±30s when counts differ (e.g. slash or skipped turns)
  let nextChatIdx = 0;
  for (const pt of promptTurns) {
    const ptMs = toMs(pt.started_at);
    let bestIdx = -1;
    let bestDiff = 30_000;
    for (let c = nextChatIdx; c < chatTurns.length; c++) {
      const cMs = chatTurns[c].createdAtMs;
      if (cMs == null) continue;
      const diff = Math.abs(cMs - ptMs);
      if (diff <= bestDiff) {
        bestDiff = diff;
        bestIdx = c;
      }
    }
    if (bestIdx >= 0) {
      mapping.set(pt.turn, chatTurns[bestIdx]);
      nextChatIdx = bestIdx + 1;
    }
  }

  // Tail fallback if timestamps were absent on chat turns
  if (mapping.size === 0) {
    const count = Math.min(promptTurns.length, chatTurns.length);
    const pStart = promptTurns.length - count;
    const cStart = chatTurns.length - count;
    for (let i = 0; i < count; i++) {
      mapping.set(promptTurns[pStart + i].turn, chatTurns[cStart + i]);
    }
  }

  return mapping;
}

function badgeMeta(r: TrajectoryRecord): { label: string; tone: BadgeTone } {
  if (r.kind === 'approval') return { label: '确认', tone: 'approval' };
  if (r.kind === 'compaction') return { label: '压缩', tone: 'compaction' };
  if (r.kind === 'context') return { label: '上下文', tone: 'context' };
  if (r.kind === 'system') return { label: '系统', tone: 'system' };
  if (r.lane === 0 || r.kind === 'user') return { label: '用户', tone: 'user' };
  if (r.lane === 1 || r.kind === 'message') return { label: '助手', tone: 'assistant' };
  return { label: '工具', tone: r.is_error ? 'error' : 'tool' };
}

export function enrichTurns(
  turns: TrajectoryTurn[],
  messages: ChatMessage[],
  live?: LiveChatOverlay,
): EnrichedTurn[] {
  const chatTurns = extractChatTurns(messages, live);
  const turnMap = alignPromptTurns(turns, chatTurns);

  return turns.map((turn) => {
    const matchedChat = turnMap.get(turn.turn);
    let stepCursor = 0;
    const usedToolIndices = new Set<number>();

    const records: EnrichedRecord[] = turn.records.map((r) => {
      const cleanSummary = formatCleanSummary(r.summary, r);
      const { label: badgeLabel, tone: badgeTone } = badgeMeta(r);

      if (r.kind === 'user') {
        const userText = matchedChat?.userText?.trim() ? matchedChat.userText : undefined;
        const inlineText = userText
          ? collapseLine(userText, 200)
          : (r.title !== 'User Message' ? r.title : cleanSummary || '用户输入');
        const haystack = [userText ?? '', inlineText, r.title].join(' ').toLowerCase();
        return {
          record: r,
          badgeLabel,
          badgeTone,
          inlineText,
          fullText: userText,
          cleanSummary: userText ? `${userText.length} 字符` : cleanSummary,
          searchHaystack: haystack,
        };
      }

      if (r.kind === 'message') {
        const step = matchedChat?.steps[stepCursor];
        stepCursor += 1;
        const fullText = step?.content?.trim() ? step.content : undefined;
        const fullThinking = step?.thinking?.trim() ? step.thinking : undefined;

        let inlineText = '';
        let inlineTag: string | undefined;

        if (fullText) {
          inlineText = collapseLine(fullText, 200);
        } else if (fullThinking) {
          inlineText = collapseLine(fullThinking, 200);
          inlineTag = '思考';
        } else if (step && step.toolCalls.length > 0) {
          inlineText = `调用 ${step.toolCalls.map((tc) => tc.name).join('、')}`;
        } else if (r.title !== 'Assistant Response') {
          inlineText = r.title;
        } else if (
          r.metrics &&
          ((r.metrics.input_tokens ?? 0) > 0 || (r.metrics.output_tokens ?? 0) > 0)
        ) {
          inlineText = `输入 ${r.metrics.input_tokens ?? 0} · 输出 ${r.metrics.output_tokens ?? 0} Tokens`;
        } else {
          inlineText = cleanSummary || '助手响应';
        }

        const haystack = [fullText ?? '', fullThinking ?? '', inlineText, r.title].join(' ').toLowerCase();
        return {
          record: r,
          badgeLabel,
          badgeTone,
          inlineText,
          inlineTag,
          fullText,
          fullThinking,
          cleanSummary,
          searchHaystack: haystack,
        };
      }

      if (r.kind === 'tool') {
        const toolName = r.title.replace(/^Tool(?:Call|Result):\s*/, '') || r.title;
        let matchedTool: ToolCallView | undefined;
        if (matchedChat) {
          const idx = matchedChat.allToolCalls.findIndex(
            (tc, pos) => !usedToolIndices.has(pos) && tc.name === toolName,
          );
          if (idx >= 0) {
            usedToolIndices.add(idx);
            matchedTool = matchedChat.allToolCalls[idx];
          }
        }

        const toolInputs = matchedTool?.inputs;
        const toolOutput = matchedTool?.result;
        const charsMatch = /(\d+)\s*chars/i.exec(r.summary);
        const traceOutputChars = charsMatch ? Number(charsMatch[1]) : undefined;
        const toolInputPreview = matchedTool ? compactJson(matchedTool.inputs, 140) : undefined;
        const toolOutputPreview = matchedTool && matchedTool.result
          ? collapseLine(matchedTool.result, 160)
          : undefined;
        const inlineText = toolName;
        const haystack = [
          toolName,
          toolInputPreview ?? '',
          toolOutput ?? '',
          cleanSummary,
        ].join(' ').toLowerCase();

        return {
          record: r,
          badgeLabel,
          badgeTone,
          toolName,
          inlineText,
          toolInputPreview,
          toolOutputPreview,
          toolInputs,
          toolOutput,
          traceOutputChars,
          cleanSummary,
          searchHaystack: haystack,
        };
      }

      if (r.kind === 'approval') {
        const toolName = r.title.replace(/^ApprovalRequired:\s*/, '');
        const inlineText = toolName && toolName !== r.title ? `待确认：${toolName}` : r.title;
        return {
          record: r,
          badgeLabel,
          badgeTone,
          toolName: toolName || undefined,
          inlineText,
          cleanSummary,
          searchHaystack: `${inlineText} ${cleanSummary}`.toLowerCase(),
        };
      }

      const inlineText = r.title || cleanSummary;
      return {
        record: r,
        badgeLabel,
        badgeTone,
        inlineText,
        cleanSummary,
        searchHaystack: `${inlineText} ${cleanSummary}`.toLowerCase(),
      };
    });

    const durationMs = Math.max(0, toMs(turn.completed_at) - toMs(turn.started_at));
    return { turn, records, durationMs };
  });
}

export function buildWaterfall(records: EnrichedRecord[]): WaterfallBar[] {
  if (records.length === 0) return [];
  const weights = records.map((er) =>
    Math.max(1, Math.log10(Math.max(10, er.record.duration_ms || 0))),
  );
  const totalWeight = weights.reduce((sum, w) => sum + w, 0) || 1;
  let cursor = 0;

  return records.map((er, i) => {
    const rawPct = (weights[i] / totalWeight) * 100;
    const leftPct = cursor;
    const widthPct = i === records.length - 1 ? Math.max(1.5, 100 - leftPct) : Math.max(1.5, rawPct);
    cursor = Math.min(100, leftPct + rawPct);

    const dur = formatDuration(er.record.duration_ms);
    const titleLabel = er.toolName || er.badgeLabel;
    const preview = er.toolInputPreview || er.inlineText;
    const tooltip = [
      `#${er.record.index} ${titleLabel}`,
      dur ? `(${dur})` : '',
      preview ? `: ${preview}` : '',
    ].filter(Boolean).join(' ');

    return {
      recordId: er.record.record_id,
      index: er.record.index,
      turn: er.record.turn,
      lane: er.record.lane,
      leftPct,
      widthPct: Math.min(widthPct, 100 - leftPct),
      tone: er.badgeTone,
      tooltip,
      label: er.toolName
        ? `#${er.record.index} ${er.toolName}${dur ? ` · ${dur}` : ''}`
        : `#${er.record.index}${er.record.metrics?.reasoning_tokens ? ` 💭${er.record.metrics.reasoning_tokens}` : ''}`,
    };
  });
}
