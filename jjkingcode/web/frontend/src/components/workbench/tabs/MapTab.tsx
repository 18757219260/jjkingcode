import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Feature, FeatureCollection, Geometry } from 'geojson';
import { apiRequest } from '@/lib/api';
import { DEFAULT_CHINA_VIEW, extractAgriPlotId, extractFeatureParcelUid, isAgriLayerId } from '@/lib/mapConstants';
import { computeGeoJsonCenterAndZoom, computeGeometryAreaMu, extractFeatureDisplayName, wgsToGcj } from '@/lib/mapCoordinates';
import { finishDrawing } from '@/lib/mapDrawing';
import { parseRasterPoint, parseRasterZonalResult, parseVectorPoint } from '@/lib/previews';
import {
  buildVectorTileUrl,
  computeFeatureChoroplethColor,
  extractIdentifiedFeatureName,
  extractLayerFields,
  nonInternalFeatureProperties,
  RASTER_PALETTE_GRADIENTS,
  resolveLayerColor,
  type RasterPalette,
} from '@/lib/vectorStyling';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useMapStore } from '@/store/useMapStore';
import { useUploadStore, uploadIsActive } from '@/store/useUploadStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { featureKey, geometryVertices, mapLayerCollection, mapSnapshot, parseMapCapabilities } from '@/lib/maps';
import { downloadFeaturesAsGeoJson } from '@/lib/vectorExport';
import { extractSelectedPolygonGeometry, formatZonalStatsMarkdown } from '@/lib/zonalSummary';
import type { MapPreviewState } from '@/types/preview';
import { ErrorNotice, Loading, display } from '@/components/Feedback';
import { MapFloatingToolbar } from '../MapFloatingToolbar';
import { MapSearchBar } from '../MapSearchBar';
import { MapLayersPanel, type InitialLinkTarget } from '../MapLayersPanel';
import { ParcelInterchangeModal } from './ParcelInterchangeModal';
import { VectorImportPanel } from './VectorImportPanel';
import { BarChart3, Check, ChevronDown, Crop, Download, FileDiff, GitMerge, History, Link2, Loader2, Locate, LocateFixed, Minus, Pencil, Plus, RotateCcw, Scan, Scissors, Send, Sprout, SquareDashedMousePointer, Trash2, X } from 'lucide-react';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import type { MapDraft, MapLocation, RemovedMapFeature } from '@/types/map';
import type { GisProviderInfo, RasterZonalResult, VectorFieldInfo } from '@/generated/protocol';
import { MapViewer, type EditingParcelOverlay, type EditingVertexEntry, type MapViewerActionHandle } from '@/components/viewers/MapViewer';

function polygon(geometry: Geometry | null): boolean {
  return !!geometry && (geometry.type === 'Polygon' || geometry.type === 'MultiPolygon'
    || geometry.type === 'GeometryCollection' && geometry.geometries.some(polygon));
}

function MapSession({ sid }: { sid: string }) {
  const identity = useChatStore((state) => state.identityVersion);
  const navigation = useChatStore((state) => state.navigationVersion);
  const chatResourceVersion = useChatStore((state) => (sid ? state.sessions[sid]?.resourceVersion ?? 0 : 0));
  const agriDataVersion = useWorkbenchStore((state) => state.agriDataVersion);
  const canvas = useMapStore((state) => state.canvas);
  const sessionDraft = useMapStore((state) => state.sessions[sid]);
  const ready = Boolean(sid);
  const draft = useMemo<MapDraft>(
    () =>
      sessionDraft ?? {
        ...canvas,
        reference: null,
        references: [],
        pending: null,
        creating: false,
      },
    [sessionDraft, canvas],
  );
  const mapConfigVersion = useMapStore((state) => state.configVersion);
  const storeError = useMapStore((state) => state.error);
  const capabilities = useOwnedQuery(`/api/map-capabilities/${encodeURIComponent(sid)}`, { parse: parseMapCapabilities, watch: mapConfigVersion });
  const agriGeometries = useOwnedQuery<
    | FeatureCollection
    | {
        feature_collection: FeatureCollection;
        plots?: Array<{ id: string; name: string; parcel_count?: number }>;
        seasons?: Array<{ id: string; plot_id: string; label: string; status?: string }>;
      }
  >('/api/agri/parcels', {
    watch: `${identity}:${navigation}:${chatResourceVersion}:${agriDataVersion}`,
  });

  const agriParcelsFc = useMemo<FeatureCollection | null>(() => {
    const raw = agriGeometries.data;
    if (!raw) return null;
    if ('feature_collection' in raw && raw.feature_collection) return raw.feature_collection;
    if ('features' in raw && Array.isArray(raw.features)) return raw;
    return null;
  }, [agriGeometries.data]);

  const agriPlotsMeta = useMemo(
    () => (agriGeometries.data && 'plots' in agriGeometries.data ? (agriGeometries.data.plots ?? []) : []),
    [agriGeometries.data],
  );
  const agriSeasonsMeta = useMemo(
    () => (agriGeometries.data && 'seasons' in agriGeometries.data ? (agriGeometries.data.seasons ?? []) : []),
    [agriGeometries.data],
  );

  const [bindError, setBindError] = useState<string | null>(null);
  const [viewerError, setViewerError] = useState<string | null>(null);
  const [activePopover, setActivePopover] = useState<'layers' | 'basemap' | null>(null);
  const [pendingLinkTarget, setPendingLinkTarget] = useState<InitialLinkTarget | null>(null);
  const [attrsOpen, setAttrsOpen] = useState(false);
  const [zonalOpen, setZonalOpen] = useState(false);
  const [zonalLoading, setZonalLoading] = useState(false);
  const [zonalError, setZonalError] = useState<string | null>(null);
  const [zonalResults, setZonalResults] = useState<Array<{ layerId: string; layerLabel: string; result: RasterZonalResult }>>([]);
  const [advancedImportOpen, setAdvancedImportOpen] = useState(false);
  const [boxSelectPending, setBoxSelectPending] = useState(false);
  const [parcelSaving, setParcelSaving] = useState(false);
  const [interchangeModal, setInterchangeModal] = useState<{
    open: boolean;
    tab: 'export' | 'checkin' | 'history';
    plotId: string;
    parcelUid?: string | null;
    parcelName?: string | null;
  }>({ open: false, tab: 'export', plotId: '' });

  // Dual-map Single-Parcel Editor & 6 Amap Guardrails state
  const [amapRiskConfirmPending, setAmapRiskConfirmPending] = useState<{
    action: 'vertex_edit' | 'split';
    plotId: string;
    parcelUid: string;
    parcelName: string;
    versionNo: number;
    feature: Feature;
  } | null>(null);
  const [vertexEditor, setVertexEditor] = useState<{
    plotId: string;
    parcelUid: string;
    parcelName: string;
    expectedVersionNo: number;
    editorCrs: 'WGS84' | 'GCJ02';
    amapRiskConfirmed: boolean;
    vertices: EditingVertexEntry[];
    deletedOrigIndices: number[];
  } | null>(null);
  const [splitTarget, setSplitTarget] = useState<{
    plotId: string;
    parcelUid: string;
    parcelName: string;
    expectedVersionNo: number;
    editorCrs: 'WGS84' | 'GCJ02';
    amapRiskConfirmed: boolean;
  } | null>(null);
  const [overlapConflict, setOverlapConflict] = useState<{
    plotId: string;
    parcelUid?: string;
    message: string;
    highlightsFc: FeatureCollection | null;
    pendingGeometry?: Geometry;
    editorCrs?: 'WGS84' | 'GCJ02';
  } | null>(null);
  const [driftWarningPending, setDriftWarningPending] = useState<{
    plotId: string;
    planId: string;
    digest: string;
    message: string;
  } | null>(null);
  const activeMapUploads = useUploadStore((state) =>
    state.items.filter((item) => item.sid === sid && item.target === 'map' && uploadIsActive(item)).length,
  );
  const [namingBar, setNamingBar] = useState<{
    kind: 'draw' | 'bound';
    layerId?: string;
    boundPlotId?: string;
    boundPlotName?: string;
    boundGeometryId?: string;
    nameDraft: string;
    estMu: number | null;
    geom: Geometry;
    approximate: boolean;
    linkOpen: boolean;
    linkMode: 'existing' | 'new';
    targetPlotId: string;
    newPlotName: string;
    availablePlots: Array<{ id: string; name: string; area_mu: number | null; geometry_count?: number }>;
    saving: boolean;
    error: string | null;
  } | null>(null);

  const namingInputRef = useRef<HTMLInputElement | null>(null);
  const barRenameInputRef = useRef<HTMLInputElement | null>(null);
  const [barRenaming, setBarRenaming] = useState<{
    featureKey: string;
    draft: string;
    saving: boolean;
    error: string | null;
  } | null>(null);
  const uploadInputRef = useRef<HTMLInputElement | null>(null);
  const [history, setHistory] = useState<Array<
    | { type: 'draw'; key: string }
    | { type: 'delete'; item: RemovedMapFeature }
    | { type: 'delete_agri'; plotId: string; name: string; geometry: Geometry; approximate: boolean }
  >>([]);
  const alive = useRef(true);
  const initialFocusApplied = useRef(false);
  const mapActionRef = useRef<MapViewerActionHandle | null>(null);
  const tilePointAbort = useRef<AbortController | null>(null);
  const [rasterReloadTokens, setRasterReloadTokens] = useState<Record<string, string>>({});
  const [buildingOverviewIds, setBuildingOverviewIds] = useState<string[]>([]);
  const overviewPollersRef = useRef<Map<string, { key: string; cancel: () => void }>>(new Map());
  const completedOverviewKeysRef = useRef<Set<string>>(new Set());

  const isDrawing = (draft.view.mode ?? 'pan') !== 'pan';

  useEffect(() => {
    if (ready && agriParcelsFc && Array.isArray(agriParcelsFc.features)) {
      useMapStore.getState().syncAgriPlotLayers(sid, agriParcelsFc);
    }
  }, [ready, sid, agriParcelsFc]);

  // Amap Guardrail ②: Switching basemap renderer (Leaflet WGS-84 <-> Amap GCJ-02) immediately clears uncommitted edit drafts!
  const prevRendererRef = useRef<string | undefined>(draft.basemap?.renderer);
  useEffect(() => {
    const curRenderer = draft.basemap?.renderer;
    if (prevRendererRef.current !== undefined && prevRendererRef.current !== curRenderer) {
      setVertexEditor(null);
      setSplitTarget(null);
      setOverlapConflict(null);
      setDriftWarningPending(null);
    }
    prevRendererRef.current = curRenderer;
  }, [draft.basemap?.renderer]);

  useEffect(() => {
    if (draft.pendingPlotBind) {
      setActivePopover(null);
      mapActionRef.current?.setMode('polygon');
    }
  }, [draft.pendingPlotBind]);

  useEffect(() => {
    if (namingBar) {
      requestAnimationFrame(() => {
        namingInputRef.current?.focus();
        namingInputRef.current?.select();
      });
    }
  }, [namingBar?.layerId, namingBar?.boundGeometryId, namingBar?.kind]);

  const handleFinishDrawing = useCallback((geom: Geometry, approximate?: boolean) => {
    const current = useMapStore.getState().sessions[sid];
    const pendingBind = current?.pendingPlotBind;
    const isApprox = Boolean(approximate ?? current?.view.geometryApproximate ?? (current?.basemap?.renderer === 'amap'));
    const estMu = computeGeometryAreaMu(geom);

    // 1. Box-selection mode: rectangle selects all intersecting parcels across visible agri_plot_* layers
    if (boxSelectPending && geom.type === 'Polygon' && geom.coordinates[0]?.length >= 4) {
      const xs = geom.coordinates[0].map((c) => c[0]);
      const ys = geom.coordinates[0].map((c) => c[1]);
      const [minX, maxX, minY, maxY] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
      const hits: string[] = [];
      for (const layer of (current?.layers ?? draft.layers)) {
        if (!layer.visible || !isAgriLayerId(layer.id)) continue;
        layer.data.features.forEach((f, idx) => {
          const bbox = Array.isArray(f.properties?.bbox) && f.properties.bbox.length === 4
            ? (f.properties.bbox as [number, number, number, number])
            : null;
          if (bbox) {
            if (bbox[2] >= minX && bbox[0] <= maxX && bbox[3] >= minY && bbox[1] <= maxY) {
              hits.push(featureKey(layer.id, idx, f));
            }
          } else if (f.geometry?.type === 'Polygon' && f.geometry.coordinates[0]) {
            const inside = f.geometry.coordinates[0].some((pt) => pt[0] >= minX && pt[0] <= maxX && pt[1] >= minY && pt[1] <= maxY);
            if (inside) hits.push(featureKey(layer.id, idx, f));
          }
        });
      }
      setBoxSelectPending(false);
      mapActionRef.current?.setMode('pan');
      mapActionRef.current?.clear();
      useMapStore.getState().updateView(sid, { mode: 'pan', points: [], geometry: null });
      useMapStore.getState().selectFeaturesBatch(sid, hits, false);
      return;
    }

    // 2. Cut-line Split mode: drawn LineString cuts target parcel via backend GEOS split_polygon_by_line
    if (splitTarget && geom.type === 'LineString' && geom.coordinates.length >= 2) {
      const target = splitTarget;
      setSplitTarget(null);
      mapActionRef.current?.setMode('pan');
      mapActionRef.current?.clear();
      useMapStore.getState().updateView(sid, { mode: 'pan', points: [], geometry: null });
      setParcelSaving(true);
      setBindError(null);
      const cutLineCoords = target.editorCrs === 'GCJ02'
        ? geom.coordinates.map((pt) => wgsToGcj([pt[0], pt[1]]))
        : geom.coordinates;
      void apiRequest<{ mode: string; plan?: { blocking_reasons?: string[] } }>(
        `/api/agri/plots/${encodeURIComponent(target.plotId)}/parcels/split`,
        {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            parcel_uid: target.parcelUid,
            cut_line: cutLineCoords,
            editor_crs: target.editorCrs,
            amap_risk_confirmed: target.amapRiskConfirmed,
            expected_version_no: target.expectedVersionNo,
            acknowledge_warnings: true,
          }),
        },
      )
        .then((res) => {
          if (!alive.current) return;
          if (res.mode === 'preview' && res.plan?.blocking_reasons?.length) {
            setBindError(res.plan.blocking_reasons.join('；'));
            return;
          }
          useWorkbenchStore.getState().bumpAgriDataVersion();
          agriGeometries.refresh();
        })
        .catch((cause) => {
          if (!alive.current) return;
          setBindError(cause instanceof Error ? cause.message : '拆分田块失败。');
        })
        .finally(() => {
          if (alive.current) setParcelSaving(false);
        });
      return;
    }

    // 3. Pending plot boundary draw -> controlled import-preview + commit
    if (pendingBind) {
      setBindError(null);
      const plotLayer = (current?.layers ?? []).find((l) => l.agriPlotId === pendingBind.plotId);
      const existingCount = plotLayer?.data.features.length ?? 0;
      const defaultBoundName = existingCount === 0 ? `${pendingBind.plotName}-01` : `${pendingBind.plotName}-${existingCount + 1}`;
      void (async () => {
        try {
          const plan = await apiRequest<{
            plan_id: string;
            digest: string;
            can_commit: boolean;
            blocking_reasons?: string[];
          }>(`/api/agri/plots/${encodeURIComponent(pendingBind.plotId)}/parcels/import-preview`, {
            method: 'POST',
            body: JSON.stringify({
              session_id: sid,
              features: [{ type: 'Feature', properties: { name: defaultBoundName }, geometry: geom }],
              source_name: 'map_draw',
              default_status: 'candidate',
              coord_source_grade: isApprox ? 'gcj02_approx_sketch' : 'web_wgs84_edit',
            }),
          });
          if (!plan.can_commit) {
            throw new Error((plan.blocking_reasons ?? ['几何校验未通过']).join('；'));
          }
          const commitRes = await apiRequest<{ affected_parcel_uids?: string[] }>(
            `/api/agri/plots/${encodeURIComponent(pendingBind.plotId)}/parcels/commit`,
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
          if (!alive.current) return;
          useMapStore.getState().setPendingPlotBind(sid, null);
          mapActionRef.current?.setMode('pan');
          mapActionRef.current?.clear();
          useMapStore.getState().updateView(sid, { mode: 'pan', points: [], geometry: null });
          useWorkbenchStore.getState().bumpAgriDataVersion();
          agriGeometries.refresh();
          const newParcelUid = commitRes?.affected_parcel_uids?.[0];
          if (newParcelUid) {
            setNamingBar({
              kind: 'bound',
              boundPlotId: pendingBind.plotId,
              boundPlotName: pendingBind.plotName,
              boundGeometryId: newParcelUid,
              nameDraft: defaultBoundName,
              estMu,
              geom,
              approximate: isApprox,
              linkOpen: false,
              linkMode: 'existing',
              targetPlotId: pendingBind.plotId,
              newPlotName: '',
              availablePlots: [],
              saving: false,
              error: null,
            });
          }
        } catch (cause) {
          if (!alive.current) return;
          setBindError(cause instanceof Error ? cause.message : '保存田块边界失败。');
        }
      })();
      return;
    }
    const success = useMapStore.getState().addDrawing(sid, geom, approximate);
    if (success) {
      const updated = useMapStore.getState().sessions[sid];
      const createdLayer = updated?.layers[updated.layers.length - 1];
      const key = updated?.selected[updated.selected.length - 1];
      if (key) {
        setHistory((prev) => [...prev, { type: 'draw', key }]);
        useMapStore.getState().selectOnlyFeature(sid, key);
      }
      mapActionRef.current?.setMode('pan');
      mapActionRef.current?.clear();
      useMapStore.getState().updateView(sid, { mode: 'pan', points: [], geometry: null, selectedKey: key });
      if (createdLayer) {
        setNamingBar({
          kind: 'draw',
          layerId: createdLayer.id,
          nameDraft: createdLayer.label,
          estMu,
          geom,
          approximate: isApprox,
          linkOpen: false,
          linkMode: 'existing',
          targetPlotId: '',
          newPlotName: createdLayer.label,
          availablePlots: [],
          saving: false,
          error: null,
        });
      }
    }
  }, [sid, agriGeometries, boxSelectPending, splitTarget, draft.layers]);

  const submitNamingBarSave = async () => {
    if (!namingBar) return;
    const clean = namingBar.nameDraft.trim();
    if (!clean) {
      setNamingBar((prev) => (prev ? { ...prev, error: '请输入边界名称。' } : null));
      return;
    }
    if (namingBar.kind === 'draw' && namingBar.layerId) {
      useMapStore.getState().renameLayer(sid, namingBar.layerId, clean);
      setNamingBar(null);
      return;
    }
    if (namingBar.kind === 'bound' && namingBar.boundPlotId && namingBar.boundGeometryId) {
      setNamingBar((prev) => (prev ? { ...prev, saving: true, error: null } : null));
      try {
        await apiRequest(
          `/api/agri/plots/${encodeURIComponent(namingBar.boundPlotId)}/parcels/${encodeURIComponent(namingBar.boundGeometryId)}`,
          {
            method: 'PATCH',
            body: JSON.stringify({ name: clean }),
          },
        );
        if (!alive.current) return;
        useWorkbenchStore.getState().bumpAgriDataVersion();
        agriGeometries.refresh();
        setNamingBar(null);
      } catch (cause) {
        if (!alive.current) return;
        setNamingBar((prev) => (prev ? { ...prev, saving: false, error: cause instanceof Error ? cause.message : '保存名称失败。' } : null));
      }
    }
  };

  const openNamingBarLink = () => {
    if (!namingBar) return;
    const nextOpen = !namingBar.linkOpen;
    setNamingBar((prev) => (prev ? { ...prev, linkOpen: nextOpen, error: null } : null));
    if (nextOpen) {
      void apiRequest<{ plots?: Array<{ id: string; name: string; area_mu: number | null; geometry_count?: number }> }>('/api/agri/context')
        .then((res) => {
          if (!alive.current) return;
          const plots = res?.plots ?? [];
          setNamingBar((prev) => {
            if (!prev) return null;
            return {
              ...prev,
              availablePlots: plots,
              linkMode: plots.length > 0 ? 'existing' : 'new',
              targetPlotId: prev.targetPlotId || plots[0]?.id || '',
              newPlotName: prev.newPlotName || prev.nameDraft.trim() || '新建地块',
            };
          });
        })
        .catch(() => {});
    }
  };

  const submitNamingBarLink = async () => {
    if (!namingBar || namingBar.kind !== 'draw') return;
    const boundaryName = namingBar.nameDraft.trim() || '地图边界';
    setNamingBar((prev) => (prev ? { ...prev, saving: true, error: null } : null));
    try {
      if (namingBar.linkMode === 'new') {
        const plotName = namingBar.newPlotName.trim() || boundaryName;
        await apiRequest('/api/agri/plots', {
          method: 'POST',
          body: JSON.stringify({
            name: plotName,
            area_mu: namingBar.estMu,
            geometry: namingBar.geom,
            geometry_name: boundaryName,
            source: 'map_draw',
            approximate: namingBar.approximate,
          }),
        });
      } else {
        if (!namingBar.targetPlotId) throw new Error('请选择要关联的地块。');
        const plan = await apiRequest<{ plan_id: string; digest: string; can_commit: boolean; blocking_reasons?: string[] }>(
          `/api/agri/plots/${encodeURIComponent(namingBar.targetPlotId)}/parcels/import-preview`,
          {
            method: 'POST',
            body: JSON.stringify({
              session_id: sid,
              features: [{ type: 'Feature', properties: { name: boundaryName }, geometry: namingBar.geom }],
              source_name: 'map_draw',
              default_status: 'candidate',
              coord_source_grade: namingBar.approximate ? 'gcj02_approx_sketch' : 'web_wgs84_edit',
            }),
          },
        );
        if (!plan.can_commit) {
          throw new Error((plan.blocking_reasons ?? ['几何校验未通过']).join('；'));
        }
        await apiRequest(`/api/agri/plots/${encodeURIComponent(namingBar.targetPlotId)}/parcels/commit`, {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            plan_id: plan.plan_id,
            digest: plan.digest,
            acknowledge_warnings: true,
          }),
        });
      }
      if (!alive.current) return;
      if (namingBar.layerId) {
        useMapStore.getState().removeLayer(sid, namingBar.layerId);
      }
      useWorkbenchStore.getState().bumpAgriDataVersion();
      agriGeometries.refresh();
      setNamingBar(null);
    } catch (cause) {
      if (!alive.current) return;
      setNamingBar((prev) => (prev ? { ...prev, saving: false, error: cause instanceof Error ? cause.message : '关联地块失败。' } : null));
    }
  };

  const handleDeleteAgriLayer = useCallback(async (layerId: string, parcelUid?: string) => {
    const current = useMapStore.getState().sessions[sid] ?? useMapStore.getState().canvas;
    const layer = current?.layers.find((l) => l.id === layerId);
    if (!layer) return;
    const plotId = extractAgriPlotId(layer);
    const targetParcelUid = parcelUid || layer.agriGeometryId;
    const targetUrl = targetParcelUid
      ? `/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(targetParcelUid)}`
      : `/api/agri/plots/${encodeURIComponent(plotId)}?mode=archive`;
    setBindError(null);
    try {
      await apiRequest(targetUrl, {
        method: 'DELETE',
        body: JSON.stringify({ acknowledge_warnings: true }),
      });
      if (!alive.current) return;
      if (targetParcelUid) {
        useMapStore.getState().detachAgriLayers(sid, plotId, targetParcelUid);
      } else {
        useMapStore.getState().removeLayer(sid, layer.id);
      }
      useWorkbenchStore.getState().bumpAgriDataVersion();
      agriGeometries.refresh();
    } catch (cause) {
      if (!alive.current) return;
      setBindError(cause instanceof Error ? cause.message : '归档失败，请重试。');
    }
  }, [sid, agriGeometries]);

  const handleDeleteFeature = useCallback((key: string) => {
    const colonIndex = key.lastIndexOf(':');
    if (colonIndex !== -1) {
      const layerId = key.slice(0, colonIndex);
      const suffix = key.slice(colonIndex + 1);
      if (isAgriLayerId(layerId)) {
        const current = useMapStore.getState().sessions[sid] ?? useMapStore.getState().canvas;
        const layer = current?.layers.find((l) => l.id === layerId);
        const matchedFeat = layer?.data.features.find((f, idx) => featureKey(layerId, idx, f) === key);
        const resolvedUid = (matchedFeat ? extractFeatureParcelUid(matchedFeat, layerId) : null) || (suffix && !/^\d+$/.test(suffix) ? suffix : undefined);
        void handleDeleteAgriLayer(layerId, resolvedUid ?? undefined);
        return;
      }
    }
    const removed = useMapStore.getState().removeFeature(sid, key);
    if (removed) {
      setHistory((prev) => [...prev, { type: 'delete', item: removed }]);
    }
  }, [sid, handleDeleteAgriLayer]);

  const handleCancelDraw = useCallback(() => {
    setBoxSelectPending(false);
    setSplitTarget(null);
    mapActionRef.current?.setMode('pan');
    mapActionRef.current?.clear();
    useMapStore.getState().updateView(sid, { mode: 'pan', points: [] });
  }, [sid]);

  const handleUndo = useCallback(() => {
    const currentPoints = draft.view.points?.length ?? 0;
    if (currentPoints > 0) {
      mapActionRef.current?.popVertex();
      return;
    }
    if (history.length > 0) {
      const last = history[history.length - 1];
      setHistory((prev) => prev.slice(0, -1));
      if (last.type === 'draw') {
        useMapStore.getState().removeFeature(sid, last.key);
      } else if (last.type === 'delete') {
        useMapStore.getState().restoreFeature(sid, last.item);
      }
    }
  }, [sid, draft.view.points, history]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const isEditingText = Boolean(target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable));
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) {
        if (isEditingText) return;
        e.preventDefault();
        handleUndo();
      } else if (e.key === 'Escape' && !isEditingText) {
        if (isDrawing) {
          handleCancelDraw();
        } else if (namingBar) {
          setNamingBar(null);
        } else if (activePopover) {
          setActivePopover(null);
        } else if (draft.selected.length > 0 || draft.identifiedTileFeature || draft.identifiedRasterPoint) {
          useMapStore.getState().selectOnlyFeature(sid, null);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [sid, handleUndo, isDrawing, handleCancelDraw, namingBar, activePopover, draft.selected.length, draft.identifiedTileFeature, draft.identifiedRasterPoint]);

  useEffect(() => {
    alive.current = true;
    useMapStore.getState().ensure(sid);
    return () => {
      alive.current = false;
      tilePointAbort.current?.abort();
    };
  }, [sid, identity]);

  const handleSelectFeature = useCallback((key: string, isMulti: boolean) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      const current = useMapStore.getState().sessions[sid];
      if (isMulti) {
        const isSelected = current?.selected.includes(key);
        useMapStore.getState().selectFeature(sid, key, !isSelected);
      } else {
        useMapStore.getState().selectOnlyFeature(sid, key);
      }
    }
  }, [sid, identity, navigation]);

  const record = useCallback((view: MapPreviewState) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      useMapStore.getState().updateView(sid, view);
    }
  }, [sid, identity, navigation]);

  const acknowledgeFocus = useCallback((revision: number) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      useMapStore.getState().acknowledgeFocus(sid, revision);
    }
  }, [sid, identity, navigation]);

  const setBasemap = useCallback((provider: GisProviderInfo | null) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      useMapStore.getState().setBasemap(sid, provider);
    }
  }, [sid, identity, navigation]);

  const locate = useCallback((location: MapLocation) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      useMapStore.getState().focus(sid, location.latitude, location.longitude, 16, location);
    }
  }, [sid, identity, navigation]);

  const handleLocateCurrent = useCallback(() => {
    const chat = useChatStore.getState();
    if (!alive.current || chat.identityVersion !== identity || chat.navigationVersion !== navigation || chat.activeSessionId !== sid) return;

    const doDeviceFocus = (lat: number, lng: number, desc = '我的位置') => {
      const loc: MapLocation = {
        source: 'device',
        description: desc,
        latitude: Number(lat.toFixed(5)),
        longitude: Number(lng.toFixed(5)),
        accuracyM: null,
      };
      useMapStore.getState().focus(sid, loc.latitude, loc.longitude, 16, loc);
      try {
        localStorage.setItem('jjkingcode_last_location', JSON.stringify({ latitude: loc.latitude, longitude: loc.longitude, description: desc }));
      } catch {}
    };

    if (draft.location) {
      useMapStore.getState().focus(sid, draft.location.latitude, draft.location.longitude, 16, draft.location);
    } else {
      try {
        const saved = localStorage.getItem('jjkingcode_last_location');
        if (saved) {
          const p = JSON.parse(saved);
          if (Number.isFinite(p.latitude) && Number.isFinite(p.longitude)) {
            useMapStore.getState().focus(sid, Number(p.latitude.toFixed(5)), Number(p.longitude.toFixed(5)), 16);
          }
        }
      } catch {}
    }

    if (typeof navigator !== 'undefined' && navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          if (!alive.current) return;
          const { latitude, longitude } = pos.coords;
          if (Number.isFinite(latitude) && Number.isFinite(longitude)) {
            doDeviceFocus(latitude, longitude, '我的位置');
          }
        },
        () => {},
        { enableHighAccuracy: true, timeout: 4000, maximumAge: 60000 }
      );
    }
  }, [sid, identity, navigation, draft.location]);

  // Smart initial viewport: farm plots -> last saved location -> China overview (instead of Atlantic Ocean)
  useEffect(() => {
    if (!ready || initialFocusApplied.current) return;
    const v = draft.view;
    const isDefaultWorld = (!v.center || (v.center[0] === 0 && v.center[1] === 0)) && (v.zoom === 2 || !v.zoom);
    if (!isDefaultWorld || draft.focus || draft.location) {
      initialFocusApplied.current = true;
      return;
    }

    if (agriParcelsFc?.features?.length) {
      const target = computeGeoJsonCenterAndZoom(agriParcelsFc);
      if (target) {
        initialFocusApplied.current = true;
        useMapStore.getState().focus(sid, target.center[0], target.center[1], target.zoom);
        return;
      }
    }

    if (agriGeometries.loading) return;

    try {
      const saved = localStorage.getItem('jjkingcode_last_location');
      if (saved) {
        const p = JSON.parse(saved);
        if (Number.isFinite(p.latitude) && Number.isFinite(p.longitude)) {
          initialFocusApplied.current = true;
          useMapStore.getState().focus(sid, Number(p.latitude.toFixed(5)), Number(p.longitude.toFixed(5)), 16);
          return;
        }
      }
    } catch {}

    initialFocusApplied.current = true;
    useMapStore.getState().focus(sid, DEFAULT_CHINA_VIEW.lat, DEFAULT_CHINA_VIEW.lng, DEFAULT_CHINA_VIEW.zoom);
  }, [ready, sid, draft.view, draft.focus, draft.location, agriParcelsFc, agriGeometries.loading]);

  const collection = useMemo(() => {
    const base = mapLayerCollection(draft) as FeatureCollection;
    const identified = draft.identifiedTileFeature;
    if (!identified?.geometry) return base;
    return {
      type: 'FeatureCollection',
      features: [
        ...base.features,
        {
          type: 'Feature',
          id: identified.fid,
          properties: identified.properties ?? {},
          geometry: identified.geometry as Geometry,
          __mapKey: '__tile_highlight__:0',
          __tileHighlight: true,
        } as Feature,
      ],
    } as FeatureCollection;
  }, [draft.layers, draft.identifiedTileFeature]);

  const visibleVectorTileLayers = useMemo(
    () => (draft.vectorTileLayers ?? []).filter((item) => item.visible),
    [draft.vectorTileLayers],
  );

  const visibleQueryableRasters = useMemo(
    () => (draft.rasterLayers ?? []).filter((r) => r.visible && Boolean(r.pointUrl)),
    [draft.rasterLayers],
  );
  const visibleZonalRasters = useMemo(
    () => (draft.rasterLayers ?? []).filter((r) => r.visible && Boolean(r.zonalUrl)),
    [draft.rasterLayers],
  );

  useEffect(() => {
    const pollers = overviewPollersRef.current;
    const completed = completedOverviewKeysRef.current;
    return () => {
      for (const entry of pollers.values()) entry.cancel();
      pollers.clear();
      completed.clear();
      setBuildingOverviewIds([]);
      setRasterReloadTokens({});
    };
  }, [sid]);

  useEffect(() => {
    const pollers = overviewPollersRef.current;
    const completed = completedOverviewKeysRef.current;
    const allRasters = draft.rasterLayers ?? [];
    const allIds = new Set(allRasters.map((r) => r.id));

    for (const key of Array.from(completed)) {
      const sep = key.indexOf('::');
      const layerId = sep >= 0 ? key.slice(0, sep) : key;
      if (!allIds.has(layerId)) completed.delete(key);
    }

    setRasterReloadTokens((prev) => {
      let changed = false;
      const next: Record<string, string> = {};
      for (const [id, token] of Object.entries(prev)) {
        if (allIds.has(id)) next[id] = token;
        else changed = true;
      }
      return changed ? next : prev;
    });

    const desired = new Map<string, { id: string; url: string; key: string }>();
    for (const r of allRasters) {
      if (r.visible && r.overviewStatusUrl) {
        desired.set(r.id, { id: r.id, url: r.overviewStatusUrl, key: `${r.id}::${r.overviewStatusUrl}` });
      }
    }

    for (const [id, active] of Array.from(pollers.entries())) {
      const target = desired.get(id);
      if (!target || target.key !== active.key) {
        active.cancel();
        pollers.delete(id);
        setBuildingOverviewIds((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : prev));
      }
    }

    for (const target of desired.values()) {
      if (completed.has(target.key) || pollers.has(target.id)) continue;

      let cancelled = false;
      let timerId: number | undefined;
      let sawBuilding = false;
      let idleAttempts = 0;
      let buildAttempts = 0;
      const controller = new AbortController();

      const cancel = () => {
        cancelled = true;
        if (timerId !== undefined) window.clearTimeout(timerId);
        controller.abort();
      };
      pollers.set(target.id, { key: target.key, cancel });

      const finish = (markCompleted: boolean) => {
        if (pollers.get(target.id)?.cancel === cancel) pollers.delete(target.id);
        if (markCompleted) completed.add(target.key);
        setBuildingOverviewIds((prev) => (prev.includes(target.id) ? prev.filter((item) => item !== target.id) : prev));
      };

      const poll = async () => {
        if (cancelled || !alive.current) return;
        try {
          const res = await apiRequest<{ building?: boolean; ready?: boolean }>(target.url, {
            signal: controller.signal,
          });
          if (cancelled || !alive.current) return;
          const building = Boolean(res?.building);
          const readyFlag = Boolean(res?.ready);
          if (building) {
            sawBuilding = true;
            setBuildingOverviewIds((prev) => (prev.includes(target.id) ? prev : [...prev, target.id]));
            buildAttempts += 1;
            if (buildAttempts < 24) {
              timerId = window.setTimeout(() => { void poll(); }, 1500);
            } else {
              finish(true);
            }
            return;
          }
          if (readyFlag) {
            if (sawBuilding) {
              const token = crypto.getRandomValues(new Uint32Array(4)).join('-');
              setRasterReloadTokens((prev) => ({ ...prev, [target.id]: token }));
            }
            finish(true);
            return;
          }
          setBuildingOverviewIds((prev) => (prev.includes(target.id) ? prev.filter((item) => item !== target.id) : prev));
          idleAttempts += 1;
          if (idleAttempts < 2) {
            timerId = window.setTimeout(() => { void poll(); }, 1500);
          } else {
            finish(true);
          }
        } catch {
          if (!cancelled && alive.current) finish(true);
        }
      };

      void poll();
    }
  }, [sid, draft.rasterLayers]);

  const activeRasters = useMemo(() => {
    const rasters = (draft.rasterLayers ?? [])
      .filter((r) => r.visible)
      .map((r) => {
        const reloadToken = rasterReloadTokens[r.id];
        const url = reloadToken
          ? `${r.url}${r.url.includes('?') ? '&' : '?'}reload=${encodeURIComponent(reloadToken)}`
          : r.url;
        return {
          id: r.id,
          url,
          opacity: r.opacity ?? 1,
          zIndex: r.zIndex ?? 300,
          bounds: r.bounds ?? null,
        };
      });
    const vectorTiles = visibleVectorTileLayers.map((v) => ({
      id: v.id,
      url: buildVectorTileUrl(v.tileUrl, {
        color: v.color ?? '#2563eb',
        styleField: v.styleField,
        filterField: v.filterField,
        filterValue: v.filterValue,
        labelField: v.labelField,
        labelMinZoom: v.labelMinZoom,
      }),
      opacity: v.opacity ?? 1,
      zIndex: v.zIndex ?? 350,
      bounds: v.bounds ?? null,
    }));
    return [...rasters, ...vectorTiles];
  }, [draft.rasterLayers, visibleVectorTileLayers, rasterReloadTokens]);

  const rasterColorbars = useMemo(() => {
    return (draft.rasterLayers ?? [])
      .filter(
        (r) =>
          r.visible &&
          r.mode !== 'rgb' &&
          typeof r.vmin === 'number' &&
          typeof r.vmax === 'number' &&
          Number.isFinite(r.vmin) &&
          Number.isFinite(r.vmax) &&
          r.vmin < r.vmax,
      )
      .map((r) => {
        const bandNum = r.band ?? 1;
        const unit = r.bandDetails?.find((b) => b.index === bandNum)?.unit ?? '';
        const palette: RasterPalette = r.palette ?? 'viridis';
        return {
          id: r.id,
          label: r.label,
          band: bandNum,
          unit,
          vmin: r.vmin!,
          vmax: r.vmax!,
          gradient: RASTER_PALETTE_GRADIENTS[palette] ?? RASTER_PALETTE_GRADIENTS.viridis,
        };
      });
  }, [draft.rasterLayers]);

  const layerStyleMeta = useMemo(() => {
    const layerMap = new Map<string, (typeof draft.layers)[number]>();
    const fieldMap = new Map<string, VectorFieldInfo>();
    const legends: Array<{ layerId: string; layerLabel: string; field: VectorFieldInfo }> = [];

    for (const layer of draft.layers) {
      layerMap.set(layer.id, layer);
      if (layer.visible && layer.styleField) {
        const found = extractLayerFields(layer.data).find((f) => f.name === layer.styleField);
        if (found) {
          fieldMap.set(layer.id, found);
          if ((found.legend ?? []).length > 0) legends.push({ layerId: layer.id, layerLabel: layer.label, field: found });
        }
      }
    }
    for (const tileLayer of visibleVectorTileLayers) {
      if (tileLayer.styleField) {
        const found = tileLayer.fields.find((f) => f.name === tileLayer.styleField);
        if (found && (found.legend ?? []).length > 0) {
          legends.push({ layerId: tileLayer.id, layerLabel: tileLayer.label, field: found });
        }
      }
    }
    return { layerMap, fieldMap, legends };
  }, [draft.layers, visibleVectorTileLayers]);

  const featureStyle = useCallback(
    (feature: Feature | undefined) => {
      const tagged = feature as (Feature & { __tileHighlight?: boolean; __layerId?: string }) | undefined;
      if (tagged?.__tileHighlight) {
        return { color: '#f59e0b', fillColor: '#f59e0b', weight: 3, fillOpacity: 0.24 };
      }
      const layerId = tagged?.__layerId;
      if (!layerId) return {};
      const layer = layerStyleMeta.layerMap.get(layerId);
      if (!layer) return {};
      const baseColor = isAgriLayerId(layerId)
        ? (layer.color ?? '#059669')
        : resolveLayerColor(draft.layers.filter((l) => !isAgriLayerId(l.id) && !l.id.startsWith('draw_')), layerId);
      if (layer.styleField) {
        const fieldInfo = layerStyleMeta.fieldMap.get(layerId);
        const color = computeFeatureChoroplethColor(feature, fieldInfo, baseColor);
        return { color, fillColor: color, weight: 2, fillOpacity: 0.3 };
      }
      if (!isAgriLayerId(layerId) && !layerId.startsWith('draw_')) {
        return { color: baseColor, fillColor: baseColor, weight: 2, fillOpacity: 0.16 };
      }
      return {};
    },
    [layerStyleMeta, draft.layers],
  );

  const totalLayersCount = useMemo(() => {
    return (
      (draft.view.geometry || (draft.view.points && draft.view.points.length > 0) ? 1 : 0) +
      (draft.layers?.length ?? 0) +
      (draft.vectorTileLayers?.length ?? 0) +
      (draft.rasterLayers?.length ?? 0)
    );
  }, [draft.view.geometry, draft.view.points, draft.layers, draft.vectorTileLayers, draft.rasterLayers]);

  const liveAreaMu = useMemo(() => {
    const mode = draft.view.mode ?? 'pan';
    const pts = draft.view.points ?? [];
    if ((mode === 'polygon' && pts.length >= 3) || (mode === 'rectangle' && pts.length >= 2)) {
      const previewGeom = finishDrawing(mode, pts);
      return computeGeometryAreaMu(previewGeom);
    }
    return null;
  }, [draft.view.mode, draft.view.points]);

  const keyForFeature = useCallback((feature: Feature, index: number) => String((feature as Feature & { __mapKey?: string }).__mapKey ?? index), []);

  const selection = useMemo(() => {
    try {
      const snapshot = mapSnapshot(draft);
      const data = snapshot.features as unknown as { features: Feature[] };
      return {
        snapshot,
        count: data.features.length,
        vertices: data.features.reduce((sum, feature) => sum + geometryVertices(feature.geometry), 0),
        polygon: data.features.some((feature) => polygon(feature.geometry)),
        error: null,
      };
    } catch (cause) {
      return { snapshot: null, count: 0, vertices: 0, polygon: false, error: cause instanceof Error ? cause.message : '请选择范围。' };
    }
  }, [draft.label, draft.selection, draft.layers, draft.selected, draft.identifiedTileFeature, draft.basemap, draft.location, draft.view.geometry, draft.view.geometryApproximate]);

  // Resolve details of currently selected features for the single unified Selection Action Bar
  const selectedContext = useMemo(() => {
    if (!draft.selected.length) return null;
    const selectedSet = new Set(draft.selected);
    const matched: Array<{
      key: string;
      layerId: string;
      label: string;
      areaMu: number | null;
      agriPlotId?: string;
      agriGeometryId?: string;
      parcelUid?: string;
      membershipRole?: string;
      qaFlag?: string;
      coordSourceGrade?: string;
      versionNo?: number;
      hasSurveyBase?: boolean;
      agriPlotName?: string;
      isAgri: boolean;
      feature: Feature;
    }> = [];
    for (const layer of draft.layers) {
      const isAgri = isAgriLayerId(layer.id);
      layer.data.features.forEach((feat, idx) => {
        const key = featureKey(layer.id, idx, feat);
        if (selectedSet.has(key)) {
          const props = (feat.properties ?? {}) as Record<string, unknown>;
          const propName = extractFeatureDisplayName(feat, layer.label, idx, layer.data.features.length);
          const parcelUid = extractFeatureParcelUid(feat, layer.id) ?? undefined;
          // Use per-parcel geodesic area_mu (NEVER whole-farm computed_area_mu!)
          const areaMu = typeof props.geom_area_mu === 'number'
            ? props.geom_area_mu
            : computeGeometryAreaMu(feat.geometry);
          matched.push({
            key,
            layerId: layer.id,
            label: propName,
            areaMu,
            agriPlotId: layer.agriPlotId ?? (typeof props.plot_id === 'string' ? props.plot_id : undefined),
            agriGeometryId: parcelUid ?? layer.agriGeometryId,
            parcelUid,
            membershipRole: typeof props.membership_role === 'string' ? props.membership_role : undefined,
            qaFlag: typeof props.qa_flag === 'string' ? props.qa_flag : undefined,
            coordSourceGrade: typeof props.coord_source_grade === 'string' ? props.coord_source_grade : undefined,
            versionNo: typeof props.version_no === 'number' ? props.version_no : undefined,
            hasSurveyBase: props.has_survey_base === true,
            agriPlotName: layer.agriPlotName ?? (typeof props.plot_name === 'string' ? props.plot_name : undefined),
            isAgri,
            feature: feat,
          });
        }
      });
    }
    if (!matched.length) return null;
    const areas = matched.map((m) => m.areaMu).filter((a): a is number => a !== null);
    const totalAreaMu = areas.length > 0 ? Number(areas.reduce((s, a) => s + a, 0).toFixed(2)) : null;
    const single = matched.length === 1 ? matched[0] : null;
    const agriItems = matched.filter((m) => m.isAgri && m.parcelUid && m.agriPlotId);
    const uniquePlotIds = [...new Set(agriItems.map((m) => m.agriPlotId!))];
    const sharedAgriPlotId = agriItems.length === matched.length && uniquePlotIds.length === 1 ? uniquePlotIds[0] : null;
    return {
      items: matched,
      agriItems,
      sharedAgriPlotId,
      features: matched.map((m) => m.feature),
      count: matched.length,
      single,
      totalAreaMu,
      deletableKeys: matched.map((m) => m.key),
      hasAgriSelected: matched.some((m) => m.isAgri),
    };
  }, [draft.selected, draft.layers]);

  const singleSelectedFeatureKey = selectedContext?.single?.key ?? null;
  useEffect(() => {
    setBarRenaming(null);
    setAttrsOpen(false);
    setZonalOpen(false);
    setZonalLoading(false);
    setZonalError(null);
    setZonalResults([]);
  }, [
    singleSelectedFeatureKey,
    draft.identifiedTileFeature?.layerId,
    draft.identifiedTileFeature?.fid,
    draft.identifiedRasterPoint?.layerId,
    draft.identifiedRasterPoint?.longitude,
    draft.identifiedRasterPoint?.latitude,
  ]);

  const tileIdentifyContext = useMemo(() => {
    if (selectedContext || !draft.identifiedTileFeature) return null;
    const item = draft.identifiedTileFeature;
    return {
      label: item.label || extractIdentifiedFeatureName(item.properties, item.fid, item.layerLabel),
      layerLabel: item.layerLabel,
      layerId: item.layerId,
      areaMu: item.areaMu,
      properties: nonInternalFeatureProperties(item.properties),
      geometry: item.geometry as Geometry | null,
    };
  }, [selectedContext, draft.identifiedTileFeature]);

  const selectedPolygonGeometry = useMemo(() => {
    if (selectedContext) {
      return extractSelectedPolygonGeometry(selectedContext.features.map((f) => f.geometry));
    }
    if (tileIdentifyContext?.geometry) {
      return extractSelectedPolygonGeometry([tileIdentifyContext.geometry]);
    }
    return null;
  }, [selectedContext, tileIdentifyContext]);

  const handleRunZonalStats = async () => {
    if (!selectedPolygonGeometry || visibleZonalRasters.length === 0) return;
    if (zonalOpen && zonalResults.length > 0 && !zonalLoading) {
      setZonalOpen(false);
      return;
    }
    setZonalOpen(true);
    setZonalLoading(true);
    setZonalError(null);
    try {
      const items = await Promise.all(
        visibleZonalRasters.map(async (raster) => {
          const res = parseRasterZonalResult(
            await apiRequest<unknown>(raster.zonalUrl!, {
              method: 'POST',
              body: JSON.stringify({
                geometry: selectedPolygonGeometry,
                variable: raster.variable ?? null,
                time_index: raster.timeIndex ?? 0,
              }),
            }),
          );
          return { layerId: raster.id, layerLabel: raster.label, result: res };
        }),
      );
      if (alive.current) {
        setZonalResults(items);
      }
    } catch (err) {
      if (alive.current) {
        setZonalError(err instanceof Error ? err.message : '区域统计计算失败。');
      }
    } finally {
      if (alive.current) {
        setZonalLoading(false);
      }
    }
  };

  const handleSendZonalToChat = async () => {
    if (zonalResults.length === 0) return;
    if (canQuote) {
      await useMapStore.getState().quote(sid);
    }
    const regionLabel = selectedContext
      ? (selectedContext.single ? selectedContext.single.label : `已选 ${selectedContext.count} 项`)
      : (tileIdentifyContext?.label ?? '所选地块');
    const areaMu = selectedContext ? selectedContext.totalAreaMu : (tileIdentifyContext?.areaMu ?? null);
    const md = formatZonalStatsMarkdown({ regionLabel, areaMu, results: zonalResults });
    const chat = useChatStore.getState();
    const curDraft = chat.sessions[sid]?.draft ?? '';
    const sep = curDraft && !curDraft.endsWith('\n') ? '\n\n' : '';
    chat.setDraft(`${curDraft}${sep}${md}`);
    useWorkbenchStore.getState().setMobileView('chat');
    requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
  };

  const activePropEntries = useMemo(() => {
    if (selectedContext?.single) {
      return nonInternalFeatureProperties(selectedContext.single.feature.properties as Record<string, unknown> | null | undefined);
    }
    return tileIdentifyContext?.properties ?? [];
  }, [selectedContext, tileIdentifyContext]);

  useEffect(() => {
    if (barRenaming) {
      requestAnimationFrame(() => {
        barRenameInputRef.current?.focus();
        barRenameInputRef.current?.select();
      });
    }
  }, [barRenaming?.featureKey]);

  const submitBarRename = async () => {
    if (!barRenaming || !selectedContext?.single) return;
    const single = selectedContext.single;
    const clean = barRenaming.draft.trim();
    if (!clean) {
      setBarRenaming((prev) => (prev ? { ...prev, error: '名称不能为空。' } : null));
      return;
    }
    if (single.isAgri && single.agriPlotId && single.agriGeometryId) {
      setBarRenaming((prev) => (prev ? { ...prev, saving: true, error: null } : null));
      try {
        await apiRequest(
          `/api/agri/plots/${encodeURIComponent(single.agriPlotId)}/parcels/${encodeURIComponent(single.agriGeometryId)}`,
          { method: 'PATCH', body: JSON.stringify({ name: clean }) },
        );
        if (!alive.current) return;
        useWorkbenchStore.getState().bumpAgriDataVersion();
        agriGeometries.refresh();
        setBarRenaming(null);
      } catch (cause) {
        if (!alive.current) return;
        setBarRenaming((prev) => (prev ? { ...prev, saving: false, error: cause instanceof Error ? cause.message : '重命名失败。' } : null));
      }
      return;
    }
    useMapStore.getState().renameFeature(sid, single.key, clean);
    setBarRenaming(null);
  };

  const needsTopology = selection.polygon && !capabilities.data?.dependencies.topology;

  // Dual-map parcel editor actions (batch status, vertex edit, split, merge, clip overlap, revert survey)
  const buildOverlapHighlightFc = (highlights?: Array<{ overlap_geojson?: Geometry }>) => {
    const feats: Feature[] = (highlights ?? [])
      .filter((h) => Boolean(h.overlap_geojson))
      .map((h, i) => ({ type: 'Feature', id: `ov_${i}`, properties: {}, geometry: h.overlap_geojson! }));
    return feats.length > 0 ? ({ type: 'FeatureCollection', features: feats } as FeatureCollection) : null;
  };

  const handleBatchSwitchRole = async (nextRole: 'confirmed' | 'candidate' | 'excluded') => {
    if (!selectedContext?.sharedAgriPlotId) return;
    const targets = selectedContext.agriItems
      .filter((it) => nextRole !== 'confirmed' || it.qaFlag !== 'sliver_quarantined')
      .map((it) => it.parcelUid!);
    if (!targets.length) {
      setBindError('所选田块均为 <10 m² 碎面隔离状态，禁止设为实种。');
      return;
    }
    setParcelSaving(true);
    setBindError(null);
    setOverlapConflict(null);
    try {
      const res = await apiRequest<{
        mode: 'committed' | 'preview';
        plan?: { blocking_reasons?: string[]; overlap_highlights?: Array<{ overlap_geojson?: Geometry }> };
      }>(`/api/agri/plots/${encodeURIComponent(selectedContext.sharedAgriPlotId)}/parcels/status`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: sid,
          targets,
          membership_role: nextRole,
          acknowledge_warnings: true,
        }),
      });
      if (res.mode === 'preview' && res.plan?.blocking_reasons?.length) {
        setOverlapConflict({
          plotId: selectedContext.sharedAgriPlotId,
          parcelUid: targets.length === 1 ? targets[0] : undefined,
          message: res.plan.blocking_reasons.join('；'),
          highlightsFc: buildOverlapHighlightFc(res.plan.overlap_highlights),
        });
        return;
      }
      useWorkbenchStore.getState().bumpAgriDataVersion();
      agriGeometries.refresh();
    } catch (cause) {
      setBindError(cause instanceof Error ? cause.message : '切换田块角色失败。');
    } finally {
      setParcelSaving(false);
    }
  };

  const launchVertexEditor = (
    plotId: string,
    parcelUid: string,
    parcelName: string,
    versionNo: number,
    feature: Feature,
    amapConfirmed: boolean,
  ) => {
    const geom = feature.geometry;
    const ring =
      geom?.type === 'Polygon'
        ? geom.coordinates[0]
        : geom?.type === 'MultiPolygon' && geom.coordinates.length === 1
        ? geom.coordinates[0][0]
        : null;
    if (!ring || ring.length < 4) {
      setBindError('仅支持单外环简单多边形进入交互顶点编辑。');
      return;
    }
    const isAmap = draft.basemap?.renderer === 'amap';
    if (isAmap && !amapConfirmed) {
      setAmapRiskConfirmPending({
        action: 'vertex_edit',
        plotId,
        parcelUid,
        parcelName,
        versionNo,
        feature,
      });
      return;
    }
    const openCoords = ring.slice(0, -1);
    const vertices: EditingVertexEntry[] = openCoords.map((pt, idx) => ({
      origIndex: idx,
      coord: (isAmap ? wgsToGcj([pt[0], pt[1]]) : [pt[0], pt[1]]) as [number, number],
      modified: false,
    }));
    setOverlapConflict(null);
    setVertexEditor({
      plotId,
      parcelUid,
      parcelName,
      expectedVersionNo: versionNo,
      editorCrs: isAmap ? 'GCJ02' : 'WGS84',
      amapRiskConfirmed: amapConfirmed,
      vertices,
      deletedOrigIndices: [],
    });
  };

  const launchSplitMode = (
    plotId: string,
    parcelUid: string,
    parcelName: string,
    versionNo: number,
    feature: Feature,
    amapConfirmed: boolean,
  ) => {
    const isAmap = draft.basemap?.renderer === 'amap';
    if (isAmap && !amapConfirmed) {
      setAmapRiskConfirmPending({
        action: 'split',
        plotId,
        parcelUid,
        parcelName,
        versionNo,
        feature,
      });
      return;
    }
    setVertexEditor(null);
    setSplitTarget({
      plotId,
      parcelUid,
      parcelName,
      expectedVersionNo: versionNo,
      editorCrs: isAmap ? 'GCJ02' : 'WGS84',
      amapRiskConfirmed: amapConfirmed,
    });
    useMapStore.getState().updateView(sid, { mode: 'path', points: [], geometry: null });
    mapActionRef.current?.setMode('path');
  };

  const saveVertexEdit = async () => {
    if (!vertexEditor) return;
    setParcelSaving(true);
    setBindError(null);
    setOverlapConflict(null);
    try {
      let patchBody: Record<string, unknown>;
      let candidateWgsGeom: Geometry | undefined;
      if (vertexEditor.editorCrs === 'GCJ02') {
        // Guardrail ③: Build incremental vertex_deltas so untouched WGS-84 coordinates stay bit-for-bit identical!
        const deltas: Array<Record<string, unknown>> = [];
        for (const delIdx of vertexEditor.deletedOrigIndices) {
          deltas.push({ op: 'delete', index: delIdx });
        }
        let lastKnownOrigIdx = 0;
        for (const v of vertexEditor.vertices) {
          if (v.origIndex !== null) {
            lastKnownOrigIdx = v.origIndex;
            if (v.modified) {
              deltas.push({ op: 'move', index: v.origIndex, gcj_coord: v.coord });
            }
          } else {
            deltas.push({ op: 'insert', after_index: lastKnownOrigIdx, gcj_coord: v.coord });
          }
        }
        if (deltas.length === 0) {
          setVertexEditor(null);
          return;
        }
        patchBody = {
          session_id: sid,
          vertex_deltas: deltas,
          editor_crs: 'GCJ02',
          amap_risk_confirmed: true,
          expected_version_no: vertexEditor.expectedVersionNo,
          acknowledge_warnings: false,
        };
      } else {
        const ring = [...vertexEditor.vertices.map((v) => v.coord), vertexEditor.vertices[0].coord];
        candidateWgsGeom = { type: 'Polygon', coordinates: [ring] };
        patchBody = {
          session_id: sid,
          geometry: candidateWgsGeom,
          editor_crs: 'WGS84',
          expected_version_no: vertexEditor.expectedVersionNo,
          acknowledge_warnings: false,
        };
      }

      const res = await apiRequest<{
        mode: 'committed' | 'preview';
        plan?: {
          plan_id: string;
          digest: string;
          can_commit: boolean;
          requires_warning_ack?: boolean;
          blocking_reasons?: string[];
          warnings?: Array<{ code: string; message: string }>;
          overlap_highlights?: Array<{ overlap_geojson?: Geometry }>;
        };
      }>(`/api/agri/plots/${encodeURIComponent(vertexEditor.plotId)}/parcels/${encodeURIComponent(vertexEditor.parcelUid)}`, {
        method: 'PATCH',
        body: JSON.stringify(patchBody),
      });

      if (res.mode === 'preview' && res.plan) {
        if (!res.plan.can_commit) {
          // Guardrail ⑥: >1.0 m² confirmed neighbor overlap -> highlight red & offer single-sided clip!
          setOverlapConflict({
            plotId: vertexEditor.plotId,
            parcelUid: vertexEditor.parcelUid,
            message: (res.plan.blocking_reasons ?? ['与相邻实种田块重叠 >1.0 m²']).join('；'),
            highlightsFc: buildOverlapHighlightFc(res.plan.overlap_highlights),
            pendingGeometry: candidateWgsGeom,
            editorCrs: vertexEditor.editorCrs,
          });
          return;
        }
        if (res.plan.requires_warning_ack) {
          // Guardrail ⑤: Hausdorff >15m or area drift >10% strong warning modal
          const driftMsg = res.plan.warnings?.map((w) => w.message).join('；') ?? '相对原始实测边界偏移超限，请确认是否继续保存近似版本';
          setDriftWarningPending({
            plotId: vertexEditor.plotId,
            planId: res.plan.plan_id,
            digest: res.plan.digest,
            message: driftMsg,
          });
          return;
        }
      }

      setVertexEditor(null);
      useWorkbenchStore.getState().bumpAgriDataVersion();
      agriGeometries.refresh();
    } catch (cause) {
      setBindError(cause instanceof Error ? cause.message : '保存田块顶点编辑失败。');
    } finally {
      setParcelSaving(false);
    }
  };

  const handleClipOverlapAndCommit = async () => {
    if (!overlapConflict?.parcelUid) return;
    setParcelSaving(true);
    setBindError(null);
    try {
      const res = await apiRequest<{
        mode: 'committed' | 'preview';
        plan?: { plan_id: string; digest: string; can_commit: boolean; blocking_reasons?: string[] };
      }>(`/api/agri/plots/${encodeURIComponent(overlapConflict.plotId)}/parcels/${encodeURIComponent(overlapConflict.parcelUid)}/clip`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: sid,
          ...(overlapConflict.pendingGeometry ? { geometry: overlapConflict.pendingGeometry } : {}),
          editor_crs: overlapConflict.editorCrs ?? 'WGS84',
          amap_risk_confirmed: true,
          acknowledge_warnings: true,
        }),
      });
      if (res.mode === 'preview' && res.plan && !res.plan.can_commit) {
        throw new Error((res.plan.blocking_reasons ?? ['裁剪后仍存在冲突']).join('；'));
      }
      setOverlapConflict(null);
      setVertexEditor(null);
      useWorkbenchStore.getState().bumpAgriDataVersion();
      agriGeometries.refresh();
    } catch (cause) {
      setBindError(cause instanceof Error ? cause.message : '单向沿邻块边界裁剪失败。');
    } finally {
      setParcelSaving(false);
    }
  };

  const handleRevertToSurvey = async (plotId: string, parcelUid: string) => {
    setParcelSaving(true);
    setBindError(null);
    try {
      await apiRequest(`/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(parcelUid)}/revert-survey`, {
        method: 'POST',
        body: JSON.stringify({ session_id: sid, acknowledge_warnings: true }),
      });
      setVertexEditor(null);
      setOverlapConflict(null);
      useWorkbenchStore.getState().bumpAgriDataVersion();
      agriGeometries.refresh();
    } catch (cause) {
      setBindError(cause instanceof Error ? cause.message : '回退原始实测边界失败。');
    } finally {
      setParcelSaving(false);
    }
  };

  const handleMergeSelectedParcels = async () => {
    if (!selectedContext?.sharedAgriPlotId || selectedContext.agriItems.length < 2) return;
    const targets = selectedContext.agriItems.map((it) => it.parcelUid!);
    setParcelSaving(true);
    setBindError(null);
    try {
      const res = await apiRequest<{ mode: string; plan?: { blocking_reasons?: string[] } }>(
        `/api/agri/plots/${encodeURIComponent(selectedContext.sharedAgriPlotId)}/parcels/merge`,
        {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            targets,
            acknowledge_warnings: true,
          }),
        },
      );
      if (res.mode === 'preview' && res.plan?.blocking_reasons?.length) {
        throw new Error(res.plan.blocking_reasons.join('；'));
      }
      useMapStore.getState().selectOnlyFeature(sid, null);
      useWorkbenchStore.getState().bumpAgriDataVersion();
      agriGeometries.refresh();
    } catch (cause) {
      setBindError(cause instanceof Error ? cause.message : '合并相邻田块失败（请确认所选田块相邻或相交成单一多边形）。');
    } finally {
      setParcelSaving(false);
    }
  };

  const editingParcelOverlay = useMemo<EditingParcelOverlay | null>(() => {
    if (!vertexEditor) return null;
    return {
      parcelUid: vertexEditor.parcelUid,
      vertices: vertexEditor.vertices,
      onMoveVertex: (idx, nextCoord) => {
        setVertexEditor((prev) => {
          if (!prev) return null;
          const nextVerts = prev.vertices.map((v, i) => (i === idx ? { ...v, coord: nextCoord, modified: true } : v));
          return { ...prev, vertices: nextVerts };
        });
      },
      onInsertVertex: (afterIdx, nextCoord) => {
        setVertexEditor((prev) => {
          if (!prev) return null;
          const nextVerts = [...prev.vertices];
          nextVerts.splice(afterIdx + 1, 0, { origIndex: null, coord: nextCoord, modified: true });
          return { ...prev, vertices: nextVerts };
        });
      },
      onDeleteVertex: (idx) => {
        setVertexEditor((prev) => {
          if (!prev || prev.vertices.length <= 3) return prev;
          const target = prev.vertices[idx];
          const deleted = target.origIndex !== null ? [...prev.deletedOrigIndices, target.origIndex] : prev.deletedOrigIndices;
          const nextVerts = prev.vertices.filter((_, i) => i !== idx);
          return { ...prev, vertices: nextVerts, deletedOrigIndices: deleted };
        });
      },
    };
  }, [vertexEditor]);

  const quote = async () => {
    const ticket = useChatStore.getState().navigationVersion;
    const done = await useMapStore.getState().quote(sid);
    const chat = useChatStore.getState();
    if (done && alive.current && identity === chat.identityVersion && ticket === chat.navigationVersion && sid === chat.activeSessionId) {
      useWorkbenchStore.getState().setMobileView('chat');
      requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
    }
  };

  const handleSendSingleFeature = useCallback(async (key: string) => {
    useMapStore.getState().selectOnlyFeature(sid, key);
    useMapStore.getState().setSelection(sid, 'features');
    useMapStore.getState().updateView(sid, { points: [], geometry: null, selectedKey: key });
    const ticket = useChatStore.getState().navigationVersion;
    const done = await useMapStore.getState().quote(sid);
    const chat = useChatStore.getState();
    if (done && alive.current && identity === chat.identityVersion && ticket === chat.navigationVersion && sid === chat.activeSessionId) {
      useWorkbenchStore.getState().setMobileView('chat');
      requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
    }
  }, [sid, identity]);

  const handleOpenAgriPlot = useCallback((plotId: string) => {
    useWorkbenchStore.getState().openAgriPlot(plotId);
  }, []);

  const handleVectorUpload = (files: File[]) => {
    if (!files.length) return;
    useUploadStore.getState().enqueue(files, sid, 'data', 'map');
  };

  const handleTogglePopover = (panel: 'layers' | 'basemap') => {
    setActivePopover((prev) => (prev === panel ? null : panel));
  };

  const handleClearSelection = useCallback(() => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      useMapStore.getState().selectOnlyFeature(sid, null);
      setAttrsOpen(false);
    }
  }, [sid, identity, navigation]);

  const handleMapOverlayClick = useCallback(
    async (longitude: number, latitude: number) => {
      if (isDrawing || (visibleVectorTileLayers.length === 0 && visibleQueryableRasters.length === 0)) return;
      tilePointAbort.current?.abort();
      const controller = new AbortController();
      tilePointAbort.current = controller;
      const zoom = Math.max(0, Math.min(20, Math.round(draft.view.zoom ?? 14)));

      for (let i = visibleVectorTileLayers.length - 1; i >= 0; i -= 1) {
        if (controller.signal.aborted) return;
        const targetLayer = visibleVectorTileLayers[i];
        const qs = new URLSearchParams({
          longitude: String(longitude),
          latitude: String(latitude),
          zoom: String(zoom),
        });
        if (targetLayer.filterField && targetLayer.filterValue) {
          qs.set('filter_field', targetLayer.filterField);
          qs.set('filter_value', targetLayer.filterValue);
        }
        const sep = targetLayer.pointUrl.includes('?') ? '&' : '?';
        try {
          const point = parseVectorPoint(
            await apiRequest<unknown>(`${targetLayer.pointUrl}${sep}${qs}`, { signal: controller.signal }),
          );
          if (!alive.current || controller.signal.aborted) return;
          if (point.found) {
            const resolvedProps = (point.properties as Record<string, unknown> | undefined) ?? {};
            const resolvedFid = point.fid ?? 0;
            useMapStore.getState().setIdentifiedTileFeature(sid, {
              layerId: targetLayer.id,
              layerLabel: targetLayer.label,
              tileId: targetLayer.tileId,
              fid: resolvedFid,
              label: point.label || extractIdentifiedFeatureName(resolvedProps, resolvedFid, targetLayer.label),
              properties: resolvedProps,
              areaMu: point.area_mu ?? null,
              geometry: (point.geometry as unknown as Geometry | null) ?? null,
              longitude,
              latitude,
            });
            return;
          }
        } catch {
          if (controller.signal.aborted) return;
        }
      }

      if (!alive.current || controller.signal.aborted) return;
      useMapStore.getState().setIdentifiedTileFeature(sid, null);

      for (let i = visibleQueryableRasters.length - 1; i >= 0; i -= 1) {
        if (controller.signal.aborted) return;
        const raster = visibleQueryableRasters[i];
        if (!raster.pointUrl) continue;
        const qs = new URLSearchParams({ longitude: String(longitude), latitude: String(latitude) });
        const sep = raster.pointUrl.includes('?') ? '&' : '?';
        try {
          const pt = parseRasterPoint(
            await apiRequest<unknown>(`${raster.pointUrl}${sep}${qs}`, { signal: controller.signal }),
          );
          if (!alive.current || controller.signal.aborted) return;
          if (pt.inside) {
            useMapStore.getState().setIdentifiedRasterPoint(sid, {
              layerId: raster.id,
              layerLabel: raster.label,
              longitude: pt.longitude,
              latitude: pt.latitude,
              crs: pt.crs ?? null,
              column: pt.column ?? null,
              row: pt.row ?? null,
              bands: pt.bands ?? [],
            });
            return;
          }
        } catch {
          if (controller.signal.aborted) return;
        }
      }

      if (alive.current && !controller.signal.aborted) {
        useMapStore.getState().setIdentifiedRasterPoint(sid, null);
      }
    },
    [sid, isDrawing, visibleVectorTileLayers, visibleQueryableRasters, draft.view.zoom],
  );

  const handleFocusSelected = () => {
    if (selectedContext?.features.length) {
      const target = computeGeoJsonCenterAndZoom({ type: 'FeatureCollection', features: selectedContext.features });
      if (target) {
        useMapStore.getState().focus(sid, target.center[0], target.center[1], target.zoom);
      }
      return;
    }
    if (tileIdentifyContext?.geometry) {
      const target = computeGeoJsonCenterAndZoom({
        type: 'FeatureCollection',
        features: [{ type: 'Feature', properties: {}, geometry: tileIdentifyContext.geometry }],
      });
      if (target) {
        useMapStore.getState().focus(sid, target.center[0], target.center[1], target.zoom);
      }
    }
  };

  const isAmapRaster = draft.basemap?.renderer === 'amap' && activeRasters.length > 0;
  const hasVectorTileOverlay = visibleVectorTileLayers.length > 0;
  const canQuote = !selection.error && !needsTopology && !draft.creating;

  useEffect(() => {
    setViewerError(null);
  }, [draft.basemap?.provider, draft.basemap?.revision, mapConfigVersion]);

  const mapErrorMessage = viewerError ?? storeError ?? draft.error ?? bindError ?? capabilities.error;
  const dismissMapError = () => {
    setViewerError(null);
    setBindError(null);
    useMapStore.getState().setError(sid, null);
    if (useMapStore.getState().error) useMapStore.setState({ error: null });
  };

  return (
    <TooltipProvider delayDuration={150}>
      <section className="relative flex h-full min-h-0 w-full flex-col" aria-label="地图工作区">
        {!ready && mapErrorMessage && (
          <div className="shrink-0 space-y-1.5 p-1.5 pb-1">
            <ErrorNotice message={mapErrorMessage} onClose={dismissMapError} />
          </div>
        )}
        {isAmapRaster && (
          <div role="status" className="mb-1 flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/30 px-3 py-1.5 text-xs text-muted-foreground">
            <span>
              {hasVectorTileOverlay
                ? '当前使用高德底图，矢量瓦片与栅格影像已自动对齐显示（原数据保持 WGS84）。'
                : '当前使用高德底图，栅格影像已自动对齐显示（原数据保持 WGS84）。'}
            </span>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button size="sm" variant="outline" className="h-6 px-2 text-xs" onClick={() => setActivePopover('basemap')}>切换底图</Button>
              <Button size="sm" variant="outline" className="h-6 px-2 text-xs" onClick={() => setBasemap(null)}>关闭底图</Button>
            </div>
          </div>
        )}
        {!ready ? <Loading text="加载中…" /> : (
          <div className="relative isolate min-h-64 flex-1 w-full overflow-hidden bg-muted">
            <Suspense fallback={<Loading text="加载地图…" />}>
              <MapViewer
                geoJson={collection}
                initialState={draft.view}
                selectedKeys={draft.selected}
                onSelectFeature={handleSelectFeature}
                onClearSelection={handleClearSelection}
                onSendFeature={handleSendSingleFeature}
                onOpenAgriPlot={handleOpenAgriPlot}
                onStateChange={record}
                onFinishDrawing={handleFinishDrawing}
                viewRequest={draft.focus}
                onViewRequestApplied={acknowledgeFocus}
                sessionId={sid}
                basemap={draft.basemap}
                fitData={false}
                featureKey={keyForFeature}
                fullCanvas={true}
                actionRef={mapActionRef}
                className="h-full w-full"
                onDeleteFeature={handleDeleteFeature}
                location={draft.location}
                rasterLayers={activeRasters}
                featureStyle={featureStyle}
                onRasterClick={visibleVectorTileLayers.length > 0 || visibleQueryableRasters.length > 0 ? (lng, lat) => { void handleMapOverlayClick(lng, lat); } : undefined}
                drawingVisible={draft.drawingVisible !== false}
                editingParcel={editingParcelOverlay}
                overlapHighlights={overlapConflict?.highlightsFc ?? null}
                onError={setViewerError}
              />
            </Suspense>

            {/* Top-Left Zone: Clean Search Bar + Pending Plot Bind Banner */}
            <div className="pointer-events-none absolute top-3 left-3 z-[1000] flex max-w-[calc(100%-5rem)] flex-col items-start gap-2">
              <div className="pointer-events-auto flex flex-wrap items-center gap-1.5">
                <MapSearchBar sid={sid} onLocate={locate} isOpen={true} />
                {agriPlotsMeta.length > 0 && (
                  <>
                    <Button
                      type="button"
                      size="sm"
                      variant={boxSelectPending ? 'default' : 'outline'}
                      className="h-8 gap-1 rounded-lg bg-card/95 px-2.5 text-xs shadow-sm backdrop-blur"
                      onClick={() => {
                        if (boxSelectPending) {
                          handleCancelDraw();
                        } else {
                          setVertexEditor(null);
                          setSplitTarget(null);
                          setBoxSelectPending(true);
                          useMapStore.getState().updateView(sid, { mode: 'rectangle', points: [], geometry: null });
                          mapActionRef.current?.setMode('rectangle');
                        }
                      }}
                    >
                      <SquareDashedMousePointer className="h-3.5 w-3.5" />
                      {boxSelectPending ? '取消框选' : '框选田块'}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-8 gap-1 rounded-lg bg-card/95 px-2.5 text-xs shadow-sm backdrop-blur"
                      onClick={() =>
                        setInterchangeModal({
                          open: true,
                          tab: 'export',
                          plotId: selectedContext?.sharedAgriPlotId ?? agriPlotsMeta[0]?.id ?? '',
                          parcelUid: selectedContext?.single?.parcelUid ?? null,
                          parcelName: selectedContext?.single?.label ?? null,
                        })
                      }
                    >
                      <FileDiff className="h-3.5 w-3.5" />
                      三轨交换
                    </Button>
                  </>
                )}
              </div>

              {splitTarget && (
                <div
                  role="status"
                  className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/45 bg-card/95 px-3 py-1.5 text-xs shadow-md backdrop-blur"
                >
                  <Scissors className="h-3.5 w-3.5 text-amber-700" />
                  <span>
                    正在画线拆分「<strong>{splitTarget.parcelName}</strong>」：请穿过田块边界点击两端后完成折线
                  </span>
                  <Button size="sm" variant="ghost" className="h-6 px-2 text-xs" onClick={handleCancelDraw}>
                    取消拆分
                  </Button>
                </div>
              )}

              {vertexEditor && (
                <div
                  role="region"
                  aria-label="田块顶点编辑操作条"
                  className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/50 bg-card/95 px-3 py-1.5 text-xs shadow-md backdrop-blur"
                >
                  <Pencil className="h-3.5 w-3.5 text-amber-700" />
                  <span>
                    编辑「<strong>{vertexEditor.parcelName}</strong>」({vertexEditor.vertices.length} 顶点 ·{' '}
                    {vertexEditor.editorCrs === 'GCJ02' ? '高德 GCJ-02 增量降级模式' : 'Leaflet WGS-84 无损模式'})
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    className="h-6 px-2.5 text-xs"
                    disabled={parcelSaving}
                    onClick={() => void saveVertexEdit()}
                  >
                    {parcelSaving ? '校验保存中…' : '预演并保存边界'}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-xs"
                    disabled={parcelSaving}
                    onClick={() => {
                      setVertexEditor(null);
                      setOverlapConflict(null);
                    }}
                  >
                    放弃草稿
                  </Button>
                </div>
              )}

              {overlapConflict && (
                <div
                  role="alert"
                  className="pointer-events-auto max-w-md space-y-1.5 rounded-lg border border-destructive/50 bg-card/95 p-2.5 text-xs shadow-lg backdrop-blur"
                >
                  <div className="font-semibold text-destructive">实种田块重叠阻断 (&gt; 1.0 m²)</div>
                  <p className="text-[11px] text-foreground/90">{overlapConflict.message}</p>
                  <div className="flex flex-wrap justify-end gap-1.5">
                    {overlapConflict.parcelUid && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-6 gap-1 px-2 text-[11px] text-emerald-700"
                        disabled={parcelSaving}
                        onClick={() => void handleClipOverlapAndCommit()}
                      >
                        <Crop className="h-3 w-3" />
                        沿实种邻块边界单向裁剪并提交
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 px-2 text-[11px]"
                      onClick={() => setOverlapConflict(null)}
                    >
                      关闭高亮
                    </Button>
                  </div>
                </div>
              )}

              {activeMapUploads > 0 && (
                <div
                  role="status"
                  className="pointer-events-auto flex items-center gap-1.5 rounded-lg border border-border bg-card/95 px-2.5 py-1.5 text-xs text-foreground shadow-md backdrop-blur"
                >
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-seal" />
                  <span>正在上传图层（{activeMapUploads} 个文件）…</span>
                </div>
              )}

              {buildingOverviewIds.length > 0 && (
                <div
                  role="status"
                  className="pointer-events-auto flex items-center gap-1.5 rounded-lg border border-border bg-card/95 px-2.5 py-1.5 text-xs text-foreground shadow-md backdrop-blur"
                >
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-seal" />
                  <span>正在构建高清概览…</span>
                </div>
              )}

              {draft.pendingPlotBind && (
                <div
                  role="status"
                  className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-lg border border-emerald-600/35 bg-card/95 px-3 py-1.5 text-xs shadow-md backdrop-blur"
                >
                  <Sprout className="h-3.5 w-3.5 shrink-0 text-emerald-700 dark:text-emerald-400" />
                  <span>
                    正在为地块「<strong>{draft.pendingPlotBind.plotName}</strong>」绘制边界，完成后自动保存
                  </span>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-xs text-muted-foreground hover:text-foreground"
                    onClick={() => {
                      useMapStore.getState().setPendingPlotBind(sid, null);
                      handleCancelDraw();
                    }}
                  >
                    取消
                  </Button>
                </div>
              )}
            </div>

            {/* Top-Right Zone: Compact 4-Icon Tool Dock + Unified Bottom-Center Drawing Bar */}
            <MapFloatingToolbar
              sid={sid}
              drawMode={draft.view.mode ?? 'pan'}
              onSelectDrawMode={(mode) => {
                setActivePopover(null);
                setNamingBar(null);
                useMapStore.getState().updateView(sid, { mode, points: [] });
                mapActionRef.current?.setMode(mode);
              }}
              pointsCount={draft.view.points?.length ?? 0}
              liveAreaMu={liveAreaMu}
              onFinishDraw={() => {
                mapActionRef.current?.finish();
              }}
              onCancelDraw={handleCancelDraw}
              activeBasemap={draft.basemap}
              preferredBasemap={draft.preferredBasemap ?? undefined}
              onSelectBasemap={setBasemap}
              onImportVector={handleVectorUpload}
              onUndo={handleUndo}
              canUndo={history.length > 0 || (draft.view.points?.length ?? 0) > 0}
              activePopover={activePopover}
              onTogglePopover={handleTogglePopover}
              onClosePopover={() => setActivePopover(null)}
              layersCount={totalLayersCount}
              uploadInputRef={uploadInputRef}
            />

            {/* Layers Manager Popover (mutually exclusive with Basemap switcher) */}
            <MapLayersPanel
              sid={sid}
              isOpen={activePopover === 'layers'}
              onClose={() => setActivePopover(null)}
              onFitView={() => mapActionRef.current?.fit()}
              onRefreshAgriPlots={() => agriGeometries.refresh()}
              onDeleteAgriLayer={handleDeleteAgriLayer}
              onStartDraw={() => {
                useMapStore.getState().updateView(sid, { mode: 'polygon', points: [] });
                mapActionRef.current?.setMode('polygon');
              }}
              onRequestUpload={() => uploadInputRef.current?.click()}
              initialLinkTarget={pendingLinkTarget}
              onConsumeInitialLink={() => setPendingLinkTarget(null)}
            />

            {/* Floating Dismissible Error Popup (below search bar, left of right toolbar/basemap menu) */}
            {mapErrorMessage && (
              <div className="pointer-events-auto absolute top-14 left-3 z-[950] max-w-[min(calc(100%-4.5rem),24rem)] space-y-1.5 rounded-xl bg-card/95 shadow-xl backdrop-blur">
                <ErrorNotice message={mapErrorMessage} onClose={dismissMapError} />
                {/PRJ|CRS|EPSG|编码|DBF|配套|SHP/i.test(mapErrorMessage) && (
                  <div className="flex justify-end px-2 pb-2">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 px-2.5 text-xs"
                      onClick={() => setAdvancedImportOpen(true)}
                    >
                      指定坐标系 / 编码重导
                    </Button>
                  </div>
                )}
              </div>
            )}

            {/* Bottom-Center Contextual Bar #2: Post-Draw Naming & Quick Link */}
            {!isDrawing && namingBar && (
              <div
                role="region"
                aria-label="绘制完成命名条"
                className="absolute bottom-4 left-1/2 z-[1000] w-[min(94%,26rem)] -translate-x-1/2 space-y-2 rounded-xl border border-border bg-card/95 p-2.5 text-xs shadow-xl backdrop-blur animate-in fade-in slide-in-from-bottom-2 duration-150"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-foreground">
                    {namingBar.kind === 'bound'
                      ? `已关联「${namingBar.boundPlotName}」，可修改名称`
                      : '为新绘制的图形命名'}
                  </span>
                  <div className="flex items-center gap-1.5">
                    {namingBar.estMu !== null && (
                      <span className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
                        图测 {namingBar.estMu} 亩
                      </span>
                    )}
                    <Button
                      type="button"
                      size="icon"
                      variant="ghost"
                      className="h-5 w-5 text-muted-foreground"
                      aria-label="关闭命名条"
                      onClick={() => setNamingBar(null)}
                    >
                      <X className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>

                <div className="flex items-center gap-1.5">
                  <Input
                    ref={namingInputRef}
                    aria-label="新绘制图形名称"
                    className="h-7 flex-1 text-xs"
                    placeholder="例如：东1号田"
                    value={namingBar.nameDraft}
                    onChange={(e) => setNamingBar((prev) => (prev ? { ...prev, nameDraft: e.target.value, error: null } : null))}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        void submitNamingBarSave();
                      } else if (e.key === 'Escape') {
                        setNamingBar(null);
                      }
                    }}
                  />
                  <Button
                    type="button"
                    size="sm"
                    className="h-7 shrink-0 px-2.5 text-xs"
                    disabled={namingBar.saving}
                    onClick={() => void submitNamingBarSave()}
                  >
                    保存名称
                  </Button>
                  {namingBar.kind === 'draw' ? (
                    <>
                      <Button
                        type="button"
                        size="sm"
                        variant={namingBar.linkOpen ? 'secondary' : 'outline'}
                        className="h-7 shrink-0 px-2 text-xs"
                        disabled={namingBar.saving}
                        onClick={openNamingBarLink}
                      >
                        关联地块
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        className="seal-btn h-7 shrink-0 gap-1 px-2 text-xs"
                        aria-label="从地图发送到对话"
                        disabled={namingBar.saving || !canQuote}
                        onClick={() => {
                          const clean = namingBar.nameDraft.trim();
                          if (clean && namingBar.layerId) {
                            useMapStore.getState().renameLayer(sid, namingBar.layerId, clean);
                          }
                          setNamingBar(null);
                          void quote();
                        }}
                      >
                        <Send className="h-3 w-3" />
                        引用
                      </Button>
                    </>
                  ) : (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 shrink-0 px-2 text-xs"
                      disabled={namingBar.saving || !namingBar.boundPlotId || !namingBar.boundPlotName}
                      onClick={() => {
                        if (namingBar.boundPlotId && namingBar.boundPlotName) {
                          useMapStore.getState().setPendingPlotBind(sid, {
                            plotId: namingBar.boundPlotId,
                            plotName: namingBar.boundPlotName,
                          });
                          setNamingBar(null);
                        }
                      }}
                    >
                      再画一块
                    </Button>
                  )}
                </div>

                {namingBar.linkOpen && namingBar.kind === 'draw' && (
                  <div className="space-y-1.5 rounded-lg border border-dashed border-border bg-muted/30 p-2">
                    <div className="flex gap-1">
                      <Button
                        type="button"
                        size="sm"
                        variant={namingBar.linkMode === 'existing' ? 'default' : 'outline'}
                        className="h-6 flex-1 px-2 text-[11px]"
                        disabled={namingBar.availablePlots.length === 0}
                        onClick={() => setNamingBar((prev) => (prev ? { ...prev, linkMode: 'existing' } : null))}
                      >
                        追加到已有地块
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant={namingBar.linkMode === 'new' ? 'default' : 'outline'}
                        className="h-6 flex-1 px-2 text-[11px]"
                        onClick={() => setNamingBar((prev) => (prev ? { ...prev, linkMode: 'new' } : null))}
                      >
                        新建农事地块
                      </Button>
                    </div>
                    {namingBar.linkMode === 'existing' ? (
                      <Select
                        value={namingBar.targetPlotId}
                        onValueChange={(value) => setNamingBar((prev) => (prev ? { ...prev, targetPlotId: value } : null))}
                      >
                        <SelectTrigger aria-label="命名条选择地块" size="sm" className="h-7 w-full text-xs">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {namingBar.availablePlots.map((p) => (
                            <SelectItem key={p.id} value={p.id}>
                              {p.name}{p.geometry_count ? `（已关联 ${p.geometry_count} 块）` : ''}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    ) : (
                      <Input
                        aria-label="命名条新建地块名称"
                        className="h-7 text-xs"
                        placeholder="农事地块名称"
                        value={namingBar.newPlotName}
                        onChange={(e) => setNamingBar((prev) => (prev ? { ...prev, newPlotName: e.target.value } : null))}
                      />
                    )}
                    <div className="flex justify-end">
                      <Button
                        type="button"
                        size="sm"
                        className="h-6 px-2.5 text-[11px]"
                        disabled={namingBar.saving}
                        onClick={() => void submitNamingBarLink()}
                      >
                        {namingBar.saving ? '关联中…' : '确认关联'}
                      </Button>
                    </div>
                  </div>
                )}

                {namingBar.error && <p className="text-destructive">{namingBar.error}</p>}
              </div>
            )}

            {/* Floating Choropleth & Raster Colorbar Legend */}
            {(layerStyleMeta.legends.length > 0 || rasterColorbars.length > 0) && (
              <div
                aria-label="地图图层图例"
                className="pointer-events-auto absolute bottom-4 left-3 z-[950] max-h-60 w-52 space-y-2.5 overflow-y-auto rounded-xl border border-border bg-card/95 p-2.5 text-[11px] shadow-lg backdrop-blur"
              >
                {layerStyleMeta.legends.map(({ layerId, layerLabel, field }) => (
                  <div key={`${layerId}:${field.name}`} className="space-y-1">
                    <div className="truncate font-semibold text-foreground" title={`${layerLabel} · ${field.name}`}>
                      {layerLabel} · {field.name}
                    </div>
                    <div className="space-y-0.5">
                      {(field.legend ?? []).map((item) => (
                        <div key={`${item.label}:${item.color}`} className="flex items-center gap-1.5">
                          <span
                            className="h-2.5 w-2.5 shrink-0 rounded-sm border border-black/15"
                            style={{ backgroundColor: item.color }}
                            aria-hidden="true"
                          />
                          <span className="truncate text-muted-foreground" title={item.label}>
                            {item.label}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}

                {rasterColorbars.map((bar) => (
                  <div key={bar.id} className="space-y-1">
                    <div className="truncate font-semibold text-foreground" title={`${bar.label} · 波段 ${bar.band}`}>
                      {bar.label} · 波段 {bar.band}{bar.unit ? ` (${bar.unit})` : ''}
                    </div>
                    <div
                      className="h-2.5 w-full rounded-sm border border-black/15"
                      style={{ backgroundImage: bar.gradient }}
                      aria-hidden="true"
                    />
                    <div className="flex justify-between font-mono text-[10px] text-muted-foreground">
                      <span>{Number(bar.vmin.toPrecision(4))}</span>
                      <span>{Number(bar.vmax.toPrecision(4))}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {/* Bottom-Center Contextual Bar #3: Single Unified Feature Selection Action Bar */}
            {!isDrawing && !namingBar && (selectedContext || tileIdentifyContext || draft.identifiedRasterPoint) && (
              <div
                role="region"
                aria-label="地图选区操作条"
                className="absolute bottom-4 left-1/2 z-[1000] flex w-max max-w-[calc(100%-8.5rem)] -translate-x-1/2 flex-wrap items-center justify-center gap-1.5 rounded-xl border border-border bg-card/95 px-2.5 py-1.5 text-xs shadow-xl backdrop-blur animate-in fade-in slide-in-from-bottom-2 duration-150"
              >
                {selectedContext && barRenaming && selectedContext.single && barRenaming.featureKey === selectedContext.single.key ? (
                  <div className="flex flex-wrap items-center gap-1">
                    <Input
                      ref={barRenameInputRef}
                      aria-label="重命名所选要素输入框"
                      className="h-7 w-36 text-xs"
                      value={barRenaming.draft}
                      disabled={barRenaming.saving}
                      onChange={(e) => setBarRenaming((prev) => (prev ? { ...prev, draft: e.target.value, error: null } : null))}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          void submitBarRename();
                        } else if (e.key === 'Escape') {
                          e.stopPropagation();
                          setBarRenaming(null);
                        }
                      }}
                    />
                    <Button
                      type="button"
                      size="icon"
                      variant="ghost"
                      className="h-7 w-7 rounded-lg text-emerald-700 hover:bg-emerald-500/10"
                      aria-label="确认重命名所选要素"
                      disabled={barRenaming.saving}
                      onClick={() => void submitBarRename()}
                    >
                      <Check className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      type="button"
                      size="icon"
                      variant="ghost"
                      className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                      aria-label="取消重命名所选要素"
                      disabled={barRenaming.saving}
                      onClick={() => setBarRenaming(null)}
                    >
                      <X className="h-3.5 w-3.5" />
                    </Button>
                    {barRenaming.error && (
                      <span className="text-[11px] text-destructive">{barRenaming.error}</span>
                    )}
                  </div>
                ) : selectedContext ? (
                  <>
                    <div className="flex min-w-0 items-center gap-1.5 pr-0.5">
                      <span
                        className="max-w-32 truncate font-medium text-foreground"
                        title={selectedContext.single ? selectedContext.single.label : `已选 ${selectedContext.count} 项`}
                      >
                        {selectedContext.single ? selectedContext.single.label : `已选 ${selectedContext.count} 项`}
                      </span>
                      {selectedContext.single?.isAgri &&
                        selectedContext.single.agriPlotName &&
                        selectedContext.single.agriPlotName !== selectedContext.single.label && (
                          <span
                            className="max-w-28 truncate text-[11px] text-muted-foreground"
                            title={`所属地块：${selectedContext.single.agriPlotName}`}
                          >
                            · {selectedContext.single.agriPlotName}
                          </span>
                        )}
                      {selectedContext.totalAreaMu !== null && (
                        <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
                          {selectedContext.single?.isAgri ? `${selectedContext.totalAreaMu} 亩` : `约 ${selectedContext.totalAreaMu} 亩`}
                        </span>
                      )}
                      {selectedContext.single?.membershipRole && (
                        <span className="shrink-0 rounded border border-emerald-600/30 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800 dark:text-emerald-300">
                          {selectedContext.single.qaFlag === 'sliver_quarantined'
                            ? '碎面隔离'
                            : selectedContext.single.membershipRole === 'confirmed'
                            ? '实种'
                            : selectedContext.single.membershipRole === 'excluded'
                            ? '排除'
                            : '候选'}
                          {selectedContext.single.versionNo ? ` · v${selectedContext.single.versionNo}` : ''}
                          {selectedContext.single.coordSourceGrade?.startsWith('gcj02_') ? ' · GCJ近似' : ''}
                        </span>
                      )}
                    </div>

                    {selectedContext.sharedAgriPlotId && (
                      <div className="flex items-center gap-1 border-r border-border/60 pr-1">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-[11px] text-emerald-700 hover:bg-emerald-500/10"
                          disabled={parcelSaving}
                          onClick={() => void handleBatchSwitchRole('confirmed')}
                        >
                          设为实种
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-7 px-1.5 text-[11px] text-sky-700 hover:bg-sky-500/10"
                          disabled={parcelSaving}
                          onClick={() => void handleBatchSwitchRole('candidate')}
                        >
                          候选
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-7 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                          disabled={parcelSaving}
                          onClick={() => void handleBatchSwitchRole('excluded')}
                        >
                          排除
                        </Button>
                        {selectedContext.agriItems.length >= 2 && (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-7 gap-1 px-2 text-[11px]"
                            disabled={parcelSaving}
                            onClick={() => void handleMergeSelectedParcels()}
                          >
                            <GitMerge className="h-3 w-3" />
                            合并 ({selectedContext.agriItems.length})
                          </Button>
                        )}
                      </div>
                    )}

                    {selectedContext.single?.isAgri && selectedContext.single.parcelUid && selectedContext.single.agriPlotId && (
                      <div className="flex items-center gap-1">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 gap-1 px-2 text-[11px]"
                          disabled={parcelSaving}
                          onClick={() =>
                            launchVertexEditor(
                              selectedContext.single!.agriPlotId!,
                              selectedContext.single!.parcelUid!,
                              selectedContext.single!.label,
                              selectedContext.single!.versionNo ?? 1,
                              selectedContext.single!.feature,
                              false,
                            )
                          }
                        >
                          <Pencil className="h-3 w-3" />
                          编辑顶点
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 gap-1 px-2 text-[11px]"
                          disabled={parcelSaving}
                          onClick={() =>
                            launchSplitMode(
                              selectedContext.single!.agriPlotId!,
                              selectedContext.single!.parcelUid!,
                              selectedContext.single!.label,
                              selectedContext.single!.versionNo ?? 1,
                              selectedContext.single!.feature,
                              false,
                            )
                          }
                        >
                          <Scissors className="h-3 w-3" />
                          拆分
                        </Button>
                        {selectedContext.single.hasSurveyBase &&
                          selectedContext.single.coordSourceGrade?.startsWith('gcj02_') && (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              className="h-7 gap-1 px-2 text-[11px] text-amber-800"
                              disabled={parcelSaving}
                              onClick={() =>
                                void handleRevertToSurvey(
                                  selectedContext.single!.agriPlotId!,
                                  selectedContext.single!.parcelUid!,
                                )
                              }
                            >
                              <RotateCcw className="h-3 w-3" />
                              回退实测
                            </Button>
                          )}
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <Button
                              type="button"
                              size="icon"
                              variant="ghost"
                              className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                              aria-label="查看田块版本与血缘历史"
                              onClick={() =>
                                setInterchangeModal({
                                  open: true,
                                  tab: 'history',
                                  plotId: selectedContext.single!.agriPlotId!,
                                  parcelUid: selectedContext.single!.parcelUid!,
                                  parcelName: selectedContext.single!.label,
                                })
                              }
                            >
                              <History className="h-3.5 w-3.5" />
                            </Button>
                          </TooltipTrigger>
                          <TooltipContent side="top">版本与血缘历史</TooltipContent>
                        </Tooltip>
                      </div>
                    )}

                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className="inline-flex">
                          <Button
                            type="button"
                            size="sm"
                            className="seal-btn h-7 gap-1 px-2.5 text-xs"
                            disabled={!canQuote}
                            aria-label="从地图发送到对话"
                            onClick={() => { void quote(); }}
                          >
                            <Send className="h-3 w-3" />
                            引用到对话
                          </Button>
                        </span>
                      </TooltipTrigger>
                      {(needsTopology || selection.error) && (
                        <TooltipContent side="top">
                          {needsTopology
                            ? '后端缺少空间拓扑校验依赖（shapely），暂不可发送多边形选区'
                            : selection.error}
                        </TooltipContent>
                      )}
                    </Tooltip>

                    {activePropEntries.length > 0 && (
                      <Button
                        type="button"
                        size="sm"
                        variant={attrsOpen ? 'secondary' : 'outline'}
                        className="h-7 gap-1 px-2 text-xs"
                        aria-expanded={attrsOpen}
                        onClick={() => setAttrsOpen((prev) => !prev)}
                      >
                        <span>属性</span>
                        <ChevronDown className={`h-3 w-3 transition-transform ${attrsOpen ? 'rotate-180' : ''}`} />
                      </Button>
                    )}

                    {selectedPolygonGeometry && visibleZonalRasters.length > 0 && (
                      <Button
                        type="button"
                        size="sm"
                        variant={zonalOpen ? 'secondary' : 'outline'}
                        className="h-7 gap-1 px-2 text-xs"
                        aria-expanded={zonalOpen}
                        disabled={zonalLoading}
                        onClick={() => { void handleRunZonalStats(); }}
                      >
                        {zonalLoading ? <Loader2 className="h-3 w-3 animate-spin" /> : <BarChart3 className="h-3 w-3" />}
                        区域统计
                      </Button>
                    )}

                    {selectedContext.single?.isAgri && selectedContext.single.agriPlotId && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 gap-1 px-2 text-xs text-emerald-700 hover:text-emerald-800 dark:text-emerald-400"
                        onClick={() => handleOpenAgriPlot(selectedContext.single!.agriPlotId!)}
                      >
                        <Sprout className="h-3 w-3" />
                        查看农事
                      </Button>
                    )}

                    {selectedContext.single && !selectedContext.single.isAgri && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 gap-1 px-2 text-xs"
                        onClick={() => {
                          const key = selectedContext.single!.key;
                          const colonIdx = key.lastIndexOf(':');
                          const idx = colonIdx >= 0 ? Number(key.slice(colonIdx + 1)) : undefined;
                          setPendingLinkTarget({
                            layerId: selectedContext.single!.layerId,
                            featureIndex: idx !== undefined && Number.isSafeInteger(idx) ? idx : undefined,
                          });
                          setActivePopover('layers');
                        }}
                      >
                        <Link2 className="h-3 w-3" />
                        关联地块
                      </Button>
                    )}

                    <div className="flex shrink-0 items-center gap-0.5">
                      {selectedContext.single && (!selectedContext.single.isAgri || Boolean(selectedContext.single.agriGeometryId)) && (
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <Button
                              type="button"
                              size="icon"
                              variant="ghost"
                              className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                              aria-label="重命名所选要素"
                              onClick={() => {
                                setBarRenaming({
                                  featureKey: selectedContext.single!.key,
                                  draft: selectedContext.single!.label,
                                  saving: false,
                                  error: null,
                                });
                              }}
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </Button>
                          </TooltipTrigger>
                          <TooltipContent side="top">重命名</TooltipContent>
                        </Tooltip>
                      )}

                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                            aria-label="下载所选矢量"
                            onClick={() => {
                              const stem = selectedContext.single
                                ? selectedContext.single.label
                                : `${selectedContext.items[0]?.label ?? '选区'}等${selectedContext.count}项`;
                              const feats = selectedContext.items.map((m) => ({
                                ...m.feature,
                                properties: { ...(m.feature.properties ?? {}), name: m.label },
                              }));
                              downloadFeaturesAsGeoJson(feats, stem);
                            }}
                          >
                            <Download className="h-3.5 w-3.5" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent side="top">下载 GeoJSON</TooltipContent>
                      </Tooltip>

                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                            aria-label="定位到所选要素"
                            onClick={handleFocusSelected}
                          >
                            <Locate className="h-3.5 w-3.5" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent side="top">居中定位</TooltipContent>
                      </Tooltip>

                      {selectedContext.deletableKeys.length > 0 && (
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <Button
                              type="button"
                              size="icon"
                              variant="ghost"
                              className="h-7 w-7 rounded-lg text-muted-foreground hover:text-destructive"
                              aria-label="删除所选要素"
                              onClick={() => {
                                const indexOf = (key: string) => {
                                  const sep = key.lastIndexOf(':');
                                  const num = sep >= 0 ? Number(key.slice(sep + 1)) : -1;
                                  return Number.isSafeInteger(num) ? num : -1;
                                };
                                [...selectedContext.deletableKeys]
                                  .sort((a, b) => indexOf(b) - indexOf(a))
                                  .forEach((k) => handleDeleteFeature(k));
                              }}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </TooltipTrigger>
                          <TooltipContent side="top">
                            {selectedContext.hasAgriSelected
                              ? '删除地块边界（保留农事记录，可 Ctrl+Z 撤销）'
                              : '删除所选图形 (可 Ctrl+Z 撤销)'}
                          </TooltipContent>
                        </Tooltip>
                      )}

                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                            aria-label="取消选择"
                            onClick={handleClearSelection}
                          >
                            <X className="h-3.5 w-3.5" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent side="top">取消选择（点击空白处或按 Esc）</TooltipContent>
                      </Tooltip>
                    </div>
                  </>
                ) : tileIdentifyContext ? (
                  <>
                    <div className="flex min-w-0 items-center gap-1.5 pr-0.5">
                      <span className="max-w-36 truncate font-medium text-foreground" title={tileIdentifyContext.label}>
                        {tileIdentifyContext.label}
                      </span>
                      <span className="max-w-24 truncate text-[11px] text-muted-foreground" title={tileIdentifyContext.layerLabel}>
                        · {tileIdentifyContext.layerLabel}
                      </span>
                      {tileIdentifyContext.areaMu !== null && (
                        <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
                          约 {tileIdentifyContext.areaMu} 亩
                        </span>
                      )}
                    </div>

                    <Button
                      type="button"
                      size="sm"
                      className="seal-btn h-7 gap-1 px-2.5 text-xs"
                      disabled={!canQuote}
                      aria-label="从地图发送到对话"
                      onClick={() => { void quote(); }}
                    >
                      <Send className="h-3 w-3" />
                      引用到对话
                    </Button>

                    {activePropEntries.length > 0 && (
                      <Button
                        type="button"
                        size="sm"
                        variant={attrsOpen ? 'secondary' : 'outline'}
                        className="h-7 gap-1 px-2 text-xs"
                        aria-expanded={attrsOpen}
                        onClick={() => setAttrsOpen((prev) => !prev)}
                      >
                        <span>属性</span>
                        <ChevronDown className={`h-3 w-3 transition-transform ${attrsOpen ? 'rotate-180' : ''}`} />
                      </Button>
                    )}

                    {selectedPolygonGeometry && visibleZonalRasters.length > 0 && (
                      <Button
                        type="button"
                        size="sm"
                        variant={zonalOpen ? 'secondary' : 'outline'}
                        className="h-7 gap-1 px-2 text-xs"
                        aria-expanded={zonalOpen}
                        disabled={zonalLoading}
                        onClick={() => { void handleRunZonalStats(); }}
                      >
                        {zonalLoading ? <Loader2 className="h-3 w-3 animate-spin" /> : <BarChart3 className="h-3 w-3" />}
                        区域统计
                      </Button>
                    )}

                    {tileIdentifyContext.geometry && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 gap-1 px-2 text-xs"
                        onClick={() => {
                          setPendingLinkTarget({
                            layerId: tileIdentifyContext.layerId,
                            customGeometry: {
                              name: tileIdentifyContext.label,
                              geometry: tileIdentifyContext.geometry!,
                              areaMu: tileIdentifyContext.areaMu,
                            },
                          });
                          setActivePopover('layers');
                        }}
                      >
                        <Link2 className="h-3 w-3" />
                        关联地块
                      </Button>
                    )}

                    <div className="flex shrink-0 items-center gap-0.5">
                      {tileIdentifyContext.geometry && (
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <Button
                              type="button"
                              size="icon"
                              variant="ghost"
                              className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                              aria-label="下载所选矢量"
                              onClick={() => {
                                downloadFeaturesAsGeoJson(
                                  [
                                    {
                                      type: 'Feature',
                                      properties: {
                                        ...draft.identifiedTileFeature?.properties,
                                        name: tileIdentifyContext.label,
                                      },
                                      geometry: tileIdentifyContext.geometry!,
                                    },
                                  ],
                                  tileIdentifyContext.label,
                                );
                              }}
                            >
                              <Download className="h-3.5 w-3.5" />
                            </Button>
                          </TooltipTrigger>
                          <TooltipContent side="top">下载 GeoJSON</TooltipContent>
                        </Tooltip>
                      )}

                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                            aria-label="定位到所选要素"
                            onClick={handleFocusSelected}
                          >
                            <Locate className="h-3.5 w-3.5" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent side="top">居中定位</TooltipContent>
                      </Tooltip>

                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                            aria-label="取消选择"
                            onClick={handleClearSelection}
                          >
                            <X className="h-3.5 w-3.5" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent side="top">取消选择（点击空白处或按 Esc）</TooltipContent>
                      </Tooltip>
                    </div>
                  </>
                ) : draft.identifiedRasterPoint ? (
                  <>
                    {(() => {
                      const rp = draft.identifiedRasterPoint!;
                      const rasterLayer = (draft.rasterLayers ?? []).find((r) => r.id === rp.layerId);
                      const activeBandNum = rasterLayer?.band ?? 1;
                      const primaryBand = rp.bands.find((b) => b.band === activeBandNum) ?? rp.bands[0];
                      return (
                        <>
                          <div className="flex min-w-0 items-center gap-1.5 pr-0.5">
                            <span className="max-w-36 truncate font-medium text-foreground" title={rp.layerLabel}>
                              {rp.layerLabel}
                            </span>
                            {primaryBand && (
                              <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground">
                                {primaryBand.is_nodata
                                  ? `B${primaryBand.band}: NoData`
                                  : `B${primaryBand.band}: ${display(primaryBand.physical_value)}${primaryBand.unit ? ` ${primaryBand.unit}` : ''}`}
                              </span>
                            )}
                            <span className="hidden sm:inline text-[11px] text-muted-foreground">
                              {rp.longitude.toFixed(4)}, {rp.latitude.toFixed(4)}
                            </span>
                          </div>
                          {rp.bands.length > 0 && (
                            <Button
                              type="button"
                              size="sm"
                              variant={attrsOpen ? 'secondary' : 'outline'}
                              className="h-7 gap-1 px-2 text-xs"
                              aria-expanded={attrsOpen}
                              onClick={() => setAttrsOpen((prev) => !prev)}
                            >
                              <span>像元详情</span>
                              <ChevronDown className={`h-3 w-3 transition-transform ${attrsOpen ? 'rotate-180' : ''}`} />
                            </Button>
                          )}
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <Button
                                type="button"
                                size="icon"
                                variant="ghost"
                                className="h-7 w-7 rounded-lg text-muted-foreground hover:text-foreground"
                                aria-label="取消选择"
                                onClick={handleClearSelection}
                              >
                                <X className="h-3.5 w-3.5" />
                              </Button>
                            </TooltipTrigger>
                            <TooltipContent side="top">取消选择（点击空白处或按 Esc）</TooltipContent>
                          </Tooltip>
                        </>
                      );
                    })()}
                  </>
                ) : null}

                {attrsOpen && (activePropEntries.length > 0 || (draft.identifiedRasterPoint?.bands.length ?? 0) > 0) && (
                  <div
                    role="region"
                    aria-label={draft.identifiedRasterPoint && !selectedContext && !tileIdentifyContext ? '栅格像元详情' : '要素属性详情'}
                    className="basis-full max-h-44 overflow-auto rounded-lg border border-border/75 bg-muted/25 text-[11px]"
                  >
                    {draft.identifiedRasterPoint && !selectedContext && !tileIdentifyContext ? (
                      <table className="w-full text-left">
                        <thead>
                          <tr className="bg-muted/35 text-muted-foreground">
                            <th className="px-2 py-1 font-medium">波段</th>
                            <th className="px-2 py-1 font-medium">原值</th>
                            <th className="px-2 py-1 font-medium">物理值</th>
                            <th className="px-2 py-1 font-medium">单位</th>
                          </tr>
                        </thead>
                        <tbody>
                          {draft.identifiedRasterPoint.bands.map((item) => (
                            <tr key={item.band} className="border-t">
                              <td className="px-2 py-1 font-mono">{item.band}</td>
                              <td className="px-2 py-1 font-mono">{item.is_nodata ? 'NoData' : display(item.raw_value)}</td>
                              <td className="px-2 py-1 font-mono">{item.is_nodata ? '—' : display(item.physical_value)}</td>
                              <td className="px-2 py-1 text-muted-foreground">{item.unit || '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : (
                      <table className="w-full text-left">
                        <tbody>
                          {activePropEntries.map(([key, val]) => (
                            <tr key={key} className="border-t first:border-t-0">
                              <th className="w-1/3 bg-muted/35 px-2 py-1 font-medium text-muted-foreground">{key}</th>
                              <td className="break-all px-2 py-1 text-foreground">{display(val)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}
                {zonalOpen && (selectedContext || tileIdentifyContext) && (zonalLoading || zonalError || zonalResults.length > 0) && (
                  <div
                    role="region"
                    aria-label="区域统计结果"
                    className="basis-full max-h-56 space-y-2 overflow-auto rounded-lg border border-border/75 bg-muted/25 p-2 text-[11px]"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium text-foreground">区域遥感统计（可见栅格图层）</span>
                      <div className="flex items-center gap-1">
                        {zonalResults.length > 0 && !zonalLoading && (
                          <Button
                            type="button"
                            size="sm"
                            variant="default"
                            className="h-6 gap-1 px-2 text-[11px]"
                            onClick={() => { void handleSendZonalToChat(); }}
                          >
                            <Send className="h-2.5 w-2.5" />
                            带入对话
                          </Button>
                        )}
                        <Button
                          type="button"
                          size="icon"
                          variant="ghost"
                          className="h-6 w-6 text-muted-foreground hover:text-foreground"
                          aria-label="关闭区域统计"
                          onClick={() => setZonalOpen(false)}
                        >
                          <X className="h-3 w-3" />
                        </Button>
                      </div>
                    </div>
                    {zonalLoading && <p className="text-muted-foreground">正在计算区域统计…</p>}
                    {zonalError && <p className="text-destructive">{zonalError}</p>}
                    {!zonalLoading && zonalResults.map(({ layerId, layerLabel, result }) => (
                      <div key={layerId} className="space-y-1 rounded border border-border/60 bg-background/70 p-1.5">
                        <div className="flex flex-wrap items-center justify-between gap-1 font-medium text-foreground">
                          <span>
                            {layerLabel}
                            {result.variable ? ` · ${result.variable}` : ''}
                            {result.time_label ? ` (${result.time_label})` : ''}
                          </span>
                          {(result.sampled || result.all_touched_used) && (
                            <span className="text-[10px] font-normal text-muted-foreground">
                              {[result.sampled ? '降采样' : '', result.all_touched_used ? 'all_touched' : ''].filter(Boolean).join(' · ')}
                            </span>
                          )}
                        </div>
                        {!result.intersects ? (
                          <p className="text-muted-foreground">未与影像重叠</p>
                        ) : (
                          <table className="w-full text-left">
                            <thead>
                              <tr className="border-b text-muted-foreground">
                                <th className="py-0.5 pr-2 font-medium">波段</th>
                                <th className="py-0.5 pr-2 font-medium">有效像元</th>
                                <th className="py-0.5 pr-2 font-medium">最小</th>
                                <th className="py-0.5 pr-2 font-medium">均值</th>
                                <th className="py-0.5 pr-2 font-medium">最大</th>
                                <th className="py-0.5 pr-2 font-medium">标准差</th>
                                <th className="py-0.5 font-medium">P50</th>
                              </tr>
                            </thead>
                            <tbody>
                              {(result.bands ?? []).map((b) => (
                                <tr key={b.band} className="border-t first:border-t-0">
                                  <td className="py-0.5 pr-2 font-mono">B{b.band}{b.unit ? ` (${b.unit})` : ''}</td>
                                  <td className="py-0.5 pr-2 font-mono">{b.valid_pixels}/{b.total_pixels} ({Math.round((b.valid_ratio ?? 0) * 100)}%)</td>
                                  <td className="py-0.5 pr-2 font-mono">{b.min != null ? display(b.min) : '—'}</td>
                                  <td className="py-0.5 pr-2 font-mono">{b.mean != null ? display(b.mean) : '—'}</td>
                                  <td className="py-0.5 pr-2 font-mono">{b.max != null ? display(b.max) : '—'}</td>
                                  <td className="py-0.5 pr-2 font-mono">{b.std != null ? display(b.std) : '—'}</td>
                                  <td className="py-0.5 font-mono">{b.p50 != null ? display(b.p50) : '—'}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Bottom-Right Zone: Standard Map Navigation Cluster (+, -, Fit, My Location) */}
            <div className="absolute right-3 bottom-4 z-[1000] flex flex-col gap-1 rounded-xl border border-border/90 bg-card/95 p-1 shadow-lg backdrop-blur">
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-8 w-8 rounded-lg"
                    onClick={() => mapActionRef.current?.zoomIn?.()}
                    aria-label="放大地图"
                  >
                    <Plus className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="left">放大</TooltipContent>
              </Tooltip>

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-8 w-8 rounded-lg"
                    onClick={() => mapActionRef.current?.zoomOut?.()}
                    aria-label="缩小地图"
                  >
                    <Minus className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="left">缩小</TooltipContent>
              </Tooltip>

              <div className="mx-1.5 my-0.5 h-px bg-border/70" aria-hidden="true" />

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-8 w-8 rounded-lg"
                    onClick={() => mapActionRef.current?.fit()}
                    aria-label="适合视图"
                  >
                    <Scan className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="left">适应全部图层</TooltipContent>
              </Tooltip>

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-8 w-8 rounded-lg text-foreground hover:text-seal"
                    onClick={() => handleLocateCurrent()}
                    aria-label="回到我的位置"
                  >
                    <LocateFixed className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="left">回到我的位置</TooltipContent>
              </Tooltip>
            </div>
          </div>
        )}

        <Dialog open={advancedImportOpen} onOpenChange={setAdvancedImportOpen}>
          <DialogContent className="max-w-lg">
            <DialogHeader>
              <DialogTitle>指定坐标系或编码导入</DialogTitle>
              <DialogDescription>
                缺少 .prj 坐标系或属性表为 GBK 编码时，可从对话文件中组合 SHP 配套文件并手动指定 EPSG 或编码。
              </DialogDescription>
            </DialogHeader>
            <VectorImportPanel sid={sid} dependencies={capabilities.data?.dependencies} />
          </DialogContent>
        </Dialog>

        {/* Amap Guardrail ①: Mandatory GCJ-02 Offset Risk Confirmation Modal */}
        <Dialog open={amapRiskConfirmPending !== null} onOpenChange={(open) => { if (!open) setAmapRiskConfirmPending(null); }}>
          <DialogContent className="max-w-md text-xs">
            <DialogHeader>
              <DialogTitle>高德底图 (GCJ-02) 降级空间编辑确认</DialogTitle>
              <DialogDescription className="text-xs leading-relaxed">
                高德底图使用 GCJ-02 非线性加密偏移坐标系，仅适合小幅边界微调。系统将只反算您实际拖动的顶点（未改动顶点保持原始 WGS-84 实测坐标比特级无损），并将新版本标记为
                <code className="mx-1 rounded bg-muted px-1">gcj02_approx_edit</code>，随时可一键回退原始实测版本。
              </DialogDescription>
            </DialogHeader>
            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" size="sm" variant="ghost" onClick={() => setAmapRiskConfirmPending(null)}>
                取消（推荐切换天地图/OSM WGS-84 编辑）
              </Button>
              <Button
                type="button"
                size="sm"
                onClick={() => {
                  const target = amapRiskConfirmPending;
                  setAmapRiskConfirmPending(null);
                  if (!target) return;
                  if (target.action === 'vertex_edit') {
                    launchVertexEditor(target.plotId, target.parcelUid, target.parcelName, target.versionNo, target.feature, true);
                  } else {
                    launchSplitMode(target.plotId, target.parcelUid, target.parcelName, target.versionNo, target.feature, true);
                  }
                }}
              >
                已知悉风险，继续降级编辑
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* Amap Guardrail ⑤: Metric Hausdorff >15m or Area Drift >10% Strong Warning Modal */}
        <Dialog open={driftWarningPending !== null} onOpenChange={(open) => { if (!open) setDriftWarningPending(null); }}>
          <DialogContent className="max-w-md text-xs">
            <DialogHeader>
              <DialogTitle className="text-amber-700">边界累积漂移超限告警 (&gt;15m / &gt;10%)</DialogTitle>
              <DialogDescription className="text-xs leading-relaxed">
                {driftWarningPending?.message}
              </DialogDescription>
            </DialogHeader>
            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" size="sm" variant="ghost" onClick={() => setDriftWarningPending(null)}>
                返回重新调整
              </Button>
              <Button
                type="button"
                size="sm"
                disabled={parcelSaving}
                onClick={() => {
                  const pending = driftWarningPending;
                  if (!pending) return;
                  setParcelSaving(true);
                  void apiRequest(`/api/agri/plots/${encodeURIComponent(pending.plotId)}/parcels/commit`, {
                    method: 'POST',
                    body: JSON.stringify({
                      session_id: sid,
                      plan_id: pending.planId,
                      digest: pending.digest,
                      acknowledge_warnings: true,
                    }),
                  })
                    .then(() => {
                      setDriftWarningPending(null);
                      setVertexEditor(null);
                      useWorkbenchStore.getState().bumpAgriDataVersion();
                      agriGeometries.refresh();
                    })
                    .catch((cause) => setBindError(cause instanceof Error ? cause.message : '提交失败'))
                    .finally(() => setParcelSaving(false));
                }}
              >
                确认保存为近似版本
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        <ParcelInterchangeModal
          open={interchangeModal.open}
          onOpenChange={(open) => setInterchangeModal((prev) => ({ ...prev, open }))}
          sid={sid}
          initialTab={interchangeModal.tab}
          plotId={interchangeModal.plotId}
          parcelUid={interchangeModal.parcelUid}
          parcelName={interchangeModal.parcelName}
          plots={agriPlotsMeta}
          seasons={agriSeasonsMeta}
          onCommitted={() => {
            useWorkbenchStore.getState().bumpAgriDataVersion();
            agriGeometries.refresh();
          }}
        />
      </section>
    </TooltipProvider>
  );
}

export function MapTab() {
  const { activeSessionId: sid, ensureSession } = useActiveChat();
  const identity = useChatStore((state) => state.identityVersion);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    if (!sid) void ensureSession().catch((cause) => { if (alive) setError(cause instanceof Error ? cause.message : '无法打开地图，请重试。'); });
    return () => { alive = false; };
  }, [sid, ensureSession, identity]);
  return sid ? <MapSession key={String(identity)} sid={sid} /> : <div className="p-4"><ErrorNotice message={error} /><Loading text="加载中…" /></div>;
}
