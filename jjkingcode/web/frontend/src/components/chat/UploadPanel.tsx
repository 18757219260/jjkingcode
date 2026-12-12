import { useEffect, useRef, useState } from 'react';
import {
  Plus, X, Image as ImageIcon, RotateCw
} from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useUploadStore, uploadIsActive } from '@/store/useUploadStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { openImageLightbox } from '@/store/useImageLightboxStore';
import type { UploadItem, UploadPhase } from '@/store/useUploadStore';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { ErrorNotice } from '@/components/Feedback';
import { FileIcon } from './FileIcon';

const names: Record<UploadPhase, string> = {
  queued: '排队中', hashing: '准备中', checking: '检查中', uploading: '上传中',
  finalizing: '处理中', cancelling: '取消中', awaiting_file: '需重选文件',
  paused: '已暂停', unknown: '状态未知', failed: '上传失败', completed: '已上传',
  cancelled: '已取消', expired: '已过期',
};
const size = (bytes: number) => bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${(bytes / 1024).toFixed(1)} KB`;

export function UploadControls({ onError }: { onError?: (msg: string | null) => void } = {}) {
  const { ensureSession } = useActiveChat();
  const picker = useRef<HTMLInputElement>(null), camera = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const choose = async (files: File[]) => {
    if (!files.length) return;
    const state = useChatStore.getState(), identity = state.identityVersion, navigation = state.navigationVersion;
    setError(null);
    onError?.(null);
    try {
      const sid = await ensureSession(), current = useChatStore.getState();
      if (identity !== current.identityVersion || sid !== current.activeSessionId || (state.activeSessionId && navigation !== current.navigationVersion)) return;
      useUploadStore.getState().enqueue(files, sid, 'auto');
    } catch (cause) {
      const msg = cause instanceof Error ? cause.message : '无法添加文件，请重试。';
      if (onError) onError(msg);
      else setError(msg);
    }
  };
  return <>
    <Button
      id="media-file-btn"
      size="icon-sm"
      variant="ghost"
      type="button"
      aria-label="上传文件"
      title="上传文件"
      className="size-7 @sm:size-8 shrink-0 rounded-full text-muted-foreground hover:bg-muted/70 hover:text-foreground"
      onClick={() => picker.current?.click()}
    >
      <Plus className="size-4" />
    </Button>
    <input id="media-file-input" ref={picker} type="file" multiple hidden onChange={(event) => {
      const files = Array.from(event.target.files ?? []); event.currentTarget.value = ''; void choose(files);
    }} />
    <input id="media-camera-input" ref={camera} type="file" accept="image/*" capture="environment" hidden onChange={(event) => {
      const files = Array.from(event.target.files ?? []); event.currentTarget.value = ''; void choose(files);
    }} />
    {!onError && error && <div className="basis-full"><ErrorNotice message={error} /></div>}
  </>;
}

function useObjectUrl(file: File | null | undefined, enabled: boolean): string | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!enabled || !file) {
      setUrl(null);
      return;
    }
    let created: string | null = null;
    try {
      created = URL.createObjectURL(file);
      setUrl(created);
    } catch {
      setUrl(null);
    }
    return () => {
      if (created) URL.revokeObjectURL(created);
    };
  }, [file, enabled]);
  return url;
}

function UploadCard({ value, otherSession }: { value: UploadItem; otherSession: boolean }) {
  const picker = useRef<HTMLInputElement>(null);
  const active = uploadIsActive(value), done = ['completed', 'cancelled', 'expired'].includes(value.phase);
  const selecting = !value.file && value.phase !== 'completed';
  const percent = (bytes: number) => Math.min(100, Math.floor(bytes / Math.max(1, value.size) * 100));
  const hashing = ['hashing', 'checking'].includes(value.phase) && value.hashed < value.size;
  const isImage = value.contentType.startsWith('image/') || /\.(png|jpe?g|webp|gif|svg)$/i.test(value.filename);

  const serverUrl = isImage
    ? value.kind === 'media' && value.intent?.asset_id
      ? `/api/attachments/${encodeURIComponent(value.intent.asset_id)}`
      : value.asset?.id
        ? `/api/data-assets/${encodeURIComponent(value.asset.id)}/download`
        : null
    : null;
  const objectUrl = useObjectUrl(value.file, isImage);
  const localUrl: string | null = objectUrl ?? serverUrl;

  const openCompletedImage = () => {
    if (localUrl) {
      openImageLightbox({ src: localUrl, alt: value.filename, downloadUrl: serverUrl ?? localUrl });
    } else if (value.asset?.id) {
      useWorkbenchStore.getState().openPreview('data', value.asset.id, value.asset.sha256, value.filename);
    }
  };

  // Compact tile for completed images
  if (value.phase === 'completed' && isImage) {
    return (
      <article
        data-upload-id={value.id}
        data-upload-phase={value.phase}
        className="group relative inline-flex flex-col items-center rounded-lg border bg-card p-1 shadow-xs select-none"
      >
        <div
          role="button"
          tabIndex={0}
          aria-label={`预览图片：${value.filename}`}
          className="h-14 w-14 rounded-md overflow-hidden bg-muted flex items-center justify-center cursor-zoom-in focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-seal/25"
          title={`预览：${value.filename}`}
          onClick={openCompletedImage}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              openCompletedImage();
            }
          }}
        >
          {localUrl ? (
            <img src={localUrl} alt={value.filename} className="h-full w-full object-cover transition-transform group-hover:scale-105" />
          ) : (
            <ImageIcon className="h-6 w-6 text-muted-foreground" />
          )}
        </div>
        <span className="sr-only">{value.filename}</span>
        <span className="max-w-[56px] truncate text-[11px] text-muted-foreground mt-0.5" title={value.filename}>
          {value.filename}
        </span>
        <Button
          size="icon-xs"
          variant="destructive"
          aria-label={`移除：${value.filename}`}
          className="absolute -top-1.5 -right-1.5 h-4 w-4 rounded-full p-0 shadow-sm"
          onClick={() => useUploadStore.getState().remove(value.id)}
        >
          <X className="h-2.5 w-2.5" />
        </Button>
      </article>
    );
  }

  // Compact chip for completed documents and other files
  if (value.phase === 'completed') {
    return (
      <article
        data-upload-id={value.id}
        data-upload-phase={value.phase}
        className="group relative inline-flex items-center gap-2 rounded-lg border bg-card px-2.5 py-1.5 text-xs shadow-xs select-none cursor-pointer hover:bg-muted/50 transition-colors"
        title={`预览：${value.filename}`}
        onClick={() => {
          if (value.asset?.id) {
            useWorkbenchStore.getState().openPreview('data', value.asset.id, value.asset.sha256, value.filename);
          }
        }}
      >
        <FileIcon filename={value.filename} className="h-4 w-4 shrink-0" />
        <div className="min-w-0 max-w-[160px]">
          <strong className="block truncate font-medium text-foreground">{value.filename}</strong>
          <span className="text-[11px] text-muted-foreground">{size(value.size)}</span>
        </div>
        <Button
          size="icon-xs"
          variant="ghost"
          aria-label={`移除：${value.filename}`}
          className="ml-1 h-4 w-4 rounded-full p-0 text-muted-foreground hover:bg-destructive/15 hover:text-destructive"
          onClick={(e) => {
            e.stopPropagation();
            useUploadStore.getState().remove(value.id);
          }}
        >
          <X className="h-3 w-3" />
        </Button>
      </article>
    );
  }

  // Active / processing or error upload card
  return <article data-upload-id={value.id} data-upload-phase={value.phase} className="space-y-2 rounded-lg border p-3 text-xs w-full max-w-sm">
    <div className="flex flex-wrap items-center justify-between gap-2"><strong className="min-w-0 break-all">{value.filename}</strong><Badge variant="outline">{value.kind === 'media' ? '附件' : '资料'}</Badge></div>
    <p role="status">{names[value.phase]} · {size(value.size)}{otherSession ? ` · 其他对话 ${value.sid.slice(0, 8)}` : ''}</p>
    {!done && value.phase !== 'awaiting_file' && <>
      <progress className="h-2 w-full accent-primary" aria-label={`${value.filename}${hashing ? '准备进度' : '上传进度'}`}
        max={Math.max(1, value.size)} value={hashing ? value.hashed : value.sent} />
      <p className="text-muted-foreground">{hashing ? `准备中 ${percent(value.hashed)}%` : value.phase === 'finalizing'
        ? '处理中…'
        : `已上传 ${percent(value.sent)}%`}</p>
    </>}
    {value.error && <ErrorNotice message={value.error} />}
    <div className="flex flex-wrap items-center gap-2">
      {!done && <Button size="sm" variant="ghost" disabled={value.phase === 'cancelling'} aria-label={`取消上传：${value.filename}`} onClick={() => { void useUploadStore.getState().cancel(value.id); }}><X />取消</Button>}
      {!active && <>
        {selecting ? <Button size="sm" variant="outline" onClick={() => {
          picker.current?.click();
        }}>重选文件</Button> : <Button size="sm" variant="outline" aria-label={`重试：${value.filename}`} onClick={() => useUploadStore.getState().retry(value.id)}>{done ? '重传' : '重试'}</Button>}
        {!selecting && <Button size="sm" variant="ghost" onClick={() => {
          picker.current?.click();
        }}>重选文件</Button>}
        <input type="file" ref={picker} hidden aria-label={`重选：${value.filename}`} onChange={(event) => {
          const file = event.target.files?.[0]; event.currentTarget.value = '';
          if (file) useUploadStore.getState().reselect(value.id, file);
        }} />
      </>}
      {!active && (value.intent || value.attempted) && !done && <Button size="sm" variant="ghost" onClick={() => { void useUploadStore.getState().refresh(value.id); }}>检查状态</Button>}
      {!active && !done && value.kind === 'media' && value.file && <Button size="sm" variant="ghost" onClick={() => { void useUploadStore.getState().asData(value.id); }}>改传资料</Button>}
      {done && <Button size="sm" variant="ghost" aria-label={`移除：${value.filename}`} onClick={() => useUploadStore.getState().remove(value.id)}>移除</Button>}
    </div>
    {value.phase === 'awaiting_file' && <p className="text-muted-foreground">刷新后需重选原文件才能继续上传。</p>}
  </article>;
}

function CompactUploadItem({ value }: { value: UploadItem }) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const isFailed = ['failed', 'unknown', 'paused', 'awaiting_file'].includes(value.phase) || !!value.error;
  const isImage = value.contentType.startsWith('image/') || /\.(png|jpe?g|webp|gif|svg)$/i.test(value.filename);
  const localUrl = useObjectUrl(value.file, isFailed && isImage);

  const handleRetry = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!value.file) {
      fileInputRef.current?.click();
    } else {
      useUploadStore.getState().retry(value.id);
    }
  };

  const fileInput = (
    <input
      type="file"
      ref={fileInputRef}
      hidden
      aria-label={`重选：${value.filename}`}
      onChange={(event) => {
        const file = event.target.files?.[0];
        event.currentTarget.value = '';
        if (file) useUploadStore.getState().reselect(value.id, file);
      }}
    />
  );

  if (isFailed && isImage) {
    return (
      <article
        data-upload-id={value.id}
        data-upload-phase={value.phase}
        className="group relative inline-flex flex-col items-center rounded-lg border-2 border-destructive/80 bg-destructive/5 p-1 shadow-xs select-none"
        title={`上传失败：${value.error || value.filename}`}
      >
        {fileInput}
        <div className="relative h-14 w-14 rounded-md overflow-hidden bg-muted flex items-center justify-center">
          {localUrl ? (
            <img src={localUrl} alt={value.filename} className="h-full w-full object-cover opacity-50" />
          ) : (
            <ImageIcon className="h-6 w-6 text-destructive/70" />
          )}
          <Button
            size="icon-xs"
            variant="destructive"
            aria-label={`重试：${value.filename}`}
            title={`重试：${value.filename}`}
            className="absolute inset-0 m-auto h-7 w-7 rounded-full p-0 shadow-md bg-destructive hover:bg-destructive/90 text-destructive-foreground flex items-center justify-center"
            onClick={handleRetry}
          >
            <RotateCw className="h-4 w-4" />
          </Button>
        </div>
        <span className="sr-only">{value.filename}</span>
        <span className="max-w-[56px] truncate text-[11px] text-destructive font-medium mt-0.5" title={value.filename}>
          {value.filename}
        </span>
        <Button
          size="icon-xs"
          variant="ghost"
          aria-label={`移除：${value.filename}`}
          className="absolute -top-1.5 -right-1.5 h-4 w-4 rounded-full p-0 bg-background border shadow-xs hover:bg-destructive/15 hover:text-destructive"
          onClick={(e) => {
            e.stopPropagation();
            useUploadStore.getState().remove(value.id);
          }}
        >
          <X className="h-2.5 w-2.5" />
        </Button>
      </article>
    );
  }

  if (isFailed) {
    return (
      <article
        data-upload-id={value.id}
        data-upload-phase={value.phase}
        className="group inline-flex items-center gap-1.5 rounded-full border border-destructive/80 bg-destructive/10 px-2.5 py-1 text-xs text-foreground shadow-xs select-none"
        title={`上传失败：${value.error || value.filename}`}
      >
        {fileInput}
        <FileIcon filename={value.filename} className="h-3.5 w-3.5 shrink-0 text-destructive" />
        <span className="max-w-[140px] truncate font-medium text-foreground">{value.filename}</span>
        <span className="text-[11px] text-destructive font-medium">失败</span>
        <Button
          size="icon-xs"
          variant="ghost"
          aria-label={`重试：${value.filename}`}
          title={`重试：${value.filename}`}
          className="h-4 w-4 rounded-full p-0 text-destructive hover:bg-destructive/20 hover:text-destructive flex items-center justify-center transition-colors"
          onClick={handleRetry}
        >
          <RotateCw className="h-3.5 w-3.5 text-destructive" />
        </Button>
        <Button
          size="icon-xs"
          variant="ghost"
          aria-label={`移除：${value.filename}`}
          className="h-3.5 w-3.5 rounded-full p-0 text-muted-foreground hover:bg-destructive/20 hover:text-destructive flex items-center justify-center"
          onClick={(e) => {
            e.stopPropagation();
            useUploadStore.getState().remove(value.id);
          }}
        >
          <X className="h-2.5 w-2.5" />
        </Button>
      </article>
    );
  }

  return (
    <div
      key={value.id}
      data-upload-id={value.id}
      data-upload-phase={value.phase}
      className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/5 px-2.5 py-1 text-xs text-foreground"
    >
      <span className="max-w-[140px] truncate font-medium">{value.filename}</span>
      <span className="text-[11px] text-muted-foreground">
        {value.phase === 'uploading' ? `${Math.floor((value.sent / Math.max(1, value.size)) * 100)}%` : names[value.phase]}
      </span>
      <Button
        size="icon-xs"
        variant="ghost"
        aria-label={`取消上传：${value.filename}`}
        className="h-3.5 w-3.5 rounded-full p-0 text-muted-foreground hover:text-destructive"
        onClick={() => { void useUploadStore.getState().cancel(value.id); }}
      >
        <X className="h-2.5 w-2.5" />
      </Button>
    </div>
  );
}

export function UploadQueue({ sid, compact = false, collapsed = false }: { sid: string | null; compact?: boolean; collapsed?: boolean }) {
  const items = useUploadStore((state) => state.items);
  const error = useUploadStore((state) => state.error);
  const [all, setAll] = useState(false);
  const current = items.filter((value) => all || value.sid === sid);
  const other = items.filter((value) => value.sid !== sid).length;

  if (compact) {
    const activeItems = current.filter((item) =>
      uploadIsActive(item) ||
      ['failed', 'unknown', 'paused', 'awaiting_file'].includes(item.phase) ||
      !!item.error
    );
    if (!activeItems.length) return null;
    return (
      <>
        {activeItems.map((value) => (
          <CompactUploadItem key={value.id} value={value} />
        ))}
      </>
    );
  }

  return <details open={!collapsed} className="space-y-2 rounded-lg border p-2" aria-label="上传队列">
    <summary className="cursor-pointer text-xs font-medium">上传列表（{items.length}/10）</summary>
    <ErrorNotice message={error} />
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <Button size="sm" variant="ghost" disabled={!sid} onClick={() => { if (sid) void useUploadStore.getState().load(sid); }}>恢复记录</Button>
      {!!items.length && <>
        {!!other && <label className="flex items-center gap-1"><input type="checkbox" checked={all} onChange={(event) => setAll(event.target.checked)} />显示其他对话（{other}）</label>}
        <Button size="sm" variant="ghost" onClick={() => useUploadStore.getState().clearFinished()}>清理已完成</Button>
        <Button size="sm" variant="ghost" disabled={items.every((value) => ['completed', 'cancelled', 'expired'].includes(value.phase))} onClick={() => {
          void (async () => {
            const pending = [...useUploadStore.getState().items].sort((a, b) => Number(!a.intent) - Number(!b.intent));
            for (const value of pending) await useUploadStore.getState().cancel(value.id);
          })();
        }}>全部取消</Button>
      </>}
    </div>
    <div className="flex flex-wrap items-center gap-2">
      {current.map((value) => <UploadCard key={value.id} value={value} otherSession={value.sid !== sid} />)}
    </div>
  </details>;
}
