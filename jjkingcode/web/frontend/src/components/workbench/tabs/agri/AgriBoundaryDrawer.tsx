import { useState } from 'react';
import { ChevronDown, ChevronUp, Link2, Locate, MapPin, Pencil, Unlink } from 'lucide-react';
import type { MapLayer } from '@/types/map';
import { computeFeatureCollectionAreaMu } from '@/lib/mapCoordinates';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { PlotItem } from './agriTypes';
import { briefLayerCoord, geometryKindLabel } from './agriHelpers';

interface AgriBoundaryDrawerProps {
  plot: PlotItem;
  saving: boolean;
  bindableMapLayers: MapLayer[];
  isBinding: boolean;
  selectedBindLayerIds: string[];
  bindApplyArea: boolean;
  editingGeomId: string | null;
  geomNameDraft: string;
  onToggleBinding: () => void;
  onCloseBinding: () => void;
  onToggleSelectBindLayer: (layerId: string, checked: boolean) => void;
  onSetBindApplyArea: (checked: boolean) => void;
  onBindSelectedLayers: () => void;
  onGoDrawBoundary: () => void;
  onLocateBoundary: (geometryId?: string) => void;
  onInspectMapLayer: (layerId: string) => void;
  onStartEditGeom: (geomId: string, name: string) => void;
  onChangeGeomNameDraft: (name: string) => void;
  onSaveGeomName: (geomId: string) => void;
  onCancelEditGeom: () => void;
  onUnbindGeometry: (geometryId?: string) => void;
}

export function AgriBoundaryDrawer({
  plot,
  saving,
  bindableMapLayers,
  isBinding,
  selectedBindLayerIds,
  bindApplyArea,
  editingGeomId,
  geomNameDraft,
  onToggleBinding,
  onCloseBinding,
  onToggleSelectBindLayer,
  onSetBindApplyArea,
  onBindSelectedLayers,
  onGoDrawBoundary,
  onLocateBoundary,
  onInspectMapLayer,
  onStartEditGeom,
  onChangeGeomNameDraft,
  onSaveGeomName,
  onCancelEditGeom,
  onUnbindGeometry,
}: AgriBoundaryDrawerProps) {
  const plotGeoms = plot.geometries ?? [];
  const geomCount = plot.geometry_count ?? (plotGeoms.length || (plot.has_geometry ? 1 : 0));
  const totalMu = plot.total_computed_area_mu ?? plot.computed_area_mu;
  const [expanded, setExpanded] = useState(geomCount > 0 && geomCount <= 4);

  const showList = expanded || isBinding || editingGeomId !== null;

  return (
    <div className="space-y-2 border-t border-border/60 pt-2.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <MapPin className={`size-3.5 shrink-0 ${geomCount > 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-muted-foreground'}`} />
          {geomCount > 0 ? (
            <button
              type="button"
              onClick={() => setExpanded((prev) => !prev)}
              className="inline-flex items-center gap-1 font-medium text-foreground hover:text-emerald-700 dark:hover:text-emerald-400"
            >
              <span>
                已关联 {geomCount} 块边界{totalMu ? ` · 图测 ${totalMu} 亩` : ''}
              </span>
              {showList ? <ChevronUp className="size-3.5 text-muted-foreground" /> : <ChevronDown className="size-3.5 text-muted-foreground" />}
            </button>
          ) : (
            <span className="text-muted-foreground">尚未关联地图边界</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1">
          <Button
            type="button"
            size="sm"
            variant={isBinding ? 'secondary' : 'ghost'}
            className="h-6 px-2 text-xs text-muted-foreground hover:text-foreground"
            disabled={saving}
            aria-label={`关联边界 ${plot.name}`}
            onClick={() => {
              if (!isBinding) setExpanded(true);
              onToggleBinding();
            }}
          >
            <Link2 className="mr-1 size-3" />
            关联已有图层
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-6 px-2 text-xs"
            disabled={saving}
            onClick={onGoDrawBoundary}
          >
            去地图绘制
          </Button>
        </div>
      </div>

      {showList && plotGeoms.length > 0 && (
        <div className="space-y-1 border-l-2 border-emerald-600/30 pl-2.5">
          {plotGeoms.map((g) => (
            <div
              key={g.id}
              className="flex flex-wrap items-center justify-between gap-1.5 rounded-md bg-background/80 px-2.5 py-1.5 transition-colors hover:bg-background"
            >
              {editingGeomId === g.id ? (
                <div className="flex flex-1 flex-wrap items-center gap-1.5">
                  <Input
                    aria-label={`编辑地块边界名称 ${g.name}`}
                    className="h-6 w-36 text-xs"
                    value={geomNameDraft}
                    onChange={(e) => onChangeGeomNameDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        onSaveGeomName(g.id);
                      } else if (e.key === 'Escape') {
                        onCancelEditGeom();
                      }
                    }}
                  />
                  <Button
                    type="button"
                    size="sm"
                    className="h-6 px-2 text-[11px]"
                    disabled={saving}
                    onClick={() => onSaveGeomName(g.id)}
                  >
                    保存
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-[11px]"
                    disabled={saving}
                    onClick={onCancelEditGeom}
                  >
                    取消
                  </Button>
                </div>
              ) : (
                <>
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="truncate font-medium text-foreground">{g.name}</span>
                    <span className="text-[11px] tabular-nums text-muted-foreground">
                      {g.computed_area_mu != null ? `约 ${g.computed_area_mu} 亩` : '点 / 线要素'}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-0.5">
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                      disabled={saving}
                      aria-label={`定位边界 ${g.name}`}
                      onClick={() => onLocateBoundary(g.id)}
                    >
                      <Locate className="mr-0.5 size-3" />
                      定位
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                      disabled={saving}
                      aria-label={`改名边界 ${g.name}`}
                      onClick={() => onStartEditGeom(g.id, g.name)}
                    >
                      <Pencil className="mr-0.5 size-3" />
                      改名
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-destructive"
                      disabled={saving}
                      aria-label={`取消关联边界 ${g.name}`}
                      onClick={() => onUnbindGeometry(g.id)}
                    >
                      <Unlink className="mr-0.5 size-3" />
                      取消关联
                    </Button>
                  </div>
                </>
              )}
            </div>
          ))}
        </div>
      )}

      {showList && plotGeoms.length === 0 && plot.has_geometry && (
        <div className="flex items-center justify-between gap-2 rounded-md border-l-2 border-emerald-600/30 bg-background/80 px-2.5 py-1.5">
          <span>已关联边界</span>
          <div className="flex items-center gap-1">
            <Button type="button" size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => onLocateBoundary()}>
              <Locate className="mr-1 size-3" />
              地图定位
            </Button>
            <Button type="button" size="sm" variant="ghost" className="h-6 px-2 text-[11px] text-muted-foreground hover:text-destructive" onClick={() => onUnbindGeometry()}>
              <Unlink className="mr-1 size-3" />
              取消关联
            </Button>
          </div>
        </div>
      )}

      {isBinding && (
        <div className="space-y-2 rounded-lg border border-dashed border-border bg-muted/30 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium text-foreground">
              选择地图图层，关联到「{plot.name}」（可多选）
            </span>
            <Button type="button" size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={onCloseBinding}>
              收起
            </Button>
          </div>
          {bindableMapLayers.length > 0 ? (
            <div className="space-y-1.5">
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted-foreground">
                <input
                  type="checkbox"
                  checked={bindApplyArea}
                  onChange={(e) => onSetBindApplyArea(e.target.checked)}
                />
                <span>
                  用图测总面积更新地块面积{plot.area_mu !== null ? `（当前 ${plot.area_mu} 亩）` : ''}
                </span>
              </label>
              {bindableMapLayers.map((layer) => {
                const firstGeom = layer.data.features[0]?.geometry;
                const estMu = computeFeatureCollectionAreaMu(layer.data.features);
                const coordText = briefLayerCoord(firstGeom);
                const checked = selectedBindLayerIds.includes(layer.id);
                return (
                  <div
                    key={layer.id}
                    className="flex items-center justify-between gap-2 rounded-md border border-border/70 bg-background px-2 py-1.5"
                  >
                    <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                      <input
                        type="checkbox"
                        aria-label={`选择候选边界 ${layer.label}`}
                        checked={checked}
                        onChange={(e) => onToggleSelectBindLayer(layer.id, e.target.checked)}
                      />
                      <span className="truncate font-medium">{layer.label}</span>
                      <span className="shrink-0 text-[11px] text-muted-foreground">
                        {geometryKindLabel(firstGeom?.type)}
                        {estMu !== null ? (layer.data.features.length > 1 ? ` · 共 ${estMu} 亩 · ${layer.data.features.length} 要素` : ` · ${estMu} 亩`) : ''}
                        {coordText ? ` (${coordText})` : ''}
                      </span>
                    </label>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 shrink-0 px-2 text-[11px]"
                      aria-label={`在地图查看 ${layer.label}`}
                      onClick={() => onInspectMapLayer(layer.id)}
                    >
                      地图查看
                    </Button>
                  </div>
                );
              })}
              <div className="flex justify-end gap-1.5 pt-1">
                <Button
                  type="button"
                  size="sm"
                  className="h-7 px-3 text-xs"
                  disabled={saving || selectedBindLayerIds.length === 0}
                  onClick={onBindSelectedLayers}
                >
                  关联所选（{selectedBindLayerIds.length} 块）
                </Button>
              </div>
            </div>
          ) : (
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              地图上暂无未关联的图层，可点击右上角「去地图绘制」添加。
            </p>
          )}
        </div>
      )}
    </div>
  );
}
