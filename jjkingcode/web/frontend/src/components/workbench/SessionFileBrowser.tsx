import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, FolderOpen, RefreshCw } from 'lucide-react';
import type { BrowserDocument, BrowserEntry, BrowserListing, FileImportReply } from '@/generated/protocol';
import { fileBrowserUrl, fileRequest } from '@/lib/fileBrowser';
import { apiRequest } from '@/lib/api';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useReferenceStore } from '@/store/useReferenceStore';
import { draftDirty, fileKey, useFileStore } from '@/store/useFileStore';
import { useMediaStore } from '@/store/useMediaStore';
import type { AttachmentInfo } from '@/store/useMediaStore';
import type { RunDetail } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { EmptyState, ErrorNotice, Loading } from '@/components/Feedback';
import { FileIcon } from '@/components/chat/FileIcon';

const sizes = (bytes: number | null) => bytes === null ? '—' : bytes < 1024 ? `${bytes} B` : bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
const sourceNames: Record<BrowserEntry['source'], string> = { folder: '目录', input: '版本输入', run: '任务工作文件', artifact: '已发布结果', history: '公开历史导出', upload: '私有上传', attachment: '已有附件（按原流程校对／引用）' };

export function SessionFileBrowserBody({ sid, initialSpace, onPick }: {
  sid: string; initialSpace: 'session' | 'uploads'; onPick?: (entry: BrowserEntry) => void;
}) {
  const [space, setSpace] = useState(initialSpace);
  const [path, setPath] = useState('');
  const [location, setLocation] = useState('');
  const [listing, setListing] = useState<BrowserListing | null>(null);
  const [selected, setSelected] = useState<BrowserEntry | null>(null);
  const [document, setDocument] = useState<BrowserDocument | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [reading, setReading] = useState(false);
  const [version, setVersion] = useState(0);
  const [copyPath, setCopyPath] = useState('');
  const rid = useWorkbenchStore((state) => state.selectedRunId);
  const run = useOwnedQuery<RunDetail>(rid ? `/api/runs/${encodeURIComponent(rid)}` : null, { pollMs: 2000 });
  const actions = useRef(new Set<AbortController>());
  const listingRevision = useRef(0), readingRevision = useRef(0);
  const alive = useRef(true);
  const identity = useChatStore((state) => state.identityVersion);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; for (const controller of actions.current) controller.abort(); actions.current.clear(); };
  }, []);
  useEffect(() => {
    const controller = new AbortController(), ticket = ++listingRevision.current;
    setLoading(true); setError(null); setListing(null);
    void fileRequest<BrowserListing>(fileBrowserUrl(sid, space, path), { signal: controller.signal }).then((result) => {
      if (controller.signal.aborted || listingRevision.current !== ticket) return;
      if (!('entries' in result) || result.session_id !== sid || result.space !== space || result.path !== path) throw new Error('文件列表上下文不一致。');
      setListing(result);
    }).catch((cause) => { if (!controller.signal.aborted && listingRevision.current === ticket) setError(cause instanceof Error ? cause.message : '无法读取目录。'); })
      .finally(() => { if (!controller.signal.aborted && listingRevision.current === ticket) setLoading(false); });
    return () => controller.abort();
  }, [sid, space, path, version, identity]);
  useEffect(() => {
    if (!selected) { setDocument(null); return; }
    const controller = new AbortController(), ticket = ++readingRevision.current;
    setReading(true); setDocument(null); setError(null);
    void fileRequest<BrowserDocument>(fileBrowserUrl(sid, space, selected.path, 'file'), { signal: controller.signal }).then((result) => {
      if (!controller.signal.aborted && readingRevision.current === ticket) {
        if (!('text' in result) || result.name !== selected.name || (selected.reference && result.sha256 !== selected.reference.sha256)) throw new Error('文件预览的身份或版本不一致。');
        setDocument(result);
      }
    }).catch((cause) => { if (!controller.signal.aborted && readingRevision.current === ticket) setError(cause instanceof Error ? cause.message : '无法预览此文件。'); })
      .finally(() => { if (!controller.signal.aborted && readingRevision.current === ticket) setReading(false); });
    return () => controller.abort();
  }, [sid, space, selected, identity]);
  const navigate = (next: string) => {
    listingRevision.current++; readingRevision.current++;
    const target = next.trim();
    setPath(target === '.' ? '' : target); setLocation(target === '.' ? '' : target); setSelected(null); setDocument(null); setReading(false); setError(null);
    setVersion((value) => value + 1);
  };
  const choose = (entry: BrowserEntry) => {
    if (entry.kind === 'directory') return navigate(entry.path);
    readingRevision.current++;
    setSelected({ ...entry }); setDocument(null); setCopyPath(entry.name);
  };
  const act = async (operation: (signal: AbortSignal) => Promise<void>) => {
    const controller = new AbortController(); actions.current.add(controller);
    const navigation = useChatStore.getState().navigationVersion;
    setBusy(true); setError(null);
    try { await operation(controller.signal); }
    catch (cause) {
      const current = useChatStore.getState();
      if (alive.current && !controller.signal.aborted && identity === current.identityVersion && navigation === current.navigationVersion) setError(cause instanceof Error ? cause.message : '文件操作未确认。');
    } finally { actions.current.delete(controller); if (alive.current && !controller.signal.aborted) setBusy(false); }
  };
  const close = () => useWorkbenchStore.getState().setFilesBrowserOpen(false);
  const canCopy = !!selected?.reference && !!run.data?.editable && run.data.session_id === sid;
  return <div className="flex min-h-0 flex-1 flex-col gap-3">
    <Tabs value={space} onValueChange={(value) => { setSpace(value as typeof space); navigate(''); }}><TabsList className="grid w-full grid-cols-2">
      <TabsTrigger value="session">会话目录</TabsTrigger><TabsTrigger value="uploads">本人上传池</TabsTrigger>
    </TabsList></Tabs>
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" variant="outline" disabled={!path || space !== 'session'} onClick={() => navigate(path.split('/').slice(0, -1).join('/'))}><ArrowLeft />上一级</Button>
      <Button size="sm" variant="ghost" onClick={() => navigate('')}><FolderOpen />根目录</Button>
      <Button size="icon-sm" variant="ghost" aria-label="刷新会话文件" onClick={() => {
        listingRevision.current++; readingRevision.current++; setVersion((value) => value + 1);
        if (selected) { setDocument(null); setSelected({ ...selected }); }
        if (rid) run.refresh();
      }}><RefreshCw /></Button>
      <span className="min-w-0 break-all text-xs text-muted-foreground">{space === 'session' ? `会话 ${sid.slice(0, 8)} /${path}` : '本人全部上传资料；不随切换会话自动引用'}</span>
    </div>
    {space === 'session' && <form className="flex gap-2" onSubmit={(event) => { event.preventDefault(); navigate(location); }}>
      <Input aria-label="会话相对目录" value={location} onChange={(event) => setLocation(event.target.value)} placeholder="例如 skill_inputs 或 skill_outputs/任务编号" />
      <Button type="submit" variant="outline">打开目录</Button>
    </form>}
    <ErrorNotice message={error} />
    <div className="grid min-h-0 flex-1 gap-3 overflow-auto lg:grid-cols-2">
      <section className="min-w-0 space-y-2" aria-label="会话文件列表">
        {loading ? <Loading text="读取文件目录…" /> : listing?.entries.length === 0 ? <EmptyState>该目录尚无文件。</EmptyState> : listing?.entries.map((entry) => <button key={entry.path} type="button"
          className={`flex w-full min-w-0 items-center gap-2 rounded-lg border p-3 text-left text-xs ${selected?.path === entry.path ? 'bg-accent' : 'hover:bg-muted/50'}`}
          data-session-file-path={entry.path} onClick={() => choose(entry)}>
          <FileIcon filename={entry.name} isDirectory={entry.kind === 'directory'} className="size-4 shrink-0" />
          <span className="min-w-0 flex-1 break-all"><strong>{entry.name}</strong><span className="mt-1 block text-muted-foreground">{sourceNames[entry.source]} · {entry.kind === 'directory' ? '目录' : sizes(entry.size_bytes)}</span></span>
        </button>)}
        {listing?.truncated && <p className="text-xs text-muted-foreground">列表超过500项，只展示前500项；请缩小目录或使用原任务／工件索引查找，未删除其他文件。</p>}
      </section>
      <section className="min-w-0 space-y-3 rounded-lg border p-3" aria-label="会话文件预览">
        {!selected ? <EmptyState>选择文件预览、下载或明确引用。工作文件须先发布为不可变结果，才能作为版本输入引用。</EmptyState> : <>
          <h3 className="break-all text-sm font-semibold">{selected.name}</h3>
          <p className="text-xs text-muted-foreground">{sourceNames[selected.source]} · {sizes(selected.size_bytes)}；此浏览器只读，不会执行文件。</p>
          {reading ? <Loading text="核对版本并读取预览…" /> : document && <>
            {document.text === null ? <p className="text-xs text-muted-foreground">{document.reason}</p> : <pre className="max-h-[30dvh] overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-2 font-mono text-xs">{document.text}</pre>}
            {document.truncated && <p role="status" className="text-xs text-muted-foreground">{document.reason}</p>}
            {document.sha256 && <p className="break-all font-mono text-[10px] text-muted-foreground">完整文件 SHA-256：{document.sha256}</p>}
          </>}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" asChild><a href={fileBrowserUrl(sid, space, selected.path, 'download')}>下载原文件</a></Button>
            {selected.reference && onPick && <Button size="sm" disabled={busy || reading || !document} onClick={() => onPick(selected)}>加入地图导入清单</Button>}
            {selected.reference && !onPick && <Button size="sm" disabled={busy || reading || !document} onClick={() => {
              if (useReferenceStore.getState().add(sid, selected.reference!, selected.name, selected.size_bytes ?? 0)) {
                close(); useWorkbenchStore.getState().setMobileView('chat');
                requestAnimationFrame(() => documentGlobalFocus());
              } else setError(useReferenceStore.getState().error);
            }}>引用到本轮对话</Button>}
            {selected.attachment_id && !onPick && <Button size="sm" variant="outline" disabled={busy || !selected.session_id} onClick={() => { void act(async (signal) => {
              const navigation = useChatStore.getState().navigationVersion;
              const result = await apiRequest<{ attachment: AttachmentInfo }>(`/api/attachments/${encodeURIComponent(selected.attachment_id!)}/metadata`, { signal });
              if (result.attachment.id !== selected.attachment_id || result.attachment.session_id !== selected.session_id) throw new Error('附件所属会话已变化。');
              if (signal.aborted || identity !== useChatStore.getState().identityVersion || navigation !== useChatStore.getState().navigationVersion) return;
              useMediaStore.getState().acceptUploaded(selected.session_id!, result.attachment, identity);
              close();
              if (useChatStore.getState().activeSessionId !== selected.session_id) useChatStore.getState().connectSession(selected.session_id!);
              useWorkbenchStore.getState().setMobileView('chat');
            }); }}>回所属会话校对／引用</Button>}
            {selected.reference && !onPick && <Button size="sm" variant="ghost" onClick={() => {
              const reference = selected.reference!;
              if (useWorkbenchStore.getState().openPreview(reference.kind === 'artifact' ? 'artifact' : 'data', reference.id, reference.sha256, selected.name)) close();
              else setError(useWorkbenchStore.getState().previewError);
            }}>{selected.artifact_id ? '用工件查看器打开' : '在预览标签中打开'}</Button>}
            {selected.run_id && !onPick && <Button size="sm" variant="ghost" onClick={() => { close(); useWorkbenchStore.getState().openFiles(selected.run_id!); }}>到任务编辑／发布</Button>}
          </div>
          {selected.reference && selected.name.toLowerCase().endsWith('.viz') && <p className="text-xs text-muted-foreground">.viz查看器使用发布时固定的依赖包；本轮文件引用仍只交付原始声明，不会隐式把全部依赖发送给Agent。需要计算时请明确提供数据文件。</p>}
          {selected.attachment_id && <p className="text-xs text-muted-foreground">这里仅展示原附件，不以普通资料引用绕过校对要求。{!selected.session_id && '原会话已删除，仍可下载；如需重新引用，请上传到当前会话并按原规则处理。'}</p>}
          {selected.reference && !onPick && <section className="space-y-2 rounded-lg border p-2 text-xs">
            <p>可复制为当前已结束任务的工作文件，原上传／工件不变；复制不运行脚本，不覆盖同名文件。</p>
            {run.data && <p className="text-muted-foreground">目标任务：{run.data.title} · {run.data.id.slice(0, 8)}</p>}
            <Input aria-label="复制后的任务相对路径" value={copyPath} onChange={(event) => setCopyPath(event.target.value)} />
            <Button size="sm" variant="outline" disabled={!canCopy || busy || !copyPath.trim()} onClick={() => { void act(async (signal) => {
              const current = useChatStore.getState(), navigation = current.navigationVersion;
              const local = useFileStore.getState().documents[fileKey(sid, rid!, copyPath.trim())];
              if (local && draftDirty(local)) throw new Error('目标路径有未保存草稿，请先保存或另选名称；没有覆盖草稿。');
              const result = await fileRequest<FileImportReply>(`/api/session-files/${encodeURIComponent(sid)}/import/${encodeURIComponent(rid!)}`, {
                method: 'POST', signal, body: JSON.stringify({ reference: selected.reference, path: copyPath.trim() }),
              });
              if (!('saved' in result) || !result.saved) throw new Error('复制尚未确认。');
              if (signal.aborted || current.identityVersion !== useChatStore.getState().identityVersion || navigation !== useChatStore.getState().navigationVersion) return;
              await useFileStore.getState().open(sid, rid!, result.path);
              if (signal.aborted || navigation !== useChatStore.getState().navigationVersion) return;
              close(); useWorkbenchStore.getState().openFiles(rid!);
            }); }}>复制到当前任务</Button>
            {!canCopy && <p className="text-muted-foreground">先在文件工作区选择同一会话中已结束且可编辑的任务；也可直接引用，让Agent按需读取。</p>}
          </section>}
        </>}
      </section>
    </div>
  </div>;
}
function documentGlobalFocus() { document.getElementById('prompt-input')?.focus(); }

export function SessionFileBrowserDialog() {
  const open = useWorkbenchStore((state) => state.filesBrowserOpen);
  const initialSpace = useWorkbenchStore((state) => state.filesBrowserSpace);
  const { activeSessionId: sid, ensureSession } = useActiveChat();
  const identity = useChatStore((state) => state.identityVersion);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    if (open) setError(null);
    if (open && !sid) void ensureSession().catch((cause) => { if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '无法建立文件会话。'); });
    return () => controller.abort();
  }, [open, sid, ensureSession, identity]);
  return <Dialog open={open} onOpenChange={(value) => useWorkbenchStore.getState().setFilesBrowserOpen(value)}>
    <DialogContent className="flex h-[85dvh] w-[95vw] max-w-none flex-col overflow-hidden sm:max-w-5xl">
      <DialogHeader><DialogTitle>会话与上传文件</DialogTitle><DialogDescription>输入按版本保存，输出按任务隔离，工件为不可变快照。引用并发送后，读取内容可能交给当前云端模型；历史JSONL不含私有model_content字段。</DialogDescription></DialogHeader>
      <ErrorNotice message={error} />
      {sid ? <SessionFileBrowserBody key={`${identity}:${sid}:${initialSpace}`} sid={sid} initialSpace={initialSpace} /> : <Loading text="建立文件会话…" />}
    </DialogContent>
  </Dialog>;
}
