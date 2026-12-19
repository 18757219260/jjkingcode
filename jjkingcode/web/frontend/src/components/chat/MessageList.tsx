import { Fragment, memo, useEffect, useRef, useState } from 'react';
import { ChevronRight, X } from 'lucide-react';
import type { InteractionView } from '@/generated/protocol';
import { parsePersistedMessageId, type RollbackOptions, type RollbackPreview } from '@/lib/rollback';
import { useActiveChat, type ChatMessage as ChatMessageType } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';

/** Label for a slash-command output card: the full first line, so `/mcp list` is not shown as `/mcp`. */
function commandLine(text: string): string {
  const line = text.trim().split('\n', 1)[0].replace(/\s+/g, ' ');
  return line.length > 40 ? `${line.slice(0, 39)}…` : line;
}

function useRafThrottled<T>(value: T): T {
  const [shown, setShown] = useState(value);
  const latest = useRef(value);
  const raf = useRef<number | null>(null);
  latest.current = value;
  useEffect(() => {
    if (!value) {
      if (raf.current !== null) {
        cancelAnimationFrame(raf.current);
        raf.current = null;
      }
      setShown(value);
      return;
    }
    if (typeof requestAnimationFrame !== 'function') {
      setShown(value);
      return;
    }
    if (raf.current !== null) return;
    raf.current = requestAnimationFrame(() => {
      raf.current = null;
      setShown(latest.current);
    });
  }, [value]);
  useEffect(() => () => {
    if (raf.current !== null) cancelAnimationFrame(raf.current);
  }, []);
  return shown;
}

const StreamingAnswer = memo(function StreamingAnswer({
  id, content, thinking, busy, continuation, showThinking,
}: { id: string; content: string; thinking: string; busy: boolean; continuation: boolean; showThinking: boolean }) {
  const displayContent = useRafThrottled(content);
  const displayThinking = useRafThrottled(showThinking ? thinking : '');
  if (!displayContent && !(busy && displayThinking)) return null;
  return (
    <ChatMessage
      message={{ id, role: 'assistant', content: displayContent, thinking: displayThinking, created_at: null, tool_calls: [] }}
      isStreaming={busy}
      continuation={continuation}
      showThinking={showThinking}
    />
  );
});
import { ChatMessage } from './ChatMessage';
import { ToolCallCard } from './ToolCallCard';
import { ApprovalCard } from './ApprovalCard';
import { InteractionCard } from './InteractionCard';
import { RollbackDialog } from './RollbackDialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogAction, AlertDialogCancel } from '@/components/ui/alert-dialog';
import { ErrorNotice, Loading } from '@/components/Feedback';

function findInteractionAnchor(messages: ChatMessageType[], interaction: InteractionView): number | null {
  let runMatch: number | null = null;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const tools = messages[i].tool_calls;
    if (!tools.length) continue;
    for (const tool of tools) {
      if (tool.name === 'AskUserQuestion' && tool.run_id === interaction.origin_run_id) {
        if (tool.result.includes(interaction.interaction_id)) return i;
        if (runMatch === null) runMatch = i;
      }
    }
  }
  if (runMatch !== null) return runMatch;
  if (interaction.status === 'submitted') {
    const prefix = `已提交“${interaction.title}”的参数`;
    const userIndex = messages.findIndex((msg) => msg.role === 'user' && msg.content.startsWith(prefix));
    if (userIndex > 0) return userIndex - 1;
    if (userIndex === 0) return -1;
  }
  if (interaction.status !== 'pending') {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const ts = messages[i].created_at;
      if (ts !== null && ts <= interaction.created_at) return i;
    }
  }
  return null;
}

export function MessageList() {
  const chat = useActiveChat();
  const showThinking = useConfigStore((state) =>
    chat.activeSessionId ? state.bySession[chat.activeSessionId]?.show_thinking : undefined,
  ) !== false;
  const host = useRef<HTMLDivElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  const [error, setError] = useState<string | null>(null);
  const [discard, setDiscard] = useState<string | null>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [rollbackTargetId, setRollbackTargetId] = useState<number | null>(null);
  const [rollbackPreview, setRollbackPreview] = useState<RollbackPreview | null>(null);
  const [rollbackLoading, setRollbackLoading] = useState(false);
  const [rollbackSubmitting, setRollbackSubmitting] = useState(false);
  const [rollbackError, setRollbackError] = useState<string | null>(null);
  const rollbackRequestRef = useRef(0);
  useEffect(() => {
    if (nearBottom.current) bottom.current?.scrollIntoView({ block: 'end' });
  }, [chat.messages, chat.streamingContent, chat.streamingThinking, chat.toolCalls, chat.pendingPermission, chat.userInteractions]);
  useEffect(() => {
    if (chat.pendingPermission) host.current?.querySelector('.approval-card')?.scrollIntoView({ block: 'nearest' });
  }, [chat.pendingPermission?.request_id]);
  const represented = new Set(chat.messages.flatMap((message) => message.tool_calls.map((tool) => tool.tool_call_id)));
  const liveTools = chat.toolCalls.filter((tool) => !represented.has(tool.tool_call_id));
  const visibleNotices = chat.notices.slice(-3);
  const noticeOffset = chat.notices.length - visibleNotices.length;
  const anchoredBeforeFirst: InteractionView[] = [];
  const anchoredByMessageIndex = new Map<number, InteractionView[]>();
  const unanchoredInteractions: InteractionView[] = [];
  for (const interaction of chat.userInteractions) {
    const anchor = findInteractionAnchor(chat.messages, interaction);
    if (anchor === -1) anchoredBeforeFirst.push(interaction);
    else if (anchor !== null) {
      const bucket = anchoredByMessageIndex.get(anchor);
      if (bucket) bucket.push(interaction);
      else anchoredByMessageIndex.set(anchor, [interaction]);
    } else unanchoredInteractions.push(interaction);
  }
  const renderInteraction = (interaction: InteractionView) => (
    <InteractionCard key={`${chat.activeSessionId}:${interaction.interaction_id}`}
      interaction={interaction} reply={chat.interactionReplies[interaction.interaction_id]} busy={chat.busy || chat.submitting}
      onChange={(name, value) => chat.setInteractionValue(interaction.interaction_id, name, value)}
      onRespond={(action, values) => chat.respondInteraction(interaction.interaction_id, action, values)}
      onCheck={() => chat.checkInteraction(interaction.interaction_id)} />
  );
  const action = async (work: () => Promise<unknown>) => {
    setError(null);
    try { await work(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '操作失败。'); }
  };
  const openRollback = (message: ChatMessageType) => {
    const id = parsePersistedMessageId(message.id);
    if (id === null || chat.busy || chat.submitting) return;
    const reqId = ++rollbackRequestRef.current;
    setRollbackTargetId(id);
    setRollbackPreview(null);
    setRollbackError(null);
    setRollbackLoading(true);
    void chat.previewRollback(id)
      .then((data) => {
        if (rollbackRequestRef.current === reqId) setRollbackPreview(data);
      })
      .catch((cause) => {
        if (rollbackRequestRef.current === reqId) {
          setRollbackError(cause instanceof Error ? cause.message : '读取回滚影响失败，请重试。');
        }
      })
      .finally(() => {
        if (rollbackRequestRef.current === reqId) setRollbackLoading(false);
      });
  };
  const confirmRollback = (options: RollbackOptions) => {
    if (rollbackTargetId === null || rollbackSubmitting) return;
    setRollbackSubmitting(true);
    setRollbackError(null);
    void chat.rollbackToMessage(rollbackTargetId, options)
      .then(() => {
        rollbackRequestRef.current++;
        setRollbackTargetId(null);
        setRollbackPreview(null);
      })
      .catch((cause) => {
        setRollbackError(cause instanceof Error ? cause.message : '回滚失败，请重试。');
      })
      .finally(() => {
        setRollbackSubmitting(false);
      });
  };
  return <div id="messages" ref={host} className="min-h-0 flex-1 overflow-y-auto" aria-live="polite" onScroll={() => {
    const element = host.current;
    if (element) nearBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < 100;
  }}>
    <div className="mx-auto flex min-h-full max-w-3xl flex-col gap-6 px-4 py-7 lg:px-7">
      {!chat.messages.length && !chat.busy && !chat.submitting && <section className="my-auto flex flex-col items-center py-10 text-center">
        <span className="moon moon-hero pointer-events-none mb-7 size-44 select-none" aria-hidden="true"><img src="/static/jj_hero.png" alt="" className="w-[88%] translate-y-[4%]" /></span>
        <h1 className="font-serif text-[2rem] leading-tight font-bold tracking-[-0.02em] text-foreground">今天想处理什么？</h1>
        <div className="mt-5 flex items-center gap-3.5" aria-hidden="true">
          <span className="h-px w-14 bg-gradient-to-r from-transparent to-border" />
          <span className="size-1.5 rotate-45 bg-seal" />
          <span className="h-px w-14 bg-gradient-to-l from-transparent to-border" />
        </div>
      </section>}
      {anchoredBeforeFirst.map(renderInteraction)}
      {chat.messages.map((message, index) => (
        <Fragment key={message.id}>
          <ChatMessage
            message={message}
            continuation={message.role === 'assistant' && index > 0 && chat.messages[index - 1].role === 'assistant'}
            commandLabel={message.role !== 'user' && index > 0 && chat.messages[index - 1].role === 'user'
              && chat.messages[index - 1].content.startsWith('/') && !message.tool_calls.length
              ? commandLine(chat.messages[index - 1].content) : undefined}
            showThinking={showThinking}
            canRollback={!chat.busy && !chat.submitting}
            onRollback={message.role === 'user' ? openRollback : undefined}
          />
          {anchoredByMessageIndex.get(index)?.map(renderInteraction)}
        </Fragment>
      ))}
      {Object.entries(chat.outbox).map(([key, pending]) => <div key={key} className="space-y-2" data-request-key={key}>
        {!pending.echoed && <ChatMessage message={{ id: `pending:${key}`, role: 'user', content: pending.displayText, created_at: null, tool_calls: [] }} />}
        {pending.delivery !== 'sending' && <Alert><AlertDescription className="space-y-2"><p>{pending.delivery === 'unknown' ? '发送结果未确认，可能已在处理。' : '发送失败，草稿已保留。'}</p><div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" disabled={chat.busy} onClick={() => { void action(() => chat.retryPrompt(key)); }}>重试</Button><Button size="sm" variant="ghost" onClick={() => setDiscard(key)}>关闭提示</Button></div></AlertDescription></Alert>}
      </div>)}
      {liveTools.length > 0 && (
        <div className={`space-y-2${chat.messages.at(-1)?.role === 'assistant' ? ' -mt-4' : ''}`} data-live-tools>
          {liveTools.map((tool) => <ToolCallCard key={tool.tool_call_id} tool={tool} />)}
        </div>
      )}
      {(chat.streamingContent || (showThinking && chat.busy && chat.streamingThinking)) && (
        <StreamingAnswer
          id={chat.streamingMessageId ?? 'live-answer'}
          content={chat.streamingContent}
          thinking={chat.streamingThinking}
          busy={chat.busy}
          continuation={chat.messages.at(-1)?.role === 'assistant' || liveTools.length > 0}
          showThinking={showThinking}
        />
      )}
      {chat.pendingPermission && <ApprovalCard key={chat.pendingPermission.request_id} permission={chat.pendingPermission} onRespond={chat.respondPermission} />}
      {unanchoredInteractions.map(renderInteraction)}
      {chat.interactions.map((interaction) => <section key={interaction.id} className="ink-card" data-tone={interaction.submitted ? 'muted' : undefined} aria-disabled={interaction.submitted}>
        {interaction.kind === 'menu' ? <div className="space-y-3 p-4"><h3 className="font-serif text-[15px] font-bold tracking-tight">{interaction.data.title}</h3><div className="grid gap-2">{interaction.data.items.map((item, index) => <button type="button" key={`${item.cmd}:${index}`} className="group/menu flex min-h-11 w-full items-center gap-3 rounded-lg border border-border/85 bg-background/65 px-3 py-2 text-left text-sm transition-colors duration-150 outline-none hover:border-foreground/30 hover:bg-secondary/50 focus-visible:border-seal/70 focus-visible:ring-[3px] focus-visible:ring-seal/14 disabled:cursor-not-allowed disabled:opacity-55" disabled={interaction.submitted || chat.busy || chat.submitting} onClick={() => { void action(async () => { await chat.sendPrompt(item.cmd); chat.dismissInteraction(interaction.id); }); }}><span className="min-w-0 flex-1">{item.label}<span className="mt-0.5 block truncate font-mono text-xs text-muted-foreground">{item.cmd}</span></span><ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-hover/menu:translate-x-0.5 group-hover/menu:text-seal" aria-hidden="true" /></button>)}</div></div> : <form className="space-y-3 p-4" onSubmit={(event) => { event.preventDefault(); void action(async () => {
          const value = answers[interaction.id]?.trim();
          if (!value) return;
          await chat.sendPrompt(`${'command' in interaction.data ? interaction.data.command : ''} ${value}`.trim());
          chat.dismissInteraction(interaction.id);
        }); }}><label className="grid gap-2 text-sm font-medium">{interaction.data.prompt}<Input className="h-10 bg-background/70 font-normal" value={answers[interaction.id] ?? ''} onChange={(event) => setAnswers((values) => ({ ...values, [interaction.id]: event.target.value }))} placeholder={interaction.data.placeholder} disabled={interaction.submitted} /></label><div className="flex justify-end"><Button type="submit" className="ink-primary-btn min-w-24" disabled={interaction.submitted || chat.busy || !answers[interaction.id]?.trim()}>继续</Button></div></form>}
      </section>)}
      {visibleNotices.map((message, index) => {
        const realIndex = noticeOffset + index;
        return (
          <Alert key={`${realIndex}:${message}`} className="flex items-start justify-between gap-2">
            <AlertDescription className="min-w-0 flex-1 whitespace-pre-wrap break-words">{message}</AlertDescription>
            <button
              type="button"
              aria-label="关闭提示"
              onClick={() => chat.dismissNotice?.(realIndex)}
              className="shrink-0 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground cursor-pointer"
            >
              <X className="size-3.5" />
            </button>
          </Alert>
        );
      })}
      <ErrorNotice message={error} />
      {(chat.submitting || (chat.busy && !chat.streamingContent && !chat.streamingThinking && !chat.pendingPermission && !liveTools.some((tool) => tool.status === 'running'))) && <div className="activity-indicator"><Loading text={chat.submitting ? '发送中…' : '处理中…'} /></div>}
      <div ref={bottom} />
    </div>
    <AlertDialog open={discard !== null} onOpenChange={(open) => { if (!open) setDiscard(null); }}><AlertDialogContent><AlertDialogHeader><AlertDialogTitle>关闭这条提示？</AlertDialogTitle><AlertDialogDescription>仅隐藏提示，不会停止正在运行的任务。</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel>返回</AlertDialogCancel><AlertDialogAction onClick={() => { if (discard) chat.discardPending(discard); setDiscard(null); }}>关闭提示</AlertDialogAction></AlertDialogFooter></AlertDialogContent></AlertDialog>
    <RollbackDialog
      open={rollbackTargetId !== null}
      onOpenChange={(open) => {
        if (!open && !rollbackSubmitting) {
          rollbackRequestRef.current++;
          setRollbackTargetId(null);
          setRollbackPreview(null);
          setRollbackError(null);
        }
      }}
      preview={rollbackPreview}
      loading={rollbackLoading}
      submitting={rollbackSubmitting}
      error={rollbackError}
      onConfirm={confirmRollback}
    />
  </div>;
}
