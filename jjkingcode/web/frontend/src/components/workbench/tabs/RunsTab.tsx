import { useEffect, useState } from 'react';
import { ArrowLeft, RefreshCw, FolderCode, ExternalLink } from 'lucide-react';
import { useChatStore, useActiveChat } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { apiRequest } from '@/lib/api';
import type { RunItem, RunDetail } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogCancel, AlertDialogAction } from '@/components/ui/alert-dialog';
import { EmptyState, ErrorNotice, Loading, display, statusNames } from '@/components/Feedback';
import { RunLogs } from '../RunLogs';

const RUN_EVENT_COALESCE_MS = 120;

function useRunRefresh(view: ReturnType<typeof useActiveChat>) {
  const { activeSessionId, connected, ready, eventStream, state, pendingPermission, resourceVersion } = view;
  const version = JSON.stringify([activeSessionId, eventStream, state?.run_id, state?.run_status,
    state?.busy, pendingPermission?.request_id, resourceVersion]);
  const [watch, setWatch] = useState(version);
  useEffect(() => {
    const timer = setTimeout(() => setWatch(version), RUN_EVENT_COALESCE_MS);
    return () => clearTimeout(timer);
  }, [version]);
  return { watch, subscribed: !!(activeSessionId && connected && ready && eventStream) };
}

export function RunPicker({ onSelect }: { onSelect: (id: string) => void }) {
  const view = useActiveChat();
  const sid = view.activeSessionId;
  const { watch, subscribed } = useRunRefresh(view);
  const scope = useWorkbenchStore((state) => state.scope);
  const [offset, setOffset] = useState(0);
  useEffect(() => setOffset(0), [scope, sid]);
  const path = scope === 'session' && !sid ? null : `/api/runs?limit=50&offset=${offset}${scope === 'session' ? `&session_id=${encodeURIComponent(sid!)}` : ''}`;
  const query = useOwnedQuery<{ runs: RunItem[] }>(path, {
    pollMs: scope === 'session' && subscribed ? undefined : 2500, watch,
  });
  return <section className="space-y-3 p-4" aria-label="任务选择">
    <div className="flex items-center justify-between"><h2 className="font-semibold">任务历史</h2><Button variant="ghost" size="icon" aria-label="刷新任务" onClick={query.refresh}><RefreshCw /></Button></div>
    <p className="text-xs text-muted-foreground">观察原生执行器的真实任务；切换对话或浏览器断线不会自动停止已接受任务。</p>
    <ErrorNotice message={query.error} onRetry={query.refresh} />
    {!path && <EmptyState>请选择会话，或切换为“本人全部”查看历史任务。</EmptyState>}
    {query.loading && !query.data && <Loading />}
    {path && query.data?.runs.length === 0 && <EmptyState>暂无任务。</EmptyState>}
    {query.data?.runs.map((run) => <button key={run.id} type="button" className="block w-full space-y-2 rounded-lg border bg-card p-3 text-left hover:bg-muted/50" onClick={() => onSelect(run.id)} data-run-id={run.id}>
      <div className="flex items-start justify-between gap-2"><span className="min-w-0 break-words text-sm font-medium">{run.title}</span><Badge variant={run.status === 'failed' ? 'destructive' : 'secondary'}>{statusNames[run.status]}</Badge></div>
      <p className="text-xs text-muted-foreground">{run.kind === 'command' ? '脚本' : run.skill_name ?? '自动调度'} · {new Date(run.created_at * 1000).toLocaleString('zh-CN')}</p><p className="break-all font-mono text-[10px] text-muted-foreground">{run.id}</p>
    </button>)}
    <div className="flex items-center justify-between gap-2"><Button size="sm" variant="outline" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>上一页</Button><span className="text-xs text-muted-foreground">第 {offset / 50 + 1} 页</span><Button size="sm" variant="outline" disabled={(query.data?.runs.length ?? 0) < 50} onClick={() => setOffset(offset + 50)}>下一页</Button></div>
  </section>;
}

export function RunsTab() {
  const { selectedRunId: rid, selectRun, openFiles, openArtifact, setActiveTab } = useWorkbenchStore();
  const view = useActiveChat();
  const { activeSessionId } = view;
  const { watch, subscribed } = useRunRefresh(view);
  const query = useOwnedQuery<RunDetail>(rid ? `/api/runs/${encodeURIComponent(rid)}` : null, {
    pollMs: subscribed && view.state?.run_id === rid ? undefined : 2000, watch,
  });
  const [retry, setRetry] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!rid) return <RunPicker onSelect={selectRun} />;
  const run = query.data;
  const cancel = async () => {
    setPending(true); setError(null);
    try { await apiRequest(`/api/runs/${encodeURIComponent(rid)}/cancel`, { method: 'POST', body: '{}' }); query.refresh(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '停止请求未确认。'); }
    finally { setPending(false); }
  };
  return <section className="space-y-4 p-4" aria-label="任务详情">
    <div className="flex items-center justify-between gap-2"><Button variant="ghost" size="sm" onClick={() => selectRun(null)}><ArrowLeft />任务列表</Button><Button size="icon" variant="ghost" aria-label="刷新任务详情" onClick={query.refresh}><RefreshCw /></Button></div>
    <ErrorNotice message={error ?? query.error} onRetry={query.refresh} />
    {!run ? <Loading /> : <>
      <h2 className="break-words font-semibold">{run.title}</h2>
      <div className="flex flex-wrap gap-2"><Badge variant={run.status === 'failed' ? 'destructive' : 'secondary'}>{statusNames[run.status]}</Badge><Badge variant="outline">{run.kind}</Badge></div>
      <p className="break-all font-mono text-[10px] text-muted-foreground">{run.id}</p>
      {run.kind === 'command' && <p className="text-sm">进程退出码：{run.exit_code ?? '未返回'}</p>}
      {run.termination_confirmed === false && <p className="text-sm text-destructive">进程停止未确认；旧工作目录只读，不表示可以安全原地续算。</p>}
      {run.status === 'interrupted' && <p className="text-sm text-muted-foreground">服务重启中断；没有自动重放，也不是断点续跑。</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" onClick={() => openFiles(run.id)}><FolderCode />工作文件／运行输出</Button>
        {!['completed', 'failed', 'cancelled', 'interrupted'].includes(run.status) && <Button variant="destructive" disabled={pending || run.status === 'stopping'} onClick={() => { void cancel(); }}>停止此任务</Button>}
        {run.retryable && <Button variant="outline" disabled={pending} onClick={() => setRetry(true)}>重新执行</Button>}
        {run.session_id !== activeSessionId && <Button variant="outline" onClick={() => { useChatStore.getState().connectSession(run.session_id); useWorkbenchStore.getState().selectRun(run.id); setActiveTab('runs'); }}><ExternalLink />切换到所属对话</Button>}
        {run.parent_run_id && <Button variant="ghost" onClick={() => selectRun(run.parent_run_id)}>来源任务</Button>}
      </div>
      <details className="rounded-lg border p-3"><summary className="cursor-pointer text-sm font-medium">执行步骤（保留的结构化事件）</summary><ol className="mt-3 space-y-2">{run.events.map((event) => <li key={event.sequence} className="rounded bg-muted/40 p-2 text-xs"><span className="font-medium">#{event.sequence} {event.type}</span><pre className="mt-1 whitespace-pre-wrap break-all font-mono">{JSON.stringify(event.data, null, 2)}</pre></li>)}</ol>{run.events_truncated && <p className="text-xs text-muted-foreground">较早步骤已超出事件保留窗口。</p>}</details>
      {!!run.artifacts.length && <section className="space-y-2"><h3 className="text-sm font-semibold">本任务已发布结果</h3>{run.artifacts.map((artifact) => <Button key={artifact.id} variant="outline" className="max-w-full" onClick={() => openArtifact(artifact.id)}>{artifact.filename}</Button>)}</section>}
      <RunLogs run={run} />
    </>}
    <AlertDialog open={retry} onOpenChange={setRetry}><AlertDialogContent><AlertDialogHeader><AlertDialogTitle>使用原输入重新执行？</AlertDialogTitle><AlertDialogDescription>创建新任务并重新审批，可能再次产生副作用。脚本使用原始不可变输入快照，不是当前编辑版本；模型输出也不保证相同。这不是断点续跑。</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel>取消</AlertDialogCancel><AlertDialogAction disabled={pending} onClick={() => { const identity = useChatStore.getState().identityVersion; setPending(true); setError(null); void apiRequest<{ run_id: string; session_id: string }>(`/api/runs/${encodeURIComponent(rid)}/retry`, { method: 'POST', body: JSON.stringify({ request_key: crypto.randomUUID() }) }).then((result) => {
      if (identity !== useChatStore.getState().identityVersion) return;
      if (result.session_id !== useChatStore.getState().activeSessionId) useChatStore.getState().connectSession(result.session_id);
      useWorkbenchStore.getState().selectRun(result.run_id); setActiveTab('runs');
    }).catch((cause) => setError(cause instanceof Error ? cause.message : '重新执行未接受。')).finally(() => setPending(false)); }}>确认重新执行</AlertDialogAction></AlertDialogFooter></AlertDialogContent></AlertDialog>
  </section>;
}
