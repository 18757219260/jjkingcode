import { useEffect, useRef, useState } from 'react';
import {
  Download, FileClock, FileOutput, FolderCode, FolderInput,
  Loader2, MapPin, Maximize2, PanelLeftClose, PanelLeftOpen, RefreshCw, Send,
} from 'lucide-react';
import type { BrowserDocument, BrowserEntry, BrowserListing } from '@/generated/protocol';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useProjectStore } from '@/store/useProjectStore';
import { openImageLightbox } from '@/store/useImageLightboxStore';
import { useReferenceStore, referenceKey } from '@/store/useReferenceStore';
import { fileBrowserUrl, fileRequest } from '@/lib/fileBrowser';
import { previewUrl } from '@/lib/previews';
import { isSpatialFilename, openAssetSpatialInMap, openProjectSpatialInMap } from '@/lib/openInMap';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { ArtifactItem } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { EmptyState, ErrorNotice, Loading, display } from '@/components/Feedback';
import { ArtifactPreview } from '../ArtifactPreview';
import { PreviewTabs } from '../PreviewTabs';
import { ProjectFileBrowser } from '../ProjectFileBrowser';
import { ProjectFilePreviewBody, isProjectDocSpatial, useProjectFileDocument } from '../ProjectFilePreview';
import { SegmentedTabs } from '../SegmentedTabs';
import { SessionFileBrowserBody } from '../SessionFileBrowser';
import { SplitFilename, splitFilenameParts } from '../SplitFilename';
import { formatBytes, isPreviewableImageFilename } from '@/lib/format';

function artifactPreviewTarget(artifact: ArtifactItem) {
  return {
    key: `artifact:${artifact.id}:${artifact.sha256}`,
    source: 'artifact' as const,
    id: artifact.id,
    sha256: artifact.sha256,
    label: artifact.filename,
    view: {},
  };
}

type SelectedOutput =
  | { kind: 'artifact'; id: string }
  | { kind: 'run_file'; path: string }
  | null;

function OutputsSection() {
  const { activeSessionId: sid, resourceVersion } = useActiveChat();
  const { scope, setScope, setMobileView, openProjectFile } = useWorkbenchStore();
  const projectId = useProjectStore((s) => s.activeProjectId);
  const sessionRefs = useReferenceStore((s) => (sid ? s.sessions[sid] : undefined));
  const [scopeInput, setScopeInput] = useState('');
  const [scopeKey, setScopeKey] = useState('');
  const [offset, setOffset] = useState(0);
  const [openingArtifactId, setOpeningArtifactId] = useState<string | null>(null);
  const [openingRunPath, setOpeningRunPath] = useState<string | null>(null);
  const [mapOpenError, setMapOpenError] = useState<string | null>(null);
  const [selected, setSelected] = useState<SelectedOutput>(null);
  const [listCollapsed, setListCollapsed] = useState(false);
  const [previewFullscreen, setPreviewFullscreen] = useState(false);

  const [runFileDoc, setRunFileDoc] = useState<BrowserDocument | null>(null);
  const [runFileLoading, setRunFileLoading] = useState(false);
  const [runFileError, setRunFileError] = useState<string | null>(null);
  const [runFileImageError, setRunFileImageError] = useState<string | null>(null);
  const runFileTicketRef = useRef(0);

  useEffect(() => { setOffset(0); }, [scope, sid, projectId, scopeKey]);

  const base = `/api/artifacts?limit=50&offset=${offset}`;
  const artifactPath = scopeKey
    ? projectId ? `${base}&project_id=${encodeURIComponent(projectId)}&scope_key=${encodeURIComponent(scopeKey)}` : null
    : scope === 'session' && !sid ? null : `${base}${scope === 'session' ? `&session_id=${encodeURIComponent(sid!)}` : ''}`;
  const runFilesPath = scope === 'session' && sid && !scopeKey
    ? `/api/session-files/${encodeURIComponent(sid)}?space=session&path=run_files&flat=1`
    : null;

  const index = useOwnedQuery<{ artifacts: ArtifactItem[] }>(artifactPath, { watch: resourceVersion, pollMs: 4000 });
  const runFilesQuery = useOwnedQuery<BrowserListing>(runFilesPath, { watch: resourceVersion });

  const artifacts = Array.isArray(index.data?.artifacts) ? index.data.artifacts : [];
  const runFiles = Array.isArray(runFilesQuery.data?.entries) ? runFilesQuery.data.entries : [];

  const selectedArtifact = selected?.kind === 'artifact'
    ? artifacts.find((item) => item.id === selected.id) ?? null
    : null;
  const selectedRunFile = selected?.kind === 'run_file'
    ? runFiles.find((item) => item.path === selected.path) ?? null
    : null;

  const projectRunDocState = useProjectFileDocument(
    projectId,
    selectedRunFile?.name ?? null,
    Boolean(projectId && selectedRunFile),
  );
  const needsFallbackRunDoc = Boolean(sid && selectedRunFile && (!projectId || projectRunDocState.notFound));

  useEffect(() => {
    if (!selected) return;
    if (selected.kind === 'artifact' && index.data && !artifacts.some((item) => item.id === selected.id)) {
      setSelected(null);
      setPreviewFullscreen(false);
    }
    if (selected.kind === 'run_file' && runFilesQuery.data && !runFiles.some((item) => item.path === selected.path)) {
      setSelected(null);
      setPreviewFullscreen(false);
    }
  }, [index.data, runFilesQuery.data, selected, artifacts, runFiles]);

  useEffect(() => {
    setRunFileDoc(null);
    setRunFileError(null);
    setRunFileImageError(null);
    if (!needsFallbackRunDoc || !sid || !selectedRunFile) {
      setRunFileLoading(false);
      return;
    }
    const controller = new AbortController();
    const ticket = ++runFileTicketRef.current;
    setRunFileLoading(true);
    void fileRequest<BrowserDocument>(fileBrowserUrl(sid, 'session', selectedRunFile.path, 'file'), {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted && runFileTicketRef.current === ticket) {
          setRunFileDoc(res);
        }
      })
      .catch((cause) => {
        if (!controller.signal.aborted && runFileTicketRef.current === ticket) {
          setRunFileError(cause instanceof Error ? cause.message : '无法加载文件预览。');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted && runFileTicketRef.current === ticket) {
          setRunFileLoading(false);
        }
      });
    return () => controller.abort();
  }, [needsFallbackRunDoc, sid, selectedRunFile?.path]);

  const openArtifactInMap = async (artifact: ArtifactItem) => {
    setMapOpenError(null);
    setOpeningArtifactId(artifact.id);
    try {
      await openAssetSpatialInMap({
        sid,
        source: 'artifact',
        assetId: artifact.id,
        sha256: artifact.sha256,
        filename: artifact.filename,
        kindHint: artifact.kind === 'raster' ? 'raster' : artifact.kind === 'geojson' ? 'geojson' : undefined,
      });
      setPreviewFullscreen(false);
    } catch (err) {
      setMapOpenError(err instanceof Error ? err.message : '无法在地图中打开。');
    } finally {
      setOpeningArtifactId(null);
    }
  };

  const openRunFileInMap = async (entry: BrowserEntry) => {
    if (!projectId) return;
    const { basename } = splitFilenameParts(entry.name);
    setMapOpenError(null);
    setOpeningRunPath(entry.path);
    try {
      const existingDoc = selectedRunFile?.path === entry.path ? projectRunDocState.doc : null;
      await openProjectSpatialInMap(projectId, entry.name, basename, existingDoc);
      setPreviewFullscreen(false);
    } catch (err) {
      setMapOpenError(err instanceof Error ? err.message : '无法在地图中打开。');
    } finally {
      setOpeningRunPath(null);
    }
  };

  const referenceRunFileInChat = (relPath: string) => {
    const store = useChatStore.getState();
    const activeSid = store.activeSessionId;
    const currentDraft = activeSid ? (store.sessions[activeSid]?.draft ?? '') : store.homeDraft;
    const prefix = currentDraft && !/\s$/.test(currentDraft) ? `${currentDraft} ` : currentDraft;
    store.setDraft(`${prefix}@${relPath} `);
    setPreviewFullscreen(false);
    setMobileView('chat');
    requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
  };

  const renderArtifactActions = (artifact: ArtifactItem) => {
    const isSpatial = artifact.kind === 'raster' || artifact.kind === 'geojson' || isSpatialFilename(artifact.filename);
    const isOpening = openingArtifactId === artifact.id;
    const refPayload = { kind: 'artifact' as const, id: artifact.id, sha256: artifact.sha256 };
    const refKey = referenceKey(refPayload);
    const isReferenced = !!(sid && sessionRefs?.[refKey]);
    const downloadHref = previewUrl(artifactPreviewTarget(artifact), 'download');

    return (
      <>
        {isSpatial && (
          <Button
            size="sm"
            className="h-7 gap-1 px-2 text-xs"
            disabled={isOpening}
            onClick={() => void openArtifactInMap(artifact)}
          >
            <MapPin className="size-3.5" />
            {isOpening ? '打开中…' : '在地图中打开'}
          </Button>
        )}
        <Button asChild size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs">
          <a href={downloadHref} download>
            <Download className="size-3.5" />
            下载原文件
          </a>
        </Button>
        {sid && (
          isReferenced ? (
            <Button
              size="sm"
              variant="secondary"
              className="h-7 px-2 text-xs"
              onClick={() => useReferenceStore.getState().remove(sid, refKey)}
            >
              已引用（点击取消）
            </Button>
          ) : (
            <Button
              size="sm"
              variant="outline"
              className="h-7 px-2 text-xs"
              onClick={() => {
                if (useReferenceStore.getState().add(sid, refPayload, artifact.filename, artifact.size_bytes)) {
                  setPreviewFullscreen(false);
                  setMobileView('chat');
                }
              }}
            >
              引用到对话
            </Button>
          )
        )}
      </>
    );
  };

  const renderRunFileActions = (entry: BrowserEntry) => {
    if (!sid) return null;
    const canOpenInMap = Boolean(
      projectId && (isProjectDocSpatial(projectRunDocState.doc) || isSpatialFilename(entry.name)),
    );
    const isOpening = openingRunPath === entry.path;
    return (
      <>
        {canOpenInMap && (
          <Button
            size="sm"
            className="h-7 gap-1 px-2 text-xs"
            disabled={isOpening}
            onClick={() => void openRunFileInMap(entry)}
          >
            <MapPin className="size-3.5" />
            {isOpening ? '打开中…' : '在地图中打开'}
          </Button>
        )}
        {projectId && (
          <Button
            size="sm"
            variant="outline"
            className="h-7 gap-1 px-2 text-xs"
            onClick={() => {
              setPreviewFullscreen(false);
              openProjectFile(entry.name);
            }}
          >
            <FolderCode className="size-3.5" />
            在项目文件中编辑
          </Button>
        )}
        <Button
          size="sm"
          variant="outline"
          className="h-7 gap-1 px-2 text-xs"
          onClick={() => referenceRunFileInChat(entry.name)}
        >
          <Send className="size-3.5" />
          引用到对话
        </Button>
        <Button asChild size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs">
          <a href={fileBrowserUrl(sid, 'session', entry.path, 'download')} download>
            <Download className="size-3.5" />
            下载原文件
          </a>
        </Button>
      </>
    );
  };

  const renderRunFilePreviewBody = (entry: BrowserEntry, isFullscreen: boolean) => {
    if (!sid) return null;
    if (projectId && !projectRunDocState.notFound) {
      return (
        <ProjectFilePreviewBody
          projectId={projectId}
          selectedPath={entry.name}
          doc={projectRunDocState.doc}
          loading={projectRunDocState.loading}
          error={projectRunDocState.error}
          isFullscreen={isFullscreen}
          onReloadOptions={(opts) => { void projectRunDocState.load(opts); }}
        />
      );
    }
    return (
      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto">
        <ErrorNotice message={runFileError} />
        {runFileLoading && <Loading text="正在加载预览…" />}
        {!runFileLoading && runFileDoc && (
          <>
            {runFileDoc.text === null && isPreviewableImageFilename(entry.name) ? (
              runFileImageError ? (
                <p className="text-xs text-destructive">{runFileImageError}</p>
              ) : (
                <div className="overflow-auto rounded-md border bg-muted/20 p-2">
                  <img
                    src={fileBrowserUrl(sid, 'session', entry.path, 'content')}
                    alt={entry.name}
                    title="点击放大预览"
                    className={`mx-auto max-w-full cursor-zoom-in rounded object-contain transition-opacity hover:opacity-95 ${isFullscreen ? 'max-h-[80dvh]' : 'max-h-[60dvh]'}`}
                    onClick={() => openImageLightbox({
                      src: fileBrowserUrl(sid, 'session', entry.path, 'content'),
                      alt: entry.name,
                      downloadUrl: fileBrowserUrl(sid, 'session', entry.path, 'download'),
                    })}
                    onError={() => setRunFileImageError('图片预览加载失败，可下载原文件查看。')}
                  />
                </div>
              )
            ) : runFileDoc.text === null ? (
              <p className="text-xs text-muted-foreground">{runFileDoc.reason}</p>
            ) : (
              <pre className={`overflow-auto whitespace-pre-wrap break-words rounded-md border bg-muted/35 p-3 font-mono text-xs leading-relaxed ${isFullscreen ? 'max-h-[78dvh]' : 'max-h-[58dvh]'}`}>
                {runFileDoc.text}
              </pre>
            )}
            {runFileDoc.text !== null && runFileDoc.truncated && (
              <p role="status" className="text-xs text-muted-foreground">{runFileDoc.reason}</p>
            )}
          </>
        )}
      </div>
    );
  };

  const hasAnyOutput = artifacts.length > 0 || runFiles.length > 0;
  const isInitialLoading = (index.loading && !index.data) && (!runFilesPath || (runFilesQuery.loading && !runFilesQuery.data));

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden" aria-label="输出文件浏览">
      <div className="flex shrink-0 flex-wrap items-center gap-1.5 text-xs">
        <SegmentedTabs
          size="sm"
          ariaLabel="输出范围"
          value={scope}
          onChange={setScope}
          options={[
            { id: 'session', label: '当前对话' },
            { id: 'all', label: '全部输出' },
          ]}
        />
        <Button
          size="sm"
          variant={listCollapsed ? 'secondary' : 'outline'}
          className="h-7 gap-1 px-2 text-xs"
          aria-label={listCollapsed ? '展开文件列表' : '收起文件列表'}
          onClick={() => setListCollapsed((prev) => !prev)}
        >
          {listCollapsed ? <PanelLeftOpen className="size-3.5" /> : <PanelLeftClose className="size-3.5" />}
          {listCollapsed ? '展开目录' : '收起目录'}
        </Button>
        <Button
          size="icon-sm"
          variant="ghost"
          className="h-7 w-7"
          aria-label="刷新文件"
          onClick={() => { index.refresh(); if (runFilesPath) runFilesQuery.refresh(); }}
        >
          <RefreshCw className="size-3" />
        </Button>
        {projectId && (
          <form
            className="flex min-w-[200px] flex-1 items-center gap-1.5"
            onSubmit={event => {
              event.preventDefault(); setOffset(0); setScopeKey(scopeInput.trim());
            }}
          >
            <Input
              className="h-7 text-xs"
              aria-label="项目内归档范围"
              placeholder="按项目范围跨对话查找，如 project:q2"
              maxLength={160}
              value={scopeInput}
              onChange={event => setScopeInput(event.target.value)}
            />
            <Button size="sm" variant="outline" className="h-7 shrink-0 px-2 text-xs" type="submit">查找</Button>
            {scopeKey && (
              <Button
                size="sm"
                variant="ghost"
                className="h-7 shrink-0 px-2 text-xs"
                type="button"
                onClick={() => { setScopeKey(''); setScopeInput(''); }}
              >
                清除
              </Button>
            )}
          </form>
        )}
      </div>

      {(mapOpenError || index.error) && (
        <div className="shrink-0">
          <ErrorNotice message={mapOpenError ?? index.error} onRetry={index.refresh} />
        </div>
      )}

      {!artifactPath ? (
        <EmptyState>请选择对话，或切换为“全部输出”查看输出文件。</EmptyState>
      ) : (
        <div className={`grid min-h-0 flex-1 gap-2.5 ${listCollapsed ? 'grid-cols-1' : 'md:grid-cols-[minmax(150px,196px)_minmax(0,1fr)]'}`}>
          {!listCollapsed && (
            <section
              aria-label="文件列表"
              className="flex min-h-0 max-h-60 flex-col rounded-lg border border-border/70 bg-background/60 p-1.5 md:h-full md:max-h-none"
            >
              <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto">
                {isInitialLoading && <Loading text="加载中…" />}
                {!isInitialLoading && !hasAnyOutput && <EmptyState>暂无输出文件。</EmptyState>}

                {artifacts.map((artifact) => {
                  const isSpatial = artifact.kind === 'raster' || artifact.kind === 'geojson' || isSpatialFilename(artifact.filename);
                  const isOpening = openingArtifactId === artifact.id;
                  const active = selectedArtifact?.id === artifact.id;
                  const titleText = display(artifact.metadata?.title ?? artifact.filename);
                  return (
                    <div
                      key={artifact.id}
                      data-artifact-id={artifact.id}
                      className={`flex w-full items-center gap-1 rounded-md px-1 py-0.5 text-xs transition-colors duration-150 ${
                        active ? 'bg-card font-medium text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.05)] ring-1 ring-border/70 dark:shadow-none' : 'hover:bg-muted/70 text-foreground/85'
                      }`}
                    >
                      <button
                        type="button"
                        className="flex min-w-0 flex-1 items-center gap-2 rounded px-1.5 py-1 text-left"
                        title={`${titleText} (${artifact.filename})`}
                        onClick={() => setSelected({ kind: 'artifact', id: artifact.id })}
                      >
                        <FileOutput className="size-3.5 shrink-0 text-seal" />
                        <SplitFilename name={titleText} className="flex-1" />
                        <span className="shrink-0 tabular-nums text-[11px] text-muted-foreground">{formatBytes(artifact.size_bytes)}</span>
                      </button>
                      {isSpatial && (
                        <Button
                          type="button"
                          size="icon"
                          variant="ghost"
                          className="h-6 w-6 shrink-0 text-muted-foreground hover:text-seal"
                          aria-label={`在地图中打开 ${artifact.filename}`}
                          title="直接在地图中打开"
                          disabled={isOpening}
                          onClick={() => void openArtifactInMap(artifact)}
                        >
                          {isOpening ? <Loader2 className="size-3.5 animate-spin" /> : <MapPin className="size-3.5" />}
                        </Button>
                      )}
                    </div>
                  );
                })}

                {runFiles.length > 0 && (
                  <div className={artifacts.length > 0 ? 'mt-2 border-t pt-2 space-y-1' : 'space-y-1'}>
                    {artifacts.length > 0 && (
                      <p className="px-1 text-[11px] font-medium text-muted-foreground">工作区生成 / 修改</p>
                    )}
                    {runFiles.map((entry) => {
                      const active = selectedRunFile?.path === entry.path;
                      const { basename } = splitFilenameParts(entry.name);
                      const isRowSpatial = Boolean(projectId && isSpatialFilename(entry.name));
                      const isRowOpening = openingRunPath === entry.path;
                      return (
                        <div
                          key={entry.path}
                          data-run-file-path={entry.path}
                          className={`flex w-full items-center gap-1 rounded-md px-1 py-0.5 text-xs transition-colors ${
                            active ? 'bg-card font-medium text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.05)] ring-1 ring-border/70 dark:shadow-none' : 'hover:bg-muted/60 text-foreground/85'
                          }`}
                        >
                          <button
                            type="button"
                            className="flex min-w-0 flex-1 items-center gap-2 rounded px-1 py-1 text-left"
                            title={entry.name}
                            onClick={() => setSelected({ kind: 'run_file', path: entry.path })}
                          >
                            <FileClock className="size-3.5 shrink-0 text-muted-foreground" />
                            <SplitFilename name={basename} className="flex-1" />
                            <span className="shrink-0 tabular-nums text-[11px] text-muted-foreground">{formatBytes(entry.size_bytes)}</span>
                          </button>
                          {isRowSpatial && (
                            <Button
                              type="button"
                              size="icon"
                              variant="ghost"
                              className="h-6 w-6 shrink-0 text-muted-foreground hover:text-seal"
                              aria-label={`在地图中打开 ${basename}`}
                              title="直接在地图中打开"
                              disabled={isRowOpening}
                              onClick={() => void openRunFileInMap(entry)}
                            >
                              {isRowOpening ? <Loader2 className="size-3.5 animate-spin" /> : <MapPin className="size-3.5" />}
                            </Button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
              {(artifacts.length > 0 || offset > 0) && (
                <div className="mt-1.5 flex shrink-0 items-center justify-between border-t pt-1.5">
                  <Button variant="outline" size="sm" className="h-6 px-2 text-[11px]" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>上一页</Button>
                  <Button variant="outline" size="sm" className="h-6 px-2 text-[11px]" disabled={artifacts.length < 50} onClick={() => setOffset(offset + 50)}>下一页</Button>
                </div>
              )}
            </section>
          )}

          <section
            aria-label="文件预览"
            className="flex min-h-0 min-w-0 flex-col gap-2 overflow-hidden rounded-lg border border-border/70 bg-background/40 p-3"
          >
            {!selectedArtifact && !selectedRunFile ? (
              <div className="flex flex-1 items-center justify-center text-xs text-muted-foreground">
                点击左侧文件可预览、下载或引用到对话。
              </div>
            ) : selectedArtifact ? (
              <>
                <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b pb-1.5">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium" title={selectedArtifact.filename}>
                      {display(selectedArtifact.metadata?.title ?? selectedArtifact.filename)}
                    </div>
                    <p className="text-[11px] text-muted-foreground">
                      {selectedArtifact.filename} · {formatBytes(selectedArtifact.size_bytes)}
                      {selectedArtifact.scope_key ? ` · ${selectedArtifact.scope_key}` : ''}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    {renderArtifactActions(selectedArtifact)}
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
                    <p>正在全屏弹窗中查看 {selectedArtifact.filename}</p>
                    <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setPreviewFullscreen(false)}>
                      退出全屏查看
                    </Button>
                  </div>
                ) : (
                  <div className="min-h-0 flex-1 overflow-y-auto">
                    <ArtifactPreview
                      key={`embedded:artifact:${selectedArtifact.id}:${selectedArtifact.sha256}`}
                      target={artifactPreviewTarget(selectedArtifact)}
                      epoch={0}
                      embedded
                      mapClassName="h-[360px] min-h-[260px] w-full rounded-lg border bg-muted"
                    />
                  </div>
                )}
              </>
            ) : selectedRunFile ? (
              <>
                <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b pb-1.5">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium" title={selectedRunFile.name}>
                      {splitFilenameParts(selectedRunFile.name).basename}
                    </div>
                    <p className="truncate text-[11px] text-muted-foreground" title={selectedRunFile.name}>
                      {selectedRunFile.name} · 工作区生成 / 修改 · {formatBytes(selectedRunFile.size_bytes)}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    {renderRunFileActions(selectedRunFile)}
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
                    <p>正在全屏弹窗中查看 {selectedRunFile.name}</p>
                    <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setPreviewFullscreen(false)}>
                      退出全屏查看
                    </Button>
                  </div>
                ) : (
                  renderRunFilePreviewBody(selectedRunFile, false)
                )}
              </>
            ) : null}
          </section>
        </div>
      )}

      {previewFullscreen && (selectedArtifact || selectedRunFile) && (
        <Dialog open onOpenChange={setPreviewFullscreen}>
          <DialogContent className="flex h-[94dvh] w-[95vw] max-w-none flex-col gap-2 overflow-hidden p-4 sm:max-w-none">
            <DialogHeader className="shrink-0 border-b pb-2 pr-8">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <DialogTitle className="break-all text-sm font-semibold">
                    {selectedArtifact
                      ? display(selectedArtifact.metadata?.title ?? selectedArtifact.filename)
                      : splitFilenameParts(selectedRunFile!.name).basename}
                  </DialogTitle>
                  <DialogDescription className="sr-only">全屏查看输出文件</DialogDescription>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {selectedArtifact ? renderArtifactActions(selectedArtifact) : renderRunFileActions(selectedRunFile!)}
                </div>
              </div>
            </DialogHeader>
            {selectedArtifact ? (
              <div className="min-h-0 flex-1 overflow-y-auto">
                <ArtifactPreview
                  key={`fullscreen:artifact:${selectedArtifact.id}:${selectedArtifact.sha256}`}
                  target={artifactPreviewTarget(selectedArtifact)}
                  epoch={0}
                  embedded
                  mapClassName="h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted"
                />
              </div>
            ) : (
              renderRunFilePreviewBody(selectedRunFile!, true)
            )}
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}

export function FilesTab() {
  const { activeSessionId: sid } = useActiveChat();
  const identity = useChatStore((state) => state.identityVersion);
  const {
    activePreviewKey, filesSection,
    setFilesSection, filesInputSource: inputSource, setFilesInputSource: setInputSource,
  } = useWorkbenchStore();

  if (activePreviewKey) {
    return <div className="h-full min-w-0 overflow-auto"><PreviewTabs /></div>;
  }

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden">
      <PreviewTabs />
      <section className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-hidden p-2.5" aria-label="文件与结果">
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/60 pb-2">
          <SegmentedTabs
            ariaLabel="文件分类"
            value={filesSection}
            onChange={setFilesSection}
            options={[
              { id: 'project', label: '项目文件', icon: <FolderCode className="size-3.5" /> },
              { id: 'output', label: '输出文件', icon: <FileOutput className="size-3.5" /> },
              { id: 'input', label: '输入文件', icon: <FolderInput className="size-3.5" /> },
            ]}
          />
        </div>

        {filesSection === 'project' && <ProjectFileBrowser />}

        {filesSection !== 'project' && (
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
            {filesSection === 'output' && <OutputsSection />}

            {filesSection === 'input' && (
              sid ? (
                <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-hidden">
                  <div className="flex shrink-0 flex-wrap items-center justify-between gap-2">
                    <SegmentedTabs
                      size="sm"
                      ariaLabel="输入文件来源"
                      value={inputSource}
                      onChange={setInputSource}
                      options={[
                        { id: 'session', label: '当前对话输入' },
                        { id: 'uploads', label: '历史上传记录' },
                      ]}
                    />
                  </div>
                  <SessionFileBrowserBody
                    key={`input:${inputSource}:${identity}:${sid}`}
                    sid={sid}
                    initialSpace={inputSource}
                    initialPath={inputSource === 'session' ? 'skill_inputs' : ''}
                    hideTabs
                    embedded
                  />
                </div>
              ) : (
                <EmptyState>请先选择或新建一个对话以查看输入文件。</EmptyState>
              )
            )}
          </div>
        )}
      </section>
    </div>
  );
}
