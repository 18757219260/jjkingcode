import { describe, expect, it } from 'vitest';
import type { Feature } from 'geojson';
import {
  buildRasterLayerUrl,
  buildVectorTileUrl,
  computeFeatureChoroplethColor,
  extractIdentifiedFeatureName,
  extractLayerFields,
  LAYER_COLOR_PALETTE,
  nonInternalFeatureProperties,
  pickDistinctLayerColor,
  resolveLayerColor,
} from './vectorStyling';

describe('vectorStyling helpers', () => {
  it('picks distinct unused colors before cycling the palette', () => {
    expect(pickDistinctLayerColor([])).toBe(LAYER_COLOR_PALETTE[0]);
    expect(pickDistinctLayerColor([LAYER_COLOR_PALETTE[0]])).toBe(LAYER_COLOR_PALETTE[1]);
    expect(pickDistinctLayerColor(LAYER_COLOR_PALETTE)).toBe(LAYER_COLOR_PALETTE[0]);
    const list = [{ id: 'a' }, { id: 'b' }, { id: 'c', color: '#111111' }];
    expect(resolveLayerColor(list, 'a')).toBe(LAYER_COLOR_PALETTE[0]);
    expect(resolveLayerColor(list, 'b')).toBe(LAYER_COLOR_PALETTE[1]);
    expect(resolveLayerColor(list, 'c')).toBe('#111111');
  });

  it('extracts categorical and numeric fields cleanly and computes choropleth colors', () => {
    const features: Feature[] = [
      { type: 'Feature', properties: { crop: '水稻', yield: 450, _internal: 'skip' }, geometry: { type: 'Point', coordinates: [120, 31] } },
      { type: 'Feature', properties: { crop: '小麦', yield: 500 }, geometry: { type: 'Point', coordinates: [120.1, 31.1] } },
      { type: 'Feature', properties: { crop: '水稻', yield: 520 }, geometry: { type: 'Point', coordinates: [120.2, 31.2] } },
      { type: 'Feature', properties: { crop: '水稻', yield: 540 }, geometry: { type: 'Point', coordinates: [120.3, 31.3] } },
      { type: 'Feature', properties: { crop: '小麦', yield: 560 }, geometry: { type: 'Point', coordinates: [120.4, 31.4] } },
      { type: 'Feature', properties: { crop: '水稻', yield: 580 }, geometry: { type: 'Point', coordinates: [120.5, 31.5] } },
      { type: 'Feature', properties: { crop: '小麦', yield: 610 }, geometry: { type: 'Point', coordinates: [120.6, 31.6] } },
    ];
    const fields = extractLayerFields(features);
    const cropField = fields.find((f) => f.name === 'crop');
    const yieldField = fields.find((f) => f.name === 'yield');
    expect(fields.some((f) => f.name === '_internal')).toBe(false);
    expect(cropField?.kind).toBe('categorical');
    expect((cropField?.legend ?? []).map((item) => item.label)).toEqual(['水稻', '小麦']);
    expect(yieldField?.kind).toBe('numeric');
    expect(yieldField?.legend).toHaveLength(5);

    const riceColor = computeFeatureChoroplethColor(features[0], cropField, '#000000');
    const wheatColor = computeFeatureChoroplethColor(features[1], cropField, '#000000');
    expect(riceColor).not.toBe(wheatColor);

    const lowYieldColor = computeFeatureChoroplethColor(features[0], yieldField, '#000000');
    const highYieldColor = computeFeatureChoroplethColor(features[6], yieldField, '#000000');
    expect(lowYieldColor).not.toBe(highYieldColor);
  });

  it('builds tile URLs and filters internal properties', () => {
    expect(
      buildVectorTileUrl('/api/vector-tiles/abc/{z}/{x}/{y}.png', {
        color: '#2563eb',
        styleField: 'crop',
        filterField: 'crop',
        filterValue: '水稻',
      }),
    ).toBe('/api/vector-tiles/abc/{z}/{x}/{y}.png?color=%232563eb&style_field=crop&filter_field=crop&filter_value=%E6%B0%B4%E7%A8%BB');
    expect(
      buildRasterLayerUrl('/api/projects/p1/raster-tiles/{z}/{x}/{y}.png?path=dem.tif', {
        mode: 'singleband',
        band: 2,
        vmin: 10,
        vmax: 85,
        palette: 'RdYlGn',
      }),
    ).toBe('/api/projects/p1/raster-tiles/{z}/{x}/{y}.png?path=dem.tif&mode=singleband&band=2&vmin=10&vmax=85&palette=RdYlGn');
    expect(
      buildRasterLayerUrl('/api/projects/p1/raster-tiles/{z}/{x}/{y}.png?path=s2.tif', {
        mode: 'rgb',
        rgbBands: [4, 3, 2],
      }),
    ).toBe('/api/projects/p1/raster-tiles/{z}/{x}/{y}.png?path=s2.tif&mode=rgb&bands=4%2C3%2C2');
    expect(nonInternalFeatureProperties({ name: '东块', origin: 'user_drawn', __mapKey: 'a:0', empty: '' }))
      .toEqual([['name', '东块']]);
    expect(extractIdentifiedFeatureName({ parcel_name: '示范田', name: '1号田' }, 9)).toBe('1号田');
    expect(extractIdentifiedFeatureName({}, 42, '乡镇')).toBe('乡镇 #42');
  });
});
