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
      fireEvent.click(screen.getByRole('button', { name: '标记点绘制' }));
      const point = wgsToGcj([116.404, 39.915]);
      act(() => fixture.maps[0].emit('click', {
        lnglat: { getLng: () => point[0], getLat: () => point[1] }, originEvent: new Event('click'),
      }));
      fireEvent.click(within(screen.getByRole('toolbar', { name: '地图浮动工具栏' }))
        .getByRole('button', { name: '完成绘制' }));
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
  it('deduplicates native clicks and inversely maps SDK drawing points to WGS84', async () => {
    const completed = vi.fn();
    const view = await mounted({ initialState: { center: [39.915, 116.404], zoom: 14, mode: 'point' }, onFinishDrawing: completed });
    const map = view.fixture.maps[0], point = wgsToGcj([116.404, 39.915]), native = new Event('click');
    const event = { lnglat: { getLng: () => point[0], getLat: () => point[1] }, originEvent: native };
    act(() => { map.emit('click', event); view.fixture.overlays[0].emit('click', event); });
    expect(screen.getByText('当前 1 个点；至少 1 点后完成。')).not.toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '完成绘制' }));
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
    await screen.findByText('高德官方SDK报告错误，已停止当前地图；不会自动重试或换源。');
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
    expect(screen.getByText('高德会话授权已过期，已销毁地图；请明确重新授权。已交付的公开Key/脚本不能收回。')).not.toBeNull();
    expect(request).toHaveBeenCalledTimes(1);
  });
  it('does not fetch a launch or load SDK without public-key and secret-proxy consent', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(launch);
    render(<MapViewer geoJson={data} sessionId="s" basemap={{ ...provider, public_web_key_allowed: false }} />);
    await screen.findByText('尚未明确授权高德官方SDK；不会加载任何高德资源。');
    expect(request).not.toHaveBeenCalled(); expect(loadAmap).not.toHaveBeenCalled();
  });
});
