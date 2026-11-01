import Ajv2020 from 'ajv/dist/2020';
import type { Feature, FeatureCollection, GeoJsonObject, Geometry } from 'geojson';
import type { FileReference, MapPacketInfo, MapPacketRequest, MapPacketResponse, MapSnapshot } from '@/generated/protocol';
import type { MapDraft } from '@/types/map';
import responseSchema from '@/generated/map-packet.schema.json';
import requestSchema from '@/generated/map-create.schema.json';
import { drawingProperties } from './mapDrawing';

const ajv = new Ajv2020({ strict: true });
const validateResponse = ajv.compile<MapPacketResponse>(responseSchema);
const validateRequest = ajv.compile<MapPacketRequest>(requestSchema);
export function parseMapResponse(value: unknown): MapPacketResponse {
  if (!validateResponse(value)) throw new Error('地图响应不符合当前协议，请刷新后重试。');
  return value;
}
export function parseMapInfo(value: unknown): MapPacketInfo {
  const result = parseMapResponse(value);
  if (!('reference' in result)) throw new Error('服务器未返回地图引用。');
  return result;
}
export function parseMapCapabilities(value: unknown) {
  const result = parseMapResponse(value);
  if (!('dependencies' in result)) throw new Error('地图能力响应不符合协议。');
  return result;
}
export function featureKey(layer: string, index: number) { return `${layer}:${index}`; }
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
    if (!geometry) throw new Error('请先完成绘制，或明确选择仅引用视口。');
    return { data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: drawingProperties(draft.label, draft.view.geometryApproximate), geometry }] }, sources: [] };
  }
  const features: Feature[] = [], sources = new Map<string, FileReference>();
  for (const layer of draft.layers) {
    let used = false;
    layer.data.features.forEach((feature, index) => { if (draft.selected.includes(featureKey(layer.id, index))) { features.push(feature); used = true; } });
    if (used) for (const reference of layer.sourceRefs) sources.set(`${reference.kind}:${reference.id}`, { ...reference });
  }
  if (!features.length) throw new Error('请明确选择要引用的要素，不会默认发送全部图层。');
  return { data: { type: 'FeatureCollection', features }, sources: [...sources.values()] };
}
export function mapSnapshot(draft: MapDraft): MapSnapshot {
  const { data, sources } = selectedMapFeatures(draft);
  const vertices = data.features.reduce((sum, feature) => sum + geometryVertices(feature.geometry), 0);
  if (data.features.length > 50 || vertices > 4000) throw new Error('地图引用最多50要素/4000顶点，请减少选择；不会截断。');
  const center = draft.view.center ?? [0, 0];
  const location = draft.selection === 'viewport' && draft.location
    && Math.abs(center[0] - draft.location.latitude) < 1e-6 && Math.abs(center[1] - draft.location.longitude) < 1e-6 ? draft.location : null;
  const approximateDrawing = draft.selection === 'drawing' && !!draft.view.geometryApproximate;
  const approximateFeatures = draft.selection === 'features' && (draft.layers.some((layer) => layer.coordinateApproximate
    && layer.data.features.some((_, index) => draft.selected.includes(featureKey(layer.id, index))))
    || data.features.some((feature) => feature.properties?.origin === 'user_drawn' && feature.properties?.display_crs === 'GCJ02' && feature.properties?.approximate === true));
  const gcjDisplay = draft.basemap?.renderer === 'amap' || approximateDrawing || approximateFeatures;
  const snapshot: MapSnapshot = { kind: 'map-context', version: 1, crs: 'EPSG:4326', label: draft.label,
    viewport: { center: [center[1], center[0]], zoom: draft.view.zoom ?? 2, bounds: draft.view.bounds ?? null },
    basemap: draft.basemap?.provider ?? 'none', origin: { selection: draft.selection, display_crs: gcjDisplay ? 'GCJ02' : 'WGS84', approximate: gcjDisplay || !!location, accuracy_m: location?.accuracyM ?? null },
    features: data as unknown as MapSnapshot['features'], source_refs: sources };
  if (new TextEncoder().encode(JSON.stringify(snapshot)).length > 64 * 1024) throw new Error('地图引用超过64KiB，请减少选择；不会截断。');
  return structuredClone(snapshot);
}
export function validateMapCreate(value: unknown): asserts value is MapPacketRequest {
  if (!validateRequest(value)) throw new Error('地图引用内容不符合协议，请核对有限坐标、范围和字段。');
}
export function mapSummary(packet: MapPacketInfo): string {
  return `${packet.label}（${packet.feature_count ? `${packet.feature_count}个要素` : '仅视口'}，WGS84）`;
}
export function mapLayerCollection(draft: MapDraft): GeoJsonObject {
  return { type: 'FeatureCollection', features: draft.layers.filter((layer) => layer.visible)
    .flatMap((layer) => layer.data.features.map((feature, index) => ({ ...feature, __mapKey: featureKey(layer.id, index) }))) } as FeatureCollection;
}
