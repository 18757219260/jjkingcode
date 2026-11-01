import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, Download, ExternalLink } from 'lucide-react';
import type { GeoJsonObject } from 'geojson';
import type { PreviewTab, PreviewViewState } from '@/types/preview';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { parsePreview, previewUrl } from '@/lib/previews';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { ErrorNotice, Loading, EmptyState, display } from '@/components/Feedback';
import { TableViewer } from '@/components/viewers/TableViewer';
import { RasterAssetViewer } from '@/components/viewers/RasterAssetViewer';
import { SafeHtmlFrame } from '@/components/viewers/SafeHtmlFrame';
import { MarkdownContent } from '@/components/chat/MarkdownContent';

const ChartViewer = lazy(() => import('@/components/viewers/ChartViewer').then((module) => ({ default: module.ChartViewer })));
const MapViewer = lazy(() => import('@/components/viewers/MapViewer').then((module) => ({ default: module.MapViewer })));
const VizViewer = lazy(() => import('@/components/viewers/VizViewer').then((module) => ({ default: module.VizViewer })));

export function ArtifactPreview({ target, epoch }: { target: PreviewTab; epoch: number }) {
  const initialSha = useRef(target.sha256).current;
  const query: Record<string, string> = {};
  if (target.view.page) query.page = String(target.view.page);
  if (target.view.sheet) query.sheet = target.view.sheet;
  const path = previewUrl({ ...target, sha256: initialSha }, 'preview', query);
  const preview = useOwnedQuery(path, { parse: parsePreview });
  const [imageError, setImageError] = useState<string | null>(null);
  const raw = preview.data;
  const mismatch = raw && (raw.asset.id !== target.id || raw.asset.source !== target.source || (target.sha256 && raw.asset.sha256 !== target.sha256));
  const value = !mismatch && !preview.error ? raw : undefined;
  const save = useCallback((view: Partial<PreviewViewState>) => useWorkbenchStore.getState().updatePreviewView(target.key, view, epoch), [target.key, epoch]);
  useEffect(() => {
    if (value) useWorkbenchStore.getState().resolvePreview(target.key, value.asset.sha256, value.asset.filename, epoch);
  }, [value, target.key, epoch]);
  useEffect(() => setImageError(null), [target.key]);
  const asset = value?.asset;
  const version = asset ? { ...target, sha256: asset.sha256 } : target;
  return <section className="min-w-0 space-y-4 p-4" aria-label="工件预览" data-preview-key={target.key}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <Button size="sm" variant="ghost" onClick={() => useWorkbenchStore.getState().backToArtifacts()}><ArrowLeft />结果列表</Button>
      <Button asChild size="sm" variant="outline"><a href={previewUrl(version, 'download')} download><Download />下载原文件</a></Button>
      {asset?.run_id && <Button size="sm" variant="outline" onClick={() => {
        const state = useWorkbenchStore.getState(); state.selectRun(asset.run_id); state.setActiveTab('runs');
      }}><ExternalLink />所属任务</Button>}
    </div>
    <ErrorNotice message={mismatch ? '预览响应的身份或文件版本不一致，已拒绝显示。' : preview.error ?? imageError} onRetry={preview.refresh} />
    {!value && preview.loading && <Loading />}
    {value && <>
      <h2 className="break-all font-semibold">{display(asset!.metadata.title ?? asset!.filename)}</h2>
      <p className="break-all font-mono text-[10px] text-muted-foreground">{asset!.filename} · {asset!.size_bytes} B · SHA-256 {asset!.sha256}</p>
      {value.truncated && <p role="status" className="rounded-lg border bg-accent/30 p-3 text-xs">预览已截断；下载原文件获取完整内容。</p>}
      {value.reason && <p role="status" className="text-xs text-muted-foreground">{value.reason}</p>}
      <Suspense fallback={<Loading text="正在加载本地可视化组件…" />}>
        {value.kind === 'chart' && <ChartViewer artifactId={target.id} spec={value.data}
          initialState={target.view.chart} onStateChange={(chart) => save({ chart })}
          tablePage={target.view.chartTablePage} onTablePageChange={(chartTablePage) => save({ chartTablePage })} />}
        {value.kind === 'geojson' && <MapViewer geoJson={value.data as unknown as GeoJsonObject}
          initialState={target.view.map} onStateChange={(map) => save({ map })} />}
        {value.kind === 'raster' && <RasterAssetViewer target={{ ...target, sha256: value.asset.sha256 }}
          initialState={target.view.map} onStateChange={(map) => save({ map })} />}
      </Suspense>
      {value.kind === 'table' && <TableViewer columns={value.columns} rows={value.rows}
        initialPage={target.view.tablePage} onPageChange={(tablePage) => save({ tablePage })} />}
      {value.kind === 'text' && (asset!.filename.toLowerCase().endsWith('.md') || asset!.content_type.includes('markdown')
        ? <MarkdownContent content={value.text} /> : <pre className="max-h-[65dvh] overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 font-mono text-xs">{value.text}</pre>)}
      {value.kind === 'html' && <><p className="text-xs text-muted-foreground">安全静态报告：脚本、外联和表单禁用；不继承应用脚本权限。</p><SafeHtmlFrame artifactId={target.id} contentUrl={previewUrl(version, 'content')} title={asset!.filename} /></>}
      {value.kind === 'image' && <img src={previewUrl(version, 'content')} alt={asset!.filename} className="max-w-full rounded-lg border" onError={() => setImageError('图片无法读取，请检查权限或重新加载。')} />}
      {value.kind === 'download' && !value.reason && <EmptyState>该格式仅提供下载，不执行文件或伪装成可预览内容。</EmptyState>}
      {value.kind === 'document' && <section className="space-y-3" aria-label="PDF按页文字预览">
        <p className="text-xs text-muted-foreground">本地按页提取文字，不代表PDF原始视觉版式；不执行内嵌脚本或链接。</p>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Button size="sm" variant="outline" disabled={value.page <= 1} onClick={() => save({ page: value.page - 1 })}>上一页</Button>
          <span>第{value.page_count ? value.page : 0} / {value.page_count}页</span>
          <Button size="sm" variant="outline" disabled={value.page >= value.page_count} onClick={() => save({ page: value.page + 1 })}>下一页</Button>
        </div>
        {value.status === 'needs_ocr' ? <EmptyState>此页没有可提取文字；扫描件需要另行OCR，本平台没有自动外发或识别。</EmptyState>
          : <pre className="max-h-[60dvh] overflow-auto whitespace-pre-wrap break-words rounded border p-3 text-xs">{value.text}</pre>}
      </section>}
      {value.kind === 'workbook' && <section className="space-y-3" aria-label="XLSX工作表预览">
        <label className="flex flex-wrap items-center gap-2 text-xs">工作表<select className="max-w-full rounded border bg-background p-2" aria-label="选择工作表" value={value.sheet}
          onChange={(event) => save({ sheet: event.target.value, tablePage: 0 })}>{value.sheets.map((name) => <option key={name}>{name}</option>)}</select></label>
        <p className="text-xs text-muted-foreground">公式仅显示原文，不执行或重新计算；外部工作簿链接禁用。</p>
        <TableViewer key={value.sheet} columns={value.columns} rows={value.rows} initialPage={target.view.tablePage} onPageChange={(tablePage) => save({ tablePage })} />
      </section>}
      {value.kind === 'viz' && <Suspense fallback={<Loading text="加载声明式可视化…" />}><VizViewer preview={value} view={target.view} onChange={save} /></Suspense>}
    </>}
  </section>;
}
