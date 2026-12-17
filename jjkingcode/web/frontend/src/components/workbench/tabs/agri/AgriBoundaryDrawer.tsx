import { useState } from 'react';
import { ChevronDown, ChevronUp, Link2, Locate, MapPin, Pencil, Trash2 } from 'lucide-react';
import type { MapLayer } from '@/types/map';
import { computeFeatureCollectionAreaMu } from '@/lib/mapCoordinates';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { ParcelItem, PlotItem } from './agriTypes';
import { briefLayerCoord, geometryKindLabel } from './agriHelpers';

interface AgriBoundaryDrawerProps {
  plot: PlotItem;
  parcels?: ParcelItem[];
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

const ROLE_BADGE: Record<string, { label: string; cls: string }> = {
  confirmed: {
    label: '实种',
    cls: 'border-emerald-600/35 bg-emerald-500/12 text-emerald-800 dark:text-emerald-300',
  },
  candidate: {
    label: '候选',
    cls: 'border-sky-600/35 bg-sky-500/12 text-sky-800 dark:text-sky-300',
  },
  excluded: {
    label: '排除',
    cls: 'border-slate-500/35 bg-slate-500/10 text-slate-700 dark:text-slate-300',
  },
  sliver_quarantined: {
    label: '碎面隔离',
    cls: 'border-destructive/40 bg-destructive/10 text-destructive',
  },
};

export function AgriBoundaryDrawer({
  plot,
  parcels = [],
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
  const geomCount = plot.parcel_count ?? plot.geometry_count ?? (parcels.length || (plot.has_geometry ? 1 : 0));
  const totalMu = plot.total_computed_area_mu ?? plot.computed_area_mu;
  const sliverCount = plot.sliver_quarantined_count ?? parcels.filter((p) => p.qa_flag === 'sliver_quarantined').length;
  const [expanded, setExpanded] = useState(geomCount > 0 && geomCount <= 6);
  const [roleFilter, setRoleFilter] = useState<'all' | 'confirmed' | 'candidate' | 'excluded' | 'sliver_quarantined'>('all');

  const showList = expanded || isBinding || editingGeomId !== null;
  const visibleParcels = roleFilter === 'all'
    ? parcels
    : parcels.filter((p) => p.membership_role === roleFilter);
  const eligibleUids = parcels.filter((p) => p.qa_flag === 'ok').map((p) => p.parcel_uid);

  const selectedBindFeatureCount = bindableMapLayers
    .filter((l) => selectedBindLayerIds.includes(l.id))
    .reduce((sum, l) => sum + l.data.features.length, 0);

  return (
    <div className="space-y-2 border-t border-border/60 pt-2.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <MapPin className={`size-3.5 shrink-0 ${geomCount > 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-muted-foreground'}`} />
          {geomCount > 0 ? (
            <button
              type="button"
              onClick={() => setExpanded((prev) => !prev)}
              className="inline-flex flex-wrap items-center gap-1 font-medium text-foreground hover:text-emerald-700 dark:hover:text-emerald-400"
            >
              <span>
                已入库 {geomCount} 块田{totalMu != null ? ` · 池总计 ${totalMu} 亩` : ''}
                {sliverCount > 0 ? ` · 隔离碎面 ${sliverCount} 块` : ''}
              </span>
              {showList ? <ChevronUp className="size-3.5 text-muted-foreground" /> : <ChevronDown className="size-3.5 text-muted-foreground" />}
            </button>
          ) : (
            <span className="text-muted-foreground">尚未导入田块边界</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1">
          <Button
            type="button"
            size="sm"
            variant={isBinding ? 'secondary' : 'ghost'}
            className="h-6 px-2 text-xs text-muted-foreground hover:text-foreground"
            disabled={saving || seasonLocked}
            aria-label={`关联边界 ${plot.name}`}
            onClick={() => {
              if (!isBinding) setExpanded(true);
              onToggleBinding();
            }}
          >
            <Link2 className="mr-1 size-3" />
            导入地图图层
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-6 px-2 text-xs"
            disabled={saving || seasonLocked}
            onClick={onGoDrawBoundary}
          >
            去地图绘制
          </Button>
        </div>
      </div>

      {showList && parcels.length > 0 && (
        <div className="space-y-2 border-l-2 border-emerald-600/30 pl-2.5">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <div className="flex flex-wrap items-center gap-1 text-[11px]">
              {(['all', 'confirmed', 'candidate', 'excluded', 'sliver_quarantined'] as const).map((key) => {
                const count = key === 'all' ? parcels.length : parcels.filter((p) => p.membership_role === key).length;
                if (key !== 'all' && count === 0) return null;
                const label =
                  key === 'all'
                    ? `全部 (${count})`
                    : `${ROLE_BADGE[key]?.label ?? key} (${count})`;
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setRoleFilter(key)}
                    className={`rounded px-1.5 py-0.5 transition-colors ${
                      roleFilter === key
                        ? 'bg-primary font-medium text-primary-foreground'
                        : 'bg-muted/70 text-muted-foreground hover:text-foreground'
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
            {onSwitchParcelRole && !seasonLocked && eligibleUids.length > 1 && (
              <div className="flex items-center gap-1">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-5 px-1.5 text-[10px] text-emerald-700"
                  disabled={saving}
                  onClick={() => onSwitchParcelRole(eligibleUids, 'confirmed')}
                >
                  全部设为实种
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-5 px-1.5 text-[10px]"
                  disabled={saving}
                  onClick={() => onSwitchParcelRole(eligibleUids, 'candidate')}
                >
                  重置候选
                </Button>
              </div>
            )}
          </div>

          <div className="max-h-60 space-y-1 overflow-y-auto pr-1">
            {visibleParcels.map((p) => {
              const badge = ROLE_BADGE[p.membership_role] ?? ROLE_BADGE.candidate;
              const isApprox = p.coord_source_grade?.startsWith('gcj02_');
              return (
                <div
                  key={p.parcel_uid}
                  className="flex flex-wrap items-center justify-between gap-1.5 rounded-md bg-background/80 px-2.5 py-1.5 transition-colors hover:bg-background"
                >
                  {editingGeomId === p.parcel_uid ? (
                    <div className="flex flex-1 flex-wrap items-center gap-1.5">
                      <Input
                        aria-label={`编辑地块边界名称 ${p.name}`}
                        className="h-6 w-36 text-xs"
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
                        className="h-6 px-2 text-[11px]"
                        disabled={saving}
                        onClick={() => onSaveGeomName(p.parcel_uid)}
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
                      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                        <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-medium leading-none ${badge.cls}`}>
                          {badge.label}
                        </span>
                        <span className="truncate font-medium text-foreground">{p.name}</span>
                        <span className="text-[11px] tabular-nums text-muted-foreground">
                          {p.geom_area_mu} 亩
                        </span>
                        <span className="rounded bg-muted px-1 py-0.5 font-mono text-[10px] text-muted-foreground">
                          v{p.version_no} · {isApprox ? 'GCJ近似' : 'WGS84'}
                        </span>
                      </div>
                      <div className="flex shrink-0 items-center gap-0.5">
                        {onSwitchParcelRole && !seasonLocked && p.qa_flag === 'ok' && (
                          <>
                            {p.membership_role !== 'confirmed' && (
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                className="h-6 px-1.5 text-[11px] text-emerald-700 hover:bg-emerald-500/10"
                                disabled={saving}
                                onClick={() => onSwitchParcelRole([p.parcel_uid], 'confirmed')}
                              >
                                实种
                              </Button>
                            )}
                            {p.membership_role !== 'candidate' && (
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                className="h-6 px-1.5 text-[11px] text-sky-700 hover:bg-sky-500/10"
                                disabled={saving}
                                onClick={() => onSwitchParcelRole([p.parcel_uid], 'candidate')}
                              >
                                候选
                              </Button>
                            )}
                            {p.membership_role !== 'excluded' && (
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                                disabled={saving}
                                onClick={() => onSwitchParcelRole([p.parcel_uid], 'excluded')}
                              >
                                排除
                              </Button>
                            )}
                          </>
                        )}
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                          disabled={saving}
                          aria-label={`定位边界 ${p.name}`}
                          onClick={() => onLocateBoundary(p.parcel_uid)}
                        >
                          <Locate className="mr-0.5 size-3" />
                          定位
                        </Button>
                        {!seasonLocked && (
                          <>
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                              disabled={saving}
                              aria-label={`改名边界 ${p.name}`}
                              onClick={() => onStartEditGeom(p.parcel_uid, p.name)}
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
                              aria-label={`归档田块 ${p.name}`}
                              onClick={() => onUnbindGeometry(p.parcel_uid)}
                            >
                              <Trash2 className="mr-0.5 size-3" />
                              归档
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
        </div>
      )}

      {showList && parcels.length === 0 && plot.has_geometry && (
        <div className="flex items-center justify-between gap-2 rounded-md border-l-2 border-emerald-600/30 bg-background/80 px-2.5 py-1.5">
          <span>已关联 {geomCount} 块田块边界</span>
          <div className="flex items-center gap-1">
            <Button type="button" size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => onLocateBoundary()}>
              <Locate className="mr-1 size-3" />
              地图定位
            </Button>
          </div>
        </div>
      )}

      {isBinding && (
        <div className="space-y-2 rounded-lg border border-dashed border-border bg-muted/30 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium text-foreground">
              选择地图图层全要素无损导入「{plot.name}」（保留全部独立田块，不拼合 MultiPolygon）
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
                  用 WGS-84 椭球测地总面积更新默认台账面积{plot.area_mu !== null ? `（当前 ${plot.area_mu} 亩）` : ''}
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
                        {` · ${layer.data.features.length} 块`}
                        {estMu !== null ? ` · 约 ${estMu} 亩` : ''}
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
                  体检并导入全部（{selectedBindFeatureCount} 块田）
                </Button>
              </div>
            </div>
          ) : (
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              地图上暂无未入库的矢量图层，可点击右上角「去地图绘制」或在地图页上传 GPKG / GeoJSON / SHP。
            </p>
          )}
        </div>
      )}
    </div>
  );
}
