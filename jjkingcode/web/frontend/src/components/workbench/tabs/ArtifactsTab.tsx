import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useActiveChat } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { ArtifactItem } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { EmptyState, ErrorNotice, Loading, display } from '@/components/Feedback';
import { PreviewTabs } from '../PreviewTabs';

export function ArtifactsTab() {
  const { activeSessionId: sid, resourceVersion } = useActiveChat();
  const { scope, activePreviewKey: selected, openPreview } = useWorkbenchStore();
  const [offset, setOffset] = useState(0);
  useEffect(() => { setOffset(0); }, [scope, sid]);
  const path = selected || (scope === 'session' && !sid) ? null : `/api/artifacts?limit=50&offset=${offset}${scope === 'session' ? `&session_id=${encodeURIComponent(sid!)}` : ''}`;
  const index = useOwnedQuery<{ artifacts: ArtifactItem[] }>(path, { watch: resourceVersion, pollMs: 4000 });
  return <div className="min-w-0">
    <PreviewTabs />
    {!selected && <section className="space-y-4 p-4" aria-label="已发布工件">
      <div className="flex items-center justify-between"><h2 className="font-semibold">已发布结果</h2><Button size="icon" variant="ghost" aria-label="刷新工件" onClick={index.refresh}><RefreshCw /></Button></div>
      <p className="text-xs leading-relaxed text-muted-foreground">只显示服务端真实登记的不可变工件；编辑工作文件不会覆盖旧结果，发布工件不等于正式农事提交。最多同时打开10个预览标签。</p>
      <ErrorNotice message={index.error} onRetry={index.refresh} />
      {!path && <EmptyState>请选择会话，或切换为“本人全部”查看历史结果。</EmptyState>}
      {index.loading && !index.data && <Loading />}
      {index.data?.artifacts.length === 0 && <EmptyState>暂无已发布结果。</EmptyState>}
      {index.data?.artifacts.map((artifact) => <button key={artifact.id} type="button" className="block w-full space-y-2 rounded-lg border bg-card p-3 text-left hover:bg-muted/40" data-artifact-id={artifact.id}
        onClick={() => openPreview('artifact', artifact.id, artifact.sha256, artifact.filename)}>
        <div className="flex items-start justify-between gap-2"><span className="min-w-0 break-all text-sm font-medium">{display(artifact.metadata?.title ?? artifact.filename)}</span><Badge variant="outline">{artifact.kind}</Badge></div>
        <p className="text-xs text-muted-foreground">{artifact.filename} · {artifact.size_bytes} B</p>
      </button>)}
      <div className="flex justify-between"><Button variant="outline" size="sm" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>上一页</Button><Button variant="outline" size="sm" disabled={(index.data?.artifacts.length ?? 0) < 50} onClick={() => setOffset(offset + 50)}>下一页</Button></div>
    </section>}
  </div>;
}
