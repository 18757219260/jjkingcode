import { useCallback, useEffect, useRef, useState } from 'react';
import type { GeoJsonObject } from 'geojson';
import type { ProjectFileDocument } from '@/types/project';
import { apiRequest } from '@/lib/api';
import { openImageLightbox } from '@/store/useImageLightboxStore';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice, Loading } from '@/components/Feedback';
import { TableViewer } from '@/components/viewers/TableViewer';
import { RasterAssetViewer } from '@/components/viewers/RasterAssetViewer';
import { VectorAssetViewer } from '@/components/viewers/VectorAssetViewer';
import { VectorTileAssetViewer } from '@/components/viewers/VectorTileAssetViewer';

export interface ProjectFileLoadOptions {
  page?: number;
  sheet?: string;
  layer?: string;
}

export function isProjectDocSpatial(doc: ProjectFileDocument | null | undefined): boolean {
  return Boolean(
    (doc?.kind === 'geojson' && doc.data) ||
      (doc?.kind === 'vector_tiles' && doc.vector_tile) ||
      (doc?.kind === 'raster' && doc.sha256) ||
      (doc?.kind === 'text' && doc.raster_capable && doc.sha256),
  );
}

export function useProjectFileDocument(
  projectId: string | null | undefined,
  relPath: string | null | undefined,
  enabled = true,
) {
  const [doc, setDoc] = useState<ProjectFileDocument | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const ticketRef = useRef(0);

  const load = useCallback(
    async (options?: ProjectFileLoadOptions) => {
      if (!enabled || !projectId || !relPath) return;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const ticket = ++ticketRef.current;

      setLoading(true);
      setError(null);
      setNotFound(false);
      try {
        const params = new URLSearchParams({ path: relPath });
        if (options?.page !== undefined) params.set('page', String(options.page));
        if (options?.sheet !== undefined) params.set('sheet', options.sheet);
        if (options?.layer !== undefined) params.set('layer', options.layer);
        const res = await apiRequest<ProjectFileDocument>(
          `/api/projects/${encodeURIComponent(projectId)}/file?${params.toString()}`,
          { signal: controller.signal },
        );
        if (!controller.signal.aborted && ticketRef.current === ticket) {
          setDoc(res);
        }
      } catch (cause) {
        if (!controller.signal.aborted && ticketRef.current === ticket) {
          const status = (cause as { status?: number })?.status;
          if (status === 404) setNotFound(true);
          setError(cause instanceof Error ? cause.message : '无法加载文件。');
        }
      } finally {
        if (!controller.signal.aborted && ticketRef.current === ticket) {
          setLoading(false);
        }
      }
    },
    [enabled, projectId, relPath],
  );

  useEffect(() => {
    setDoc(null);
    setError(null);
    setNotFound(false);
    if (!enabled || !projectId || !relPath) {
      setLoading(false);
      return;
    }
    void load();
    return () => {
      abortRef.current?.abort();
    };
  }, [enabled, projectId, relPath, load]);

  return { doc, loading, error, notFound, load };
}

interface ProjectFilePreviewBodyProps {
  projectId: string;
  selectedPath: string;
  doc: ProjectFileDocument | null;
  loading: boolean;
  error: string | null;
  isFullscreen?: boolean;
  onReloadOptions?: (options: ProjectFileLoadOptions) => void;
  editableDraftText?: string;
  onEditableDraftChange?: (next: string) => void;
  csvEditMode?: boolean;
  onCsvEditModeChange?: (edit: boolean) => void;
  pdfMode?: 'page' | 'text';
  onPdfModeChange?: (mode: 'page' | 'text') => void;
  temporalPreviewMode?: 'meta' | 'map';
  onTemporalPreviewModeChange?: (mode: 'meta' | 'map') => void;
}

export function ProjectFilePreviewBody({
  projectId,
  selectedPath,
  doc,
  loading,
  error,
  isFullscreen = false,
  onReloadOptions,
  editableDraftText,
  onEditableDraftChange,
  csvEditMode: controlledCsvEditMode,
  onCsvEditModeChange,
  pdfMode: controlledPdfMode,
  onPdfModeChange,
  temporalPreviewMode: controlledTemporalMode,
  onTemporalPreviewModeChange,
}: ProjectFilePreviewBodyProps) {
  const [internalCsvEditMode, setInternalCsvEditMode] = useState(false);
  const [internalPdfMode, setInternalPdfMode] = useState<'page' | 'text'>('page');
  const [internalTemporalMode, setInternalTemporalMode] = useState<'meta' | 'map'>('meta');
  const [pdfPageDraft, setPdfPageDraft] = useState('1');
  const [pdfPageError, setPdfPageError] = useState<string | null>(null);

  const csvEditMode = controlledCsvEditMode ?? internalCsvEditMode;
  const setCsvEditMode = onCsvEditModeChange ?? setInternalCsvEditMode;
  const pdfMode = controlledPdfMode ?? internalPdfMode;
  const setPdfMode = onPdfModeChange ?? setInternalPdfMode;
  const temporalPreviewMode = controlledTemporalMode ?? internalTemporalMode;
  const setTemporalPreviewMode = onTemporalPreviewModeChange ?? setInternalTemporalMode;

  useEffect(() => {
    setPdfPageError(null);
    setInternalCsvEditMode(false);
    setInternalTemporalMode('meta');
    if (doc?.kind === 'document') {
      setInternalPdfMode(doc.renderable ? 'page' : 'text');
      if (typeof doc.page === 'number') setPdfPageDraft(String(doc.page));
    }
  }, [selectedPath, doc?.sha256, doc?.kind, doc?.renderable, doc?.page]);

  const isInteractiveEditor = Boolean(onEditableDraftChange);
  const isTextEditor = !loading && (doc?.kind === 'text' || (doc?.kind === 'table' && doc.editable && csvEditMode));
  const textValue = editableDraftText ?? doc?.text ?? '';

  return (
    <div className={`flex min-h-0 flex-1 flex-col gap-2 ${isTextEditor ? 'overflow-hidden' : 'overflow-y-auto'}`}>
      <ErrorNotice message={error} />
      {loading && <Loading text="正在加载预览…" />}

      {!loading && (doc?.kind === 'text' || (doc?.kind === 'table' && doc.editable && csvEditMode)) && (
        <div className="flex min-h-0 flex-1 flex-col gap-2">
          {doc.kind === 'text' && doc.raster_capable && doc.sha256 && (
            <div className="flex shrink-0 items-center gap-1">
              <Button
                type="button"
                size="sm"
                variant={temporalPreviewMode === 'meta' ? 'secondary' : 'outline'}
                className="h-7 px-2 text-xs"
                onClick={() => setTemporalPreviewMode('meta')}
              >
                元数据
              </Button>
              <Button
                type="button"
                size="sm"
                variant={temporalPreviewMode === 'map' ? 'secondary' : 'outline'}
                className="h-7 px-2 text-xs"
                onClick={() => setTemporalPreviewMode('map')}
              >
                地图预览
              </Button>
            </div>
          )}
          {doc.kind === 'text' && doc.raster_capable && doc.sha256 && temporalPreviewMode === 'map' ? (
            <RasterAssetViewer
              target={{
                source: 'project',
                id: projectId,
                projectPath: selectedPath,
                sha256: doc.sha256,
              }}
              mapClassName={
                isFullscreen
                  ? 'h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted'
                  : 'h-[380px] min-h-[280px] w-full rounded-lg border bg-muted'
              }
            />
          ) : (
            <>
              {doc.kind === 'table' && doc.columns && doc.rows && (
                <div className="flex shrink-0 justify-end">
                  <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setCsvEditMode(false)}>
                    返回表格视图
                  </Button>
                </div>
              )}
              {isInteractiveEditor ? (
                <Textarea
                  value={textValue}
                  onChange={(e) => onEditableDraftChange?.(e.target.value)}
                  readOnly={!doc.editable}
                  spellCheck={false}
                  aria-label="项目文本编辑器"
                  className="min-h-64 flex-1 resize-none overflow-y-auto font-mono text-xs leading-relaxed"
                />
              ) : (
                <pre className={`overflow-auto whitespace-pre-wrap break-words rounded-md border bg-muted/35 p-3 font-mono text-xs leading-relaxed ${isFullscreen ? 'max-h-[78dvh]' : 'max-h-[58dvh]'}`}>
                  {textValue}
                </pre>
              )}
            </>
          )}
        </div>
      )}

      {!loading && doc?.kind === 'image' && (
        <div className="overflow-auto rounded-md border bg-muted/20 p-2">
          <img
            src={`/api/projects/${encodeURIComponent(projectId)}/content?path=${encodeURIComponent(selectedPath)}`}
            alt={doc.name}
            title="点击放大预览"
            className={`mx-auto max-w-full cursor-zoom-in rounded object-contain transition-opacity hover:opacity-95 ${isFullscreen ? 'max-h-[80dvh]' : 'max-h-[60dvh]'}`}
            onClick={() => openImageLightbox({
              src: `/api/projects/${encodeURIComponent(projectId)}/content?path=${encodeURIComponent(selectedPath)}`,
              alt: doc.name,
              downloadUrl: `/api/projects/${encodeURIComponent(projectId)}/download?path=${encodeURIComponent(selectedPath)}`,
            })}
          />
        </div>
      )}

      {!loading && doc?.kind === 'audio' && (
        <div className="rounded-md border bg-muted/20 p-3" aria-label="音频播放器">
          <audio
            controls
            preload="metadata"
            src={`/api/projects/${encodeURIComponent(projectId)}/media?path=${encodeURIComponent(selectedPath)}`}
            className="w-full"
          />
        </div>
      )}

      {!loading && doc?.kind === 'raster' && doc.sha256 && (
        <RasterAssetViewer
          target={{
            source: 'project',
            id: projectId,
            projectPath: selectedPath,
            sha256: doc.sha256,
          }}
          mapClassName={
            isFullscreen
              ? 'h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted'
              : 'h-[380px] min-h-[280px] w-full rounded-lg border bg-muted'
          }
        />
      )}

      {!loading && doc?.kind === 'vector_tiles' && doc.vector_tile && (
        <VectorTileAssetViewer
          info={doc.vector_tile}
          mapClassName={
            isFullscreen
              ? 'h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted'
              : 'h-[380px] min-h-[280px] w-full rounded-lg border bg-muted'
          }
          onSelectLayer={(layerName) => { onReloadOptions?.({ layer: layerName }); }}
        />
      )}

      {!loading && doc?.kind === 'geojson' && doc.data && (
        <div className="space-y-2">
          {doc.vector_meta && (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <p className="text-muted-foreground">
                {doc.vector_meta?.format ? `格式：${doc.vector_meta.format.toUpperCase()}` : '矢量图层'}
                {doc.vector_meta?.source_crs ? ` · 源坐标系：${doc.vector_meta.source_crs}` : ''}
                {typeof doc.vector_meta?.feature_count === 'number' ? ` · ${doc.vector_meta.feature_count} 个要素` : ''}
              </p>
              {doc.vector_meta?.layers && doc.vector_meta.layers.length > 1 && (
                <div className="flex items-center gap-1.5">
                  <span className="text-muted-foreground">图层</span>
                  <Select
                    value={doc.vector_meta.selected_layer ?? doc.vector_meta.layers[0]}
                    onValueChange={(layer) => { onReloadOptions?.({ layer }); }}
                  >
                    <SelectTrigger aria-label="选择图层" size="sm" className="h-7 min-w-28 text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {doc.vector_meta.layers.map((layerName) => (
                        <SelectItem key={layerName} value={layerName}>{layerName}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              )}
            </div>
          )}
          <VectorAssetViewer data={doc.data as unknown as GeoJsonObject} />
        </div>
      )}

      {!loading && (doc?.kind === 'table' || doc?.kind === 'workbook') && !(doc.kind === 'table' && doc.editable && csvEditMode) && doc.columns && doc.rows && (
        <div className="space-y-2">
          {(doc.editable || (doc.sheets && doc.sheets.length > 1)) && (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              {doc.sheets && doc.sheets.length > 0 ? (
                <div className="flex items-center gap-1.5">
                  <span className="text-muted-foreground">工作表</span>
                  <Select
                    value={doc.sheet ?? doc.sheets[0]}
                    onValueChange={(sheet) => { onReloadOptions?.({ sheet }); }}
                  >
                    <SelectTrigger aria-label="选择工作表" size="sm" className="h-7 min-w-28 text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {doc.sheets.map((name) => (
                        <SelectItem key={name} value={name}>{name}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              ) : <span />}
              {doc.kind === 'table' && doc.editable && isInteractiveEditor && (
                <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setCsvEditMode(true)}>
                  编辑 CSV 原文
                </Button>
              )}
            </div>
          )}
          <TableViewer columns={doc.columns} rows={doc.rows} />
        </div>
      )}

      {!loading && doc?.kind === 'document' && (() => {
        const canRenderPage = Boolean(doc.renderable) && (doc.page_count ?? 0) > 0 && doc.name.toLowerCase().endsWith('.pdf');
        const effectiveMode: 'page' | 'text' = canRenderPage ? pdfMode : 'text';
        const pageCount = doc.page_count ?? 0;
        const currentPage = doc.page ?? 1;
        const jumpToPage = (rawVal: string) => {
          const parsed = Number.parseInt(rawVal, 10);
          if (!Number.isFinite(parsed) || parsed < 1 || parsed > pageCount) {
            setPdfPageDraft(String(currentPage));
            return;
          }
          if (parsed !== currentPage) onReloadOptions?.({ page: parsed });
        };
        return (
          <div className="flex min-h-0 flex-1 flex-col gap-2 text-xs">
            {typeof doc.page === 'number' && typeof doc.page_count === 'number' && (
              <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded border bg-muted/20 px-2.5 py-1.5">
                <div className="flex items-center gap-1.5">
                  <Button size="sm" variant="outline" className="h-6 px-2 text-xs" disabled={currentPage <= 1} onClick={() => { onReloadOptions?.({ page: currentPage - 1 }); }}>
                    上一页
                  </Button>
                  <span className="text-muted-foreground">第</span>
                  <input
                    type="number"
                    min={1}
                    max={Math.max(1, pageCount)}
                    aria-label="跳转页码"
                    value={pdfPageDraft}
                    onChange={(e) => setPdfPageDraft(e.target.value)}
                    onBlur={() => jumpToPage(pdfPageDraft)}
                    onKeyDown={(e) => { if (e.key === 'Enter') jumpToPage(pdfPageDraft); }}
                    className="h-6 w-12 rounded border bg-background px-1 text-center text-xs"
                  />
                  <span className="font-medium text-muted-foreground">/ {pageCount} 页</span>
                  <Button size="sm" variant="outline" className="h-6 px-2 text-xs" disabled={currentPage >= pageCount} onClick={() => { onReloadOptions?.({ page: currentPage + 1 }); }}>
                    下一页
                  </Button>
                </div>
                {canRenderPage && (
                  <div className="inline-flex items-center rounded-md border bg-muted/40 p-0.5">
                    <Button
                      size="sm"
                      variant={effectiveMode === 'page' ? 'secondary' : 'ghost'}
                      className="h-6 px-2 text-xs"
                      onClick={() => setPdfMode('page')}
                    >页面视图</Button>
                    <Button
                      size="sm"
                      variant={effectiveMode === 'text' ? 'secondary' : 'ghost'}
                      className="h-6 px-2 text-xs"
                      onClick={() => setPdfMode('text')}
                    >文本视图</Button>
                  </div>
                )}
              </div>
            )}
            <div className="min-h-0 flex-1 space-y-2 overflow-y-auto">
              {effectiveMode === 'page' && canRenderPage ? (
                pdfPageError ? (
                  <ErrorNotice message={pdfPageError} />
                ) : (
                  <div className="overflow-auto rounded border bg-muted/20 p-2">
                    <img
                      src={`/api/projects/${encodeURIComponent(projectId)}/pdf-page?path=${encodeURIComponent(doc.path)}&page=${currentPage}&dpi=150`}
                      alt={`${doc.name} 第 ${currentPage} 页`}
                      className={`mx-auto max-w-full rounded border bg-white object-contain shadow-xs ${isFullscreen ? 'max-h-[82dvh]' : ''}`}
                      onError={() => setPdfPageError('PDF 页面渲染失败，可切换文本视图或下载查看。')}
                    />
                  </div>
                )
              ) : doc.pages ? doc.pages.map((p) => (
                <div key={p.page} className="rounded border p-2">
                  <div className="mb-1 font-medium text-muted-foreground">第 {p.page} 页</div>
                  <pre className="whitespace-pre-wrap font-sans leading-relaxed">{p.text}</pre>
                </div>
              )) : (
                <div className="rounded border p-2">
                  <pre className="whitespace-pre-wrap font-sans leading-relaxed">{doc.text || (doc.status === 'empty_document' ? '（此页无文本内容）' : '（本页无可提取文本）')}</pre>
                </div>
              )}
            </div>
          </div>
        );
      })()}

      {!loading && doc?.kind === 'download' && (
        <p className="text-xs text-muted-foreground">{doc.reason || '该文件暂不支持在线预览，请下载查看。'}</p>
      )}
    </div>
  );
}
