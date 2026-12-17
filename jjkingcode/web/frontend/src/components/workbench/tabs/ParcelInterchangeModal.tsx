import { useEffect, useState } from 'react';
import { Download, FileDiff, History, Loader2, ShieldAlert } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';

interface PlotOption {
  id: string;
  name: string;
  parcel_count?: number;
}

interface SeasonOption {
  id: string;
  plot_id: string;
  label: string;
  status?: string;
}

interface ParcelInterchangeModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sid: string;
  initialTab?: 'export' | 'checkin' | 'history';
  plotId: string;
  parcelUid?: string | null;
  parcelName?: string | null;
  plots: PlotOption[];
  seasons: SeasonOption[];
  onCommitted: () => void;
}

export function ParcelInterchangeModal({
  open,
  onOpenChange,
  sid,
  initialTab = 'export',
  plotId,
  parcelUid,
  parcelName,
  plots,
  seasons,
  onCommitted,
}: ParcelInterchangeModalProps) {
  const [tab, setTab] = useState<'export' | 'checkin' | 'history'>(initialTab);
  const [targetPlotId, setTargetPlotId] = useState(plotId);
  const [targetSeasonId, setTargetSeasonId] = useState<string>('__none__');
  const [exportMode, setExportMode] = useState<'editable_checkout' | 'readonly_thematic' | 'archive_geoparquet'>('editable_checkout');
  const [exportFormat, setExportFormat] = useState<'gpkg' | 'geojson' | 'geoparquet'>('gpkg');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [exportResult, setExportResult] = useState<Record<string, unknown> | null>(null);

  // External GIS check-in / diff preview state
  const [checkinPath, setCheckinPath] = useState('');
  const [checkinCrs, setCheckinCrs] = useState('');
  const [syncMode, setSyncMode] = useState<'upsert_only' | 'full_sync'>('upsert_only');
  const [checkoutToken, setCheckoutToken] = useState('');
  const [checkinPlan, setCheckinPlan] = useState<{
    plan_id: string;
    digest: string;
    can_commit: boolean;
    requires_warning_ack?: boolean;
    blocking_reasons?: string[];
    diff_summary?: Record<string, unknown>;
    occ_conflicts?: Array<Record<string, unknown>>;
    lineage_proposals?: Array<Record<string, unknown>>;
    warnings?: Array<{ code: string; message: string }>;
  } | null>(null);

  // History state
  const [historyData, setHistoryData] = useState<{
    parcel: Record<string, unknown>;
    versions: Array<Record<string, unknown>>;
    lineage: Array<Record<string, unknown>>;
  } | null>(null);

  useEffect(() => {
    if (!open) return;
    setTab(initialTab);
    setTargetPlotId(plotId || plots[0]?.id || '');
    setError(null);
    setExportResult(null);
    setCheckinPlan(null);
  }, [open, initialTab, plotId, plots]);

  const plotSeasons = seasons.filter((s) => s.plot_id === targetPlotId);

  useEffect(() => {
    if (open && tab === 'history' && targetPlotId && parcelUid) {
      setLoading(true);
      setError(null);
      void apiRequest<{
        parcel: Record<string, unknown>;
        versions: Array<Record<string, unknown>>;
        lineage: Array<Record<string, unknown>>;
      }>(`/api/agri/plots/${encodeURIComponent(targetPlotId)}/parcels/${encodeURIComponent(parcelUid)}/history`)
        .then((res) => setHistoryData(res))
        .catch((cause) => setError(cause instanceof Error ? cause.message : '加载版本与血缘历史失败。'))
        .finally(() => setLoading(false));
    }
  }, [open, tab, targetPlotId, parcelUid]);

  const handleExport = async () => {
    if (!targetPlotId) {
      setError('请选择目标农场。');
      return;
    }
    setLoading(true);
    setError(null);
    setExportResult(null);
    try {
      const fmt = exportMode === 'archive_geoparquet' ? 'geoparquet' : (exportFormat === 'geoparquet' ? 'gpkg' : exportFormat);
      const res = await apiRequest<Record<string, unknown>>(
        `/api/agri/plots/${encodeURIComponent(targetPlotId)}/parcels/export`,
        {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            season_id: targetSeasonId !== '__none__' ? targetSeasonId : undefined,
            export_mode: exportMode,
            format: fmt,
          }),
        },
      );
      setExportResult(res);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '空间导出失败。');
    } finally {
      setLoading(false);
    }
  };

  const handleCheckinPreview = async () => {
    if (!targetPlotId || !checkinPath.trim()) {
      setError('请选择目标农场并填写本地空间文件路径（GPKG / GeoJSON / SHP）。');
      return;
    }
    setLoading(true);
    setError(null);
    setCheckinPlan(null);
    try {
      const plan = await apiRequest<NonNullable<typeof checkinPlan>>(
        `/api/agri/plots/${encodeURIComponent(targetPlotId)}/parcels/import-preview`,
        {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            season_id: targetSeasonId !== '__none__' ? targetSeasonId : undefined,
            source_path: checkinPath.trim(),
            declared_crs: checkinCrs.trim() || undefined,
            sync_mode: syncMode,
            checkout_token: checkoutToken.trim() || undefined,
            coord_source_grade: 'external_wgs84_edit',
          }),
        },
      );
      setCheckinPlan(plan);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '外部 GIS 回导预演失败。');
    } finally {
      setLoading(false);
    }
  };

  const handleCheckinCommit = async () => {
    if (!checkinPlan || !targetPlotId) return;
    setLoading(true);
    setError(null);
    try {
      await apiRequest(`/api/agri/plots/${encodeURIComponent(targetPlotId)}/parcels/commit`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: sid,
          plan_id: checkinPlan.plan_id,
          digest: checkinPlan.digest,
          acknowledge_warnings: true,
        }),
      });
      setCheckinPlan(null);
      onCommitted();
      onOpenChange(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '提交回导计划失败。');
    } finally {
      setLoading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg text-xs">
        <DialogHeader>
          <DialogTitle className="font-serif text-base">
            空间田块三轨交换与不可变版本历史
          </DialogTitle>
          <DialogDescription className="text-xs">
            标准 OGC GPKG / GeoJSON / GeoParquet 双向交换，零农场面积广播，严格阻断只读专题件反灌与无凭据清退。
          </DialogDescription>
        </DialogHeader>

        <div className="flex gap-1 border-b border-border/70 pb-2">
          <Button
            type="button"
            size="sm"
            variant={tab === 'export' ? 'default' : 'ghost'}
            className="h-7 gap-1 px-2.5 text-xs"
            onClick={() => { setTab('export'); setError(null); }}
          >
            <Download className="size-3.5" />
            三轨空间导出
          </Button>
          <Button
            type="button"
            size="sm"
            variant={tab === 'checkin' ? 'default' : 'ghost'}
            className="h-7 gap-1 px-2.5 text-xs"
            onClick={() => { setTab('checkin'); setError(null); }}
          >
            <FileDiff className="size-3.5" />
            外部 GIS Diff 回导
          </Button>
          {parcelUid && (
            <Button
              type="button"
              size="sm"
              variant={tab === 'history' ? 'default' : 'ghost'}
              className="h-7 gap-1 px-2.5 text-xs"
              onClick={() => { setTab('history'); setError(null); }}
            >
              <History className="size-3.5" />
              版本与血缘 ({parcelName || parcelUid.slice(0, 10)})
            </Button>
          )}
        </div>

        {tab !== 'history' && (
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="grid gap-1">
              <span className="text-muted-foreground">目标农场</span>
              <Select value={targetPlotId} onValueChange={setTargetPlotId}>
                <SelectTrigger size="sm" className="h-8 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {plots.map((p) => (
                    <SelectItem key={p.id} value={p.id}>
                      {p.name}{p.parcel_count ? ` (${p.parcel_count}块)` : ''}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1">
              <span className="text-muted-foreground">关联作季（封存归档必选）</span>
              <Select value={targetSeasonId} onValueChange={setTargetSeasonId}>
                <SelectTrigger size="sm" className="h-8 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__none__">不指定作季（农场全局池）</SelectItem>
                  {plotSeasons.map((s) => (
                    <SelectItem key={s.id} value={s.id}>
                      {s.label}{s.status === 'locked' ? ' · 已封存' : ''}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
        )}

        {tab === 'export' && (
          <div className="space-y-3">
            <div className="grid gap-2 sm:grid-cols-2">
              <div className="grid gap-1">
                <span className="text-muted-foreground">导出轨道模式</span>
                <Select
                  value={exportMode}
                  onValueChange={(v) => {
                    const mode = v as typeof exportMode;
                    setExportMode(mode);
                    if (mode === 'archive_geoparquet') setExportFormat('geoparquet');
                    else if (exportFormat === 'geoparquet') setExportFormat('gpkg');
                  }}
                >
                  <SelectTrigger size="sm" className="h-8 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="editable_checkout">轨道1：可编辑工作包（带签出凭据）</SelectItem>
                    <SelectItem value="readonly_thematic">轨道2：只读专题出图（禁回导哨兵）</SelectItem>
                    <SelectItem value="archive_geoparquet">轨道3：封存季 GeoParquet 科研归档</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-1">
                <span className="text-muted-foreground">文件格式（禁用 Shapefile）</span>
                <Select
                  value={exportMode === 'archive_geoparquet' ? 'geoparquet' : exportFormat}
                  disabled={exportMode === 'archive_geoparquet'}
                  onValueChange={(v) => setExportFormat(v as typeof exportFormat)}
                >
                  <SelectTrigger size="sm" className="h-8 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {exportMode === 'archive_geoparquet' ? (
                      <SelectItem value="geoparquet">GeoParquet 1.1 + Parquet + SHA256</SelectItem>
                    ) : (
                      <>
                        <SelectItem value="gpkg">OGC GeoPackage (.gpkg)</SelectItem>
                        <SelectItem value="geojson">RFC 7946 GeoJSON (.geojson)</SelectItem>
                      </>
                    )}
                  </SelectContent>
                </Select>
              </div>
            </div>

            <div className="rounded-lg border border-border/70 bg-muted/30 p-2.5 text-[11px] leading-relaxed text-muted-foreground">
              {exportMode === 'editable_checkout' && '包含稳定 parcel_uid、version_no 与服务端 checkout_token，可在 QGIS / ArcGIS Pro 编辑、拆分、合并后无损 Diff 回导。'}
              {exportMode === 'readonly_thematic' && '分离实种层与候选层，整季汇总置于独立非空间表 meta_season_summary，逐要素嵌入 _jjk_ro=1 防回导哨兵。'}
              {exportMode === 'archive_geoparquet' && '需选择已结季封存的作季，输出不可覆盖的 parcels.geoparquet、agri_events.parquet、season_snapshot.json 与 manifest.sha256。'}
            </div>

            {exportResult && (
              <div className="space-y-1 rounded-lg border border-emerald-600/35 bg-emerald-500/10 p-2.5 text-[11px]">
                <div className="font-semibold text-emerald-900 dark:text-emerald-300">导出成功</div>
                {typeof exportResult.file_path === 'string' && (
                  <div className="break-all font-mono text-[10px]">{exportResult.file_path}</div>
                )}
                {typeof exportResult.archive_dir === 'string' && (
                  <div className="break-all font-mono text-[10px]">{exportResult.archive_dir}</div>
                )}
                {typeof exportResult.checkout_token === 'string' && (
                  <div className="font-mono text-[10px] text-muted-foreground">
                    签出凭据：{exportResult.checkout_token}
                  </div>
                )}
              </div>
            )}

            {error && <p className="text-destructive">{error}</p>}
            <div className="flex justify-end gap-2">
              <Button type="button" size="sm" variant="ghost" onClick={() => onOpenChange(false)}>
                关闭
              </Button>
              <Button type="button" size="sm" disabled={loading} onClick={() => void handleExport()}>
                {loading && <Loader2 className="mr-1 size-3.5 animate-spin" />}
                执行空间导出
              </Button>
            </div>
          </div>
        )}

        {tab === 'checkin' && (
          <div className="space-y-3">
            <label className="grid gap-1">
              <span className="text-muted-foreground">本地外部 GIS 文件路径（.gpkg / .geojson / .shp）</span>
              <Input
                className="h-8 font-mono text-xs"
                placeholder="如 jjkingcode_workspace/outputs/spatial_exports/xxx_editable.gpkg"
                value={checkinPath}
                onChange={(e) => setCheckinPath(e.target.value)}
              />
            </label>
            <div className="grid gap-2 sm:grid-cols-3">
              <div className="grid gap-1">
                <span className="text-muted-foreground">回导同步策略</span>
                <Select value={syncMode} onValueChange={(v) => setSyncMode(v as typeof syncMode)}>
                  <SelectTrigger size="sm" className="h-8 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="upsert_only">增量对齐 (upsert_only)</SelectItem>
                    <SelectItem value="full_sync">全量签出同步 (full_sync)</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <label className="grid gap-1">
                <span className="text-muted-foreground">覆盖 CRS（选填）</span>
                <Input
                  className="h-8 text-xs"
                  placeholder="如 EPSG:4326"
                  value={checkinCrs}
                  onChange={(e) => setCheckinCrs(e.target.value)}
                />
              </label>
              <label className="grid gap-1">
                <span className="text-muted-foreground">签出凭据（自动识别或手填）</span>
                <Input
                  className="h-8 font-mono text-xs"
                  placeholder="chk_..."
                  value={checkoutToken}
                  onChange={(e) => setCheckoutToken(e.target.value)}
                />
              </label>
            </div>

            {checkinPlan && (
              <div className="space-y-2 rounded-lg border border-border bg-muted/25 p-2.5 text-[11px]">
                <div className="font-semibold text-foreground">Diff 预演摘要</div>
                <div className="grid grid-cols-3 gap-1 text-[10px]">
                  <span>新增：{String(checkinPlan.diff_summary?.insert_count ?? 0)}</span>
                  <span>几何更新：{String(checkinPlan.diff_summary?.update_geometry_count ?? 0)}</span>
                  <span>未变更：{String(checkinPlan.diff_summary?.unchanged_count ?? 0)}</span>
                  <span>拆分血缘：{String(checkinPlan.diff_summary?.split_count ?? 0)}</span>
                  <span>合并血缘：{String(checkinPlan.diff_summary?.merge_count ?? 0)}</span>
                  <span>签出清退：{String(checkinPlan.diff_summary?.retire_count ?? 0)}</span>
                </div>
                {(checkinPlan.occ_conflicts?.length ?? 0) > 0 && (
                  <div className="rounded border border-destructive/40 bg-destructive/10 p-2 text-[10px] text-destructive">
                    <div className="flex items-center gap-1 font-semibold">
                      <ShieldAlert className="size-3.5" />
                      检测到 {checkinPlan.occ_conflicts!.length} 块田三方版本冲突（签出后库内已被更新）：
                    </div>
                    {checkinPlan.occ_conflicts!.slice(0, 5).map((c, idx) => (
                      <div key={idx}>
                        · {String(c.name)} ({String(c.parcel_uid)})：签出基线 v{String(c.baseline_version_no)} / 当前库 v{String(c.current_db_version_no)}（当前 {String(c.current_area_mu)} 亩 vs 传入 {String(c.incoming_area_mu)} 亩）
                      </div>
                    ))}
                  </div>
                )}
                {(checkinPlan.blocking_reasons?.length ?? 0) > 0 && (
                  <p className="text-destructive">{checkinPlan.blocking_reasons!.join('；')}</p>
                )}
              </div>
            )}

            {error && <p className="text-destructive">{error}</p>}
            <div className="flex justify-end gap-2">
              <Button type="button" size="sm" variant="outline" disabled={loading} onClick={() => void handleCheckinPreview()}>
                {loading && <Loader2 className="mr-1 size-3.5 animate-spin" />}
                执行 Diff 体检预演
              </Button>
              {checkinPlan && (
                <Button
                  type="button"
                  size="sm"
                  disabled={loading || !checkinPlan.can_commit}
                  onClick={() => void handleCheckinCommit()}
                >
                  确认提交回导
                </Button>
              )}
            </div>
          </div>
        )}

        {tab === 'history' && (
          <div className="space-y-2.5">
            {loading && <p className="text-muted-foreground">正在加载不可变版本与血缘链…</p>}
            {error && <p className="text-destructive">{error}</p>}
            {historyData && (
              <div className="max-h-64 space-y-2 overflow-y-auto pr-1">
                {historyData.versions.map((v) => (
                  <div key={String(v.version_id)} className="rounded-lg border border-border/75 bg-card p-2 text-[11px]">
                    <div className="flex items-center justify-between font-medium">
                      <span>
                        版本 v{String(v.version_no)} · {Number(v.geom_area_mu).toFixed(4)} 亩
                      </span>
                      <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px]">
                        {String(v.coord_source_grade)}
                        {v.valid_to ? ' · 历史关闭' : ' · 当前生效'}
                      </span>
                    </div>
                    <div className="mt-1 text-[10px] text-muted-foreground">
                      来源：{String(v.change_source)} · 顶点：{String(v.vertex_count)} 个
                      {v.drift_from_base_m != null ? ` · 相对实测偏移 ${Number(v.drift_from_base_m).toFixed(2)} m` : ''}
                    </div>
                  </div>
                ))}
                {historyData.lineage.length > 0 && (
                  <div className="rounded-lg border border-border/70 bg-muted/25 p-2 text-[10px]">
                    <div className="font-semibold text-foreground">拆分 / 合并血缘记录 ({historyData.lineage.length})</div>
                    {historyData.lineage.map((l) => (
                      <div key={String(l.lineage_id)} className="mt-0.5 font-mono text-muted-foreground">
                        {String(l.relation_type)}: {String(l.from_version_id).slice(0, 12)} → {String(l.to_version_id).slice(0, 12)}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
