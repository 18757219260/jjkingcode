import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { createHash } from 'node:crypto';
import type { UploadCreate, UploadInfo, UploadReply, UploadResponse } from '@/generated/protocol';
import { chunkHash, sendUploadChunk, uploadRequest } from '@/lib/uploads';
import { uploadIntent, uploadLimits, uploadReply } from '@/test/uploadFixtures';
import { useChatStore } from './useChatStore';
import { emptySession } from './chatReducer';
import { useMapStore } from './useMapStore';
import { useMediaStore } from './useMediaStore';
import { useUploadStore } from './useUploadStore';
import * as api from '@/lib/api';

vi.mock('@/lib/uploads', () => ({ uploadRequest: vi.fn(), chunkHash: vi.fn(), sendUploadChunk: vi.fn() }));
const remote = new Map<string, UploadInfo>();
const keys = new Map<string, string>();
const pending = <T>() => { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; };
const read = (blob: Blob) => new Promise<ArrayBuffer>((resolve, reject) => {
  const reader = new FileReader(); reader.onload = () => resolve(reader.result as ArrayBuffer); reader.onerror = reject; reader.readAsArrayBuffer(blob);
});
const sha = async (blob: Blob) => createHash('sha256').update(new Uint8Array(await read(blob))).digest('hex');
const file = (name = 'fixture.wav', text = '123456789') => new File([text], name, { type: name.endsWith('.wav') ? 'audio/wav' : 'application/octet-stream' });
const current = () => useUploadStore.getState().items[0];
const settled = () => vi.waitFor(() => expect(current().phase).toBe('completed'));

async function server(path: string, options: RequestInit = {}): Promise<UploadResponse> {
  if (path === '/api/uploads/limits') return uploadLimits;
  if (path === '/api/uploads' && options.method === 'POST') {
    const body: UploadCreate = JSON.parse(String(options.body));
    const existing = keys.get(body.request_key);
    if (existing) return uploadReply(remote.get(existing)!);
    const id = String(remote.size + 1).padStart(32, '0');
    const intent = uploadIntent({ id, session_id: body.session_id, filename: body.filename, content_type: body.content_type,
      size_bytes: body.size_bytes, kind: body.kind ?? 'media', chunk_count: Math.ceil(body.size_bytes / 4),
      chunk_hashes: body.chunk_hashes ?? [], asset_id: `asset-${id}` });
    remote.set(id, intent); keys.set(body.request_key, id);
    return uploadReply(intent);
  }
  if (path.startsWith('/api/uploads?')) return { uploads: [...remote.values()] };
  const id = path.split('/')[3], intent = remote.get(id)!;
  if (options.method === 'DELETE') {
    if (intent.status !== 'completed') intent.status = 'cancelled';
    return uploadReply(intent, intent.status === 'completed');
  }
  if (path.endsWith('/finalize')) {
    const result = uploadReply(intent, true); remote.set(id, result.intent); return result;
  }
  return uploadReply(intent, intent.status === 'completed');
}

beforeEach(() => {
  vi.clearAllMocks();
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession(), b: emptySession() } });
  useUploadStore.getState().reset(); remote.clear(); keys.clear();
  vi.mocked(uploadRequest).mockImplementation(server as typeof uploadRequest);
  vi.mocked(chunkHash).mockImplementation(sha);
  vi.mocked(sendUploadChunk).mockImplementation(async (id, number, blob, checksum, signal, progress) => {
    if (signal.aborted) throw new DOMException('aborted', 'AbortError');
    const intent = remote.get(id)!;
    progress(blob.size);
    intent.parts = [...intent.parts.filter((part) => part.number !== number), { number, size_bytes: blob.size, sha256: checksum }];
    intent.received_bytes = intent.parts.reduce((total, part) => total + part.size_bytes, 0);
    return uploadReply(intent);
  });
});
afterEach(() => useChatStore.getState().bindUser(null));

describe('bounded resumable upload queue', () => {
  it('computes every original chunk fingerprint and publishes media only after finalization', async () => {
    useUploadStore.getState().enqueue([file()], 's');
    await settled();
    const body = JSON.parse(String(vi.mocked(uploadRequest).mock.calls.find(([, options]) => options?.method === 'POST')![1]!.body));
    expect(body.chunk_hashes).toHaveLength(3);
    expect(sendUploadChunk).toHaveBeenCalledTimes(3);
    expect(current().confirmed).toBe(9); expect(current().file).toBeNull();
    expect(useMediaStore.getState().sessions.s.attachments[0].id).toBe(current().intent!.asset_id);
    expect(useMediaStore.getState().sessions.s.selected).toEqual({});
    expect(chunkHash).toHaveBeenCalledTimes(6); // bounded original manifest + actual transmitted bytes
  });
  it('keeps data uploads out of farming attachments and does not quote or execute them', async () => {
    useUploadStore.getState().enqueue([file('sample.tif')], 's'); await settled();
    expect(current().asset?.filename).toBe('sample.tif');
    expect(current().kind).toBe('data');
    expect(useMediaStore.getState().sessions.s).toBeUndefined();
  });
  it('runs at most two files concurrently and starts the next only when a slot is released', async () => {
    const waiting = new Map<string, () => void>();
    const original = vi.mocked(sendUploadChunk).getMockImplementation()!;
    vi.mocked(sendUploadChunk).mockImplementation(async (...args) => {
      if (!waiting.has(args[0])) await new Promise<void>((resolve) => { waiting.set(args[0], resolve); });
      return original(...args);
    });
    useUploadStore.getState().enqueue([file('a.wav'), file('b.wav'), file('c.wav')], 's');
    await vi.waitFor(() => expect(waiting.size).toBe(2));
    expect(useUploadStore.getState().items[2].phase).toBe('queued');
    [...waiting.values()][0]();
    await vi.waitFor(() => expect(waiting.size).toBe(3));
    for (const release of waiting.values()) release();
    await vi.waitFor(() => expect(useUploadStore.getState().items.every((value) => value.phase === 'completed')).toBe(true));
  });
  it('does not call transmitted bytes a successful upload while finalization is pending', async () => {
    const final = pending<UploadReply>();
    vi.mocked(uploadRequest).mockImplementation((async (path: string, options?: RequestInit) => path.endsWith('/finalize') ? final.promise : server(path, options)) as typeof uploadRequest);
    useUploadStore.getState().enqueue([file()], 's');
    await vi.waitFor(() => expect(current().phase).toBe('finalizing'));
    expect(current().sent).toBe(9); expect(useMediaStore.getState().sessions.s).toBeUndefined();
    final.resolve(uploadReply(remote.get(current().intent!.id)!, true));
    await settled();
  });
  it('keeps an unknown final response reconcilable without uploading or parsing twice', async () => {
    vi.mocked(uploadRequest).mockImplementation((async (path: string, options?: RequestInit) => {
      const response = await server(path, options);
      if (path.endsWith('/finalize')) throw new Error('receipt lost');
      return response;
    }) as typeof uploadRequest);
    useUploadStore.getState().enqueue([file()], 's');
    await vi.waitFor(() => expect(current().phase).toBe('unknown'));
    const sent = vi.mocked(sendUploadChunk).mock.calls.length;
    await useUploadStore.getState().refresh(current().id);
    expect(current().phase).toBe('completed'); expect(sendUploadChunk).toHaveBeenCalledTimes(sent);
    expect(remote.size).toBe(1);
  });
  it('restores server state after refresh, checks the entire reselected file and sends only missing blocks', async () => {
    const original = file();
    const hashes = [await sha(original.slice(0, 4)), await sha(original.slice(4, 8)), await sha(original.slice(8))];
    const intent = uploadIntent({ chunk_hashes: hashes, received_bytes: 4, parts: [{ number: 0, size_bytes: 4, sha256: hashes[0] }] });
    remote.set(intent.id, intent);
    await useUploadStore.getState().load('s');
    expect(current().phase).toBe('awaiting_file');
    useUploadStore.getState().reselect(current().id, original); await settled();
    expect(vi.mocked(sendUploadChunk).mock.calls.map((call) => call[1])).toEqual([1, 2]);
  });
  it('rejects a same-name same-size file whose not-yet-uploaded bytes changed', async () => {
    const original = file();
    const hashes = [await sha(original.slice(0, 4)), await sha(original.slice(4, 8)), await sha(original.slice(8))];
    const intent = uploadIntent({ chunk_hashes: hashes, received_bytes: 4, parts: [{ number: 0, size_bytes: 4, sha256: hashes[0] }] });
    remote.set(intent.id, intent); await useUploadStore.getState().load('s');
    useUploadStore.getState().reselect(current().id, file('fixture.wav', '1234DIFF9'));
    await vi.waitFor(() => expect(current().error).toContain('原文件不一致'));
    expect(sendUploadChunk).not.toHaveBeenCalled();
    expect(useMediaStore.getState().sessions.s).toBeUndefined();
    useUploadStore.getState().reselect(current().id, original); await settled();
    expect(vi.mocked(sendUploadChunk).mock.calls.map((call) => call[1])).toEqual([1, 2]);
  });
  it('cancels an in-flight chunk and waits for server acknowledgement', async () => {
    vi.mocked(sendUploadChunk).mockImplementation((_id, _n, _blob, _hash, signal) => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')), { once: true });
    }));
    useUploadStore.getState().enqueue([file()], 's');
    await vi.waitFor(() => expect(sendUploadChunk).toHaveBeenCalled());
    await useUploadStore.getState().cancel(current().id);
    expect(current().phase).toBe('cancelled');
    expect(remote.get(current().intent!.id)!.status).toBe('cancelled');
    expect(useMediaStore.getState().sessions.s).toBeUndefined();
  });
  it('reconciles cancellation during finalize as completed without deleting the result', async () => {
    vi.mocked(uploadRequest).mockImplementation((async (path: string, options?: RequestInit) => {
      const response = await server(path, options);
      if (path.endsWith('/finalize')) return new Promise((_resolve, reject) => options!.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))));
      return response;
    }) as typeof uploadRequest);
    useUploadStore.getState().enqueue([file()], 's');
    await vi.waitFor(() => expect(current().phase).toBe('finalizing'));
    await useUploadStore.getState().cancel(current().id);
    expect(current().phase).toBe('completed');
    expect(useMediaStore.getState().sessions.s.attachments).toHaveLength(1);
  });
  it('keeps old-session completion out of the new session', async () => {
    const final = pending<UploadReply>();
    vi.mocked(uploadRequest).mockImplementation((async (path: string, options?: RequestInit) => path.endsWith('/finalize') ? final.promise : server(path, options)) as typeof uploadRequest);
    useUploadStore.getState().enqueue([file()], 's'); await vi.waitFor(() => expect(current().phase).toBe('finalizing'));
    useChatStore.setState({ activeSessionId: 'b', navigationVersion: 100 });
    final.resolve(uploadReply(remote.get(current().intent!.id)!, true)); await settled();
    expect(useChatStore.getState().activeSessionId).toBe('b');
    expect(useMediaStore.getState().sessions.b).toBeUndefined();
    expect(useMediaStore.getState().sessions.s.attachments).toHaveLength(1);
  });
  it('ignores all late responses after identity changes', async () => {
    const final = pending<UploadReply>();
    vi.mocked(uploadRequest).mockImplementation((async (path: string, options?: RequestInit) => path.endsWith('/finalize') ? final.promise : server(path, options)) as typeof uploadRequest);
    useUploadStore.getState().enqueue([file()], 's'); await vi.waitFor(() => expect(current().phase).toBe('finalizing'));
    const intent = current().intent!;
    useChatStore.getState().bindUser(2); final.resolve(uploadReply(intent, true));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(useUploadStore.getState().items).toEqual([]);
    expect(useMediaStore.getState().sessions).toEqual({});
  });
  it('rejects an overfull batch without silently discarding selected files', () => {
    useUploadStore.getState().enqueue(Array.from({ length: 11 }, () => file()), 's');
    expect(useUploadStore.getState().items).toEqual([]);
    expect(useUploadStore.getState().error).toContain('10 项');
    expect(uploadRequest).not.toHaveBeenCalled();
  });

  it('groups multi-selected SHP companion files into one map import request', async () => {
    useMapStore.getState().ensure('s');
    const apiSpy = vi.spyOn(api, 'apiRequest').mockResolvedValue({
      format: 'shapefile',
      source_crs: 'EPSG:32650',
      target_crs: 'EPSG:4326',
      crs_source: 'file_or_format',
      transformed: true,
      topology_checked: true,
      feature_count: 1,
      vertex_count: 1,
      warnings: [],
      source_refs: [{ kind: 'data', id: 'a'.repeat(32), sha256: 'b'.repeat(64) }],
      data: {
        type: 'FeatureCollection',
        features: [{ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [120.14, 32.25] } }],
      },
    });
    useUploadStore.getState().enqueue([
      file('taixing.shp', '1234'),
      file('taixing.shx', '1234'),
      file('taixing.dbf', '1234'),
      file('taixing.prj', '1234'),
    ], 's', 'data', 'map');

    await vi.waitFor(() => {
      expect(apiSpy).toHaveBeenCalledWith(
        '/api/map-imports/s',
        expect.objectContaining({ method: 'POST' }),
      );
    });
    expect(apiSpy).toHaveBeenCalledTimes(1);
    const body = JSON.parse(String(apiSpy.mock.calls[0][1]?.body));
    expect(body.sources).toHaveLength(4);
    await vi.waitFor(() => {
      expect(useMapStore.getState().sessions.s.layers).toHaveLength(1);
      expect(useMapStore.getState().sessions.s.layers[0].label).toBe('taixing.shp');
    });
    apiSpy.mockRestore();
  });

  it('surfaces clear error messages in map store for incomplete SHP or invalid JSON', async () => {
    useMapStore.getState().ensure('s');
    useUploadStore.getState().enqueue([file('taixing.shp', '1234')], 's', 'data', 'map');
    expect(useMapStore.getState().sessions.s.error).toContain('缺少配套文件');
    await settled();

    const apiSpy = vi.spyOn(api, 'apiRequest').mockRejectedValue(new Error('不支持或无效的几何类型'));
    useUploadStore.getState().enqueue([file('metadata.json', '{"foo":1}')], 's', 'data', 'map');
    await vi.waitFor(() => {
      expect(useMapStore.getState().sessions.s.error).toContain('metadata.json');
      expect(useMapStore.getState().sessions.s.error).toContain('GeoJSON');
    });
    apiSpy.mockRestore();
  });
});
