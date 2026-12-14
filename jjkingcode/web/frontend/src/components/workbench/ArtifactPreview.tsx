import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, Download, ExternalLink, MapPin } from 'lucide-react';
import type { GeoJsonObject } from 'geojson';
import type { PreviewResponse } from '@/generated/protocol';
import type { PreviewTab, PreviewViewState } from '@/types/preview';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { parsePreview, previewUrl } from '@/lib/previews';
import { isTemporalRasterFilename, openAssetSpatialInMap } from '@/lib/openInMap';
import { useChatStore } from '@/store/useChatStore';
import { openImageLightbox } from '@/store/useImageLightboxStore';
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
const VectorTileAssetViewer = lazy(() => import('@/components/viewers/VectorTileAssetViewer').then((module) => ({ default: module.VectorTileAssetViewer })));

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
  const [pdfPageDraft, setPdfPageDraft] = useState<string>('');
  const [pdfPageError, setPdfPageError] = useState<string | null>(null);
  const [temporalMapView, setTemporalMapView] = useState(false);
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
  useEffect(() => {
    setImageError(null);
    setPdfPageError(null);
    setTemporalMapView(false);
  }, [target.key]);
  const docPage = value?.kind === 'document' ? value.page : undefined;
  useEffect(() => {
    setPdfPageError(null);
    if (typeof docPage === 'number') setPdfPageDraft(String(docPage));
  }, [target.key, docPage]);
  const asset = value?.asset;
  const review = asset?.metadata.workbook_review;
  const revision = typeof review === 'object' && review && 'version' in review && review.version === 1
    ? review as WorkbookRevision : null;
  const version = asset ? { ...target, sha256: asset.sha256 } : target;

  const isTemporalText = value?.kind === 'text' && isTemporalRasterFilename(asset?.filename ?? '');

  const handleOpenInMap = async () => {
    const sid = useChatStore.getState().activeSessionId;
    if (!sid || !value) return;
    if (value.kind !== 'geojson' && value.kind !== 'raster' && value.kind !== 'vector_tiles' && !isTemporalText) return;
    try {
      await openAssetSpatialInMap({
        sid,
        source: target.source === 'artifact' ? 'artifact' : 'data',
        assetId: target.id,
        sha256: value.asset.sha256,
        filename: asset?.filename ?? target.label,
        kindHint: value.kind === 'text' ? 'raster' : value.kind,
        existingGeoJson: value.kind === 'geojson' ? value.data : undefined,
        existingVectorTile: value.kind === 'vector_tiles' ? value.info : undefined,
      });
    } catch (err) {
      setImageError(err instanceof Error ? err.message : '加载遥感信息失败。');
    }
  };

  return <section className={embedded ? 'min-w-0 space-y-3 isolate' : 'min-w-0 space-y-4 p-4 isolate'} aria-label={embedded ? undefined : '结果预览'} data-preview-key={target.key}>
    {!embedded && <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="ghost" onClick={() => useWorkbenchStore.getState().backToArtifacts()}><ArrowLeft />文件列表</Button>
        {(value?.kind === 'geojson' || value?.kind === 'raster' || value?.kind === 'vector_tiles' || isTemporalText) && (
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
      {value.reason && value.kind !== 'raster' && <p role="status" className="text-xs text-muted-foreground">{value.reason}</p>}
      <Suspense fallback={<Loading text="加载中…" />}>
        {value.kind === 'chart' && <ChartViewer artifactId={target.id} spec={value.data}
          initialState={activeView.chart} onStateChange={(chart) => save({ chart })}
          tablePage={activeView.chartTablePage} onTablePageChange={(chartTablePage) => save({ chartTablePage })} />}
        {value.kind === 'geojson' && <VectorAssetViewer data={value.data as unknown as GeoJsonObject}
          initialState={activeView.map} onStateChange={(map) => save({ map })} />}
        {value.kind === 'vector_tiles' && <VectorTileAssetViewer info={value.info}
          initialState={activeView.map} onStateChange={(map) => save({ map })} mapClassName={mapClassName} />}
        {value.kind === 'raster' && <RasterAssetViewer target={{ ...target, sha256: value.asset.sha256 }}
          initialState={activeView.map} onStateChange={(map) => save({ map })} mapClassName={mapClassName} />}
      </Suspense>
      {value.kind === 'table' && <TableViewer columns={value.columns} rows={value.rows}
        initialPage={activeView.tablePage} onPageChange={(tablePage) => save({ tablePage })} />}
      {value.kind === 'text' && isTemporalText ? (
        <div className="space-y-2">
          <div className="flex items-center gap-1">
            <Button
              type="button"
              size="sm"
              variant={!temporalMapView ? 'secondary' : 'outline'}
              className="h-7 px-2 text-xs"
              onClick={() => setTemporalMapView(false)}
            >
              元数据
            </Button>
            <Button
              type="button"
              size="sm"
              variant={temporalMapView ? 'secondary' : 'outline'}
              className="h-7 px-2 text-xs"
              onClick={() => setTemporalMapView(true)}
            >
              地图预览
            </Button>
          </div>
          {temporalMapView ? (
            <RasterAssetViewer
              target={{ ...target, sha256: value.asset.sha256 }}
              initialState={activeView.map}
              onStateChange={(map) => save({ map })}
              mapClassName={mapClassName}
            />
          ) : (
            <pre className="max-h-[65dvh] overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 font-mono text-xs">{value.text}</pre>
          )}
        </div>
      ) : value.kind === 'text' && (asset!.filename.toLowerCase().endsWith('.md') || asset!.content_type.includes('markdown')
        ? <MarkdownContent content={value.text} /> : <pre className="max-h-[65dvh] overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 font-mono text-xs">{value.text}</pre>)}
      {value.kind === 'html' && <SafeHtmlFrame artifactId={target.id} contentUrl={previewUrl(version, 'content')} title={asset!.filename} />}
      {value.kind === 'image' && <img src={previewUrl(version, 'content')} alt={asset!.filename} title="点击放大预览" className="max-w-full cursor-zoom-in rounded-lg border transition-opacity hover:opacity-95" onClick={() => openImageLightbox({ src: previewUrl(version, 'content'), alt: asset!.filename, downloadUrl: previewUrl(version, 'download') })} onError={() => setImageError('图片无法读取，请检查权限或重新加载。')} />}
      {value.kind === 'audio' && <div className="rounded-lg border bg-muted/20 p-3 space-y-2" aria-label="音频播放器">
        <audio controls preload="metadata" src={previewUrl(version, 'media')} className="w-full" />
      </div>}
      {value.kind === 'download' && !value.reason && <EmptyState>此格式不支持在线预览，请下载查看。</EmptyState>}
      {value.kind === 'document' && (() => {
        const lowerName = asset!.filename.toLowerCase();
        const isPdf = lowerName.endsWith('.pdf');
        const isPptx = lowerName.endsWith('.pptx');
        const docAriaLabel = isPdf ? 'PDF文档预览' : isPptx ? '演示文稿预览' : '文档预览';
        const canRenderPage = Boolean(value.renderable) && value.page_count > 0;
        const pdfMode: 'page' | 'text' = activeView.pdfMode ?? (canRenderPage ? 'page' : 'text');
        const submitJump = (rawPage: string) => {
          const parsed = Number.parseInt(rawPage, 10);
          if (!Number.isFinite(parsed) || parsed < 1 || parsed > value.page_count) {
            setPdfPageDraft(String(value.page));
            return;
          }
          if (parsed !== value.page) save({ page: parsed });
        };
        return <section className="space-y-3" aria-label={docAriaLabel}>
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <Button size="sm" variant="outline" disabled={value.page <= 1} onClick={() => save({ page: value.page - 1 })}>上一页</Button>
              <span>第</span>
              <input
                type="number"
                min={1}
                max={Math.max(1, value.page_count)}
                aria-label="跳转页码"
                value={pdfPageDraft}
                onChange={(e) => setPdfPageDraft(e.target.value)}
                onBlur={() => submitJump(pdfPageDraft)}
                onKeyDown={(e) => { if (e.key === 'Enter') submitJump(pdfPageDraft); }}
                className="h-7 w-14 rounded border bg-background px-1.5 text-center text-xs"
              />
              <span>/ {value.page_count} 页</span>
              <Button size="sm" variant="outline" disabled={value.page >= value.page_count} onClick={() => save({ page: value.page + 1 })}>下一页</Button>
            </div>
            {canRenderPage && <div className="inline-flex items-center rounded-md border bg-muted/40 p-0.5">
              <Button
                size="sm"
                variant={pdfMode === 'page' ? 'secondary' : 'ghost'}
                className="h-6 px-2 text-xs"
                onClick={() => save({ pdfMode: 'page' })}
              >页面视图</Button>
              <Button
                size="sm"
                variant={pdfMode === 'text' ? 'secondary' : 'ghost'}
                className="h-6 px-2 text-xs"
                onClick={() => save({ pdfMode: 'text' })}
              >文本视图</Button>
            </div>}
          </div>
          {pdfMode === 'page' && canRenderPage ? (
            pdfPageError ? (
              <ErrorNotice message={pdfPageError} />
            ) : (
              <div className="overflow-auto rounded-lg border bg-muted/20 p-2">
                <img
                  src={previewUrl(version, 'pdf-page', { page: String(value.page), dpi: '150' })}
                  alt={`${asset!.filename} 第 ${value.page} 页`}
                  className="mx-auto max-w-full rounded border bg-white shadow-xs"
                  onError={() => setPdfPageError('PDF 页面渲染失败，可切换文本视图或下载查看。')}
                />
              </div>
            )
          ) : (
            value.status === 'needs_ocr' ? <EmptyState>此页无可提取文字（可能为扫描件）。</EmptyState>
              : value.status === 'empty_document' ? <EmptyState>此页无文本内容。</EmptyState>
              : <pre className="max-h-[60dvh] overflow-auto whitespace-pre-wrap break-words rounded border p-3 text-xs">{value.text}</pre>
          )}
        </section>;
      })()}
      {value.kind === 'workbook' && <section className="space-y-3" aria-label="XLSX工作表预览">
        <label className="flex flex-wrap items-center gap-2 text-xs font-medium">工作表<select className="ink-select h-8 max-w-full px-2.5 text-xs font-normal" aria-label="选择工作表" value={value.sheet}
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
