import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MapTab } from './MapTab';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMapStore } from '@/store/useMapStore';

vi.mock('@/lib/useOwnedQuery', () => ({
  useOwnedQuery: () => ({
    data: undefined,
    error: null,
    loading: false,
    refresh: vi.fn(),
    accept: vi.fn(),
  }),
}));

vi.mock('@/components/viewers/MapViewer', () => ({
  MapViewer: (props: { onRasterClick?: (lng: number, lat: number) => void }) => (
    <div aria-label="本地地图测试画布">
      <button type="button" onClick={() => props.onRasterClick?.(120.02, 31.02)}>
        点击地图叠加层
      </button>
    </div>
  ),
}));

const json = (value: unknown) =>
  ({
    ok: true,
    status: 200,
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => value,
  }) as Response;

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useMapStore.getState().ensure('s');
});

afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
});

describe('MapTab P0/P1 multi-layer click-through, raster point identify & colorbar', () => {
  it('clicks through top missed vector tile layer to lower hit layer', async () => {
    const topId = 'a'.repeat(32);
    const botId = 'b'.repeat(32);
    useMapStore.getState().addVectorTileLayer('s', {
      id: 'bot_layer',
      tileId: botId,
      label: '耕地地块.gpkg',
      tileUrl: `/api/vector-tiles/${botId}/{z}/{x}/{y}.png`,
      pointUrl: `/api/vector-tiles/${botId}/point`,
      bounds: [120, 31, 121, 32],
      featureCount: 5000,
      vertexCount: 25000,
      format: 'gpkg',
      outlineMinZoom: 13,
      fields: [{ name: 'crop', kind: 'categorical', distinct_count: 2, legend: [] }],
      styleField: null,
      opacity: 1,
      visible: true,
      zIndex: 350,
    });
    useMapStore.getState().addVectorTileLayer('s', {
      id: 'top_layer',
      tileId: topId,
      label: '乡镇边界.gpkg',
      tileUrl: `/api/vector-tiles/${topId}/{z}/{x}/{y}.png`,
      pointUrl: `/api/vector-tiles/${topId}/point`,
      bounds: [120, 31, 121, 32],
      featureCount: 20,
      vertexCount: 400,
      format: 'gpkg',
      outlineMinZoom: 13,
      fields: [],
      styleField: null,
      opacity: 1,
      visible: true,
      zIndex: 350,
    });

    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes(topId)) {
        return json({ tile_id: topId, found: false, longitude: 120.02, latitude: 31.02 });
      }
      return json({
        tile_id: botId,
        found: true,
        longitude: 120.02,
        latitude: 31.02,
        fid: 77,
        label: '耕地 77',
        area_mu: 8.4,
        geometry: {
          type: 'Polygon',
          coordinates: [[[120.01, 31.01], [120.03, 31.01], [120.03, 31.03], [120.01, 31.03], [120.01, 31.01]]],
        },
        properties: { name: '耕地 77', crop: '水稻' },
      });
    });

    render(<MapTab />);
    fireEvent.click(await screen.findByRole('button', { name: '点击地图叠加层' }));

    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    await within(bar).findByText('耕地 77');
    await within(bar).findByText('约 8.4 亩');
  });

  it('shows raster colorbar legend and falls back to raster point identify when vector tiles miss', async () => {
    useMapStore.getState().addRasterLayer('s', {
      id: 'ras1',
      label: 'ndvi.tif',
      source: 'data',
      assetId: 'r1',
      sha256: 'c'.repeat(64),
      url: '/api/data-assets/r1/raster-tiles/{z}/{x}/{y}.png?sha256=' + 'c'.repeat(64) + '&mode=singleband&band=1&vmin=0.1&vmax=0.9&palette=RdYlGn',
      tileUrlBase: '/api/data-assets/r1/raster-tiles/{z}/{x}/{y}.png?sha256=' + 'c'.repeat(64),
      pointUrl: '/api/data-assets/r1/raster-point?sha256=' + 'c'.repeat(64),
      bounds: [120, 31, 121, 32],
      opacity: 1,
      visible: true,
      zIndex: 300,
      mode: 'singleband',
      band: 1,
      vmin: 0.1,
      vmax: 0.9,
      palette: 'RdYlGn',
      bandDetails: [{
        index: 1,
        dtype: 'float32',
        color_interpretation: 'gray',
        unit: 'NDVI',
        scale: 1,
        offset: 0,
        nodata: null,
        nodata_is_nan: false,
        valid_pixels: 100,
      }],
    });

    vi.mocked(fetch).mockResolvedValue(
      json({
        asset_id: 'r1',
        filename: 'ndvi.tif',
        sha256: 'c'.repeat(64),
        longitude: 120.02,
        latitude: 31.02,
        crs: 'EPSG:4326',
        inside: true,
        column: 10,
        row: 12,
        bands: [{ band: 1, raw_value: 0.72, physical_value: 0.72, unit: 'NDVI', is_nodata: false }],
      }),
    );

    render(<MapTab />);
    const legend = await screen.findByLabelText('地图图层图例');
    await within(legend).findByText(/ndvi\.tif · 波段 1 \(NDVI\)/);

    fireEvent.click(screen.getByRole('button', { name: '点击地图叠加层' }));
    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    await within(bar).findByText('B1: 0.72 NDVI');

    fireEvent.click(within(bar).getByRole('button', { name: '像元详情' }));
    await waitFor(() => {
      expect(screen.getByRole('region', { name: '栅格像元详情' })).toBeTruthy();
    });
  });
});
