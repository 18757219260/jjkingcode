import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Coords, Map as LeafletMap } from 'leaflet';
import { gisProviders } from '@/test/gisFixtures';
import { attachBasemap } from './mapTiles';

type Layer = { createTile: (coords: Coords, done: (error?: Error, tile?: HTMLElement) => void) => HTMLElement };
const layers = vi.hoisted(() => [] as Layer[]);
vi.mock('leaflet', () => ({ GridLayer: class {
  on() { return this; }
  addTo() { layers.push(this as unknown as Layer); return this; }
  remove() { return this; }
} }));
const selection = () => gisProviders(true).providers[0];
const coords = (x: number): Coords => ({ x, y: 0, z: 2 } as Coords);
let stop: (() => void) | undefined;
beforeEach(() => { layers.length = 0; stop = undefined; });
afterEach(() => { stop?.(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('bounded same-origin map tile queue', () => {
  it('limits combined base/annotation requests to configured cap and aborts on removal', async () => {
    const signals: AbortSignal[] = [];
    vi.mocked(fetch).mockImplementation((_url, options) => { signals.push(options!.signal as AbortSignal); return new Promise(() => {}); });
    stop = attachBasemap({} as LeafletMap, 's', selection(), vi.fn(), { maxConcurrent: 2 });
    for (let index = 0; index < 8; index++) layers[index % layers.length].createTile(coords(index % 4), vi.fn());
    await Promise.resolve();
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2);
    expect(String(vi.mocked(fetch).mock.calls[0][0])).toMatch(/^\/api\/map-tiles\/s\/tianditu-vector\/[a-f0-9]{32}\//);
    stop();
    expect(signals.every((signal) => signal.aborted)).toBe(true);
    await Promise.resolve(); expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2);
  });
  it('pauses the full queue on a failed tile, reports once, and never swaps sources', async () => {
    vi.mocked(fetch).mockImplementation(async () => new Response(JSON.stringify({ error: '授权已过期' }), { status: 403, headers: { 'Content-Type': 'application/json' } }));
    const error = vi.fn(); stop = attachBasemap({} as LeafletMap, 's', selection(), error, { maxConcurrent: 2 });
    for (let index = 0; index < 8; index++) layers[0].createTile(coords(index % 4), vi.fn());
    for (let index = 0; index < 12; index++) await Promise.resolve();
    expect(error).toHaveBeenCalledTimes(1); expect(error).toHaveBeenCalledWith('授权已过期');
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2);
    expect(vi.mocked(fetch).mock.calls.every(([url]) => String(url).includes('/tianditu-vector/'))).toBe(true);
  });
  it('revokes every object URL when the viewer is removed before image load', async () => {
    const create = vi.fn(() => 'blob:synthetic-map'), revoke = vi.fn();
    vi.stubGlobal('URL', { createObjectURL: create, revokeObjectURL: revoke });
    vi.mocked(fetch).mockImplementation(async () => new Response(new Blob(['synthetic-image'], { type: 'image/png' }), { headers: { 'Content-Type': 'image/png' } }));
    stop = attachBasemap({} as LeafletMap, 's', selection(), vi.fn());
    layers[0].createTile(coords(0), vi.fn());
    for (let index = 0; index < 20; index++) await Promise.resolve();
    expect(create).toHaveBeenCalledTimes(1);
    stop(); expect(revoke).toHaveBeenCalledTimes(1);
  });
  it('does not create layers or requests for an unimplemented or disabled source', () => {
    stop = attachBasemap({} as LeafletMap, 's', gisProviders().providers[2], vi.fn());
    expect(layers).toHaveLength(0); expect(vi.mocked(fetch)).not.toHaveBeenCalled();
  });
});
