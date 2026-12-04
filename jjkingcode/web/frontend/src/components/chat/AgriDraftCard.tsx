import { useEffect, useState } from 'react';
import { apiRequest } from '@/lib/api';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useChatStore } from '@/store/useChatStore';
import { Button } from '@/components/ui/button';
import { MarkdownContent } from './MarkdownContent';

type FieldEvidence = {
  id: string;
  field: string;
  label: string;
  raw: string;
  attachment_id: string;
  attachment_version: string | null;
  playable: boolean;
  page?: number;
  sheet?: string;
  cell_range?: string;
  start_seconds?: number;
  end_seconds?: number;
};
type Saved = { status: 'saved'; record_id: string; save_mode: 'assigned' | 'unassigned' };
type Pending = {
  status: 'preview' | 'expired'; digest: string; markdown: string;
  warnings: { message: string }[]; possible_duplicates: unknown[]; field_evidence: FieldEvidence[];
};
type Draft = { preview_id: string } & (Saved | Pending);

export function AgriDraftCard({ sessionId, watch, busy }: { sessionId: string; watch: string; busy: boolean }) {
  const path = `/api/agri/drafts/${encodeURIComponent(sessionId)}`;
  const query = useOwnedQuery<{ draft: Draft | null }>(path, { watch });
  const draft = query.data?.draft;
  if (!draft) return null;
  if (draft.status === 'saved') {
    return <aside className="mx-4 mb-2 rounded-lg border px-3 py-2 text-xs" role="status" aria-label="农事保存结果">
      {draft.save_mode === 'assigned' ? '农事记录已保存' : '已暂存（待关联地块）'} · {draft.record_id}
    </aside>;
  }
  if (draft.status === 'expired') return <aside className="mx-4 mb-2 rounded-lg border px-3 py-2 text-xs">
    草稿已过期且未保存，请在对话中重新确认。
  </aside>;
  return <DraftReview key={draft.preview_id} path={path} draft={draft} busy={busy}
    onSaved={(receipt) => query.accept({ draft: { ...receipt, preview_id: draft.preview_id } })} refresh={query.refresh} />;
}

function DraftReview({ path, draft, busy, onSaved, refresh }: {
  path: string; draft: Pending & { preview_id: string }; busy: boolean; onSaved: (value: Saved) => void; refresh: () => void;
}) {
  const [warnings, setWarnings] = useState(false);
  const [duplicates, setDuplicates] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const [playing, setPlaying] = useState<string | null>(null);
  const confirm = async () => {
    const { activeSessionId, identityVersion, navigationVersion } = useChatStore.getState();
    const current = () => {
      const state = useChatStore.getState();
      return state.activeSessionId === activeSessionId && state.identityVersion === identityVersion && state.navigationVersion === navigationVersion;
    };
    setSending(true); setError('');
    try {
      const receipt = await apiRequest<Saved>(`${path}/${draft.preview_id}/confirm`, {
        method: 'POST', body: JSON.stringify({ digest: draft.digest, acknowledge_warnings: warnings, allow_duplicate: duplicates }),
      });
      if (current()) onSaved(receipt);
    } catch (cause) {
      if (current()) {
        setError(cause instanceof Error ? cause.message : '保存未确认，请刷新页面查看。');
        refresh();
      }
    } finally { if (current()) setSending(false); }
  };
  return <aside className="mx-4 mb-2 space-y-2 rounded-lg border bg-card px-3 py-2 text-xs" aria-label="待确认农事记录">
    <details className="max-h-[36dvh] overflow-auto">
      <summary className="cursor-pointer font-semibold">待确认农事记录 · 未保存</summary>
      <div className="mt-2"><MarkdownContent content={draft.markdown} /></div>
      <section className="mt-2 space-y-2 border-t pt-2" aria-label="原文依据">
        <h3 className="font-semibold">原文依据</h3>
        <p className="text-muted-foreground">仅显示原文中可直接对照的片段。</p>
        {draft.field_evidence.length === 0 && <p>暂无可对照的原文片段。</p>}
        {draft.field_evidence.map((source) => <div key={source.id} className="rounded border p-2">
          <p className="break-words"><strong title={source.field}>{source.label}：</strong>{source.raw}</p>
          {source.page != null && <p>PDF 第 {source.page} 页</p>}
          {source.sheet && <p>{source.sheet} {source.cell_range}</p>}
          {source.start_seconds != null && <p>音频 {source.start_seconds.toFixed(1)} 秒{source.end_seconds != null && `–${source.end_seconds.toFixed(1)} 秒`}</p>}
          {source.playable && source.attachment_version && <>
            <Button size="sm" variant="ghost" onClick={() => setPlaying(playing === source.id ? null : source.id)}>
              {playing === source.id ? '关闭' : '听原音'}
            </Button>
            {playing === source.id && <EvidenceAudio source={source} path={path} version={source.attachment_version} />}
          </>}
        </div>)}
      </section>
      {!!draft.warnings.length && <label className="mt-2 flex items-center gap-2"><input type="checkbox" checked={warnings}
        onChange={(event) => setWarnings(event.target.checked)} />已确认上述提醒</label>}
      {!!draft.possible_duplicates.length && <label className="mt-2 flex items-center gap-2"><input type="checkbox" checked={duplicates}
        onChange={(event) => setDuplicates(event.target.checked)} />确认非重复记录</label>}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button size="sm" disabled={busy || sending || (!!draft.warnings.length && !warnings) || (!!draft.possible_duplicates.length && !duplicates)}
          onClick={() => void confirm()}>{sending ? '保存中…' : '确认保存'}</Button>
        <span className="text-muted-foreground">如需修改，请在对话中补充说明。</span>
      </div>
    </details>
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </aside>;
}

function EvidenceAudio({ source, path, version }: { source: FieldEvidence; path: string; version: string }) {
  const [audio, setAudio] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const uri = `${path}/evidence?${new URLSearchParams({ attachment_id: source.attachment_id, version })}`;
  useEffect(() => {
    const control = new AbortController();
    let objectUrl: string | undefined;
    void (async () => {
      try {
        const result = await fetch(uri, { credentials: 'same-origin', signal: control.signal });
        if (!result.ok) throw new Error('Evidence unavailable');
        const blob = await result.blob();
        if (control.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setAudio(objectUrl);
      } catch {
        if (!control.signal.aborted) setError(true);
      }
    })();
    return () => { control.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [uri]);
  if (error) return <p role="alert">原音无法播放，请查看原附件。</p>;
  if (!audio) return <p role="status">加载原音中…</p>;
  return <audio controls preload="metadata" className="max-w-full" aria-label={`原音：${source.label}`} src={audio}
    onLoadedMetadata={(event) => {
      if (source.start_seconds != null) event.currentTarget.currentTime = source.start_seconds;
    }}
    onTimeUpdate={(event) => {
      if (source.end_seconds != null && event.currentTarget.currentTime >= source.end_seconds) event.currentTarget.pause();
    }}
    onError={() => setError(true)} />;
}
