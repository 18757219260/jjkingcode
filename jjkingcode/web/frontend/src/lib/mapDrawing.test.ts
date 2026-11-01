import { describe, expect, it } from 'vitest';
import { finishDrawing, isPathSelfIntersecting, isPolygonSelfIntersecting, popDrawingPoint } from './mapDrawing';

describe('mapDrawing - self-intersecting detection', () => {
  it('identifies non-intersecting convex and concave polygons as valid', () => {
    // Normal counter-clockwise square
    const square = [[0, 0], [10, 0], [10, 10], [0, 10]];
    expect(isPolygonSelfIntersecting(square)).toBe(false);

    // L-shaped concave polygon
    const lShape = [[0, 0], [10, 0], [10, 5], [5, 5], [5, 10], [0, 10]];
    expect(isPolygonSelfIntersecting(lShape)).toBe(false);

    // Triangle
    const triangle = [[0, 0], [5, 10], [10, 0]];
    expect(isPolygonSelfIntersecting(triangle)).toBe(false);
  });

  it('detects bowtie / hourglass self-crossing polygon as invalid', () => {
    // Hourglass shape (edge 0-1 crosses edge 2-3)
    const hourglass = [[0, 0], [10, 10], [0, 10], [10, 0]];
    expect(isPolygonSelfIntersecting(hourglass)).toBe(true);

    // Also when passed closed ring
    const closedHourglass = [[0, 0], [10, 10], [0, 10], [10, 0], [0, 0]];
    expect(isPolygonSelfIntersecting(closedHourglass)).toBe(true);
  });

  it('detects edge-touching pinch points as invalid', () => {
    // Figure-8 with duplicate non-adjacent vertex
    const figure8 = [[0, 0], [5, 5], [10, 0], [10, 10], [5, 5], [0, 10]];
    expect(isPolygonSelfIntersecting(figure8)).toBe(true);
  });

  it('blocks finishDrawing when polygon self-intersects', () => {
    const hourglass = [[0, 0], [10, 10], [0, 10], [10, 0]];
    expect(finishDrawing('polygon', hourglass)).toBeNull();

    const square = [[0, 0], [10, 0], [10, 10], [0, 10]];
    const res = finishDrawing('polygon', square);
    expect(res).not.toBeNull();
    expect(res?.type).toBe('Polygon');
  });

  it('pops vertex properly with popDrawingPoint', () => {
    expect(popDrawingPoint([[1, 2], [3, 4], [5, 6]])).toEqual([[1, 2], [3, 4]]);
    expect(popDrawingPoint([[1, 2]])).toEqual([]);
    expect(popDrawingPoint([])).toEqual([]);
  });

  it('detects self-intersecting polylines and allows non-crossing polylines', () => {
    // Normal U-shaped polyline
    const uPath = [[0, 10], [0, 0], [10, 0], [10, 10]];
    expect(isPathSelfIntersecting(uPath)).toBe(false);

    // Normal 2-point line segment
    const line2 = [[0, 0], [10, 10]];
    expect(isPathSelfIntersecting(line2)).toBe(false);

    // Self-crossing polyline (X-cross)
    const xCross = [[0, 0], [10, 10], [0, 10], [10, 0]];
    expect(isPathSelfIntersecting(xCross)).toBe(true);

    // Polyline touching its own earlier vertex (loop)
    const loop = [[0, 0], [10, 0], [10, 10], [0, 0]];
    expect(isPathSelfIntersecting(loop)).toBe(true);

    // Polyline folding back along the previous segment
    const foldBack = [[0, 0], [10, 0], [5, 0]];
    expect(isPathSelfIntersecting(foldBack)).toBe(true);

    // Blocks finishDrawing on self-intersecting path
    expect(finishDrawing('path', xCross)).toBeNull();
    expect(finishDrawing('path', foldBack)).toBeNull();

    // Allows finishDrawing on valid path
    const valid = finishDrawing('path', uPath);
    expect(valid).not.toBeNull();
    expect(valid?.type).toBe('LineString');
  });
});
