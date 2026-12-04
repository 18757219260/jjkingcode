import type { ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import * as api from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { gisProviders } from '@/test/gisFixtures';
import { BasemapControls } from './BasemapControls';

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});
afterEach(() => {
  useChatStore.getState().bindUser(null);
  vi.restoreAllMocks();
});

describe('streamlined map source switcher (Figure 4 style)', () => {
  it('renders all map provider options directly without 无底图', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(gisProviders(true));
    const select = vi.fn();
    render(<BasemapControls sid="s" selected={null} onSelect={select} />);
    await waitFor(() => {
      expect(screen.queryByText('无底图')).toBeNull();
      expect(screen.getByText('高德矢量')).not.toBeNull();
      expect(screen.getByText('高德卫星')).not.toBeNull();
      expect(screen.getByText('OpenStreetMap')).not.toBeNull();
      expect(screen.getByText('天地图矢量')).not.toBeNull();
      expect(screen.getByText('天地图影像')).not.toBeNull();
      expect(screen.getByText('Mapbox 卫星影像')).not.toBeNull();
      expect(screen.getByText('Google 卫星影像')).not.toBeNull();
      expect(screen.getByText('Esri 卫星影像')).not.toBeNull();
    });
    // Disclaimers, key inputs, and checkboxes must not exist
    expect(screen.queryByLabelText('地图专用Key')).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText(/保存配置/)).toBeNull();
  });

  it('immediately switches to the selected usable basemap on click', async () => {
    const list = gisProviders(true);
    const target = list.providers.find((p) => p.provider === 'tianditu-vector')!;
    target.enabled = true;
    target.status = 'ready_unverified';
    target.revision = 'c'.repeat(32);
    vi.spyOn(api, 'apiRequest').mockResolvedValue(list);
    const select = vi.fn();
    render(<BasemapControls sid="s" selected={null} onSelect={select} />);
    const btn = await screen.findByText('天地图矢量');
    fireEvent.click(btn);
    expect(select).toHaveBeenCalledWith(target);
  });



  it('rejects a provider list that belongs to another conversation', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue({ ...gisProviders(), session_id: 'other-session' });
    const select = vi.fn();
    render(<BasemapControls sid="s" selected={null} onSelect={select} />);
    await screen.findByText('底图配置与当前对话不匹配。');
    expect(select).not.toHaveBeenCalled();
  });

  it('auto-enables a provider on click if not yet enabled on the server', async () => {
    const disabledList = gisProviders(false);
    const enabledList = gisProviders(true);
    const request = vi.spyOn(api, 'apiRequest').mockImplementation(async (_url, options) => {
      if (options?.method === 'PUT') return enabledList;
      return disabledList;
    });
    const select = vi.fn();
    render(<BasemapControls sid="s" selected={null} onSelect={select} />);
    const btn = await screen.findByText('天地图矢量');
    fireEvent.click(btn);
    await waitFor(() => {
      expect(request).toHaveBeenCalledWith(
        expect.stringContaining('/api/map-providers/s/tianditu-vector'),
        expect.objectContaining({ method: 'PUT' })
      );
    });
  });
});
