import type { Geometry, Position } from 'geojson';
import { computeFeatureCollectionAreaMu } from './mapCoordinates';

export type LngLat = [number, number];

const EPS = 1e-10;

function distSq(a: LngLat, b: LngLat): number {
  const dx = a[0] - b[0];
  const dy = a[1] - b[1];
  return dx * dx + dy * dy;
}

export function dedupeConsecutivePoints(points: LngLat[], epsSq = 1e-16): LngLat[] {
  const out: LngLat[] = [];
  for (const pt of points) {
    if (!Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) continue;
    if (out.length === 0 || distSq(out[out.length - 1], pt) > epsSq) {
      out.push([pt[0], pt[1]]);
    }
  }
  return out;
}

export function openRingFromGeometry(geom: Geometry | null | undefined): LngLat[] | null {
  if (!geom) return null;
  let raw: Position[] | null = null;
  if (geom.type === 'Polygon') {
    raw = geom.coordinates[0] ?? null;
  } else if (geom.type === 'MultiPolygon' && geom.coordinates.length === 1) {
    raw = geom.coordinates[0]?.[0] ?? null;
  }
  if (!raw || raw.length < 4) return null;
  const ring = raw.map((c) => [Number(c[0]), Number(c[1])] as LngLat);
  const first = ring[0];
  const last = ring[ring.length - 1];
  const open = distSq(first, last) < 1e-16 ? ring.slice(0, -1) : ring;
  const cleaned = dedupeConsecutivePoints(open);
  if (cleaned.length >= 2 && distSq(cleaned[0], cleaned[cleaned.length - 1]) < 1e-16) {
    cleaned.pop();
  }
  return cleaned.length >= 3 ? cleaned : null;
}

export function closeRing(openRing: LngLat[]): LngLat[] {
  if (openRing.length === 0) return [];
  const first = openRing[0];
  const last = openRing[openRing.length - 1];
  return distSq(first, last) < 1e-16 ? [...openRing] : [...openRing, [first[0], first[1]]];
}

export function computeOpenRingAreaMu(openRing: LngLat[]): number | null {
  if (openRing.length < 3) return null;
  return computeFeatureCollectionAreaMu([
    {
      type: 'Feature',
      properties: {},
      geometry: { type: 'Polygon', coordinates: [closeRing(openRing)] },
    },
  ]);
}

function cross2d(ax: number, ay: number, bx: number, by: number): number {
  return ax * by - ay * bx;
}

/**
 * Computes intersection of closed segments AB and CD.
 * Returns parameter t on AB in [0, 1] and u on CD in [0, 1] when non-collinearly intersecting.
 */
function segmentIntersection(
  a: LngLat,
  b: LngLat,
  c: LngLat,
  d: LngLat,
): { t: number; u: number; point: LngLat } | null {
  const rx = b[0] - a[0];
  const ry = b[1] - a[1];
  const sx = d[0] - c[0];
  const sy = d[1] - c[1];
  const denom = cross2d(rx, ry, sx, sy);
  if (Math.abs(denom) < EPS) return null;
  const qpx = c[0] - a[0];
  const qpy = c[1] - a[1];
  const t = cross2d(qpx, qpy, sx, sy) / denom;
  const u = cross2d(qpx, qpy, rx, ry) / denom;
  if (t < -1e-7 || t > 1 + 1e-7 || u < -1e-7 || u > 1 + 1e-7) return null;
  const tc = Math.max(0, Math.min(1, t));
  const uc = Math.max(0, Math.min(1, u));
  return {
    t: tc,
    u: uc,
    point: [a[0] + tc * rx, a[1] + tc * ry],
  };
}

export function isOpenRingSelfIntersecting(openRing: LngLat[]): boolean {
  const n = openRing.length;
  if (n < 4) return false;
  for (let i = 0; i < n; i++) {
    const a1 = openRing[i];
    const a2 = openRing[(i + 1) % n];
    for (let j = i + 2; j < n; j++) {
      if (i === 0 && j === n - 1) continue; // adjacent edges sharing vertex 0
      const b1 = openRing[j];
      const b2 = openRing[(j + 1) % n];
      const hit = segmentIntersection(a1, a2, b1, b2);
      if (hit) return true;
    }
  }
  return false;
}

/**
 * Shoelace signed planar area (scaled by cos(lat) for quick accurate relative comparison).
 */
function planarAreaAbs(openRing: LngLat[]): number {
  const n = openRing.length;
  if (n < 3) return 0;
  let avgLat = 0;
  for (const p of openRing) avgLat += p[1];
  const cosLat = Math.cos(((avgLat / n) * Math.PI) / 180);
  let sum = 0;
  for (let i = 0; i < n; i++) {
    const p1 = openRing[i];
    const p2 = openRing[(i + 1) % n];
    sum += p1[0] * cosLat * p2[1] - p2[0] * cosLat * p1[1];
  }
  return Math.abs(sum) * 0.5;
}

interface Crossing {
  edgeIdx: number;
  edgePos: number; // edgeIdx + edgeT in [0, n)
  linePos: number; // lineIdx + lineT
  point: LngLat;
}

function collectRingArc(ring: LngLat[], from: Crossing, to: Crossing): LngLat[] {
  const n = ring.length;
  const pts: LngLat[] = [from.point];
  let idx = (from.edgeIdx + 1) % n;
  const endEdge = to.edgeIdx;

  // Same edge case
  if (from.edgeIdx === endEdge) {
    if (to.edgePos >= from.edgePos) {
      pts.push(to.point);
      return dedupeConsecutivePoints(pts);
    }
    // Wrap all the way around the ring
    for (let step = 0; step < n; step++) {
      pts.push(ring[(from.edgeIdx + 1 + step) % n]);
    }
    pts.push(to.point);
    return dedupeConsecutivePoints(pts);
  }

  let guard = 0;
  while (guard <= n) {
    pts.push(ring[idx]);
    if (idx === endEdge) break;
    idx = (idx + 1) % n;
    guard++;
  }
  pts.push(to.point);
  return dedupeConsecutivePoints(pts);
}

export type ReshapeResult =
  | { ok: true; ring: LngLat[]; mode: 'trim' | 'extend' }
  | { ok: false; reason: string };

/**
 * QGIS / ArcGIS style "Reshape" tool for a single polygon outer ring.
 * Draws a polyline that crosses the existing boundary at least twice (in & out);
 * replaces the boundary arc between the first and last crossing with the sketched line,
 * keeping the valid larger-area result (naturally handles both inward trim and outward extension).
 */
export function reshapePolygonRing(rawRing: LngLat[], rawSketch: LngLat[]): ReshapeResult {
  const ring = dedupeConsecutivePoints(rawRing);
  if (ring.length >= 2 && distSq(ring[0], ring[ring.length - 1]) < 1e-16) {
    ring.pop();
  }
  const sketch = dedupeConsecutivePoints(rawSketch);
  if (ring.length < 3) {
    return { ok: false, reason: '原多边形顶点不足 3 个，无法修边。' };
  }
  if (sketch.length < 2) {
    return { ok: false, reason: '修边折线至少需要 2 个点。' };
  }

  const n = ring.length;
  const crossings: Crossing[] = [];

  for (let li = 0; li < sketch.length - 1; li++) {
    const s1 = sketch[li];
    const s2 = sketch[li + 1];
    for (let ei = 0; ei < n; ei++) {
      const e1 = ring[ei];
      const e2 = ring[(ei + 1) % n];
      const hit = segmentIntersection(e1, e2, s1, s2);
      if (!hit) continue;
      crossings.push({
        edgeIdx: ei,
        edgePos: ei + hit.t,
        linePos: li + hit.u,
        point: hit.point,
      });
    }
  }

  crossings.sort((a, b) => a.linePos - b.linePos);
  const unique: Crossing[] = [];
  for (const c of crossings) {
    if (unique.length === 0 || distSq(unique[unique.length - 1].point, c.point) > 1e-14) {
      unique.push(c);
    }
  }

  if (unique.length < 2) {
    return { ok: false, reason: '请让修边折线至少两次跨过原田块边界（先跨入再跨出，或从边界拉出再回到边界）。' };
  }

  const first = unique[0];
  const last = unique[unique.length - 1];

  // Build interior sketch chain from first crossing to last crossing
  const sketchSub: LngLat[] = [first.point];
  for (let i = 0; i < sketch.length; i++) {
    if (i > first.linePos + 1e-7 && i < last.linePos - 1e-7) {
      sketchSub.push(sketch[i]);
    }
  }
  sketchSub.push(last.point);
  const cleanSketchSub = dedupeConsecutivePoints(sketchSub);
  const cleanSketchRev = [...cleanSketchSub].reverse();

  // Two complementary arcs along the original polygon boundary
  const arcLastToFirst = collectRingArc(ring, last, first);
  const arcFirstToLast = collectRingArc(ring, first, last);

  const normalizeCandidate = (pts: LngLat[]): LngLat[] => {
    const deduped = dedupeConsecutivePoints(pts);
    if (deduped.length >= 2 && distSq(deduped[0], deduped[deduped.length - 1]) < 1e-16) {
      deduped.pop();
    }
    return deduped;
  };

  // Candidate A: sketch (first -> last) + arc (last -> first)
  const candA = normalizeCandidate([...cleanSketchSub, ...arcLastToFirst.slice(1)]);
  // Candidate B: reversed sketch (last -> first) + arc (first -> last)
  const candB = normalizeCandidate([...cleanSketchRev, ...arcFirstToLast.slice(1)]);

  const validCandidates = [candA, candB]
    .filter((c) => c.length >= 3 && !isOpenRingSelfIntersecting(c))
    .map((c) => ({ ring: c, area: planarAreaAbs(c) }))
    .filter((c) => c.area > 1e-14);

  if (validCandidates.length === 0) {
    return { ok: false, reason: '修边折线导致多边形自相交或面积无效，请重新画一条平滑折线。' };
  }

  validCandidates.sort((a, b) => b.area - a.area);
  const best = validCandidates[0];
  const origArea = planarAreaAbs(ring);
  return {
    ok: true,
    ring: best.ring,
    mode: best.area >= origArea ? 'extend' : 'trim',
  };
}

function perpDistanceMeters(pt: LngLat, a: LngLat, b: LngLat, cosLat: number): number {
  const mPerDegLat = 111_320;
  const mPerDegLon = 111_320 * cosLat;
  const px = (pt[0] - a[0]) * mPerDegLon;
  const py = (pt[1] - a[1]) * mPerDegLat;
  const bx = (b[0] - a[0]) * mPerDegLon;
  const by = (b[1] - a[1]) * mPerDegLat;
  const lenSq = bx * bx + by * by;
  if (lenSq < 1e-12) return Math.hypot(px, py);
  const t = Math.max(0, Math.min(1, (px * bx + py * by) / lenSq));
  return Math.hypot(px - t * bx, py - t * by);
}

function rdpChain(points: LngLat[], toleranceM: number, cosLat: number): LngLat[] {
  if (points.length <= 2) return points;
  const first = points[0];
  const last = points[points.length - 1];
  let maxDist = -1;
  let maxIdx = 0;
  for (let i = 1; i < points.length - 1; i++) {
    const d = perpDistanceMeters(points[i], first, last, cosLat);
    if (d > maxDist) {
      maxDist = d;
      maxIdx = i;
    }
  }
  if (maxDist > toleranceM) {
    const left = rdpChain(points.slice(0, maxIdx + 1), toleranceM, cosLat);
    const right = rdpChain(points.slice(maxIdx), toleranceM, cosLat);
    return [...left.slice(0, -1), ...right];
  }
  return [first, last];
}

/**
 * Douglas-Peucker simplification for a closed polygon outer ring (in WGS-84 degrees, tolerance in meters).
 * Splits at the farthest vertex pair so endpoints are preserved cleanly and guarantees >= 3 non-crossing vertices.
 */
export function simplifyOpenRing(rawRing: LngLat[], toleranceM = 0.6): LngLat[] {
  const ring = dedupeConsecutivePoints(rawRing);
  if (ring.length <= 4) return ring;

  let avgLat = 0;
  for (const p of ring) avgLat += p[1];
  const cosLat = Math.max(0.1, Math.cos(((avgLat / ring.length) * Math.PI) / 180));

  // Find vertex farthest from vertex 0 to split the closed loop into two balanced open chains
  let splitIdx = Math.floor(ring.length / 2);
  let bestDist = -1;
  for (let i = 1; i < ring.length; i++) {
    const dx = (ring[i][0] - ring[0][0]) * cosLat;
    const dy = ring[i][1] - ring[0][1];
    const d = dx * dx + dy * dy;
    if (d > bestDist) {
      bestDist = d;
      splitIdx = i;
    }
  }

  const chain1 = rdpChain(ring.slice(0, splitIdx + 1), toleranceM, cosLat);
  const chain2 = rdpChain([...ring.slice(splitIdx), ring[0]], toleranceM, cosLat);
  const merged = dedupeConsecutivePoints([...chain1.slice(0, -1), ...chain2.slice(0, -1)]);

  if (merged.length < 3 || isOpenRingSelfIntersecting(merged)) {
    return ring;
  }
  return merged;
}
