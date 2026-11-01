import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import * as api from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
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
});
