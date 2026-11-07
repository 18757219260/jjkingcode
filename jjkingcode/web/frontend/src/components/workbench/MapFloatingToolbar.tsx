import { useRef, useState } from 'react';
import {
  Check,
  CircleDot,
  Hexagon,
  Layers,
  LocateFixed,
  Map as MapIcon,
  Scan,
  Search,
  Send,
  Spline,
  Trash2,
  Undo2,
  Upload,
  X,
} from 'lucide-react';
import type { GisProviderInfo } from '@/generated/protocol';
import type { MapMode } from '@/lib/mapDrawing';
import type { MapLocation } from '@/types/map';
import { BasemapControls } from './BasemapControls';
import { MapLocationControls } from './MapLocationControls';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';

interface MapFloatingToolbarProps {
  sid: string;
  drawMode: MapMode;
  onSelectDrawMode: (mode: MapMode) => void;
  pointsCount: number;
  onFinishDraw: () => void;
  onCancelDraw: () => void;
  onFitView: () => void;
  hasSelection: boolean;
  onClear: () => void;
  onSendToChat: () => void;
  onLocate: (location: MapLocation) => void;
  searchOpen?: boolean;
  onToggleSearch?: () => void;
  location?: MapLocation | null;
  activeBasemap: GisProviderInfo | null;
  onSelectBasemap: (provider: GisProviderInfo | null) => void;
  onImportVector: (files: File[]) => void;
  deleteMode?: boolean;
  onToggleDeleteMode?: () => void;
  onUndo?: () => void;
  canUndo?: boolean;
  selectedCount?: number;
  layersOpen?: boolean;
  onToggleLayers?: () => void;
  layersCount?: number;
}

export function MapFloatingToolbar({
  sid,
  drawMode,
  onSelectDrawMode,
  pointsCount,
  onFinishDraw,
  onCancelDraw,
  onFitView,
  hasSelection,
  onClear,
  onSendToChat,
  onLocate,
  searchOpen = false,
  onToggleSearch,
  location,
  activeBasemap,
  onSelectBasemap,
  onImportVector,
  deleteMode = false,
  onToggleDeleteMode,
  onUndo,
  canUndo = false,
  selectedCount = 0,
  layersOpen = false,
  onToggleLayers,
  layersCount = 0,
}: MapFloatingToolbarProps) {
  const [activePanel, setActivePanel] = useState<'basemap' | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const isDrawing = drawMode !== 'pan';
  const canFinish =
    (drawMode === 'polygon' && pointsCount >= 3) ||
    (drawMode === 'path' && pointsCount >= 2) ||
    (drawMode === 'point' && pointsCount >= 1);

  return (
    <TooltipProvider delayDuration={150}>
      <div role="toolbar" aria-label="地图浮动工具栏" className="absolute right-3 top-3 z-[1000] flex items-start gap-2">
        {/* Popover Panes */}

        {/* Basemap Selection Popover */}
        <div hidden={activePanel !== 'basemap'} className="overflow-visible">
          <BasemapControls sid={sid} selected={activeBasemap} onSelect={(provider) => { onSelectBasemap(provider); setActivePanel(null); }} />
        </div>

        {/* Vertical Floating Toolbar */}
        <div className="flex flex-col gap-1 rounded-lg border bg-background/95 p-1 shadow-lg backdrop-blur">
          {/* 1. Address Search */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={searchOpen ? 'default' : 'ghost'}
                className="h-8 w-8"
                onClick={() => onToggleSearch?.()}
                aria-label="地址搜索"
              >
                <Search className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">搜索地址</TooltipContent>
          </Tooltip>

          {/* 2. Polygon Draw */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={drawMode === 'polygon' ? 'default' : 'ghost'}
                className="h-8 w-8"
                onClick={() => {
                  if (drawMode === 'polygon') onCancelDraw();
                  else onSelectDrawMode('polygon');
                }}
                aria-label="多边形绘制"
              >
                <Hexagon className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              {drawMode === 'polygon' ? '退出多边形绘制' : '多边形选区绘制'}
            </TooltipContent>
          </Tooltip>

          {/* 3. Polyline Draw */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={drawMode === 'path' ? 'default' : 'ghost'}
                className="h-8 w-8"
                onClick={() => {
                  if (drawMode === 'path') onCancelDraw();
                  else onSelectDrawMode('path');
                }}
                aria-label="折线绘制"
              >
                <Spline className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              {drawMode === 'path' ? '退出折线绘制' : '折线 / 路径绘制'}
            </TooltipContent>
          </Tooltip>

          {/* 4. Point Marker */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={drawMode === 'point' ? 'default' : 'ghost'}
                className="h-8 w-8"
                onClick={() => {
                  if (drawMode === 'point') onCancelDraw();
                  else onSelectDrawMode('point');
                }}
                aria-label="标记点绘制"
              >
                <CircleDot className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              {drawMode === 'point' ? '退出标记点' : '标记点'}
            </TooltipContent>
          </Tooltip>

          {/* 5. Upload Boundary */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant="ghost"
                className="h-8 w-8"
                onClick={() => fileInputRef.current?.click()}
                aria-label="上传边界"
              >
                <Upload className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">上传边界矢量文件</TooltipContent>
          </Tooltip>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept=".geojson,.json,.zip"
            className="hidden"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              e.target.value = '';
              if (files.length > 0) onImportVector(files);
            }}
          />



          {/* 6. Complete Draw Checkmark (✓) - Only when canFinish */}
          {canFinish && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  size="icon"
                  variant="ghost"
                  className="h-8 w-8 text-emerald-600 hover:text-emerald-700 hover:bg-emerald-50 dark:hover:bg-emerald-950/30"
                  onClick={onFinishDraw}
                  aria-label="完成绘制"
                >
                  <Check className="h-4 w-4 stroke-[2.5]" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="left">完成绘制 (√)</TooltipContent>
            </Tooltip>
          )}

          {/* 7. Cancel Draw Cross (✕) - When in drawing mode */}
          {isDrawing && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  size="icon"
                  variant="ghost"
                  className="h-8 w-8 text-muted-foreground hover:text-destructive"
                  onClick={onCancelDraw}
                  aria-label="取消绘制"
                >
                  <X className="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="left">取消绘制 (×)</TooltipContent>
            </Tooltip>
          )}

          {/* 8. Undo / 恢复 */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant="ghost"
                className="h-8 w-8"
                disabled={(!isDrawing && !canUndo) || (isDrawing && pointsCount === 0)}
                onClick={onUndo}
                aria-label="撤销或恢复"
              >
                <Undo2 className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              {isDrawing ? '撤销绘制点 (Undo)' : '恢复最近删除的矢量'}
            </TooltipContent>
          </Tooltip>

          {/* 9. Selective Delete Mode */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={deleteMode ? 'destructive' : 'ghost'}
                className={`h-8 w-8 ${
                  deleteMode
                    ? 'bg-destructive text-destructive-foreground hover:bg-destructive/90 shadow-sm ring-2 ring-destructive/40'
                    : 'text-muted-foreground hover:text-destructive'
                }`}
                onClick={onToggleDeleteMode}
                aria-label={deleteMode ? '退出选择删除模式' : '选择删除矢量'}
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              {deleteMode ? '退出删除模式 (点击矢量要素删除)' : '选择删除矢量（点击要素单独删除）'}
            </TooltipContent>
          </Tooltip>

          {/* 10. Fit View (适合视图) */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant="ghost"
                className="h-8 w-8"
                onClick={onFitView}
                aria-label="适合视图"
              >
                <Scan className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">适合视图（自适应居中）</TooltipContent>
          </Tooltip>


          {/* 8. Send to Chat */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant="ghost"
                className="relative h-8 w-8 text-primary hover:bg-primary/10"
                onClick={onSendToChat}
                disabled={!hasSelection}
                aria-label="从地图发送到对话"
              >
                <Send className="h-4 w-4" />
                {selectedCount > 1 && (
                  <span className="absolute -top-1 -right-1 flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-primary px-1 text-[9px] font-bold text-primary-foreground shadow-xs">
                    {selectedCount}
                  </span>
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              从地图发送到对话{selectedCount > 1 ? ` (${selectedCount}个要素集合)` : selectedCount === 1 ? ' (1个要素)' : ''}
            </TooltipContent>
          </Tooltip>

          {/* 9. GEE Layer Stack Manager */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={layersOpen ? 'default' : 'ghost'}
                className={`relative h-8 w-8 transition-colors ${
                  layersOpen
                    ? 'border-2 border-[#2563eb] text-[#2563eb] bg-white hover:bg-white dark:bg-zinc-900 dark:hover:bg-zinc-900 shadow-sm'
                    : ''
                }`}
                onClick={() => {
                  setActivePanel(null);
                  onToggleLayers?.();
                }}
                aria-label="图层管理"
              >
                <Layers className="h-4 w-4" />
                {layersCount > 0 && (
                  <span className="absolute -top-1 -right-1 flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-primary px-1 text-[9px] font-bold text-primary-foreground shadow-xs">
                    {layersCount}
                  </span>
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">
              图层管理 (自绘/矢量/栅格){layersCount > 0 ? ` (${layersCount})` : ''}
            </TooltipContent>
          </Tooltip>

          {/* 10. Basemap Switcher */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant={activePanel === 'basemap' ? 'default' : 'ghost'}
                className={`h-8 w-8 transition-colors ${
                  activePanel === 'basemap'
                    ? 'border-2 border-[#2563eb] text-[#2563eb] bg-white hover:bg-white dark:bg-zinc-900 dark:hover:bg-zinc-900 shadow-sm'
                    : ''
                }`}
                onClick={() => setActivePanel(activePanel === 'basemap' ? null : 'basemap')}
                aria-label="底图切换"
              >
                <MapIcon className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="left">底图切换 (高德/卫星/天地图)</TooltipContent>
          </Tooltip>
        </div>
      </div>
    </TooltipProvider>
  );
}
