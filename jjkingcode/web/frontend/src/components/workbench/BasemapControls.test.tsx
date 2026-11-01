import type { ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import * as api from '@/lib/api';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { gisProviders } from '@/test/gisFixtures';
import { BasemapControls } from './BasemapControls';

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.restoreAllMocks(); });
function openControls(element: ReactElement) {
  const view = render(element);
  fireEvent.click(screen.getByText('配置来源与联网授权', { exact: true }));
  return view;
}
async function consent() {
  fireEvent.click(screen.getByRole('checkbox', { name: /我同意将当前视口/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我已核对当前使用资格/ }));
}

describe('explicit map source configuration', () => {
  it('keeps the credential and consent form collapsed until explicitly opened', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(gisProviders());
    const view = render(<BasemapControls sid="s" selected={null} onSelect={vi.fn()} />);
    await waitFor(() => expect(view.container.querySelector('details select')).not.toBeNull());
    expect(view.container.querySelector('details')?.open).toBe(false);
    // jsdom does not implement the browser's closed-details layout; visibility is checked in GIS acceptance.
    fireEvent.click(screen.getByText('配置来源与联网授权', { exact: true }));
    expect(view.container.querySelector('details')?.open).toBe(true);
    expect(screen.getByText('当前显示：无底图（仅本地矢量）')).not.toBeNull();
  });
  it('reads six statuses without enabling a source or fetching tiles', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(gisProviders());
    const select = vi.fn(); openControls(<BasemapControls sid="s" selected={null} onSelect={select} />);
    await screen.findByRole('combobox', { name: '底图来源' });
    expect(screen.getAllByRole('option')).toHaveLength(6);
    expect(screen.getByRole('button', { name: '启用此底图／手动重试' }).hasAttribute('disabled')).toBe(true);
    expect(request).toHaveBeenCalledTimes(1); expect(request.mock.calls[0][0]).toBe('/api/map-providers/s'); expect(select).not.toHaveBeenCalled();
  });
  it('rejects a provider list that belongs to another conversation', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue({ ...gisProviders(), session_id: 'other-session' });
    const select = vi.fn(); openControls(<BasemapControls sid="s" selected={null} onSelect={select} />);
    await screen.findByText('地图配置返回的会话不一致。');
    expect(select).not.toHaveBeenCalled(); expect(screen.queryByLabelText('地图专用Key')).toBeNull();
  });
  it('saves a secret only to the backend, clears the input, and does not select or enable', async () => {
    let listing = gisProviders();
    const request = vi.spyOn(api, 'apiRequest').mockImplementation(async (_url, options) => {
      if (options?.method === 'PUT') listing = { ...gisProviders(), providers: gisProviders().providers.map((item) => ({ ...item, key_configured: item.provider === 'tianditu-vector' })) };
      return listing;
    });
    const select = vi.fn(); openControls(<BasemapControls sid="s" selected={null} onSelect={select} />);
    const input = await screen.findByLabelText('地图专用Key');
    fireEvent.change(input, { target: { value: 'SYNTHETIC_PRIVATE_KEY' } });
    fireEvent.click(screen.getByRole('button', { name: '保存配置（不联网）' }));
    await waitFor(() => expect((screen.getByLabelText('地图专用Key') as HTMLInputElement).value).toBe(''));
    const save = request.mock.calls.find(([, options]) => options?.method === 'PUT')!;
    expect(JSON.parse(save[1]!.body as string)).toMatchObject({ key: 'SYNTHETIC_PRIVATE_KEY', enabled: false, network_consent: false });
    expect(select).not.toHaveBeenCalled(); expect(screen.queryByText('SYNTHETIC_PRIVATE_KEY')).toBeNull();
  });
  it('requires both consents and accepts the returned lease instead of an old disabled GET result', async () => {
    let listing = gisProviders();
    vi.spyOn(api, 'apiRequest').mockImplementation(async (_url, options) => { if (options?.method === 'PUT') listing = gisProviders(true); return listing; });
    const select = vi.fn(); openControls(<BasemapControls sid="s" selected={null} onSelect={select} />);
    await screen.findByLabelText('地图专用Key'); await consent();
    fireEvent.click(screen.getByRole('button', { name: '启用此底图／手动重试' }));
    await waitFor(() => expect(select).toHaveBeenCalledWith(gisProviders(true).providers[0]));
  });
  it('requires the extra public-key and third-party SDK consent instead of falling back to bare tiles', async () => {
    const request = vi.spyOn(api, 'apiRequest').mockResolvedValue(gisProviders());
    openControls(<BasemapControls sid="s" selected={null} onSelect={vi.fn()} />);
    fireEvent.change(await screen.findByRole('combobox', { name: '底图来源' }), { target: { value: 'amap-vector' } });
    await consent();
    expect(screen.getByRole('button', { name: '启用此底图／手动重试' }).hasAttribute('disabled')).toBe(true);
    expect(request.mock.calls.some(([, options]) => options?.method === 'PUT')).toBe(false);
  });
  it('enables the official renderer only after all three consents and clears both credential inputs', async () => {
    const listing = gisProviders();
    const enabled = { ...listing, providers: listing.providers.map((value) => value.provider === 'amap-vector' ? { ...value,
      enabled: true, network_consent: true, license_confirmed: true, public_web_key_allowed: true, key_configured: true, security_key_configured: true,
      status: 'ready_unverified' as const, revision: 'b'.repeat(32) } : value) };
    const request = vi.spyOn(api, 'apiRequest').mockImplementation(async (_url, options) => options?.method === 'PUT' ? enabled : listing);
    const select = vi.fn(); openControls(<BasemapControls sid="s" selected={null} onSelect={select} />);
    fireEvent.change(await screen.findByRole('combobox', { name: '底图来源' }), { target: { value: 'amap-vector' } });
    fireEvent.change(screen.getByLabelText('地图专用Key'), { target: { value: 'SYNTHETIC_PUBLIC_KEY' } });
    fireEvent.change(screen.getByLabelText('高德安全密钥'), { target: { value: 'SYNTHETIC_BACKEND_CODE' } });
    await consent(); fireEvent.click(screen.getByRole('checkbox', { name: /允许此独立Web Key在官方SDK/ }));
    fireEvent.click(screen.getByRole('button', { name: '启用此底图／手动重试' }));
    await waitFor(() => expect(select).toHaveBeenCalledWith(enabled.providers[2]));
    expect((screen.getByLabelText('高德安全密钥') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('地图专用Key') as HTMLInputElement).value).toBe('');
    const body = JSON.parse(request.mock.calls.find(([, options]) => options?.method === 'PUT')![1]!.body as string);
    expect(body).toMatchObject({ public_web_key_allowed: true, security_key: 'SYNTHETIC_BACKEND_CODE', enabled: true });
  });
  it('does not apply a late save after switching identity', async () => {
    let finish!: (value: unknown) => void;
    vi.spyOn(api, 'apiRequest').mockImplementation((_url, options) => options?.method === 'PUT' ? new Promise((resolve) => { finish = resolve; }) : Promise.resolve(gisProviders()));
    const select = vi.fn(); const view = openControls(<BasemapControls sid="s" selected={null} onSelect={select} />);
    await screen.findByLabelText('地图专用Key'); await consent();
    fireEvent.click(screen.getByRole('button', { name: '启用此底图／手动重试' }));
    act(() => { useChatStore.getState().bindUser(2); });
    await act(async () => { finish(gisProviders(true)); });
    expect(select).not.toHaveBeenCalled(); view.unmount();
  });
});

it('invalidates an older owned GET immediately when a confirmed mutation is accepted', async () => {
  let old!: (value: unknown) => void, fresh!: (value: unknown) => void;
  vi.spyOn(api, 'apiRequest').mockImplementationOnce(() => new Promise((resolve) => { old = resolve; }))
    .mockImplementationOnce(() => new Promise((resolve) => { fresh = resolve; }));
  function Harness() { const query = useOwnedQuery<string>('/api/synthetic-state'); return <><p>{query.data ?? 'pending'}</p><button onClick={() => query.accept('new-confirmed')}>accept</button></>; }
  render(<Harness />);
  fireEvent.click(screen.getByRole('button', { name: 'accept' }));
  await act(async () => { old('old-disabled'); });
  expect(screen.getByText('new-confirmed')).not.toBeNull();
  await act(async () => { fresh('new-confirmed'); });
  expect(screen.queryByText('old-disabled')).toBeNull();
});
