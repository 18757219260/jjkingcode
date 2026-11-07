import { useMemo } from 'react';
import {
  Eye,
  EyeOff,
  Layers,
  Locate,
  PenTool,
  SlidersHorizontal,
  Trash2,
  X,
} from 'lucide-react';
import { useMapStore } from '@/store/useMapStore';
import { computeGeoJsonCenterAndZoom } from '@/lib/mapCoordinates';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';

interface MapLayersPanelProps {
  sid: string;
  isOpen: boolean;
  onClose: () => void;
  onFitView?: () => void;
}

export function MapLayersPanel({ sid, isOpen, onClose }: MapLayersPanelProps) {
  const draft = useMapStore((state) => state.sessions[sid]);

  const vectorLayers = draft?.layers ?? [];
  const rasterLayers = draft?.rasterLayers ?? [];
  const drawingVisible = draft?.drawingVisible !== false;

  const handDrawnLayers = useMemo(() => vectorLayers.filter((l) => l.id.startsWith('draw_')), [vectorLayers]);
  const uploadedVectorLayers = useMemo(() => vectorLayers.filter((l) => !l.id.startsWith('draw_')), [vectorLayers]);
  const hasDraft = Boolean(draft?.view.geometry || (draft?.view.points && draft.view.points.length > 0));

  const totalCount =
    (hasDraft ? 1 : 0) +
    vectorLayers.length +
    rasterLayers.length;

  const handleZoomToVector = (layerId: string) => {
    const layer = vectorLayers.find((l) => l.id === layerId);
    if (!layer || !layer.data) return;
    const centerInfo = computeGeoJsonCenterAndZoom(layer.data);
    if (centerInfo) {
      useMapStore.getState().focus(sid, centerInfo.center[0], centerInfo.center[1], centerInfo.zoom);
    }
  };

  const handleZoomToRaster = (rasterId: string) => {
    const raster = rasterLayers.find((r) => r.id === rasterId);
    if (!raster || !raster.bounds) return;
    const b = raster.bounds;
    if (b.every(Number.isFinite) && b[0] < b[2] && b[1] < b[3]) {
      const centerLat = (b[1] + b[3]) / 2;
      const centerLng = (b[0] + b[2]) / 2;
      const latSpan = Math.abs(b[3] - b[1]);
      const lngSpan = Math.abs(b[2] - b[0]);
      const maxSpan = Math.max(latSpan, lngSpan);
      let zoom = 14;
      if (maxSpan > 10) zoom = 5;
      else if (maxSpan > 5) zoom = 7;
      else if (maxSpan > 1) zoom = 9;
      else if (maxSpan > 0.2) zoom = 12;
      else if (maxSpan > 0.05) zoom = 14;
      else if (maxSpan > 0.01) zoom = 16;
      else zoom = 17;
      useMapStore.getState().focus(sid, centerLat, centerLng, zoom);
    }
  };

  if (!isOpen) return null;

  return (
    <TooltipProvider delayDuration={200}>
      <div
        className="absolute top-14 right-14 z-[1000] w-80 max-h-[calc(100vh-160px)] flex flex-col rounded-xl border bg-background/95 backdrop-blur shadow-xl text-foreground text-xs overflow-hidden animate-in fade-in zoom-in-95 duration-150"
        aria-label="GEE图层管理器"
      >
        {/* Panel Header */}
        <div className="flex items-center justify-between px-3.5 py-2.5 border-b bg-muted/40 shrink-0">
          <div className="flex items-center gap-1.5 font-semibold text-sm">
            <Layers className="h-4 w-4 text-primary" />
            <span>图层列表 (Layers)</span>
            <span className="ml-1 inline-flex items-center rounded-full bg-primary/10 px-1.5 py-0.5 text-[10px] font-bold text-primary">
              {totalCount}
            </span>
          </div>
          <Button
            size="icon"
            variant="ghost"
            className="h-6 w-6 rounded-md hover:bg-muted text-muted-foreground"
            onClick={onClose}
            aria-label="关闭图层管理"
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        </div>

        {/* Layer Categories List */}
        <div className="overflow-y-auto min-h-0 flex-1 divide-y divide-border/60">
          {/* Section 1: 自己画的矢量 */}
          <div className="p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-muted-foreground text-[11px] uppercase tracking-wider flex items-center gap-1">
                <PenTool className="h-3 w-3 text-orange-500" /> 自己画的矢量 ({handDrawnLayers.length + (hasDraft ? 1 : 0)})
              </span>
              <span className="text-[11px] text-muted-foreground">
                {hasDraft ? (draft?.view.geometry ? '草稿已闭合' : `${draft?.view.points?.length}个草稿点`) : handDrawnLayers.length > 0 ? `${handDrawnLayers.length}个绘制图层` : '空'}
              </span>
            </div>

            {/* Active Drawing Draft */}
            {hasDraft && (
              <div className="flex items-center justify-between rounded-lg border border-orange-500/30 bg-orange-500/5 p-2 shadow-2xs">
                <div className="flex items-center gap-2 min-w-0 pr-1">
                  <Button
                    size="icon"
                    variant="ghost"
                    className={`h-6 w-6 rounded-md shrink-0 ${drawingVisible ? 'text-orange-500' : 'text-muted-foreground'}`}
                    onClick={() => useMapStore.getState().setDrawingVisible(sid, !drawingVisible)}
                    aria-label={drawingVisible ? '隐藏手绘草稿' : '显示手绘草稿'}
                  >
                    {drawingVisible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
                  </Button>
                  <div className="truncate">
                    <div className="font-medium truncate text-orange-600 dark:text-orange-400">正在绘制草稿 (Draft)</div>
                    <div className="text-[10px] text-muted-foreground">
                      模式: {draft?.view.mode === 'polygon' ? '多边形' : draft?.view.mode === 'path' ? '折线' : draft?.view.mode === 'point' ? '标记点' : '浏览'} · {draft?.view.geometry ? '已闭合' : `${draft?.view.points?.length ?? 0}点`}
                    </div>
                  </div>
                </div>
                <Button
                  size="icon"
                  variant="ghost"
                  className="h-6 w-6 text-muted-foreground hover:text-destructive rounded-md"
                  onClick={() => {
                    useMapStore.getState().updateView(sid, { points: [], geometry: null });
                  }}
                  aria-label="清空当前手绘草稿"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </div>
            )}

            {/* Finished Hand-Drawn Layers */}
            {handDrawnLayers.map((layer) => (
              <div
                key={layer.id}
                className="flex items-center justify-between rounded-lg border bg-card/60 p-2 shadow-2xs hover:bg-card/90 transition-colors"
              >
                <div className="flex items-center gap-2 min-w-0 pr-1">
                  <Button
                    size="icon"
                    variant="ghost"
                    className={`h-6 w-6 rounded-md shrink-0 ${layer.visible ? 'text-primary' : 'text-muted-foreground'}`}
                    onClick={() => useMapStore.getState().setLayerVisible(sid, layer.id, !layer.visible)}
                    aria-label={layer.visible ? `隐藏图层 ${layer.label}` : `显示图层 ${layer.label}`}
                  >
                    {layer.visible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
                  </Button>
                  <div className="truncate">
                    <div className="font-medium truncate" title={layer.label}>
                      {layer.label}
                    </div>
                    <div className="text-[10px] text-muted-foreground">
                      {layer.data.features.length} 个要素
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        size="icon"
                        variant="ghost"
                        className="h-6 w-6 text-muted-foreground hover:text-primary rounded-md"
                        onClick={() => handleZoomToVector(layer.id)}
                        aria-label={`定位到图层 ${layer.label}`}
                      >
                        <Locate className="h-3.5 w-3.5" />
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent side="top">定位到该图层</TooltipContent>
                  </Tooltip>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        size="icon"
                        variant="ghost"
                        className="h-6 w-6 text-muted-foreground hover:text-destructive rounded-md"
                        onClick={() => useMapStore.getState().removeLayer(sid, layer.id)}
                        aria-label={`移除图层 ${layer.label}`}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent side="top">移除图层</TooltipContent>
                  </Tooltip>
                </div>
              </div>
            ))}

            {!hasDraft && handDrawnLayers.length === 0 && (
              <div className="rounded-lg border border-dashed py-2 px-2 text-center text-muted-foreground text-[11px]">
                暂无手绘要素，点击右侧绘图工具开始
              </div>
            )}
          </div>

          {/* Section 2: 上传的矢量 */}
          <div className="p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-muted-foreground text-[11px] uppercase tracking-wider">
                上传的矢量 ({uploadedVectorLayers.length})
              </span>
            </div>

            {uploadedVectorLayers.length === 0 ? (
              <div className="rounded-lg border border-dashed py-3 px-2 text-center text-muted-foreground text-[11px]">
                暂无上传的矢量，可通过右侧工具栏上传
              </div>
            ) : (
              <div className="space-y-1.5">
                {uploadedVectorLayers.map((layer) => (
                  <div
                    key={layer.id}
                    className="flex items-center justify-between rounded-lg border bg-card/60 p-2 shadow-2xs hover:bg-card/90 transition-colors"
                  >
                    <div className="flex items-center gap-2 min-w-0 pr-1">
                      <Button
                        size="icon"
                        variant="ghost"
                        className={`h-6 w-6 rounded-md shrink-0 ${layer.visible ? 'text-primary' : 'text-muted-foreground'}`}
                        onClick={() => useMapStore.getState().setLayerVisible(sid, layer.id, !layer.visible)}
                        aria-label={layer.visible ? `隐藏图层 ${layer.label}` : `显示图层 ${layer.label}`}
                      >
                        {layer.visible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
                      </Button>
                      <div className="truncate">
                        <div className="font-medium truncate" title={layer.label}>
                          {layer.label}
                        </div>
                        <div className="text-[10px] text-muted-foreground">
                          {layer.data.features.length} 个要素
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            size="icon"
                            variant="ghost"
                            className="h-6 w-6 text-muted-foreground hover:text-primary rounded-md"
                            onClick={() => handleZoomToVector(layer.id)}
                            aria-label={`定位到图层 ${layer.label}`}
                          >
                            <Locate className="h-3.5 w-3.5" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent side="top">定位到该图层</TooltipContent>
                      </Tooltip>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            size="icon"
                            variant="ghost"
                            className="h-6 w-6 text-muted-foreground hover:text-destructive rounded-md"
                            onClick={() => useMapStore.getState().removeLayer(sid, layer.id)}
                            aria-label={`移除图层 ${layer.label}`}
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent side="top">移除图层</TooltipContent>
                      </Tooltip>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Section 3: 上传的栅格 (遥感影像) */}
          <div className="p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-muted-foreground text-[11px] uppercase tracking-wider">
                上传的栅格 ({rasterLayers.length})
              </span>
            </div>

            {rasterLayers.length === 0 ? (
              <div className="rounded-lg border border-dashed py-3 px-2 text-center text-muted-foreground text-[11px]">
                暂无遥感影像，可在工件中点击【在地图中打开】
              </div>
            ) : (
              <div className="space-y-2">
                {rasterLayers.map((raster) => (
                  <div
                    key={raster.id}
                    className="rounded-lg border bg-card/60 p-2 shadow-2xs space-y-1.5 hover:bg-card/90 transition-colors"
                  >
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2 min-w-0 pr-1">
                        <Button
                          size="icon"
                          variant="ghost"
                          className={`h-6 w-6 rounded-md shrink-0 ${raster.visible ? 'text-primary' : 'text-muted-foreground'}`}
                          onClick={() => useMapStore.getState().setRasterVisible(sid, raster.id, !raster.visible)}
                          aria-label={raster.visible ? `隐藏栅格 ${raster.label}` : `显示栅格 ${raster.label}`}
                        >
                          {raster.visible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
                        </Button>
                        <div className="truncate">
                          <div className="font-medium truncate" title={raster.label}>
                            {raster.label}
                          </div>
                          <div className="text-[10px] text-muted-foreground">
                            {raster.mode === 'rgb' ? 'GeoTIFF · 真彩色RGB渲染' : 'GeoTIFF · 瓦片渲染'}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        {raster.bounds && (
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <Button
                                size="icon"
                                variant="ghost"
                                className="h-6 w-6 text-muted-foreground hover:text-primary rounded-md"
                                onClick={() => handleZoomToRaster(raster.id)}
                                aria-label={`定位到栅格 ${raster.label}`}
                              >
                                <Locate className="h-3.5 w-3.5" />
                              </Button>
                            </TooltipTrigger>
                            <TooltipContent side="top">定位到该栅格范围</TooltipContent>
                          </Tooltip>
                        )}
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <Button
                              size="icon"
                              variant="ghost"
                              className="h-6 w-6 text-muted-foreground hover:text-destructive rounded-md"
                              onClick={() => useMapStore.getState().removeRasterLayer(sid, raster.id)}
                              aria-label={`移除栅格 ${raster.label}`}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </TooltipTrigger>
                          <TooltipContent side="top">移除栅格</TooltipContent>
                        </Tooltip>
                      </div>
                    </div>

                    {/* Opacity slider for raster */}
                    <div className="flex items-center gap-2 pt-1 px-1 border-t border-border/40">
                      <SlidersHorizontal className="h-3 w-3 text-muted-foreground shrink-0" />
                      <span className="text-[10px] text-muted-foreground w-10 shrink-0">透明度</span>
                      <input
                        type="range"
                        min="0"
                        max="100"
                        value={Math.round((raster.opacity ?? 1) * 100)}
                        onChange={(e) =>
                          useMapStore.getState().setRasterOpacity(sid, raster.id, Number(e.target.value) / 100)
                        }
                        className="h-1.5 flex-1 cursor-pointer accent-primary"
                        aria-label={`${raster.label} 不透明度滑块`}
                      />
                      <span className="text-[10px] font-mono text-muted-foreground w-7 text-right">
                        {Math.round((raster.opacity ?? 1) * 100)}%
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </TooltipProvider>
  );
}
