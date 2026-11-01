import type { Geometry, Position } from 'geojson';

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
