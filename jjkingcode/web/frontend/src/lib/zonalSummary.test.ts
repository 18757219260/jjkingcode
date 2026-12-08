import { describe, expect, it } from 'vitest';
import type { Geometry } from 'geojson';
import { extractSelectedPolygonGeometry, formatZonalStatsMarkdown } from './zonalSummary';

describe('zonalSummary helpers', () => {
  const polyA: Geometry = {
    type: 'Polygon',
    coordinates: [[[120.0, 31.0], [120.01, 31.0], [120.01, 31.01], [120.0, 31.01], [120.0, 31.0]]],
  };
  const polyB: Geometry = {
    type: 'Polygon',
    coordinates: [[[120.02, 31.02], [120.03, 31.02], [120.03, 31.03], [120.02, 31.03], [120.02, 31.02]]],
  };

  it('extracts single Polygon or combines multiple into MultiPolygon while skipping Points', () => {
    expect(extractSelectedPolygonGeometry([])).toBeNull();
    expect(extractSelectedPolygonGeometry([{ type: 'Point', coordinates: [120, 31] }])).toBeNull();
    expect(extractSelectedPolygonGeometry([polyA])).toEqual(polyA);

    const multi = extractSelectedPolygonGeometry([
      polyA,
      { type: 'Point', coordinates: [120, 31] },
      { type: 'GeometryCollection', geometries: [polyB] },
    ]);
    expect(multi).toEqual({
      type: 'MultiPolygon',
      coordinates: [
        (polyA as { type: 'Polygon'; coordinates: number[][][] }).coordinates,
        (polyB as { type: 'Polygon'; coordinates: number[][][] }).coordinates,
      ],
    });
  });

  it('formats Markdown summary with temporal context, band statistics, and non-overlap case', () => {
    const md = formatZonalStatsMarkdown({
      regionLabel: '稻田1号',
      areaMu: 12.5,
      results: [
        {
          layerLabel: 'ndvi.nc',
          result: {
            asset_id: 'a1',
            filename: 'ndvi.nc',
            sha256: 'a'.repeat(64),
            crs: 'EPSG:4326',
            intersects: true,
            sampled: false,
            all_touched_used: false,
            variable: 'ndvi',
            time_label: '2025-07-01',
            bands: [
              {
                band: 1,
                description: 'NDVI',
                unit: 'index',
                total_pixels: 100,
                valid_pixels: 95,
                valid_ratio: 0.95,
                min: 0.21,
                max: 0.88,
                mean: 0.642,
                std: 0.12,
                p50: 0.66,
              },
            ],
          },
        },
        {
          layerLabel: 'dem.tif',
          result: {
            asset_id: 'a2',
            filename: 'dem.tif',
            sha256: 'b'.repeat(64),
            intersects: false,
            bands: [],
          },
        },
      ],
    });

    expect(md).toContain('### 区域遥感统计：稻田1号（约 12.5 亩）');
    expect(md).toContain('**ndvi.nc** [变量 `ndvi` · 时间 2025-07-01]');
    expect(md).toContain('| B1 (NDVI) | 95/100 (95%) | 0.21 | 0.642 | 0.88 | 0.12 | 0.66 | index |');
    expect(md).toContain('**dem.tif**：所选多边形与影像范围未重叠。');
  });
});
