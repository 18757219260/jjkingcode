import { memo, useState } from 'react';
import { ArrowRightCircle, Check, Copy, Terminal, Undo2 } from 'lucide-react';
import type { TurnDoneData } from '@/generated/protocol';
import { useChatStore, type ChatMessage as Message } from '@/store/useChatStore';
import { useSessionStore } from '@/store/useSessionStore';
import { parsePersistedMessageId } from '@/lib/rollback';
import { ThinkingBlock } from './ThinkingBlock';
import { MarkdownContent } from './MarkdownContent';
import { ToolCallCard } from './ToolCallCard';
import { Button } from '@/components/ui/button';

const HANDOFF_RE = /<!--\s*HANDOFF_SUMMARY_START\s*-->([\s\S]*?)<!--\s*HANDOFF_SUMMARY_END\s*-->/;

function extractHandoffSummary(content: string): { display: string; handoff: string | null } {
  const match = HANDOFF_RE.exec(content);
  if (!match) return { display: content, handoff: null };
  const handoff = match[1].trim();
  const display = content.replace(/<!--\s*HANDOFF_SUMMARY_(?:START|END)\s*-->/g, '').trim();
  return { display, handoff: handoff || null };
}

function TokenUsage({ usage }: { usage: TurnDoneData }) {
  const uncached = usage.input_tokens ?? 0;
  const read = usage.cache_read_tokens ?? 0;
  const write = usage.cache_write_tokens ?? 0;
  const input = uncached + read + write;
  const output = usage.output_tokens ?? 0;
  const rows: [string, number][] = [['累计输入', input], ['未缓存输入', uncached], ['缓存读取', read]];
  if (write) rows.push(['缓存写入', write]);
  if (usage.image_tokens) rows.push(['其中：图片输入', usage.image_tokens]);
  if (usage.audio_tokens) rows.push(['其中：音频输入', usage.audio_tokens]);
  rows.push(['累计输出', output]);
  if (usage.model_responses != null) rows.push(['主模型完成响应（次）', usage.model_responses]);

  return (
    <details className="min-w-0 tabular-nums" data-message-usage>
      <summary className="cursor-pointer leading-6 hover:text-foreground">
        本轮 {(input + output).toLocaleString()} Token
        {input > 0 && ` · 缓存命中 ${(100 * read / input).toFixed(2)}%`}
      </summary>
      <dl className="mt-2 grid grid-cols-[auto_auto] gap-x-6 gap-y-1">
        {rows.map(([label, value]) => (
          <div className="contents" key={label}>
            <dt>{label}</dt><dd className="text-right">{value.toLocaleString()}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-1 max-w-xs">按本轮主模型响应累计，含重复上下文。媒体明细仅展示已上报部分，已含在输入中。</p>
    </details>
  );
}

export const ChatMessage = memo(function ChatMessage({
  message,
  isStreaming = false,
  continuation = false,
  showThinking = true,
  canRollback = false,
  onRollback,
  commandLabel,
}: {
  message: Message;
  isStreaming?: boolean;
  continuation?: boolean;
  showThinking?: boolean;
  canRollback?: boolean;
  onRollback?: (message: Message) => void;
  /** Set when this message is the output of a slash command, e.g. "/model". */
  commandLabel?: string;
}) {
  const [copied, setCopied] = useState(false);
  const [handingOff, setHandingOff] = useState(false);
  const { display: displayContent, handoff } = extractHandoffSummary(message.content);
  const hasContent = displayContent.trim().length > 0;
  const copyContent = async () => {
    try { await navigator.clipboard.writeText(displayContent); setCopied(true); setTimeout(() => setCopied(false), 2000); }
    catch { setCopied(false); }
  };
  const startHandoffSession = async () => {
    if (!handoff || handingOff) return;
    setHandingOff(true);
    try {
      const createdId = await useSessionStore.getState().createSession('交接续接对话');
      if (createdId) {
        useSessionStore.getState().setActiveSessionId(createdId);
        useChatStore.getState().connectSession(createdId);
        useChatStore.getState().setDraft(
          `以下是上一会话的交接摘要，请在此基础上继续推进：\n\n${handoff}`,
        );
      }
    } finally {
      setHandingOff(false);
    }
  };
  if (message.role === 'user') {
    const rollbackable = Boolean(onRollback) && parsePersistedMessageId(message.id) !== null;
    return (
      <article className="msg user group/msg ml-auto max-w-[82%] space-y-1" data-message-id={message.id}>
        <div className="bubble whitespace-pre-wrap break-words rounded-2xl rounded-br-sm border border-border/80 bg-secondary/90 px-4 py-2.5 text-base leading-relaxed text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.03)]">{message.content}</div>
        {(hasContent || rollbackable) && (
          <div className="flex items-center justify-end gap-0.5 text-muted-foreground transition-opacity duration-150 md:opacity-0 md:group-hover/msg:opacity-100 md:group-focus-within/msg:opacity-100">
            {hasContent && (
              <Button variant="ghost" size="icon-xs" className="text-muted-foreground hover:text-foreground" aria-label="复制消息" title="复制消息" onClick={copyContent}>
                {copied ? <Check className="text-agri" /> : <Copy />}
              </Button>
            )}
            {rollbackable && (
              <Button
                variant="ghost"
                size="icon-xs"
                className="text-muted-foreground hover:text-foreground"
                disabled={!canRollback}
                aria-label="回滚到此消息"
                title={canRollback ? '回滚到此消息' : '任务运行中，暂不可回滚'}
                onClick={() => onRollback?.(message)}
              >
                <Undo2 />
              </Button>
            )}
          </div>
        )}
      </article>
    );
  }
  if (commandLabel && hasContent) {
    return <article className="msg assistant group/msg min-w-0 space-y-1.5" data-message-id={message.id} data-command-output={commandLabel}>
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Terminal className="size-3.5" />
        <span>命令输出</span>
        <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground/80">{commandLabel}</span>
      </div>
      <div className="bubble command-output overflow-x-auto rounded-lg border border-border/80 bg-card px-4 py-3 shadow-[0_1px_2px_rgba(25,24,21,0.03)]">
        <MarkdownContent content={message.content} compact />
      </div>
      <div className="flex items-center gap-2 text-xs text-muted-foreground transition-opacity duration-150 md:opacity-0 md:group-hover/msg:opacity-100 md:group-focus-within/msg:opacity-100">
        <Button variant="ghost" size="icon-xs" className="text-muted-foreground hover:text-foreground" aria-label="复制回复" title="复制回复" onClick={copyContent}>
          {copied ? <Check className="text-agri" /> : <Copy />}
        </Button>
      </div>
    </article>;
  }
  return <article className={`msg assistant group/msg min-w-0 space-y-2${continuation ? ' -mt-4' : ''}`} data-message-id={message.id}>
    {!continuation && message.role === 'system' && <div className="text-xs font-medium text-muted-foreground">系统</div>}
    {showThinking && message.thinking && <ThinkingBlock thinking={message.thinking} isStreaming={isStreaming} />}
    {message.tool_calls.map((tool) => <ToolCallCard key={tool.tool_call_id} tool={tool} />)}
    {hasContent && <div className="bubble"><MarkdownContent content={displayContent} /></div>}
    {!isStreaming && handoff && (
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-seal/30 bg-seal/[0.04] px-3.5 py-2.5 text-xs">
        <span className="text-foreground/85">已生成结构化交接摘要，可直接开启新会话继续工作。</span>
        <Button
          type="button"
          size="sm"
          disabled={handingOff}
          className="ink-primary-btn h-7 gap-1.5 text-xs"
          onClick={() => void startHandoffSession()}
        >
          <ArrowRightCircle className="size-3.5" />
          {handingOff ? '正在创建…' : '基于此交接新建对话'}
        </Button>
      </div>
    )}
    {!isStreaming && (hasContent || message.usage) && (
      <div className={`flex items-start gap-2 text-xs text-muted-foreground transition-opacity duration-150 ${message.usage ? 'opacity-80 group-hover/msg:opacity-100' : 'md:opacity-0 md:group-hover/msg:opacity-100 md:group-focus-within/msg:opacity-100'}`}>
        {hasContent && (
          <Button variant="ghost" size="icon-xs" className="text-muted-foreground hover:text-foreground" aria-label="复制回复" title="复制回复" onClick={copyContent}>
            {copied ? <Check className="text-agri" /> : <Copy />}
          </Button>
        )}
        {message.usage && <TokenUsage usage={message.usage} />}
      </div>
    )}
    {isStreaming && <span aria-label="正在生成" className="inline-block size-1.5 animate-pulse rounded-full bg-seal" />}
  </article>;
});
