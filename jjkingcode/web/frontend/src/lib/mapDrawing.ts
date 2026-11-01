import type { Geometry, Position } from 'geojson';
import type { MapPreviewState } from '@/types/preview';

export type MapMode = NonNullable<MapPreviewState['mode']>;
export const minimumPoints: Record<MapMode, number> = { pan: Infinity, point: 1, rectangle: 2, polygon: 3, path: 2 };

function ccw(p1: Position, p2: Position, p3: Position): number {
  return (p2[0] - p1[0]) * (p3[1] - p1[1]) - (p2[1] - p1[1]) * (p3[0] - p1[0]);
}

function onSegment(p: Position, a: Position, b: Position): boolean {
  return (
    p[0] >= Math.min(a[0], b[0]) - 1e-9 &&
    p[0] <= Math.max(a[0], b[0]) + 1e-9 &&
    p[1] >= Math.min(a[1], b[1]) - 1e-9 &&
    p[1] <= Math.max(a[1], b[1]) + 1e-9
  );
}

export function segmentsCrossOrTouch(a: Position, b: Position, c: Position, d: Position): boolean {
  const d1 = ccw(c, d, a);
  const d2 = ccw(c, d, b);
  const d3 = ccw(a, b, c);
  const d4 = ccw(a, b, d);

  if (
    ((d1 > 1e-9 && d2 < -1e-9) || (d1 < -1e-9 && d2 > 1e-9)) &&
    ((d3 > 1e-9 && d4 < -1e-9) || (d3 < -1e-9 && d4 > 1e-9))
  ) {
    return true;
  }

  if (Math.abs(d1) <= 1e-9 && onSegment(a, c, d)) return true;
  if (Math.abs(d2) <= 1e-9 && onSegment(b, c, d)) return true;
  if (Math.abs(d3) <= 1e-9 && onSegment(c, a, b)) return true;
  if (Math.abs(d4) <= 1e-9 && onSegment(d, a, b)) return true;

  return false;
}

export function isPolygonSelfIntersecting(rawPoints: Position[]): boolean {
  let points = rawPoints;
  if (
    points.length >= 4 &&
    Math.abs(points[0][0] - points[points.length - 1][0]) < 1e-9 &&
    Math.abs(points[0][1] - points[points.length - 1][1]) < 1e-9
  ) {
    points = points.slice(0, -1);
  }

  const n = points.length;
  if (n < 4) return false;

  // Check duplicate non-adjacent vertices
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      if (j === (i + 1) % n || i === (j + 1) % n) continue;
      if (
        Math.abs(points[i][0] - points[j][0]) < 1e-9 &&
        Math.abs(points[i][1] - points[j][1]) < 1e-9
      ) {
        return true;
      }
    }
  }

  // Check non-adjacent edges
  for (let i = 0; i < n; i++) {
    const a = points[i];
    const b = points[(i + 1) % n];
    for (let j = i + 1; j < n; j++) {
      if (j === i || j === (i + 1) % n || (i === 0 && j === n - 1)) continue;
      const c = points[j];
      const d = points[(j + 1) % n];

      if (segmentsCrossOrTouch(a, b, c, d)) {
        return true;
      }
    }
  }
  return false;
}

export function isPathSelfIntersecting(points: Position[]): boolean {
  const n = points.length;
  if (n < 3) return false;

  // Check duplicate vertices (duplicate consecutive or non-adjacent)
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      if (
        Math.abs(points[i][0] - points[j][0]) < 1e-9 &&
        Math.abs(points[i][1] - points[j][1]) < 1e-9
      ) {
        return true;
      }
    }
  }

  // Check adjacent edges folding back onto each other (U-turn on same segment)
  for (let i = 0; i < n - 2; i++) {
    const a = points[i];
    const b = points[i + 1];
    const c = points[i + 2];
    if (Math.abs(ccw(a, b, c)) <= 1e-9 && onSegment(c, a, b)) {
      if (Math.abs(c[0] - b[0]) > 1e-9 || Math.abs(c[1] - b[1]) > 1e-9) {
        return true;
      }
    }
  }

  // Check non-adjacent edges crossing or touching
  const m = n - 1; // number of edges
  for (let i = 0; i < m; i++) {
    const a = points[i];
    const b = points[i + 1];
    for (let j = i + 2; j < m; j++) {
      const c = points[j];
      const d = points[j + 1];
      if (segmentsCrossOrTouch(a, b, c, d)) {
        return true;
      }
    }
  }

  return false;
}

export function popDrawingPoint(points: Position[]): Position[] {
  if (points.length <= 1) return [];
  return points.slice(0, -1);
}

export function appendDrawingPoint(mode: MapMode, points: Position[], point: Position): Position[] {
  if (mode === 'pan' || points.length >= 2000) return points;
  return [...(mode === 'point' || mode === 'rectangle' && points.length >= 2 ? [] : points), [...point]];
}

export function drawingProperties(name: string, approximate = false): Record<string, string | boolean> {
  return { name, origin: 'user_drawn', ...(approximate ? { display_crs: 'GCJ02', approximate: true } : {}) };
}

export function finishDrawing(mode: MapMode, points: Position[]): Geometry | null {
  if (points.length < minimumPoints[mode]) return null;
  if (mode === 'point') return { type: 'Point', coordinates: [...points[0]] };
  if (mode === 'path') {
    if (isPathSelfIntersecting(points)) return null;
    return { type: 'LineString', coordinates: points.map((point) => [...point]) };
  }
  if (mode === 'polygon' && isPolygonSelfIntersecting(points)) return null;

  let ring: Position[];
  if (mode === 'rectangle') {
    const a = points[0], b = points.at(-1)!;
    const west = Math.min(a[0], b[0]), east = Math.max(a[0], b[0]), south = Math.min(a[1], b[1]), north = Math.max(a[1], b[1]);
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]];
  } else {
    ring = [...points.map((point) => [...point]), [...points[0]]];
  }
  return { type: 'Polygon', coordinates: [ring] };
}
