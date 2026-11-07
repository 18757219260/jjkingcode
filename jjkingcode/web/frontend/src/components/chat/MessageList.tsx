import { useEffect, useRef, useState } from 'react';
import { useActiveChat } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { ChatMessage } from './ChatMessage';
import { ToolCallCard } from './ToolCallCard';
import { ApprovalCard } from './ApprovalCard';
import { InteractionCard } from './InteractionCard';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogAction, AlertDialogCancel } from '@/components/ui/alert-dialog';
import { ErrorNotice, Loading } from '@/components/Feedback';

export function MessageList() {
  const chat = useActiveChat();
  const host = useRef<HTMLDivElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  const [error, setError] = useState<string | null>(null);
  const [discard, setDiscard] = useState<string | null>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  useEffect(() => {
    if (nearBottom.current) bottom.current?.scrollIntoView({ block: 'end' });
  }, [chat.messages, chat.streamingContent, chat.toolCalls, chat.pendingPermission, chat.userInteractions]);
  useEffect(() => {
    if (chat.pendingPermission) host.current?.querySelector('.approval-card')?.scrollIntoView({ block: 'nearest' });
  }, [chat.pendingPermission?.request_id]);
  const represented = new Set(chat.messages.flatMap((message) => message.tool_calls.map((tool) => tool.tool_call_id)));
  const liveTools = chat.toolCalls.filter((tool) => !represented.has(tool.tool_call_id));
  const action = async (work: () => Promise<unknown>) => {
    setError(null);
    try { await work(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '操作失败。'); }
  };
  return <div id="messages" ref={host} className="min-h-0 flex-1 overflow-y-auto" aria-live="polite" onScroll={() => {
    const element = host.current;
    if (element) nearBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < 100;
  }}>
    <div className="mx-auto flex min-h-full max-w-3xl flex-col gap-5 px-4 py-6 lg:px-6">
      {!chat.messages.length && !chat.busy && !chat.submitting && <section className="my-auto space-y-3 py-10"><h1 className="text-2xl font-semibold tracking-tight">从一个研究任务开始</h1><p className="text-sm leading-relaxed text-muted-foreground">使用真实安装的 Skill，查看执行过程与已发布结果。可以先上传并校对文件，再引用到聊天；也可以直接描述任务或农事。</p><p className="text-xs leading-relaxed text-muted-foreground">未接入的算法不会伪装成可用能力。农事正式记录仍需核对预览并明确确认。</p></section>}
      {chat.messages.map((message) => <ChatMessage key={message.id} message={message} />)}
      {Object.entries(chat.outbox).map(([key, pending]) => <div key={key} className="space-y-2" data-request-key={key}>
        {!pending.echoed && <ChatMessage message={{ id: `pending:${key}`, role: 'user', content: pending.displayText, created_at: null, tool_calls: [] }} />}
        {pending.delivery !== 'sending' && <Alert><AlertDescription className="space-y-2"><p>{pending.delivery === 'unknown' ? '发送接收状态未知；后台可能已经开始，不能盲目重复执行。' : '此发送未被接受，原始草稿已保留。'}</p><div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" disabled={chat.busy} onClick={() => { void action(() => chat.retryPrompt(key)); }}>同步并使用原编号重试</Button><Button size="sm" variant="ghost" onClick={() => setDiscard(key)}>清理本地提示</Button></div></AlertDescription></Alert>}
      </div>)}
      {chat.streamingContent && <ChatMessage message={{ id: chat.streamingMessageId ?? 'live-answer', role: 'assistant', content: chat.streamingContent, thinking: chat.streamingThinking, created_at: null, tool_calls: [] }} isStreaming={chat.busy} />}
      {liveTools.map((tool) => <ToolCallCard key={tool.tool_call_id} tool={tool} />)}
      {chat.pendingPermission && <ApprovalCard key={chat.pendingPermission.request_id} permission={chat.pendingPermission} onRespond={chat.respondPermission} />}
      {chat.userInteractions.map((interaction) => <InteractionCard key={`${chat.activeSessionId}:${interaction.interaction_id}`}
        interaction={interaction} reply={chat.interactionReplies[interaction.interaction_id]} busy={chat.busy || chat.submitting}
        onChange={(name, value) => chat.setInteractionValue(interaction.interaction_id, name, value)}
        onRespond={(action, values) => chat.respondInteraction(interaction.interaction_id, action, values)}
        onCheck={() => chat.checkInteraction(interaction.interaction_id)} />)}
      {chat.interactions.map((interaction) => <section key={interaction.id} className="space-y-2 rounded-lg border bg-card p-3 opacity-100" aria-disabled={interaction.submitted}>
        {interaction.kind === 'menu' ? <><h3 className="text-sm font-semibold">{interaction.data.title}</h3><div className="grid gap-2">{interaction.data.items.map((item, index) => <Button key={`${item.cmd}:${index}`} variant="outline" className="h-auto min-h-10 justify-start whitespace-normal py-2 text-left" disabled={interaction.submitted || chat.busy || chat.submitting} onClick={() => { void action(async () => { await chat.sendPrompt(item.cmd); chat.dismissInteraction(interaction.id); }); }}><span>{item.label}<span className="block font-mono text-xs text-muted-foreground">{item.cmd}</span></span></Button>)}</div></> : <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); void action(async () => {
          const value = answers[interaction.id]?.trim();
          if (!value) return;
          await chat.sendPrompt(`${'command' in interaction.data ? interaction.data.command : ''} ${value}`.trim());
          chat.dismissInteraction(interaction.id);
        }); }}><label className="grid gap-2 text-sm">{interaction.data.prompt}<Input value={answers[interaction.id] ?? ''} onChange={(event) => setAnswers((values) => ({ ...values, [interaction.id]: event.target.value }))} placeholder={interaction.data.placeholder} disabled={interaction.submitted} /></label><Button type="submit" disabled={interaction.submitted || chat.busy || !answers[interaction.id]?.trim()}>继续</Button></form>}
      </section>)}
      {chat.notices.slice(-3).map((message, index) => <Alert key={`${index}:${message}`}><AlertDescription className="whitespace-pre-wrap break-words">{message}</AlertDescription></Alert>)}
      {chat.budget && !chat.busy && (chat.budget.token_limit || chat.budget.cost_limit || chat.budget.unresolved_requests || chat.state?.run_status === 'failed') &&
        <details className="space-y-2 text-xs text-muted-foreground">
          <summary className="cursor-pointer">运行预算（仅 LLM，应用侧估算）</summary>
          {chat.budget.available ? <>
            <p>会话已计入 {chat.budget.session_tokens} Token，含预留 {chat.budget.reserved_tokens}；待核实／进行中请求 {chat.budget.unresolved_requests} 个。</p>
            <p>估算费用 {chat.budget.session_cost === null ? '未知' : `$${chat.budget.session_cost.toFixed(6)}`}；本任务请求 {chat.budget.run_requests}/{chat.budget.max_requests} 次；会话限额 {chat.budget.token_limit || '不限'} Token / {chat.budget.cost_limit ? `$${chat.budget.cost_limit}` : '美元不限'}。</p>
          </> : <p>{chat.budget.error}</p>}
          <p>先核对已收到内容，调整额度后可在任务中使用原输入重试；这会开始新任务，不会清零累计用量。</p>
          <Button size="sm" variant="outline" onClick={() => useWorkbenchStore.getState().setSettingsOpen(true)}>调整预算与连接</Button>
        </details>}
      <ErrorNotice message={error} />
      {(chat.submitting || (chat.busy && !chat.streamingContent && !chat.pendingPermission && !liveTools.some((tool) => tool.status === 'running'))) && <div className="activity-indicator"><Loading text={chat.submitting ? '正在发送…' : '后台处理中…'} /></div>}
      {chat.usage && !chat.busy && <p className="text-xs text-muted-foreground">输入 {chat.usage.input_tokens} · 输出 {chat.usage.output_tokens} 个词元</p>}
      <div ref={bottom} />
    </div>
    <AlertDialog open={discard !== null} onOpenChange={(open) => { if (!open) setDiscard(null); }}><AlertDialogContent><AlertDialogHeader><AlertDialogTitle>仅清理本地发送提示？</AlertDialogTitle><AlertDialogDescription>这不会取消后台任务。若接收状态未知，再次使用新编号发送可能重复执行；请先检查任务历史。</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel>返回检查</AlertDialogCancel><AlertDialogAction onClick={() => { if (discard) chat.discardPending(discard); setDiscard(null); }}>清理本地提示</AlertDialogAction></AlertDialogFooter></AlertDialogContent></AlertDialog>
  </div>;
}
