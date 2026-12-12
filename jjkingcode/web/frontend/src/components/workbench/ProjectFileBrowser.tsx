import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowLeft, BookOpen, Brain, Download, FileText, Folder,
  Loader2, MapPin, Maximize2, PanelLeftClose, PanelLeftOpen, RefreshCw, Save, Send,
} from 'lucide-react';
import type { GeoJsonObject } from 'geojson';
import type { ProjectFileDocument, ProjectFileEntry, ProjectFileListing } from '@/types/project';
import { ApiError, apiRequest } from '@/lib/api';
import { isGdbDirectoryName, isSpatialFilename, openProjectSpatialInMap } from '@/lib/openInMap';
import { useChatStore } from '@/store/useChatStore';
import { useProjectStore } from '@/store/useProjectStore';
import { openImageLightbox } from '@/store/useImageLightboxStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { EmptyState, ErrorNotice, Loading } from '@/components/Feedback';
import { TableViewer } from '@/components/viewers/TableViewer';
import { RasterAssetViewer } from '@/components/viewers/RasterAssetViewer';
import { VectorAssetViewer } from '@/components/viewers/VectorAssetViewer';
import { VectorTileAssetViewer } from '@/components/viewers/VectorTileAssetViewer';
import { formatBytes } from '@/lib/format';

export function ProjectFileBrowser() {
  const { projects, activeProjectId } = useProjectStore();
  const activeProject = projects.find((p) => p.id === activeProjectId) ?? null;
  const setMobileView = useWorkbenchStore((state) => state.setMobileView);
  const projectFocusPath = useWorkbenchStore((state) => state.projectFocusPath);
  const clearProjectFocusPath = useWorkbenchStore((state) => state.clearProjectFocusPath);

  const dirPath = useWorkbenchStore((state) => (activeProjectId ? state.projectDirByProject[activeProjectId] ?? '' : ''));
  const setDirPath = useCallback((next: string) => {
    if (activeProjectId) useWorkbenchStore.getState().setProjectDir(activeProjectId, next);
  }, [activeProjectId]);
  const [listing, setListing] = useState<ProjectFileListing | null>(null);
  const [loadingList, setLoadingList] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  const selectedPath = useWorkbenchStore((state) => (activeProjectId ? state.projectSelectedByProject[activeProjectId] ?? null : null));
  const setSelectedPath = useCallback((next: string | null) => {
    if (activeProjectId) useWorkbenchStore.getState().setProjectSelected(activeProjectId, next);
  }, [activeProjectId]);
  const [doc, setDoc] = useState<ProjectFileDocument | null>(null);
  const [draftText, setDraftText] = useState('');
  const [baseSha, setBaseSha] = useState<string | null>(null);
  const [creatingTemplate, setCreatingTemplate] = useState(false);
  const [loadingFile, setLoadingFile] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveNotice, setSaveNotice] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const [csvEditMode, setCsvEditMode] = useState(false);
  const [pdfMode, setPdfMode] = useState<'page' | 'text'>('page');
  const [temporalPreviewMode, setTemporalPreviewMode] = useState<'meta' | 'map'>('meta');
  const [pdfPageDraft, setPdfPageDraft] = useState('1');
  const [pdfPageError, setPdfPageError] = useState<string | null>(null);
  const [listCollapsed, setListCollapsed] = useState(false);
  const [previewFullscreen, setPreviewFullscreen] = useState(false);
  const [openingMap, setOpeningMap] = useState(false);
  const [openingPath, setOpeningPath] = useState<string | null>(null);
  const openAbortRef = useRef<AbortController | null>(null);
  const openTicketRef = useRef(0);

  const dirty = !!doc?.editable && (creatingTemplate || draftText !== (doc.text ?? ''));
  const isTextEditor = !loadingFile && (doc?.kind === 'text' || (doc?.kind === 'table' && doc.editable && csvEditMode));

  useEffect(() => () => {
    openAbortRef.current?.abort();
  }, []);

  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, [dirty]);

  useEffect(() => {
    if (!activeProjectId) return;
    const controller = new AbortController();
    setLoadingList(true);
    setListError(null);
    const qs = dirPath ? `?path=${encodeURIComponent(dirPath)}` : '';
    void apiRequest<ProjectFileListing>(`/api/projects/${encodeURIComponent(activeProjectId)}/files${qs}`, {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) setListing(res);
      })
      .catch((cause) => {
        if (!controller.signal.aborted) {
          setListError(cause instanceof Error ? cause.message : '无法打开项目目录。');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingList(false);
      });
    return () => controller.abort();
  }, [activeProjectId, dirPath, refreshTick]);

  const openFile = async (relPath: string, fallbackTemplate?: string, options?: { page?: number; sheet?: string; layer?: string }) => {
    if (!activeProjectId) return;
    if (dirty && (relPath !== selectedPath || options?.page !== undefined || options?.sheet !== undefined || options?.layer !== undefined)) {
      if (!window.confirm('当前修改尚未保存，确定切换文件？')) return;
    }
    openAbortRef.current?.abort();
    const controller = new AbortController();
    openAbortRef.current = controller;
    const ticket = ++openTicketRef.current;
    const targetProjectId = activeProjectId;

    setSelectedPath(relPath);
    setDoc(null);
    setDraftText('');
    setBaseSha(null);
    setFileError(null);
    setSaveNotice(null);
    setCreatingTemplate(false);
    setCsvEditMode(false);
    setTemporalPreviewMode('meta');
    setLoadingFile(true);
    try {
      const params = new URLSearchParams({ path: relPath });
      if (options?.page !== undefined) params.set('page', String(options.page));
      if (options?.sheet !== undefined) params.set('sheet', options.sheet);
      if (options?.layer !== undefined) params.set('layer', options.layer);
      const res = await apiRequest<ProjectFileDocument>(
        `/api/projects/${encodeURIComponent(targetProjectId)}/file?${params.toString()}`,
        { signal: controller.signal }
      );
      if (controller.signal.aborted || openTicketRef.current !== ticket || useProjectStore.getState().activeProjectId !== targetProjectId) {
        return;
      }
      setDoc(res);
      setDraftText(res.text ?? '');
      setBaseSha(res.sha256);
      setPdfPageError(null);
      if (res.kind === 'document') {
        if (options?.page === undefined) {
          setPdfMode(res.renderable ? 'page' : 'text');
        }
        if (typeof res.page === 'number') setPdfPageDraft(String(res.page));
      }
    } catch (cause) {
      if (controller.signal.aborted || openTicketRef.current !== ticket || useProjectStore.getState().activeProjectId !== targetProjectId) {
        return;
      }
      if (fallbackTemplate !== undefined && cause instanceof ApiError && cause.status === 404) {
        setDoc({
          path: relPath,
          name: relPath.split('/').pop() ?? relPath,
          kind: 'text',
          content_type: 'text/markdown',
          size_bytes: fallbackTemplate.length,
          sha256: null,
          editable: true,
          text: fallbackTemplate,
          truncated: false,
        });
        setDraftText(fallbackTemplate);
        setBaseSha(null);
        setCreatingTemplate(true);
      } else {
        setFileError(cause instanceof Error ? cause.message : '无法加载文件。');
      }
    } finally {
      if (openTicketRef.current === ticket && !controller.signal.aborted) {
        setLoadingFile(false);
      }
    }
  };

  useEffect(() => {
    openAbortRef.current?.abort();
    openAbortRef.current = null;
    openTicketRef.current += 1;
    setDoc(null);
    setDraftText('');
    setBaseSha(null);
    setCreatingTemplate(false);
    setLoadingFile(false);
    setCsvEditMode(false);
    setListCollapsed(false);
    setPreviewFullscreen(false);
    setFileError(null);
    setSaveNotice(null);
    if (!activeProjectId) return;
    const state = useWorkbenchStore.getState();
    if (state.projectFocusPath) return;
    const savedSelected = state.projectSelectedByProject[activeProjectId];
    if (savedSelected) {
      void openFile(savedSelected);
    }
  }, [activeProjectId]);

  useEffect(() => {
    if (!projectFocusPath || !activeProjectId) return;
    const parent = projectFocusPath.includes('/')
      ? projectFocusPath.split('/').slice(0, -1).join('/')
      : '';
    setDirPath(parent);
    setListCollapsed(false);
    void openFile(projectFocusPath);
    clearProjectFocusPath();
  }, [projectFocusPath, activeProjectId]);

  const handleSave = async () => {
    if (!activeProjectId || !selectedPath) return;
    setSaving(true);
    setFileError(null);
    setSaveNotice(null);
    try {
      const res = await apiRequest<{ path: string; sha256: string; size_bytes: number; saved: boolean }>(
        `/api/projects/${encodeURIComponent(activeProjectId)}/file`,
        {
          method: 'PUT',
          body: JSON.stringify({
            path: selectedPath,
            text: draftText,
            expected_sha256: creatingTemplate ? null : baseSha,
            create_parents: creatingTemplate,
          }),
        }
      );
      setBaseSha(res.sha256);
      setCreatingTemplate(false);
      setSaveNotice('已保存');
      setRefreshTick((n) => n + 1);
      if (doc) setDoc({ ...doc, text: draftText, sha256: res.sha256, size_bytes: res.size_bytes });
    } catch (cause) {
      setFileError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setSaving(false);
    }
  };

  const referenceInChat = (relPath: string) => {
    const store = useChatStore.getState();
    const sid = store.activeSessionId;
    const currentDraft = sid ? (store.sessions[sid]?.draft ?? '') : store.homeDraft;
    const prefix = currentDraft && !/\s$/.test(currentDraft) ? `${currentDraft} ` : currentDraft;
    store.setDraft(`${prefix}@${relPath} `);
    setMobileView('chat');
    requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
  };

  if (!activeProjectId || !activeProject) {
    return <EmptyState>请先在左侧选择或打开一个项目目录。</EmptyState>;
  }

  const handleOpenInMap = async () => {
    if (!activeProjectId || !selectedPath || !doc) return;
    setFileError(null);
    setOpeningMap(true);
    try {
      const displayName = doc.vector_meta?.selected_layer
        ? `${doc.name} · ${doc.vector_meta.selected_layer}`
        : doc.name;
      await openProjectSpatialInMap(activeProjectId, selectedPath, displayName, doc);
      setPreviewFullscreen(false);
    } catch (err) {
      setFileError(err instanceof Error ? err.message : '在地图中打开文件失败。');
    } finally {
      setOpeningMap(false);
    }
  };

  const handleOpenRowInMap = async (entry: ProjectFileEntry) => {
    if (!activeProjectId) return;
    setListError(null);
    setFileError(null);
    setOpeningPath(entry.path);
    try {
      await openProjectSpatialInMap(
        activeProjectId,
        entry.path,
        entry.name,
        selectedPath === entry.path ? doc : null,
      );
      setPreviewFullscreen(false);
    } catch (err) {
      setListError(err instanceof Error ? err.message : '在地图中打开文件失败。');
    } finally {
      setOpeningPath(null);
    }
  };

  const parentDir = dirPath.includes('/') ? dirPath.split('/').slice(0, -1).join('/') : '';
  const selectedFileName = selectedPath ? (doc?.name || selectedPath.split('/').pop() || selectedPath) : '';

  const renderActionButtons = () => {
    if (!selectedPath) return null;
    return (
      <>
        {((doc?.kind === 'geojson' && doc.data) || (doc?.kind === 'vector_tiles' && doc.vector_tile) || (doc?.kind === 'raster' && doc.sha256) || (doc?.kind === 'text' && doc.raster_capable && doc.sha256)) && (
          <Button size="sm" className="h-7 gap-1 px-2 text-xs" disabled={openingMap} onClick={() => void handleOpenInMap()}>
            <MapPin className="size-3.5" />
            {openingMap ? '打开中…' : '在地图中打开'}
          </Button>
        )}
        {doc?.editable && (
          <Button size="sm" className="h-7 gap-1 px-2 text-xs" disabled={saving || !dirty} onClick={() => void handleSave()}>
            <Save className="size-3.5" />
            {saving ? '保存中…' : '保存'}
          </Button>
        )}
        <Button size="sm" variant="outline" className="h-7 gap-1 px-2 text-xs" onClick={() => referenceInChat(selectedPath)}>
          <Send className="size-3.5" />
          引用到对话
        </Button>
        {!creatingTemplate && (
          <Button asChild size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs">
            <a
              href={`/api/projects/${encodeURIComponent(activeProjectId)}/download?path=${encodeURIComponent(selectedPath)}`}
              download
            >
              <Download className="size-3.5" />
              下载
            </a>
          </Button>
        )}
      </>
    );
  };

  const renderPreviewBody = (isFullscreen: boolean) => {
    if (!selectedPath) return null;
    return (
      <div className={`flex min-h-0 flex-1 flex-col gap-2 ${isTextEditor ? 'overflow-hidden' : 'overflow-y-auto'}`}>
        <ErrorNotice message={fileError} />
        {loadingFile && <Loading text="正在加载预览…" />}

        {!loadingFile && (doc?.kind === 'text' || (doc?.kind === 'table' && doc.editable && csvEditMode)) && (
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
                  id: activeProjectId,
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
                <Textarea
                  value={draftText}
                  onChange={(e) => {
                    setDraftText(e.target.value);
                    setSaveNotice(null);
                  }}
                  readOnly={!doc.editable}
                  spellCheck={false}
                  aria-label="项目文本编辑器"
                  className="min-h-64 flex-1 resize-none overflow-y-auto font-mono text-xs leading-relaxed"
                />
              </>
            )}
          </div>
        )}

        {!loadingFile && doc?.kind === 'image' && (
          <div className="overflow-auto rounded-md border bg-muted/20 p-2">
            <img
              src={`/api/projects/${encodeURIComponent(activeProjectId)}/content?path=${encodeURIComponent(selectedPath)}`}
              alt={doc.name}
              title="点击放大预览"
              className={`mx-auto max-w-full cursor-zoom-in rounded object-contain transition-opacity hover:opacity-95 ${isFullscreen ? 'max-h-[80dvh]' : 'max-h-[60dvh]'}`}
              onClick={() => openImageLightbox({
                src: `/api/projects/${encodeURIComponent(activeProjectId)}/content?path=${encodeURIComponent(selectedPath)}`,
                alt: doc.name,
                downloadUrl: `/api/projects/${encodeURIComponent(activeProjectId)}/download?path=${encodeURIComponent(selectedPath)}`,
              })}
            />
          </div>
        )}

        {!loadingFile && doc?.kind === 'audio' && (
          <div className="rounded-md border bg-muted/20 p-3" aria-label="音频播放器">
            <audio
              controls
              preload="metadata"
              src={`/api/projects/${encodeURIComponent(activeProjectId)}/media?path=${encodeURIComponent(selectedPath)}`}
              className="w-full"
            />
          </div>
        )}

        {!loadingFile && doc?.kind === 'raster' && doc.sha256 && (
          <RasterAssetViewer
            target={{
              source: 'project',
              id: activeProjectId,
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

        {!loadingFile && doc?.kind === 'vector_tiles' && doc.vector_tile && (
          <VectorTileAssetViewer
            info={doc.vector_tile}
            mapClassName={
              isFullscreen
                ? 'h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted'
                : 'h-[380px] min-h-[280px] w-full rounded-lg border bg-muted'
            }
            onSelectLayer={(layerName) => { void openFile(doc.path, undefined, { layer: layerName }); }}
          />
        )}

        {!loadingFile && doc?.kind === 'geojson' && doc.data && (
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
                      onValueChange={(layer) => { void openFile(doc.path, undefined, { layer }); }}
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
            <VectorAssetViewer
              data={doc.data as unknown as GeoJsonObject}
            />
          </div>
        )}

        {!loadingFile && (doc?.kind === 'table' || doc?.kind === 'workbook') && !(doc.kind === 'table' && doc.editable && csvEditMode) && doc.columns && doc.rows && (
          <div className="space-y-2">
            {(doc.editable || (doc.sheets && doc.sheets.length > 1)) && (
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                {doc.sheets && doc.sheets.length > 0 ? (
                  <div className="flex items-center gap-1.5">
                    <span className="text-muted-foreground">工作表</span>
                    <Select
                      value={doc.sheet ?? doc.sheets[0]}
                      onValueChange={(sheet) => { void openFile(doc.path, undefined, { sheet }); }}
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
                {doc.kind === 'table' && doc.editable && (
                  <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setCsvEditMode(true)}>
                    编辑 CSV 原文
                  </Button>
                )}
              </div>
            )}
            <TableViewer columns={doc.columns} rows={doc.rows} />
          </div>
        )}

        {!loadingFile && doc?.kind === 'document' && (() => {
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
            if (parsed !== currentPage) void openFile(doc.path, undefined, { page: parsed });
          };
          return (
            <div className="flex min-h-0 flex-1 flex-col gap-2 text-xs">
              {typeof doc.page === 'number' && typeof doc.page_count === 'number' && (
                <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded border bg-muted/20 px-2.5 py-1.5">
                  <div className="flex items-center gap-1.5">
                    <Button size="sm" variant="outline" className="h-6 px-2 text-xs" disabled={currentPage <= 1} onClick={() => { void openFile(doc.path, undefined, { page: currentPage - 1 }); }}>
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
                    <Button size="sm" variant="outline" className="h-6 px-2 text-xs" disabled={currentPage >= pageCount} onClick={() => { void openFile(doc.path, undefined, { page: currentPage + 1 }); }}>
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
                        src={`/api/projects/${encodeURIComponent(activeProjectId)}/pdf-page?path=${encodeURIComponent(doc.path)}&page=${currentPage}&dpi=150`}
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

        {!loadingFile && doc?.kind === 'download' && (
          <p className="text-xs text-muted-foreground">{doc.reason || '该文件类型请下载查看。'}</p>
        )}
      </div>
    );
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden" aria-label="项目文件浏览">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/70 pb-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5 text-xs">
          <Button
            size="sm"
            variant={listCollapsed ? 'secondary' : 'outline'}
            className="h-7 gap-1 px-2 text-xs shadow-none"
            aria-label={listCollapsed ? '展开文件列表' : '收起文件列表'}
            onClick={() => setListCollapsed((prev) => !prev)}
          >
            {listCollapsed ? <PanelLeftOpen className="size-3.5" /> : <PanelLeftClose className="size-3.5" />}
            {listCollapsed ? '展开目录' : '收起目录'}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-xs font-medium text-foreground"
            title={activeProject.root_path}
            onClick={() => {
              setListCollapsed(false);
              setDirPath('');
            }}
          >
            根目录
          </Button>
          {dirPath && (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 gap-1 px-2 text-xs"
              onClick={() => {
                setListCollapsed(false);
                setDirPath(parentDir);
              }}
            >
              <ArrowLeft className="size-3" />
              上一级
            </Button>
          )}
          <span className="truncate font-mono text-xs text-muted-foreground" title={`${activeProject.name}/${dirPath}`}>
            {activeProject.name}/{dirPath}
          </span>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1">
          <Button
            size="sm"
            variant="ghost"
            className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
            onClick={() => void openFile('AGENTS.md', '# 项目规则 (AGENTS.md)\n\n- 请直接基于本项目目录文件开展分析与记录。\n')}
          >
            <BookOpen className="size-3.5" />
            AGENTS.md
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
            onClick={() => void openFile('.jjkingcode/memory/MEMORY.md', '# 项目记忆索引\n')}
          >
            <Brain className="size-3.5" />
            项目记忆
          </Button>
          <Button
            size="icon-sm"
            variant="ghost"
            className="h-7 w-7 text-muted-foreground hover:text-foreground"
            aria-label="刷新项目目录"
            onClick={() => setRefreshTick((n) => n + 1)}
          >
            <RefreshCw className="size-3.5" />
          </Button>
        </div>
      </div>

      {listError && (
        <div className="shrink-0">
          <ErrorNotice message={listError} onRetry={() => setRefreshTick((n) => n + 1)} />
        </div>
      )}

      <div className={`grid min-h-0 flex-1 gap-2.5 ${listCollapsed ? 'grid-cols-1' : 'md:grid-cols-[minmax(150px,196px)_minmax(0,1fr)]'}`}>
        {!listCollapsed && (
          <div aria-label="项目目录列表" className="min-h-0 max-h-60 space-y-0.5 overflow-y-auto rounded-lg border border-border/70 bg-background/60 p-1.5 md:h-full md:max-h-none">
            {loadingList && !listing && <Loading text="正在读取目录…" />}
            {listing?.entries.map((entry: ProjectFileEntry) => {
              const active = selectedPath === entry.path;
              const isGdbDir = entry.kind === 'directory' && isGdbDirectoryName(entry.name);
              const isSpatial = isGdbDir || (entry.kind === 'file' && isSpatialFilename(entry.name));
              const isRowOpening = openingPath === entry.path;
              return (
                <div
                  key={entry.path}
                  className={`flex w-full items-center gap-1 rounded-md px-1 py-0.5 text-xs transition-colors duration-150 ${
                    active ? 'bg-card font-medium text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.05)] ring-1 ring-border/70 dark:shadow-none' : 'hover:bg-muted/70 text-foreground/85'
                  }`}
                >
                  <button
                    type="button"
                    className="flex min-w-0 flex-1 items-center gap-2 rounded px-1.5 py-1 text-left"
                    onClick={() => {
                      if (entry.kind === 'directory' && !isGdbDir) setDirPath(entry.path);
                      else void openFile(entry.path);
                    }}
                  >
                    {entry.kind === 'directory' ? (
                      <Folder className="size-3.5 shrink-0 text-ochre" />
                    ) : (
                      <FileText className="size-3.5 shrink-0 text-muted-foreground" />
                    )}
                    <span className="min-w-0 flex-1 truncate">{entry.name}</span>
                    <span className="shrink-0 tabular-nums text-[11px] text-muted-foreground">{formatBytes(entry.size_bytes, '目录')}</span>
                  </button>
                  {isSpatial && (
                    <Button
                      type="button"
                      size="icon"
                      variant="ghost"
                      className="h-6 w-6 shrink-0 text-muted-foreground hover:text-seal"
                      aria-label={`在地图中打开 ${entry.name}`}
                      title="直接在地图中打开"
                      disabled={isRowOpening}
                      onClick={() => void handleOpenRowInMap(entry)}
                    >
                      {isRowOpening ? <Loader2 className="size-3.5 animate-spin" /> : <MapPin className="size-3.5" />}
                    </Button>
                  )}
                </div>
              );
            })}
            {listing && listing.entries.length === 0 && (
              <p className="py-4 text-center text-xs text-muted-foreground">目录为空</p>
            )}
            {listing?.truncated && (
              <p className="px-2 py-1 text-[11px] text-muted-foreground">仅显示前 500 项</p>
            )}
          </div>
        )}

        <div className="flex min-h-0 min-w-0 flex-col gap-2 overflow-hidden rounded-lg border border-border/70 bg-background/40 p-3">
          {!selectedPath && (
            <div className="flex flex-1 items-center justify-center text-xs text-muted-foreground">
              点击左侧文件可预览、编辑或引用到对话。
            </div>
          )}
          {selectedPath && (
            <>
              <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/70 pb-2">
                <div className="flex min-w-0 flex-1 items-center gap-2">
                  <div className="truncate font-mono text-sm font-medium" title={selectedPath}>
                    {selectedFileName}
                  </div>
                  {saveNotice && <span className="shrink-0 text-xs font-medium text-agri">{saveNotice}</span>}
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  {renderActionButtons()}
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-7 gap-1 px-2 text-xs"
                    aria-label="全屏查看文件"
                    onClick={() => setPreviewFullscreen(true)}
                  >
                    <Maximize2 className="size-3.5" />
                    全屏查看
                  </Button>
                </div>
              </div>

              {previewFullscreen ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
                  <p>正在全屏弹窗中查看 {selectedFileName}</p>
                  <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setPreviewFullscreen(false)}>
                    退出全屏查看
                  </Button>
                </div>
              ) : (
                renderPreviewBody(false)
              )}
            </>
          )}
        </div>
      </div>

      {previewFullscreen && selectedPath && (
        <Dialog open onOpenChange={setPreviewFullscreen}>
          <DialogContent className="flex h-[94dvh] w-[95vw] max-w-none flex-col gap-2 overflow-hidden p-4 sm:max-w-none">
            <DialogHeader className="shrink-0 border-b pb-2 pr-8">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <DialogTitle className="break-all text-sm font-semibold">{selectedPath}</DialogTitle>
                  <DialogDescription className="sr-only">全屏查看与编辑项目文件</DialogDescription>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {saveNotice && <span className="text-xs font-medium text-agri">{saveNotice}</span>}
                  {renderActionButtons()}
                </div>
              </div>
            </DialogHeader>
            {renderPreviewBody(true)}
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
