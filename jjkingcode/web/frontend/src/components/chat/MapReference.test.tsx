import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMapStore } from '@/store/useMapStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';
import { mapPacket, mapPoint } from '@/test/mapFixtures';
import { ChatInputArea } from './ChatInputArea';
import { MapReference } from './MapReference';

vi.mock('./MediaPanel', () => ({ MediaPanel: () => null }));
vi.mock('./VoiceInputControls', () => ({ VoiceInputControls: () => null }));

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useMapStore.getState().ensure('s');
  const draft = useMapStore.getState().sessions.s;
  useMapStore.setState({ sessions: { s: { ...draft, view: { ...draft.view, geometry: structuredClone(mapPoint) }, reference: { packet: mapPacket(), revision: 1 } } } });
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.restoreAllMocks(); });

describe('explicit map reference card and send', () => {
  it('removes only the draft reference without deleting canvas or making a request', () => {
    render(<MapReference sid="s" />);
    fireEvent.click(screen.getByRole('button', { name: '取消地图引用' }));
    expect(useMapStore.getState().sessions.s.reference).toBeNull();
    expect(useMapStore.getState().sessions.s.view.geometry).toEqual(mapPoint);
    expect(vi.mocked(fetch).mock.calls).toHaveLength(0);
  });
  it('allows a map-only message and passes exactly its immutable pointer', async () => {
    vi.spyOn(useChatStore.getState(), 'ensureSession').mockResolvedValue('s');
    const send = vi.spyOn(useChatStore.getState(), 'sendPrompt').mockResolvedValue('map-send-request');
    vi.spyOn(useVoiceInputStore.getState(), 'stop').mockResolvedValue(undefined);
    render(<ChatInputArea />);
    const button = screen.getByRole('button', { name: '发送' });
    expect(button.hasAttribute('disabled')).toBe(false);
    fireEvent.click(button);
    await waitFor(() => expect(send).toHaveBeenCalledWith('', [], '请处理所选地图范围。\n\n地图：地图范围（1个要素，WGS84）', [], mapPacket().reference));
    expect(useMapStore.getState().sessions.s.view.geometry).toEqual(mapPoint);
  });
  it('does not send a stale selected map while a newer quote is being created', () => {
    const draft = useMapStore.getState().sessions.s;
    useMapStore.setState({ sessions: { s: { ...draft, creating: true, pending: { request_key: 'pending-map-key', snapshot: {
      kind: 'map-context', version: 1, crs: 'EPSG:4326', label: '新地图', basemap: 'none', viewport: { center: [0, 0], zoom: 2, bounds: null },
      origin: { selection: 'viewport', display_crs: 'WGS84', approximate: false, accuracy_m: null }, features: { type: 'FeatureCollection', features: [] }, source_refs: [],
    } } } } });
    render(<ChatInputArea />);
    expect(screen.getByRole('button', { name: '发送' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByText('正在固定地图快照，完成前不会发送旧地图。')).not.toBeNull();
  });
  it('renders an HTML-looking name as literal text', () => {
    const draft = useMapStore.getState().sessions.s;
    act(() => { useMapStore.setState({ sessions: { s: { ...draft, reference: { ...draft.reference!, packet: { ...mapPacket(), label: '<img src=x onerror=bad()>' } } } } }); });
    const result = render(<MapReference sid="s" />);
    expect(screen.getByText('<img src=x onerror=bad()>（1个要素，WGS84）')).not.toBeNull();
    expect(result.container.querySelector('img,script')).toBeNull();
  });
});
