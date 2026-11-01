import { claimMicrophone } from '@/lib/microphone';

export interface SpeechCapture {
  start: () => void;
  stop: () => Promise<void>;
  close: () => void;
}

export async function openSpeechCapture(onFrame: (frame: ArrayBuffer) => void,
                                        onError: (message: string) => void,
                                        signal?: AbortSignal): Promise<SpeechCapture> {
  if (!navigator.mediaDevices?.getUserMedia || typeof AudioContext === 'undefined' ||
      typeof AudioWorkletNode === 'undefined' || !window.isSecureContext) {
    throw new Error('浏览器不支持安全实时语音，请使用原有录音附件或上传音频。');
  }
  const release = claimMicrophone();
  let stream: MediaStream | undefined;
  let context: AudioContext | undefined;
  let node: AudioWorkletNode | undefined;
  let source: MediaStreamAudioSourceNode | undefined;
  let muted: GainNode | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let flush: (() => void) | undefined;
  let closed = false;
  let started = false;
  const close = () => {
    if (closed) return;
    closed = true;
    signal?.removeEventListener('abort', close);
    clearTimeout(timer);
    flush?.(); flush = undefined;
    if (node) { node.port.onmessage = null; node.onprocessorerror = null; node.port.close(); node.disconnect(); }
    source?.disconnect(); muted?.disconnect();
    stream?.getTracks().forEach((track) => { track.onended = null; track.stop(); });
    if (context && context.state !== 'closed') void context.close().catch(() => {});
    release();
  };
  signal?.addEventListener('abort', close, { once: true });
  try {
    if (signal?.aborted) throw new DOMException('Capture cancelled', 'AbortError');
    context = new AudioContext();
    await context.resume();
    if (closed) throw new DOMException('Capture cancelled', 'AbortError');
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true } });
    if (closed) { stream.getTracks().forEach((track) => track.stop()); throw new DOMException('Capture cancelled', 'AbortError'); }
    await context.audioWorklet.addModule(new URL('./pcm.worklet.js?no-inline', import.meta.url).href);
    if (closed) throw new DOMException('Capture cancelled', 'AbortError');
    if (context.sampleRate < 16000) throw new Error('浏览器采样率过低，请改用音频附件。');
    source = context.createMediaStreamSource(stream);
    node = new AudioWorkletNode(context, 'jjkingcode-pcm-input', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
    muted = context.createGain(); muted.gain.value = 0;
    node.connect(muted); muted.connect(context.destination);
    node.port.onmessage = (event) => {
      if (closed) return;
      if (event.data instanceof ArrayBuffer) onFrame(event.data);
      else if (event.data === 'flushed') { clearTimeout(timer); flush?.(); flush = undefined; }
    };
    node.onprocessorerror = () => { onError('实时音频处理失败，已填文字保留。'); close(); };
    stream.getTracks().forEach((track) => { track.onended = () => { onError('麦克风已断开，已填文字保留。'); close(); }; });
    return {
      start() {
        if (closed || started) return;
        started = true;
        source!.connect(node!);
      },
      stop() {
        if (closed || !started) { close(); return Promise.resolve(); }
        return new Promise<void>((resolve, reject) => {
          flush = () => { resolve(); };
          timer = setTimeout(() => { flush = undefined; close(); reject(new Error('停止拾音超时，已填文字保留；请核对后重新发送。')); }, 1000);
          node!.port.postMessage('stop');
        }).finally(close);
      },
      close,
    };
  } catch (error) { close(); throw error; }
}
