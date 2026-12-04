import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import * as api from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { gisProviders } from '@/test/gisFixtures';
import { RasterAssetViewer } from './RasterAssetViewer';

vi.mock('@/components/viewers/MapViewer', () => ({
  MapViewer: (props: { rasterLayers?: Array<{ url: string }>; onRasterClick?: (longitude: number, latitude: number) => void }) => <div>
    <output data-testid="raster-url">{props.rasterLayers?.[0]?.url ?? ''}</output>
    <button onClick={() => props.onRasterClick?.(120.005, 30.995)}>点击像元</button>
  </div>,
}));

const sha256 = 'a'.repeat(64);
const target = { id: 'asset-123', source: 'artifact' as const, sha256 };
const metadata = {
  filename: 'sample.tif', asset_id: target.id, sha256, driver: 'GTiff',
  width: 3, height: 2, pixel_count: 6, crs: 'EPSG:4326',
  bounds: [120, 30.98, 120.03, 31], bounds_wgs84: [120, 30.98, 120.03, 31],
  transform: [0.01, 0, 120, 0, -0.01, 31],
  bands: [{ index: 1, dtype: 'uint16', color_interpretation: 'Gray', unit: 'm', scale: 2, offset: 10, nodata: 65535, nodata_is_nan: false }],
};
const point = {
  asset_id: target.id, filename: metadata.filename, sha256, longitude: 120.005, latitude: 30.995,
  crs: 'EPSG:4326', inside: true, column: 0, row: 0,
  bands: [{ band: 1, raw_value: 5, physical_value: 20, unit: 'm', is_nodata: false }],
};

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.restoreAllMocks(); });

describe('RasterAssetViewer', () => {
  it('uses verified protocol metadata for same-origin tiles and displays parsed raw and physical point values', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockImplementation(async (url) =>
      String(url).includes('/raster-point?') ? point : metadata);
    render(<RasterAssetViewer target={target} />);

    expect(await screen.findByText('3 × 2 · 6 像元')).not.toBeNull();
    const tileUrl = await screen.findByTestId('raster-url').then((node) => node.textContent ?? '');
    expect(tileUrl).toMatch(/^\/api\/artifacts\/asset-123\/raster-tiles\/\{z\}\/\{x\}\/\{y\}\.png\?/);
    const tileParams = new URLSearchParams(tileUrl.split('?')[1]);
    expect(tileParams.get('sha256')).toBe(sha256);
    expect(tileParams.get('mode')).toBe('singleband');
    expect(tileParams.get('band')).toBe('1');
    expect(tileParams.get('palette')).toBe('viridis');
    expect(request).toHaveBeenCalledWith(`/api/artifacts/${target.id}/raster-info?sha256=${sha256}`, expect.anything());

    fireEvent.click(screen.getByRole('button', { name: '点击像元' }));
    expect(await screen.findByText('20')).not.toBeNull();
    expect(screen.getByText('5')).not.toBeNull();
    expect(screen.getByText('像元查询 · sample.tif')).not.toBeNull();
    expect(request).toHaveBeenCalledWith(`/api/artifacts/${target.id}/raster-point?sha256=${sha256}&longitude=120.005&latitude=30.995`, expect.anything());
  });

  it('auto-populates p2/p98 stretch for float32 bands and skips all-nodata band 1', async () => {
    const floatMeta = {
      ...metadata,
      filename: 's2_10m.tif',
      bands: [
        { index: 1, dtype: 'uint8', color_interpretation: 'gray', unit: null, scale: 1, offset: 0, nodata: 0, nodata_is_nan: false, valid_pixels: 0 },
        { index: 2, dtype: 'float32', color_interpretation: 'undefined', description: 'B02', unit: null, scale: 1, offset: 0, nodata: null, nodata_is_nan: true, min_value: 0.03, max_value: 0.12, p2: 0.035, p98: 0.103, valid_pixels: 374 },
      ],
    };
    vi.spyOn(api, 'apiRequest').mockResolvedValue(floatMeta);
    render(<RasterAssetViewer target={target} />);

    const tileUrl = await screen.findByTestId('raster-url').then((node) => node.textContent ?? '');
    const tileParams = new URLSearchParams(tileUrl.split('?')[1]);
    expect(tileParams.get('band')).toBe('2');
    expect(tileParams.get('vmin')).toBe('0.035');
    expect(tileParams.get('vmax')).toBe('0.103');
  });

  it('keeps basemap menu collapsed by default, switches basemap on pick, and allows clearing back to none', async () => {
    vi.spyOn(api, 'apiRequest').mockImplementation(async (url) => {
      const targetUrl = String(url);
      if (targetUrl.includes('/map-providers/')) return gisProviders(true);
      if (targetUrl.includes('/raster-point?')) return point;
      return metadata;
    });
    render(<RasterAssetViewer target={target} />);
    await screen.findByText('3 × 2 · 6 像元');

    const toggle = screen.getByRole('button', { name: '选择底图' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.textContent).toContain('底图：无底图');

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');

    const tianditu = await screen.findByRole('button', { name: '天地图影像' });
    fireEvent.click(tianditu);

    await waitFor(() => {
      expect(toggle.getAttribute('aria-expanded')).toBe('false');
      expect(toggle.textContent).toContain('底图：天地图影像');
    });

    fireEvent.click(toggle);
    const clearBtn = await screen.findByRole('button', { name: '关闭底图' });
    fireEvent.click(clearBtn);

    await waitFor(() => {
      expect(toggle.getAttribute('aria-expanded')).toBe('false');
      expect(toggle.textContent).toContain('底图：无底图');
    });
  });

  it('collapses render controls by default and expands them when 渲染参数 is clicked', async () => {
    vi.spyOn(api, 'apiRequest').mockImplementation(async (url) => {
      const targetUrl = String(url);
      if (targetUrl.includes('/map-providers/')) return gisProviders(true);
      return metadata;
    });
    render(<RasterAssetViewer target={target} />);
    await screen.findByText('3 × 2 · 6 像元');

    const renderToggle = screen.getByRole('button', { name: /渲染参数/ });
    expect(renderToggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByLabelText(/渲染方式/)).toBeNull();
    expect(screen.queryByLabelText(/显示最小值/)).toBeNull();

    fireEvent.click(renderToggle);
    expect(renderToggle.getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByLabelText(/渲染方式/)).not.toBeNull();
    expect(screen.getByLabelText(/显示最小值/)).not.toBeNull();
    expect(screen.getByLabelText(/显示最大值/)).not.toBeNull();
  });

  it('keeps rasterLayers active when switching to AMap basemap and shows GCJ-02 alignment note', async () => {
    vi.spyOn(api, 'apiRequest').mockImplementation(async (url) => {
      const targetUrl = String(url);
      if (targetUrl.includes('/map-providers/')) return gisProviders(true);
      return metadata;
    });
    render(<RasterAssetViewer target={target} />);
    await screen.findByText('3 × 2 · 6 像元');

    fireEvent.click(screen.getByRole('button', { name: '选择底图' }));
    const amap = await screen.findByRole('button', { name: /高德矢量/ });
    fireEvent.click(amap);

    expect(await screen.findByText(/影像已自动对齐显示/)).not.toBeNull();
    const tileUrl = screen.getByTestId('raster-url').textContent ?? '';
    expect(tileUrl).toContain('/raster-tiles/');
  });
});
