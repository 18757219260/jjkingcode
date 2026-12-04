import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { webcrypto } from 'node:crypto';
import { Blob as NodeBlob } from 'node:buffer';
import { chunkHash, parseUploadResponse, sendUploadChunk, uploadRequest } from './uploads';
import { uploadIntent, uploadLimits, uploadReply } from '@/test/uploadFixtures';

class XHR {
  static all: XHR[] = [];
  status = 0; responseText = ''; timeout = 0;
  headers: Record<string, string> = {};
  method = ''; url = ''; body: Blob | null = null;
  upload = { onprogress: null as ((event: { loaded: number }) => void) | null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  onabort: (() => void) | null = null;
  constructor() { XHR.all.push(this); }
  open(method: string, url: string) { this.method = method; this.url = url; }
  setRequestHeader(name: string, value: string) { this.headers[name] = value; }
  send(body: Blob) { this.body = body; }
  abort() { this.onabort?.(); }
  reply(status: number, body: unknown) { this.status = status; this.responseText = JSON.stringify(body); this.onload?.(); }
}
const json = (value: unknown): Response => ({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => value }) as Response;
beforeEach(() => {
  vi.stubGlobal('XMLHttpRequest', XHR); XHR.all = [];
  document.cookie = 'ccsrf=upload-csrf-token-0123456789; Path=/';
});
afterEach(() => vi.useRealTimers());

describe('typed upload transport', () => {
  it('uses WebCrypto for SHA-256 without inventing a whole-file digest from chunk digests', async () => {
    Object.defineProperty(crypto, 'subtle', { configurable: true, value: webcrypto.subtle });
    expect(await chunkHash(new NodeBlob(['abc']) as unknown as Blob)).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  });
  it('sends binary chunks with CSRF, checksum and real progress events', async () => {
    const progress = vi.fn(), data = new Blob(['1234']);
    const pending = sendUploadChunk('a'.repeat(32), 0, data, 'd'.repeat(64), new AbortController().signal, progress);
    const xhr = XHR.all[0];
    expect(xhr.method).toBe('PUT'); expect(xhr.url).toMatch(/^\/api\/uploads\/a+\/chunks\/0$/);
    expect(xhr.headers).toMatchObject({ 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': 'upload-csrf-token-0123456789', 'X-Chunk-SHA256': 'd'.repeat(64) });
    expect(xhr.body).toBe(data); expect(progress).not.toHaveBeenCalled();
    xhr.upload.onprogress?.({ loaded: 2 }); expect(progress).toHaveBeenLastCalledWith(2);
    xhr.reply(200, uploadReply(uploadIntent({ received_bytes: 4 })));
    expect((await pending).intent.received_bytes).toBe(4);
  });
  it('rejects aborted uploads and never sends an already-cancelled chunk', async () => {
    const controller = new AbortController();
    const pending = sendUploadChunk('a'.repeat(32), 0, new Blob(['1234']), 'd'.repeat(64), controller.signal, vi.fn());
    const assertion = expect(pending).rejects.toHaveProperty('name', 'AbortError');
    controller.abort(); await assertion;
    await expect(sendUploadChunk('a'.repeat(32), 0, new Blob(['1234']), 'd'.repeat(64), controller.signal, vi.fn())).rejects.toHaveProperty('name', 'AbortError');
    expect(XHR.all[1].body).toBeNull();
  });
  it('preserves HTTP errors and validates successful responses', async () => {
    const pending = sendUploadChunk('a'.repeat(32), 0, new Blob(['1234']), 'd'.repeat(64), new AbortController().signal, vi.fn());
    const assertion = expect(pending).rejects.toMatchObject({ status: 409, code: 'upload_conflict' });
    XHR.all[0].reply(409, { error: '块冲突', code: 'upload_conflict' }); await assertion;
    expect(() => parseUploadResponse({ intent: { status: 'completed' } })).toThrow('上传失败');
  });
  it('bounds JSON status requests and propagates cancellation', async () => {
    vi.useFakeTimers();
    vi.mocked(fetch).mockImplementation((_url, options) => new Promise((_resolve, reject) => {
      options!.signal!.addEventListener('abort', () => reject(new DOMException('timeout', 'AbortError')));
    }));
    const pending = uploadRequest('/api/uploads/limits');
    const assertion = expect(pending).rejects.toHaveProperty('name', 'AbortError');
    await vi.advanceTimersByTimeAsync(30001); await assertion;
  });
  it('accepts generated upload limits without claiming a data transfer happened', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json(uploadLimits));
    expect(await uploadRequest('/api/uploads/limits')).toEqual(uploadLimits);
    expect(XHR.all).toHaveLength(0);
  });
});
