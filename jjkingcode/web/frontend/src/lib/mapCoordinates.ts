import type { Feature, FeatureCollection, Geometry, Position } from 'geojson';

// Display approximation, not an EPSG transform or survey correction. Regression reference:
// https://github.com/wandergis/coordtransform (documented 116.404,39.915 example).
const radians = Math.PI / 180, axis = 6378245, eccentricity = 0.006693421622965943;
function valid(point: Position): void {
  if (point.length < 2 || !point.every(Number.isFinite) || Math.abs(point[0]) > 180 || Math.abs(point[1]) > 90) throw new Error('显示转换只接受有限WGS84/GCJ02经纬度。');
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
  throw new Error('显示反变换未收敛，未将近似坐标当作WGS84输入。');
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

  const centerLat = (minLat + maxLat) / 2;
  const centerLng = (minLng + maxLng) / 2;
  const latSpan = Math.abs(maxLat - minLat);
  const lngSpan = Math.abs(maxLng - minLng);
  const maxSpan = Math.max(latSpan, lngSpan);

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
