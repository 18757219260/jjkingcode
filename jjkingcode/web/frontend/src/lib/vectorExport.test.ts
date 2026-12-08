import { describe, expect, it, vi } from 'vitest';
import type { Feature } from 'geojson';
import {
  buildCleanFeatureCollection,
  downloadFeaturesAsGeoJson,
  downloadFeaturesAsKml,
  sanitizeExportFilename,
  serializeGeoJson,
  serializeKml,
} from './vectorExport';
import { resolveSelectionLabel } from './maps';
import type { MapDraft } from '@/types/map';

describe('vectorExport & naming helpers', () => {
  it('sanitizes filenames while preserving CJK characters', () => {
    expect(sanitizeExportFilename('我的', 'geojson')).toBe('我的.geojson');
    expect(sanitizeExportFilename('  我的/地块:01?  ', 'kml')).toBe('我的_地块_01.kml');
    expect(sanitizeExportFilename('report.geojson', 'geojson')).toBe('report.geojson');
    expect(sanitizeExportFilename('   ', 'geojson')).toBe('地图地块.geojson');
  });

  it('strips internal Leaflet/map keys from FeatureCollection properties and fills area_mu', () => {
    const fc = buildCleanFeatureCollection([
      {
        type: 'Feature',
        id: 1,
        properties: { name: '稻田A', __mapKey: 'draw_1:0', __layerId: 'draw_1', __tileHighlight: true, crop: '水稻' },
        geometry: {
          type: 'Polygon',
          coordinates: [[[120.0, 31.0], [120.01, 31.0], [120.01, 31.01], [120.0, 31.01], [120.0, 31.0]]],
        },
      } as Feature,
    ]);
    expect(fc.features).toHaveLength(1);
    expect(fc.features[0].properties?.name).toBe('稻田A');
    expect(fc.features[0].properties?.crop).toBe('水稻');
    expect(typeof fc.features[0].properties?.area_mu).toBe('number');
    expect(fc.features[0].properties?.__mapKey).toBeUndefined();
    expect(fc.features[0].properties?.__layerId).toBeUndefined();
    const parsed = JSON.parse(serializeGeoJson(fc));
    expect(parsed.type).toBe('FeatureCollection');
    expect(parsed.features[0].properties.__mapKey).toBeUndefined();
  });

  it('serializes Polygon, Point, and LineString features into escaped KML', () => {
    const fc = buildCleanFeatureCollection([
      {
        type: 'Feature',
        properties: { name: 'A&B <测试>', crop: '小麦' },
        geometry: {
          type: 'Polygon',
          coordinates: [[[120.0, 31.0], [120.02, 31.0], [120.02, 31.02], [120.0, 31.02], [120.0, 31.0]]],
        },
      },
      {
        type: 'Feature',
        properties: { name: '采样点1' },
        geometry: { type: 'Point', coordinates: [120.01, 31.01] },
      },
      {
        type: 'Feature',
        properties: { name: '沟渠' },
        geometry: { type: 'LineString', coordinates: [[120.0, 31.0], [120.02, 31.02]] },
      },
    ]);
    const kml = serializeKml(fc, '导出 & 图层');
    expect(kml).toContain('<?xml version="1.0" encoding="UTF-8"?>');
    expect(kml).toContain('<name>导出 &amp; 图层</name>');
    expect(kml).toContain('<name>A&amp;B &lt;测试&gt;</name>');
    expect(kml).toContain('<Polygon><outerBoundaryIs><LinearRing><coordinates>');
    expect(kml).toContain('<Point><coordinates>120.01,31.01,0</coordinates></Point>');
    expect(kml).toContain('<LineString><coordinates>120,31,0 120.02,31.02,0</coordinates></LineString>');
  });

  it('triggers download with sanitized filename and revokes object URL', () => {
    vi.useFakeTimers();
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    const createMock = vi.fn(() => 'blob:mock-1');
    const revokeMock = vi.fn();
    URL.createObjectURL = createMock;
    URL.revokeObjectURL = revokeMock;
    const clickSpy = vi.fn();
    const origCreateEl = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag: string) => {
      const el = origCreateEl(tag);
      if (tag === 'a') {
        vi.spyOn(el, 'click').mockImplementation(clickSpy);
      }
      return el;
    });

    try {
      const geoName = downloadFeaturesAsGeoJson(
        [{ type: 'Feature', properties: { name: '我的' }, geometry: { type: 'Point', coordinates: [120, 31] } }],
        '我的',
      );
      expect(geoName).toBe('我的.geojson');
      const kmlName = downloadFeaturesAsKml(
        [{ type: 'Feature', properties: { name: '我的' }, geometry: { type: 'Point', coordinates: [120, 31] } }],
        '我的',
      );
      expect(kmlName).toBe('我的.kml');
      expect(createMock).toHaveBeenCalledTimes(2);
      expect(clickSpy).toHaveBeenCalledTimes(2);
      vi.advanceTimersByTime(1500);
      expect(revokeMock).toHaveBeenCalledTimes(2);
    } finally {
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
      vi.useRealTimers();
      vi.restoreAllMocks();
    }
  });

  it('resolves selection label from selected feature name when draft label is default', () => {
    const feat: Feature = {
      type: 'Feature',
      properties: { name: '我的' },
      geometry: { type: 'Point', coordinates: [120, 31] },
    };
    const draft = {
      label: '地图范围',
      selection: 'features',
      selected: ['draw_1:0'],
      layers: [{ id: 'draw_1', label: '手绘图形', data: { type: 'FeatureCollection', features: [feat] }, sourceRefs: [], visible: true }],
      rasterLayers: [],
      view: { center: [0, 0], zoom: 2, geometry: null, points: [] },
      focus: null,
      basemap: null,
      drawingVisible: true,
      reference: null,
      references: [],
      pending: null,
      creating: false,
      error: null,
    } as unknown as MapDraft;

    expect(resolveSelectionLabel(draft, [feat])).toBe('我的');
    expect(resolveSelectionLabel({ ...draft, label: '自定义区域' }, [feat])).toBe('自定义区域');
  });
});
