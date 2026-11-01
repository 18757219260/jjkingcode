import { describe, expect, it } from 'vitest';
import { PCMResampler } from './pcm.worklet.js';

for (const rate of [16000, 44100, 48000]) {
  it(`resamples ${rate} Hz in arbitrary render blocks to 16kHz PCM16`, () => {
    const frames: ArrayBuffer[] = [];
    const converter = new PCMResampler(rate, (frame) => frames.push(frame));
    const samples = new Float32Array(rate / 10).fill(.5);
    for (let offset = 0; offset < samples.length; offset += 128) converter.push(samples.subarray(offset, offset + 128));
    converter.emit();
    expect(frames.reduce((bytes, frame) => bytes + frame.byteLength, 0)).toBe(3200);
    const view = new DataView(frames[0]);
    expect(view.getInt16(0, true)).toBe(16384);
  });
}

describe('bounded PCM worklet conversion', () => {
  it('uses signed little-endian samples, clips peaks and replaces non-finite input', () => {
    const frames: ArrayBuffer[] = [];
    const converter = new PCMResampler(16000, (frame) => frames.push(frame), 4);
    converter.push(new Float32Array([2, -2, Number.NaN, Number.POSITIVE_INFINITY]));
    const view = new DataView(frames[0]);
    expect([0, 2, 4, 6].map((offset) => view.getInt16(offset, true))).toEqual([32767, -32768, 0, 0]);
  });
  it('averages source samples instead of merely dropping them', () => {
    const frames: ArrayBuffer[] = [];
    const converter = new PCMResampler(48000, (frame) => frames.push(frame), 1);
    converter.push(new Float32Array([1, 0, -1]));
    expect(new DataView(frames[0]).getInt16(0, true)).toBe(0);
  });
  it('flushes a partial last packet without zero-padding invented audio', () => {
    const frames: ArrayBuffer[] = [];
    const converter = new PCMResampler(16000, (frame) => frames.push(frame));
    converter.push(new Float32Array(127).fill(.2)); converter.emit(); converter.emit();
    expect(frames).toHaveLength(1); expect(frames[0].byteLength).toBe(254);
  });
  it('rejects unsupported input sample rates', () => {
    expect(() => new PCMResampler(8000, () => {})).toThrow();
    expect(() => new PCMResampler(Number.NaN, () => {})).toThrow();
  });
});
