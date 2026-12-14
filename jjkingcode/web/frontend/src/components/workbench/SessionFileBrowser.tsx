import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Download, FolderCode, FolderOpen, Loader2, MapPin, Maximize2, PanelLeftClose, PanelLeftOpen, RefreshCw, Send } from 'lucide-react';
import type { GeoJsonObject } from 'geojson';
import type { BrowserDocument, BrowserEntry, BrowserListing, FileImportReply, PreviewResponse } from '@/generated/protocol';
import { fileBrowserUrl, fileRequest } from '@/lib/fileBrowser';
import { parsePreview, previewUrl } from '@/lib/previews';
import { isGdbDirectoryName, isRasterFilename, isSpatialFilename, isVectorFilename, openAssetSpatialInMap, openProjectSpatialInMap } from '@/lib/openInMap';
import { apiRequest } from '@/lib/api';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { openImageLightbox } from '@/store/useImageLightboxStore';
import { useReferenceStore, referenceKey } from '@/store/useReferenceStore';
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
import { RasterAssetViewer } from '@/components/viewers/RasterAssetViewer';
import { VectorAssetViewer } from '@/components/viewers/VectorAssetViewer';
import { VectorTileAssetViewer } from '@/components/viewers/VectorTileAssetViewer';
import { ArtifactPreview } from './ArtifactPreview';
import { ProjectFilePreviewBody, isProjectDocSpatial, useProjectFileDocument } from './ProjectFilePreview';
import { SplitFilename, splitFilenameParts } from './SplitFilename';
import { formatBytes, isPreviewableImageFilename } from '@/lib/format';

const sourceNames: Record<BrowserEntry['source'], string> = {
  folder: '目录',
  input: '对话引用',
  run: '工作区文件',
  artifact: '输出文件',
  history: '历史导出',
  upload: '上传文件',
  attachment: '聊天附件',
  project: '项目引用',
};
const rootFolderDisplay: Record<string, { label: string; hint: string; order: number }> = {
  artifacts: { label: '输出文件', hint: '最终产出文件', order: 0 },
  skill_inputs: { label: '输入文件', hint: '输入文件与附件', order: 1 },
  run_files: { label: '中间文件', hint: '任务运行期间生成或修改的文件', order: 2 },
  skill_outputs: { label: '中间文件', hint: '任务运行期间生成或修改的文件', order: 2 },
};

type GroupedBrowserEntry = BrowserEntry & { companions?: BrowserEntry[] };
const SHP_COMPANION_EXT_RE = /\.(dbf|shx|prj|cpg|qix|sbn|sbx|shp\.xml)$/i;

function shapefileGroupKey(entry: BrowserEntry): string | null {
  if (entry.kind !== 'file') return null;
  const normalized = entry.name.replace(/\\/g, '/');
  const lower = normalized.toLowerCase();
  const dir = normalized.includes('/')
    ? normalized.slice(0, normalized.lastIndexOf('/')).toLowerCase()
    : entry.source;
  const base = normalized.split('/').pop()?.toLowerCase() ?? lower;
  if (base.endsWith('.shp')) {
    return `${dir}:${base.slice(0, -4)}`;
  }
  const match = base.match(SHP_COMPANION_EXT_RE);
  if (match) {
    return `${dir}:${base.slice(0, base.length - match[0].length)}`;
  }
  return null;
}

export function groupShapefileEntries(entries: BrowserEntry[]): GroupedBrowserEntry[] {
  const shpByGroup = new Map<string, GroupedBrowserEntry>();
  for (const entry of entries) {
    if (entry.kind === 'file' && entry.name.toLowerCase().endsWith('.shp')) {
      const key = shapefileGroupKey(entry);
      if (key && !shpByGroup.has(key)) {
        shpByGroup.set(key, { ...entry, companions: [] });
      }
    }
  }
  if (shpByGroup.size === 0) return entries;
  const result: GroupedBrowserEntry[] = [];
  const emitted = new Set<string>();
  for (const entry of entries) {
    const key = shapefileGroupKey(entry);
    const primary = key ? shpByGroup.get(key) : undefined;
    if (!primary || !key) {
      result.push(entry);
      continue;
    }
    if (entry.name.toLowerCase().endsWith('.shp') && entry.path === primary.path) {
      emitted.add(key);
      result.push(primary);
    } else {
      primary.companions = [...(primary.companions ?? []), entry];
    }
  }
  for (const [key, primary] of shpByGroup) {
    if (!emitted.has(key)) result.push(primary);
  }
  return result;
}

function formatSessionPathDisplay(space: 'session' | 'uploads', path: string): string {
  if (space !== 'session') return '历史上传';
  if (!path) return '对话文件';
  const [head, ...rest] = path.split('/');
  const headLabel =
    head === 'artifacts' ? '输出文件'
      : head === 'skill_inputs' ? '输入文件'
        : head === 'run_files' || head === 'skill_outputs' ? '中间文件'
          : head;
  return rest.length ? `${headLabel} / ${rest.join(' / ')}` : headLabel;
}

export function formatSessionRootEntries(entries: BrowserEntry[]): BrowserEntry[] {
  return entries
    .filter((entry) => entry.source !== 'history' && entry.path !== 'messages.jsonl')
    .slice()
    .sort((a, b) => (rootFolderDisplay[a.path]?.order ?? 99) - (rootFolderDisplay[b.path]?.order ?? 99));
}

function isImageEntry(entry: BrowserEntry): boolean {
  return (entry.content_type.startsWith('image/') && !entry.content_type.includes('svg'))
    || isPreviewableImageFilename(entry.name);
}

function isAudioEntry(entry: BrowserEntry): boolean {
  return entry.content_type.startsWith('audio/')
    || /\.(wav|mp3|ogg|webm|m4a|flac)$/i.test(entry.name);
}

function isRasterEntry(entry: BrowserEntry): boolean {
  return isRasterFilename(entry.name);
}

function isVectorEntry(entry: BrowserEntry): boolean {
  return isVectorFilename(entry.name);
}

export function SessionFileBrowserBody({ sid, initialSpace, initialPath = '', hideTabs = false, embedded = false, onPick }: {
  sid: string; initialSpace: 'session' | 'uploads'; initialPath?: string; hideTabs?: boolean; embedded?: boolean; onPick?: (entry: BrowserEntry) => void;
}) {
  const [space, setSpace] = useState(initialSpace);
  const rootPath = initialPath;
  const initialResolvedPath = (() => {
    if (!embedded) return rootPath;
    const saved = useWorkbenchStore.getState().sessionBrowserPaths[`${sid}:${initialSpace}:${rootPath}`];
    if (!saved) return rootPath;
    if (!rootPath || saved === rootPath || saved.startsWith(`${rootPath}/`)) return saved;
    return rootPath;
  })();
  const [path, setPath] = useState(initialResolvedPath);
  const [location, setLocation] = useState(initialResolvedPath);
  const [listing, setListing] = useState<BrowserListing | null>(null);
  const [selected, setSelected] = useState<GroupedBrowserEntry | null>(null);
  const [document, setDocument] = useState<BrowserDocument | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [reading, setReading] = useState(false);
  const [imageError, setImageError] = useState<string | null>(null);
  const [inlinePreview, setInlinePreview] = useState<PreviewResponse | null>(null);
  const [inlinePreviewLoading, setInlinePreviewLoading] = useState(false);
  const [openingMap, setOpeningMap] = useState(false);
  const [openingEntryPath, setOpeningEntryPath] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [copyPath, setCopyPath] = useState('');
  const [listCollapsed, setListCollapsed] = useState(false);
  const [previewFullscreen, setPreviewFullscreen] = useState(false);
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
      if (!('entries' in result) || result.session_id !== sid || result.space !== space || result.path !== path) throw new Error('文件列表与当前对话不匹配。');
      setListing(result);
    }).catch((cause) => { if (!controller.signal.aborted && listingRevision.current === ticket) setError(cause instanceof Error ? cause.message : '无法打开目录。'); })
      .finally(() => { if (!controller.signal.aborted && listingRevision.current === ticket) setLoading(false); });
    return () => controller.abort();
  }, [sid, space, path, version, identity]);
  const isProjectEntry = Boolean(selected?.source === 'project' && selected.project_id && selected.project_path);
  const projectDocState = useProjectFileDocument(
    selected?.project_id ?? null,
    selected?.project_path ?? null,
    isProjectEntry,
  );

  useEffect(() => {
    setImageError(null);
    setInlinePreview(null);
    setInlinePreviewLoading(false);
    if (!selected || isProjectEntry) { setDocument(null); setReading(false); return; }
    const controller = new AbortController(), ticket = ++readingRevision.current;
    setReading(true); setDocument(null); setError(null);
    void fileRequest<BrowserDocument>(fileBrowserUrl(sid, space, selected.path, 'file'), { signal: controller.signal }).then((result) => {
      if (!controller.signal.aborted && readingRevision.current === ticket) {
        if (!('text' in result) || result.name !== selected.name || (selected.reference && result.sha256 !== selected.reference.sha256)) throw new Error('文件预览已过期，请刷新后重试。');
        setDocument(result);
      }
    }).catch((cause) => { if (!controller.signal.aborted && readingRevision.current === ticket) setError(cause instanceof Error ? cause.message : '无法预览此文件。'); })
      .finally(() => { if (!controller.signal.aborted && readingRevision.current === ticket) setReading(false); });

    const wantsVectorInline = !onPick && !!selected.reference && isVectorEntry(selected);
    if (wantsVectorInline && selected.reference) {
      setInlinePreviewLoading(true);
      const url = previewUrl({
        source: selected.reference.kind === 'artifact' ? 'artifact' : 'data',
        id: selected.reference.id,
        sha256: selected.reference.sha256,
      }, 'preview');
      void apiRequest<unknown>(url, { signal: controller.signal })
        .then((rawRes) => parsePreview(rawRes))
        .then((res) => {
          if (!controller.signal.aborted && readingRevision.current === ticket) {
            setInlinePreview(res);
          }
        })
        .catch((cause) => {
          if (!controller.signal.aborted && readingRevision.current === ticket) {
            setInlinePreview({
              asset: {
                source: selected.reference!.kind === 'artifact' ? 'artifact' : 'data',
                id: selected.reference!.id,
                run_id: null,
                session_id: sid,
                filename: selected.name,
                content_type: selected.content_type || 'application/octet-stream',
                kind: 'download',
                size_bytes: selected.size_bytes ?? 0,
                sha256: selected.reference!.sha256,
                metadata: {},
              },
              artifact: null,
              truncated: false,
              reason: cause instanceof Error ? cause.message : '无法解析矢量文件。',
              kind: 'download',
            });
          }
        })
        .finally(() => {
          if (!controller.signal.aborted && readingRevision.current === ticket) {
            setInlinePreviewLoading(false);
          }
        });
    }
    return () => controller.abort();
  }, [sid, space, selected, isProjectEntry, identity, onPick]);
  const navigate = (next: string) => {
    listingRevision.current++; readingRevision.current++;
    const target = next.trim();
    const bounded = target === '.' ? rootPath : (rootPath && !target.startsWith(rootPath) ? rootPath : target);
    setPath(bounded); setLocation(bounded); setSelected(null); setDocument(null); setReading(false); setError(null);
    if (embedded) {
      useWorkbenchStore.getState().setSessionBrowserPath(`${sid}:${space}:${rootPath}`, bounded);
    }
    setPreviewFullscreen(false);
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
  const close = () => {
    setPreviewFullscreen(false);
    if (!embedded) useWorkbenchStore.getState().setFilesBrowserOpen(false);
  };

  const handleOpenEntryInMap = async (entry: BrowserEntry, existingGeoJson?: unknown) => {
    if (entry.source === 'project' && entry.project_id && entry.project_path) {
      const isSelectedRow = selected?.path === entry.path;
      const { basename } = splitFilenameParts(entry.name);
      if (isSelectedRow) setOpeningMap(true);
      setOpeningEntryPath(entry.path);
      setError(null);
      try {
        const existingDoc = isSelectedRow ? projectDocState.doc : null;
        await openProjectSpatialInMap(entry.project_id, entry.project_path, basename, existingDoc);
        close();
      } catch (err) {
        setError(err instanceof Error ? err.message : '在地图中打开文件失败。');
      } finally {
        if (isSelectedRow) setOpeningMap(false);
        setOpeningEntryPath(null);
      }
      return;
    }
    if (!entry.reference) return;
    const ref = entry.reference;
    const srcKind = ref.kind === 'artifact' ? 'artifact' : 'data';
    const isSelectedRow = selected?.path === entry.path;
    if (isSelectedRow) setOpeningMap(true);
    setOpeningEntryPath(entry.path);
    setError(null);
    try {
      await openAssetSpatialInMap({
        sid,
        source: srcKind,
        assetId: ref.id,
        sha256: ref.sha256,
        filename: entry.name,
        kindHint: isRasterEntry(entry) ? 'raster' : isVectorEntry(entry) ? 'geojson' : undefined,
        existingGeoJson,
      });
      close();
    } catch (err) {
      setError(err instanceof Error ? err.message : '在地图中打开文件失败。');
    } finally {
      if (isSelectedRow) setOpeningMap(false);
      setOpeningEntryPath(null);
    }
  };

  const handleOpenSpatialInMap = async () => {
    if (!selected) return;
    if (isProjectEntry) {
      await handleOpenEntryInMap(selected);
      return;
    }
    if (inlinePreview?.kind === 'vector_tiles' && selected.reference) {
      const ref = selected.reference;
      setOpeningMap(true);
      setOpeningEntryPath(selected.path);
      setError(null);
      try {
        await openAssetSpatialInMap({
          sid,
          source: ref.kind === 'artifact' ? 'artifact' : 'data',
          assetId: ref.id,
          sha256: ref.sha256,
          filename: selected.name,
          kindHint: 'vector_tiles',
          existingVectorTile: inlinePreview.info,
        });
        close();
      } catch (err) {
        setError(err instanceof Error ? err.message : '在地图中打开文件失败。');
      } finally {
        setOpeningMap(false);
        setOpeningEntryPath(null);
      }
      return;
    }
    await handleOpenEntryInMap(selected, inlinePreview?.kind === 'geojson' ? inlinePreview.data : undefined);
  };
  const canCopy = !!selected?.reference && !!run.data?.editable && run.data.session_id === sid;
  const sessionRefs = useReferenceStore((state) => state.sessions[sid]);
  const selectedRefKey = selected?.reference ? referenceKey(selected.reference) : null;
  const isReferenced = !!(selectedRefKey && sessionRefs?.[selectedRefKey]);
  const isSessionRoot = space === 'session' && path === '';
  const rawVisibleEntries = listing ? (isSessionRoot ? formatSessionRootEntries(listing.entries) : listing.entries) : [];
  const visibleEntries: GroupedBrowserEntry[] = !onPick ? groupShapefileEntries(rawVisibleEntries) : rawVisibleEntries;
  const pathDisplay = formatSessionPathDisplay(space, path);
  const emptyText = space === 'session' && (path === 'run_files' || path === 'skill_outputs')
    ? '暂无任务中间文件（仅记录任务运行期间生成或修改的文件）。'
    : '暂无文件。';
  const referenceProjectInChat = (relPath: string) => {
    const store = useChatStore.getState();
    const activeSid = store.activeSessionId;
    const currentDraft = activeSid ? (store.sessions[activeSid]?.draft ?? '') : store.homeDraft;
    const prefix = currentDraft && !/\s$/.test(currentDraft) ? `${currentDraft} ` : currentDraft;
    store.setDraft(`${prefix}@${relPath} `);
    close();
    useWorkbenchStore.getState().setMobileView('chat');
    requestAnimationFrame(() => documentGlobalFocus());
  };
  const renderActionButtons = () => {
    if (!selected) return null;
    if (isProjectEntry && selected.project_id && selected.project_path) {
      const canOpenMap = isProjectDocSpatial(projectDocState.doc) || isSpatialFilename(selected.name) || isGdbDirectoryName(selected.name);
      return <>
        {!onPick && canOpenMap && (
          <Button size="sm" className="h-7 gap-1 px-2 text-xs" disabled={busy || openingMap} onClick={() => void handleOpenSpatialInMap()}>
            <MapPin className="size-3.5" />
            {openingMap ? '打开中…' : '在地图中打开'}
          </Button>
        )}
        <Button size="sm" variant="outline" className="h-7 gap-1 px-2 text-xs" onClick={() => {
          close();
          useWorkbenchStore.getState().openProjectFile(selected.project_path!);
        }}>
          <FolderCode className="size-3.5" />
          在项目文件中打开
        </Button>
        {!onPick && (
          <Button size="sm" variant="outline" className="h-7 gap-1 px-2 text-xs" onClick={() => referenceProjectInChat(selected.project_path!)}>
            <Send className="size-3.5" />
            引用到对话
          </Button>
        )}
        {!isGdbDirectoryName(selected.name) && (
          <Button size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs" asChild>
            <a href={fileBrowserUrl(sid, space, selected.path, 'download')} download>
              <Download className="size-3.5" />
              下载原文件
            </a>
          </Button>
        )}
      </>;
    }
    return <>
      {!onPick && selected.reference && (isRasterEntry(selected) || (isVectorEntry(selected) && (inlinePreview?.kind === 'geojson' || inlinePreview?.kind === 'vector_tiles'))) && (
        <Button size="sm" className="h-7 gap-1 px-2 text-xs" disabled={busy || openingMap} onClick={() => void handleOpenSpatialInMap()}>
          <MapPin className="size-3.5" />
          {openingMap ? '打开中…' : '在地图中打开'}
        </Button>
      )}
      <Button size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs" asChild>
        <a href={fileBrowserUrl(sid, space, selected.path, 'download')} download>
          <Download className="size-3.5" />
          下载原文件
        </a>
      </Button>
      {selected.reference && onPick && (
        <Button size="sm" className="h-7 px-2 text-xs" disabled={busy || reading || !document} onClick={() => onPick(selected)}>
          加入地图导入清单
        </Button>
      )}
      {selected.reference && !onPick && (isReferenced ? (
        <Button
          size="sm"
          variant="secondary"
          className="h-7 px-2 text-xs"
          disabled={busy}
          onClick={() => {
            if (selectedRefKey) useReferenceStore.getState().remove(sid, selectedRefKey);
          }}
        >
          已引用（点击取消）
        </Button>
      ) : (
        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" disabled={busy || reading || !document} onClick={() => {
          if (useReferenceStore.getState().add(sid, selected.reference!, selected.name, selected.size_bytes ?? 0)) {
            close(); useWorkbenchStore.getState().setMobileView('chat');
            requestAnimationFrame(() => documentGlobalFocus());
          } else setError(useReferenceStore.getState().error);
        }}>引用到对话</Button>
      ))}
      {selected.attachment_id && !onPick && (
        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" disabled={busy || !selected.session_id} onClick={() => { void act(async (signal) => {
          const navigation = useChatStore.getState().navigationVersion;
          const result = await apiRequest<{ attachment: AttachmentInfo }>(`/api/attachments/${encodeURIComponent(selected.attachment_id!)}/metadata`, { signal });
          if (result.attachment.id !== selected.attachment_id || result.attachment.session_id !== selected.session_id) throw new Error('附件所在对话已变化。');
          if (signal.aborted || identity !== useChatStore.getState().identityVersion || navigation !== useChatStore.getState().navigationVersion) return;
          useMediaStore.getState().acceptUploaded(selected.session_id!, result.attachment, identity);
          close();
          if (useChatStore.getState().activeSessionId !== selected.session_id) useChatStore.getState().connectSession(selected.session_id!);
          useWorkbenchStore.getState().setMobileView('chat');
        }); }}>去原对话查看</Button>
      )}
      {!embedded && selected.run_id && !onPick && (
        <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => { close(); useWorkbenchStore.getState().openFiles(selected.run_id!); }}>
          编辑
        </Button>
      )}
    </>;
  };

  const renderPreviewBody = (isFullscreen: boolean) => {
    if (!selected) return null;
    if (isProjectEntry && selected.project_id && selected.project_path) {
      return (
        <ProjectFilePreviewBody
          projectId={selected.project_id}
          selectedPath={selected.project_path}
          doc={projectDocState.doc}
          loading={projectDocState.loading}
          error={projectDocState.error}
          isFullscreen={isFullscreen}
          onReloadOptions={(opts) => { void projectDocState.load(opts); }}
        />
      );
    }
    const isRichBinaryPreview =
      selected.reference?.kind === 'artifact'
      || /\.(pdf|xlsx?|xlsm|docx?|pptx?|chart\.json|html?)$/i.test(selected.name)
      || /(?:pdf|spreadsheet|excel|wordprocessing|presentation|text\/html)/i.test(selected.content_type || '');
    const canEmbedRichPreview = !onPick && !!selected.reference && isRichBinaryPreview && !isRasterEntry(selected) && !isVectorEntry(selected) && !isImageEntry(selected) && !isAudioEntry(selected);
    const previewTarget = selected.reference ? {
      key: `${selected.reference.kind === 'artifact' ? 'artifact' : 'data'}:${selected.reference.id}:${selected.reference.sha256}`,
      source: (selected.reference.kind === 'artifact' ? 'artifact' : 'data') as 'artifact' | 'data',
      id: selected.reference.id,
      sha256: selected.reference.sha256,
      label: selected.name,
      view: {},
    } : null;

    return <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto">
      {!onPick && selected.reference && isRasterEntry(selected) ? (
        <RasterAssetViewer
          target={{
            source: selected.reference.kind === 'artifact' ? 'artifact' : 'data',
            id: selected.reference.id,
            sha256: selected.reference.sha256,
          }}
          mapClassName={
            isFullscreen
              ? 'h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted'
              : 'h-[360px] min-h-[260px] w-full rounded-lg border bg-muted'
          }
        />
      ) : !onPick && selected.reference && isVectorEntry(selected) ? (
        inlinePreviewLoading ? (
          <Loading text="正在加载预览…" />
        ) : inlinePreview?.kind === 'vector_tiles' ? (
          <VectorTileAssetViewer
            info={inlinePreview.info}
            mapClassName={
              isFullscreen
                ? 'h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted'
                : 'h-[360px] min-h-[260px] w-full rounded-lg border bg-muted'
            }
          />
        ) : inlinePreview?.kind === 'geojson' ? (
          <VectorAssetViewer data={inlinePreview.data as unknown as GeoJsonObject} />
        ) : inlinePreview?.kind === 'download' ? (
          <p className="text-xs text-muted-foreground">{inlinePreview.reason || '该矢量文件暂无法直接预览，可下载后查看。'}</p>
        ) : (
          <Loading text="正在加载预览…" />
        )
      ) : (
        reading ? <Loading text="加载中…" /> : document && <>
          {isAudioEntry(selected) && (
            <div className="rounded-md border bg-muted/20 p-2.5" aria-label="音频播放器">
              <audio
                controls
                preload="metadata"
                src={fileBrowserUrl(sid, space, selected.path, 'media')}
                className="w-full"
              />
            </div>
          )}
          {document.text === null && isImageEntry(selected)
            ? (imageError
              ? <p className="text-xs text-destructive">{imageError}</p>
              : <div className="overflow-auto rounded-md border bg-muted/20 p-2">
                  <img
                    src={fileBrowserUrl(sid, space, selected.path, 'content')}
                    alt={selected.name}
                    title="点击放大预览"
                    className={`mx-auto max-w-full cursor-zoom-in rounded object-contain transition-opacity hover:opacity-95 ${isFullscreen ? 'max-h-[80dvh]' : 'max-h-[60dvh]'}`}
                    onClick={() => openImageLightbox({
                      src: fileBrowserUrl(sid, space, selected.path, 'content'),
                      alt: selected.name,
                      downloadUrl: fileBrowserUrl(sid, space, selected.path, 'download'),
                    })}
                    onError={() => setImageError('图片预览加载失败，可下载原文件查看。')}
                  />
                </div>)
            : document.text === null
              ? (isAudioEntry(selected)
                ? (document.reason ? <p className="text-xs text-muted-foreground">{document.reason}</p> : null)
                : canEmbedRichPreview && previewTarget
                  ? <ArtifactPreview
                      key={previewTarget.key}
                      target={previewTarget}
                      epoch={0}
                      embedded
                      mapClassName={
                        isFullscreen
                          ? 'h-[calc(94dvh-230px)] min-h-[420px] w-full rounded-lg border bg-muted'
                          : 'h-[360px] min-h-[260px] w-full rounded-lg border bg-muted'
                      }
                    />
                  : <p className="text-xs text-muted-foreground">{document.reason}</p>)
              : <pre className="max-h-[60dvh] overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-2 font-mono text-xs">{document.text}</pre>}
          {document.text !== null && document.truncated && <p role="status" className="text-xs text-muted-foreground">{document.reason}</p>}
        </>
      )}
      {selected.attachment_id && !selected.session_id && <p className="text-xs text-muted-foreground">原对话已删除，仍可下载；如需引用请重新上传。</p>}
    </div>;
  };

  return <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden">
    {!hideTabs && <Tabs value={space} onValueChange={(value) => { setSpace(value as typeof space); navigate(''); }}><TabsList className="grid w-full grid-cols-2 shrink-0">
      <TabsTrigger value="session">输入与输出</TabsTrigger><TabsTrigger value="uploads">上传记录</TabsTrigger>
    </TabsList></Tabs>}
    <div className="flex shrink-0 flex-wrap items-center gap-1.5 text-xs">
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
      {!rootPath && <Button size="sm" variant="ghost" className="h-7 px-2" onClick={() => { setListCollapsed(false); navigate(''); }}><FolderOpen className="size-3" />根目录</Button>}
      <Button size="sm" variant="ghost" className="h-7 gap-1 px-2" disabled={path === rootPath || !path || space !== 'session'} onClick={() => {
        const parent = path.split('/').slice(0, -1).join('/');
        setListCollapsed(false);
        navigate(rootPath && parent.length < rootPath.length ? rootPath : parent);
      }}><ArrowLeft className="size-3" />上一级</Button>
      <Button size="icon-sm" variant="ghost" className="h-7 w-7" aria-label="刷新文件" onClick={() => {
        listingRevision.current++; readingRevision.current++; setVersion((value) => value + 1);
        if (selected) { setDocument(null); setSelected({ ...selected }); }
        if (rid) run.refresh();
      }}><RefreshCw className="size-3" /></Button>
      <span className="min-w-0 truncate font-mono text-muted-foreground" title={pathDisplay}>{pathDisplay}</span>
    </div>
    {space === 'session' && !hideTabs && <form className="flex shrink-0 gap-2" onSubmit={(event) => { event.preventDefault(); navigate(location); }}>
      <Input aria-label="目录路径" value={location} onChange={(event) => setLocation(event.target.value)} placeholder="输入目录路径" />
      <Button type="submit" variant="outline">打开目录</Button>
    </form>}
    {error && <div className="shrink-0"><ErrorNotice message={error} /></div>}
    <div className={`grid min-h-0 flex-1 gap-2 ${listCollapsed ? 'grid-cols-1' : 'md:grid-cols-[minmax(150px,196px)_minmax(0,1fr)]'}`}>
      {!listCollapsed && <section className="min-h-0 max-h-60 space-y-1 overflow-y-auto rounded-lg border p-2 md:h-full md:max-h-none" aria-label="文件列表">
        {loading ? <Loading text="加载中…" /> : visibleEntries.length === 0 ? <EmptyState>{emptyText}</EmptyState> : visibleEntries.map((entry) => {
          const rootMeta = isSessionRoot ? rootFolderDisplay[entry.path] : undefined;
          const isProjectRowSpatial = entry.source === 'project' && (isSpatialFilename(entry.name) || isGdbDirectoryName(entry.name));
          const canQuickOpenMap = !onPick && entry.kind === 'file' && ((Boolean(entry.reference) && isSpatialFilename(entry.name)) || isProjectRowSpatial);
          const isRowOpening = openingEntryPath === entry.path;
          const displayName = entry.source === 'project' ? splitFilenameParts(entry.name).basename : entry.name;
          const companionCount = entry.companions?.length ?? 0;
          return <div key={entry.path} className={`flex w-full items-center gap-1 rounded-md px-1 py-0.5 text-xs transition-colors ${selected?.path === entry.path ? 'bg-secondary font-medium text-foreground' : 'hover:bg-muted/60 text-foreground/85'}`}>
            <button type="button"
              className="flex min-w-0 flex-1 items-center gap-2 rounded px-1 py-1 text-left"
              data-session-file-path={entry.path}
              title={rootMeta ? `${rootMeta.label} - ${rootMeta.hint}` : `${entry.name} (${sourceNames[entry.source]})${companionCount ? ` · 含 ${companionCount} 个配套文件` : ''}`}
              onClick={() => choose(entry)}>
              <FileIcon filename={displayName} isDirectory={entry.kind === 'directory' || isGdbDirectoryName(displayName)} className="size-3.5 shrink-0" />
              {rootMeta ? (
                <span className="min-w-0 flex-1 truncate">{rootMeta.label}</span>
              ) : (
                <SplitFilename name={displayName} className="flex-1" />
              )}
              {companionCount > 0 && (
                <span className="shrink-0 rounded bg-muted px-1 py-0.5 text-[10px] font-medium text-muted-foreground">+{companionCount}</span>
              )}
              {!rootMeta && <span className="shrink-0 text-[11px] text-muted-foreground">
                {entry.kind === 'directory' ? '目录' : formatBytes(entry.size_bytes)}
              </span>}
            </button>
            {canQuickOpenMap && (
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-6 w-6 shrink-0 text-muted-foreground hover:text-seal"
                aria-label={`在地图中打开 ${displayName}`}
                title="直接在地图中打开"
                disabled={busy || isRowOpening}
                onClick={() => void handleOpenEntryInMap(entry, selected?.path === entry.path && inlinePreview?.kind === 'geojson' ? inlinePreview.data : undefined)}
              >
                {isRowOpening ? <Loader2 className="size-3.5 animate-spin" /> : <MapPin className="size-3.5" />}
              </Button>
            )}
          </div>;
        })}
        {listing?.truncated && <p className="px-2 py-1 text-[11px] text-muted-foreground">目录条目过多，仅展示前 500 项。</p>}
      </section>}
      <section className="flex min-h-0 min-w-0 flex-col gap-2 overflow-hidden rounded-lg border p-2.5" aria-label="文件预览">
        {!selected ? <div className="flex h-48 items-center justify-center text-xs text-muted-foreground">点击左侧文件可预览、下载或引用到对话。</div> : <>
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b pb-1.5">
            <div className="min-w-0 flex-1">
              <h3 className="truncate text-sm font-medium" title={selected.name}>
                {selected.source === 'project' ? splitFilenameParts(selected.name).basename : selected.name}
              </h3>
              <p className="truncate text-[11px] text-muted-foreground" title={selected.project_path ?? selected.name}>
                {selected.project_path ? `${selected.project_path} · ` : ''}{sourceNames[selected.source]} · {formatBytes(selected.size_bytes)}
              </p>
              {selected.companions && selected.companions.length > 0 && (
                <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-muted-foreground">
                  <span>配套文件：</span>
                  {selected.companions.map((comp) => (
                    <a
                      key={comp.path}
                      href={fileBrowserUrl(sid, space, comp.path, 'download')}
                      download
                      className="rounded border border-border/70 bg-muted/40 px-1.5 py-0.5 hover:bg-muted hover:text-foreground"
                      title={`下载 ${comp.name}`}
                    >
                      {splitFilenameParts(comp.name).ext || comp.name}
                    </a>
                  ))}
                </div>
              )}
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
              <p>正在全屏弹窗中查看 {selected.name}</p>
              <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setPreviewFullscreen(false)}>
                退出全屏查看
              </Button>
            </div>
          ) : (
            renderPreviewBody(false)
          )}
          {!embedded && selected.reference && !onPick && <section className="shrink-0 space-y-1.5 rounded-lg border bg-muted/20 p-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium">复制到当前任务工作目录</span>
              {run.data ? (
                <span className="truncate text-muted-foreground">目标任务：{run.data.title} · {run.data.id.slice(0, 8)}</span>
              ) : (
                <span className="text-muted-foreground">请先选择一个当前对话的可编辑任务目录。</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Input className="h-7 flex-1 text-xs" aria-label="复制后的任务相对路径" value={copyPath} onChange={(event) => setCopyPath(event.target.value)} />
              <Button size="sm" variant="outline" className="h-7 shrink-0 px-2 text-xs" disabled={!canCopy || busy || !copyPath.trim()} onClick={() => { void act(async (signal) => {
                const current = useChatStore.getState(), navigation = current.navigationVersion;
                const local = useFileStore.getState().documents[fileKey(sid, rid!, copyPath.trim())];
                if (local && draftDirty(local)) throw new Error('该路径已有未保存草稿，请先保存或换个名称。');
                const result = await fileRequest<FileImportReply>(`/api/session-files/${encodeURIComponent(sid)}/import/${encodeURIComponent(rid!)}`, {
                  method: 'POST', signal, body: JSON.stringify({ reference: selected.reference, path: copyPath.trim() }),
                });
                if (!('saved' in result) || !result.saved) throw new Error('复制未确认，请重试。');
                if (signal.aborted || current.identityVersion !== useChatStore.getState().identityVersion || navigation !== useChatStore.getState().navigationVersion) return;
                await useFileStore.getState().open(sid, rid!, result.path);
                if (signal.aborted || navigation !== useChatStore.getState().navigationVersion) return;
                close(); useWorkbenchStore.getState().openFiles(rid!);
              }); }}>复制到当前任务</Button>
            </div>
          </section>}
        </>}
      </section>
    </div>
    {previewFullscreen && selected && (
      <Dialog open onOpenChange={setPreviewFullscreen}>
        <DialogContent className="flex h-[94dvh] w-[95vw] max-w-none flex-col gap-2 overflow-hidden p-4 sm:max-w-none">
          <DialogHeader className="shrink-0 border-b pb-2 pr-8">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0 flex-1">
                <DialogTitle className="break-all text-sm font-semibold">{selected.name}</DialogTitle>
                <DialogDescription className="sr-only">全屏查看会话文件</DialogDescription>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {renderActionButtons()}
              </div>
            </div>
          </DialogHeader>
          {renderPreviewBody(true)}
        </DialogContent>
      </Dialog>
    )}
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
    if (open && !sid) void ensureSession().catch((cause) => { if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '无法打开文件列表，请重试。'); });
    return () => controller.abort();
  }, [open, sid, ensureSession, identity]);
  return <Dialog open={open} onOpenChange={(value) => useWorkbenchStore.getState().setFilesBrowserOpen(value)}>
    <DialogContent className="flex h-[85dvh] w-[95vw] max-w-none flex-col overflow-hidden sm:max-w-5xl">
      <DialogHeader><DialogTitle>对话与上传文件</DialogTitle><DialogDescription>浏览输入、输出或历史上传文件，支持预览、下载与引用。</DialogDescription></DialogHeader>
      <ErrorNotice message={error} />
      {sid ? <SessionFileBrowserBody key={`${identity}:${sid}:${initialSpace}`} sid={sid} initialSpace={initialSpace} /> : <Loading text="加载中…" />}
    </DialogContent>
  </Dialog>;
}
