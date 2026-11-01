import { useEffect, useState } from 'react';
import { ArrowLeft, Folder, FileText, RefreshCw } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useFileStore, draftDirty } from '@/store/useFileStore';
import type { ExecutionSpec } from '@/store/useFileStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { Capabilities, FileListing, RunDetail } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Checkbox } from '@/components/ui/checkbox';
import { Select, SelectTrigger, SelectContent, SelectItem, SelectValue } from '@/components/ui/select';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogCancel, AlertDialogAction } from '@/components/ui/alert-dialog';
import { EmptyState, ErrorNotice, Loading, statusNames } from '@/components/Feedback';
import { RunPicker } from './RunsTab';
import { RunLogs } from '../RunLogs';

function strings(text: string, label: string): string[] {
  let value: unknown;
  try { value = JSON.parse(text); } catch { throw new Error(`${label}不是有效 JSON 数组。`); }
  if (!Array.isArray(value) || value.some((item) => typeof item !== 'string')) throw new Error(`${label}须为字符串数组。`);
  return value as string[];
}

export function FilesTab() {
  const { selectedRunId: rid, openFiles, selectRun, openArtifact, setActiveTab } = useWorkbenchStore();
  const chat = useActiveChat();
  const files = useFileStore();
  const [directory, setDirectory] = useState('');
  const [newPath, setNewPath] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [extra, setExtra] = useState('[]');
  const [args, setArgs] = useState('[]');
  const [runtime, setRuntime] = useState<'python' | 'node' | 'shell'>('python');
  const [timeout, setTimeoutValue] = useState('300');
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [confirm, setConfirm] = useState<'reload' | 'discard' | 'execute' | null>(null);
  const runQuery = useOwnedQuery<RunDetail>(rid ? `/api/runs/${encodeURIComponent(rid)}` : null, { pollMs: 2000, watch: chat.resourceVersion });
  const run = runQuery.data;
  const listing = useOwnedQuery<FileListing>(rid ? `/api/runs/${encodeURIComponent(rid)}/files?path=${encodeURIComponent(directory)}` : null,
    { watch: chat.resourceVersion });
  const caps = useOwnedQuery<Capabilities>(run ? `/api/platform/capabilities?session_id=${encodeURIComponent(run.session_id)}` : null);
  const key = run ? files.activeBySession[run.session_id] : undefined;
  const doc = key && files.documents[key]?.rid === rid ? files.documents[key] : undefined;
  const dirty = doc ? draftDirty(doc) : false;
  const canEdit = !!run?.editable && !!doc?.document.editable;
  useEffect(() => { setDirectory(''); setSelected([]); setExtra('[]'); setError(null); }, [rid]);
  useEffect(() => {
    if (!doc) return;
    const extension = doc.path.toLowerCase().split('.').pop();
    setRuntime(extension === 'sh' ? 'shell' : ['js', 'mjs', 'cjs'].includes(extension ?? '') ? 'node' : 'python');
  }, [doc?.key]);
  const work = async (action: () => Promise<unknown>) => {
    setPending(true); setError(null);
    try { await action(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '操作未确认。'); }
    finally { setPending(false); }
  };
  if (!rid) return <section className="space-y-3 p-4"><Button variant="outline" onClick={() => useWorkbenchStore.getState().openFilesBrowser()}><Folder />会话／上传文件</Button><RunPicker onSelect={openFiles} /></section>;
  if (!run) return <section className="space-y-3 p-4"><Button variant="ghost" onClick={() => selectRun(null)}><ArrowLeft />选择任务</Button><ErrorNotice message={runQuery.error} onRetry={runQuery.refresh} /><Loading /></section>;
  const runtimeInfo = caps.data?.workspace.runtimes.find((item) => item.name === runtime);
  const extension = doc ? '.' + doc.path.toLowerCase().split('.').pop() : '';
  const executable = !!doc && !!runtimeInfo?.available && runtimeInfo.extensions.includes(extension) && !!caps.data?.workspace.script_execution;
  const dirtyDrafts = Object.values(files.documents).filter((item) => item.sid === run.session_id && draftDirty(item));
  const execute = async () => {
    if (!doc?.baseSha || dirty || !executable) throw new Error('请先保存入口并选择可用运行时。');
    const navigation = useChatStore.getState().navigationVersion;
    const spec: ExecutionSpec = { path: doc.path, runtime, args: strings(args, '参数'),
      include_paths: [...new Set([doc.path, ...selected, ...strings(extra, '额外依赖')])],
      sha256: doc.baseSha, timeout: Number(timeout) };
    if (!Number.isInteger(spec.timeout) || spec.timeout < 1 || spec.timeout > 3600) throw new Error('超时须为1–3600秒整数。');
    const result = await files.execute(run.id, spec);
    if (result && navigation === useChatStore.getState().navigationVersion) openFiles(result.run_id);
  };
  return <section className="space-y-4 p-4" aria-label="任务文件工作区">
    <div className="flex flex-wrap items-center justify-between gap-2"><Button variant="ghost" size="sm" onClick={() => selectRun(null)}><ArrowLeft />选择任务</Button><Button size="sm" variant="outline" onClick={() => useWorkbenchStore.getState().openFilesBrowser()}><Folder />会话／上传文件</Button><Button size="sm" variant="outline" onClick={() => { selectRun(run.id); setActiveTab('runs'); }}>任务详情</Button><Button variant="ghost" size="icon" aria-label="刷新工作文件" onClick={() => { listing.refresh(); runQuery.refresh(); }}><RefreshCw /></Button></div>
    <h2 className="break-words font-semibold">{run.title}</h2><p className="text-xs text-muted-foreground">{statusNames[run.status]} · {run.editable ? '可编辑工作文件；执行总是创建新任务副本。' : '运行中或停止未确认，工作目录只读。'}</p>
    {run.session_id !== chat.activeSessionId && <Button variant="outline" size="sm" onClick={() => { useChatStore.getState().connectSession(run.session_id); openFiles(run.id); }}>切换到所属对话后运行</Button>}
    <ErrorNotice message={error ?? doc?.error ?? listing.error ?? runQuery.error} onRetry={listing.refresh} />
    {!!dirtyDrafts.length && <Select value={doc?.key ?? ''} onValueChange={(value) => { const item = files.documents[value]; if (item) { openFiles(item.rid); void files.open(item.sid, item.rid, item.path); } }}><SelectTrigger aria-label="未保存草稿"><SelectValue placeholder={`未保存草稿（${dirtyDrafts.length}）`} /></SelectTrigger><SelectContent>{dirtyDrafts.map((item) => <SelectItem key={item.key} value={item.key}>{item.path} · {item.rid.slice(0, 6)}</SelectItem>)}</SelectContent></Select>}
    <div className="flex gap-2"><Input value={newPath} onChange={(event) => setNewPath(event.target.value)} aria-label="新文件相对路径" placeholder="新文件相对路径，例如 analysis.py" /><Button variant="outline" disabled={!run.editable || !newPath.trim()} onClick={() => {
      try { files.create(run.session_id, run.id, newPath.trim()); setNewPath(''); setError(null); } catch (cause) { setError(cause instanceof Error ? cause.message : '无法新建。'); }
    }}>新建文本文件</Button></div>
    <div className="flex flex-wrap items-center gap-1 text-xs"><Button size="sm" variant="ghost" onClick={() => setDirectory('')}>根目录</Button>{directory && <Button size="sm" variant="ghost" onClick={() => setDirectory(directory.split('/').slice(0, -1).join('/'))}>上一级</Button>}<span className="break-all">/{directory}</span></div>
    <div className="max-h-52 space-y-1 overflow-auto rounded-lg border p-2">{listing.data?.entries.map((entry) => <div key={entry.path} className="flex items-center gap-2 rounded px-1 py-1 hover:bg-muted/50">
      <Checkbox aria-label={`选择依赖 ${entry.path}`} checked={selected.includes(entry.path)} disabled={!entry.readable} onCheckedChange={(checked) => setSelected((values) => checked === true ? [...new Set([...values, entry.path])] : values.filter((value) => value !== entry.path))} />
      <button type="button" className="flex min-w-0 flex-1 items-center gap-2 text-left text-xs" disabled={!entry.readable} onClick={() => {
        if (entry.kind === 'directory') setDirectory(entry.path);
        else void work(() => files.open(run.session_id, run.id, entry.path));
      }}>{entry.kind === 'directory' ? <Folder className="size-4 shrink-0" /> : <FileText className="size-4 shrink-0" />}<span className="truncate">{entry.name}</span><span className="ml-auto shrink-0 text-muted-foreground">{!entry.readable ? '受限' : entry.size_bytes === null ? '目录' : `${entry.size_bytes} B`}</span></button>
    </div>)}{listing.data?.entries.length === 0 && <EmptyState>该目录为空。</EmptyState>}{listing.data?.truncated && <p className="text-xs text-muted-foreground">目录超过500项；请直接输入所需相对路径。</p>}</div>
    <form className="flex gap-2" onSubmit={(event) => { event.preventDefault(); const path = String(new FormData(event.currentTarget).get('path') ?? '').trim(); if (path) void work(() => files.open(run.session_id, run.id, path)); }}><Input name="path" aria-label="打开文件路径" placeholder="也可直接输入相对文件路径" /><Button variant="outline" type="submit">打开文件</Button></form>
    {doc && <section className="space-y-3 rounded-lg border p-3" aria-label="文件编辑器"><div className="space-y-1"><h3 className="break-all text-sm font-semibold">{doc.path}</h3><p className="break-all text-[10px] text-muted-foreground">{doc.baseSha ? `SHA-256 ${doc.baseSha}` : '尚未创建到服务端'} · {dirty ? '有未保存修改' : '已保存版本'}</p></div>
      <div className="flex flex-wrap gap-2"><Button size="sm" disabled={!canEdit || !dirty || doc.saving} onClick={() => { void work(async () => { await files.save(doc.key); listing.refresh(); }); }}>保存文件</Button><Button size="sm" variant="outline" disabled={doc.baseSha === null || pending} onClick={() => dirty ? setConfirm('reload') : void work(() => files.open(doc.sid, doc.rid, doc.path, true))}>重新读取</Button>
        <Button size="sm" variant="outline" disabled={!run.editable || dirty || doc.baseSha === null || pending} onClick={() => { const navigation = useChatStore.getState().navigationVersion; void work(async () => { const artifact = await files.publish(doc.key); if (artifact && navigation === useChatStore.getState().navigationVersion) openArtifact(artifact.id); }); }}>发布为结果</Button>
        <Button size="sm" variant="ghost" onClick={() => dirty ? setConfirm('discard') : files.closeDraft(doc.key)}>关闭草稿</Button>
        {doc.baseSha && <Button asChild variant="outline" size="sm"><a href={`/api/runs/${encodeURIComponent(run.id)}/file?path=${encodeURIComponent(doc.path)}&download=1`} download>下载工作文件</a></Button>}
      </div>
      {doc.document.text === null ? <p className="text-xs text-muted-foreground">{doc.document.reason} · 不会把二进制伪装为可编辑文本。</p> : <Textarea value={doc.text} data-file-editor aria-label="文件内容" spellCheck={false} readOnly={!canEdit} className="min-h-64 resize-y font-mono text-xs leading-relaxed" onChange={(event) => { try { files.setText(doc.key, event.target.value); } catch (cause) { setError(cause instanceof Error ? cause.message : '无法修改。'); } }} />}
      {doc.conflict && <p className="text-xs text-destructive">服务端已有不同版本，未覆盖；草稿仍保留。重新读取需明确放弃本地修改。</p>}
      <p className="text-xs text-muted-foreground">发布只是不可变工件快照，不会正式保存农事。最多20份内存草稿，退出登录清除。</p>
      <details className="rounded-lg border p-3"><summary className="cursor-pointer text-sm font-medium">运行已保存的脚本（创建新任务副本）</summary><div className="mt-3 space-y-3">
        <p className="text-xs text-muted-foreground">入口：{doc.path}。勾选依赖才会复制，查看文件不等于选择依赖。须通过原生 Bash 审批。</p>
        <Select value={runtime} onValueChange={(value) => setRuntime(value as ExecutionSpec['runtime'])}><SelectTrigger aria-label="脚本运行时"><SelectValue /></SelectTrigger><SelectContent>{caps.data?.workspace.runtimes.map((item) => <SelectItem key={item.name} value={item.name} disabled={!item.available}>{item.name}{item.available ? '' : '（未安装）'}</SelectItem>)}</SelectContent></Select>
        <label className="grid gap-1 text-xs">字符串 JSON 参数数组<Input value={args} onChange={(event) => setArgs(event.target.value)} aria-label="脚本参数JSON" /></label>
        <label className="grid gap-1 text-xs">额外相对依赖路径 JSON 数组<Input value={extra} onChange={(event) => setExtra(event.target.value)} aria-label="额外依赖JSON" /></label>
        <label className="grid gap-1 text-xs">超时（1–3600秒）<Input type="number" min={1} max={3600} value={timeout} onChange={(event) => setTimeoutValue(event.target.value)} aria-label="脚本超时秒数" /></label>
        <Button disabled={pending || dirty || doc.baseSha === null || !executable || run.session_id !== chat.activeSessionId || chat.busy || !chat.ready} onClick={() => setConfirm('execute')}>运行已保存版本</Button>
        {!executable && <p className="text-xs text-muted-foreground">入口扩展名、运行时或工具权限不满足条件；不会自动安装运行环境。</p>}
      </div></details>
    </section>}
    <RunLogs run={run} />
    <AlertDialog open={confirm !== null} onOpenChange={(open) => { if (!open) setConfirm(null); }}><AlertDialogContent><AlertDialogHeader><AlertDialogTitle>{confirm === 'execute' ? '运行已核对的保存版本？' : '放弃这份未保存修改？'}</AlertDialogTitle><AlertDialogDescription>{confirm === 'execute' ? `创建新任务并复制所选输入，随后重新审批。脚本具有宿主权限，可能产生副作用；参数为 ${args}。不是断点续跑。` : '本地草稿将被关闭或替换；不会覆盖服务端文件。此操作不能从本地撤销。'}</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel>取消</AlertDialogCancel><AlertDialogAction disabled={pending} onClick={() => { const action = confirm; setConfirm(null); if (!doc) return; if (action === 'discard') files.closeDraft(doc.key); else if (action === 'reload') void work(() => files.open(doc.sid, doc.rid, doc.path, true)); else if (action === 'execute') void work(execute); }}>{confirm === 'execute' ? '确认运行' : '确认放弃本地修改'}</AlertDialogAction></AlertDialogFooter></AlertDialogContent></AlertDialog>
  </section>;
}
