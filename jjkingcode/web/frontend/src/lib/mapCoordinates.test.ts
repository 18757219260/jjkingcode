import { describe, expect, it } from 'vitest';
import { computeFeatureCollectionAreaMu, computeGeoJsonCenterAndZoom, computeGeometryAreaMu, displayGeometry, extractFeatureDisplayName, gcjToWgs, wgsToGcj } from './mapCoordinates';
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

describe('computeGeoJsonCenterAndZoom geometric centroid / bounding box centering', () => {
  it('computes exact center for a single point geometry', () => {
    const result = computeGeoJsonCenterAndZoom({ type: 'Point', coordinates: [119.05, 33.43] });
    expect(result).not.toBeNull();
    expect(result?.center).toEqual([33.43, 119.05]);
    expect(result?.zoom).toBe(16);
    expect(result?.bounds).toEqual([119.05, 33.43, 119.05, 33.43]);
  });

  it('computes bounding box center for a polygon instead of picking the first corner vertex', () => {
    // Square polygon from [119.0, 33.0] to [119.1, 33.1]
    const polygon = {
      type: 'Polygon' as const,
      coordinates: [
        [
          [119.0, 33.0],
          [119.1, 33.0],
          [119.1, 33.1],
          [119.0, 33.1],
          [119.0, 33.0],
        ],
      ],
    };
    const result = computeGeoJsonCenterAndZoom(polygon);
    expect(result).not.toBeNull();
    // True center must be (33.05, 119.05), NOT the corner vertex (33.0, 119.0)
    expect(result?.center[0]).toBeCloseTo(33.05, 5);
    expect(result?.center[1]).toBeCloseTo(119.05, 5);
    expect(result?.bounds).toEqual([119.0, 33.0, 119.1, 33.1]);
  });

  it('computes united bounds and center for a FeatureCollection with lines and points', () => {
    const fc = {
      type: 'FeatureCollection' as const,
      features: [
        {
          type: 'Feature' as const,
          properties: {},
          geometry: { type: 'Point' as const, coordinates: [118.0, 32.0] },
        },
        {
          type: 'Feature' as const,
          properties: {},
          geometry: { type: 'LineString' as const, coordinates: [[118.2, 32.2], [118.4, 32.4]] },
        },
      ],
    };
    const result = computeGeoJsonCenterAndZoom(fc);
    expect(result).not.toBeNull();
    expect(result?.center[0]).toBeCloseTo(32.2, 5);
    expect(result?.center[1]).toBeCloseTo(118.2, 5);
    expect(result?.bounds).toEqual([118.0, 32.0, 118.4, 32.4]);
  });

  it('returns null when input has no valid points', () => {
    expect(computeGeoJsonCenterAndZoom({ type: 'FeatureCollection', features: [] })).toBeNull();
  });

  it('computes spherical area in mu for polygons and returns null for points', () => {
    expect(computeGeometryAreaMu({ type: 'Point', coordinates: [118.0, 32.0] })).toBeNull();
    const poly = {
      type: 'Polygon' as const,
      coordinates: [[[118.0, 32.0], [118.001058, 32.0], [118.001058, 32.000899], [118.0, 32.000899], [118.0, 32.0]]],
    };
    const mu = computeGeometryAreaMu(poly);
    expect(mu).not.toBeNull();
    expect(mu!).toBeGreaterThan(13);
    expect(mu!).toBeLessThan(17);

    const totalMu = computeFeatureCollectionAreaMu([
      { type: 'Feature', properties: {}, geometry: poly },
      { type: 'Feature', properties: {}, geometry: poly },
    ]);
    expect(totalMu).not.toBeNull();
    expect(totalMu!).toBeCloseTo(mu! * 2, 0);
  });

  it('extracts human-readable feature display names from common shapefile attributes before index fallback', () => {
    const geom = { type: 'Point' as const, coordinates: [120, 32] };
    expect(extractFeatureDisplayName({ type: 'Feature', properties: { name: '东1田', plot: 'V1T1D1' }, geometry: geom }, 'layer.shp', 0, 42)).toBe('东1田');
    expect(extractFeatureDisplayName({ type: 'Feature', properties: { plot: 'V1T1D2', id: 2 }, geometry: geom }, 'layer.shp', 1, 42)).toBe('V1T1D2');
    expect(extractFeatureDisplayName({ type: 'Feature', properties: {}, geometry: geom }, 'layer.shp', 2, 42)).toBe('layer.shp #3');
    expect(extractFeatureDisplayName({ type: 'Feature', properties: {}, geometry: geom }, 'single.shp', 0, 1)).toBe('single.shp');
  });
});
