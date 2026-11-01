import { memo, useState } from 'react';
import { Bot, Check, Copy } from 'lucide-react';
import type { ChatMessage as Message } from '@/store/useChatStore';
import { ThinkingBlock } from './ThinkingBlock';
import { MarkdownContent } from './MarkdownContent';
import { ToolCallCard } from './ToolCallCard';
import { Button } from '@/components/ui/button';

export const ChatMessage = memo(function ChatMessage({ message, isStreaming = false }: { message: Message; isStreaming?: boolean }) {
  const [copied, setCopied] = useState(false);
  if (message.role === 'user') return <article className="msg user ml-auto max-w-[92%] space-y-1" data-message-id={message.id}><div className="text-right text-xs text-muted-foreground">你</div><div className="bubble whitespace-pre-wrap break-words rounded-xl bg-secondary px-4 py-3 text-sm leading-relaxed">{message.content}</div></article>;
  return <article className="msg assistant min-w-0 space-y-2" data-message-id={message.id}>
    <div className="flex items-center gap-2 text-xs text-muted-foreground"><Bot className="size-4 text-primary" /><span>{message.role === 'system' ? '系统' : '科研助手'}</span>
      <Button variant="ghost" size="icon-xs" aria-label="复制回复" onClick={async () => {
        try { await navigator.clipboard.writeText(message.content); setCopied(true); setTimeout(() => setCopied(false), 2000); }
        catch { setCopied(false); }
      }}>{copied ? <Check /> : <Copy />}</Button>
    </div>
    {message.thinking && <ThinkingBlock thinking={message.thinking} isStreaming={isStreaming} />}
    <div className="bubble"><MarkdownContent content={message.content} /></div>
    {message.tool_calls.map((tool) => <ToolCallCard key={tool.tool_call_id} tool={tool} />)}
    {isStreaming && <span aria-label="正在生成" className="inline-block size-1.5 animate-pulse rounded-full bg-primary" />}
  </article>;
});
