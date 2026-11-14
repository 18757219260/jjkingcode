import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from './useChatStore';
import { emptySession } from './chatReducer';
import { useMapStore } from './useMapStore';
import { mapPacket, jsonMapResponse, mapPoint } from '@/test/mapFixtures';
import { selectedMapFeatures } from '@/lib/maps';

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession(), b: emptySession() } });
  useMapStore.getState().reset(); useMapStore.getState().ensure('s');
  useMapStore.getState().updateView('s', { center: [30, 120], zoom: 12, geometry: structuredClone(mapPoint), points: [] });
});
afterEach(() => useChatStore.getState().bindUser(null));
const store = () => useMapStore.getState();
function waiting(key: string) {
  const state = useChatStore.getState(), view = state.sessions.s;
  useChatStore.setState({ sessions: { ...state.sessions, s: { ...view, outbox: { ...view.outbox,
    [key]: { command: { type: 'prompt', session_id: 's', request_key: key, prompt: '', map_context: mapPacket().reference },
      draft: '', displayText: '地图范围', delivery: 'unknown', echoed: false },
  } } } });
}
function accepted(key: string) {
  const state = useChatStore.getState(), view = state.sessions.s;
  useChatStore.setState({ sessions: { ...state.sessions, s: { ...view, receipts: { ...view.receipts, [key]: 'accepted' } } } });
}

describe('explicit, immutable map references', () => {
  it('does not notify again when a renderer echoes the same selected feature', () => {
    store().selectOnlyFeature('s', 'layer:0');
    const changed = vi.fn();
    const unsubscribe = useMapStore.subscribe(changed);
    try {
      store().selectOnlyFeature('s', 'layer:0');
      store().selectFeature('s', 'layer:0', true);
      expect(changed).not.toHaveBeenCalled();
    } finally { unsubscribe(); }
  });
  it('consumes an applied focus request so revisiting the map cannot replay an old coordinate jump', () => {
    store().focus('s', 35, 110, 14);
    expect(store().sessions.s.focus?.center).toEqual([35, 110]);
    const request = store().sessions.s.focus!;
    store().updateView('s', { center: [30, 120], zoom: 12 });
    expect(store().sessions.s.focus).not.toBeNull();
    store().updateView('s', { center: [35, 110], zoom: 14 });
    store().acknowledgeFocus('s', request.revision);
    expect(store().sessions.s.focus).toBeNull();
    store().updateView('s', { center: [35.1, 110.1], zoom: 14 });
    expect(store().sessions.s.view.center).toEqual([35.1, 110.1]);
    expect(store().sessions.s.focus).toBeNull();
  });
  it('does not let a late focus acknowledgement consume a newer request, including wrapped display coordinates', () => {
    store().focus('s', 35, 110, 14);
    const oldRevision = store().sessions.s.focus!.revision;
    store().focus('s', 90, 180, 14);
    const request = store().sessions.s.focus!;
    store().acknowledgeFocus('s', oldRevision);
    expect(store().sessions.s.focus).toEqual(request);
    store().updateView('s', { center: [85.0511287798, -180], zoom: 14 });
    store().acknowledgeFocus('s', request.revision);
    expect(store().sessions.s.focus).toBeNull();
    expect(store().sessions.s.view.center).toEqual([85.0511287798, -180]);
  });
  it('creates a quote without changing the chat draft, Skill or starting a prompt', async () => {
    useChatStore.getState().setDraft('保留草稿'); useChatStore.getState().setActiveSkill('helper');
    vi.mocked(fetch).mockResolvedValue(jsonMapResponse(mapPacket()));
    expect(await store().quote('s')).toBe(true);
    expect(useChatStore.getState().sessions.s.draft).toBe('保留草稿');
    expect(useChatStore.getState().sessions.s.activeSkill).toBe('helper');
    expect(vi.mocked(fetch).mock.calls).toHaveLength(1);
    expect(String(vi.mocked(fetch).mock.calls[0][0])).toContain('/api/map-packets/s');
    expect(store().sessions.s.reference?.packet.reference).toEqual(mapPacket().reference);
  });
  it('retries the exact original body and key after an unknown result despite new drawing', async () => {
    vi.mocked(fetch).mockRejectedValueOnce(new Error('response lost'));
    expect(await store().quote('s')).toBe(false);
    const original = structuredClone(store().sessions.s.pending);
    store().updateView('s', { center: [40, 100], zoom: 10, geometry: { type: 'Point', coordinates: [100, 40] } });
    vi.mocked(fetch).mockResolvedValueOnce(jsonMapResponse(mapPacket()));
    expect(await store().quote('s')).toBe(true);
    const [, options] = vi.mocked(fetch).mock.calls.at(-1)!;
    expect(JSON.parse(String(options?.body))).toEqual(original);
    expect(store().sessions.s.pending).toBeNull();
  });
  it('stores a late same-user quote only in its original conversation', async () => {
    let finish: (value: Response) => void = () => {};
    vi.mocked(fetch).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = store().quote('s');
    useChatStore.setState({ activeSessionId: 'b' }); store().ensure('b');
    finish(jsonMapResponse(mapPacket()));
    expect(await pending).toBe(true);
    expect(store().sessions.s.reference?.packet.reference).toEqual(mapPacket().reference);
    expect(store().sessions.b.reference).toBeNull();
    expect(useChatStore.getState().activeSessionId).toBe('b');
  });
  it('aborts old requests and ignores responses after identity change', async () => {
    let finish: (value: Response) => void = () => {};
    let signal: AbortSignal | undefined;
    vi.mocked(fetch).mockImplementation((_, options) => { signal = options?.signal as AbortSignal; return new Promise((resolve) => { finish = resolve; }); });
    const pending = store().quote('s');
    useChatStore.getState().bindUser(2);
    finish(jsonMapResponse(mapPacket()));
    expect(await pending).toBe(false); expect(signal?.aborted).toBe(true);
    expect(store().sessions).toEqual({});
  });
  it('clears only the exact accepted reference revision, not a newer selection or canvas', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(jsonMapResponse(mapPacket()));
    await store().quote('s'); const first = store().sessions.s.reference!;
    waiting('map-sent-request'); store().markSent('s', 'map-sent-request', first);
    vi.mocked(fetch).mockResolvedValueOnce(jsonMapResponse(mapPacket(2)));
    await store().quote('s'); accepted('map-sent-request');
    expect(store().sessions.s.reference?.packet.reference).toEqual(mapPacket(2).reference);
    expect(store().sessions.s.view.geometry).toEqual(mapPoint);
  });
  it('keeps unknown sends and clears the card, not the drawing, once accepted', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(jsonMapResponse(mapPacket()));
    await store().quote('s'); waiting('map-sent-request');
    store().markSent('s', 'map-sent-request', store().sessions.s.reference!);
    expect(store().sessions.s.reference).not.toBeNull();
    accepted('map-sent-request');
    expect(store().sessions.s.reference).toBeNull();
    expect(store().sessions.s.view.geometry).toEqual(mapPoint);
  });
  it('does not silently evict map drafts when its bounded session budget is full', () => {
    for (let index = 1; index < 20; index++) {
      const sid = `session-${index}`;
      useChatStore.setState({ activeSessionId: sid }); expect(store().ensure(sid)).toBe(true);
    }
    useChatStore.setState({ activeSessionId: 'twenty-first' });
    expect(store().ensure('twenty-first')).toBe(false);
    expect(Object.keys(store().sessions)).toHaveLength(20);
    expect(store().sessions.s.view.geometry).toEqual(mapPoint);
  });
  it('supports multi-drawing coexistence, selective feature deletion, and undo restore', () => {
    // Add two drawings
    expect(store().addDrawing('s', { type: 'Point', coordinates: [120, 30] })).toBe(true);
    expect(store().addDrawing('s', { type: 'LineString', coordinates: [[120, 30], [121, 31]] })).toBe(true);
    expect(store().sessions.s.layers).toHaveLength(2);
    expect(store().sessions.s.selected).toHaveLength(2);

    const firstKey = store().sessions.s.selected[0];
    const removed = store().removeFeature('s', firstKey);
    expect(removed).not.toBeNull();
    expect(store().sessions.s.layers).toHaveLength(1);
    expect(store().sessions.s.selected).not.toContain(firstKey);

    // Restore feature
    expect(store().restoreFeature('s', removed!)).toBe(true);
    expect(store().sessions.s.layers).toHaveLength(2);
    expect(store().sessions.s.selected).toContain(firstKey);
  });
  it('keeps selected feature identities after deleting an earlier feature', () => {
    store().addLayer('s', { id: 'layer', label: '地块', sourceRefs: [], visible: true,
      data: { type: 'FeatureCollection', features: ['A', 'B', 'C'].map((name, index) => ({
        type: 'Feature', properties: { name }, geometry: { type: 'Point', coordinates: [120 + index, 30] },
      })) } });
    store().selectOnlyFeature('s', 'layer:1');
    store().selectFeature('s', 'layer:2', true);
    store().updateView('s', { ...store().sessions.s.view, selectedIndex: 1 });

    store().removeFeature('s', 'layer:0');

    const draft = store().sessions.s;
    expect(draft.selected).toEqual(['layer:0', 'layer:1']);
    expect(draft.view.selectedKey).toBe('layer:0');
    expect(draft.view.selectedIndex).toBeNull();
    expect(selectedMapFeatures(draft).data.features.map((feature) => feature.properties?.name)).toEqual(['B', 'C']);
  });
  it('reindexes existing selections when undo inserts an earlier feature', () => {
    store().addLayer('s', { id: 'layer', label: '地块', sourceRefs: [], visible: true,
      data: { type: 'FeatureCollection', features: ['A', 'B', 'C'].map((name, index) => ({
        type: 'Feature', properties: { name }, geometry: { type: 'Point', coordinates: [120 + index, 30] },
      })) } });
    store().selectOnlyFeature('s', 'layer:2');
    const removed = store().removeFeature('s', 'layer:0')!;
    expect(store().sessions.s.selected).toEqual(['layer:1']);
    expect(store().restoreFeature('s', removed)).toBe(true);

    const draft = store().sessions.s;
    expect(draft.selected).toEqual(['layer:2', 'layer:0']);
    expect(draft.view.selectedKey).toBe('layer:2');
    expect(selectedMapFeatures(draft).data.features.map((feature) => feature.properties?.name)).toEqual(['A', 'C']);
  });
  it('clears deleted-layer view selection without touching a similarly named layer', () => {
    for (const id of ['layer', 'layer:other']) {
      store().addLayer('s', { id, label: id, sourceRefs: [], visible: true,
        data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: structuredClone(mapPoint) }] } });
      store().selectFeature('s', `${id}:0`, true);
    }
    store().updateView('s', { ...store().sessions.s.view, selectedKey: 'layer:0', selectedIndex: 0 });
    store().removeLayer('s', 'layer');
    expect(store().sessions.s.selected).toEqual(['layer:other:0']);
    expect(store().sessions.s.view.selectedKey).toBeNull();
    expect(store().sessions.s.view.selectedIndex).toBeNull();
  });
  it('retains provenance and coordinate approximation when undo restores a removed layer', () => {
    const layer = { id: 'imported', label: '导入地块', sourceRefs: [{ kind: 'data' as const, id: 'source-asset', sha256: 'a'.repeat(64) }],
      visible: false, coordinateApproximate: true,
      data: { type: 'FeatureCollection' as const, features: [{ type: 'Feature' as const, properties: {}, geometry: structuredClone(mapPoint) }] } };
    store().addLayer('s', layer);
    const removed = store().removeFeature('s', 'imported:0')!;
    expect(store().sessions.s.layers).toHaveLength(0);
    expect(store().restoreFeature('s', removed)).toBe(true);
    expect(store().sessions.s.layers[0]).toEqual(layer);
    expect(store().sessions.s.layers[0].sourceRefs).not.toBe(removed.layerMetadata?.sourceRefs);
  });
  it('rejects malformed feature indices instead of deleting a different feature', () => {
    store().addDrawing('s', { type: 'Point', coordinates: [120, 30] });
    const id = store().sessions.s.layers[0].id;
    for (const suffix of ['0trailing', '', '-1', '0.5', '00']) expect(store().removeFeature('s', `${id}:${suffix}`)).toBeNull();
    expect(store().sessions.s.layers[0].data.features).toHaveLength(1);
  });
  it('manages raster layers and drawing visibility for GEE layers stack', () => {
    // 1. Drawing visibility toggle
    expect(store().sessions.s.drawingVisible).toBe(true);
    store().setDrawingVisible('s', false);
    expect(store().sessions.s.drawingVisible).toBe(false);
    store().setDrawingVisible('s', true);
    expect(store().sessions.s.drawingVisible).toBe(true);

    // 2. Add raster layer
    const added = store().addRasterLayer('s', {
      id: 'raster-1',
      label: 'NDVI 2024.tif',
      source: 'data',
      assetId: 'asset-123',
      sha256: 'abc123sha',
      url: '/api/data-assets/asset-123/raster-tiles/{z}/{x}/{y}.png',
      bounds: [118.0, 32.0, 118.5, 32.5],
      opacity: 1,
      visible: true,
      zIndex: 300,
    });
    expect(added).toBe(true);
    expect(store().sessions.s.rasterLayers).toHaveLength(1);
    expect(store().sessions.s.rasterLayers[0].opacity).toBe(1);

    // 3. Opacity and visibility
    store().setRasterOpacity('s', 'raster-1', 0.65);
    expect(store().sessions.s.rasterLayers[0].opacity).toBe(0.65);

    store().setRasterVisible('s', 'raster-1', false);
    expect(store().sessions.s.rasterLayers[0].visible).toBe(false);

    // 4. Remove raster layer
    store().removeRasterLayer('s', 'raster-1');
    expect(store().sessions.s.rasterLayers).toHaveLength(0);

    // 5. Remove vector layer directly
    expect(store().addDrawing('s', { type: 'Point', coordinates: [120, 30] })).toBe(true);
    const layerId = store().sessions.s.layers[0].id;
    store().removeLayer('s', layerId);
    expect(store().sessions.s.layers).toHaveLength(0);
  });
});
