import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, Download, ExternalLink, MapPin } from 'lucide-react';
import type { GeoJsonObject } from 'geojson';
import type { PreviewResponse } from '@/generated/protocol';
import type { PreviewTab, PreviewViewState } from '@/types/preview';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { parsePreview, previewUrl } from '@/lib/previews';
import { openAssetSpatialInMap } from '@/lib/openInMap';
import { useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { ErrorNotice, Loading, EmptyState, display } from '@/components/Feedback';
import { TableViewer } from '@/components/viewers/TableViewer';
import { RasterAssetViewer } from '@/components/viewers/RasterAssetViewer';
import { VectorAssetViewer } from '@/components/viewers/VectorAssetViewer';
import { SafeHtmlFrame } from '@/components/viewers/SafeHtmlFrame';
import { MarkdownContent } from '@/components/chat/MarkdownContent';
import { WorkbookReview, type WorkbookRevision } from './WorkbookReview';

const ChartViewer = lazy(() => import('@/components/viewers/ChartViewer').then((module) => ({ default: module.ChartViewer })));
const VizViewer = lazy(() => import('@/components/viewers/VizViewer').then((module) => ({ default: module.VizViewer })));

export function ArtifactPreview({
  target,
  epoch,
  embedded = false,
  mapClassName,
  onResolved,
}: {
  target: PreviewTab;
  epoch: number;
  embedded?: boolean;
  mapClassName?: string;
  onResolved?: (value: PreviewResponse) => void;
}) {
  const initialShaRef = useRef(target.sha256);
  const lastKeyRef = useRef(target.key);
  if (lastKeyRef.current !== target.key) {
    lastKeyRef.current = target.key;
    initialShaRef.current = target.sha256;
  }
  const initialSha = initialShaRef.current;
  const [localView, setLocalView] = useState<PreviewViewState>(() => target.view);
  useEffect(() => {
    setLocalView(target.view);
    // Reset embedded view state only when the preview target changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target.key]);
  const activeView = embedded ? localView : target.view;
  const query: Record<string, string> = {};
  if (activeView.page) query.page = String(activeView.page);
  if (activeView.sheet) query.sheet = activeView.sheet;
  const path = previewUrl({ ...target, sha256: initialSha }, 'preview', query);
  const preview = useOwnedQuery(path, { parse: parsePreview });
  const [imageError, setImageError] = useState<string | null>(null);
  const raw = preview.data;
  const mismatch = raw && (raw.asset.id !== target.id || raw.asset.source !== target.source || (target.sha256 && raw.asset.sha256 !== target.sha256));
  const value = !mismatch && !preview.error ? raw : undefined;
  const save = useCallback((view: Partial<PreviewViewState>) => {
    if (embedded) {
      setLocalView((prev) => ({ ...prev, ...view }));
      return;
    }
    useWorkbenchStore.getState().updatePreviewView(target.key, view, epoch);
  }, [embedded, target.key, epoch]);
  const onResolvedRef = useRef(onResolved);
  onResolvedRef.current = onResolved;
  useEffect(() => {
    if (!value) return;
    if (!embedded) {
      useWorkbenchStore.getState().resolvePreview(target.key, value.asset.sha256, value.asset.filename, epoch);
    }
    onResolvedRef.current?.(value);
  }, [value, embedded, target.key, epoch]);
  useEffect(() => setImageError(null), [target.key]);
  const asset = value?.asset;
  const review = asset?.metadata.workbook_review;
  const revision = typeof review === 'object' && review && 'version' in review && review.version === 1
    ? review as WorkbookRevision : null;
  const version = asset ? { ...target, sha256: asset.sha256 } : target;

  const handleOpenInMap = async () => {
    const sid = useChatStore.getState().activeSessionId;
    if (!sid || !value) return;
    if (value.kind !== 'geojson' && value.kind !== 'raster') return;
    try {
      await openAssetSpatialInMap({
        sid,
        source: target.source === 'artifact' ? 'artifact' : 'data',
        assetId: target.id,
        sha256: value.asset.sha256,
        filename: asset?.filename ?? target.label,
        kindHint: value.kind,
        existingGeoJson: value.kind === 'geojson' ? value.data : undefined,
      });
    } catch (err) {
      setImageError(err instanceof Error ? err.message : '加载遥感信息失败。');
    }
  };

  return <section className={embedded ? 'min-w-0 space-y-3 isolate' : 'min-w-0 space-y-4 p-4 isolate'} aria-label={embedded ? undefined : '结果预览'} data-preview-key={target.key}>
    {!embedded && <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="ghost" onClick={() => useWorkbenchStore.getState().backToArtifacts()}><ArrowLeft />文件列表</Button>
        {(value?.kind === 'geojson' || value?.kind === 'raster') && (
          <Button size="sm" variant="default" onClick={handleOpenInMap}>
            <MapPin className="mr-1 h-3.5 w-3.5" /> 在地图中打开
          </Button>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button asChild size="sm" variant="outline"><a href={previewUrl(version, 'download')} download><Download />下载原文件</a></Button>
        {asset?.run_id && <Button size="sm" variant="outline" onClick={() => {
          useWorkbenchStore.getState().setActiveTab('runs');
        }}><ExternalLink />查看时间线</Button>}
      </div>
    </div>}
    <ErrorNotice message={mismatch ? '预览与当前文件不一致，请重试。' : preview.error ?? imageError} onRetry={preview.refresh} />
    {!value && preview.loading && <Loading />}
    {value && <>
      {!embedded && <>
        <h2 className="break-all font-semibold">{display(asset!.metadata.title ?? asset!.filename)}</h2>
        <p className="text-xs text-muted-foreground">{asset!.filename} · {asset!.size_bytes} B</p>
      </>}
      {value.truncated && <p role="status" className="rounded-lg border bg-accent/30 p-3 text-xs">预览仅显示部分内容，请下载查看完整文件。</p>}
      {value.reason && <p role="status" className="text-xs text-muted-foreground">{value.reason}</p>}
      <Suspense fallback={<Loading text="加载中…" />}>
        {value.kind === 'chart' && <ChartViewer artifactId={target.id} spec={value.data}
          initialState={activeView.chart} onStateChange={(chart) => save({ chart })}
          tablePage={activeView.chartTablePage} onTablePageChange={(chartTablePage) => save({ chartTablePage })} />}
        {value.kind === 'geojson' && <VectorAssetViewer data={value.data as unknown as GeoJsonObject}
          initialState={activeView.map} onStateChange={(map) => save({ map })} />}
        {value.kind === 'raster' && <RasterAssetViewer target={{ ...target, sha256: value.asset.sha256 }}
          initialState={activeView.map} onStateChange={(map) => save({ map })} mapClassName={mapClassName} />}
      </Suspense>
      {value.kind === 'table' && <TableViewer columns={value.columns} rows={value.rows}
        initialPage={activeView.tablePage} onPageChange={(tablePage) => save({ tablePage })} />}
      {value.kind === 'text' && (asset!.filename.toLowerCase().endsWith('.md') || asset!.content_type.includes('markdown')
        ? <MarkdownContent content={value.text} /> : <pre className="max-h-[65dvh] overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 font-mono text-xs">{value.text}</pre>)}
      {value.kind === 'html' && <SafeHtmlFrame artifactId={target.id} contentUrl={previewUrl(version, 'content')} title={asset!.filename} />}
      {value.kind === 'image' && <img src={previewUrl(version, 'content')} alt={asset!.filename} className="max-w-full rounded-lg border" onError={() => setImageError('图片无法读取，请检查权限或重新加载。')} />}
      {value.kind === 'download' && !value.reason && <EmptyState>此格式不支持在线预览，请下载查看。</EmptyState>}
      {value.kind === 'document' && <section className="space-y-3" aria-label="PDF按页文字预览">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Button size="sm" variant="outline" disabled={value.page <= 1} onClick={() => save({ page: value.page - 1 })}>上一页</Button>
          <span>第{value.page_count ? value.page : 0} / {value.page_count}页</span>
          <Button size="sm" variant="outline" disabled={value.page >= value.page_count} onClick={() => save({ page: value.page + 1 })}>下一页</Button>
        </div>
        {value.status === 'needs_ocr' ? <EmptyState>此页无可提取文字（可能为扫描件）。</EmptyState>
          : <pre className="max-h-[60dvh] overflow-auto whitespace-pre-wrap break-words rounded border p-3 text-xs">{value.text}</pre>}
      </section>}
      {value.kind === 'workbook' && <section className="space-y-3" aria-label="XLSX工作表预览">
        <label className="flex flex-wrap items-center gap-2 text-xs">工作表<select className="max-w-full rounded border bg-background p-2" aria-label="选择工作表" value={value.sheet}
          onChange={(event) => save({ sheet: event.target.value, tablePage: 0 })}>{value.sheets.map((name) => <option key={name}>{name}</option>)}</select></label>
        {target.source === 'artifact' && revision && value.asset.session_id
          ? <WorkbookReview key={`${target.id}:${value.sheet}`} id={target.id} sessionId={value.asset.session_id}
              sha256={value.asset.sha256} sheet={value.sheet} revision={revision} columns={value.columns} rows={value.rows}
              page={activeView.tablePage} onPage={(tablePage) => save({ tablePage })} />
          : <TableViewer key={value.sheet} columns={value.columns} rows={value.rows} initialPage={activeView.tablePage} onPageChange={(tablePage) => save({ tablePage })} />}
      </section>}
      {value.kind === 'viz' && <Suspense fallback={<Loading text="加载中…" />}><VizViewer preview={value} view={activeView} onChange={save} /></Suspense>}
    </>}
  </section>;
}
