import type { Feature, FeatureCollection, Geometry, Position } from 'geojson';
import { SQM_PER_MU } from './mapConstants';

// Display approximation, not an EPSG transform or survey correction. Regression reference:
// https://github.com/wandergis/coordtransform (documented 116.404,39.915 example).
const radians = Math.PI / 180, axis = 6378245, eccentricity = 0.006693421622965943;
function valid(point: Position): void {
  if (point.length < 2 || !point.every(Number.isFinite) || Math.abs(point[0]) > 180 || Math.abs(point[1]) > 90) throw new Error('仅支持有效的经纬度坐标（WGS84/GCJ02）。');
}
function outside([longitude, latitude]: Position): boolean { return longitude < 72.004 || longitude > 137.8347 || latitude < .8293 || latitude > 55.8271; }
export function wgsToGcj(point: Position): Position {
  valid(point); if (outside(point)) return [...point];
  const [longitude, latitude] = point, x = longitude - 105, y = latitude - 35;
  let north = -100 + 2 * x + 3 * y + .2 * y * y + .1 * x * y + .2 * Math.sqrt(Math.abs(x));
  let east = 300 + x + 2 * y + .1 * x * x + .1 * x * y + .1 * Math.sqrt(Math.abs(x));
  const shared = (20 * Math.sin(6 * x * Math.PI) + 20 * Math.sin(2 * x * Math.PI)) * 2 / 3;
  north += shared + (20 * Math.sin(y * Math.PI) + 40 * Math.sin(y * Math.PI / 3)) * 2 / 3 + (160 * Math.sin(y * Math.PI / 12) + 320 * Math.sin(y * Math.PI / 30)) * 2 / 3;
  east += shared + (20 * Math.sin(x * Math.PI) + 40 * Math.sin(x * Math.PI / 3)) * 2 / 3 + (150 * Math.sin(x * Math.PI / 12) + 300 * Math.sin(x * Math.PI / 30)) * 2 / 3;
  const latitudeRadians = latitude * radians, magic = 1 - eccentricity * Math.sin(latitudeRadians) ** 2;
  north = north * 180 / ((axis * (1 - eccentricity)) / (magic * Math.sqrt(magic)) * Math.PI);
  east = east * 180 / (axis / Math.sqrt(magic) * Math.cos(latitudeRadians) * Math.PI);
  return [longitude + east, latitude + north, ...point.slice(2)];
}
export function gcjToWgs(point: Position): Position {
  valid(point); if (outside(point)) return [...point];
  let guess = [...point];
  for (let count = 0; count < 12; count++) {
    const projected = wgsToGcj(guess), longitudeError = projected[0] - point[0], latitudeError = projected[1] - point[1];
    guess = [guess[0] - longitudeError, guess[1] - latitudeError, ...point.slice(2)];
    if (Math.max(Math.abs(longitudeError), Math.abs(latitudeError)) < 1e-9) return guess;
  }
  throw new Error('坐标转换失败，请检查坐标范围。');
}
export function displayGeometry(geometry: Geometry, convert = wgsToGcj): Geometry {
  if (geometry.type === 'GeometryCollection') return { type: geometry.type, geometries: geometry.geometries.map((item) => displayGeometry(item, convert)) };
  const walk = (value: unknown): unknown => Array.isArray(value) && typeof value[0] === 'number' ? convert(value as Position) : (value as unknown[]).map(walk);
  return { ...geometry, coordinates: walk(geometry.coordinates) } as Geometry;
}

export interface GeoCenterResult {
  center: [number, number]; // [lat, lng]
  zoom: number;
  bounds: [number, number, number, number]; // [minLng, minLat, maxLng, maxLat]
}

export function computeGeoJsonCenterAndZoom(data: FeatureCollection | Geometry | Feature): GeoCenterResult | null {
  const points: Position[] = [];
  const collect = (geom: Geometry | null | undefined) => {
    if (!geom) return;
    if (geom.type === 'GeometryCollection') {
      geom.geometries.forEach(collect);
      return;
    }
    const walk = (coords: unknown) => {
      if (Array.isArray(coords) && typeof coords[0] === 'number' && typeof coords[1] === 'number' && Number.isFinite(coords[0]) && Number.isFinite(coords[1])) {
        points.push(coords as Position);
      } else if (Array.isArray(coords)) {
        coords.forEach(walk);
      }
    };
    walk(geom.coordinates);
  };

  if ('type' in data) {
    if (data.type === 'FeatureCollection') {
      data.features.forEach((f) => collect(f.geometry));
    } else if (data.type === 'Feature') {
      collect(data.geometry);
    } else {
      collect(data as Geometry);
    }
  }

  if (!points.length) return null;

  if (points.length === 1) {
    return {
      center: [points[0][1], points[0][0]],
      zoom: 16,
      bounds: [points[0][0], points[0][1], points[0][0], points[0][1]],
    };
  }

  let minLng = Infinity, maxLng = -Infinity, minLat = Infinity, maxLat = -Infinity;
  for (const pt of points) {
    if (pt[0] < minLng) minLng = pt[0];
    if (pt[0] > maxLng) maxLng = pt[0];
    if (pt[1] < minLat) minLat = pt[1];
    if (pt[1] > maxLat) maxLat = pt[1];
  }

  return computeBoundsCenterAndZoom([minLng, minLat, maxLng, maxLat]);
}

export function computeBoundsCenterAndZoom(
  bounds: [number, number, number, number] | null | undefined,
): { center: [number, number]; zoom: number; bounds: [number, number, number, number] } | null {
  if (!bounds || bounds.length !== 4 || !bounds.every(Number.isFinite)) return null;
  const [minLng, minLat, maxLng, maxLat] = bounds;
  if (minLng > maxLng || minLat > maxLat) return null;

  const centerLat = (minLat + maxLat) / 2;
  const centerLng = (minLng + maxLng) / 2;
  const maxSpan = Math.max(Math.abs(maxLat - minLat), Math.abs(maxLng - minLng));

  let zoom = 15;
  if (maxSpan > 20) zoom = 4;
  else if (maxSpan > 10) zoom = 5;
  else if (maxSpan > 5) zoom = 7;
  else if (maxSpan > 2) zoom = 8;
  else if (maxSpan > 1) zoom = 9;
  else if (maxSpan > 0.5) zoom = 10;
  else if (maxSpan > 0.2) zoom = 11;
  else if (maxSpan > 0.1) zoom = 12;
  else if (maxSpan > 0.05) zoom = 13;
  else if (maxSpan > 0.02) zoom = 14;
  else if (maxSpan > 0.005) zoom = 15;
  else if (maxSpan > 0.001) zoom = 16;
  else zoom = 17;

  return {
    center: [centerLat, centerLng],
    zoom,
    bounds: [minLng, minLat, maxLng, maxLat],
  };
}

const EARTH_RADIUS_M = 6378137;

function sphericalRingAreaM2(ring: Position[]): number {
  if (ring.length < 3) return 0;
  let total = 0;
  for (let i = 0; i < ring.length; i++) {
    const p1 = ring[i];
    const p2 = ring[(i + 1) % ring.length];
    const lon1 = p1[0] * radians;
    const lat1 = p1[1] * radians;
    const lon2 = p2[0] * radians;
    const lat2 = p2[1] * radians;
    total += (lon2 - lon1) * (Math.sin(lat1) + Math.sin(lat2));
  }
  return Math.abs(total) * ((EARTH_RADIUS_M * EARTH_RADIUS_M) / 2);
}

function polygonAreaM2(rings: Position[][]): number {
  if (!rings.length) return 0;
  let area = sphericalRingAreaM2(rings[0]);
  for (let i = 1; i < rings.length; i++) {
    area -= sphericalRingAreaM2(rings[i]);
  }
  return Math.max(0, area);
}

function geometryAreaM2(geometry: Geometry | null | undefined): number {
  if (!geometry) return 0;
  if (geometry.type === 'Polygon') {
    return polygonAreaM2(geometry.coordinates);
  }
  if (geometry.type === 'MultiPolygon') {
    return geometry.coordinates.reduce((sum, poly) => sum + polygonAreaM2(poly), 0);
  }
  if (geometry.type === 'GeometryCollection') {
    return geometry.geometries.reduce((sum, child) => sum + geometryAreaM2(child), 0);
  }
  return 0;
}

export function computeGeometryAreaMu(geometry: Geometry | null | undefined): number | null {
  const areaM2 = geometryAreaM2(geometry);
  if (areaM2 <= 0) return null;
  return Number((areaM2 / SQM_PER_MU).toFixed(2));
}

export function computeFeatureCollectionAreaMu(features: Feature[] | null | undefined): number | null {
  if (!features?.length) return null;
  const totalM2 = features.reduce((sum, feature) => sum + geometryAreaM2(feature?.geometry), 0);
  if (totalM2 <= 0) return null;
  return Number((totalM2 / SQM_PER_MU).toFixed(2));
}

const FEATURE_NAME_KEYS = ['name', '名称', '地块名称', '地块名', 'plot_name', 'plot', 'label', 'title', 'bh', 'code'] as const;

export function extractFeatureDisplayName(
  feature: Feature | null | undefined,
  fallbackLabel: string,
  index: number,
  totalCount: number,
): string {
  const props = feature?.properties;
  if (props && typeof props === 'object') {
    for (const key of FEATURE_NAME_KEYS) {
      const val = (props as Record<string, unknown>)[key];
      if (typeof val === 'string' && val.trim()) {
        return val.trim();
      }
      if (typeof val === 'number' && Number.isFinite(val)) {
        return String(val);
      }
    }
  }
  return totalCount > 1 ? `${fallbackLabel} #${index + 1}` : fallbackLabel;
}

export function computeFeatureLabelPoint(geometry: Geometry | null | undefined): [number, number] | null {
  if (!geometry) return null;
  if (geometry.type !== 'Polygon' && geometry.type !== 'MultiPolygon') return null;
  const info = computeGeoJsonCenterAndZoom(geometry);
  if (!info) return null;
  return [info.center[1], info.center[0]]; // [lng, lat]
}

export function formatPolygonCanvasLabel(feature: Feature): string | null {
  const rawName = feature.properties?.name;
  if (typeof rawName !== 'string') return null;
  const cleanName = rawName.trim();
  if (!cleanName || cleanName === '地图范围') return null;
  const muRaw = feature.properties?.computed_area_mu;
  const estMu =
    typeof muRaw === 'number' && Number.isFinite(muRaw) && muRaw > 0
      ? Number(muRaw.toFixed(2))
      : computeGeometryAreaMu(feature.geometry);
  return estMu !== null ? `${cleanName} · ${estMu}亩` : cleanName;
}
