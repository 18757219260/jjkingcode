import type { Feature, FeatureCollection, GeoJsonObject, Geometry } from 'geojson';
import type { FileReference, MapPacketInfo, MapPacketRequest, MapPacketResponse, MapSnapshot } from '@/generated/protocol';
import type { MapDraft } from '@/types/map';
import responseSchema from '@/generated/map-packet.schema.json';
import requestSchema from '@/generated/map-create.schema.json';
import { compileLazy } from './ajv';
import { extractFeatureParcelUid } from './mapConstants';
import { drawingProperties } from './mapDrawing';
import { extractFeatureDisplayName } from './mapCoordinates';

const validateResponse = compileLazy<MapPacketResponse>(responseSchema);
const validateRequest = compileLazy<MapPacketRequest>(requestSchema);
export function parseMapResponse(value: unknown): MapPacketResponse {
  if (!validateResponse(value)) throw new Error('地图加载失败，请刷新重试。');
  return value;
}
export function parseMapInfo(value: unknown): MapPacketInfo {
  const result = parseMapResponse(value);
  if (!('reference' in result)) throw new Error('服务器未返回地图引用。');
  return result;
}
export function parseMapCapabilities(value: unknown) {
  const result = parseMapResponse(value);
  if (!('dependencies' in result)) throw new Error('地图设置加载失败。');
  return result;
}
export function featureKey(layer: string, index: number, feature?: Feature | null): string {
  const parcelUid = extractFeatureParcelUid(feature, layer);
  return parcelUid ? `${layer}:${parcelUid}` : `${layer}:${index}`;
}
export function geometryVertices(geometry: Geometry | null): number {
  if (!geometry) return 0;
  if (geometry.type === 'GeometryCollection') return geometry.geometries.reduce((sum, item) => sum + geometryVertices(item), 0);
  const count = (value: unknown): number => {
    if (!Array.isArray(value)) return 0;
    if (typeof value[0] === 'number') return 1;
    return value.reduce((sum: number, item: unknown) => sum + count(item), 0);
  };
  return count(geometry.coordinates);
}
export function selectedMapFeatures(draft: MapDraft): { data: FeatureCollection; sources: FileReference[] } {
  if (draft.selection === 'viewport') return { data: { type: 'FeatureCollection', features: [] }, sources: [] };
  if (draft.selection === 'drawing') {
    const geometry = draft.view.geometry;
    if (!geometry) throw new Error('请先完成绘制，或选择引用当前视野。');
    return { data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: drawingProperties(draft.label, draft.view.geometryApproximate), geometry }] }, sources: [] };
  }
  const selectedSet = new Set(draft.selected);
  const features: Feature[] = [], sources = new Map<string, FileReference>();
  for (const layer of draft.layers) {
    let used = false;
    layer.data.features.forEach((feature, index) => {
      if (selectedSet.has(featureKey(layer.id, index, feature))) {
        features.push(feature);
        used = true;
      }
    });
    if (used) for (const reference of layer.sourceRefs) sources.set(`${reference.kind}:${reference.id}`, { ...reference });
  }
  if (!features.length && draft.identifiedTileFeature?.geometry) {
    const identified = draft.identifiedTileFeature;
    features.push({
      type: 'Feature',
      id: identified.fid,
      properties: {
        ...identified.properties,
        layer: identified.layerLabel,
        ...(identified.areaMu !== null ? { area_mu: identified.areaMu } : {}),
      },
      geometry: identified.geometry as Geometry,
    });
  }
  if (!features.length) throw new Error('请先在地图上选择要引用的区域或要素。');
  return { data: { type: 'FeatureCollection', features }, sources: [...sources.values()] };
}
export function resolveSelectionLabel(draft: MapDraft, features: Feature[]): string {
  const rawLabel = (draft.label ?? '').trim();
  if (rawLabel && rawLabel !== '地图范围') {
    return rawLabel.slice(0, 80);
  }
  if (draft.selection === 'features') {
    const names: string[] = [];
    const selectedSet = new Set(draft.selected);
    for (const layer of draft.layers) {
      layer.data.features.forEach((feature, index) => {
        if (selectedSet.has(featureKey(layer.id, index, feature))) {
          names.push(extractFeatureDisplayName(feature, layer.label, index, layer.data.features.length));
        }
      });
    }
    if (!names.length && draft.identifiedTileFeature) {
      names.push(draft.identifiedTileFeature.label || draft.identifiedTileFeature.layerLabel);
    }
    if (names.length === 1) {
      return names[0].slice(0, 80) || '地图范围';
    }
    if (names.length > 1) {
      const head = names[0].slice(0, 24);
      return `${head}等${names.length}个要素`.slice(0, 80);
    }
  }
  if (features.length === 1) {
    const propName = extractFeatureDisplayName(features[0], rawLabel || '地图范围', 0, 1);
    if (propName && propName !== '地图范围') {
      return propName.slice(0, 80);
    }
  }
  return rawLabel || '地图范围';
}
export const MAX_MAP_QUOTE_FEATURES = 1000;
export const MAX_MAP_QUOTE_VERTICES = 100_000;
export const MAX_MAP_QUOTE_BYTES = 4 * 1024 * 1024;

export function mapSnapshot(draft: MapDraft): MapSnapshot {
  const { data, sources } = selectedMapFeatures(draft);
  const selectedSet = new Set(draft.selected);
  const vertices = data.features.reduce((sum, feature) => sum + geometryVertices(feature.geometry), 0);
  if (data.features.length > MAX_MAP_QUOTE_FEATURES || vertices > MAX_MAP_QUOTE_VERTICES) {
    throw new Error(`单次最多引用 ${MAX_MAP_QUOTE_FEATURES} 个要素或 ${MAX_MAP_QUOTE_VERTICES} 个顶点，请减少选择。`);
  }
  const center = draft.view.center ?? [0, 0];
  const location = draft.selection === 'viewport' && draft.location
    && Math.abs(center[0] - draft.location.latitude) < 1e-6 && Math.abs(center[1] - draft.location.longitude) < 1e-6 ? draft.location : null;
  const approximateDrawing = draft.selection === 'drawing' && !!draft.view.geometryApproximate;
  const approximateFeatures = draft.selection === 'features' && (draft.layers.some((layer) => layer.coordinateApproximate
    && layer.data.features.some((feat, index) => selectedSet.has(featureKey(layer.id, index, feat))))
    || data.features.some((feature) => feature.properties?.approximate === true || (feature.properties?.origin === 'user_drawn' && feature.properties?.display_crs === 'GCJ02')));
  const gcjDisplay = draft.basemap?.renderer === 'amap' || approximateDrawing || approximateFeatures;
  const label = resolveSelectionLabel(draft, data.features);

  // Extract lightweight ParcelSelectionRef if all selected features are committed agri parcels of one plot
  const parcelUids: string[] = [];
  let parcelPlotId: string | null = null;
  let parcelSeasonId: string | null = null;
  let allAgriParcels = data.features.length > 0;
  let totalParcelMu = 0;
  const versionTokens: string[] = [];
  for (const feat of data.features) {
    const p = (feat.properties ?? {}) as Record<string, unknown>;
    const pUid = typeof p.parcel_uid === 'string' && p.parcel_uid ? p.parcel_uid : null;
    const pPlot = typeof p.plot_id === 'string' && p.plot_id ? p.plot_id : null;
    if (!pUid || !pPlot || (parcelPlotId && parcelPlotId !== pPlot)) {
      allAgriParcels = false;
      break;
    }
    parcelPlotId = pPlot;
    const pSeason = typeof p.season_id === 'string' && p.season_id ? p.season_id : null;
    if (pSeason && (!parcelSeasonId || parcelSeasonId === pSeason)) {
      parcelSeasonId = pSeason;
    }
    parcelUids.push(pUid);
    if (typeof p.geom_area_mu === 'number') totalParcelMu += p.geom_area_mu;
    versionTokens.push(`${pUid}@v${typeof p.version_no === 'number' ? p.version_no : 1}`);
  }

  const useLightweightParcelRefOnly = Boolean(allAgriParcels && parcelPlotId && data.features.length > 20);
  const effectiveFeatures: FeatureCollection = useLightweightParcelRefOnly
    ? { type: 'FeatureCollection', features: [] }
    : data;

  const snapshot: MapSnapshot = {
    kind: 'map-context',
    version: 1,
    crs: 'EPSG:4326',
    label,
    viewport: { center: [center[1], center[0]], zoom: draft.view.zoom ?? 2, bounds: draft.view.bounds ?? null },
    basemap: draft.basemap?.provider ?? 'none',
    origin: {
      selection: draft.selection,
      display_crs: gcjDisplay ? 'GCJ02' : 'WGS84',
      approximate: gcjDisplay || !!location,
      accuracy_m: location?.accuracyM ?? null,
    },
    features: effectiveFeatures as unknown as MapSnapshot['features'],
    source_refs: sources,
    parcel_selection_ref: allAgriParcels && parcelPlotId
      ? {
          plot_id: parcelPlotId,
          season_id: parcelSeasonId,
          parcel_uids: parcelUids,
          versions_digest: versionTokens.join(',').slice(0, 512),
          total_area_mu: Number(totalParcelMu.toFixed(4)),
        }
      : null,
  };

  if (new TextEncoder().encode(JSON.stringify(snapshot)).length > MAX_MAP_QUOTE_BYTES) {
    throw new Error(`选区数据超过 ${MAX_MAP_QUOTE_BYTES / (1024 * 1024)} MB，请减少选择。`);
  }
  return structuredClone(snapshot);
}
export function validateMapCreate(value: unknown): asserts value is MapPacketRequest {
  if (!validateRequest(value)) throw new Error('选区数据格式无效，请重新选择或检查坐标。');
}
export function mapSummary(packet: MapPacketInfo): string {
  return `${packet.label}（${packet.feature_count ? `${packet.feature_count}个要素` : '仅视口'}，WGS84）`;
}
export function mapLayerCollection(draft: MapDraft): GeoJsonObject {
  return {
    type: 'FeatureCollection',
    features: draft.layers
      .filter((layer) => layer.visible)
      .flatMap((layer) =>
        layer.data.features.map((feature, index) => ({
          ...feature,
          __mapKey: featureKey(layer.id, index, feature),
          __layerId: layer.id,
        })),
      ),
  } as FeatureCollection;
}
