import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { FeatureCollection } from 'geojson';
import type { GisProviderInfo } from '@/generated/protocol';
import * as api from '@/lib/api';
import { loadAmap } from '@/lib/amapSdk';
import { wgsToGcj } from '@/lib/mapCoordinates';
import { createAmapFixture } from '@/test/amapFixture';
import { gisProviders } from '@/test/gisFixtures';
import { MapViewer } from './MapViewer';
import { MapTab } from '@/components/workbench/tabs/MapTab';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMapStore } from '@/store/useMapStore';

vi.mock('@/lib/useOwnedQuery', () => ({ useOwnedQuery: () => ({
  data: undefined, error: null, loading: false, refresh: vi.fn(), accept: vi.fn(),
}) }));

vi.mock('@/lib/amapSdk', async (original) => ({ ...await original<typeof import('@/lib/amapSdk')>(), loadAmap: vi.fn() }));
const revision = 'a'.repeat(32), label = '<img src=x onerror=alert(1)> literal';
const data: FeatureCollection = { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { name: label }, geometry: { type: 'Point', coordinates: [116.404, 39.915] } }] };
const provider: GisProviderInfo = { ...gisProviders().providers[2], enabled: true, key_configured: true, security_key_configured: true,
  public_web_key_allowed: true, network_consent: true, license_confirmed: true, status: 'ready_unverified', revision, expires_at: Date.now() / 1000 + 3600 };
const launch = { session_id: 's', provider: 'amap-vector', revision, public_key: 'SYNTHETIC_PUBLIC_KEY', service_host: `/api/map-amap/s/amap-vector/${revision}/_AMapService`, expires_at: Date.now() / 1000 + 3600 };
beforeEach(() => { vi.mocked(loadAmap).mockReset(); });
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

async function mounted(options: Partial<Parameters<typeof MapViewer>[0]> = {}) {
  const choice = options.basemap?.provider ?? 'amap-vector';
  const fixture = createAmapFixture(), request = vi.spyOn(api, 'apiRequest').mockResolvedValue({ ...launch, provider: choice, service_host: `/api/map-amap/s/${choice}/${revision}/_AMapService` });
  vi.mocked(loadAmap).mockResolvedValue(fixture.sdk);
  const change = vi.fn(), applied = vi.fn();
  const view = render(<MapViewer geoJson={data} sessionId="s" basemap={provider} onStateChange={change} onViewRequestApplied={applied}
    initialState={{ center: [39.915, 116.404], zoom: 14 }} featureKey={() => 'source-feature-1'} {...options} />);
  await waitFor(() => expect(fixture.maps).toHaveLength(1));
  await waitFor(() => expect(fixture.overlays.length).toBeGreaterThan(0));
  if (options.viewRequest) {
    await waitFor(() => expect(applied).toHaveBeenCalledWith(options.viewRequest!.revision));
  }
  return { ...view, fixture, change, applied, request };
}

describe('AMap adapter keeps WGS84 state and the existing map interface', () => {
  it('finishes a drawing through the real MapTab without echoing stale drawing mode', async () => {
    useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
    useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
    useMapStore.getState().ensure('s');
    useMapStore.getState().setBasemap('s', provider);
    const fixture = createAmapFixture();
    vi.spyOn(api, 'apiRequest').mockResolvedValue(launch);
    vi.mocked(loadAmap).mockResolvedValue(fixture.sdk);
    const view = render(<MapTab />);
    try {
      await waitFor(() => expect(fixture.maps).toHaveLength(1));
      fireEvent.click(screen.getByRole('button', { name: '绘制图形' }));
      fireEvent.click(screen.getByRole('button', { name: '标记点' }));
      const point = wgsToGcj([116.404, 39.915]);
      act(() => fixture.maps[0].emit('click', {
        lnglat: { getLng: () => point[0], getLat: () => point[1] }, originEvent: new Event('click'),
      }));
      await waitFor(() => {
        const draft = useMapStore.getState().sessions.s;
        expect(draft.view.mode).toBe('pan');
        expect(draft.view.points).toEqual([]);
        expect(draft.view.geometry).toBeNull();
        expect(draft.layers).toHaveLength(1);
        expect(draft.layers[0].coordinateApproximate).toBe(true);
        expect(draft.layers[0].data.features[0].geometry).toEqual({
          type: 'Point', coordinates: [expect.closeTo(116.404, 7), expect.closeTo(39.915, 7)],
        });
        expect(draft.selected).toHaveLength(1);
      });
      expect((screen.getByRole('button', { name: '从地图发送到对话' }) as HTMLButtonElement).disabled).toBe(false);
    } finally { view.unmount(); useChatStore.getState().bindUser(null); }
  }, 15000);

  it('exits drawing mode cleanly in MapTab without triggering an infinite update loop', async () => {
    useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
    useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
    useMapStore.getState().ensure('s');
    useMapStore.getState().setBasemap('s', provider);
    const fixture = createAmapFixture();
    vi.spyOn(api, 'apiRequest').mockResolvedValue(launch);
    vi.mocked(loadAmap).mockResolvedValue(fixture.sdk);
    const view = render(<MapTab />);
    try {
      await waitFor(() => expect(fixture.maps).toHaveLength(1));
      fireEvent.click(screen.getByRole('button', { name: '绘制图形' }));
      expect(screen.getByRole('region', { name: '绘制编辑面板' })).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: '退出绘制' }));
      await waitFor(() => {
        expect(screen.queryByRole('region', { name: '绘制编辑面板' })).toBeNull();
        expect(useMapStore.getState().sessions.s.view.mode).toBe('pan');
      });
    } finally { view.unmount(); useChatStore.getState().bindUser(null); }
  }, 15000);

  it('configures AMap map zoom ceiling to level 26 to support max digital overzoom', async () => {
    const view = await mounted({ initialState: { center: [32.25, 120.14], zoom: 24 } });
    expect(view.fixture.maps[0].options.zooms).toEqual([2, 26]);
    expect(view.fixture.maps[0].options.zoom).toBe(24);
  });

  it('invokes onClearSelection when clicking empty map canvas in pan mode', async () => {
    const onSelect = vi.fn();
    const onClear = vi.fn();
    const view = await mounted({ onSelectFeature: onSelect, onClearSelection: onClear });
    const nativeFeatureClick = new Event('click');
    act(() => view.fixture.overlays[0].emit('click', { originEvent: nativeFeatureClick }));
    expect(onSelect).toHaveBeenCalledWith('source-feature-1', false);
    expect(onClear).not.toHaveBeenCalled();

    // Same native event bubbling must not clear selection
    act(() => view.fixture.maps[0].emit('click', { originEvent: nativeFeatureClick }));
    expect(onClear).not.toHaveBeenCalled();

    // Distinct empty map click clears selection
    act(() => view.fixture.maps[0].emit('click', { originEvent: new Event('click') }));
    expect(onClear).toHaveBeenCalledTimes(1);
    view.unmount();
  });

  it('projects only display coordinates, acknowledges focus, and releases the map on unmount', async () => {
    const view = await mounted({ viewRequest: { revision: 17, center: [39.915, 116.404], zoom: 14 } });
    const map = view.fixture.maps[0], point = wgsToGcj([116.404, 39.915]);
    expect(map.center[0]).toBeCloseTo(point[0], 8); expect(map.center[1]).toBeCloseTo(point[1], 8);
    expect(view.applied).toHaveBeenCalledWith(17);
    expect(view.fixture.overlays.some((value) => JSON.stringify(value.options.center) === JSON.stringify(point))).toBe(true);
    expect(data.features[0].geometry).toEqual({ type: 'Point', coordinates: [116.404, 39.915] });
    expect(view.request.mock.calls[0][0]).toBe(`/api/map-amap/s/amap-vector/${revision}/launch`);
    expect(view.change).toHaveBeenCalledWith(expect.objectContaining({ center: [expect.closeTo(39.915, 7), expect.closeTo(116.404, 7)] }));
    view.unmount(); expect(map.destroyed).toBe(true);
  });
  it('keeps feature properties literal and selection identity stable', async () => {
    const view = await mounted();
    act(() => view.fixture.overlays[0].emit('click', {}));
    expect(screen.getByLabelText('要素属性').textContent).toContain(label);
    expect(view.container.querySelector('img')).toBeNull();
    await waitFor(() => expect(view.change).toHaveBeenCalledWith(expect.objectContaining({ selectedKey: 'source-feature-1', selectedIndex: 0 })));
  });
  it('detects ctrl/cmd key and reports multi-selection on feature click', async () => {
    const onSelect = vi.fn();
    const view = await mounted({ onSelectFeature: onSelect });
    // Single click without Ctrl
    act(() => view.fixture.overlays[0].emit('click', {}));
    expect(onSelect).toHaveBeenCalledWith('source-feature-1', false);

    // Click with originEvent.ctrlKey
    act(() => view.fixture.overlays[0].emit('click', {
      originEvent: { ctrlKey: true } as unknown as MouseEvent,
    }));
    expect(onSelect).toHaveBeenCalledWith('source-feature-1', true);

    // Click with window Ctrl keydown active even when originEvent lacks ctrlKey
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Control', ctrlKey: true }));
    });
    act(() => view.fixture.overlays[0].emit('click', {}));
    expect(onSelect).toHaveBeenCalledWith('source-feature-1', true);

    // Release Ctrl key
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keyup', { key: 'Control', ctrlKey: false }));
    });
    act(() => view.fixture.overlays[0].emit('click', {}));
    expect(onSelect).toHaveBeenCalledWith('source-feature-1', false);
    view.unmount();
  });
  it('preserves Ctrl+click multi-selection when a child element blurs and highlights all selected overlays', async () => {
    const multiData: FeatureCollection = {
      type: 'FeatureCollection',
      features: [
        { type: 'Feature', properties: { name: 'F1' }, geometry: { type: 'Point', coordinates: [116.404, 39.915] } },
        { type: 'Feature', properties: { name: 'F2' }, geometry: { type: 'Point', coordinates: [116.408, 39.918] } },
      ],
    };
    const onSelect = vi.fn();
    const childInput = document.createElement('input');
    document.body.appendChild(childInput);
    const view = await mounted({
      geoJson: multiData,
      featureKey: (_feat, index) => `feat-${index}`,
      selectedKeys: ['feat-0', 'feat-1'],
      onSelectFeature: onSelect,
    });
    try {
      act(() => {
        window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Control', ctrlKey: true }));
        // Child element blur must NOT reset ctrlPressed (only window blur should)
        childInput.dispatchEvent(new FocusEvent('blur', { bubbles: false }));
      });
      act(() => view.fixture.overlays[0].emit('click', {}));
      expect(onSelect).toHaveBeenCalledWith('feat-0', true);

      // Both overlays are highlighted simultaneously
      const activeOverlays = view.fixture.overlays.filter(
        (overlay) => overlay.options.strokeColor === '#ea6734' && overlay.options.fillColor === '#ea6734'
      );
      expect(activeOverlays.length).toBeGreaterThanOrEqual(2);
    } finally {
      childInput.remove();
      window.dispatchEvent(new KeyboardEvent('keyup', { key: 'Control', ctrlKey: false }));
      view.unmount();
    }
  });
  it('renders live rectangle polygon preview on mousemove, 2-point rectangle draft polygon, and keeps mode on single-point popVertex', async () => {
    const actionRef = { current: null as any };
    const p1: [number, number] = [116.404, 39.915];
    const p2: [number, number] = [116.408, 39.919];
    const view = await mounted({
      initialState: { center: [39.916, 116.406], zoom: 14, mode: 'rectangle', points: [p1] },
      actionRef,
    });
    const map = view.fixture.maps[0];
    const cursorGcj = wgsToGcj(p2);

    act(() => {
      map.emit('mousemove', {
        lnglat: { getLng: () => cursorGcj[0], getLat: () => cursorGcj[1] },
      });
    });

    await waitFor(() => {
      const liveRects = map.added.filter(
        (o) =>
          (o as any).options?.strokeStyle === 'dashed' &&
          (o as any).options?.visible === true &&
          Array.isArray((o as any).options?.path) &&
          (o as any).options?.path.length === 5
      );
      expect(liveRects.length).toBeGreaterThan(0);
    });

    // Place second corner -> should render 4-corner (5 coord) draft Polygon instead of diagonal LineString
    act(() => {
      map.emit('click', {
        lnglat: { getLng: () => cursorGcj[0], getLat: () => cursorGcj[1] },
        originEvent: new Event('click'),
      });
    });

    await waitFor(() => {
      const draftRectPolys = map.added.filter(
        (o) =>
          (o as any).options?.strokeStyle === 'dashed' &&
          Array.isArray((o as any).options?.path?.[0]) &&
          (o as any).options?.path[0].length === 5 &&
          (o as any).options?.fillColor === '#38bdf8'
      );
      expect(draftRectPolys.length).toBeGreaterThan(0);
    });

    // Popping down to 0 vertices must remain in rectangle drawing mode
    act(() => { actionRef.current.popVertex(); });
    act(() => { actionRef.current.popVertex(); });
    await waitFor(() => {
      expect(view.change).toHaveBeenLastCalledWith(expect.objectContaining({ mode: 'rectangle', points: [] }));
    });
    view.unmount();
  });
  it('deduplicates native clicks and inversely maps SDK drawing points to WGS84', async () => {
    const completed = vi.fn();
    const view = await mounted({ initialState: { center: [39.915, 116.404], zoom: 14, mode: 'point' }, onFinishDrawing: completed });
    const map = view.fixture.maps[0], point = wgsToGcj([116.404, 39.915]), native = new Event('click');
    const event = { lnglat: { getLng: () => point[0], getLat: () => point[1] }, originEvent: native };
    act(() => { map.emit('click', event); view.fixture.overlays[0].emit('click', event); });
    expect(completed).toHaveBeenCalledTimes(1);
    expect(completed).toHaveBeenCalledWith({ type: 'Point', coordinates: [expect.closeTo(116.404, 7), expect.closeTo(39.915, 7)] }, true);
    await waitFor(() => expect(view.change).toHaveBeenCalledWith(expect.objectContaining({ geometryApproximate: true, geometry: { type: 'Point', coordinates: [expect.closeTo(116.404, 7), expect.closeTo(39.915, 7)] } })));
    view.unmount(); expect(map.destroyed).toBe(true);
  });
  it('does not construct a late SDK result after leaving the viewer', async () => {
    const fixture = createAmapFixture(); let finish!: (value: typeof fixture.sdk) => void;
    vi.spyOn(api, 'apiRequest').mockResolvedValue(launch);
    vi.mocked(loadAmap).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    const view = render(<MapViewer geoJson={data} sessionId="s" basemap={provider} />);
    await waitFor(() => expect(loadAmap).toHaveBeenCalled()); view.unmount();
    await act(async () => finish(fixture.sdk)); expect(fixture.maps).toHaveLength(0);
  });
  it('destroys the instance on SDK errors and never falls back to Leaflet', async () => {
    const view = await mounted(), map = view.fixture.maps[0];
    act(() => map.emit('error', {}));
    await screen.findByText('高德地图出错，请刷新页面。');
    expect(map.destroyed).toBe(true); expect(view.fixture.maps).toHaveLength(1);
    expect(view.container.querySelector('[data-library="leaflet"]')).toBeNull();
  });
  it('uses only official SDK satellite/road constructors for the imagery provider', async () => {
    const view = await mounted({ basemap: { ...provider, provider: 'amap-imagery' } });
    expect(view.fixture.maps[0].options.layers).toHaveLength(2);
    expect(view.request.mock.calls[0][0]).toBe(`/api/map-amap/s/amap-imagery/${revision}/launch`);
  });
  it('expires and destroys the map rather than renewing authorization automatically', async () => {
    vi.useFakeTimers(); const fixture = createAmapFixture();
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(launch); vi.mocked(loadAmap).mockResolvedValue(fixture.sdk);
    await act(async () => { render(<MapViewer geoJson={data} sessionId="s" basemap={provider} />); });
    expect(fixture.maps).toHaveLength(1);
    act(() => { vi.advanceTimersByTime(3600001); });
    expect(fixture.maps[0].destroyed).toBe(true);
    expect(screen.getByText('高德地图授权已过期，请重新启用。')).not.toBeNull();
    expect(request).toHaveBeenCalledTimes(1);
  });
  it('renders dynamic live guide and polygon fill preview on mousemove during drawing', async () => {
    const pt1 = wgsToGcj([116.404, 39.915]);
    const pt2 = wgsToGcj([116.406, 39.915]);
    const view = await mounted({
      initialState: {
        center: [39.915, 116.405],
        zoom: 14,
        mode: 'polygon',
        points: [[116.404, 39.915], [116.406, 39.915]],
      },
    });
    const map = view.fixture.maps[0];
    const mousePt = wgsToGcj([116.405, 39.920]);

    act(() => {
      map.emit('mousemove', {
        lnglat: { getLng: () => mousePt[0], getLat: () => mousePt[1] },
      });
    });

    // Let requestAnimationFrame execute
    await waitFor(() => {
      // Should add dynamic rubber-band polyline and translucent polygon preview
      const addedPolylines = map.added.filter((o) => (o as any).options?.strokeStyle === 'dashed' && Array.isArray((o as any).options?.path) && (o as any).options?.path.length === 2);
      expect(addedPolylines.length).toBeGreaterThan(0);
      const addedPolygons = map.added.filter((o) => (o as any).options?.strokeStyle === 'dashed' && Array.isArray((o as any).options?.path) && (o as any).options?.path.length === 3);
      expect(addedPolygons.length).toBeGreaterThan(0);
      expect((addedPolygons[0] as any).options?.fillOpacity).toBe(0.22);
    });
    view.unmount();
  });

  it('snaps to start vertex when cursor is close and directly finishes polygon on click', async () => {
    const completed = vi.fn();
    const p1: [number, number] = [116.404, 39.915];
    const p2: [number, number] = [116.406, 39.915];
    const p3: [number, number] = [116.406, 39.917];
    const view = await mounted({
      initialState: {
        center: [39.915, 116.405],
        zoom: 14,
        mode: 'polygon',
        points: [p1, p2, p3],
      },
      onFinishDrawing: completed,
    });
    const map = view.fixture.maps[0];
    const startGcj = wgsToGcj(p1);

    // Hover very close to start vertex
    act(() => {
      map.emit('mousemove', {
        lnglat: { getLng: () => startGcj[0], getLat: () => startGcj[1] },
      });
    });

    // Check snap halo ring appeared
    await waitFor(() => {
      const halos = map.added.filter((o) => (o as any).options?.radius === 10 && (o as any).options?.strokeColor === '#0284c7');
      expect(halos.length).toBeGreaterThan(0);
    });

    // Click to finish drawing without right-click
    act(() => {
      map.emit('click', {
        lnglat: { getLng: () => startGcj[0], getLat: () => startGcj[1] },
        originEvent: new Event('click'),
      });
    });

    expect(completed).toHaveBeenCalledWith(
      expect.objectContaining({
        type: 'Polygon',
        coordinates: expect.any(Array),
      }),
      false
    );
    view.unmount();
  });

  it('applies high-contrast visual feedback when selectedKeys includes the feature', async () => {
    const view = await mounted({
      selectedKeys: ['source-feature-1'],
    });
    const overlay = view.fixture.overlays[0];
    expect(overlay.options.strokeColor).toBe('#ea6734');
    expect(overlay.options.fillColor).toBe('#ea6734');
    expect(overlay.options.strokeWeight).toBe(3);
    expect(overlay.options.fillOpacity).toBe(0.9);
    expect(overlay.options.radius).toBe(10);
    view.unmount();
  });

  it('does not fetch a launch or load SDK without public-key and secret-proxy consent', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(launch);
    render(<MapViewer geoJson={data} sessionId="s" basemap={{ ...provider, public_web_key_allowed: false }} />);
    await screen.findByText('高德地图未启用，无法加载。');
    expect(request).not.toHaveBeenCalled(); expect(loadAmap).not.toHaveBeenCalled();
  });

  it('adds raster layer to AMap and preserves it across basemap switches', async () => {
    const rasterLayers = [{ id: 'tif-1', url: '/tiles/{z}/{x}/{y}.png', opacity: 0.8, zIndex: 150 }];
    const view = await mounted({
      rasterLayers,
    });
    const map1 = view.fixture.maps[0];
    expect(map1.added.some((item) => (item as any).options?.tileUrl === '/tiles/{z}/{x}/{y}.png')).toBe(true);

    view.request.mockResolvedValue({
      ...launch,
      provider: 'amap-imagery',
      service_host: `/api/map-amap/s/amap-imagery/${revision}/_AMapService`,
    });

    view.rerender(
      <MapViewer
        geoJson={data}
        sessionId="s"
        basemap={{ ...provider, provider: 'amap-imagery' }}
        rasterLayers={rasterLayers}
      />
    );

    await waitFor(() => {
      expect(view.fixture.maps.length).toBeGreaterThanOrEqual(2);
      const map2 = view.fixture.maps[view.fixture.maps.length - 1];
      expect(map2.added.some((item) => (item as any).options?.tileUrl === '/tiles/{z}/{x}/{y}.png')).toBe(true);
    });
    view.unmount();
  });

  it('styles agri_plot boundaries distinctly (#10b981) and omits centroid label when fixture lacks Marker constructor', async () => {
    const agriFc: FeatureCollection = {
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        properties: { name: '东1号田', origin: 'agri_plot', computed_area_mu: 12.5 },
        geometry: { type: 'Polygon', coordinates: [[[116.404, 39.915], [116.405, 39.915], [116.405, 39.916], [116.404, 39.916], [116.404, 39.915]]] },
      }],
    };
    const view = await mounted({ geoJson: agriFc });
    expect(view.fixture.overlays[0].options.strokeColor).toBe('#10b981');
    view.unmount();
  });

  it('adds datum=gcj02 to /raster-tiles/ URLs and auto-fits geoJson and initialBounds instead of staying at [0, 0]', async () => {
    const rasterLayers = [{ id: 'tif-proj', url: '/api/projects/p1/raster-tiles/{z}/{x}/{y}.png?mode=rgb', opacity: 1, zIndex: 300 }];
    const view = await mounted({
      geoJson: data,
      rasterLayers,
      initialBounds: [[30.98, 120.0], [31.02, 120.04]],
    });
    const mapOpts = view.fixture.maps[0].options as { center: [number, number]; zoom: number };
    expect(mapOpts.zoom).toBeGreaterThan(2);
    expect(mapOpts.center[0]).toBeGreaterThan(100);
    expect(mapOpts.center[1]).toBeGreaterThan(20);
    expect(view.fixture.maps[0].added.some((item) =>
      String((item as any).options?.tileUrl || '').includes('datum=gcj02')
    )).toBe(true);
    view.unmount();
  });

  it('auto-fits vector overlays on init even without initialBounds when snapshot starts at default center', async () => {
    const view = await mounted({ geoJson: data, fitData: true });
    const mapOpts = view.fixture.maps[0].options as { center: [number, number]; zoom: number };
    expect(mapOpts.zoom).toBeGreaterThan(2);
    expect(view.fixture.maps[0].getCenter().getLng()).toBeGreaterThan(100);
    expect(view.fixture.maps[0].getCenter().getLat()).toBeGreaterThan(20);
    view.unmount();
  });
});
