import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MapTab } from './MapTab';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMapStore } from '@/store/useMapStore';
import { useUploadStore } from '@/store/useUploadStore';

vi.mock('@/lib/useOwnedQuery', () => ({ useOwnedQuery: () => ({
  data: undefined, error: null, loading: false, refresh: vi.fn(), accept: vi.fn(),
}) }));
let latestMapViewerProps: any = null;
vi.mock('@/components/viewers/MapViewer', () => ({
  MapViewer: (props: any) => {
    latestMapViewerProps = props;
    return <div aria-label="本地地图测试画布" />;
  },
}));
const enqueue = useUploadStore.getState().enqueue;
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useMapStore.getState().ensure('s');
});
afterEach(() => { useUploadStore.setState({ enqueue }); useChatStore.getState().bindUser(null); });

const writes = (part: string) => vi.mocked(fetch).mock.calls.filter(([url, options]) =>
  String(url).includes(part) && options?.method && options.method !== 'GET');

describe('production map consent and explicit input', () => {
  it('does not authorize or activate a basemap when opening the map', async () => {
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    expect(writes('/api/map-providers/')).toHaveLength(0);
    expect(useMapStore.getState().sessions.s.basemap).toBeNull();
  });
  it('does not quote all imported features when none were selected', async () => {
    useMapStore.getState().addLayer('s', { id: 'layer', label: '原件', visible: true, sourceRefs: [],
      data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {},
        geometry: { type: 'Point', coordinates: [120, 30] } }] } });
    useMapStore.getState().setSelection('s', 'features');
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    fireEvent.click(screen.getByRole('button', { name: '从地图发送到对话' }));
    expect(useMapStore.getState().sessions.s.selected).toEqual([]);
    expect(writes('/api/map-packets/')).toHaveLength(0);
  });
  it('uploads boundary originals instead of directly parsing them into map layers', async () => {
    const add = vi.fn(); useUploadStore.setState({ enqueue: add });
    const view = render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    const content = '{"type":"Point","coordinates":[120,30]}';
    const file = new File([content], 'boundary.geojson', { type: 'application/geo+json' });
    Object.defineProperty(file, 'text', { value: async () => content });
    fireEvent.change(view.container.querySelector('input[type="file"]')!, { target: { files: [file] } });
    await waitFor(() => expect(add).toHaveBeenCalledWith([file], 's', 'data', 'map'));
    expect(useMapStore.getState().sessions.s.layers).toEqual([]);
    expect(writes('/api/map-packets/')).toHaveLength(0);
  });
  it('handles feature selection and multi-selection via onSelectFeature', async () => {
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    expect(latestMapViewerProps?.onSelectFeature).toBeDefined();

    // Select feature 1
    act(() => latestMapViewerProps.onSelectFeature('feat-1', false));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['feat-1']);

    // Ctrl + Select feature 2 (adds to selection)
    act(() => latestMapViewerProps.onSelectFeature('feat-2', true));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['feat-1', 'feat-2']);

    // Passive view update does NOT wipe out multi-selection
    act(() => latestMapViewerProps.onStateChange({ center: [30, 120], zoom: 12, selectedKey: 'feat-2' }));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['feat-1', 'feat-2']);

    // Ctrl + Select feature 1 (toggles off feat-1)
    act(() => latestMapViewerProps.onSelectFeature('feat-1', true));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['feat-2']);

    // Select feature 3 without Ctrl (resets selection to just feat-3)
    act(() => latestMapViewerProps.onSelectFeature('feat-3', false));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['feat-3']);
  });

  it('opens GEE layers panel, passes raster layers to MapViewer, and supports layer manipulation', async () => {
    useMapStore.getState().addRasterLayer('s', {
      id: 'raster-ndvi',
      label: 'NDVI.tif',
      source: 'data',
      assetId: 'asset-1',
      sha256: 'abc123',
      url: '/tiles/{z}/{x}/{y}.png',
      bounds: [118, 32, 119, 33],
      opacity: 0.8,
      visible: true,
      zIndex: 300,
    });
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    // 1. Verify MapViewer received active raster layers
    expect(latestMapViewerProps.rasterLayers).toHaveLength(1);
    expect(latestMapViewerProps.rasterLayers[0].id).toBe('raster-ndvi');
    expect(latestMapViewerProps.rasterLayers[0].opacity).toBe(0.8);
    expect(latestMapViewerProps.drawingVisible).toBe(true);

    // 2. Open GEE Layers Panel via Toolbar button
    const layerBtn = screen.getByRole('button', { name: '图层管理' });
    fireEvent.click(layerBtn);

    // Panel should be visible
    const panel = await screen.findByLabelText('GEE图层管理器');
    expect(panel).toBeDefined();
    expect(screen.getByText('NDVI.tif')).toBeDefined();
    expect(screen.getByText(/自己画的矢量/)).toBeDefined();
    expect(screen.getByText(/上传的栅格/)).toBeDefined();

    // 3. Toggle raster visibility from panel
    const eyeBtn = screen.getByRole('button', { name: '隐藏栅格 NDVI.tif' });
    fireEvent.click(eyeBtn);
    expect(useMapStore.getState().sessions.s.rasterLayers[0].visible).toBe(false);

    // 4. Close GEE Layers Panel
    const closeBtn = screen.getByRole('button', { name: '关闭图层管理' });
    fireEvent.click(closeBtn);
    expect(screen.queryByLabelText('GEE图层管理器')).toBeNull();
  });
});
