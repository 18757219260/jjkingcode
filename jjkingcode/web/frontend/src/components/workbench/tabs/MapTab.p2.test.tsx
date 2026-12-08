import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MapTab } from './MapTab';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMapStore } from '@/store/useMapStore';

vi.mock('@/lib/useOwnedQuery', () => ({
  useOwnedQuery: (path: string | null) => ({
    data: path?.includes('map-capabilities')
      ? {
          dependencies: { topology: true },
          snapshot_max_bytes: 4 * 1024 * 1024,
          snapshot_max_features: 5000,
          snapshot_max_vertices: 100000,
          vector_import_available: true,
          online_providers_available: false,
        }
      : undefined,
    error: null,
    loading: false,
    refresh: vi.fn(),
    accept: vi.fn(),
  }),
}));

vi.mock('@/components/viewers/MapViewer', () => ({
  MapViewer: () => <div aria-label="本地地图测试画布" />,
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
  vi.restoreAllMocks();
  useChatStore.getState().bindUser(null);
});

describe('MapTab P2 selection download, zonal stats & send to chat', () => {
  it('computes zonal stats for selected polygon and populates chat draft', async () => {
    const sha = 'd'.repeat(64);
    useMapStore.getState().addLayer('s', {
      id: 'draw_1',
      label: '水稻示范田',
      visible: true,
      sourceRefs: [],
      data: {
        type: 'FeatureCollection',
        features: [
          {
            type: 'Feature',
            properties: { name: '水稻示范田' },
            geometry: {
              type: 'Polygon',
              coordinates: [[[120.01, 31.01], [120.03, 31.01], [120.03, 31.03], [120.01, 31.03], [120.01, 31.01]]],
            },
          },
        ],
      },
    });
    useMapStore.getState().selectOnlyFeature('s', 'draw_1:0');
    useMapStore.getState().setSelection('s', 'features');

    useMapStore.getState().addRasterLayer('s', {
      id: 'ras_nc',
      label: 'ndvi.nc',
      source: 'data',
      assetId: 'r_nc',
      sha256: sha,
      url: `/api/data-assets/r_nc/raster-tiles/{z}/{x}/{y}.png?sha256=${sha}&mode=singleband&band=1&vmin=0&vmax=1&palette=viridis&variable=ndvi&time_index=1`,
      tileUrlBase: `/api/data-assets/r_nc/raster-tiles/{z}/{x}/{y}.png?sha256=${sha}`,
      pointUrl: `/api/data-assets/r_nc/raster-point?sha256=${sha}&variable=ndvi&time_index=1`,
      zonalUrl: `/api/data-assets/r_nc/raster-zonal?sha256=${sha}`,
      infoUrlBase: `/api/data-assets/r_nc/raster-info?sha256=${sha}`,
      bounds: [120, 31, 121, 32],
      opacity: 1,
      visible: true,
      zIndex: 300,
      mode: 'singleband',
      band: 1,
      vmin: 0,
      vmax: 1,
      palette: 'viridis',
      variable: 'ndvi',
      timeIndex: 1,
      bandDetails: [
        {
          index: 1,
          dtype: 'float32',
          color_interpretation: 'gray',
          unit: 'NDVI',
          scale: 1,
          offset: 0,
          nodata: null,
          nodata_is_nan: false,
          valid_pixels: 100,
        },
      ],
    });

    vi.mocked(fetch).mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes('/raster-zonal')) {
        const payload = JSON.parse(String(init?.body ?? '{}'));
        expect(payload.geometry.type).toBe('Polygon');
        expect(payload.variable).toBe('ndvi');
        expect(payload.time_index).toBe(1);
        return json({
          asset_id: 'r_nc',
          filename: 'ndvi.nc',
          sha256: sha,
          crs: 'EPSG:4326',
          intersects: true,
          sampled: false,
          all_touched_used: false,
          variable: 'ndvi',
          time_label: '2025-07-15',
          bands: [
            {
              band: 1,
              description: 'NDVI',
              unit: 'index',
              total_pixels: 400,
              valid_pixels: 380,
              valid_ratio: 0.95,
              min: 0.35,
              max: 0.89,
              mean: 0.712,
              std: 0.08,
              sum: 270.56,
              p10: 0.58,
              p25: 0.65,
              p50: 0.72,
              p75: 0.78,
              p90: 0.83,
            },
          ],
        });
      }
      if (url.includes('/api/map-packets/')) {
        return json({
          reference: { packet_id: 'p'.repeat(32), sha256: 'e'.repeat(64) },
          label: '水稻示范田',
          origin: { selection: 'features' },
          geometry_types: ['Polygon'],
          feature_count: 1,
          vertex_count: 5,
          bounds: [120.01, 31.01, 120.03, 31.03],
        });
      }
      return json({});
    });

    render(<MapTab />);
    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    expect(within(bar).getByRole('button', { name: '下载所选矢量' })).toBeTruthy();

    fireEvent.click(within(bar).getByRole('button', { name: '区域统计' }));
    const zonalPanel = await within(bar).findByRole('region', { name: '区域统计结果' });
    await within(zonalPanel).findByText('0.712');
    await within(zonalPanel).findByText(/380\/400 \(95%\)/);

    fireEvent.click(within(zonalPanel).getByRole('button', { name: '带入对话' }));
    await waitFor(() => {
      const draft = useChatStore.getState().sessions.s?.draft ?? '';
      expect(draft).toContain('### 区域遥感统计：水稻示范田');
      expect(draft).toContain('ndvi.nc');
      expect(draft).toContain('0.712');
    });
  });
});
