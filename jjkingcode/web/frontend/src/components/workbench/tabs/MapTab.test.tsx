import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MapTab } from './MapTab';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMapStore } from '@/store/useMapStore';
import { useUploadStore } from '@/store/useUploadStore';

vi.mock('@/lib/useOwnedQuery', () => ({ useOwnedQuery: () => ({
  data: undefined, error: null, loading: false, refresh: vi.fn(), accept: vi.fn(),
}) }));
vi.mock('@/components/viewers/MapViewer', () => ({ MapViewer: () => <div aria-label="本地地图测试画布" /> }));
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
    await waitFor(() => expect(add).toHaveBeenCalledWith([file], 's', 'data'));
    expect(useMapStore.getState().sessions.s.layers).toEqual([]);
    expect(writes('/api/map-packets/')).toHaveLength(0);
  });
});
