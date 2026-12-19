import { useEffect, useMemo, useState } from 'react';
import {
  BarChart3,
  Check,
  ChevronDown,
  Download,
  Eye,
  EyeOff,
  FileUp,
  FolderOutput,
  Layers,
  Link2,
  Locate,
  Map as MapIcon,
  Pencil,
  PenTool,
  Search,
  SlidersHorizontal,
  Sprout,
  Trash2,
  Unlink,
  Upload,
  X,
} from 'lucide-react';
import type { Feature, Geometry } from 'geojson';
import type { VectorFieldStats, VectorSearchItem, VectorSearchResult } from '@/generated/protocol';
import type { MapLayer, MapRasterLayer, MapVectorTileLayer, RemovedMapFeature } from '@/types/map';
import { apiRequest } from '@/lib/api';
import { extractAgriPlotId, isAgriLayerId } from '@/lib/mapConstants';
import { useMapStore } from '@/store/useMapStore';
import { useProjectStore } from '@/store/useProjectStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { computeBoundsCenterAndZoom, computeFeatureCollectionAreaMu, computeGeometryAreaMu, extractFeatureDisplayName } from '@/lib/mapCoordinates';
import { parseRasterInfo, parseVectorFieldStats, parseVectorPoint, parseVectorSearchResult } from '@/lib/previews';
import {
  buildCleanFeatureCollection,
  downloadFeaturesAsGeoJson,
  downloadFeaturesAsKml,
  sanitizeExportFilename,
  serializeGeoJson,
} from '@/lib/vectorExport';
import {
  RGB_CLIP_PRESETS,
  RGB_STRETCH_OPTIONS,
  defaultBandRange,
  extractIdentifiedFeatureName,
  extractLayerFields,
  inferDefaultRgbStretch,
  resolveLayerColor,
  type RasterPalette,
  type RgbStretchMode,
} from '@/lib/vectorStyling';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';

export interface InitialLinkTarget {
  layerId: string;
  featureIndex?: number;
  customGeometry?: { name: string; geometry: Geometry; areaMu?: number | null };
}

interface MapLayersPanelProps {
  sid: string;
  isOpen: boolean;
  onClose: () => void;
  onFitView?: () => void;
  onRefreshAgriPlots?: () => void;
  onDeleteAgriLayer?: (layerId: string) => void | Promise<void>;
  onAgriCommit?: (info: {
    commitId?: string;
    label: string;
    plotId: string;
    detachedLayerIds?: string[];
    restoredFeature?: RemovedMapFeature;
    restoredLayer?: MapLayer;
  }) => void;
  onStartDraw?: () => void;
  onRequestUpload?: () => void;
  initialLinkTarget?: InitialLinkTarget | null;
  onConsumeInitialLink?: () => void;
}

interface AgriPlotOption {
  id: string;
  name: string;
  area_mu: number | null;
  has_geometry?: boolean;
  geometry_count?: number;
}

export function MapLayersPanel({
  sid,
  isOpen,
  onClose,
  onRefreshAgriPlots,
  onDeleteAgriLayer,
  onAgriCommit,
  onStartDraw,
  onRequestUpload,
  initialLinkTarget,
  onConsumeInitialLink,
}: MapLayersPanelProps) {
  const draft = useMapStore((state) => state.sessions[sid] ?? state.canvas);

  const vectorLayers = draft?.layers ?? [];
  const rasterLayers = draft?.rasterLayers ?? [];
  const vectorTileLayers = draft?.vectorTileLayers ?? [];
  const drawingVisible = draft?.drawingVisible !== false;

  const agriPlotLayers = useMemo(() => vectorLayers.filter((l) => isAgriLayerId(l.id)), [vectorLayers]);
  const handDrawnLayers = useMemo(() => vectorLayers.filter((l) => l.id.startsWith('draw_')), [vectorLayers]);
  const uploadedVectorLayers = useMemo(
    () => vectorLayers.filter((l) => !isAgriLayerId(l.id) && !l.id.startsWith('draw_')),
    [vectorLayers],
  );
  const hasDraft = Boolean(draft?.view.geometry || (draft?.view.points && draft.view.points.length > 0));
  const hasTemporaryLayers =
    uploadedVectorLayers.length > 0 ||
    handDrawnLayers.length > 0 ||
    rasterLayers.length > 0 ||
    vectorTileLayers.length > 0 ||
    hasDraft;

  const [renamingLayerId, setRenamingLayerId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [linkingTarget, setLinkingTarget] = useState<InitialLinkTarget | null>(null);
  const linkingLayerId = linkingTarget?.layerId ?? null;
  const [linkMode, setLinkMode] = useState<'new' | 'existing'>('new');
  const [linkBoundaryName, setLinkBoundaryName] = useState('');
  const [linkPlotName, setLinkPlotName] = useState('');
  const [linkPlotArea, setLinkPlotArea] = useState('');
  const [linkTargetPlotId, setLinkTargetPlotId] = useState('');
  const [linkApplyArea, setLinkApplyArea] = useState(false);
  const [availablePlots, setAvailablePlots] = useState<AgriPlotOption[]>([]);
  const [linkSaving, setLinkSaving] = useState(false);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [tileStatsOpen, setTileStatsOpen] = useState<Record<string, boolean>>({});
  const [tileStatsData, setTileStatsData] = useState<Record<string, { field: string; stats: VectorFieldStats }>>({});
  const [tileStatsLoading, setTileStatsLoading] = useState<Record<string, boolean>>({});
  const [tileSearchQuery, setTileSearchQuery] = useState<Record<string, string>>({});
  const [tileSearchData, setTileSearchData] = useState<Record<string, VectorSearchResult>>({});
  const [tileSearchLoading, setTileSearchLoading] = useState<Record<string, boolean>>({});
  const [rasterControlsOpen, setRasterControlsOpen] = useState<Record<string, boolean>>({});
  const [rasterTemporalLoading, setRasterTemporalLoading] = useState<Record<string, boolean>>({});
  const [rasterTemporalError, setRasterTemporalError] = useState<Record<string, string | null>>({});
  const activeProjectId = useProjectStore((state) => state.activeProjectId);

  const handleTemporalRasterChange = async (raster: MapRasterLayer, nextVariable: string, nextTimeIndex: number) => {
    if (!raster.infoUrlBase) return;
    setRasterTemporalLoading((prev) => ({ ...prev, [raster.id]: true }));
    setRasterTemporalError((prev) => ({ ...prev, [raster.id]: null }));
    try {
      const sep = raster.infoUrlBase.includes('?') ? '&' : '?';
      const qs = new URLSearchParams({
        variable: nextVariable,
        time_index: String(nextTimeIndex),
      });
      const info = parseRasterInfo(await apiRequest<unknown>(`${raster.infoUrlBase}${sep}${qs}`));
      useMapStore.getState().updateRasterTemporal(sid, raster.id, {
        variable: nextVariable,
        timeIndex: nextTimeIndex,
        info,
      });
    } catch (err) {
      setRasterTemporalError((prev) => ({
        ...prev,
        [raster.id]: err instanceof Error ? err.message : '时空切片加载失败。',
      }));
    } finally {
      setRasterTemporalLoading((prev) => ({ ...prev, [raster.id]: false }));
    }
  };
  const [exportNotice, setExportNotice] = useState<string | null>(null);
  const [exportSaving, setExportSaving] = useState(false);
  const [stagedPlan, setStagedPlan] = useState<{
    plotId: string;
    plotName: string;
    planId: string;
    digest: string;
    canCommit: boolean;
    requiresWarningAck: boolean;
    blockingReasons: string[];
    operationsCount: number;
    rawSumMu?: number;
    sliverCount?: number;
    overlapPairsCount?: number;
    warningsCount: number;
    afterCommit?: () => { restoredFeature?: RemovedMapFeature; restoredLayer?: MapLayer } | void;
  } | null>(null);
  const [extractingTileId, setExtractingTileId] = useState<string | null>(null);

  const collectMergedFeatures = (sourceLayers: MapLayer[]): Feature[] =>
    sourceLayers.flatMap((layer) =>
      layer.data.features.map((feat, idx) => ({
        ...feat,
        properties: {
          ...(feat.properties ?? {}),
          name: extractFeatureDisplayName(feat, layer.label, idx, layer.data.features.length),
        },
      })),
    );

  const exportLayersGroup = (sourceLayers: MapLayer[], stem: string, format: 'geojson' | 'kml') => {
    const merged = collectMergedFeatures(sourceLayers);
    if (!merged.length) return;
    if (format === 'kml') {
      downloadFeaturesAsKml(merged, stem);
    } else {
      downloadFeaturesAsGeoJson(merged, stem);
    }
  };

  const saveDrawingsToProject = async () => {
    if (!activeProjectId || !handDrawnLayers.length || exportSaving) return;
    const merged = collectMergedFeatures(handDrawnLayers);
    if (!merged.length) return;
    const now = new Date();
    const pad2 = (n: number) => String(n).padStart(2, '0');
    const stamp = `${now.getFullYear()}${pad2(now.getMonth() + 1)}${pad2(now.getDate())}_${pad2(now.getHours())}${pad2(now.getMinutes())}`;
    const stem = handDrawnLayers.length === 1 ? handDrawnLayers[0].label : `手绘地块合集_${stamp}`;
    const filename = sanitizeExportFilename(stem, 'geojson');
    const relPath = `maps/${filename}`;
    setExportSaving(true);
    setExportNotice(null);
    try {
      const content = serializeGeoJson(buildCleanFeatureCollection(merged));
      await apiRequest(`/api/projects/${encodeURIComponent(activeProjectId)}/file`, {
        method: 'PUT',
        body: JSON.stringify({
          path: relPath,
          text: content,
          create_parents: true,
        }),
      });
      setExportNotice(`已保存到项目 ${relPath}`);
    } catch (cause) {
      setExportNotice(cause instanceof Error ? cause.message : '保存到项目失败。');
    } finally {
      setExportSaving(false);
    }
  };

  const totalCount =
    (hasDraft ? 1 : 0) +
    vectorLayers.length +
    vectorTileLayers.length +
    rasterLayers.length;

  const handleFocusVector = (layerId: string) => {
    useMapStore.getState().focusLayer(sid, layerId);
  };

  const handleZoomToVectorTile = (tileLayerId: string) => {
    useMapStore.getState().focusVectorTileLayer(sid, tileLayerId);
  };

  const handleZoomToRaster = (rasterId: string) => {
    const raster = rasterLayers.find((r) => r.id === rasterId);
    if (!raster || !raster.bounds) return;
    const target = computeBoundsCenterAndZoom(raster.bounds);
    if (target && target.bounds[0] < target.bounds[2] && target.bounds[1] < target.bounds[3]) {
      useMapStore.getState().focus(sid, target.center[0], target.center[1], target.zoom);
    }
  };

  const loadAvailablePlots = () => {
    void apiRequest<{ plots?: AgriPlotOption[] }>('/api/agri/context')
      .then((res) => {
        const plots = res?.plots ?? [];
        setAvailablePlots(plots);
        if (plots.length > 0) {
          setLinkMode('existing');
          setLinkTargetPlotId(plots[0].id);
          setLinkApplyArea(plots[0].area_mu === null);
        } else {
          setLinkMode('new');
          setLinkTargetPlotId('');
        }
      })
      .catch(() => {
        setAvailablePlots([]);
      });
  };

  const openLinkPanel = (layer: MapLayer, forceOpen = false, featureIndex?: number) => {
    const sameTarget =
      linkingTarget?.layerId === layer.id && linkingTarget?.featureIndex === featureIndex && !linkingTarget?.customGeometry;
    if (!forceOpen && sameTarget) {
      setLinkingTarget(null);
      return;
    }
    const targetFeat = featureIndex !== undefined ? layer.data.features[featureIndex] : undefined;
    const defaultLabel = targetFeat
      ? extractFeatureDisplayName(targetFeat, layer.label, featureIndex!, layer.data.features.length)
      : layer.label;
    const estMu = targetFeat
      ? computeGeometryAreaMu(targetFeat.geometry)
      : computeFeatureCollectionAreaMu(layer.data.features);
    setLinkingTarget({ layerId: layer.id, featureIndex });
    setLinkMode('new');
    setLinkBoundaryName(defaultLabel);
    setLinkPlotName(defaultLabel);
    setLinkPlotArea(estMu !== null ? String(estMu) : '');
    setLinkError(null);
    loadAvailablePlots();
  };

  useEffect(() => {
    if (!isOpen || !initialLinkTarget) return;
    if (initialLinkTarget.customGeometry) {
      const { name, areaMu } = initialLinkTarget.customGeometry;
      setLinkingTarget(initialLinkTarget);
      setLinkMode('new');
      setLinkBoundaryName(name);
      setLinkPlotName(name);
      setLinkPlotArea(areaMu !== null && areaMu !== undefined ? String(areaMu) : '');
      setLinkError(null);
      loadAvailablePlots();
      onConsumeInitialLink?.();
      return;
    }
    const target = vectorLayers.find((l) => l.id === initialLinkTarget.layerId);
    if (target) {
      openLinkPanel(target, true, initialLinkTarget.featureIndex);
    }
    onConsumeInitialLink?.();
  }, [isOpen, initialLinkTarget]);

  const submitFeaturesLink = async (
    features: Feature[],
    defaultLabel: string,
    source: string,
    approximate: boolean,
    afterSave?: () => { restoredFeature?: RemovedMapFeature; restoredLayer?: MapLayer } | void,
  ) => {
    setLinkSaving(true);
    setLinkError(null);
    const boundaryName = linkBoundaryName.trim() || defaultLabel;
    try {
      let targetPlotId = linkTargetPlotId;
      let targetPlotName = availablePlots.find((p) => p.id === linkTargetPlotId)?.name ?? boundaryName;

      if (linkMode === 'new') {
        const cleanName = linkPlotName.trim();
        if (!cleanName) throw new Error('请输入新地块名称。');
        let parsedArea: number | null = null;
        if (linkPlotArea.trim()) {
          const val = Number(linkPlotArea.trim());
          if (!Number.isFinite(val) || val <= 0) throw new Error('面积须为正数。');
          parsedArea = val;
        }
        const created = await apiRequest<{ id: string; name: string }>('/api/agri/plots', {
          method: 'POST',
          body: JSON.stringify({
            name: cleanName,
            area_mu: parsedArea,
          }),
        });
        targetPlotId = created.id;
        targetPlotName = created.name;
      } else {
        if (!targetPlotId) throw new Error('请选择要关联的农场/地块。');
      }

      const preparedFeatures: Feature[] = features.map((f, idx) => ({
        type: 'Feature',
        ...(f.id !== undefined ? { id: f.id } : {}),
        properties: {
          ...(f.properties ?? {}),
          name:
            features.length === 1
              ? boundaryName
              : extractFeatureDisplayName(f, boundaryName, idx, features.length),
        },
        geometry: f.geometry,
      }));

      const plan = await apiRequest<{
        plan_id: string;
        digest: string;
        can_commit: boolean;
        requires_warning_ack?: boolean;
        blocking_reasons?: string[];
        operations_count?: number;
        warnings?: Array<{ code: string; message: string }>;
        diff_summary?: {
          raw_sum_mu?: number;
          sliver_quarantined_count?: number;
          batch_overlaps?: { pairs?: unknown[] };
        };
      }>(`/api/agri/plots/${encodeURIComponent(targetPlotId)}/parcels/import-preview`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: sid,
          features: preparedFeatures,
          source_name: boundaryName,
          default_status: 'candidate',
          coord_source_grade: approximate
            ? 'gcj02_approx_sketch'
            : (source === 'map_draw' ? 'web_wgs84_edit' : 'survey_wgs84'),
        }),
      });

      // Clean plan without blocking/warning -> commit directly (single or multi-feature); show confirmation card only when warnings/conflicts exist
      if (plan.can_commit && !plan.requires_warning_ack) {
        const commitRes = await apiRequest<{ commit_id?: string; receipt?: { commit_id?: string } }>(
          `/api/agri/plots/${encodeURIComponent(targetPlotId)}/parcels/commit`,
          {
            method: 'POST',
            body: JSON.stringify({
              session_id: sid,
              plan_id: plan.plan_id,
              digest: plan.digest,
              acknowledge_warnings: true,
            }),
          },
        );
        if (linkMode === 'existing' && linkApplyArea && plan.diff_summary?.raw_sum_mu) {
          await apiRequest(`/api/agri/plots/${encodeURIComponent(targetPlotId)}`, {
            method: 'PATCH',
            body: JSON.stringify({ area_mu: plan.diff_summary.raw_sum_mu }),
          });
        }
        const undoMeta = afterSave?.() ?? undefined;
        const cid = commitRes?.commit_id ?? commitRes?.receipt?.commit_id;
        if (cid) {
          onAgriCommit?.({
            commitId: cid,
            label: `关联 ${preparedFeatures.length} 块边界到「${targetPlotName}」`,
            plotId: targetPlotId,
            ...(undoMeta?.restoredFeature ? { restoredFeature: undoMeta.restoredFeature } : {}),
            ...(undoMeta?.restoredLayer ? { restoredLayer: undoMeta.restoredLayer } : {}),
          });
        }
        setLinkingTarget(null);
        setStagedPlan(null);
        useWorkbenchStore.getState().bumpAgriDataVersion();
        onRefreshAgriPlots?.();
      } else {
        setStagedPlan({
          plotId: targetPlotId,
          plotName: targetPlotName,
          planId: plan.plan_id,
          digest: plan.digest,
          canCommit: plan.can_commit,
          requiresWarningAck: Boolean(plan.requires_warning_ack),
          blockingReasons: plan.blocking_reasons ?? [],
          operationsCount: plan.operations_count ?? preparedFeatures.length,
          rawSumMu: plan.diff_summary?.raw_sum_mu,
          sliverCount: plan.diff_summary?.sliver_quarantined_count,
          overlapPairsCount: plan.diff_summary?.batch_overlaps?.pairs?.length ?? 0,
          warningsCount: plan.warnings?.length ?? 0,
          afterCommit: () => {
            const undoMeta = afterSave?.() ?? undefined;
            setLinkingTarget(null);
            setExtractingTileId(null);
            return undoMeta;
          },
        });
      }
    } catch (cause) {
      setLinkError(cause instanceof Error ? cause.message : '关联地块失败。');
    } finally {
      setLinkSaving(false);
    }
  };

  const confirmStagedPlanCommit = async () => {
    if (!stagedPlan) return;
    setLinkSaving(true);
    setLinkError(null);
    try {
      const commitRes = await apiRequest<{ commit_id?: string; receipt?: { commit_id?: string } }>(
        `/api/agri/plots/${encodeURIComponent(stagedPlan.plotId)}/parcels/commit`,
        {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            plan_id: stagedPlan.planId,
            digest: stagedPlan.digest,
            acknowledge_warnings: true,
          }),
        },
      );
      if (linkApplyArea && stagedPlan.rawSumMu) {
        await apiRequest(`/api/agri/plots/${encodeURIComponent(stagedPlan.plotId)}`, {
          method: 'PATCH',
          body: JSON.stringify({ area_mu: stagedPlan.rawSumMu }),
        });
      }
      const undoMeta = stagedPlan.afterCommit?.() ?? undefined;
      const cid = commitRes?.commit_id ?? commitRes?.receipt?.commit_id;
      if (cid) {
        onAgriCommit?.({
          commitId: cid,
          label: `关联边界到「${stagedPlan.plotName}」`,
          plotId: stagedPlan.plotId,
          ...(undoMeta?.restoredFeature ? { restoredFeature: undoMeta.restoredFeature } : {}),
          ...(undoMeta?.restoredLayer ? { restoredLayer: undoMeta.restoredLayer } : {}),
        });
      }
      setStagedPlan(null);
      useWorkbenchStore.getState().bumpAgriDataVersion();
      onRefreshAgriPlots?.();
    } catch (cause) {
      setLinkError(cause instanceof Error ? cause.message : '确认关联失败。');
    } finally {
      setLinkSaving(false);
    }
  };

  const submitExtractVectorTileToPlan = async (tileLayer: MapVectorTileLayer) => {
    setLinkSaving(true);
    setLinkError(null);
    try {
      let targetPlotId = linkTargetPlotId;
      let targetPlotName = availablePlots.find((p) => p.id === linkTargetPlotId)?.name ?? tileLayer.label;
      if (linkMode === 'new') {
        const cleanName = linkPlotName.trim() || tileLayer.filterValue || tileLayer.label;
        const created = await apiRequest<{ id: string; name: string }>('/api/agri/plots', {
          method: 'POST',
          body: JSON.stringify({
            name: cleanName,
            area_mu: linkPlotArea.trim() ? Number(linkPlotArea.trim()) : null,
          }),
        });
        targetPlotId = created.id;
        targetPlotName = created.name;
      } else if (!targetPlotId) {
        throw new Error('请选择目标农场/地块。');
      }

      const plan = await apiRequest<{
        plan_id: string;
        digest: string;
        can_commit: boolean;
        requires_warning_ack?: boolean;
        blocking_reasons?: string[];
        operations_count?: number;
        warnings?: Array<{ code: string; message: string }>;
        diff_summary?: {
          raw_sum_mu?: number;
          sliver_quarantined_count?: number;
          batch_overlaps?: { pairs?: unknown[] };
        };
      }>(`/api/vector-tiles/${encodeURIComponent(tileLayer.tileId)}/extract-to-plan`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: sid,
          plot_id: targetPlotId,
          filter_field: tileLayer.filterField ?? null,
          filter_value: tileLayer.filterValue ?? null,
          default_status: 'candidate',
          coord_source_grade: 'survey_wgs84',
        }),
      });

      setStagedPlan({
        plotId: targetPlotId,
        plotName: targetPlotName,
        planId: plan.plan_id,
        digest: plan.digest,
        canCommit: plan.can_commit,
        requiresWarningAck: Boolean(plan.requires_warning_ack),
        blockingReasons: plan.blocking_reasons ?? [],
        operationsCount: plan.operations_count ?? 0,
        rawSumMu: plan.diff_summary?.raw_sum_mu,
        sliverCount: plan.diff_summary?.sliver_quarantined_count,
        overlapPairsCount: plan.diff_summary?.batch_overlaps?.pairs?.length ?? 0,
        warningsCount: plan.warnings?.length ?? 0,
        afterCommit: () => setExtractingTileId(null),
      });
    } catch (cause) {
      setLinkError(cause instanceof Error ? cause.message : '从大底图提取图斑失败。');
    } finally {
      setLinkSaving(false);
    }
  };

  const submitGeometryLink = async (
    geom: Geometry,
    defaultLabel: string,
    source: string,
    approximate: boolean,
    afterSave?: () => void,
  ) => {
    await submitFeaturesLink(
      [{ type: 'Feature', properties: { name: defaultLabel }, geometry: geom }],
      defaultLabel,
      source,
      approximate,
      afterSave,
    );
  };

  const submitLinkLayer = async (layer: MapLayer) => {
    let targetFeatures: Feature[];
    if (linkingTarget?.layerId === layer.id && linkingTarget.featureIndex !== undefined) {
      const f = layer.data.features[linkingTarget.featureIndex];
      targetFeatures = f ? [f] : [];
    } else {
      // Full-feature preservation: NEVER stitch multiple parcels into an anonymous MultiPolygon!
      targetFeatures = layer.data.features.filter(
        (f) => f.geometry?.type === 'Polygon' || f.geometry?.type === 'MultiPolygon',
      );
      if (targetFeatures.length !== layer.data.features.length) {
        setLinkError('该图层包含点/线等非面要素，请在地图上选中多边形后再入库。');
        return;
      }
    }
    if (!targetFeatures.length) {
      setLinkError('该图层没有可用的多边形田块要素。');
      return;
    }
    const singleIndex =
      linkingTarget?.layerId === layer.id && linkingTarget.featureIndex !== undefined
        ? linkingTarget.featureIndex
        : undefined;
    await submitFeaturesLink(
      targetFeatures,
      layer.label,
      layer.id.startsWith('draw_') ? 'map_draw' : 'vector_import',
      Boolean(layer.coordinateApproximate),
      () => {
        if (layer.id.startsWith('draw_')) {
          if (singleIndex !== undefined && layer.data.features.length > 1) {
            const removed = useMapStore.getState().removeFeature(sid, `${layer.id}:${singleIndex}`);
            return removed ? { restoredFeature: removed } : undefined;
          }
          const snapshotLayer = structuredClone(layer);
          useMapStore.getState().removeLayer(sid, layer.id);
          return { restoredLayer: snapshotLayer };
        }
        return undefined;
      },
    );
  };

  const handleUnbindAgriPlot = async (layer: MapLayer) => {
    setLinkError(null);
    const plotId = extractAgriPlotId(layer);
    const geometryId = layer.agriGeometryId;
    try {
      const targetUrl = geometryId
        ? `/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(geometryId)}`
        : `/api/agri/plots/${encodeURIComponent(plotId)}/parcels`;
      const res = await apiRequest<{ receipt?: { commit_id?: string } }>(targetUrl, {
        method: 'DELETE',
        body: JSON.stringify({ session_id: sid, acknowledge_warnings: true }),
      });
      const beforeIds = new Set((useMapStore.getState().sessions[sid]?.layers ?? []).map((l) => l.id));
      useMapStore.getState().detachAgriLayers(sid, plotId, geometryId);
      const addedIds = (useMapStore.getState().sessions[sid]?.layers ?? [])
        .map((l) => l.id)
        .filter((id) => !beforeIds.has(id));
      onAgriCommit?.({
        commitId: res?.receipt?.commit_id,
        label: `解除「${layer.label}」边界关联`,
        plotId,
        detachedLayerIds: addedIds,
      });
      useWorkbenchStore.getState().bumpAgriDataVersion();
      onRefreshAgriPlots?.();
    } catch (cause) {
      setLinkError(cause instanceof Error ? cause.message : '解除关联失败，请重试。');
    }
  };

  const handleDeleteAgriBoundary = async (layer: MapLayer) => {
    if (onDeleteAgriLayer) {
      await onDeleteAgriLayer(layer.id);
      return;
    }
    setLinkError(null);
    const plotId = extractAgriPlotId(layer);
    try {
      const targetUrl = layer.agriGeometryId
        ? `/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(layer.agriGeometryId)}`
        : `/api/agri/plots/${encodeURIComponent(plotId)}/parcels`;
      const res = await apiRequest<{ receipt?: { commit_id?: string } }>(targetUrl, {
        method: 'DELETE',
        body: JSON.stringify({ session_id: sid, acknowledge_warnings: true }),
      });
      useMapStore.getState().removeLayer(sid, layer.id);
      onAgriCommit?.({
        commitId: res?.receipt?.commit_id,
        label: `清空「${layer.label}」边界`,
        plotId,
      });
      useWorkbenchStore.getState().bumpAgriDataVersion();
      onRefreshAgriPlots?.();
    } catch (cause) {
      setLinkError(cause instanceof Error ? cause.message : '清空边界失败，请重试。');
    }
  };

  const handleRenameLayerSubmit = async (layer: MapLayer) => {
    const clean = renameDraft.trim();
    if (!clean) return;
    if (isAgriLayerId(layer.id)) {
      const plotId = extractAgriPlotId(layer);
      setLinkSaving(true);
      setLinkError(null);
      try {
        if (layer.agriGeometryId) {
          await apiRequest(
            `/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(layer.agriGeometryId)}`,
            { method: 'PATCH', body: JSON.stringify({ name: clean }) },
          );
        } else {
          await apiRequest(`/api/agri/plots/${encodeURIComponent(plotId)}`, {
            method: 'PATCH',
            body: JSON.stringify({ name: clean }),
          });
        }
        setRenamingLayerId(null);
        useWorkbenchStore.getState().bumpAgriDataVersion();
        onRefreshAgriPlots?.();
      } catch (cause) {
        setLinkError(cause instanceof Error ? cause.message : '重命名失败，请重试。');
      } finally {
        setLinkSaving(false);
      }
      return;
    }
    useMapStore.getState().renameLayer(sid, layer.id, clean);
    setRenamingLayerId(null);
  };

  const renderLinkSubform = (estMu: number | null, onSubmit: () => void, heading?: string) => {
    const selectedPlot = availablePlots.find((p) => p.id === linkTargetPlotId);
    return (
      <div className="space-y-2 rounded-lg border border-dashed border-border bg-card p-2 text-[11px]">
        {heading && <div className="font-medium text-foreground">{heading}</div>}
        <Input
          aria-label="地块边界名称"
          className="h-7 text-xs"
          placeholder="地图边界名称（如：东1号田）"
          value={linkBoundaryName}
          onChange={(e) => setLinkBoundaryName(e.target.value)}
        />
        <div className="flex gap-1">
          <Button
            type="button"
            size="sm"
            variant={linkMode === 'existing' ? 'default' : 'outline'}
            className="h-6 flex-1 px-2 text-[11px]"
            disabled={availablePlots.length === 0}
            onClick={() => setLinkMode('existing')}
          >
            追加到已有地块
          </Button>
          <Button
            type="button"
            size="sm"
            variant={linkMode === 'new' ? 'default' : 'outline'}
            className="h-6 flex-1 px-2 text-[11px]"
            onClick={() => setLinkMode('new')}
          >
            新建地块
          </Button>
        </div>

        {linkMode === 'new' ? (
          <div className="space-y-1.5">
            <Input
              aria-label="关联新地块名称"
              className="h-7 text-xs"
              placeholder="地块名称"
              value={linkPlotName}
              onChange={(e) => setLinkPlotName(e.target.value)}
            />
            <Input
              type="number"
              step="any"
              min="0"
              aria-label="关联新地块面积"
              className="h-7 text-xs"
              placeholder="面积（亩，选填）"
              value={linkPlotArea}
              onChange={(e) => setLinkPlotArea(e.target.value)}
            />
          </div>
        ) : (
          <div className="space-y-1.5">
            <Select
              value={linkTargetPlotId}
              onValueChange={(nextId) => {
                setLinkTargetPlotId(nextId);
                const nextPlot = availablePlots.find((p) => p.id === nextId);
                setLinkApplyArea(nextPlot ? nextPlot.area_mu === null : false);
              }}
            >
              <SelectTrigger aria-label="选择已有地块" size="sm" className="h-7 w-full text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {availablePlots.map((p) => (
                  <SelectItem key={p.id} value={p.id}>
                    {p.name}{p.geometry_count ? `（已关联 ${p.geometry_count} 块）` : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {estMu !== null && (
              <label className="flex cursor-pointer items-center gap-1.5 text-muted-foreground">
                <input
                  type="checkbox"
                  checked={linkApplyArea}
                  onChange={(e) => setLinkApplyArea(e.target.checked)}
                />
                <span>
                  同步更新地块面积
                  {selectedPlot?.area_mu != null ? `（原 ${selectedPlot.area_mu} 亩）` : ''}
                </span>
              </label>
            )}
          </div>
        )}

        {stagedPlan ? (
          <div className="space-y-1.5 rounded border border-ochre/35 bg-ochre/8 p-2 text-xs">
            <div className="font-semibold text-foreground">
              边界提示 · {stagedPlan.plotName}
            </div>
            <div className="grid grid-cols-2 gap-1 text-[11px] tabular-nums text-foreground/90">
              <span>田块数量：{stagedPlan.operationsCount} 块</span>
              <span>测算面积：{stagedPlan.rawSumMu ?? '—'} 亩</span>
              {(stagedPlan.sliverCount ?? 0) > 0 && <span>忽略碎面：{stagedPlan.sliverCount} 块</span>}
              {(stagedPlan.overlapPairsCount ?? 0) > 0 && <span>边界重叠：{stagedPlan.overlapPairsCount} 处</span>}
            </div>
            {stagedPlan.blockingReasons.length > 0 && (
              <p className="text-[11px] text-destructive">{stagedPlan.blockingReasons.join('；')}</p>
            )}
            {linkError && <p className="text-destructive">{linkError}</p>}
            <div className="flex justify-end gap-1.5 pt-1">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 px-2 text-[11px]"
                disabled={linkSaving}
                onClick={() => setStagedPlan(null)}
              >
                返回重选
              </Button>
              <Button
                type="button"
                size="sm"
                className="h-6 px-2.5 text-[11px]"
                disabled={linkSaving || !stagedPlan.canCommit}
                onClick={() => void confirmStagedPlanCommit()}
              >
                {linkSaving ? '关联中…' : '确认关联'}
              </Button>
            </div>
          </div>
        ) : (
          <>
            {linkError && <p className="text-destructive">{linkError}</p>}
            <div className="flex justify-end gap-1.5">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 px-2 text-[11px]"
                disabled={linkSaving}
                onClick={() => {
                  setLinkingTarget(null);
                  setExtractingTileId(null);
                }}
              >
                取消
              </Button>
              <Button
                type="button"
                size="sm"
                className="h-6 px-2.5 text-[11px]"
                disabled={linkSaving}
                onClick={onSubmit}
              >
                {linkSaving ? '关联中…' : '确认关联'}
              </Button>
            </div>
          </>
        )}
      </div>
    );
  };

  const renderVectorLayerCard = (layer: MapLayer) => {
    const estMu = computeFeatureCollectionAreaMu(layer.data.features);
    const isLinking = linkingLayerId === layer.id && !linkingTarget?.customGeometry;
    const isRenaming = renamingLayerId === layer.id;
    const isUploaded = !isAgriLayerId(layer.id) && !layer.id.startsWith('draw_');
    const styleFields = isUploaded ? extractLayerFields(layer.data) : [];

    return (
      <div
        key={layer.id}
        className="space-y-2 rounded-lg border border-border/75 bg-background/70 p-2 transition-colors hover:border-foreground/25 hover:bg-background"
      >
        <div className="flex items-center justify-between gap-1">
          <div className="flex min-w-0 flex-1 items-center gap-1.5">
            <Button
              size="icon"
              variant="ghost"
              className={`h-6 w-6 shrink-0 rounded-md ${layer.visible ? 'text-foreground' : 'text-muted-foreground/50'}`}
              onClick={() => useMapStore.getState().setLayerVisible(sid, layer.id, !layer.visible)}
              aria-label={layer.visible ? `隐藏图层 ${layer.label}` : `显示图层 ${layer.label}`}
            >
              {layer.visible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
            </Button>
            <span
              className="h-2.5 w-2.5 shrink-0 rounded-full border border-black/15"
              style={{ backgroundColor: isUploaded ? resolveLayerColor(uploadedVectorLayers, layer.id) : (layer.color ?? '#059669') }}
              aria-hidden="true"
            />
            {isRenaming ? (
              <div className="flex min-w-0 flex-1 items-center gap-1">
                <Input
                  aria-label={`重命名输入框 ${layer.label}`}
                  className="h-6 flex-1 text-xs"
                  value={renameDraft}
                  onChange={(e) => setRenameDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') { e.preventDefault(); void handleRenameLayerSubmit(layer); }
                    else if (e.key === 'Escape') setRenamingLayerId(null);
                  }}
                />
                <Button size="icon" variant="ghost" className="h-6 w-6 shrink-0 text-emerald-700" aria-label="确认重命名图层" onClick={() => void handleRenameLayerSubmit(layer)}>
                  <Check className="h-3.5 w-3.5" />
                </Button>
                <Button size="icon" variant="ghost" className="h-6 w-6 shrink-0 text-muted-foreground" aria-label="取消重命名图层" onClick={() => setRenamingLayerId(null)}>
                  <X className="h-3.5 w-3.5" />
                </Button>
              </div>
            ) : (
              <button
                type="button"
                className="min-w-0 flex-1 text-left"
                onClick={() => handleFocusVector(layer.id)}
              >
                <div className="truncate font-medium text-foreground" title={layer.label}>
                  {layer.label}
                </div>
                <div className="truncate text-[11px] text-muted-foreground">
                  {layer.data.features.length > 1
                    ? (estMu !== null ? `共约 ${estMu} 亩 · ${layer.data.features.length} 要素` : `${layer.data.features.length} 个要素`)
                    : (estMu !== null ? `约 ${estMu} 亩` : `${layer.data.features.length} 个要素`)}
                </div>
              </button>
            )}
          </div>
          {!isRenaming && (
            <div className="flex shrink-0 items-center gap-0.5">
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant={isLinking ? 'secondary' : 'ghost'}
                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-emerald-700"
                    onClick={() => openLinkPanel(layer)}
                    aria-label={`关联农事地块 ${layer.label}`}
                  >
                    <Link2 className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">关联到农事地块</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                    onClick={() => { setRenamingLayerId(layer.id); setRenameDraft(layer.label); }}
                    aria-label={`重命名图层 ${layer.label}`}
                  >
                    <Pencil className="h-3 w-3" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">重命名</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                    onClick={() => handleFocusVector(layer.id)}
                    aria-label={`定位到图层 ${layer.label}`}
                  >
                    <Locate className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">定位查看</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                    onClick={() => exportLayersGroup([layer], layer.label, 'geojson')}
                    aria-label={`下载图层 ${layer.label}`}
                  >
                    <Download className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">下载 GeoJSON</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-destructive"
                    onClick={() => useMapStore.getState().removeLayer(sid, layer.id)}
                    aria-label={`移除图层 ${layer.label}`}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">移除</TooltipContent>
              </Tooltip>
            </div>
          )}
        </div>

        {isUploaded && styleFields.length > 0 && (
          <div className="flex items-center justify-between gap-2 border-t border-border/40 px-1 pt-1.5 text-[11px]">
            <span className="shrink-0 text-muted-foreground">按属性着色</span>
            <Select
              value={layer.styleField || '__none__'}
              onValueChange={(value) => useMapStore.getState().setLayerStyle(sid, layer.id, value === '__none__' ? null : value)}
            >
              <SelectTrigger aria-label={`${layer.label} 着色字段`} size="sm" className="h-6 max-w-40 px-2 text-[11px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="__none__">默认单色</SelectItem>
                {styleFields.map((field) => (
                  <SelectItem key={field.name} value={field.name}>
                    {field.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}

        {isLinking && renderLinkSubform(estMu, () => void submitLinkLayer(layer))}
      </div>
    );
  };

  const renderVectorTileLayerCard = (tileLayer: MapVectorTileLayer) => {
    const isCustomLinking = Boolean(linkingTarget?.customGeometry && linkingLayerId === tileLayer.id);
    const catFields = (tileLayer.fields ?? []).filter((f) => f.kind === 'categorical' && (f.legend ?? []).length > 0);
    const activeCatFieldObj =
      catFields.find((f) => f.name === tileLayer.styleField) ??
      catFields.find((f) => f.name === tileLayer.filterField) ??
      catFields[0] ??
      null;
    const statsExpanded = Boolean(tileStatsOpen[tileLayer.id]);
    const cachedStats = tileStatsData[tileLayer.id];
    const searchResult = tileSearchData[tileLayer.id];

    const toggleStats = async () => {
      if (!activeCatFieldObj) return;
      const nextOpen = !statsExpanded;
      setTileStatsOpen((prev) => ({ ...prev, [tileLayer.id]: nextOpen }));
      if (!nextOpen) return;
      if (cachedStats && cachedStats.field === activeCatFieldObj.name) return;
      setTileStatsLoading((prev) => ({ ...prev, [tileLayer.id]: true }));
      try {
        const raw = await apiRequest<unknown>(
          `/api/vector-tiles/${encodeURIComponent(tileLayer.tileId)}/stats?field=${encodeURIComponent(activeCatFieldObj.name)}`,
        );
        const parsed = parseVectorFieldStats(raw);
        setTileStatsData((prev) => ({ ...prev, [tileLayer.id]: { field: activeCatFieldObj.name, stats: parsed } }));
      } catch {
        // Ignore transient stats load errors in compact panel
      } finally {
        setTileStatsLoading((prev) => ({ ...prev, [tileLayer.id]: false }));
      }
    };

    const runTileSearch = async () => {
      const q = (tileSearchQuery[tileLayer.id] ?? '').trim();
      if (!q) {
        setTileSearchData((prev) => {
          const copy = { ...prev };
          delete copy[tileLayer.id];
          return copy;
        });
        return;
      }
      setTileSearchLoading((prev) => ({ ...prev, [tileLayer.id]: true }));
      try {
        const raw = await apiRequest<unknown>(
          `/api/vector-tiles/${encodeURIComponent(tileLayer.tileId)}/search?q=${encodeURIComponent(q)}&limit=10`,
        );
        const parsed = parseVectorSearchResult(raw);
        setTileSearchData((prev) => ({ ...prev, [tileLayer.id]: parsed }));
      } catch {
        // Ignore transient search errors
      } finally {
        setTileSearchLoading((prev) => ({ ...prev, [tileLayer.id]: false }));
      }
    };

    const locateSearchHit = async (item: VectorSearchItem) => {
      const bounds = item.bounds_wgs84;
      if (bounds.length === 4) {
        const cx = (bounds[0] + bounds[2]) * 0.5;
        const cy = (bounds[1] + bounds[3]) * 0.5;
        const focused = computeBoundsCenterAndZoom([bounds[0], bounds[1], bounds[2], bounds[3]]);
        if (focused) {
          useMapStore.getState().focus(sid, focused.center[0], focused.center[1], Math.max(focused.zoom, 14));
        } else {
          useMapStore.getState().focus(sid, cy, cx, 15);
        }
        try {
          const qs = new URLSearchParams({ longitude: String(cx), latitude: String(cy), zoom: '16' });
          const sep = tileLayer.pointUrl.includes('?') ? '&' : '?';
          const pt = parseVectorPoint(await apiRequest<unknown>(`${tileLayer.pointUrl}${sep}${qs}`));
          if (pt.found) {
            const props = (pt.properties as Record<string, unknown> | undefined) ?? item.properties ?? {};
            useMapStore.getState().setIdentifiedTileFeature(sid, {
              layerId: tileLayer.id,
              layerLabel: tileLayer.label,
              tileId: tileLayer.tileId,
              fid: pt.fid ?? item.fid,
              label: pt.label || item.label || extractIdentifiedFeatureName(props, item.fid),
              properties: props,
              areaMu: pt.area_mu ?? item.area_mu ?? null,
              geometry: (pt.geometry as unknown as Geometry | null) ?? null,
              longitude: cx,
              latitude: cy,
            });
            return;
          }
        } catch {
          // Fallback below when bbox midpoint is outside concave polygon
        }
        useMapStore.getState().setIdentifiedTileFeature(sid, {
          layerId: tileLayer.id,
          layerLabel: tileLayer.label,
          tileId: tileLayer.tileId,
          fid: item.fid,
          label: item.label || extractIdentifiedFeatureName(item.properties, item.fid),
          properties: (item.properties as Record<string, unknown>) ?? {},
          areaMu: item.area_mu ?? null,
          geometry: null,
          longitude: cx,
          latitude: cy,
        });
      }
    };

    return (
      <div
        key={tileLayer.id}
        className="space-y-1.5 rounded-lg border border-border/75 bg-background/70 p-2 transition-colors hover:border-foreground/25 hover:bg-background"
      >
        <div className="flex items-center justify-between gap-1">
          <div className="flex min-w-0 flex-1 items-center gap-1.5">
            <Button
              size="icon"
              variant="ghost"
              className={`h-6 w-6 shrink-0 rounded-md ${tileLayer.visible ? 'text-foreground' : 'text-muted-foreground/50'}`}
              onClick={() => useMapStore.getState().setVectorTileVisible(sid, tileLayer.id, !tileLayer.visible)}
              aria-label={tileLayer.visible ? `隐藏瓦片图层 ${tileLayer.label}` : `显示瓦片图层 ${tileLayer.label}`}
            >
              {tileLayer.visible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
            </Button>
            <span
              className="h-2.5 w-2.5 shrink-0 rounded-full border border-black/15"
              style={{ backgroundColor: tileLayer.color ?? '#2563eb' }}
              aria-hidden="true"
            />
            <button
              type="button"
              className="min-w-0 flex-1 text-left"
              onClick={() => handleZoomToVectorTile(tileLayer.id)}
            >
              <div className="flex items-center gap-1.5">
                <span className="truncate font-medium text-foreground" title={tileLayer.label}>
                  {tileLayer.label}
                </span>
                <span className="shrink-0 rounded bg-primary/10 px-1 py-0.5 text-[10px] font-medium text-foreground">
                  瓦片
                </span>
              </div>
              <div className="truncate text-[11px] text-muted-foreground">
                {tileLayer.featureCount.toLocaleString()} 个要素
              </div>
            </button>
          </div>
          <div className="flex shrink-0 items-center gap-0.5">
            {tileLayer.bounds && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                    onClick={() => handleZoomToVectorTile(tileLayer.id)}
                    aria-label={`定位到瓦片图层 ${tileLayer.label}`}
                  >
                    <Locate className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">定位范围</TooltipContent>
              </Tooltip>
            )}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  size="icon"
                  variant="ghost"
                  className="h-6 w-6 rounded-md text-muted-foreground hover:text-destructive"
                  onClick={() => useMapStore.getState().removeVectorTileLayer(sid, tileLayer.id)}
                  aria-label={`移除瓦片图层 ${tileLayer.label}`}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">移除</TooltipContent>
            </Tooltip>
          </div>
        </div>

        <div className="flex items-center gap-2 border-t border-border/40 px-1 pt-1.5">
          <SlidersHorizontal className="h-3 w-3 shrink-0 text-muted-foreground" />
          <span className="w-10 shrink-0 text-[11px] text-muted-foreground">透明度</span>
          <input
            type="range"
            min="0"
            max="100"
            value={Math.round((tileLayer.opacity ?? 1) * 100)}
            onChange={(e) =>
              useMapStore.getState().setVectorTileOpacity(sid, tileLayer.id, Number(e.target.value) / 100)
            }
            className="h-1.5 flex-1 cursor-pointer accent-primary"
            aria-label={`${tileLayer.label} 不透明度滑块`}
          />
          <span className="w-7 text-right font-mono text-[11px] text-muted-foreground">
            {Math.round((tileLayer.opacity ?? 1) * 100)}%
          </span>
        </div>

        {tileLayer.fields.length > 0 && (
          <div className="flex items-center justify-between gap-2 border-t border-border/40 px-1 pt-1.5 text-[11px]">
            <span className="shrink-0 text-muted-foreground">按属性着色</span>
            <Select
              value={tileLayer.styleField || '__none__'}
              onValueChange={(value) => useMapStore.getState().setVectorTileStyle(sid, tileLayer.id, value === '__none__' ? null : value)}
            >
              <SelectTrigger aria-label={`${tileLayer.label} 着色字段`} size="sm" className="h-6 max-w-40 px-2 text-[11px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="__none__">默认单色</SelectItem>
                {tileLayer.fields.map((field) => (
                  <SelectItem key={field.name} value={field.name}>
                    {field.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}

        <div className="flex items-center justify-between gap-2 border-t border-border/40 px-1 pt-1.5 text-[11px]">
          <span className="shrink-0 text-muted-foreground">
            文字标注 <span className="text-[10px] opacity-75">Z≥{tileLayer.labelMinZoom ?? 13}</span>
          </span>
          <Select
            value={tileLayer.labelField || '__none__'}
            onValueChange={(value) => useMapStore.getState().setVectorTileLabel(sid, tileLayer.id, value === '__none__' ? null : value)}
          >
            <SelectTrigger aria-label={`${tileLayer.label} 标注字段`} size="sm" className="h-6 max-w-40 px-2 text-[11px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__none__">关闭</SelectItem>
              <SelectItem value="__default__">默认标注{tileLayer.defaultLabelField ? ` (${tileLayer.defaultLabelField})` : ''}</SelectItem>
              {tileLayer.fields.map((field) => (
                <SelectItem key={field.name} value={field.name}>
                  {field.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        {activeCatFieldObj && (
          <div className="space-y-1.5 border-t border-border/40 px-1 pt-1.5 text-[11px]">
            <div className="flex items-center justify-between gap-1.5">
              <div className="flex min-w-0 flex-1 items-center justify-between gap-1.5">
                <span className="shrink-0 text-muted-foreground">筛选({activeCatFieldObj.name})</span>
                <Select
                  value={tileLayer.filterField === activeCatFieldObj.name ? (tileLayer.filterValue || '__none__') : '__none__'}
                  onValueChange={(val) => {
                    const realVal = val === '__none__' ? '' : val;
                    useMapStore.getState().setVectorTileFilter(
                      sid,
                      tileLayer.id,
                      realVal ? activeCatFieldObj.name : null,
                      realVal || null,
                    );
                  }}
                >
                  <SelectTrigger aria-label={`${tileLayer.label} 筛选值`} size="sm" className="h-6 max-w-32 px-1.5 text-[11px]">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="__none__">全部</SelectItem>
                    {(activeCatFieldObj.legend ?? []).map((item) => (
                      <SelectItem key={item.label} value={item.label}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <Button
                type="button"
                size="sm"
                variant={statsExpanded ? 'secondary' : 'outline'}
                className="h-6 shrink-0 gap-1 px-1.5 text-[10px]"
                aria-expanded={statsExpanded}
                onClick={() => { void toggleStats(); }}
              >
                <BarChart3 className="h-3 w-3" />
                统计
              </Button>
            </div>

            {statsExpanded && (
              <div className="space-y-1 rounded border border-border/60 bg-muted/25 p-1.5">
                {tileStatsLoading[tileLayer.id] ? (
                  <p className="text-[10px] text-muted-foreground">正在统计…</p>
                ) : cachedStats && cachedStats.field === activeCatFieldObj.name ? (
                  <>
                    <div className="flex justify-between text-[10px] text-muted-foreground">
                      <span>总计 {cachedStats.stats.total_features.toLocaleString()} 个</span>
                      <span>约 {cachedStats.stats.total_area_mu.toLocaleString()} 亩</span>
                    </div>
                    <div className="max-h-32 space-y-1 overflow-y-auto">
                      {(cachedStats.stats.items ?? []).map((item) => {
                        const isFiltered =
                          tileLayer.filterField === activeCatFieldObj.name && tileLayer.filterValue === item.label;
                        return (
                          <button
                            key={item.label}
                            type="button"
                            className={`flex w-full items-center justify-between gap-1 rounded px-1 py-0.5 text-left transition-colors ${isFiltered ? 'bg-primary/15 font-semibold' : 'hover:bg-muted/60'}`}
                            onClick={() =>
                              useMapStore.getState().setVectorTileFilter(
                                sid,
                                tileLayer.id,
                                isFiltered ? null : activeCatFieldObj.name,
                                isFiltered ? null : item.label,
                              )
                            }
                          >
                            <span className="flex min-w-0 items-center gap-1">
                              <span className="h-2 w-2 shrink-0 rounded-sm" style={{ backgroundColor: item.color }} />
                              <span className="truncate">{item.label}</span>
                            </span>
                            <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                              {item.area_mu}亩 · {Math.round(item.share * 100)}%
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </>
                ) : null}
              </div>
            )}
          </div>
        )}

        <div className="space-y-1 border-t border-border/40 px-1 pt-1.5 text-[11px]">
          <div className="flex items-center gap-1">
            <Input
              aria-label={`搜索要素 ${tileLayer.label}`}
              className="h-6 flex-1 px-2 text-[11px]"
              placeholder="按名称或属性搜索定位…"
              value={tileSearchQuery[tileLayer.id] ?? ''}
              onChange={(e) => setTileSearchQuery((prev) => ({ ...prev, [tileLayer.id]: e.target.value }))}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  void runTileSearch();
                }
              }}
            />
            <Button
              type="button"
              size="icon"
              variant="outline"
              className="h-6 w-6 shrink-0"
              aria-label={`执行搜索 ${tileLayer.label}`}
              disabled={Boolean(tileSearchLoading[tileLayer.id])}
              onClick={() => { void runTileSearch(); }}
            >
              <Search className="h-3 w-3" />
            </Button>
          </div>
          {searchResult && (
            <div className="max-h-28 space-y-0.5 overflow-y-auto rounded border border-border/60 bg-muted/20 p-1">
              {(searchResult.items ?? []).length === 0 ? (
                <p className="px-1 py-0.5 text-[10px] text-muted-foreground">未找到匹配要素</p>
              ) : (
                (searchResult.items ?? []).map((item) => (
                  <button
                    key={item.fid}
                    type="button"
                    className="flex w-full items-center justify-between gap-1 rounded px-1.5 py-0.5 text-left text-[10px] hover:bg-muted/70"
                    onClick={() => { void locateSearchHit(item); }}
                  >
                    <span className="truncate font-medium text-foreground">{item.label}</span>
                    {item.area_mu !== null && item.area_mu !== undefined && (
                      <span className="shrink-0 text-muted-foreground">{item.area_mu}亩</span>
                    )}
                  </button>
                ))
              )}
            </div>
          )}
        </div>

        {((tileLayer.filterField && tileLayer.filterValue) || tileLayer.featureCount <= 5000) && (
          <div className="border-t border-border/40 px-1 pt-1.5">
            {extractingTileId === tileLayer.id ? (
              renderLinkSubform(
                null,
                () => void submitExtractVectorTileToPlan(tileLayer),
                tileLayer.filterField && tileLayer.filterValue
                  ? `提取筛选图斑入库（${tileLayer.filterField}=${tileLayer.filterValue}）`
                  : `提取全部 ${tileLayer.featureCount} 块图斑入库`,
              )
            ) : (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-6 w-full gap-1 text-[11px] text-emerald-700 hover:text-emerald-800 dark:text-emerald-400"
                onClick={() => {
                  setStagedPlan(null);
                  setLinkError(null);
                  setExtractingTileId(tileLayer.id);
                  const suggested = tileLayer.filterValue || tileLayer.label;
                  setLinkBoundaryName(suggested);
                  setLinkPlotName(suggested);
                  setLinkPlotArea('');
                  loadAvailablePlots();
                }}
              >
                <Sprout className="h-3 w-3" />
                {tileLayer.filterField && tileLayer.filterValue
                  ? `提取「${tileLayer.filterValue}」关联地块`
                  : '提取图斑关联地块'}
              </Button>
            )}
          </div>
        )}

        {isCustomLinking && linkingTarget?.customGeometry && renderLinkSubform(
          linkingTarget.customGeometry.areaMu ?? null,
          () => void submitGeometryLink(
            linkingTarget.customGeometry!.geometry,
            linkingTarget.customGeometry!.name,
            'vector_import',
            false,
          ),
          `关联识别要素：${linkingTarget.customGeometry.name}`,
        )}
      </div>
    );
  };

  if (!isOpen) return null;

  return (
    <TooltipProvider delayDuration={200}>
      <div
        className="absolute top-14 right-14 z-[1000] flex max-h-[calc(100%-5rem)] w-76 sm:w-80 flex-col overflow-hidden rounded-xl border border-border bg-card/95 text-xs text-foreground shadow-xl backdrop-blur animate-in fade-in zoom-in-95 duration-150"
        aria-label="图层管理面板"
      >
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border/70 bg-muted/40 px-3.5 py-2.5">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 font-serif text-sm font-bold">
              <Layers className="h-4 w-4 text-seal" />
              <span>图层管理</span>
              {totalCount > 0 && (
                <span className="ml-0.5 inline-flex items-center rounded-full bg-primary/10 px-1.5 py-0.5 font-sans text-[11px] font-semibold text-foreground">
                  {totalCount}
                </span>
              )}
            </div>
            <p className="mt-0.5 font-sans text-[10px] font-normal text-muted-foreground">
              画布图层跨对话保留 · 农事地块全局同步
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {hasTemporaryLayers && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-destructive"
                aria-label="清空临时图层"
                onClick={() => useMapStore.getState().clearTemporaryLayers()}
              >
                <Trash2 className="mr-0.5 h-3 w-3" />
                清空临时
              </Button>
            )}
            <Button
              size="icon"
              variant="ghost"
              className="h-6 w-6 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
              onClick={onClose}
              aria-label="关闭图层管理"
            >
              <X className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto divide-y divide-border/60">
          {totalCount === 0 ? (
            <div className="space-y-3 p-5 text-center">
              <div className="mx-auto flex h-9 w-9 items-center justify-center rounded-full bg-muted text-muted-foreground">
                <MapIcon className="h-4 w-4" />
              </div>
              <div className="space-y-1">
                <p className="font-medium text-foreground">当前还没有地图图层</p>
                <p className="text-[11px] leading-relaxed text-muted-foreground">
                  可绘制边界、上传矢量文件，或在“文件”页打开遥感影像。
                </p>
              </div>
              <div className="flex flex-wrap items-center justify-center gap-1.5 pt-1">
                {onStartDraw && (
                  <Button
                    type="button"
                    size="sm"
                    className="h-7 px-2.5 text-xs"
                    onClick={() => {
                      onClose();
                      onStartDraw();
                    }}
                  >
                    <PenTool className="mr-1 h-3 w-3" />
                    绘制地块
                  </Button>
                )}
                {onRequestUpload && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2.5 text-xs"
                    onClick={() => {
                      onRequestUpload();
                    }}
                  >
                    <Upload className="mr-1 h-3 w-3" />
                    上传矢量
                  </Button>
                )}
              </div>
            </div>
          ) : (
            <>
              {/* 农事地块边界 */}
              {agriPlotLayers.length > 0 && (
                <div className="space-y-2 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <span className="flex items-center gap-1.5 text-[11px] font-semibold text-muted-foreground">
                      <Sprout className="h-3.5 w-3.5 text-emerald-700 dark:text-emerald-400" />
                      农事地块 ({agriPlotLayers.length})
                    </span>
                    <div className="flex items-center gap-1">
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        className="h-5 gap-0.5 px-1.5 text-[10px] text-muted-foreground hover:text-foreground"
                        onClick={() => exportLayersGroup(agriPlotLayers, '农事地块合集', 'geojson')}
                      >
                        <Download className="h-2.5 w-2.5" />
                        GeoJSON
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        className="h-5 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                        onClick={() => exportLayersGroup(agriPlotLayers, '农事地块合集', 'kml')}
                      >
                        KML
                      </Button>
                    </div>
                  </div>
                  <div className="space-y-1.5">
                    {agriPlotLayers.map((layer) => {
                      const plotId = extractAgriPlotId(layer);
                      const displayMu = layer.agriMeta?.computed_area_mu ?? layer.agriMeta?.area_mu;
                      const isRenamingAgri = renamingLayerId === layer.id;
                      return (
                        <div
                          key={layer.id}
                          className="flex items-center justify-between gap-1 rounded-lg border border-agri/20 bg-agri/5 p-2 transition-colors hover:bg-agri/10"
                        >
                          <div className="flex min-w-0 flex-1 items-center gap-1.5">
                            <Button
                              size="icon"
                              variant="ghost"
                              className={`h-6 w-6 shrink-0 rounded-md ${layer.visible ? 'text-agri' : 'text-muted-foreground/50'}`}
                              onClick={() => useMapStore.getState().setLayerVisible(sid, layer.id, !layer.visible)}
                              aria-label={layer.visible ? `隐藏地块 ${layer.label}` : `显示地块 ${layer.label}`}
                            >
                              {layer.visible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
                            </Button>
                            {isRenamingAgri ? (
                              <div className="flex min-w-0 flex-1 items-center gap-1">
                                <Input
                                  aria-label={`重命名边界输入框 ${layer.label}`}
                                  className="h-6 flex-1 text-xs"
                                  value={renameDraft}
                                  onChange={(e) => setRenameDraft(e.target.value)}
                                  onKeyDown={(e) => {
                                    if (e.key === 'Enter') { e.preventDefault(); void handleRenameLayerSubmit(layer); }
                                    else if (e.key === 'Escape') setRenamingLayerId(null);
                                  }}
                                />
                                <Button size="icon" variant="ghost" className="h-6 w-6 shrink-0 text-agri" aria-label="确认重命名边界" onClick={() => void handleRenameLayerSubmit(layer)}>
                                  <Check className="h-3.5 w-3.5" />
                                </Button>
                                <Button size="icon" variant="ghost" className="h-6 w-6 shrink-0 text-muted-foreground" aria-label="取消重命名边界" onClick={() => setRenamingLayerId(null)}>
                                  <X className="h-3.5 w-3.5" />
                                </Button>
                              </div>
                            ) : (
                              <button
                                type="button"
                                className="min-w-0 flex-1 text-left"
                                onClick={() => handleFocusVector(layer.id)}
                              >
                                <div className="truncate font-medium text-foreground" title={layer.label}>
                                  {layer.label}
                                </div>
                                <div className="truncate text-[11px] tabular-nums text-muted-foreground">
                                  {`${layer.agriMeta?.parcel_count ?? layer.data.features.length} 块田`}
                                  {displayMu !== null && displayMu !== undefined ? ` · ${displayMu} 亩` : ''}
                                </div>
                              </button>
                            )}
                          </div>
                          {!isRenamingAgri && (
                            <div className="flex shrink-0 items-center gap-0.5">
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  <Button
                                    size="icon"
                                    variant="ghost"
                                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-emerald-700"
                                    onClick={() => useWorkbenchStore.getState().openAgriPlot(plotId)}
                                    aria-label={`查看农事 ${layer.label}`}
                                  >
                                    <Sprout className="h-3.5 w-3.5" />
                                  </Button>
                                </TooltipTrigger>
                                <TooltipContent side="top">查看农事台账</TooltipContent>
                              </Tooltip>
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  <Button
                                    size="icon"
                                    variant="ghost"
                                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                                    onClick={() => handleFocusVector(layer.id)}
                                    aria-label={`定位到图层 ${layer.label}`}
                                  >
                                    <Locate className="h-3.5 w-3.5" />
                                  </Button>
                                </TooltipTrigger>
                                <TooltipContent side="top">定位查看</TooltipContent>
                              </Tooltip>
                              {layer.agriGeometryId && (
                                <Tooltip>
                                  <TooltipTrigger asChild>
                                    <Button
                                      size="icon"
                                      variant="ghost"
                                      className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                                      onClick={() => { setRenamingLayerId(layer.id); setRenameDraft(layer.label); }}
                                      aria-label={`重命名边界 ${layer.label}`}
                                    >
                                      <Pencil className="h-3 w-3" />
                                    </Button>
                                  </TooltipTrigger>
                                  <TooltipContent side="top">重命名边界</TooltipContent>
                                </Tooltip>
                              )}
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  <Button
                                    size="icon"
                                    variant="ghost"
                                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-ochre"
                                    onClick={() => void handleUnbindAgriPlot(layer)}
                                    aria-label={`解除关联 ${layer.label}`}
                                  >
                                    <Unlink className="h-3.5 w-3.5" />
                                  </Button>
                                </TooltipTrigger>
                                <TooltipContent side="top">解除关联（保留农事，图形退回临时层）</TooltipContent>
                              </Tooltip>
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  <Button
                                    size="icon"
                                    variant="ghost"
                                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-destructive"
                                    onClick={() => void handleDeleteAgriBoundary(layer)}
                                    aria-label={`清空边界 ${layer.label}`}
                                  >
                                    <Trash2 className="h-3.5 w-3.5" />
                                  </Button>
                                </TooltipTrigger>
                                <TooltipContent side="top">清空边界（保留农事）</TooltipContent>
                              </Tooltip>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* 手绘图形 */}
              {(hasDraft || handDrawnLayers.length > 0) && (
                <div className="space-y-2 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <span className="flex items-center gap-1.5 text-[11px] font-semibold text-muted-foreground">
                      <PenTool className="h-3.5 w-3.5 text-amber-700 dark:text-amber-400" />
                      手绘图形 ({handDrawnLayers.length + (hasDraft ? 1 : 0)})
                    </span>
                    {handDrawnLayers.length > 0 && (
                      <div className="flex items-center gap-1">
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-5 gap-0.5 px-1.5 text-[10px] text-muted-foreground hover:text-foreground"
                          onClick={() => exportLayersGroup(handDrawnLayers, handDrawnLayers.length === 1 ? handDrawnLayers[0].label : '手绘地块合集', 'geojson')}
                        >
                          <Download className="h-2.5 w-2.5" />
                          GeoJSON
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-5 px-1.5 text-[10px] text-muted-foreground hover:text-foreground"
                          onClick={() => exportLayersGroup(handDrawnLayers, handDrawnLayers.length === 1 ? handDrawnLayers[0].label : '手绘地块合集', 'kml')}
                        >
                          KML
                        </Button>
                        {activeProjectId && (
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            className="h-5 gap-0.5 px-1.5 text-[10px] text-muted-foreground hover:text-foreground"
                            disabled={exportSaving}
                            onClick={() => { void saveDrawingsToProject(); }}
                          >
                            <FolderOutput className="h-2.5 w-2.5" />
                            存到项目
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                  {exportNotice && (
                    <p role="status" className="rounded bg-muted/50 px-2 py-1 text-[10px] text-foreground">
                      {exportNotice}
                    </p>
                  )}

                  {hasDraft && (
                    <div className="flex items-center justify-between rounded-lg border border-amber-600/30 bg-amber-500/5 p-2">
                      <div className="flex min-w-0 items-center gap-1.5">
                        <Button
                          size="icon"
                          variant="ghost"
                          className={`h-6 w-6 shrink-0 rounded-md ${drawingVisible ? 'text-amber-700' : 'text-muted-foreground/50'}`}
                          onClick={() => useMapStore.getState().setDrawingVisible(sid, !drawingVisible)}
                          aria-label={drawingVisible ? '隐藏手绘草稿' : '显示手绘草稿'}
                        >
                          {drawingVisible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
                        </Button>
                        <div className="truncate">
                          <div className="truncate font-medium text-amber-800 dark:text-amber-300">绘制中的草稿</div>
                          <div className="text-[11px] text-muted-foreground">
                            {draft?.view.geometry ? '已闭合' : `已选 ${draft?.view.points?.length ?? 0} 个点`}
                          </div>
                        </div>
                      </div>
                      <Button
                        size="icon"
                        variant="ghost"
                        className="h-6 w-6 rounded-md text-muted-foreground hover:text-destructive"
                        onClick={() => useMapStore.getState().updateView(sid, { points: [], geometry: null })}
                        aria-label="清空当前手绘草稿"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  )}

                  {handDrawnLayers.map((layer) => renderVectorLayerCard(layer))}
                </div>
              )}

              {/* 导入矢量 */}
              {(uploadedVectorLayers.length > 0 || vectorTileLayers.length > 0) && (
                <div className="space-y-2 p-3">
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 text-[11px] font-semibold text-muted-foreground">
                      <FileUp className="h-3.5 w-3.5" />
                      导入矢量 ({uploadedVectorLayers.length + vectorTileLayers.length})
                    </span>
                  </div>
                  <div className="space-y-1.5">
                    {uploadedVectorLayers.map((layer) => renderVectorLayerCard(layer))}
                    {vectorTileLayers.map((tileLayer) => renderVectorTileLayerCard(tileLayer))}
                  </div>
                </div>
              )}

              {/* 遥感影像 */}
              {rasterLayers.length > 0 && (
                <div className="space-y-2 p-3">
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] font-semibold text-muted-foreground">
                      遥感影像 ({rasterLayers.length})
                    </span>
                  </div>
                  <div className="space-y-2">
                    {rasterLayers.map((raster) => (
                      <div
                        key={raster.id}
                        className="space-y-1.5 rounded-lg border border-border/75 bg-background/70 p-2 transition-colors hover:border-foreground/25 hover:bg-background"
                      >
                        <div className="flex items-center justify-between gap-1">
                          <div className="flex min-w-0 items-center gap-1.5">
                            <Button
                              size="icon"
                              variant="ghost"
                              className={`h-6 w-6 shrink-0 rounded-md ${raster.visible ? 'text-foreground' : 'text-muted-foreground/50'}`}
                              onClick={() => useMapStore.getState().setRasterVisible(sid, raster.id, !raster.visible)}
                              aria-label={raster.visible ? `隐藏栅格 ${raster.label}` : `显示栅格 ${raster.label}`}
                            >
                              {raster.visible ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
                            </Button>
                            <div className="truncate">
                              <div className="truncate font-medium" title={raster.label}>
                                {raster.label}
                              </div>
                              <div className="text-[11px] text-muted-foreground">
                                {raster.temporal
                                  ? `${raster.temporal.driver ?? 'Temporal'} · ${raster.variable ?? raster.temporal.selected_variable}${raster.temporal.selected_time_label ? ` · ${raster.temporal.selected_time_label}` : ''}`
                                  : (raster.mode === 'rgb' ? 'GeoTIFF · 真彩色' : 'GeoTIFF · 瓦片')}
                              </div>
                            </div>
                          </div>
                          <div className="flex shrink-0 items-center gap-0.5">
                            {raster.bounds && (
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  <Button
                                    size="icon"
                                    variant="ghost"
                                    className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                                    onClick={() => handleZoomToRaster(raster.id)}
                                    aria-label={`定位到栅格 ${raster.label}`}
                                  >
                                    <Locate className="h-3.5 w-3.5" />
                                  </Button>
                                </TooltipTrigger>
                                <TooltipContent side="top">定位范围</TooltipContent>
                              </Tooltip>
                            )}
                            <Tooltip>
                              <TooltipTrigger asChild>
                                <Button
                                  size="icon"
                                  variant="ghost"
                                  className="h-6 w-6 rounded-md text-muted-foreground hover:text-destructive"
                                  onClick={() => useMapStore.getState().removeRasterLayer(sid, raster.id)}
                                  aria-label={`移除栅格 ${raster.label}`}
                                >
                                  <Trash2 className="h-3.5 w-3.5" />
                                </Button>
                              </TooltipTrigger>
                              <TooltipContent side="top">移除影像</TooltipContent>
                            </Tooltip>
                          </div>
                        </div>

                        <div className="flex items-center gap-2 border-t border-border/40 px-1 pt-1.5">
                          <SlidersHorizontal className="h-3 w-3 shrink-0 text-muted-foreground" />
                          <span className="w-10 shrink-0 text-[11px] text-muted-foreground">透明度</span>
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
                          <span className="w-7 text-right font-mono text-[11px] text-muted-foreground">
                            {Math.round((raster.opacity ?? 1) * 100)}%
                          </span>
                        </div>

                        {raster.temporal && raster.infoUrlBase && (
                          <div className="space-y-1 border-t border-border/40 px-1 pt-1.5 text-[11px]">
                            <div className="flex items-center justify-between gap-1.5">
                              <span className="shrink-0 text-muted-foreground">变量</span>
                              <Select
                                disabled={Boolean(rasterTemporalLoading[raster.id])}
                                value={raster.variable ?? raster.temporal.selected_variable}
                                onValueChange={(value) => {
                                  void handleTemporalRasterChange(raster, value, 0);
                                }}
                              >
                                <SelectTrigger aria-label={`${raster.label} 时空变量`} size="sm" className="h-6 max-w-44 px-2 text-[11px]">
                                  <SelectValue />
                                </SelectTrigger>
                                <SelectContent>
                                  {(raster.temporal.variables ?? []).map((v) => (
                                    <SelectItem key={v.name} value={v.name}>
                                      {v.label}
                                    </SelectItem>
                                  ))}
                                </SelectContent>
                              </Select>
                            </div>
                            {(raster.temporal.time_count ?? 1) > 1 && (
                              <div className="flex items-center gap-1">
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="outline"
                                  className="h-5 px-1.5 text-[10px]"
                                  aria-label={`${raster.label} 上一时间片`}
                                  disabled={Boolean(rasterTemporalLoading[raster.id]) || (raster.timeIndex ?? 0) <= 0}
                                  onClick={() => {
                                    const curVar = raster.variable ?? raster.temporal!.selected_variable;
                                    void handleTemporalRasterChange(raster, curVar, Math.max(0, (raster.timeIndex ?? 0) - 1));
                                  }}
                                >
                                  ‹
                                </Button>
                                <input
                                  type="range"
                                  aria-label={`${raster.label} 时间片`}
                                  min={0}
                                  max={Math.max(0, (raster.temporal.time_count ?? 1) - 1)}
                                  value={Math.min(raster.timeIndex ?? 0, Math.max(0, (raster.temporal.time_count ?? 1) - 1))}
                                  disabled={Boolean(rasterTemporalLoading[raster.id])}
                                  onChange={(e) => {
                                    const curVar = raster.variable ?? raster.temporal!.selected_variable;
                                    void handleTemporalRasterChange(raster, curVar, Number(e.target.value));
                                  }}
                                  className="h-1.5 flex-1 cursor-pointer accent-primary"
                                />
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="outline"
                                  className="h-5 px-1.5 text-[10px]"
                                  aria-label={`${raster.label} 下一时间片`}
                                  disabled={
                                    Boolean(rasterTemporalLoading[raster.id]) ||
                                    (raster.timeIndex ?? 0) >= (raster.temporal.time_count ?? 1) - 1
                                  }
                                  onClick={() => {
                                    const curVar = raster.variable ?? raster.temporal!.selected_variable;
                                    const maxIdx = Math.max(0, (raster.temporal!.time_count ?? 1) - 1);
                                    void handleTemporalRasterChange(raster, curVar, Math.min(maxIdx, (raster.timeIndex ?? 0) + 1));
                                  }}
                                >
                                  ›
                                </Button>
                                <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                                  {(raster.timeIndex ?? 0) + 1}/{raster.temporal.time_count}
                                </span>
                              </div>
                            )}
                            {rasterTemporalError[raster.id] && (
                              <p className="text-[10px] text-destructive">{rasterTemporalError[raster.id]}</p>
                            )}
                          </div>
                        )}

                        {raster.tileUrlBase && raster.bandDetails && raster.bandDetails.length > 0 && (
                          <div className="space-y-1.5 border-t border-border/40 px-1 pt-1.5 text-[11px]">
                            <button
                              type="button"
                              aria-expanded={Boolean(rasterControlsOpen[raster.id])}
                              className="flex w-full items-center justify-between text-left text-muted-foreground hover:text-foreground"
                              onClick={() =>
                                setRasterControlsOpen((prev) => ({ ...prev, [raster.id]: !prev[raster.id] }))
                              }
                            >
                              <span>
                                渲染参数 · {raster.mode === 'rgb' ? `RGB(${(raster.rgbBands ?? [1, 2, 3]).join(',')})` : `波段 ${raster.band ?? 1} · ${raster.palette ?? 'viridis'}`}
                              </span>
                              <ChevronDown
                                className={`h-3 w-3 transition-transform ${rasterControlsOpen[raster.id] ? 'rotate-180' : ''}`}
                              />
                            </button>

                            {rasterControlsOpen[raster.id] && (
                              <div className="space-y-1.5 rounded-lg border border-border/70 bg-muted/20 p-2">
                                <div className="flex items-center justify-between gap-1.5">
                                  <span className="text-muted-foreground">渲染模式</span>
                                  <Select
                                    value={raster.mode ?? 'singleband'}
                                    onValueChange={(value) =>
                                      useMapStore.getState().updateRasterStyle(sid, raster.id, {
                                        mode: value as 'singleband' | 'rgb',
                                      })
                                    }
                                  >
                                    <SelectTrigger aria-label={`${raster.label} 渲染模式`} size="sm" className="h-6 px-2 text-[11px]">
                                      <SelectValue />
                                    </SelectTrigger>
                                    <SelectContent>
                                      <SelectItem value="singleband">单波段</SelectItem>
                                      <SelectItem value="rgb" disabled={raster.bandDetails.length < 3}>
                                        RGB真彩色
                                      </SelectItem>
                                    </SelectContent>
                                  </Select>
                                </div>

                                {(raster.mode ?? 'singleband') === 'singleband' ? (
                                  <>
                                    <div className="flex items-center justify-between gap-1.5">
                                      <span className="shrink-0 text-muted-foreground">波段</span>
                                      <Select
                                        value={String(raster.band ?? 1)}
                                        onValueChange={(value) =>
                                          useMapStore.getState().updateRasterStyle(sid, raster.id, {
                                            band: Number(value),
                                          })
                                        }
                                      >
                                        <SelectTrigger aria-label={`${raster.label} 波段`} size="sm" className="h-6 max-w-40 px-2 text-[11px]">
                                          <SelectValue />
                                        </SelectTrigger>
                                        <SelectContent>
                                          {raster.bandDetails.map((b) => (
                                            <SelectItem key={b.index} value={String(b.index)}>
                                              波段 {b.index}{b.description ? ` (${b.description})` : ''}
                                            </SelectItem>
                                          ))}
                                        </SelectContent>
                                      </Select>
                                    </div>
                                    <div className="flex items-center gap-1">
                                      <Input
                                        type="number"
                                        step="any"
                                        aria-label={`${raster.label} 最小值`}
                                        className="h-6 w-20 px-1.5 text-[11px]"
                                        value={raster.vmin ?? 0}
                                        onChange={(e) => {
                                          const num = Number(e.target.value);
                                          if (Number.isFinite(num)) {
                                            useMapStore.getState().updateRasterStyle(sid, raster.id, { vmin: num });
                                          }
                                        }}
                                      />
                                      <span className="text-muted-foreground">~</span>
                                      <Input
                                        type="number"
                                        step="any"
                                        aria-label={`${raster.label} 最大值`}
                                        className="h-6 w-20 px-1.5 text-[11px]"
                                        value={raster.vmax ?? 1}
                                        onChange={(e) => {
                                          const num = Number(e.target.value);
                                          if (Number.isFinite(num)) {
                                            useMapStore.getState().updateRasterStyle(sid, raster.id, { vmax: num });
                                          }
                                        }}
                                      />
                                      <Button
                                        type="button"
                                        size="sm"
                                        variant="outline"
                                        className="h-6 px-1.5 text-[10px]"
                                        onClick={() => {
                                          const detail = raster.bandDetails?.find((b) => b.index === (raster.band ?? 1));
                                          const [lo, hi] = defaultBandRange(detail);
                                          useMapStore.getState().updateRasterStyle(sid, raster.id, { vmin: lo, vmax: hi });
                                        }}
                                      >
                                        P2-98
                                      </Button>
                                    </div>
                                    <div className="flex items-center justify-between gap-1.5">
                                      <span className="text-muted-foreground">色带</span>
                                      <Select
                                        value={raster.palette ?? 'viridis'}
                                        onValueChange={(value) =>
                                          useMapStore.getState().updateRasterStyle(sid, raster.id, {
                                            palette: value as RasterPalette,
                                          })
                                        }
                                      >
                                        <SelectTrigger aria-label={`${raster.label} 色带`} size="sm" className="h-6 px-2 text-[11px]">
                                          <SelectValue />
                                        </SelectTrigger>
                                        <SelectContent>
                                          {(['viridis', 'RdYlGn', 'terrain', 'hot', 'gray'] as const).map((pal) => (
                                            <SelectItem key={pal} value={pal}>
                                              {pal}
                                            </SelectItem>
                                          ))}
                                        </SelectContent>
                                      </Select>
                                    </div>
                                  </>
                                ) : (
                                  <div className="space-y-1.5">
                                    <div className="flex items-center justify-between gap-1">
                                      {(['R', 'G', 'B'] as const).map((channelName, chIdx) => {
                                        const curBands = raster.rgbBands ?? [1, 2, 3];
                                        return (
                                          <div key={channelName} className="flex items-center gap-1">
                                            <span className="text-muted-foreground">{channelName}</span>
                                            <Select
                                              value={String(curBands[chIdx])}
                                              onValueChange={(value) => {
                                                const next: [number, number, number] = [...curBands] as [number, number, number];
                                                next[chIdx] = Number(value);
                                                if (new Set(next).size === 3) {
                                                  useMapStore.getState().updateRasterStyle(sid, raster.id, { rgbBands: next });
                                                }
                                              }}
                                            >
                                              <SelectTrigger aria-label={`${raster.label} ${channelName}波段`} size="sm" className="h-6 px-1.5 text-[11px]">
                                                <SelectValue />
                                              </SelectTrigger>
                                              <SelectContent>
                                                {raster.bandDetails?.map((b) => (
                                                  <SelectItem key={b.index} value={String(b.index)}>
                                                    B{b.index}
                                                  </SelectItem>
                                                ))}
                                              </SelectContent>
                                            </Select>
                                          </div>
                                        );
                                      })}
                                    </div>
                                    {(() => {
                                      const curBands = raster.rgbBands ?? [1, 2, 3];
                                      const curStretch =
                                        raster.rgbStretch ?? inferDefaultRgbStretch(raster.bandDetails, curBands);
                                      return (
                                        <>
                                          <div className="flex items-center justify-between gap-1.5">
                                            <span className="text-muted-foreground">拉伸方式</span>
                                            <Select
                                              value={curStretch}
                                              onValueChange={(value) =>
                                                useMapStore.getState().updateRasterStyle(sid, raster.id, {
                                                  rgbStretch: value as RgbStretchMode,
                                                })
                                              }
                                            >
                                              <SelectTrigger aria-label={`${raster.label} 拉伸方式`} size="sm" className="h-6 px-2 text-[11px]">
                                                <SelectValue />
                                              </SelectTrigger>
                                              <SelectContent>
                                                {RGB_STRETCH_OPTIONS.map((opt) => (
                                                  <SelectItem key={opt.value} value={opt.value}>
                                                    {opt.label}
                                                  </SelectItem>
                                                ))}
                                              </SelectContent>
                                            </Select>
                                          </div>
                                          {(curStretch === 'per_channel' || curStretch === 'shared') && (
                                            <div className="flex items-center justify-between gap-1.5">
                                              <span className="text-muted-foreground">裁剪比例</span>
                                              <Select
                                                value={raster.rgbClip ?? '2,98'}
                                                onValueChange={(value) =>
                                                  useMapStore.getState().updateRasterStyle(sid, raster.id, {
                                                    rgbClip: value,
                                                  })
                                                }
                                              >
                                                <SelectTrigger aria-label={`${raster.label} 裁剪比例`} size="sm" className="h-6 px-2 text-[11px]">
                                                  <SelectValue />
                                                </SelectTrigger>
                                                <SelectContent>
                                                  {RGB_CLIP_PRESETS.map((opt) => (
                                                    <SelectItem key={opt.value} value={opt.value}>
                                                      {opt.label}
                                                    </SelectItem>
                                                  ))}
                                                </SelectContent>
                                              </Select>
                                            </div>
                                          )}
                                          {curStretch === 'fixed' && (
                                            <div className="flex items-center gap-1">
                                              <Input
                                                type="number"
                                                step="any"
                                                aria-label={`${raster.label} RGB最小值`}
                                                className="h-6 w-20 px-1.5 text-[11px]"
                                                value={raster.rgbVmin ?? 0}
                                                onChange={(e) => {
                                                  const num = Number(e.target.value);
                                                  if (Number.isFinite(num)) {
                                                    useMapStore.getState().updateRasterStyle(sid, raster.id, { rgbVmin: num });
                                                  }
                                                }}
                                              />
                                              <span className="text-muted-foreground">~</span>
                                              <Input
                                                type="number"
                                                step="any"
                                                aria-label={`${raster.label} RGB最大值`}
                                                className="h-6 w-20 px-1.5 text-[11px]"
                                                value={raster.rgbVmax ?? 255}
                                                onChange={(e) => {
                                                  const num = Number(e.target.value);
                                                  if (Number.isFinite(num)) {
                                                    useMapStore.getState().updateRasterStyle(sid, raster.id, { rgbVmax: num });
                                                  }
                                                }}
                                              />
                                            </div>
                                          )}
                                        </>
                                      );
                                    })()}
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </TooltipProvider>
  );
}
