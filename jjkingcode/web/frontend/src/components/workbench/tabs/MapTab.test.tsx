import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
afterEach(() => { cleanup(); useUploadStore.setState({ enqueue }); useChatStore.getState().bindUser(null); });

const writes = (part: string) => vi.mocked(fetch).mock.calls.filter(([url, options]) =>
  String(url).includes(part) && options?.method && options.method !== 'GET');

describe('production map consent and explicit input', () => {
  it('does not authorize or activate a basemap when opening the map', async () => {
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    expect(writes('/api/map-providers/')).toHaveLength(0);
    expect(useMapStore.getState().sessions.s.basemap).toBeNull();
  });

  it('keeps the selection action bar hidden when nothing is selected and never quotes unselected layers', async () => {
    useMapStore.getState().addLayer('s', { id: 'layer', label: '原件', visible: true, sourceRefs: [],
      data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {},
        geometry: { type: 'Point', coordinates: [120, 30] } }] } });
    useMapStore.getState().setSelection('s', 'features');
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    expect(screen.queryByRole('region', { name: '地图选区操作条' })).toBeNull();
    expect(screen.queryByRole('button', { name: '从地图发送到对话' })).toBeNull();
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
    const fileInput = view.container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput.accept).toContain('.shp');
    expect(fileInput.accept).toContain('.shx');
    expect(fileInput.accept).toContain('.dbf');
    expect(fileInput.accept).toContain('.prj');
    expect(fileInput.accept).toContain('.kml');
    fireEvent.change(fileInput, { target: { files: [file] } });
    await waitFor(() => expect(add).toHaveBeenCalledWith([file], 's', 'data', 'map'));
    expect(useMapStore.getState().sessions.s.layers).toEqual([]);
    expect(writes('/api/map-packets/')).toHaveLength(0);
  });

  it('handles feature selection, multi-selection, and displays contextual selection action bar', async () => {
    useMapStore.getState().addLayer('s', {
      id: 'draw_1',
      label: '北坡田',
      visible: true,
      sourceRefs: [],
      data: {
        type: 'FeatureCollection',
        features: [{
          type: 'Feature',
          properties: { name: '北坡田' },
          geometry: { type: 'Polygon', coordinates: [[[118.0, 32.0], [118.001, 32.0], [118.001, 32.001], [118.0, 32.001], [118.0, 32.0]]] },
        }],
      },
    });
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    expect(latestMapViewerProps?.onSelectFeature).toBeDefined();

    // Select feature 1
    act(() => latestMapViewerProps.onSelectFeature('draw_1:0', false));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['draw_1:0']);
    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    expect(within(bar).getByText('北坡田')).toBeTruthy();
    expect(within(bar).getByRole('button', { name: '从地图发送到对话' })).toBeTruthy();
    expect(within(bar).getByRole('button', { name: '关联地块' })).toBeTruthy();

    // Ctrl + Select feature 2 (adds to selection)
    act(() => latestMapViewerProps.onSelectFeature('feat-2', true));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['draw_1:0', 'feat-2']);

    // Passive view update does NOT wipe out multi-selection
    act(() => latestMapViewerProps.onStateChange({ center: [30, 120], zoom: 12, selectedKey: 'feat-2' }));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['draw_1:0', 'feat-2']);

    // Ctrl + Select feature 1 (toggles off draw_1:0)
    act(() => latestMapViewerProps.onSelectFeature('draw_1:0', true));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['feat-2']);

    // Select feature 3 without Ctrl (resets selection to just feat-3)
    act(() => latestMapViewerProps.onSelectFeature('feat-3', false));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['feat-3']);
  });

  it('opens layers panel with clean empty state and supports raster layer manipulation', async () => {
    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    // Empty state shows a single unified prompt instead of 4 empty boxes
    fireEvent.click(screen.getByRole('button', { name: '图层管理' }));
    const emptyPanel = await screen.findByLabelText('图层管理面板');
    expect(within(emptyPanel).getByText('当前还没有地图图层')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '关闭图层管理' }));

    // Add raster layer and verify MapViewer & panel controls
    act(() => {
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
    });

    expect(latestMapViewerProps.rasterLayers).toHaveLength(1);
    expect(latestMapViewerProps.rasterLayers[0].id).toBe('raster-ndvi');
    expect(latestMapViewerProps.rasterLayers[0].opacity).toBe(0.8);
    expect(latestMapViewerProps.drawingVisible).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: '图层管理' }));
    const panel = await screen.findByLabelText('图层管理面板');
    expect(within(panel).getByText('NDVI.tif')).toBeTruthy();
    expect(within(panel).getByText(/遥感影像/)).toBeTruthy();

    // Toggle raster visibility from panel
    const eyeBtn = screen.getByRole('button', { name: '隐藏栅格 NDVI.tif' });
    fireEvent.click(eyeBtn);
    expect(useMapStore.getState().sessions.s.rasterLayers[0].visible).toBe(false);

    // Close Layers Panel
    fireEvent.click(screen.getByRole('button', { name: '关闭图层管理' }));
    expect(screen.queryByLabelText('图层管理面板')).toBeNull();
  });

  it('supports linking a drawn layer as a new agri plot and auto-saving pending plot boundary on draw finish', async () => {
    const poly = {
      type: 'Polygon' as const,
      coordinates: [[[118.0, 32.0], [118.001, 32.0], [118.001, 32.001], [118.0, 32.001], [118.0, 32.0]]],
    };
    useMapStore.getState().addLayer('s', {
      id: 'draw_test',
      label: '北坡试验田',
      visible: true,
      sourceRefs: [],
      data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: poly }] },
    });

    const mockFetch = vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/agri/context')) {
        return new Response(JSON.stringify({ plots: [], seasons: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ id: 'p1', plot_id: 'p1', name: '北坡试验田', area_mu: 15.0 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    // Open layers panel, rename drawn layer, and link as a new plot
    fireEvent.click(screen.getByRole('button', { name: '图层管理' }));
    await screen.findByText(/手绘图形 \(1\)/);
    fireEvent.click(screen.getByRole('button', { name: '重命名图层 北坡试验田' }));
    fireEvent.change(screen.getByLabelText('重命名输入框 北坡试验田'), { target: { value: '北坡高产田' } });
    fireEvent.click(screen.getByRole('button', { name: '确认重命名图层' }));
    expect(useMapStore.getState().sessions.s.layers[0].label).toBe('北坡高产田');

    fireEvent.click(screen.getByRole('button', { name: '关联农事地块 北坡高产田' }));
    await screen.findByLabelText('关联新地块名称');
    fireEvent.click(screen.getByRole('button', { name: '确认关联' }));

    await waitFor(() => {
      expect(
        mockFetch.mock.calls.some(
          ([u, opts]) => String(u).includes('/api/agri/plots') && opts?.method === 'POST',
        ),
      ).toBe(true);
    });

    // Pending plot bind banner & auto-save (1:N geometries endpoint) when finish drawing
    act(() => {
      useMapStore.getState().setPendingPlotBind('s', { plotId: 'p2', plotName: '南田' });
    });
    expect(await screen.findByText(/正在为地块/)).toBeTruthy();

    act(() => {
      latestMapViewerProps.onFinishDrawing(poly, false);
    });

    await waitFor(() => {
      expect(
        mockFetch.mock.calls.some(
          ([u, opts]) => String(u).includes('/api/agri/plots/p2/geometries') && opts?.method === 'POST',
        ),
      ).toBe(true);
    });
  });

  it('shows lightweight naming bar after hand drawing and saves layer name + appends to agri plot', async () => {
    const poly = {
      type: 'Polygon' as const,
      coordinates: [[[118.0, 32.0], [118.001, 32.0], [118.001, 32.001], [118.0, 32.001], [118.0, 32.0]]],
    };
    const mockFetch = vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/agri/context')) {
        return new Response(JSON.stringify({ plots: [{ id: 'p1', name: '核心试验区', area_mu: null, geometry_count: 1 }], seasons: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ id: 'g_new', plot_id: 'p1', name: '东1号田' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    act(() => {
      latestMapViewerProps.onFinishDrawing(poly, false);
    });

    const namingBar = await screen.findByRole('region', { name: '绘制完成命名条' });
    const nameInput = within(namingBar).getByLabelText('新绘制图形名称') as HTMLInputElement;
    fireEvent.change(nameInput, { target: { value: '东1号田' } });
    fireEvent.click(within(namingBar).getByRole('button', { name: '保存名称' }));

    expect(useMapStore.getState().sessions.s.layers[0].label).toBe('东1号田');
    expect(screen.queryByRole('region', { name: '绘制完成命名条' })).toBeNull();

    // Draw second polygon and link directly from naming bar
    act(() => {
      latestMapViewerProps.onFinishDrawing(poly, false);
    });
    const bar2 = await screen.findByRole('region', { name: '绘制完成命名条' });
    fireEvent.change(within(bar2).getByLabelText('新绘制图形名称'), { target: { value: '西2号田' } });
    fireEvent.click(within(bar2).getByRole('button', { name: '关联地块' }));
    await within(bar2).findByLabelText('命名条选择地块');
    fireEvent.click(within(bar2).getByRole('button', { name: '确认关联' }));

    await waitFor(() => {
      expect(
        mockFetch.mock.calls.some(
          ([u, opts]) => String(u).includes('/api/agri/plots/p1/geometries') && opts?.method === 'POST',
        ),
      ).toBe(true);
    });
  });

  it('shows unified bottom drawing bar with confirm/undo/mode switch, preserves viewport, and supports zoom controls', async () => {
    const mockAction = {
      fit: vi.fn(),
      finish: vi.fn(),
      clear: vi.fn(),
      setMode: vi.fn(),
      popVertex: vi.fn(),
      zoomIn: vi.fn(),
      zoomOut: vi.fn(),
    };
    useMapStore.getState().updateView('s', { center: [32.12, 118.45], zoom: 15, geometry: null, points: [] });

    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');
    latestMapViewerProps.actionRef.current = mockAction;

    // Navigation zoom controls work
    fireEvent.click(screen.getByRole('button', { name: '放大地图' }));
    fireEvent.click(screen.getByRole('button', { name: '缩小地图' }));
    expect(mockAction.zoomIn).toHaveBeenCalledTimes(1);
    expect(mockAction.zoomOut).toHaveBeenCalledTimes(1);

    // Enter drawing mode from compact top-right dock and switch to rectangle
    fireEvent.click(screen.getByRole('button', { name: '绘制图形' }));
    const editPanel = screen.getByRole('region', { name: '绘制编辑面板' });
    expect(editPanel).toBeTruthy();
    fireEvent.click(within(editPanel).getByRole('button', { name: '矩形' }));

    // Existing viewport center & zoom are preserved when switching mode
    expect(useMapStore.getState().sessions.s.view.center).toEqual([32.12, 118.45]);
    expect(useMapStore.getState().sessions.s.view.zoom).toBe(15);

    const confirmPanelBtn = within(editPanel).getByRole('button', { name: '确认完成' }) as HTMLButtonElement;
    const undoPanelBtn = within(editPanel).getByRole('button', { name: '撤回一点' }) as HTMLButtonElement;
    expect(confirmPanelBtn.disabled).toBe(true);
    expect(undoPanelBtn.disabled).toBe(true);

    // Simulate placing 1st and 2nd corner points
    act(() => {
      latestMapViewerProps.onStateChange({ mode: 'rectangle', points: [[118.45, 32.12]] });
    });
    expect(undoPanelBtn.disabled).toBe(false);
    expect(confirmPanelBtn.disabled).toBe(true);

    act(() => {
      latestMapViewerProps.onStateChange({ mode: 'rectangle', points: [[118.45, 32.12], [118.46, 32.13]] });
    });
    expect(confirmPanelBtn.disabled).toBe(false);

    // Clicking 撤回一点 calls popVertex on the viewer handle
    fireEvent.click(undoPanelBtn);
    expect(mockAction.popVertex).toHaveBeenCalledTimes(1);

    // Clicking 确认完成 calls finish on the viewer handle
    fireEvent.click(confirmPanelBtn);
    expect(mockAction.finish).toHaveBeenCalledTimes(1);

    // Switching mode from the unified drawing bar works
    fireEvent.click(within(editPanel).getByRole('button', { name: '多边形' }));
    expect(useMapStore.getState().sessions.s.view.mode).toBe('polygon');
    expect(mockAction.setMode).toHaveBeenCalledWith('polygon');

    // Exiting draw resets viewer mode to pan cleanly
    fireEvent.click(within(editPanel).getByRole('button', { name: '退出绘制' }));
    expect(mockAction.setMode).toHaveBeenCalledWith('pan');
    expect(useMapStore.getState().sessions.s.view.mode).toBe('pan');
  });

  it('clears selection via onClearSelection/Escape and allows direct delete + undo of bound agri boundaries', async () => {
    const poly = {
      type: 'Polygon' as const,
      coordinates: [[[118.0, 32.0], [118.001, 32.0], [118.001, 32.001], [118.0, 32.001], [118.0, 32.0]]],
    };
    useMapStore.getState().syncAgriPlotLayers('s', {
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        id: 'g1',
        properties: {
          plot_id: 'p1',
          geometry_id: 'g1',
          name: '测试田1',
          plot_name: '南繁水稻品种试验田',
          computed_area_mu: 0.53,
        },
        geometry: poly,
      }],
    });

    const mockFetch = vi.mocked(fetch).mockImplementation(async () =>
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    // Select bound agri boundary
    act(() => latestMapViewerProps.onSelectFeature('agri_geom_g1:0', false));
    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    expect(within(bar).getByText('测试田1')).toBeTruthy();
    expect(within(bar).getByText(/南繁水稻品种试验田/)).toBeTruthy();
    expect(within(bar).getByRole('button', { name: '定位到所选要素' })).toBeTruthy();
    expect(within(bar).getByRole('button', { name: '删除所选要素' })).toBeTruthy();

    // Clicking empty map area deselects immediately
    act(() => latestMapViewerProps.onClearSelection());
    expect(useMapStore.getState().sessions.s.selected).toEqual([]);
    expect(screen.queryByRole('region', { name: '地图选区操作条' })).toBeNull();

    // Re-select and delete bound boundary directly
    act(() => latestMapViewerProps.onSelectFeature('agri_geom_g1:0', false));
    const bar2 = await screen.findByRole('region', { name: '地图选区操作条' });
    fireEvent.click(within(bar2).getByRole('button', { name: '删除所选要素' }));

    await waitFor(() => {
      expect(
        mockFetch.mock.calls.some(
          ([u, opts]) => String(u).includes('/api/agri/plots/p1/geometries/g1') && opts?.method === 'DELETE',
        ),
      ).toBe(true);
      expect(useMapStore.getState().sessions.s.layers).toHaveLength(0);
    });

    // Undo restores bound boundary via POST /api/agri/plots/p1/geometries
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true });
    await waitFor(() => {
      expect(
        mockFetch.mock.calls.some(
          ([u, opts]) => String(u).includes('/api/agri/plots/p1/geometries') && opts?.method === 'POST',
        ),
      ).toBe(true);
    });
  });

  it('supports inline rename from the bottom selection action bar for both drawn and bound layers', async () => {
    const poly = {
      type: 'Polygon' as const,
      coordinates: [[[118.0, 32.0], [118.001, 32.0], [118.001, 32.001], [118.0, 32.001], [118.0, 32.0]]],
    };
    useMapStore.getState().addLayer('s', {
      id: 'draw_r1',
      label: '地块 1',
      visible: true,
      sourceRefs: [],
      data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { name: '地块 1' }, geometry: poly }] },
    });
    useMapStore.getState().syncAgriPlotLayers('s', {
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        id: 'g1',
        properties: { plot_id: 'p1', geometry_id: 'g1', name: '原边界', plot_name: '南田', computed_area_mu: 1.2 },
        geometry: poly,
      }],
    });
    const mockFetch = vi.mocked(fetch).mockImplementation(async () =>
      new Response(JSON.stringify({ id: 'g1', name: '新边界' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    // Rename drawn layer from bottom selection bar
    act(() => latestMapViewerProps.onSelectFeature('draw_r1:0', false));
    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    fireEvent.click(within(bar).getByRole('button', { name: '重命名所选要素' }));
    const input = within(bar).getByLabelText('重命名所选要素输入框') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '试验1号田' } });
    fireEvent.click(within(bar).getByRole('button', { name: '确认重命名所选要素' }));
    expect(useMapStore.getState().sessions.s.layers.find((l) => l.id === 'draw_r1')?.label).toBe('试验1号田');

    // Rename bound agri geometry from bottom selection bar (calls PATCH endpoint)
    act(() => latestMapViewerProps.onSelectFeature('agri_geom_g1:0', false));
    const bar2 = await screen.findByRole('region', { name: '地图选区操作条' });
    fireEvent.click(within(bar2).getByRole('button', { name: '重命名所选要素' }));
    const input2 = within(bar2).getByLabelText('重命名所选要素输入框') as HTMLInputElement;
    fireEvent.change(input2, { target: { value: '新边界' } });
    fireEvent.keyDown(input2, { key: 'Enter' });

    await waitFor(() => {
      expect(
        mockFetch.mock.calls.some(
          ([u, opts]) => String(u).includes('/api/agri/plots/p1/geometries/g1') && opts?.method === 'PATCH',
        ),
      ).toBe(true);
    });
  });

  it('displays summed layer area across all features, hides static advanced-import footer, and names selected shp feature from plot attribute', async () => {
    const poly1 = {
      type: 'Polygon' as const,
      coordinates: [[[120.14, 32.25], [120.1404, 32.25], [120.1404, 32.2504], [120.14, 32.2504], [120.14, 32.25]]],
    };
    const poly2 = {
      type: 'Polygon' as const,
      coordinates: [[[120.141, 32.25], [120.1414, 32.25], [120.1414, 32.2504], [120.141, 32.2504], [120.141, 32.25]]],
    };
    useMapStore.getState().addLayer('s', {
      id: 'shp_layer',
      label: 'taixing_boundary.shp',
      visible: true,
      sourceRefs: [],
      data: {
        type: 'FeatureCollection',
        features: [
          { type: 'Feature', properties: { plot: 'V1T1D1', id: 1 }, geometry: poly1 },
          { type: 'Feature', properties: { plot: 'V1T1D2', id: 2 }, geometry: poly2 },
        ],
      },
    });

    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    fireEvent.click(screen.getByRole('button', { name: '图层管理' }));
    expect(screen.getByText(/共约 .* 亩 · 2 要素/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '高级矢量导入' })).toBeNull();

    act(() => latestMapViewerProps.onSelectFeature('shp_layer:1', false));
    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    expect(within(bar).getByText('V1T1D2')).toBeTruthy();

    fireEvent.click(within(bar).getByRole('button', { name: '重命名所选要素' }));
    const input = within(bar).getByLabelText('重命名所选要素输入框') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '试验小区2' } });
    fireEvent.click(within(bar).getByRole('button', { name: '确认重命名所选要素' }));

    const updatedLayer = useMapStore.getState().sessions.s.layers.find((l) => l.id === 'shp_layer')!;
    expect(updatedLayer.label).toBe('taixing_boundary.shp');
    expect(updatedLayer.data.features[1].properties?.name).toBe('试验小区2');
    expect(updatedLayer.data.features[0].properties?.name).toBeUndefined();
  });

  it('prevents multi-delete index shifting, resets inline rename across same-layer features, and links the exact selected feature', async () => {
    const makePoly = (offsetLng: number) => ({
      type: 'Polygon' as const,
      coordinates: [[[120.14 + offsetLng, 32.25], [120.1404 + offsetLng, 32.25], [120.1404 + offsetLng, 32.2504], [120.14 + offsetLng, 32.2504], [120.14 + offsetLng, 32.25]]],
    });
    const polys = [0, 0.001, 0.002, 0.003].map((d) => makePoly(d));
    useMapStore.getState().addLayer('s', {
      id: 'shp_multi',
      label: 'taixing_boundary.shp',
      visible: true,
      sourceRefs: [],
      data: {
        type: 'FeatureCollection',
        features: polys.map((geometry, idx) => ({
          type: 'Feature' as const,
          properties: { plot: `V1T1D${idx + 1}`, id: idx + 1 },
          geometry,
        })),
      },
    });

    const mockFetch = vi.mocked(fetch).mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/agri/context')) {
        return new Response(JSON.stringify({ plots: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      if (url.includes('/api/agri/plots/geometries')) {
        return new Response(JSON.stringify({ type: 'FeatureCollection', features: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      if (url.includes('/api/agri/plots')) {
        return new Response(JSON.stringify({ id: 'plot-new', name: 'V1T1D2' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
    });

    render(<MapTab />);
    await screen.findByLabelText('本地地图测试画布');

    // 1. Opening bar rename on feature 0 then selecting feature 1 cancels rename instead of overwriting feature 1
    act(() => latestMapViewerProps.onSelectFeature('shp_multi:0', false));
    const bar = await screen.findByRole('region', { name: '地图选区操作条' });
    fireEvent.click(within(bar).getByRole('button', { name: '重命名所选要素' }));
    expect(within(bar).getByLabelText('重命名所选要素输入框')).toBeTruthy();

    act(() => latestMapViewerProps.onSelectFeature('shp_multi:1', false));
    expect(within(bar).queryByLabelText('重命名所选要素输入框')).toBeNull();
    expect(within(bar).getByText('V1T1D2')).toBeTruthy();

    // 2. Clicking 关联地块 while feature 1 (V1T1D2) is selected binds polys[1], NOT polys[0]
    fireEvent.click(within(bar).getByRole('button', { name: '关联地块' }));
    await waitFor(() => expect((screen.getByLabelText('地块边界名称') as HTMLInputElement).value).toBe('V1T1D2'));
    fireEvent.click(screen.getByRole('button', { name: '确认关联' }));
    await waitFor(() => {
      const postCall = mockFetch.mock.calls.find(
        ([u, opts]) => String(u).endsWith('/api/agri/plots') && opts?.method === 'POST',
      );
      expect(postCall).toBeTruthy();
      const body = JSON.parse(String(postCall![1]?.body));
      expect(body.geometry).toEqual(polys[1]);
    });

    // 3. Multi-deleting shp_multi:0 and shp_multi:2 removes indices 0 and 2 cleanly (leaving V1T1D2 and V1T1D4)
    act(() => {
      latestMapViewerProps.onSelectFeature('shp_multi:0', false);
      latestMapViewerProps.onSelectFeature('shp_multi:2', true);
    });
    const barMulti = await screen.findByRole('region', { name: '地图选区操作条' });
    fireEvent.click(within(barMulti).getByRole('button', { name: '删除所选要素' }));
    const remaining = useMapStore.getState().sessions.s.layers.find((l) => l.id === 'shp_multi')!.data.features;
    expect(remaining.map((f) => f.properties?.plot)).toEqual(['V1T1D2', 'V1T1D4']);
  });

  it('uses simplified 搜索地点 placeholder, shows floating dismissible viewer error, and closes basemap menu on outside click', async () => {
    render(<MapTab />);
    const canvas = await screen.findByLabelText('本地地图测试画布');

    const searchInput = screen.getByLabelText('搜索地点') as HTMLInputElement;
    expect(searchInput.placeholder).toBe('搜索地点');
    const searchBtn = screen.getByRole('button', { name: '搜索' });
    expect(searchBtn.textContent?.trim()).toBe('');

    act(() => {
      latestMapViewerProps.onError('地图服务连接失败，未自动换源或重试');
    });
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('地图服务连接失败，未自动换源或重试');

    fireEvent.click(within(alert).getByRole('button', { name: '关闭提示' }));
    expect(screen.queryByRole('alert')).toBeNull();

    const basemapBtn = screen.getByRole('button', { name: '底图切换' });
    fireEvent.click(basemapBtn);
    const basemapMenu = screen.getByLabelText('底图切换菜单');
    expect(basemapMenu.parentElement?.hidden).toBe(false);

    fireEvent.mouseDown(canvas);
    expect(basemapMenu.parentElement?.hidden).toBe(true);
  });
});
