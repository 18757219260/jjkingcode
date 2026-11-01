import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { MapSearchInfo, MapSearchResult } from '@/generated/protocol';
import * as api from '@/lib/api';
import { mapSnapshot } from '@/lib/maps';
import { parseSearchResult } from '@/lib/mapSearch';
import { useChatStore } from '@/store/useChatStore';
import { EMPTY_MAP_DRAFT } from '@/store/useMapStore';
import { emptySession } from '@/store/chatReducer';
import { MapLocationControls } from './MapLocationControls';

const info: MapSearchInfo = { session_id: 's', provider: 'nominatim', service_host: 'nominatim.openstreetmap.org', enabled: true,
  attribution: '© OpenStreetMap contributors · ODbL', terms_url: 'https://operations.osmfoundation.org/policies/nominatim/' };
const result: MapSearchResult = { ...info, cached: false, results: [{ name: '<img src=x onerror=alert(1)>合成地点', latitude: 32.1, longitude: 118.5 }] };
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  vi.stubGlobal('isSecureContext', true);
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });
function open(onLocate = vi.fn(), online = false) {
  const view = render(<MapLocationControls sid="s" online={online} onLocate={onLocate} />);
  fireEvent.click(screen.getByText('地点搜索与设备定位（均须主动操作）', { exact: true }));
  return { ...view, onLocate };
}
async function fillSearch() {
  await screen.findByText(/nominatim.openstreetmap.org；/);
  fireEvent.change(screen.getByLabelText('搜索地名'), { target: { value: '合成地点' } });
  fireEvent.change(screen.getByLabelText('地名服务联系信息'), { target: { value: 'https://example.invalid/contact' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /我同意将手动提交的地名/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我已核对搜索服务规则/ }));
}
function geoStub() {
  let success!: PositionCallback, failure!: PositionErrorCallback;
  const get = vi.fn((ok: PositionCallback, fail?: PositionErrorCallback | null) => { success = ok; failure = fail!; });
  vi.stubGlobal('navigator', { ...navigator, geolocation: { getCurrentPosition: get } });
  return { get, success: (latitude = 32, longitude = 118, accuracy = 12) => act(() => success({ coords: { latitude, longitude, accuracy }, timestamp: Date.now() } as GeolocationPosition)),
    failure: (code = 1) => act(() => failure({ code } as GeolocationPositionError)) };
}
function requestDevice() {
  fireEvent.click(screen.getByRole('checkbox', { name: /我同意主动请求浏览器定位/ }));
  fireEvent.click(screen.getByRole('button', { name: '请求设备位置' }));
}

describe('explicit search and device location', () => {
  it('only reads service metadata on mount and never autocompletes or requests location', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(info), geo = geoStub();
    const view = open();
    await screen.findByText(/nominatim.openstreetmap.org；/);
    fireEvent.change(screen.getByLabelText('搜索地名'), { target: { value: '合成地点' } });
    expect(request).toHaveBeenCalledTimes(1); expect(request.mock.calls[0][0]).toBe('/api/map-search/s');
    expect(screen.getByRole('button', { name: '提交地名搜索' }).hasAttribute('disabled')).toBe(true);
    expect(geo.get).not.toHaveBeenCalled(); expect(view.onLocate).not.toHaveBeenCalled();
  });
  it('uses an explicit POST without viewport and only locates after selecting a literal result', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockImplementation(async (_url, options) => options?.method === 'POST' ? result : info);
    const view = open(); await fillSearch();
    fireEvent.click(screen.getByRole('button', { name: '提交地名搜索' }));
    await screen.findByText(result.results[0].name);
    expect(view.container.querySelector('img')).toBeNull(); expect(view.onLocate).not.toHaveBeenCalled();
    const [, options] = request.mock.calls.find(([, options]) => options?.method === 'POST')!;
    expect(JSON.parse(options!.body as string)).toEqual({ query: '合成地点', contact: 'https://example.invalid/contact', service_host: info.service_host, network_consent: true, license_confirmed: true });
    fireEvent.click(screen.getByRole('button', { name: '定位到结果 1' }));
    expect(view.onLocate).toHaveBeenCalledWith(expect.objectContaining({ source: 'nominatim', latitude: 32.1, longitude: 118.5, accuracyM: null }));
  });
  it('does not retry empty results or upstream failures', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockImplementation(async (_url, options) => {
      if (options?.method !== 'POST') return info;
      throw new Error('合成限流；请手动重试');
    });
    const view = open(); await fillSearch(); fireEvent.click(screen.getByRole('button', { name: '提交地名搜索' }));
    await screen.findByText('合成限流；请手动重试');
    expect(request.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(1); expect(view.onLocate).not.toHaveBeenCalled();
  });
  it('rejects results from another session or a changed service', () => {
    expect(() => parseSearchResult({ ...result, session_id: 'other' }, 's', info.service_host)).toThrow();
    expect(() => parseSearchResult({ ...result, service_host: 'other.invalid' }, 's', info.service_host)).toThrow();
    expect(() => parseSearchResult({ ...result, results: [{ ...result.results[0], latitude: Infinity }] }, 's', info.service_host)).toThrow();
  });
  it('aborts pending search and discards its result after cancellation', async () => {
    let done!: (value: unknown) => void;
    const request = vi.spyOn(api, 'apiRequest').mockImplementation((_url, options) => options?.method === 'POST' ? new Promise((resolve) => { done = resolve; }) : Promise.resolve(info));
    const view = open(); await fillSearch(); fireEvent.click(screen.getByRole('button', { name: '提交地名搜索' }));
    fireEvent.click(screen.getByRole('button', { name: '停止等待并丢弃结果' }));
    expect(request.mock.calls.find(([, options]) => options?.method === 'POST')![1]!.signal!.aborted).toBe(true);
    await act(async () => done(result));
    expect(screen.queryByLabelText('地名搜索结果')).toBeNull(); expect(view.onLocate).not.toHaveBeenCalled();
  });
  it('requires device consent, previews accuracy, then explicitly applies without a backend POST', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(info), geo = geoStub(), view = open(vi.fn(), true);
    await screen.findByText(/nominatim.openstreetmap.org；/);
    expect(screen.getByRole('button', { name: '请求设备位置' }).hasAttribute('disabled')).toBe(true);
    requestDevice(); expect(geo.get).toHaveBeenCalledWith(expect.any(Function), expect.any(Function), { enableHighAccuracy: false, timeout: 10000, maximumAge: 0 });
    geo.success(); await screen.findByLabelText('设备位置核对'); expect(view.onLocate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '使用此设备位置定位' }));
    expect(view.onLocate).toHaveBeenCalledWith(expect.objectContaining({ source: 'device', latitude: 32, longitude: 118, accuracyM: 12 }));
    expect(request.mock.calls.every(([, options]) => !options?.method)).toBe(true);
  });
  it('reports device denial without retrying or using another positioning service', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(info); const geo = geoStub(), view = open();
    requestDevice(); geo.failure(); await screen.findByText('设备定位权限被拒绝；不会重试或更换定位方式。');
    expect(geo.get).toHaveBeenCalledTimes(1); expect(view.onLocate).not.toHaveBeenCalled();
  });
  it('discards device callbacks after changing identity and after unmount', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(info); const geo = geoStub(), view = open();
    requestDevice(); act(() => { useChatStore.getState().bindUser(2); }); geo.success();
    expect(screen.queryByLabelText('设备位置核对')).toBeNull(); expect(view.onLocate).not.toHaveBeenCalled();
    view.unmount(); geo.success(); expect(view.onLocate).not.toHaveBeenCalled();
  });
  it('times out the device wait and discards late positions without retry', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(info); const geo = geoStub(), view = open();
    await screen.findByText(/nominatim.openstreetmap.org；/); vi.useFakeTimers();
    requestDevice(); act(() => { vi.advanceTimersByTime(11000); }); geo.success();
    expect(screen.getByText('设备定位超时，迟到结果将丢弃；不会自动重试。')).not.toBeNull();
    expect(geo.get).toHaveBeenCalledTimes(1); expect(view.onLocate).not.toHaveBeenCalled();
  });
  it('rejects invalid device coordinates and insecure contexts', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(info); const geo = geoStub(), view = open();
    requestDevice(); geo.success(91); await screen.findByText('设备返回的位置或精度无效，未采用。');
    vi.stubGlobal('isSecureContext', false); fireEvent.click(screen.getByRole('button', { name: '请求设备位置' }));
    await screen.findByText('当前浏览器或非安全上下文不支持设备定位；可使用本地坐标定位。');
    expect(geo.get).toHaveBeenCalledTimes(1); expect(view.onLocate).not.toHaveBeenCalled();
  });
});

it('only tags an unchanged device-derived viewport with reported accuracy, not drawings or later pans', () => {
  const draft = structuredClone(EMPTY_MAP_DRAFT);
  draft.selection = 'viewport'; draft.view.center = [32, 118];
  draft.location = { source: 'device', description: '设备', latitude: 32, longitude: 118, accuracyM: 12 };
  expect(mapSnapshot(draft).origin).toMatchObject({ approximate: true, accuracy_m: 12 });
  draft.view.center = [33, 118]; expect(mapSnapshot(draft).origin).toMatchObject({ approximate: false, accuracy_m: null });
  draft.view.center = [32, 118]; draft.selection = 'drawing'; draft.view.geometry = { type: 'Point', coordinates: [118, 32] };
  expect(mapSnapshot(draft).origin).toMatchObject({ approximate: false, accuracy_m: null });
});
