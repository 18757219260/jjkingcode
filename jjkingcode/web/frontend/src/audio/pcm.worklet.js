// Kept self-contained: Vite ships this module as an AudioWorklet asset.
export class PCMResampler {
  constructor(inputRate, onFrame, frameSize = 1600) {
    if (!Number.isFinite(inputRate) || inputRate < 16000) throw new Error('Unsupported sample rate');
    this.ratio = inputRate / 16000;
    this.onFrame = onFrame;
    this.frameSize = frameSize;
    this.buffer = new ArrayBuffer(frameSize * 2);
    this.view = new DataView(this.buffer);
    this.length = 0;
    this.weight = 0;
    this.sum = 0;
  }

  push(samples) {
    for (const sample of samples) {
      let left = 1;
      const value = Number.isFinite(sample) ? Math.max(-1, Math.min(1, sample)) : 0;
      while (left > 1e-9) {
        const amount = Math.min(left, this.ratio - this.weight);
        this.sum += value * amount;
        this.weight += amount;
        left -= amount;
        if (this.weight >= this.ratio - 1e-9) {
          const mean = Math.max(-1, Math.min(1, this.sum / this.ratio));
          this.view.setInt16(this.length * 2, Math.round(mean * (mean < 0 ? 32768 : 32767)), true);
          this.length++;
          this.sum = 0;
          this.weight = 0;
          if (this.length === this.frameSize) this.emit();
        }
      }
    }
  }

  emit() {
    if (!this.length) return;
    const frame = this.length === this.frameSize ? this.buffer : this.buffer.slice(0, this.length * 2);
    this.onFrame(frame);
    this.buffer = new ArrayBuffer(this.frameSize * 2);
    this.view = new DataView(this.buffer);
    this.length = 0;
  }
}

if (typeof registerProcessor === 'function') {
  class PCMInput extends AudioWorkletProcessor {
    constructor() {
      super();
      this.stopped = false;
      this.resampler = new PCMResampler(sampleRate, (frame) => this.port.postMessage(frame, [frame]));
      this.port.onmessage = (event) => {
        if (event.data === 'stop') {
          this.stopped = true;
          this.resampler.emit();
          this.port.postMessage('flushed');
        }
      };
    }

    process(inputs) {
      if (this.stopped) return false;
      const channels = inputs[0];
      if (!channels?.length) return true;
      if (channels.length === 1) this.resampler.push(channels[0]);
      else {
        const mono = new Float32Array(channels[0].length);
        for (const channel of channels) for (let i = 0; i < mono.length; i++) mono[i] += channel[i] / channels.length;
        this.resampler.push(mono);
      }
      return true;
    }
  }
  registerProcessor('jjkingcode-pcm-input', PCMInput);
}
