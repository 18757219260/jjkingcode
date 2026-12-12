import { useCallback, useEffect, useRef, useState } from 'react';
import { Dialog as DialogPrimitive } from 'radix-ui';
import { Download, Minus, Plus, RotateCcw, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useImageLightboxStore } from '@/store/useImageLightboxStore';

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 3;
const BUTTON_ZOOM_STEP = 0.25;

function clampZoom(value: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(value * 100) / 100));
}

export interface ImageLightboxProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  src: string;
  alt: string;
  downloadUrl?: string;
}

/**
 * Full-viewport zoomable image lightbox matching Antigravity preview ergonomics
 * and the warm paper/ink 澄纸墨韵 surface system.
 */
export function ImageLightbox({ open, onOpenChange, src, alt, downloadUrl }: ImageLightboxProps) {
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const [naturalSize, setNaturalSize] = useState<{ width: number; height: number } | null>(null);
  const [loadError, setLoadError] = useState(false);
  const dragOrigin = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null);
  const suppressBackdropClose = useRef(false);

  const resetView = useCallback(() => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  }, []);

  const stepZoom = useCallback((delta: number) => {
    setZoom((prev) => {
      const next = clampZoom(prev + delta);
      if (next <= 1) setPan({ x: 0, y: 0 });
      return next;
    });
  }, []);

  useEffect(() => {
    if (!open) return;
    resetView();
    setNaturalSize(null);
    setLoadError(false);
    setDragging(false);
    dragOrigin.current = null;
    suppressBackdropClose.current = false;
  }, [open, src, resetView]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === '+' || event.key === '=') {
        event.preventDefault();
        stepZoom(BUTTON_ZOOM_STEP);
      } else if (event.key === '-' || event.key === '_') {
        event.preventDefault();
        stepZoom(-BUTTON_ZOOM_STEP);
      } else if (event.key === '0') {
        event.preventDefault();
        resetView();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, resetView, stepZoom]);

  const effectiveDownloadUrl = downloadUrl || src;
  const zoomPercent = Math.round(zoom * 100);
  const isDefaultView = zoom === 1 && pan.x === 0 && pan.y === 0;

  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay
          data-slot="image-lightbox-overlay"
          className="fixed inset-0 z-[2400] bg-[#141514]/72 backdrop-blur-sm dark:bg-black/82 data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0"
        />
        <DialogPrimitive.Content
          data-slot="image-lightbox-content"
          aria-label={alt ? `图片预览：${alt}` : '图片预览'}
          onWheel={(event) => {
            if (!event.deltaY) return;
            event.preventDefault();
            stepZoom(event.deltaY < 0 ? 0.15 : -0.15);
          }}
          className="fixed inset-0 z-[2400] flex items-center justify-center outline-none data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0"
        >
          <DialogPrimitive.Title className="sr-only">
            {alt ? `图片预览：${alt}` : '图片预览'}
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">
            在当前界面放大、缩小、下载或关闭图片预览，按 Esc 退出。
          </DialogPrimitive.Description>

          {/* Top-left file info pill */}
          <div className="pointer-events-auto fixed top-4 left-4 z-10 flex max-w-[calc(100vw-11rem)] items-center gap-2 rounded-full border border-border/80 bg-card/95 px-3.5 py-1.5 text-xs shadow-(--ink-shadow-popover) backdrop-blur-md">
            <span className="truncate font-medium text-foreground">{alt || '图片预览'}</span>
            {naturalSize && (
              <span className="shrink-0 border-l border-border/75 pl-2 tabular-nums text-muted-foreground">
                {naturalSize.width} × {naturalSize.height}
              </span>
            )}
          </div>

          {/* Top-right circular floating controls */}
          <div className="pointer-events-auto fixed top-4 right-4 z-10 flex items-center gap-2">
            {!isDefaultView && (
              <Button
                type="button"
                variant="outline"
                size="icon"
                aria-label="重置视图"
                title="还原 100% (0)"
                className="size-10 rounded-full border-border/80 bg-card/95 text-foreground shadow-(--ink-shadow-popover) backdrop-blur-md hover:bg-card"
                onClick={resetView}
              >
                <RotateCcw className="size-4" />
              </Button>
            )}
            <Button
              type="button"
              variant="outline"
              size="icon"
              asChild
              className="size-10 rounded-full border-border/80 bg-card/95 text-foreground shadow-(--ink-shadow-popover) backdrop-blur-md hover:bg-card"
            >
              <a
                href={effectiveDownloadUrl}
                download={alt || true}
                aria-label="下载原图"
                title="下载原图"
              >
                <Download className="size-4" />
              </a>
            </Button>
            <DialogPrimitive.Close asChild>
              <Button
                type="button"
                variant="outline"
                size="icon"
                aria-label="关闭图片预览"
                title="关闭 (Esc)"
                className="size-10 rounded-full border-border/80 bg-card/95 text-foreground shadow-(--ink-shadow-popover) backdrop-blur-md hover:bg-card"
              >
                <X className="size-4" />
              </Button>
            </DialogPrimitive.Close>
          </div>

          {/* Interactive viewport stage */}
          <div
            data-testid="image-lightbox-stage"
            className="flex h-full w-full items-center justify-center overflow-hidden p-6 sm:p-14"
            onClick={(event) => {
              if (suppressBackdropClose.current) {
                suppressBackdropClose.current = false;
                return;
              }
              if (event.target === event.currentTarget) {
                onOpenChange(false);
              }
            }}
            onPointerMove={(event) => {
              const origin = dragOrigin.current;
              if (!origin) return;
              const dx = event.clientX - origin.x;
              const dy = event.clientY - origin.y;
              if (Math.abs(dx) > 4 || Math.abs(dy) > 4) {
                suppressBackdropClose.current = true;
              }
              setPan({ x: origin.panX + dx, y: origin.panY + dy });
            }}
            onPointerUp={() => {
              dragOrigin.current = null;
              setDragging(false);
            }}
            onPointerCancel={() => {
              dragOrigin.current = null;
              setDragging(false);
            }}
          >
            {loadError ? (
              <div className="max-w-sm space-y-3 rounded-2xl border border-border/90 bg-card/95 p-5 text-center shadow-(--ink-shadow-popover) backdrop-blur-md">
                <p className="text-sm font-medium text-foreground">图片预览加载失败</p>
                <p className="text-xs text-muted-foreground">可尝试下载原文件查看，或关闭后重试。</p>
                <div className="flex justify-center gap-2">
                  <Button type="button" size="sm" variant="outline" onClick={() => setLoadError(false)}>
                    重新加载
                  </Button>
                  <Button type="button" size="sm" asChild className="ink-primary-btn">
                    <a href={effectiveDownloadUrl} download={alt || true}>
                      下载原图
                    </a>
                  </Button>
                </div>
              </div>
            ) : (
              <img
                src={src}
                alt={alt}
                draggable={false}
                onLoad={(event) => {
                  const img = event.currentTarget;
                  if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                    setNaturalSize({ width: img.naturalWidth, height: img.naturalHeight });
                  }
                }}
                onError={() => setLoadError(true)}
                onPointerDown={(event) => {
                  if (zoom <= 1) return;
                  event.preventDefault();
                  dragOrigin.current = { x: event.clientX, y: event.clientY, panX: pan.x, panY: pan.y };
                  setDragging(true);
                }}
                style={{
                  transform: `translate3d(${pan.x}px, ${pan.y}px, 0) scale(${zoom})`,
                }}
                className={`max-h-[82dvh] max-w-[90vw] select-none rounded-xl border border-border/45 bg-card object-contain shadow-2xl ${
                  dragging ? 'cursor-grabbing' : zoom > 1 ? 'cursor-grab transition-transform duration-150 ease-out' : 'cursor-default transition-transform duration-150 ease-out'
                }`}
              />
            )}
          </div>

          {/* Bottom floating zoom controls */}
          {!loadError && (
            <div className="pointer-events-auto fixed bottom-5 left-1/2 z-10 flex -translate-x-1/2 items-center gap-1 rounded-full border border-border/85 bg-card/95 px-2 py-1 text-foreground shadow-(--ink-shadow-popover) backdrop-blur-md">
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="缩小图片"
                title="缩小 (-)"
                disabled={zoom <= MIN_ZOOM}
                onClick={() => stepZoom(-BUTTON_ZOOM_STEP)}
                className="size-8 rounded-full text-foreground/85 hover:bg-secondary hover:text-foreground disabled:opacity-35"
              >
                <Minus className="size-4" />
              </Button>
              <button
                type="button"
                aria-label="重置缩放比例"
                title="点击还原 100%"
                onClick={resetView}
                className="min-w-[3.25rem] cursor-pointer rounded-full px-2 py-1 text-center text-xs font-medium tabular-nums text-foreground transition-colors hover:bg-secondary"
              >
                {zoomPercent}%
              </button>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="放大图片"
                title="放大 (+)"
                disabled={zoom >= MAX_ZOOM}
                onClick={() => stepZoom(BUTTON_ZOOM_STEP)}
                className="size-8 rounded-full text-foreground/85 hover:bg-secondary hover:text-foreground disabled:opacity-35"
              >
                <Plus className="size-4" />
              </Button>
            </div>
          )}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

/** Single global Lightbox host driven by useImageLightboxStore. */
export function GlobalImageLightbox() {
  const item = useImageLightboxStore((state) => state.item);
  const close = useImageLightboxStore((state) => state.close);

  return (
    <ImageLightbox
      open={item !== null}
      onOpenChange={(open) => {
        if (!open) close();
      }}
      src={item?.src ?? ''}
      alt={item?.alt ?? ''}
      downloadUrl={item?.downloadUrl}
    />
  );
}
