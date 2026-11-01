export class PCMResampler {
  constructor(inputRate: number, onFrame: (frame: ArrayBuffer) => void, frameSize?: number);
  push(samples: Float32Array): void;
  emit(): void;
}
