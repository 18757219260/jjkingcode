import { useRef, useState } from 'react';
import { apiRequest, ApiError } from '@/lib/api';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { display, ErrorNotice } from '@/components/Feedback';
import { TableViewer } from '@/components/viewers/TableViewer';

type Literal = string | number | boolean | null;
type SourceCell = { path: string; sheet: string; cell: string; value: Literal; sha256: string; editable: boolean };
type CellDetail = { artifact_sha256: string; output: { sheet: string; cell: string }; sources: SourceCell[] };
type Diff = { sheet: string; cell: string; old: Literal; new: Literal };
export type WorkbookRevision = {
  version: 1; parent_artifact_id?: string; reason?: string; source?: { path: string; sheet: string; cell: string };
  old?: Literal; new?: Literal; changes?: Diff[]; unexpected?: Diff[];
};
const shown = (value: unknown) => value === null || value === '' ? '（空）' : display(value);
const sourceKey = (source: SourceCell) => JSON.stringify([source.path, source.sheet, source.cell]);

export function WorkbookReview({ id, sessionId, sha256, sheet, revision, columns, rows, page, onPage }: {
  id: string; sessionId: string; sha256: string; sheet: string; revision: WorkbookRevision;
  columns: string[]; rows: string[][]; page?: number; onPage: (page: number) => void;
}) {
  const [cell, setCell] = useState<string | null>(null);
  const chat = useActiveChat();
  const endpoint = `/api/artifacts/${encodeURIComponent(id)}/review`;
  const anchors = useOwnedQuery<{ cells: string[] }>(`${endpoint}?${new URLSearchParams({ sheet })}`);
  const detail = useOwnedQuery<CellDetail>(cell && `${endpoint}?${new URLSearchParams({ sheet, cell })}`);
  const [selected, setSelected] = useState<string | null>(null);
  const result = detail.data;
  const sources = result?.artifact_sha256 === sha256 ? result?.sources : undefined;
  const source = sources?.find((candidate) => sourceKey(candidate) === selected);
  const active = chat.activeSessionId === sessionId;
  return <>
    {revision.parent_artifact_id && <section className="space-y-1 rounded-lg border p-3 text-xs" aria-label="修改前后差异">
      <div className="flex flex-wrap items-center gap-2 font-semibold">已生成修改后的新版本
        <Button size="sm" variant="ghost" onClick={() => useWorkbenchStore.getState().openArtifact(revision.parent_artifact_id!)}>查看原文件</Button>
      </div>
      {revision.source && <p className="break-all">来源 {revision.source.path} · {revision.source.sheet}!{revision.source.cell}：{shown(revision.old)} → {shown(revision.new)}</p>}
      {revision.reason && <p className="break-words">修改说明：{revision.reason}</p>}
      {revision.changes?.length ? <ul>{revision.changes.map((item) => <li key={`${item.sheet}:${item.cell}`}>{item.sheet}!{item.cell}：{shown(item.old)} → {shown(item.new)}</li>)}</ul>
        : <p>受影响的单元格数值无变化。</p>}
      {!!revision.unexpected?.length && <p role="status">另有 {revision.unexpected.length} 个单元格数值变化，请检查脚本。</p>}
    </section>}
    <p className="text-xs text-muted-foreground">点击带下划线的单元格查看数据来源；修改后只重算当前表格，原文件不受影响。</p>
    <ErrorNotice message={anchors.error} onRetry={anchors.refresh} />
    <TableViewer columns={columns} rows={rows} initialPage={page} onPageChange={onPage}
      renderCell={(value, row, column) => {
        const address = `${columns[column]}${row}`;
        return anchors.data?.cells.includes(address)
          ? <button type="button" className="break-words text-left underline underline-offset-2" aria-label={`查看 ${sheet}!${address} 的来源`}
              aria-pressed={cell === address} onClick={() => { setCell(address); setSelected(null); }}>{shown(value)}</button>
          : display(value);
      }} />
    {cell && <section className="space-y-2 rounded-lg border p-3 text-xs" aria-label="结果单元格来源">
      <h3 className="font-semibold">{sheet}!{cell} 的来源</h3>
      {detail.loading && <p role="status">加载中…</p>}
      <ErrorNotice message={detail.error} onRetry={detail.refresh} />
      {sources?.map((item) => <div key={sourceKey(item)} className="flex flex-wrap items-center justify-between gap-2 rounded border px-2 py-1">
        <div className="min-w-0 break-all">{item.path} · {item.sheet}!{item.cell}：{shown(item.value)}</div>
        {item.editable ? <Button size="sm" variant="outline" onClick={() => setSelected(sourceKey(item))}>修改此数值</Button> : <span>只读</span>}
      </div>)}
      {source && !active && <Button size="sm" variant="outline" onClick={() => useChatStore.getState().connectSession(sessionId)}>前往所在对话</Button>}
      {source && active && <CorrectionForm key={sourceKey(source)} endpoint={endpoint} detail={result!} source={source}
        disabled={chat.busy || !chat.ready} />}
    </section>}
  </>;
}

function CorrectionForm({ endpoint, detail, source, disabled }: { endpoint: string; detail: CellDetail; source: SourceCell; disabled: boolean }) {
  const [kind, setKind] = useState(source.value === null ? 'empty' : typeof source.value);
  const [text, setText] = useState(source.value === null ? '' : String(source.value));
  const [reason, setReason] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const request = useRef<{ payload: string; key: string } | null>(null);
  const submit = async () => {
    let value: Literal = text;
    if (kind === 'number') {
      if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(text.trim()) || !Number.isFinite(Number(text))) {
        setError('请输入有效数字。'); return;
      }
      value = Number(text);
    } else if (kind === 'boolean') {
      if (text !== 'true' && text !== 'false') { setError('请选择真或假。'); return; }
      value = text === 'true';
    } else if (kind === 'empty') value = null;
    if (value === source.value) { setError('数值未变化，无需重算。'); return; }
    const body = { artifact_sha256: detail.artifact_sha256, output: detail.output,
      source: { path: source.path, sheet: source.sheet, cell: source.cell }, source_sha256: source.sha256, value, reason };
    const payload = JSON.stringify(body);
    if (request.current?.payload !== payload) request.current = { payload, key: crypto.randomUUID() };
    const { identityVersion, navigationVersion } = useChatStore.getState();
    const stillHere = () => {
      const state = useChatStore.getState();
      return identityVersion === state.identityVersion && navigationVersion === state.navigationVersion;
    };
    setPending(true); setError(null);
    try {
      const reply = await apiRequest<{ run_id: string }>(endpoint, {
        method: 'POST', body: JSON.stringify({ ...body, request_key: request.current.key }),
      });
      if (stillHere()) {
        useWorkbenchStore.getState().setActiveTab('runs');
      }
    } catch (cause) {
      if (cause instanceof ApiError) request.current = null;
      if (stillHere()) setError(cause instanceof Error ? cause.message : '提交未确认，请重试。');
    } finally { if (stillHere()) setPending(false); }
  };
  return <form className="space-y-3 rounded-lg border border-border/80 bg-background/60 p-3" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
    <p className="font-medium text-foreground">将修改 {source.sheet}!{source.cell} 并重新计算该表格。</p>
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-muted-foreground">新值类型</span>
      <Select value={kind} onValueChange={(next) => { setKind(next); if (next === 'boolean') setText('true'); }}>
        <SelectTrigger aria-label="新值类型" size="sm" className="h-8 w-28 text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="number">数字</SelectItem>
          <SelectItem value="string">文本</SelectItem>
          <SelectItem value="boolean">真 / 假</SelectItem>
          <SelectItem value="empty">空白</SelectItem>
        </SelectContent>
      </Select>
    </div>
    {kind === 'boolean' ? <div className="flex flex-wrap items-center gap-2">
      <span className="text-muted-foreground">来源新值</span>
      <Select value={text === 'false' ? 'false' : 'true'} onValueChange={setText}>
        <SelectTrigger aria-label="来源新值" size="sm" className="h-8 w-24 text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="true">真</SelectItem>
          <SelectItem value="false">假</SelectItem>
        </SelectContent>
      </Select>
    </div> : kind !== 'empty' && <label className="grid gap-1.5 font-medium">来源新值<Input className="h-8 text-xs font-normal" value={text} onChange={(event) => setText(event.target.value)} maxLength={512} /></label>}
    <label className="grid gap-1.5 font-medium">修改说明（选填）<Input className="h-8 text-xs font-normal" value={reason} onChange={(event) => setReason(event.target.value)} maxLength={300} /></label>
    <ErrorNotice message={error} />
    <Button size="sm" type="submit" className="ink-primary-btn h-8 px-4 text-xs" disabled={pending || disabled}>{pending ? '提交中…' : '确认修改并重算'}</Button>
  </form>;
}
