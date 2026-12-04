import { memo, useState } from 'react';
import { Check, Copy, Undo2 } from 'lucide-react';
import type { TurnDoneData } from '@/generated/protocol';
import type { ChatMessage as Message } from '@/store/useChatStore';
import { parsePersistedMessageId } from '@/lib/rollback';
import { ThinkingBlock } from './ThinkingBlock';
import { MarkdownContent } from './MarkdownContent';
import { ToolCallCard } from './ToolCallCard';
import { Button } from '@/components/ui/button';

function formatTokenUsage(usage: TurnDoneData): string {
  const uncached = usage.input_tokens ?? 0;
  const cacheRead = usage.cache_read_tokens ?? 0;
  const cacheWrite = usage.cache_write_tokens ?? 0;
  const totalInput = uncached + cacheRead + cacheWrite;
  const output = usage.output_tokens ?? 0;
  const inputPart = cacheRead > 0
    ? `输入 ${totalInput.toLocaleString()}（缓存命中 ${cacheRead.toLocaleString()}）`
    : `输入 ${totalInput.toLocaleString()}`;
  return `${inputPart} · 输出 ${output.toLocaleString()} Token`;
}

export const ChatMessage = memo(function ChatMessage({
  message,
  isStreaming = false,
  continuation = false,
  canRollback = false,
  onRollback,
}: {
  message: Message;
  isStreaming?: boolean;
  continuation?: boolean;
  canRollback?: boolean;
  onRollback?: (message: Message) => void;
}) {
  const [copied, setCopied] = useState(false);
  const hasContent = message.content.trim().length > 0;
  const copyContent = async () => {
    try { await navigator.clipboard.writeText(message.content); setCopied(true); setTimeout(() => setCopied(false), 2000); }
    catch { setCopied(false); }
  };
  if (message.role === 'user') {
    const rollbackable = Boolean(onRollback) && parsePersistedMessageId(message.id) !== null;
    return (
      <article className="msg user ml-auto max-w-[85%] space-y-1" data-message-id={message.id}>
        <div className="bubble whitespace-pre-wrap break-words rounded-2xl rounded-br-sm border border-border/75 bg-secondary/85 px-4 py-2.5 text-[15px] leading-relaxed text-foreground">{message.content}</div>
        {(hasContent || rollbackable) && (
          <div className="flex items-center justify-end gap-1 text-muted-foreground">
            {hasContent && (
              <Button variant="ghost" size="icon-xs" aria-label="复制消息" title="复制消息" onClick={copyContent}>
                {copied ? <Check /> : <Copy />}
              </Button>
            )}
            {rollbackable && (
              <Button
                variant="ghost"
                size="icon-xs"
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
  return <article className={`msg assistant min-w-0 space-y-2.5${continuation ? ' -mt-2' : ''}`} data-message-id={message.id}>
    {!continuation && message.role === 'system' && <div className="text-xs font-medium text-muted-foreground">系统</div>}
    {message.thinking && <ThinkingBlock thinking={message.thinking} isStreaming={isStreaming} />}
    {message.tool_calls.map((tool) => <ToolCallCard key={tool.tool_call_id} tool={tool} />)}
    {hasContent && <div className="bubble"><MarkdownContent content={message.content} /></div>}
    {!isStreaming && (hasContent || message.usage) && (
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        {hasContent && (
          <Button variant="ghost" size="icon-xs" aria-label="复制回复" title="复制回复" onClick={copyContent}>
            {copied ? <Check /> : <Copy />}
          </Button>
        )}
        {message.usage && <span data-message-usage>{formatTokenUsage(message.usage)}</span>}
      </div>
    )}
    {isStreaming && <span aria-label="正在生成" className="inline-block size-1.5 animate-pulse rounded-full bg-seal" />}
  </article>;
});
