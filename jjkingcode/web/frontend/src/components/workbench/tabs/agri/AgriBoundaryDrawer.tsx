import { useState } from 'react';
import { ChevronDown, ChevronUp, Link2, Locate, MapPin, Pencil, Trash2 } from 'lucide-react';
import type { MapLayer } from '@/types/map';
import { computeFeatureCollectionAreaMu } from '@/lib/mapCoordinates';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { ParcelItem, PlotItem } from './agriTypes';
import { briefLayerCoord, formatAreaMu, geometryKindLabel } from './agriHelpers';

interface AgriBoundaryDrawerProps {
  plot: PlotItem;
  parcels?: ParcelItem[];
  hasActiveSeason?: boolean;
  activeSeasonLabel?: string;
  seasonLocked?: boolean;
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
  onLocateBoundary: (parcelUid?: string) => void;
  onInspectMapLayer: (layerId: string) => void;
  onStartEditGeom: (parcelUid: string, name: string) => void;
  onChangeGeomNameDraft: (name: string) => void;
  onSaveGeomName: (parcelUid: string) => void;
  onCancelEditGeom: () => void;
  onUnbindGeometry: (parcelUid?: string) => void;
  onSwitchParcelRole?: (parcelUids: string[], nextRole: 'candidate' | 'confirmed' | 'excluded') => void;
}

export function AgriBoundaryDrawer({
  plot,
  parcels = [],
  hasActiveSeason = false,
  activeSeasonLabel,
  seasonLocked = false,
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
  onSwitchParcelRole,
}: AgriBoundaryDrawerProps) {
  const usableParcels = parcels.filter((p) => p.qa_flag !== 'sliver_quarantined');
  const sliverParcels = parcels.filter((p) => p.qa_flag === 'sliver_quarantined');
  const sliverCount = plot.sliver_quarantined_count ?? sliverParcels.length;
  const rawTotalCount = plot.parcel_count ?? plot.geometry_count ?? (parcels.length || (plot.has_geometry ? 1 : 0));
  const geomCount = parcels.length > 0 ? usableParcels.length : Math.max(0, rawTotalCount - sliverCount);
  const totalMu = plot.total_computed_area_mu ?? plot.computed_area_mu;
  const formattedTotalMu = formatAreaMu(totalMu);
  const [expanded, setExpanded] = useState(geomCount > 0 && geomCount <= 6);
  const [showSlivers, setShowSlivers] = useState(false);

  const showList = expanded || isBinding || editingGeomId !== null;
  const eligibleUids = usableParcels.map((p) => p.parcel_uid);
  const confirmedCount = usableParcels.filter((p) => p.membership_role === 'confirmed').length;
  const allConfirmed = eligibleUids.length > 0 && confirmedCount === eligibleUids.length;
  const canToggleSeasonPlanting = Boolean(hasActiveSeason && onSwitchParcelRole && !seasonLocked);

  const selectedBindFeatureCount = bindableMapLayers
    .filter((l) => selectedBindLayerIds.includes(l.id))
    .reduce((sum, l) => sum + l.data.features.length, 0);

  return (
    <div className="space-y-2.5 border-t border-border/70 pt-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-start gap-1.5">
          <MapPin className={`mt-0.5 size-3.5 shrink-0 ${geomCount > 0 ? 'text-agri' : 'text-muted-foreground'}`} />
          {geomCount > 0 || sliverCount > 0 ? (
            <button
              type="button"
              onClick={() => setExpanded((prev) => !prev)}
              className="inline-flex items-start gap-1 text-left font-medium leading-snug text-foreground transition-colors hover:text-agri"
              title={totalMu != null ? `精确测地总面积 ${totalMu} 亩` : undefined}
            >
              <span className="tabular-nums">
                共 {geomCount} 块田{formattedTotalMu ? ` · ${formattedTotalMu} 亩` : ''}
                {hasActiveSeason && confirmedCount > 0 ? ` · 本季已选 ${confirmedCount} 块` : ''}
              </span>
              {showList ? (
                <ChevronUp className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
              ) : (
                <ChevronDown className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
              )}
            </button>
          ) : (
            <span className="text-muted-foreground">暂未关联边界</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            type="button"
            size="sm"
            variant={isBinding ? 'secondary' : 'ghost'}
            className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
            disabled={saving || seasonLocked}
            aria-label={`关联边界 ${plot.name}`}
            onClick={() => {
              if (!isBinding) setExpanded(true);
              onToggleBinding();
            }}
          >
            <Link2 className="mr-1 size-3.5" />
            关联地块
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-7 px-2.5 text-xs shadow-none"
            disabled={saving || seasonLocked}
            onClick={onGoDrawBoundary}
          >
            去地图绘制
          </Button>
        </div>
      </div>

      {showList && parcels.length > 0 && (
        <div className="space-y-2 border-l-2 border-agri/35 pl-3">
          {canToggleSeasonPlanting && eligibleUids.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="tabular-nums text-muted-foreground">
                {activeSeasonLabel ? `「${activeSeasonLabel}」种植田块：` : '本季种植田块：'}
                已选 <strong className="text-foreground">{confirmedCount}</strong> / {usableParcels.length} 块
              </span>
              {eligibleUids.length > 1 && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 px-2.5 text-xs text-agri shadow-none hover:bg-agri/10 hover:text-agri"
                  disabled={saving}
                  onClick={() => onSwitchParcelRole!(eligibleUids, allConfirmed ? 'candidate' : 'confirmed')}
                >
                  {allConfirmed ? '取消全选' : '本季全部勾选'}
                </Button>
              )}
            </div>
          )}

          {usableParcels.length > 0 && (
            <div className="max-h-64 divide-y divide-border/55 overflow-y-auto border-y border-border/65 bg-card">
              {usableParcels.map((p) => {
                const isPlanted = p.membership_role === 'confirmed';
                const isApprox = p.coord_source_grade?.startsWith('gcj02_');
                return (
                  <div
                    key={p.parcel_uid}
                    className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-2 transition-colors hover:bg-muted/35"
                  >
                    {editingGeomId === p.parcel_uid ? (
                      <div className="flex flex-1 flex-wrap items-center gap-1.5">
                        <Input
                          aria-label={`编辑地块边界名称 ${p.name}`}
                          className="h-7 w-40 text-xs"
                          value={geomNameDraft}
                          onChange={(e) => onChangeGeomNameDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault();
                              onSaveGeomName(p.parcel_uid);
                            } else if (e.key === 'Escape') {
                              onCancelEditGeom();
                            }
                          }}
                        />
                        <Button
                          type="button"
                          size="sm"
                          className="ink-primary-btn h-7 px-2.5 text-xs"
                          disabled={saving}
                          onClick={() => onSaveGeomName(p.parcel_uid)}
                        >
                          保存
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-7 px-2 text-xs"
                          disabled={saving}
                          onClick={onCancelEditGeom}
                        >
                          取消
                        </Button>
                      </div>
                    ) : (
                      <>
                        <div className="flex min-w-0 flex-wrap items-center gap-2">
                          {canToggleSeasonPlanting && (
                            <label className="inline-flex cursor-pointer items-center gap-1.5">
                              <input
                                type="checkbox"
                                className="size-3.5 cursor-pointer accent-agri"
                                aria-label={`本季种植 ${p.name}`}
                                checked={isPlanted}
                                disabled={saving}
                                onChange={(e) =>
                                  onSwitchParcelRole!([p.parcel_uid], e.target.checked ? 'confirmed' : 'candidate')
                                }
                              />
                            </label>
                          )}
                          <span className="truncate font-medium text-foreground">{p.name}</span>
                          <span className="tabular-nums text-muted-foreground" title={`${p.geom_area_mu} 亩`}>
                            {formatAreaMu(p.geom_area_mu)} 亩
                          </span>
                          {hasActiveSeason && isPlanted && (
                            <span className="text-xs font-medium text-agri">本季种植</span>
                          )}
                          {isApprox && (
                            <span className="text-xs text-muted-foreground/80">高德微调</span>
                          )}
                        </div>
                        <div className="flex shrink-0 items-center gap-0.5">
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            className="h-7 px-1.5 text-xs text-muted-foreground hover:text-foreground"
                            disabled={saving}
                            aria-label={`定位边界 ${p.name}`}
                            onClick={() => onLocateBoundary(p.parcel_uid)}
                          >
                            <Locate className="mr-0.5 size-3.5" />
                            定位
                          </Button>
                          {!seasonLocked && (
                            <>
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                className="h-7 px-1.5 text-xs text-muted-foreground hover:text-foreground"
                                disabled={saving}
                                aria-label={`改名边界 ${p.name}`}
                                onClick={() => onStartEditGeom(p.parcel_uid, p.name)}
                              >
                                <Pencil className="mr-0.5 size-3.5" />
                                改名
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                className="h-7 px-1.5 text-xs text-muted-foreground hover:text-destructive"
                                disabled={saving}
                                aria-label={`删除田块 ${p.name}`}
                                onClick={() => onUnbindGeometry(p.parcel_uid)}
                              >
                                <Trash2 className="mr-0.5 size-3.5" />
                                删除
                              </Button>
                            </>
                          )}
                        </div>
                      </>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {sliverParcels.length > 0 && (
            <div className="text-xs text-muted-foreground">
              <button
                type="button"
                className="underline decoration-dotted underline-offset-4 hover:text-foreground"
                onClick={() => setShowSlivers((prev) => !prev)}
              >
                已自动忽略 {sliverParcels.length} 块面积小于 10 m² 的极小碎面
                {showSlivers ? '（收起）' : ''}
              </button>
              {showSlivers && (
                <div className="mt-1.5 divide-y divide-border/50 rounded-md border border-border/60 bg-muted/25">
                  {sliverParcels.map((p) => (
                    <div key={p.parcel_uid} className="flex items-center justify-between gap-2 px-2.5 py-1.5">
                      <span className="truncate text-muted-foreground">
                        {p.name} · {formatAreaMu(p.geom_area_mu)} 亩
                      </span>
                      {!seasonLocked && (
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-6 px-1.5 text-xs text-muted-foreground hover:text-destructive"
                          disabled={saving}
                          aria-label={`删除田块 ${p.name}`}
                          onClick={() => onUnbindGeometry(p.parcel_uid)}
                        >
                          删除
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {showList && parcels.length === 0 && plot.has_geometry && (
        <div className="flex items-center justify-between gap-2 border-l-2 border-agri/35 bg-background/70 px-3 py-2">
          <span className="text-foreground">已关联 {geomCount} 块田块边界</span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-xs text-agri hover:bg-agri/10 hover:text-agri"
            onClick={() => onLocateBoundary()}
          >
            <Locate className="mr-1 size-3.5" />
            地图定位
          </Button>
        </div>
      )}

      {isBinding && (
        <div className="space-y-2.5 rounded-lg border border-dashed border-border bg-background/80 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium text-foreground">
              为「{plot.name}」关联地图边界
            </span>
            <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={onCloseBinding}>
              收起
            </Button>
          </div>
          {bindableMapLayers.length > 0 ? (
            <div className="space-y-2">
              <label className="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={bindApplyArea}
                  onChange={(e) => onSetBindApplyArea(e.target.checked)}
                />
                <span>
                  同步更新地块面积{plot.area_mu !== null ? `（当前 ${formatAreaMu(plot.area_mu)} 亩）` : ''}
                </span>
              </label>
              <div className="divide-y divide-border/60 rounded-lg border border-border/75 bg-card">
                {bindableMapLayers.map((layer) => {
                  const firstGeom = layer.data.features[0]?.geometry;
                  const estMu = computeFeatureCollectionAreaMu(layer.data.features);
                  const coordText = briefLayerCoord(firstGeom);
                  const checked = selectedBindLayerIds.includes(layer.id);
                  return (
                    <div key={layer.id} className="flex items-center justify-between gap-2 px-2.5 py-2">
                      <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                        <input
                          type="checkbox"
                          aria-label={`选择候选边界 ${layer.label}`}
                          checked={checked}
                          onChange={(e) => onToggleSelectBindLayer(layer.id, e.target.checked)}
                        />
                        <span className="truncate font-medium text-foreground">{layer.label}</span>
                        <span className="shrink-0 tabular-nums text-muted-foreground">
                          {geometryKindLabel(firstGeom?.type)} · {layer.data.features.length} 块
                          {estMu !== null ? ` · 约 ${formatAreaMu(estMu)} 亩` : ''}
                          {coordText ? ` (${coordText})` : ''}
                        </span>
                      </label>
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        className="h-7 shrink-0 px-2 text-xs"
                        aria-label={`在地图查看 ${layer.label}`}
                        onClick={() => onInspectMapLayer(layer.id)}
                      >
                        地图查看
                      </Button>
                    </div>
                  );
                })}
              </div>
              <div className="flex justify-end gap-1.5 pt-1">
                <Button
                  type="button"
                  size="sm"
                  className="ink-primary-btn h-8 px-3.5 text-xs"
                  disabled={saving || selectedBindLayerIds.length === 0}
                  onClick={onBindSelectedLayers}
                >
                  确认关联（{selectedBindFeatureCount} 块田）
                </Button>
              </div>
            </div>
          ) : (
            <p className="text-xs leading-relaxed text-muted-foreground">
              地图上暂无可关联的图层，可点击右上角「去地图绘制」或在地图页上传 GeoJSON / SHP / GPKG。
            </p>
          )}
        </div>
      )}
    </div>
  );
}
