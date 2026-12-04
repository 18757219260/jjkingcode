import { create } from 'zustand';
import type { Feature, FeatureCollection, Geometry } from 'geojson';
import type { GisProviderInfo, MapPacketRequest } from '@/generated/protocol';
import type { MapDraft, MapLayer, MapLocation, MapRasterLayer, MapSelection, RemovedMapFeature } from '@/types/map';
import type { MapPreviewState } from '@/types/preview';
import { apiRequest } from '@/lib/api';
import { featureKey, geometryVertices, mapSnapshot, parseMapInfo, validateMapCreate } from '@/lib/maps';
import { useChatStore } from './useChatStore';
import { usableBasemap } from '@/lib/gis';
import { isAgriLayerId, MAX_MAP_ZOOM } from '@/lib/mapConstants';
import { drawingProperties } from '@/lib/mapDrawing';
import { computeGeoJsonCenterAndZoom } from '@/lib/mapCoordinates';

const MAX_DRAFTS = 20;
const blank = (): MapDraft => ({ label: '地图范围', view: { center: [0, 0], zoom: 2, geometry: null, points: [] }, focus: null, basemap: null,
  layers: [], rasterLayers: [], drawingVisible: true, selected: [], selection: 'drawing', reference: null, references: [], pendingPlotBind: null, pending: null, creating: false, error: null });
export const EMPTY_MAP_DRAFT = blank();
const controllers = new Map<string, AbortController>();
const sent = new Map<string, { sid: string; identity: number; selection: MapSelection }>();
let revision = 0;

// Feature keys contain array indices. Keep every selection projection in sync
// whenever an edit changes those indices; otherwise a quote can send a different feature.
function remapSelection(draft: MapDraft, remap: (key: string) => string | null): Pick<MapDraft, 'selected' | 'view'> {
  return {
    selected: draft.selected.flatMap((key) => { const next = remap(key); return next === null ? [] : [next]; }),
    view: {
      ...draft.view,
      selectedKey: draft.view.selectedKey ? remap(draft.view.selectedKey) : draft.view.selectedKey,
      selectedIndex: null,
    },
  };
}

function belongsToLayer(key: string, layerId: string): boolean {
  const separator = key.lastIndexOf(':');
  return separator >= 0 && key.slice(0, separator) === layerId;
}

function reindexSelection(draft: MapDraft, layerId: string, index: number, delta: -1 | 1) {
  const prefix = `${layerId}:`;
  return remapSelection(draft, (key) => {
    if (!belongsToLayer(key, layerId)) return key;
    const suffix = key.slice(prefix.length), previous = Number(suffix);
    if (!Number.isSafeInteger(previous) || previous < 0 || String(previous) !== suffix) return null;
    if (delta === -1 && previous === index) return null;
    return featureKey(layerId, previous >= index ? previous + delta : previous);
  });
}

interface State {
  sessions: Record<string, MapDraft>;
  error: string | null;
  ensure: (sid: string) => boolean;
  updateView: (sid: string, view: MapPreviewState) => void;
  setLabel: (sid: string, label: string) => void;
  setError: (sid: string, error: string | null) => void;
  setSelection: (sid: string, value: MapDraft['selection']) => void;
  focus: (sid: string, latitude: number, longitude: number, zoom?: number, location?: MapLocation) => void;
  acknowledgeFocus: (sid: string, revision: number) => void;
  setBasemap: (sid: string, provider: GisProviderInfo | null) => void;
  addLayer: (sid: string, layer: MapLayer) => boolean;
  removeLayer: (sid: string, id: string) => void;
  addRasterLayer: (sid: string, layer: MapRasterLayer) => boolean;
  removeRasterLayer: (sid: string, id: string) => void;
  setRasterVisible: (sid: string, id: string, visible: boolean) => void;
  setRasterOpacity: (sid: string, id: string, opacity: number) => void;
  setDrawingVisible: (sid: string, visible: boolean) => void;
  setPendingPlotBind: (sid: string, target: { plotId: string; plotName: string } | null) => void;
  syncAgriPlotLayers: (sid: string, fc: FeatureCollection) => void;
  detachAgriLayers: (
    sid: string,
    plotId: string,
    geometryId?: string,
    unboundGeometries?: Array<{
      id?: string;
      name?: string;
      geometry: Geometry;
      approximate?: boolean;
    }>,
  ) => number;
  focusAgriPlot: (sid: string, plotId: string, feature?: Feature, geometryId?: string) => boolean;
  focusLayer: (sid: string, layerId: string) => boolean;
  renameLayer: (sid: string, id: string, label: string) => boolean;
  renameFeature: (sid: string, key: string, label: string) => boolean;
  addDrawing: (sid: string, customGeometry?: Geometry, approximate?: boolean, customLabel?: string) => boolean;
  removeFeature: (sid: string, key: string) => RemovedMapFeature | null;
  restoreFeature: (sid: string, item: RemovedMapFeature) => boolean;
  selectFeature: (sid: string, key: string, selected: boolean) => void;
  selectOnlyFeature: (sid: string, key: string | null) => void;
  setLayerVisible: (sid: string, id: string, visible: boolean) => void;
  quote: (sid: string) => Promise<boolean>;
  discardPending: (sid: string) => void;
  removeReference: (sid: string, packetId?: string) => void;
  clear: (sid: string) => void;
  markSent: (sid: string, key: string, selection: MapSelection | MapSelection[]) => void;
  reset: () => void;
}
const exceedsLayerBudget = (layers: MapLayer[]): boolean => {
  const features = layers.flatMap((item) => item.data.features);
  const vertices = features.reduce((sum, feature) => sum + geometryVertices(feature.geometry), 0);
  return (
    layers.length > 20 ||
    features.length > 1000 ||
    vertices > 20000 ||
    new TextEncoder().encode(JSON.stringify(layers)).length > 2 * 1024 * 1024
  );
};
export const useMapStore = create<State>((set, get) => {
  const patch = (sid: string, values: Partial<MapDraft>) => {
    const current = get().sessions[sid];
    if (current) set({ sessions: { ...get().sessions, [sid]: { ...current, ...values } } });
  };
  return {
    sessions: {}, error: null,
    ensure(sid) {
      const chat = useChatStore.getState();
      if (chat.userId === null || chat.activeSessionId !== sid) return false;
      if (get().sessions[sid]) return true;
      if (Object.keys(get().sessions).length >= MAX_DRAFTS) {
        set({ error: '最多保留 20 份地图草稿，请先清理部分草稿。' }); return false;
      }
      set({ sessions: { ...get().sessions, [sid]: blank() }, error: null }); return true;
    },
    updateView(sid, view) {
      const current = get().sessions[sid];
      if (!current) return;
      const prev = current.view;
      const next: MapPreviewState = { ...prev, ...view };
      const sameCenter = (a: [number, number] | undefined, b: [number, number] | undefined) =>
        a === b || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);
      const sameBounds = (
        a: [number, number, number, number] | null | undefined,
        b: [number, number, number, number] | null | undefined,
      ) => a === b || (!!a && !!b && a[0] === b[0] && a[1] === b[1] && a[2] === b[2] && a[3] === b[3]);
      const samePoints = (a: MapPreviewState['points'], b: MapPreviewState['points']) =>
        a === b || (Array.isArray(a) && Array.isArray(b) && a.length === 0 && b.length === 0);
      if (
        sameCenter(prev.center, next.center) &&
        sameBounds(prev.bounds, next.bounds) &&
        prev.zoom === next.zoom &&
        prev.mode === next.mode &&
        prev.selectedKey === next.selectedKey &&
        prev.selectedIndex === next.selectedIndex &&
        prev.isMultiSelect === next.isMultiSelect &&
        prev.geometryApproximate === next.geometryApproximate &&
        prev.geometry === next.geometry &&
        samePoints(prev.points, next.points)
      ) {
        return;
      }
      patch(sid, { view: next });
    },
    setLabel: (sid, label) => patch(sid, { label }),
    setError: (sid, error) => patch(sid, { error }),
    setSelection: (sid, selection) => patch(sid, { selection, error: null }),
    focus(sid, latitude, longitude, zoom = 14, location) {
      if (![latitude, longitude, zoom].every(Number.isFinite) || latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180 || zoom < 0 || zoom > MAX_MAP_ZOOM) {
        patch(sid, { error: '请输入有效的经纬度坐标。' }); return;
      }
      patch(sid, { focus: { revision: ++revision, center: [latitude, longitude], zoom }, location: location ? structuredClone(location) : null, error: null });
    },
    acknowledgeFocus(sid, appliedRevision) {
      if (get().sessions[sid]?.focus?.revision === appliedRevision) patch(sid, { focus: null });
    },
    setBasemap(sid, provider) {
      if (provider !== null && !usableBasemap(provider)) { patch(sid, { error: '该底图尚未启用或未就绪。' }); return; }
      patch(sid, { basemap: provider ? structuredClone(provider) : null, error: null });
    },
    addLayer(sid, layer) {
      const draft = get().sessions[sid]; if (!draft) return false;
      const layers = [...draft.layers, structuredClone(layer)];
      if (exceedsLayerBudget(layers)) {
        patch(sid, { error: '地图已达上限（20 图层 / 1000 要素 / 2 MB），请先清理部分图层。' }); return false;
      }
      patch(sid, { layers, error: null }); return true;
    },
    addDrawing(sid, customGeometry, approximate, customLabel) {
      const draft = get().sessions[sid];
      const geometry = customGeometry ?? draft?.view.geometry;
      if (!draft || !geometry) { patch(sid, { error: '请先完成当前绘制。' }); return false; }
      const id = `draw_${crypto.randomUUID().slice(0, 8)}`;
      const coordinateApproximate = approximate ?? draft.view.geometryApproximate ?? (draft.basemap?.renderer === 'amap');

      const existingDrawingsCount = (draft.layers ?? []).filter((l) => l.id.startsWith('draw_')).length + 1;
      const explicitLabel = typeof customLabel === 'string' && customLabel.trim() ? customLabel.trim() : '';
      let layerLabel = explicitLabel || draft.label;
      if (!layerLabel || layerLabel === '地图范围') {
        if (geometry.type === 'Point' || geometry.type === 'MultiPoint') {
          layerLabel = `标记点 ${existingDrawingsCount}`;
        } else if (geometry.type === 'LineString' || geometry.type === 'MultiLineString') {
          layerLabel = `折线 ${existingDrawingsCount}`;
        } else {
          layerLabel = `地块 ${existingDrawingsCount}`;
        }
      }

      const data: FeatureCollection = { type: 'FeatureCollection', features: [{ type: 'Feature', properties: drawingProperties(layerLabel, coordinateApproximate), geometry: structuredClone(geometry) }] };
      if (!get().addLayer(sid, { id, label: layerLabel, data, sourceRefs: [], visible: true, coordinateApproximate })) return false;
      patch(sid, { selected: [...draft.selected, featureKey(id, 0)], selection: 'features' }); return true;
    },
    renameLayer(sid, id, label) {
      const draft = get().sessions[sid];
      if (!draft) return false;
      const clean = label.trim();
      if (!clean) return false;
      let found = false;
      const layers = draft.layers.map((layer) => {
        if (layer.id !== id) return layer;
        found = true;
        return {
          ...layer,
          label: clean,
          data:
            layer.data.features.length === 1
              ? {
                  ...layer.data,
                  features: layer.data.features.map((feat, idx) =>
                    idx === 0
                      ? { ...feat, properties: { ...(feat.properties ?? {}), name: clean } }
                      : feat
                  ),
                }
              : layer.data,
        };
      });
      if (!found) return false;
      patch(sid, { layers, error: null });
      return true;
    },
    renameFeature(sid, key, label) {
      const draft = get().sessions[sid];
      if (!draft) return false;
      const clean = label.trim();
      if (!clean) return false;
      const colonIndex = key.lastIndexOf(':');
      if (colonIndex === -1) return false;
      const layerId = key.slice(0, colonIndex);
      const suffix = key.slice(colonIndex + 1);
      const featureIndex = Number(suffix);
      if (!Number.isSafeInteger(featureIndex) || featureIndex < 0 || String(featureIndex) !== suffix) return false;
      const targetLayer = draft.layers.find((layer) => layer.id === layerId);
      if (!targetLayer || !targetLayer.data.features[featureIndex]) return false;
      if (targetLayer.data.features.length <= 1) {
        return get().renameLayer(sid, layerId, clean);
      }
      const layers = draft.layers.map((layer) => {
        if (layer.id !== layerId) return layer;
        return {
          ...layer,
          data: {
            ...layer.data,
            features: layer.data.features.map((feat, idx) =>
              idx === featureIndex
                ? { ...feat, properties: { ...(feat.properties ?? {}), name: clean } }
                : feat
            ),
          },
        };
      });
      patch(sid, { layers, error: null });
      return true;
    },
    focusLayer(sid, layerId) {
      const draft = get().sessions[sid];
      if (!draft) return false;
      const target = draft.layers.find((item) => item.id === layerId);
      if (!target) return false;
      const layers = target.visible
        ? draft.layers
        : draft.layers.map((item) => (item.id === layerId ? { ...item, visible: true } : item));
      const centerInfo = computeGeoJsonCenterAndZoom(target.data);
      const key = featureKey(layerId, 0);
      patch(sid, {
        layers,
        selected: [key],
        selection: 'features',
        view: { ...draft.view, selectedKey: key },
        ...(centerInfo ? { focus: { revision: ++revision, center: centerInfo.center, zoom: centerInfo.zoom } } : {}),
      });
      return true;
    },
    removeFeature(sid, key) {
      const draft = get().sessions[sid]; if (!draft) return null;
      const colonIndex = key.lastIndexOf(':');
      if (colonIndex === -1) return null;
      const layerId = key.slice(0, colonIndex);
      const suffix = key.slice(colonIndex + 1), featureIndex = Number(suffix);
      if (!Number.isSafeInteger(featureIndex) || featureIndex < 0 || String(featureIndex) !== suffix) return null;
      const layerIndex = draft.layers.findIndex((l) => l.id === layerId);
      if (layerIndex === -1) return null;

      const targetLayer = draft.layers[layerIndex];
      const feature = targetLayer.data.features[featureIndex];
      if (!feature) return null;

      let newLayers: MapLayer[];
      if (targetLayer.data.features.length <= 1) {
        newLayers = draft.layers.filter((_, idx) => idx !== layerIndex);
      } else {
        const updatedFeatures = targetLayer.data.features.filter((_, idx) => idx !== featureIndex);
        newLayers = draft.layers.map((l, idx) =>
          idx === layerIndex ? { ...l, data: { ...l.data, features: updatedFeatures } } : l
        );
      }

      patch(sid, {
        layers: newLayers,
        ...reindexSelection(draft, layerId, featureIndex, -1),
      });
      const { data: _data, ...layerMetadata } = targetLayer;
      return { layerId, layerLabel: targetLayer.label, feature: structuredClone(feature), index: featureIndex,
        layerMetadata: structuredClone(layerMetadata) };
    },
    restoreFeature(sid, item) {
      const draft = get().sessions[sid]; if (!draft) return false;
      if (!Number.isSafeInteger(item.index) || item.index < 0) return false;
      const existingLayerIndex = draft.layers.findIndex((l) => l.id === item.layerId);
      const selection = existingLayerIndex >= 0
        ? reindexSelection(draft, item.layerId, item.index, 1)
        : remapSelection(draft, (key) => belongsToLayer(key, item.layerId) ? null : key);
      let newLayers: MapLayer[];
      let restoredKey: string;

      if (existingLayerIndex >= 0) {
        const layer = draft.layers[existingLayerIndex];
        if (item.index > layer.data.features.length) return false;
        const newFeatures = [...layer.data.features];
        newFeatures.splice(item.index, 0, structuredClone(item.feature));
        newLayers = draft.layers.map((l, idx) =>
          idx === existingLayerIndex ? { ...l, data: { ...l.data, features: newFeatures } } : l
        );
        restoredKey = featureKey(item.layerId, item.index);
      } else {
        const restoredLayer: MapLayer = {
          ...(item.layerMetadata ? structuredClone(item.layerMetadata) : { sourceRefs: [], visible: true }),
          id: item.layerId,
          label: item.layerLabel,
          data: { type: 'FeatureCollection', features: [structuredClone(item.feature)] },
        };
        newLayers = [...draft.layers, restoredLayer];
        restoredKey = featureKey(item.layerId, 0);
      }

      patch(sid, {
        layers: newLayers,
        ...selection,
        selected: [...new Set([...selection.selected, restoredKey])],
        selection: 'features',
      });
      return true;
    },
    selectFeature(sid, key, selected) {
      const draft = get().sessions[sid]; if (!draft) return;
      if (draft.selection === 'features' && draft.selected.includes(key) === selected) return;
      patch(sid, { selected: selected ? [...new Set([...draft.selected, key])] : draft.selected.filter((value) => value !== key), selection: 'features' });
    },
    selectOnlyFeature(sid, key) {
      const draft = get().sessions[sid]; if (!draft) return;
      const selected = key ? [key] : [];
      if (draft.selection === 'features' && draft.view.selectedKey === key && JSON.stringify(draft.selected) === JSON.stringify(selected)) return;
      patch(sid, {
        selected,
        selection: 'features',
        view: { ...draft.view, selectedKey: key },
      });
    },
    setLayerVisible(sid, id, visible) {
      const draft = get().sessions[sid]; if (draft) patch(sid, { layers: draft.layers.map((item) => item.id === id ? { ...item, visible } : item) });
    },
    removeLayer(sid, id) {
      const draft = get().sessions[sid]; if (!draft) return;
      patch(sid, {
        layers: draft.layers.filter((l) => l.id !== id),
        ...remapSelection(draft, (key) => belongsToLayer(key, id) ? null : key),
      });
    },
    addRasterLayer(sid, layer) {
      const draft = get().sessions[sid]; if (!draft) return false;
      const filtered = draft.rasterLayers.filter((l) => l.id !== layer.id);
      patch(sid, { rasterLayers: [...filtered, structuredClone(layer)], error: null });
      return true;
    },
    removeRasterLayer(sid, id) {
      const draft = get().sessions[sid]; if (!draft) return;
      patch(sid, { rasterLayers: draft.rasterLayers.filter((l) => l.id !== id) });
    },
    setRasterVisible(sid, id, visible) {
      const draft = get().sessions[sid]; if (!draft) return;
      patch(sid, { rasterLayers: draft.rasterLayers.map((l) => l.id === id ? { ...l, visible } : l) });
    },
    setRasterOpacity(sid, id, opacity) {
      const draft = get().sessions[sid]; if (!draft) return;
      patch(sid, { rasterLayers: draft.rasterLayers.map((l) => l.id === id ? { ...l, opacity: Math.max(0, Math.min(1, opacity)) } : l) });
    },
    setDrawingVisible(sid, visible) {
      patch(sid, { drawingVisible: visible });
    },
    setPendingPlotBind(sid, target) {
      const draft = get().sessions[sid];
      if (!draft) return;
      patch(sid, {
        pendingPlotBind: target,
        error: null,
        ...(target ? { view: { ...draft.view, mode: 'polygon', points: [], geometry: null } } : {}),
      });
    },
    syncAgriPlotLayers(sid, fc) {
      const draft = get().sessions[sid];
      if (!draft) return;
      const existingAgriLayers = draft.layers.filter((item) => isAgriLayerId(item.id));
      const existingById = new Map(existingAgriLayers.map((item) => [item.id, item]));
      const otherLayers = draft.layers.filter((item) => !isAgriLayerId(item.id));
      const agriLayers: MapLayer[] = [];
      for (const feat of fc.features ?? []) {
        const props = (feat.properties ?? {}) as Record<string, unknown>;
        const plotId = typeof props.plot_id === 'string' ? props.plot_id : (typeof feat.id === 'string' ? feat.id : '');
        if (!plotId || !feat.geometry) continue;
        const geometryId = typeof props.geometry_id === 'string' && props.geometry_id.trim()
          ? props.geometry_id.trim()
          : '';
        const layerId = geometryId ? `agri_geom_${geometryId}` : `agri_plot_${plotId}`;
        const prev = existingById.get(layerId);
        const plotName = typeof props.plot_name === 'string' && props.plot_name.trim() ? props.plot_name.trim() : '';
        const name = typeof props.name === 'string' && props.name.trim() ? props.name.trim() : (plotName || plotId);
        const areaMu = typeof props.area_mu === 'number' ? props.area_mu : null;
        const computedAreaMu = typeof props.computed_area_mu === 'number' ? props.computed_area_mu : null;
        const centroid = Array.isArray(props.centroid) && props.centroid.length >= 2
          ? [Number(props.centroid[0]), Number(props.centroid[1])] as [number, number]
          : null;
        agriLayers.push({
          id: layerId,
          label: name,
          agriPlotId: plotId,
          agriGeometryId: geometryId || undefined,
          agriPlotName: plotName || name,
          agriMeta: { area_mu: areaMu, computed_area_mu: computedAreaMu, centroid },
          data: {
            type: 'FeatureCollection',
            features: [{
              type: 'Feature',
              id: geometryId || plotId,
              properties: { ...props, name, plot_id: plotId, plot_name: plotName || name, ...(geometryId ? { geometry_id: geometryId } : {}), origin: 'agri_plot' },
              geometry: structuredClone(feat.geometry),
            }],
          },
          sourceRefs: [],
          visible: prev ? prev.visible : true,
          coordinateApproximate: props.approximate === true,
        });
      }
      if (JSON.stringify(agriLayers) !== JSON.stringify(existingAgriLayers)) {
        patch(sid, { layers: [...otherLayers, ...agriLayers] });
      }
    },
    detachAgriLayers(sid, plotId, geometryId, unboundGeometries) {
      const draft = get().sessions[sid];
      if (!draft) return 0;
      const matchesLayer = (l: MapLayer) =>
        geometryId
          ? l.id === `agri_geom_${geometryId}` || l.agriGeometryId === geometryId
          : l.agriPlotId === plotId || l.id === `agri_plot_${plotId}`;
      const matched = draft.layers.filter(matchesLayer);
      const candidates =
        unboundGeometries && unboundGeometries.length > 0
          ? unboundGeometries.map((item) => ({
              id: item.id,
              name: item.name,
              geometry: item.geometry,
              approximate: Boolean(item.approximate),
            }))
          : matched.flatMap((l) =>
              l.data.features[0]?.geometry
                ? [
                    {
                      id: l.agriGeometryId,
                      name: l.label,
                      geometry: l.data.features[0].geometry,
                      approximate: Boolean(l.coordinateApproximate),
                    },
                  ]
                : [],
            );

      const matchedIds = new Set(matched.map((l) => l.id));
      const remainingLayers = draft.layers.filter((l) => !matchesLayer(l));
      const remappedSelection = remapSelection(draft, (key) => {
        const sep = key.lastIndexOf(':');
        return sep >= 0 && matchedIds.has(key.slice(0, sep)) ? null : key;
      });

      const existingNonAgriGeomJson = new Set<string>();
      for (const layer of remainingLayers) {
        if (isAgriLayerId(layer.id)) continue;
        for (const feat of layer.data.features) {
          if (feat.geometry) {
            existingNonAgriGeomJson.add(JSON.stringify(feat.geometry));
          }
        }
      }

      const detachedLayers: MapLayer[] = [];
      for (const cand of candidates) {
        const geomKey = JSON.stringify(cand.geometry);
        if (existingNonAgriGeomJson.has(geomKey)) continue;
        existingNonAgriGeomJson.add(geomKey);
        const label = (cand.name ?? '').trim() || '未命名图形';
        const approx = Boolean(cand.approximate);
        detachedLayers.push({
          id: `draw_${crypto.randomUUID().slice(0, 8)}`,
          label,
          visible: true,
          sourceRefs: [],
          coordinateApproximate: approx,
          data: {
            type: 'FeatureCollection',
            features: [
              {
                type: 'Feature',
                properties: drawingProperties(label, approx),
                geometry: structuredClone(cand.geometry),
              },
            ],
          },
        });
      }

      const nextLayers = [...remainingLayers, ...detachedLayers];
      if (detachedLayers.length > 0 && exceedsLayerBudget(nextLayers)) {
        patch(sid, {
          layers: remainingLayers,
          ...remappedSelection,
          error: '地图图层数量已达上限（20 图层 / 1000 要素 / 2 MB），无法再保留更多取消关联的图形。',
        });
        return 0;
      }

      patch(sid, {
        layers: nextLayers,
        ...remappedSelection,
        error: null,
      });
      return detachedLayers.length;
    },
    focusAgriPlot(sid, plotId, feature, geometryId) {
      const draft = get().sessions[sid];
      if (!draft) return false;
      let layers = draft.layers;
      let matched = geometryId
        ? layers.filter((item) => item.agriGeometryId === geometryId || item.id === `agri_geom_${geometryId}`)
        : layers.filter((item) => item.agriPlotId === plotId || item.id === `agri_plot_${plotId}`);

      if (matched.length === 0 && feature?.geometry) {
        const props = (feature.properties ?? {}) as Record<string, unknown>;
        const gid = geometryId || (typeof props.geometry_id === 'string' ? props.geometry_id : '');
        const layerId = gid ? `agri_geom_${gid}` : `agri_plot_${plotId}`;
        const plotName = typeof props.plot_name === 'string' && props.plot_name.trim() ? props.plot_name.trim() : '';
        const name = typeof props.name === 'string' && props.name.trim() ? props.name.trim() : (plotName || plotId);
        const created: MapLayer = {
          id: layerId,
          label: name,
          agriPlotId: plotId,
          agriGeometryId: gid || undefined,
          agriPlotName: plotName || name,
          agriMeta: {
            area_mu: typeof props.area_mu === 'number' ? props.area_mu : null,
            computed_area_mu: typeof props.computed_area_mu === 'number' ? props.computed_area_mu : null,
            centroid: null,
          },
          data: { type: 'FeatureCollection', features: [structuredClone(feature)] },
          sourceRefs: [],
          visible: true,
          coordinateApproximate: props.approximate === true,
        };
        layers = [...layers, created];
        matched = [created];
      } else if (matched.some((item) => !item.visible)) {
        const matchedIds = new Set(matched.map((item) => item.id));
        layers = layers.map((item) => (matchedIds.has(item.id) ? { ...item, visible: true } : item));
      }
      if (matched.length === 0) return false;
      const combinedFc: FeatureCollection = {
        type: 'FeatureCollection',
        features: matched.flatMap((item) => item.data.features),
      };
      const centerInfo = computeGeoJsonCenterAndZoom(combinedFc);
      const selectedKeys = matched.map((item) => featureKey(item.id, 0));
      patch(sid, {
        layers,
        selected: selectedKeys,
        selection: 'features',
        view: { ...draft.view, selectedKey: selectedKeys[0] ?? null },
        ...(centerInfo ? { focus: { revision: ++revision, center: centerInfo.center, zoom: centerInfo.zoom } } : {}),
      });
      return true;
    },
    async quote(sid) {
      const chat = useChatStore.getState(), identity = chat.identityVersion;
      const draft = get().sessions[sid];
      if (!draft || draft.creating || chat.userId === null || chat.activeSessionId !== sid) return false;
      let body: MapPacketRequest;
      try {
        body = draft.pending ?? { request_key: crypto.randomUUID(), snapshot: mapSnapshot(draft) };
        validateMapCreate(body);
      } catch (cause) { patch(sid, { error: cause instanceof Error ? cause.message : '地图引用无效。' }); return false; }
      const controller = new AbortController(); controllers.set(sid, controller);
      patch(sid, { pending: structuredClone(body), creating: true, error: null });
      const current = () => identity === useChatStore.getState().identityVersion && get().sessions[sid]?.pending?.request_key === body.request_key;
      try {
        const packet = parseMapInfo(await apiRequest(`/api/map-packets/${encodeURIComponent(sid)}`, {
          method: 'POST', signal: controller.signal, body: JSON.stringify(body),
        }));
        if (packet.session_id !== sid || packet.packet_file.id !== packet.reference.packet_id || packet.packet_file.sha256 !== packet.reference.sha256) throw new Error('地图选区与当前对话不匹配。');
        if (!current() || controller.signal.aborted) return false;
        const geomType = draft.view?.geometry?.type
          || draft.layers.find((l) => draft.selected.some((s) => s.startsWith(l.id)))?.data.features[0]?.geometry?.type;
        const newSelection: MapSelection = { packet, revision: ++revision, geomType, label: draft.label };
        const currentDraft = get().sessions[sid];
        const existingRefs = currentDraft?.references ?? (currentDraft?.reference ? [currentDraft.reference] : []);
        const existsIndex = existingRefs.findIndex((r) => r.packet.reference.packet_id === packet.reference.packet_id);
        const newReferences = existsIndex >= 0
          ? existingRefs.map((r, i) => i === existsIndex ? newSelection : r)
          : [...existingRefs, newSelection];
        patch(sid, { reference: newSelection, references: newReferences, pending: null, creating: false, error: null });
        return true;
      } catch (cause) {
        if (current() && !controller.signal.aborted) patch(sid, { creating: false, error: cause instanceof Error ? cause.message : '地图引用创建未确认，请重试。' });
        return false;
      } finally { if (controllers.get(sid) === controller) controllers.delete(sid); }
    },
    discardPending(sid) {
      controllers.get(sid)?.abort(); controllers.delete(sid);
      patch(sid, { pending: null, creating: false, error: null });
    },
    removeReference: (sid, packetId) => {
      const currentDraft = get().sessions[sid];
      if (!currentDraft) return;
      if (!packetId) {
        patch(sid, { reference: null, references: [] });
      } else {
        const existingRefs = currentDraft.references ?? (currentDraft.reference ? [currentDraft.reference] : []);
        const filtered = existingRefs.filter((r) => r.packet.reference.packet_id !== packetId);
        patch(sid, {
          reference: filtered[0] ?? null,
          references: filtered,
        });
      }
    },
    clear(sid) {
      controllers.get(sid)?.abort(); controllers.delete(sid);
      const sessions = { ...get().sessions }; delete sessions[sid]; set({ sessions, error: null });
    },
    markSent(sid, key, selection) {
      const selections = Array.isArray(selection) ? selection : [selection];
      for (const sel of selections) {
        sent.set(`${key}:${sel.packet.reference.packet_id}`, { sid, identity: useChatStore.getState().identityVersion, selection: sel });
      }
      clearAccepted();
    },
    reset() {
      for (const controller of controllers.values()) controller.abort(); controllers.clear(); sent.clear();
      set({ sessions: {}, error: null });
    },
  };
});
function clearAccepted() {
  const chat = useChatStore.getState();
  for (const [mapKey, value] of sent) {
    if (chat.identityVersion !== value.identity) { sent.delete(mapKey); continue; }
    const rootKey = mapKey.includes(':') ? mapKey.split(':')[0] : mapKey;
    const receipt = chat.sessions[value.sid]?.receipts[rootKey] ?? chat.sessions[value.sid]?.receipts[value.selection.packet.reference.packet_id];
    if (receipt === 'rejected') { sent.delete(mapKey); continue; }
    if (receipt === 'accepted') {
      const draft = useMapStore.getState().sessions[value.sid];
      if (draft) {
        const existingRefs = draft.references ?? (draft.reference ? [draft.reference] : []);
        const remaining = existingRefs.filter((r) => r.packet.reference.packet_id !== value.selection.packet.reference.packet_id && r.revision !== value.selection.revision);
        useMapStore.setState({
          sessions: {
            ...useMapStore.getState().sessions,
            [value.sid]: {
              ...draft,
              reference: remaining[0] ?? null,
              references: remaining,
            },
          },
        });
      }
      sent.delete(mapKey);
    } else if (!chat.sessions[value.sid]?.outbox[rootKey]) sent.delete(mapKey);
  }
}
const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) useMapStore.getState().reset();
  else {
    for (const sid of Object.keys(previous.sessions)) if (!state.sessions[sid]) useMapStore.getState().clear(sid);
    clearAccepted();
  }
});
const beforeUnload = (event: BeforeUnloadEvent) => {
  if (!Object.values(useMapStore.getState().sessions).some((draft) => draft.layers.length || draft.view.geometry || draft.view.points?.length || draft.reference || draft.pending)) return;
  event.preventDefault(); event.returnValue = '';
};
if (typeof window !== 'undefined') window.addEventListener('beforeunload', beforeUnload);
if (import.meta.hot) import.meta.hot.dispose(() => { unsubscribe(); window.removeEventListener('beforeunload', beforeUnload); useMapStore.getState().reset(); });
