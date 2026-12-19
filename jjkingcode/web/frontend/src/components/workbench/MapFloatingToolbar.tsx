import { useEffect, useRef } from 'react';
import {
  Check,
  CircleDot,
  Hexagon,
  Keyboard,
  Layers,
  Map as MapIcon,
  PenTool,
  Redo2,
  Spline,
  Square,
  Undo2,
  Upload,
  X,
} from 'lucide-react';
import type { GisProviderInfo } from '@/generated/protocol';
import type { MapMode } from '@/lib/mapDrawing';
import { VECTOR_UPLOAD_ACCEPT } from '@/lib/mapConstants';
import { BasemapControls } from './BasemapControls';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';

interface MapFloatingToolbarProps {
  sid: string;
  drawMode: MapMode;
  onSelectDrawMode: (mode: MapMode) => void;
  pointsCount: number;
  liveAreaMu?: number | null;
  onFinishDraw: () => void;
  onCancelDraw: () => void;
  activeBasemap: GisProviderInfo | null;
  preferredBasemap?: string;
  onSelectBasemap: (provider: GisProviderInfo | null) => void;
  onImportVector: (files: File[]) => void;
  onUndo?: () => void;
  canUndo?: boolean;
  onRedo?: () => void;
  canRedo?: boolean;
  onToggleShortcuts?: () => void;
  shortcutsOpen?: boolean;
  customDrawHint?: string | null;
  activePopover: 'layers' | 'basemap' | null;
  onTogglePopover: (panel: 'layers' | 'basemap') => void;
  onClosePopover: () => void;
  layersCount?: number;
  uploadInputRef?: React.RefObject<HTMLInputElement | null>;
}

const DRAW_MODES: Array<{
  mode: Exclude<MapMode, 'pan'>;
  label: string;
  ariaLabel: string;
  Icon: typeof Hexagon;
}> = [
  { mode: 'polygon', label: '多边形', ariaLabel: '多边形', Icon: Hexagon },
  { mode: 'rectangle', label: '矩形', ariaLabel: '矩形', Icon: Square },
  { mode: 'path', label: '折线', ariaLabel: '折线', Icon: Spline },
  { mode: 'point', label: '标点', ariaLabel: '标记点', Icon: CircleDot },
];

export function MapFloatingToolbar({
  sid,
  drawMode,
  onSelectDrawMode,
  pointsCount,
  liveAreaMu = null,
  onFinishDraw,
  onCancelDraw,
  activeBasemap,
  preferredBasemap,
  onSelectBasemap,
  onImportVector,
  onUndo,
  canUndo = false,
  onRedo,
  canRedo = false,
  onToggleShortcuts,
  shortcutsOpen = false,
  customDrawHint = null,
  activePopover,
  onTogglePopover,
  onClosePopover,
  layersCount = 0,
  uploadInputRef,
}: MapFloatingToolbarProps) {
  const internalFileRef = useRef<HTMLInputElement>(null);
  const fileInputRef = uploadInputRef ?? internalFileRef;
  const toolbarRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (activePopover !== 'basemap') return;
    const handlePointerDown = (e: MouseEvent) => {
      if (toolbarRef.current && !toolbarRef.current.contains(e.target as Node)) {
        onClosePopover();
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [activePopover, onClosePopover]);

  const isDrawing = drawMode !== 'pan';
  const canFinish =
    (drawMode === 'polygon' && pointsCount >= 3) ||
    (drawMode === 'rectangle' && pointsCount >= 2) ||
    (drawMode === 'path' && pointsCount >= 2) ||
    (drawMode === 'point' && pointsCount >= 1);

  return (
    <TooltipProvider delayDuration={150}>
      {/* Top-Right Compact Tool Dock (4 focused controls + conditional Undo) */}
      <div ref={toolbarRef} role="toolbar" aria-label="地图工具栏" className="absolute top-3 right-3 z-[1000] flex items-start gap-2">
        {/* Basemap Popover — cleanly below search bar height, never overlapping top-left search */}
        <div hidden={activePopover !== 'basemap'} className="mt-11 overflow-visible">
          <BasemapControls
            sid={sid}
            selected={activeBasemap}
            preferred={preferredBasemap}
            onSelect={(provider) => {
              onSelectBasemap(provider);
              if (activePopover === 'basemap') onClosePopover();
            }}
          />
        </div>

        <div className="flex flex-col gap-1 rounded-xl border border-border/90 bg-card/95 p-1 shadow-lg backdrop-blur">
          {/* Group 1: Draw & Import */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={isDrawing ? 'default' : 'ghost'}
                className="h-8 w-8 rounded-lg"
                onClick={() => {
                  if (isDrawing) onCancelDraw();
                  else onSelectDrawMode('polygon');
                }}
                aria-label={isDrawing ? '退出绘制模式' : '绘制图形'}
              >
                <PenTool className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              {isDrawing ? '退出绘制 (Esc)' : '绘制地块 / 图形 (P)'}
            </TooltipContent>
          </Tooltip>

          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant="ghost"
                className="h-8 w-8 rounded-lg"
                onClick={() => fileInputRef.current?.click()}
                aria-label="上传边界"
              >
                <Upload className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">上传矢量（SHP 多选 / ZIP / GeoJSON / KML / GPX）</TooltipContent>
          </Tooltip>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept={VECTOR_UPLOAD_ACCEPT}
            className="hidden"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              e.target.value = '';
              if (files.length > 0) onImportVector(files);
            }}
          />

          <div className="mx-1.5 my-0.5 h-px bg-border/70" aria-hidden="true" />

          {/* Group 2: Layers & Basemap */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={activePopover === 'layers' ? 'default' : 'ghost'}
                className="relative h-8 w-8 rounded-lg"
                onClick={() => onTogglePopover('layers')}
                aria-label="图层管理"
              >
                <Layers className="h-4 w-4" />
                {layersCount > 0 && (
                  <span className="absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-seal px-1 text-[10px] font-bold text-white shadow-xs">
                    {layersCount}
                  </span>
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              图层管理{layersCount > 0 ? ` (${layersCount})` : ''}
            </TooltipContent>
          </Tooltip>

          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={activePopover === 'basemap' ? 'default' : 'ghost'}
                className="h-8 w-8 rounded-lg"
                onClick={() => onTogglePopover('basemap')}
                aria-label="底图切换"
              >
                <MapIcon className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">切换底图（卫星 / 矢量）</TooltipContent>
          </Tooltip>

          {/* Conditional Undo / Redo buttons */}
          {!isDrawing && (canUndo || canRedo) && (
            <>
              <div className="mx-1.5 my-0.5 h-px bg-border/70" aria-hidden="true" />
              {canUndo && (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      size="icon"
                      variant="ghost"
                      className="h-8 w-8 rounded-lg"
                      onClick={onUndo}
                      aria-label="撤销上一步"
                    >
                      <Undo2 className="h-4 w-4" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent side="left">撤销上一步 (Ctrl+Z)</TooltipContent>
                </Tooltip>
              )}
              {canRedo && onRedo && (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      size="icon"
                      variant="ghost"
                      className="h-8 w-8 rounded-lg"
                      onClick={onRedo}
                      aria-label="重做下一步"
                    >
                      <Redo2 className="h-4 w-4" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent side="left">重做 (Ctrl+Shift+Z)</TooltipContent>
                </Tooltip>
              )}
            </>
          )}

          {onToggleShortcuts && (
            <>
              <div className="mx-1.5 my-0.5 h-px bg-border/70" aria-hidden="true" />
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant={shortcutsOpen ? 'default' : 'ghost'}
                    className="h-8 w-8 rounded-lg text-muted-foreground hover:text-foreground"
                    onClick={onToggleShortcuts}
                    aria-label="快捷键说明"
                  >
                    <Keyboard className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="left">快捷键说明 (?)</TooltipContent>
              </Tooltip>
            </>
          )}
        </div>
      </div>

      {/* Unified Bottom-Center Drawing Capsule */}
      {isDrawing && (
        <div
          role="region"
          aria-label="绘制编辑面板"
          className="absolute bottom-4 left-1/2 z-[1000] flex w-max max-w-[calc(100%-8.5rem)] -translate-x-1/2 flex-wrap items-center justify-center gap-1.5 rounded-xl border border-border bg-card/95 px-2.5 py-1.5 text-xs shadow-xl backdrop-blur animate-in fade-in slide-in-from-bottom-2 duration-150"
        >
          {customDrawHint ? (
            <span className="px-1 font-medium text-foreground">{customDrawHint}</span>
          ) : (
            <div className="inline-flex rounded-lg border border-border/80 bg-muted/50 p-0.5" role="group" aria-label="切换绘制模式">
              {DRAW_MODES.map(({ mode, label, ariaLabel, Icon }) => (
                <button
                  key={mode}
                  type="button"
                  aria-label={ariaLabel}
                  onClick={() => onSelectDrawMode(mode)}
                  className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs transition-colors ${
                    drawMode === mode
                      ? 'bg-primary font-medium text-primary-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <Icon className="h-3 w-3" />
                  <span>{label}</span>
                </button>
              ))}
            </div>
          )}

          {pointsCount > 0 && (
            <div className="flex items-center gap-1 text-xs tabular-nums">
              <span className="rounded bg-muted px-1.5 py-0.5 font-medium text-foreground">
                {pointsCount} 点
              </span>
              {liveAreaMu !== null && (
                <span className="rounded bg-agri/10 px-1.5 py-0.5 font-medium text-agri">
                  约 {liveAreaMu} 亩
                </span>
              )}
            </div>
          )}

          <div className="flex shrink-0 items-center gap-1">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  className="h-7 w-7 rounded-lg"
                  disabled={pointsCount === 0}
                  onClick={onUndo}
                  aria-label="撤回一点"
                >
                  <Undo2 className="h-3.5 w-3.5" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">撤回一点 (Ctrl+Z / Backspace)</TooltipContent>
            </Tooltip>

            {onRedo && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    size="icon"
                    variant="ghost"
                    className="h-7 w-7 rounded-lg"
                    onClick={onRedo}
                    aria-label="重做一点"
                  >
                    <Redo2 className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">重做一点 (Ctrl+Shift+Z)</TooltipContent>
              </Tooltip>
            )}

            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  size="icon"
                  variant={canFinish ? 'default' : 'ghost'}
                  className={`h-7 w-7 rounded-lg ${
                    canFinish
                      ? 'bg-agri text-white hover:bg-agri/90 shadow-xs'
                      : 'text-muted-foreground'
                  }`}
                  disabled={!canFinish}
                  onClick={onFinishDraw}
                  aria-label="确认完成"
                >
                  <Check className="h-3.5 w-3.5 stroke-[2.5]" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">
                {canFinish ? '完成绘制 (Enter / 右键 / 点击首点)' : '继续点击地图添加顶点'}
              </TooltipContent>
            </Tooltip>

            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  className="h-7 w-7 rounded-lg text-muted-foreground hover:text-destructive"
                  onClick={onCancelDraw}
                  aria-label="退出绘制"
                >
                  <X className="h-3.5 w-3.5" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">退出绘制 (Esc)</TooltipContent>
            </Tooltip>
          </div>
        </div>
      )}
    </TooltipProvider>
  );
}
