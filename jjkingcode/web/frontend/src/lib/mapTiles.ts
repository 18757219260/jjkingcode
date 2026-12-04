import * as L from 'leaflet';
import type { GisProviderInfo } from '@/generated/protocol';
import { usableBasemap } from './gis';
import { MAX_MAP_ZOOM, MAX_TILE_PNG_BYTES } from './mapConstants';

const escape = (value: string) => value.replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]!);
type Job = { image: HTMLImageElement; layer: string; coords: L.Coords; done: L.DoneCallback; controller: AbortController;
  cancelled: boolean; finished: boolean; url?: string; timer?: ReturnType<typeof setTimeout> };

/** Current-viewport tiles only; bounded same-origin concurrency, no automatic retry. */
export function attachBasemap(
  map: L.Map,
  sid: string,
  selection: GisProviderInfo,
  onError: (message: string) => void,
  options?: { maxConcurrent?: number },
): () => void {
  if (!usableBasemap(selection)) return () => {};
  let active = 0, closed = false, paused = false;
  const jobs = new Set<Job>(), queue: Job[] = [], byImage = new WeakMap<HTMLImageElement, Job>();
  const finish = (job: Job, error?: Error) => {
    if (job.finished) return;
    job.finished = true; clearTimeout(job.timer); jobs.delete(job);
    if (job.url) URL.revokeObjectURL(job.url);
    job.image.onload = null; job.image.onerror = null;
    if (!job.cancelled && !closed) job.done(error, job.image);
  };
  const fail = (message: string) => {
    if (paused || closed) return;
    paused = true; onError(message);
    for (const job of jobs) {
      job.controller.abort(); finish(job, new Error('底图加载已暂停，请手动重试。'));
    }
    queue.length = 0;
  };
  const maxConcurrent = Math.max(1, options?.maxConcurrent ?? 6);
  const process = () => {
    while (!closed && !paused && active < maxConcurrent && queue.length) {
      const job = queue.shift()!;
      if (job.cancelled) { finish(job); continue; }
      active++;
      job.timer = setTimeout(() => job.controller.abort(), 16000);
      const url = `/api/map-tiles/${encodeURIComponent(sid)}/${encodeURIComponent(selection.provider)}/${encodeURIComponent(selection.revision!)}/${encodeURIComponent(job.layer)}/${job.coords.z}/${job.coords.x}/${job.coords.y}`;
      void fetch(url, { signal: job.controller.signal, credentials: 'same-origin', headers: { Accept: 'image/png,image/jpeg' } }).then(async (response) => {
        if (!response.ok) {
          let message = `底图加载失败（${response.status}），请稍后重试。`;
          try { const body: unknown = await response.json(); if (body && typeof body === 'object' && 'error' in body && typeof body.error === 'string') message = body.error; } catch { /* Do not render a proxy's HTML. */ }
          throw new Error(message);
        }
        if (!['image/png', 'image/jpeg'].includes(response.headers.get('Content-Type')?.split(';')[0] ?? '')) throw new Error('底图图像格式无效，已暂停加载。');
        const blob = await response.blob();
        if (!blob.size || blob.size > MAX_TILE_PNG_BYTES) throw new Error('底图瓦片超过 512 KB，已暂停加载。');
        if (closed || paused || job.cancelled) return;
        job.url = URL.createObjectURL(blob);
        job.image.onload = () => finish(job);
        job.image.onerror = () => { finish(job, new Error('底图图像无法显示。')); fail('底图图像无法显示，请检查来源或稍后重试。'); };
        job.image.src = job.url;
      }).catch((cause) => {
        if (!closed && !job.cancelled && !paused) fail(cause instanceof Error && cause.name !== 'AbortError' ? cause.message : '底图请求超时，已暂停，请手动重试。');
        finish(job, new Error('底图请求已结束。'));
      }).finally(() => { active--; if (job.cancelled || closed) finish(job); process(); });
    }
  };
  class Tiles extends L.GridLayer {
    constructor(private sourceLayer: string, showAttribution: boolean) {
      super({ tileSize: 256, keepBuffer: 2, updateWhenIdle: false, updateWhenZooming: true, noWrap: true,
        maxNativeZoom: selection.max_zoom, maxZoom: MAX_MAP_ZOOM, attribution: showAttribution ? escape(selection.attribution) : undefined });
      this.on('tileunload', (event: L.TileEvent) => {
        const img = event.tile as HTMLImageElement;
        const job = byImage.get(img);
        if (job) { job.cancelled = true; job.controller.abort(); finish(job); }
        img.onload = null;
        img.onerror = null;
        img.src = '';
      });
    }
    createTile(coords: L.Coords, done: L.DoneCallback): HTMLElement {
      const image = document.createElement('img'); image.alt = ''; image.setAttribute('role', 'presentation');
      const job: Job = { image, coords, done, layer: this.sourceLayer, controller: new AbortController(), cancelled: false, finished: false };
      byImage.set(image, job); jobs.add(job);
      if (paused || closed) queueMicrotask(() => finish(job, new Error('底图已暂停。')));
      else { queue.push(job); queueMicrotask(process); }
      return image;
    }
  }
  const layers = selection.layers.map((layer, index) => new Tiles(layer, index === 0).addTo(map));
  return () => {
    closed = true;
    for (const job of jobs) { job.cancelled = true; job.controller.abort(); finish(job); }
    queue.length = 0;
    for (const layer of layers) layer.remove();
  };
}
