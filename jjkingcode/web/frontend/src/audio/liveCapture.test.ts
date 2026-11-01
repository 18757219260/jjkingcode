import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { openSpeechCapture } from './liveCapture';
import type { SpeechCapture } from './liveCapture';

class Context {
  static all: Context[] = [];
  state = 'running'; sampleRate = 48000; destination = {};
  audioWorklet = { addModule: vi.fn(async () => {}) };
  resume = vi.fn(async () => {});
  close = vi.fn(async () => { this.state = 'closed'; });
  createMediaStreamSource = vi.fn(() => ({ connect: vi.fn(), disconnect: vi.fn() }));
  createGain = vi.fn(() => ({ gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() }));
  constructor() { Context.all.push(this); }
}
class Node {
  static all: Node[] = [];
  connect = vi.fn(); disconnect = vi.fn(); onprocessorerror: (() => void) | null = null;
  port = {
    onmessage: null as ((event: { data: ArrayBuffer | string }) => void) | null,
    close: vi.fn(),
    postMessage: vi.fn((value: string) => {
      if (value === 'stop') {
        this.port.onmessage?.({ data: new ArrayBuffer(22) });
        this.port.onmessage?.({ data: 'flushed' });
      }
    }),
  };
  constructor() { Node.all.push(this); }
}
const stream = () => {
  const track = { stop: vi.fn(), onended: null as (() => void) | null };
  return { track, value: { getTracks: () => [track] } as unknown as MediaStream };
};
let captures: SpeechCapture[];
beforeEach(() => {
  vi.stubGlobal('AudioContext', Context); vi.stubGlobal('AudioWorkletNode', Node);
  vi.stubGlobal('isSecureContext', true);
  Context.all = []; Node.all = []; captures = [];
});
afterEach(() => captures.forEach((capture) => capture.close()));

describe('microphone capture lifecycle', () => {
  it('prepares a muted worklet, starts only explicitly, and flushes before stopping all tracks', async () => {
    const sample = stream(); const media = vi.fn(async () => sample.value);
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: media } });
    const onFrame = vi.fn();
    const capture = await openSpeechCapture(onFrame, vi.fn()); captures.push(capture);
    expect(Context.all[0].audioWorklet.addModule).toHaveBeenCalledOnce();
    const source = Context.all[0].createMediaStreamSource.mock.results[0].value;
    expect(source.connect).not.toHaveBeenCalled(); capture.start();
    expect(source.connect).toHaveBeenCalledOnce();
    await capture.stop();
    expect(onFrame).toHaveBeenCalledOnce();
    expect(onFrame.mock.calls[0][0].byteLength).toBe(22);
    expect(sample.track.stop).toHaveBeenCalledOnce();
    expect(Context.all[0].close).toHaveBeenCalledOnce();
    capture.close(); expect(sample.track.stop).toHaveBeenCalledOnce();
  });
  it('holds the shared microphone lease while permission is pending and releases it on abort', async () => {
    let resolve!: (value: MediaStream) => void;
    const old = stream(), newer = stream();
    const media = vi.fn().mockReturnValueOnce(new Promise<MediaStream>((done) => { resolve = done; })).mockResolvedValue(newer.value);
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: media } });
    const controller = new AbortController();
    const pending = openSpeechCapture(vi.fn(), vi.fn(), controller.signal);
    await vi.waitFor(() => expect(media).toHaveBeenCalledOnce());
    await expect(openSpeechCapture(vi.fn(), vi.fn())).rejects.toThrow('麦克风');
    controller.abort();
    const next = await openSpeechCapture(vi.fn(), vi.fn()); captures.push(next);
    resolve(old.value);
    await expect(pending).rejects.toHaveProperty('name', 'AbortError');
    expect(old.track.stop).toHaveBeenCalledOnce();
  });
  it('cleans resources on worklet-load failure and allows a new acquisition', async () => {
    const sample = stream();
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: vi.fn(async () => sample.value) } });
    const original = Context.prototype.constructor;
    class FailedContext extends Context {
      audioWorklet = { addModule: vi.fn(async () => { throw new Error('worklet unavailable'); }) };
    }
    vi.stubGlobal('AudioContext', FailedContext);
    await expect(openSpeechCapture(vi.fn(), vi.fn())).rejects.toThrow('worklet unavailable');
    expect(sample.track.stop).toHaveBeenCalledOnce();
    vi.stubGlobal('AudioContext', original);
    const capture = await openSpeechCapture(vi.fn(), vi.fn()); captures.push(capture);
  });
  it('reports microphone loss and closes capture without leaving a lease', async () => {
    const sample = stream();
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: vi.fn(async () => sample.value) } });
    const error = vi.fn(); const capture = await openSpeechCapture(vi.fn(), error); captures.push(capture);
    sample.track.onended?.();
    expect(error).toHaveBeenCalledOnce(); expect(sample.track.stop).toHaveBeenCalledOnce();
  });
});
