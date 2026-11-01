import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import * as api from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { RasterInfoPanel } from './RasterInfoPanel';

const source = { kind: 'artifact' as const, assetId: 'asset-123', sha256: 'a'.repeat(64) };
const metadata = {
  filename: 'sample.tif',
  asset_id: source.assetId, sha256: source.sha256, width: 640, height: 480, pixel_count: 307200,
  driver: 'GTiff', crs: 'EPSG:4326', bounds: [10, 20, 30, 40], bounds_wgs84: [10, 20, 30, 40], transform: [0.1, 0, 10, 0, -0.1, 40],
  bands: [{ index: 1, dtype: 'uint16', color_interpretation: 'Gray', unit: 'm', scale: 1, offset: 0, nodata: -1, nodata_is_nan: false }],
};

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.restoreAllMocks(); });

function renderPanel() { return render(<RasterInfoPanel source={source} />); }

describe('RasterInfoPanel', () => {
  it('renders verified real raster metadata from the API response', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(metadata);
    renderPanel();
    expect(await screen.findByText('640 × 480 · 307,200 像元')).not.toBeNull();
    expect(screen.getByText('GTiff')).not.toBeNull();
    expect(screen.getByText('EPSG:4326')).not.toBeNull();
    expect(screen.getByText('0.1, 0, 10, 0, -0.1, 40')).not.toBeNull();
    expect(screen.getByText(source.sha256, { exact: false })).not.toBeNull();
    expect(request).toHaveBeenCalledTimes(1);
    expect(request.mock.calls[0][0]).toBe(`/api/artifacts/${source.assetId}/raster-info?sha256=${source.sha256}`);
  });

  it.each([
    ['missing restricted dependency', new Error('受限栅格读取依赖尚未就绪')],
    ['HTTP failure', new Error('HTTP 503 Service Unavailable')],
  ])('reports %s without displaying metadata', async (_case, error) => {
    vi.spyOn(api, 'apiRequest').mockRejectedValue(error);
    renderPanel();
    expect(await screen.findByText(error.message)).not.toBeNull();
    expect(screen.queryByText('640 × 480 · 307,200 像元')).toBeNull();
  });

  it.each([
    ['asset ID', { ...metadata, asset_id: 'another-asset' }],
    ['SHA-256', { ...metadata, sha256: 'b'.repeat(64) }],
  ])('rejects a response with mismatched %s', async (_case, response) => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(response);
    renderPanel();
    expect(await screen.findByText('栅格元数据身份或版本不匹配，已拒绝显示。')).not.toBeNull();
    expect(screen.queryByText('640 × 480 · 307,200 像元')).toBeNull();
  });
});
