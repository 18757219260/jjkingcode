import { describe, expect, it } from 'vitest';
import { displayGeometry, gcjToWgs, wgsToGcj } from './mapCoordinates';
import { appendDrawingPoint, finishDrawing } from './mapDrawing';
import { mapSnapshot } from './maps';
import { EMPTY_MAP_DRAFT } from '@/store/useMapStore';
import { gisProviders } from '@/test/gisFixtures';

describe('GCJ02 display approximation, never scientific source mutation', () => {
  it('matches the publicly documented coordtransform README regression vector, not a survey control point', () => {
    const result = wgsToGcj([116.404, 39.915]);
    expect(result[0]).toBeCloseTo(116.41024449916938, 9);
    expect(result[1]).toBeCloseTo(39.91640428150164, 9);
    expect(gcjToWgs(result)[0]).toBeCloseTo(116.404, 8);
    expect(gcjToWgs(result)[1]).toBeCloseTo(39.915, 8);
  });
  it('does not apply mainland display offsets outside the approximation region and preserves height', () => {
    expect(wgsToGcj([2.35, 48.85, 71])).toEqual([2.35, 48.85, 71]);
    expect(gcjToWgs([-73.98, 40.75])).toEqual([-73.98, 40.75]);
    expect(wgsToGcj([118.5, 32.1, 42])[2]).toBe(42);
  });
  it.each([[181, 0], [0, 91], [NaN, 32], [118, Infinity]])('rejects invalid positions %s', (...point) => {
    expect(() => wgsToGcj(point)).toThrow(); expect(() => gcjToWgs(point)).toThrow();
  });
  it('transforms all nested display geometries without changing WGS84 source arrays', () => {
    const original = { type: 'GeometryCollection' as const, geometries: [
      { type: 'Polygon' as const, coordinates: [[[118, 32], [118.1, 32], [118, 32.1], [118, 32]]] },
      { type: 'MultiLineString' as const, coordinates: [[[118, 32], [118.1, 32.1]]] },
    ] };
    const saved = structuredClone(original), transformed = displayGeometry(original);
    expect(original).toEqual(saved); expect(transformed).not.toEqual(saved);
    expect(displayGeometry(transformed, gcjToWgs)).toMatchObject({ type: 'GeometryCollection' });
  });
  it('does not erase GCJ02-derived drawing uncertainty after disabling the basemap', () => {
    const draft = structuredClone(EMPTY_MAP_DRAFT);
    draft.view.geometry = { type: 'Point', coordinates: [116.404, 39.915] };
    draft.view.geometryApproximate = true; draft.basemap = null;
    expect(mapSnapshot(draft).origin).toMatchObject({ display_crs: 'GCJ02', approximate: true });
  });
  it('retains the approximation on saved drawing layers and declared re-imported drawing exports', () => {
    const draft = structuredClone(EMPTY_MAP_DRAFT);
    draft.selection = 'features'; draft.selected = ['saved:0']; draft.basemap = null;
    draft.layers = [{ id: 'saved', label: '先前绘制', visible: true, sourceRefs: [], coordinateApproximate: true,
      data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [116.404, 39.915] } }] } }];
    expect(mapSnapshot(draft).origin).toMatchObject({ approximate: true, display_crs: 'GCJ02' });
    draft.layers[0].coordinateApproximate = undefined;
    draft.layers[0].data.features[0].properties = { origin: 'user_drawn', display_crs: 'GCJ02', approximate: true };
    expect(mapSnapshot(draft).origin).toMatchObject({ approximate: true, display_crs: 'GCJ02' });
  });
  it('tags an AMap snapshot as approximate GCJ02 display while keeping EPSG4326 data and the original AOI', () => {
    const draft = structuredClone(EMPTY_MAP_DRAFT), point = { type: 'Point' as const, coordinates: [118.5, 32.1] };
    draft.view.geometry = point;
    draft.basemap = { ...gisProviders().providers[2], renderer: 'amap' };
    const packet = mapSnapshot(draft);
    expect(packet.origin).toMatchObject({ display_crs: 'GCJ02', approximate: true, accuracy_m: null });
    expect(packet.crs).toBe('EPSG:4326');
    expect((packet.features.features as Array<{ geometry: unknown }>)[0].geometry).toEqual(point);
  });
});

describe('shared WGS84 drawing semantics', () => {
  it('closes a three-distinct-vertex polygon exactly once', () => {
    expect(finishDrawing('polygon', [[118, 32], [119, 32], [118, 33]])).toEqual({ type: 'Polygon', coordinates: [[[118, 32], [119, 32], [118, 33], [118, 32]]] });
    expect(finishDrawing('polygon', [[118, 32], [119, 32]])).toBeNull();
  });
  it('resets points and completed rectangles on the next click without mutating old input', () => {
    const source = [[118, 32], [119, 33]];
    expect(appendDrawingPoint('rectangle', source, [120, 34])).toEqual([[120, 34]]);
    expect(source).toEqual([[118, 32], [119, 33]]);
    expect(appendDrawingPoint('point', source, [120, 34])).toEqual([[120, 34]]);
    expect(appendDrawingPoint('pan', source, [120, 34])).toBe(source);
    expect(finishDrawing('rectangle', source)).toMatchObject({ type: 'Polygon' });
  });
});
