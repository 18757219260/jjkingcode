import { create } from 'zustand';
import type { DataAssetInfo, RasterInfo, UploadCreate, UploadIndex, UploadInfo, UploadLimits, UploadReply } from '@/generated/protocol';
import type { FeatureCollection } from 'geojson';
import { ApiError, apiRequest } from '@/lib/api';
import { chunkHash, sendUploadChunk, uploadRequest } from '@/lib/uploads';
import { parseVectorImport } from '@/lib/vectorImport';
import { computeGeoJsonCenterAndZoom } from '@/lib/mapCoordinates';
import { useChatStore } from './useChatStore';
import { useMediaStore } from './useMediaStore';
import { useReferenceStore } from './useReferenceStore';
import { useMapStore } from './useMapStore';
import { useWorkbenchStore } from './useWorkbenchStore';

export type UploadMode = 'auto' | 'media' | 'data';
export type UploadPhase = 'queued' | 'hashing' | 'checking' | 'uploading' | 'finalizing' | 'cancelling' |
  'awaiting_file' | 'paused' | 'unknown' | 'failed' | 'completed' | 'cancelled' | 'expired';
export interface UploadItem {
  id: string; sid: string; identity: number; revision: number; requestKey: string;
  filename: string; contentType: string; size: number; kind: 'media' | 'data';
  file: File | null; hashes: string[]; attempted: boolean; intent: UploadInfo | null; asset: DataAssetInfo | null;
  phase: UploadPhase; confirmed: number; sent: number; hashed: number; error: string | null;
  target?: 'chat' | 'map'; fullSha256?: string | null;
}
interface State {
  items: UploadItem[];
  limits: UploadLimits | null;
  error: string | null;
  enqueue: (files: File[], sid: string, mode?: UploadMode, target?: 'chat' | 'map') => void;
  load: (sid: string) => Promise<void>;
  reselect: (id: string, file: File) => void;
  retry: (id: string) => void;
  cancel: (id: string) => Promise<void>;
  refresh: (id: string) => Promise<void>;
  asData: (id: string) => Promise<void>;
  remove: (id: string) => void;
  clearFinished: () => void;
  reset: () => void;
}
interface Job {
  epoch: number; revision: number; controller: AbortController; cancelled: boolean; done: Promise<void>;
}
let epoch = 0;
let loading = 0;
let limitsPending: Promise<UploadLimits> | null = null;
let limitsController: AbortController | null = null;
const jobs = new Map<string, Job>();
const controlRequests = new Set<AbortController>();
const terminal = new Set<UploadPhase>(['completed', 'cancelled', 'expired']);
const autoMediaExtensions = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg', 'wav', 'webm', 'ogg', 'mp3', 'm4a', 'mp4']);
const mediaMime: Record<string, string> = { txt: 'text/plain', log: 'text/plain', csv: 'text/csv', json: 'application/json',
  pdf: 'application/pdf', xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', wav: 'audio/wav', webm: 'audio/webm', ogg: 'audio/ogg',
  mp3: 'audio/mpeg', m4a: 'audio/mp4', mp4: 'video/mp4' };

function item(id: string) { return useUploadStore.getState().items.find((value) => value.id === id); }
function patch(id: string, values: Partial<UploadItem>) {
  useUploadStore.setState((state) => ({ items: state.items.map((value) => value.id === id ? { ...value, ...values } : value) }));
}
function owns(id: string, job: Job) {
  return epoch === job.epoch && item(id)?.revision === job.revision && !job.cancelled;
}
function cancelled() { return new DOMException('Upload aborted', 'AbortError'); }
function check(id: string, job: Job) { if (!owns(id, job) || job.controller.signal.aborted) throw cancelled(); }

async function abortable<T>(promise: Promise<T>, signal: AbortSignal): Promise<T> {
  if (signal.aborted) throw cancelled();
  return new Promise<T>((resolve, reject) => {
    const abort = () => { signal.removeEventListener('abort', abort); reject(cancelled()); };
    signal.addEventListener('abort', abort, { once: true });
    promise.then((value) => { signal.removeEventListener('abort', abort); resolve(value); },
      (error) => { signal.removeEventListener('abort', abort); reject(error); });
  });
}

async function limits(): Promise<UploadLimits> {
  const stored = useUploadStore.getState().limits;
  if (stored) return stored;
  if (!limitsPending) {
    const ticket = epoch;
    const controller = new AbortController(); limitsController = controller;
    limitsPending = uploadRequest<UploadLimits>('/api/uploads/limits', { signal: controller.signal }).then((value) => {
      if (!('chunk_bytes' in value) || value.chunk_bytes <= 0 || value.chunk_bytes > 750 * 1024 || value.parallel_uploads < 1) {
        throw new Error('上传限额无效。');
      }
      if (epoch === ticket) useUploadStore.setState({ limits: value });
      return value;
    }).finally(() => { if (epoch === ticket) { limitsPending = null; limitsController = null; } });
  }
  return limitsPending;
}
function validateFile(value: UploadItem, cap: UploadLimits) {
  if (!value.size || value.size > (value.kind === 'media' ? cap.media_max_bytes : cap.data_max_bytes)) {
    throw new Error(value.kind === 'media' ? '聊天附件须非空且不超过8 MiB；较大文件请选择资料上传。' : `资料文件须非空且不超过${Math.floor(cap.data_max_bytes / 1024 / 1024)} MiB。`);
  }
  if (value.kind === 'media' && !mediaMime[value.filename.toLowerCase().split('.').pop() ?? '']) throw new Error('此类型请作为资料文件上传。');
}
async function calculateSha256(blob: Blob): Promise<string> {
  if (typeof crypto !== 'undefined' && crypto.subtle) {
    try {
      const checksum = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
      return [...new Uint8Array(checksum)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
    } catch {
      return '';
    }
  }
  return '';
}
function spec(value: UploadItem): UploadCreate {
  return { session_id: value.sid, request_key: value.requestKey, filename: value.filename,
    content_type: value.contentType, size_bytes: value.size, kind: value.kind, chunk_hashes: value.hashes, sha256: value.fullSha256 ?? null };
}
async function importMapLayerFromAsset(sid: string, asset: DataAssetInfo) {
  try {
    const isVector = /\.(geojson|json|kml|gpx|shp|zip)$/i.test(asset.filename);
    const isRaster = /\.(tif|tiff|geotiff)$/i.test(asset.filename);
    if (!isVector && !isRaster) return;

    useMapStore.getState().ensure(sid);

    if (isVector) {
      const body = {
        sources: [{ kind: 'data', id: asset.id, sha256: asset.sha256 }],
        crs: null,
        override_crs: false,
        encoding: 'UTF-8',
      };
      const response = await apiRequest(`/api/map-imports/${encodeURIComponent(sid)}`, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      const result = parseVectorImport(response);
      const { format, source_crs, crs_source, transformed, topology_checked, warnings } = result;
      const data = result.data as unknown as FeatureCollection;
      const added = useMapStore.getState().addLayer(sid, {
        id: crypto.randomUUID(),
        label: asset.filename.slice(0, 100),
        data,
        sourceRefs: result.source_refs,
        visible: true,
        importInfo: { format, source_crs, crs_source, transformed, topology_checked, warnings },
      });
      if (added) {
        const centerInfo = computeGeoJsonCenterAndZoom(data);
        if (centerInfo) {
          useMapStore.getState().focus(sid, centerInfo.center[0], centerInfo.center[1], centerInfo.zoom);
        }
        useWorkbenchStore.getState().setActiveTab('map');
      }
    } else if (isRaster) {
      const queryParams = new URLSearchParams({ sha256: asset.sha256 });
      const info = await apiRequest<RasterInfo>(`/api/data-assets/${encodeURIComponent(asset.id)}/raster-info?${queryParams}`);
      const bounds = info.bounds_wgs84 && info.bounds_wgs84.length === 4
        ? (info.bounds_wgs84 as [number, number, number, number])
        : null;

      const isRgb = (info.bands?.length ?? 0) >= 3;
      let tileUrl: string;
      let mode: 'singleband' | 'rgb';
      if (isRgb) {
        mode = 'rgb';
        tileUrl = `/api/data-assets/${encodeURIComponent(asset.id)}/raster-tiles/{z}/{x}/{y}.png?${queryParams}&mode=rgb&bands=1,2,3`;
      } else {
        mode = 'singleband';
        const integerRanges: Record<string, [number, number]> = {
          uint8: [0, 255], int8: [-128, 127], uint16: [0, 65535], int16: [-32768, 32767],
          uint32: [0, 4294967295], int32: [-2147483648, 2147483647],
        };
        const firstBand = info.bands[0];
        const limits = integerRanges[firstBand?.dtype || ''] || [0, 255];
        const scale = firstBand?.scale ?? 1;
        const offset = firstBand?.offset ?? 0;
        const a = limits[0] * scale + offset;
        const b = limits[1] * scale + offset;
        const vmin = Number.isFinite(a) ? a : 0;
        const vmax = Number.isFinite(b) && b > vmin ? b : 255;
        tileUrl = `/api/data-assets/${encodeURIComponent(asset.id)}/raster-tiles/{z}/{x}/{y}.png?${queryParams}&mode=singleband&band=1&vmin=${vmin}&vmax=${vmax}&palette=viridis`;
      }

      useMapStore.getState().addRasterLayer(sid, {
        id: `raster_${asset.id}`,
        label: asset.filename.slice(0, 100),
        source: 'data',
        assetId: asset.id,
        sha256: asset.sha256,
        url: tileUrl,
        bounds: bounds ?? null,
        opacity: 1,
        visible: true,
        zIndex: 300,
        bands: info.bands.map((b) => ({ index: b.index, dtype: b.dtype })),
        mode,
      });

      if (bounds && bounds.every(Number.isFinite) && bounds[0] < bounds[2] && bounds[1] < bounds[3]) {
        const centerLat = (bounds[1] + bounds[3]) / 2;
        const centerLng = (bounds[0] + bounds[2]) / 2;
        const latSpan = Math.abs(bounds[3] - bounds[1]);
        const lngSpan = Math.abs(bounds[2] - bounds[0]);
        const maxSpan = Math.max(latSpan, lngSpan);
        let zoom = 14;
        if (maxSpan > 10) zoom = 5;
        else if (maxSpan > 5) zoom = 7;
        else if (maxSpan > 1) zoom = 9;
        else if (maxSpan > 0.2) zoom = 12;
        else if (maxSpan > 0.05) zoom = 14;
        else if (maxSpan > 0.01) zoom = 16;
        else zoom = 17;
        useMapStore.getState().focus(sid, centerLat, centerLng, zoom);
      }
      useWorkbenchStore.getState().setActiveTab('map');
    }
  } catch (err) {
    console.error('自动导入地图图层失败:', err);
  }
}
function remember(id: string, reply: UploadReply) {
  const value = item(id);
  if (!value || !('intent' in reply)) throw new Error('上传状态缺失。');
  const intent = reply.intent;
  if (intent.session_id !== value.sid || intent.filename !== value.filename || intent.size_bytes !== value.size || intent.kind !== value.kind ||
      (value.intent && intent.id !== value.intent.id)) throw new Error('上传响应身份不一致。');
  patch(id, { intent, confirmed: intent.received_bytes, sent: intent.received_bytes });
  if (intent.status !== 'completed') return false;
  if (value.kind === 'media') {
    if (!reply.attachment || reply.attachment.id !== intent.asset_id || reply.attachment.session_id !== value.sid) throw new Error('已完成上传缺少对应附件。');
    useMediaStore.getState().acceptUploaded(value.sid, reply.attachment, value.identity);
  } else if (!reply.asset || reply.asset.id !== intent.asset_id) {
    throw new Error('已完成上传缺少对应资料。');
  } else if (value.target === 'map') {
    void importMapLayerFromAsset(value.sid, reply.asset);
  } else {
    useReferenceStore.getState().add(
      value.sid,
      { kind: 'data', id: reply.asset.id, sha256: reply.asset.sha256 },
      reply.asset.filename,
      reply.asset.size_bytes
    );
  }
  patch(id, { phase: 'completed', file: null, hashes: [], asset: reply.asset, confirmed: value.size, sent: value.size, error: null });
  return true;
}
async function requestIntent(id: string, signal: AbortSignal) {
  const value = item(id)!;
  const reply = await uploadRequest<UploadReply>('/api/uploads', { method: 'POST', signal, body: JSON.stringify(spec(value)) });
  return reply;
}
async function execute(id: string, job: Job) {
  try {
    const cap = await abortable(limits(), job.controller.signal); check(id, job);
    const value = item(id)!; validateFile(value, cap);
    if (!value.file) { patch(id, { phase: 'awaiting_file' }); return; }
    const size = value.intent?.chunk_size ?? cap.chunk_bytes;
    const hashes: string[] = [];
    patch(id, { phase: value.intent ? 'checking' : 'hashing', hashed: 0, error: null });
    for (let offset = 0; offset < value.size; offset += size) {
      check(id, job);
      hashes.push(await chunkHash(value.file.slice(offset, offset + size)));
      check(id, job); patch(id, { hashed: Math.min(value.size, offset + size) });
    }
    const originalHashes = value.intent?.chunk_hashes ?? value.hashes;
    if ((value.intent && !originalHashes.length) || (originalHashes.length && JSON.stringify(hashes) !== JSON.stringify(originalHashes))) {
      throw new Error('重新选择的文件与原始分块指纹不一致，或旧上传没有完整指纹；请取消后重新上传。');
    }
    const fullSha256 = hashes.length === 1 ? hashes[0] : (await calculateSha256(value.file) || null);
    patch(id, { hashes, fullSha256 }); check(id, job);
    let reply: UploadReply;
    if (value.intent) reply = await uploadRequest<UploadReply>(`/api/uploads/${value.intent.id}`, { signal: job.controller.signal });
    else {
      patch(id, { attempted: true, phase: 'checking' });
      reply = await requestIntent(id, job.controller.signal);
    }
    check(id, job);
    if (remember(id, reply)) return;
    const intent = item(id)!.intent!;
    if (intent.status !== 'uploading') {
      patch(id, { phase: intent.status === 'expired' ? 'expired' : intent.status === 'cancelled' ? 'cancelled' : 'unknown', error: intent.error || '请核实上传状态。' });
      return;
    }
    const present = new Map(intent.parts.map((part) => [part.number, part]));
    let confirmed = intent.received_bytes;
    patch(id, { phase: 'uploading' });
    for (let number = 0; number < intent.chunk_count; number++) {
      check(id, job);
      const chunk = value.file.slice(number * size, (number + 1) * size);
      const prior = present.get(number);
      if (prior) {
        if (prior.sha256 !== hashes[number] || prior.size_bytes !== chunk.size) throw new Error('文件与已确认分块不同，请取消后重新上传。');
        continue;
      }
      // Recheck the bytes actually sent, including changes to the selected file.
      if (await chunkHash(chunk) !== hashes[number]) throw new Error('文件在上传期间发生变化，未继续发送。');
      check(id, job);
      reply = await sendUploadChunk(intent.id, number, chunk, hashes[number], job.controller.signal, (bytes) => {
        if (owns(id, job)) patch(id, { sent: Math.min(value.size, confirmed + bytes) });
      });
      check(id, job); remember(id, reply); confirmed = reply.intent.received_bytes;
    }
    check(id, job); patch(id, { phase: 'finalizing', sent: value.size });
    reply = await uploadRequest<UploadReply>(`/api/uploads/${intent.id}/finalize`, {
      method: 'POST', signal: job.controller.signal, body: '{}',
    });
    check(id, job);
    if (!remember(id, reply)) throw new Error('服务端尚未确认上传完成，请核实状态。');
  } catch (error) {
    if (!owns(id, job)) return;
    const current = item(id)!;
    const unknown = current.attempted && !(error instanceof ApiError && [400, 401, 403, 404, 413, 415, 422, 429].includes(error.status));
    patch(id, { phase: unknown ? 'unknown' : 'failed', sent: current.confirmed,
      error: error instanceof Error ? error.message : '上传未完成，请核实后重试。' });
  }
}
function pump() {
  for (const next of useUploadStore.getState().items) {
    if (jobs.size >= 2) break;
    if (next.phase !== 'queued' || jobs.has(next.id)) continue;
    const job: Job = { epoch, revision: next.revision, controller: new AbortController(), cancelled: false, done: Promise.resolve() };
    jobs.set(next.id, job);
    patch(next.id, { phase: 'checking' });
    job.done = execute(next.id, job).finally(() => {
      if (jobs.get(next.id) === job) jobs.delete(next.id);
      pump();
    });
  }
}
async function control(id: string, action: (value: UploadItem, signal: AbortSignal) => Promise<UploadReply>) {
  const value = item(id);
  if (!value) return;
  const ticket = epoch, revision = value.revision + 1;
  patch(id, { revision });
  const controller = new AbortController(); controlRequests.add(controller);
  try {
    const reply = await action(value, controller.signal);
    if (ticket !== epoch || item(id)?.revision !== revision) return;
    if (!remember(id, reply)) {
      const status = reply.intent.status;
      patch(id, { phase: status === 'expired' ? 'expired' : status === 'cancelled' ? 'cancelled' : item(id)!.file ? 'paused' : 'awaiting_file',
        error: reply.intent.error || null });
    }
  } catch (error) {
    if (ticket === epoch && item(id)?.revision === revision) patch(id, { phase: 'unknown', error: error instanceof Error ? error.message : '上传状态待核实。' });
  } finally { controlRequests.delete(controller); }
}

export function uploadIsActive(value: UploadItem): boolean {
  return ['queued', 'hashing', 'checking', 'uploading', 'finalizing', 'cancelling'].includes(value.phase);
}

export const useUploadStore = create<State>((set, get) => ({
  items: [], limits: null, error: null,
  enqueue(files, sid, mode = 'auto', target = 'chat') {
    const state = useChatStore.getState();
    if (state.userId === null || !state.sessions[sid]) { set({ error: '请先建立当前登录用户的会话。' }); return; }
    if (get().items.length + files.length > 10) { set({ error: '上传队列最多10项，请先移除已结束项目；本次文件尚未加入。' }); return; }
    const additions: UploadItem[] = files.map((file) => {
      const suffix = file.name.toLowerCase().split('.').pop() ?? '';
      const kind = mode === 'auto' ? autoMediaExtensions.has(suffix) && file.size <= 8 * 1024 * 1024 ? 'media' : 'data' : mode;
      return { id: crypto.randomUUID(), sid, identity: state.identityVersion, revision: 0, requestKey: crypto.randomUUID(),
        filename: file.name, contentType: file.type.split(';')[0].trim().toLowerCase() || mediaMime[suffix] || 'application/octet-stream',
        size: file.size, kind, file, hashes: [], attempted: false, intent: null, asset: null,
        phase: 'queued', confirmed: 0, sent: 0, hashed: 0, error: null, target, fullSha256: null };
    });
    set({ items: [...get().items, ...additions], error: null }); pump();
  },
  async load(sid) {
    const ticket = epoch, sequence = ++loading;
    set({ error: null });
    const controller = new AbortController(); controlRequests.add(controller);
    try {
      const index = await uploadRequest<UploadIndex>(`/api/uploads?session_id=${encodeURIComponent(sid)}`, { signal: controller.signal });
      if (ticket !== epoch || sequence !== loading) return;
      if (!('uploads' in index)) throw new Error('没有返回上传列表。');
      const rows = [...index.uploads].sort((a, b) => Number(!['uploading', 'finalizing'].includes(a.status)) - Number(!['uploading', 'finalizing'].includes(b.status)));
      for (const intent of rows) {
        if (intent.session_id !== sid) throw new Error('上传列表包含其他会话。');
        const existing = get().items.find((value) => value.intent?.id === intent.id);
        if (existing || ['cancelled', 'expired'].includes(intent.status)) continue;
        if (get().items.length >= 10) { set({ error: '仍有服务端上传记录未显示，请先清理队列中的已结束项目后再次恢复。' }); break; }
        const value: UploadItem = { id: crypto.randomUUID(), sid, identity: useChatStore.getState().identityVersion, revision: 0,
          requestKey: crypto.randomUUID(), filename: intent.filename, contentType: intent.content_type, size: intent.size_bytes,
          kind: intent.kind, file: null, hashes: intent.chunk_hashes, attempted: true, intent, asset: null,
          phase: 'awaiting_file', confirmed: intent.received_bytes, sent: intent.received_bytes, hashed: 0, error: null };
        set({ items: [...get().items, value] });
        if (intent.status === 'completed') await get().refresh(value.id);
        if (ticket !== epoch || sequence !== loading) return;
      }
    } catch (error) {
      if (ticket === epoch && sequence === loading) set({ error: error instanceof Error ? error.message : '无法恢复上传列表。' });
    } finally { controlRequests.delete(controller); }
  },
  reselect(id, file) {
    const value = item(id);
    if (!value || jobs.has(id) || value.phase === 'completed' || value.phase === 'cancelling') return;
    if (file.name !== value.filename || file.size !== value.size) { patch(id, { error: '请重新选择原文件；文件名或大小不一致。' }); return; }
    const restart = value.phase === 'cancelled' || value.phase === 'expired';
    patch(id, { file, revision: value.revision + 1, phase: 'queued', error: null,
      ...(restart ? { intent: null, requestKey: crypto.randomUUID(), attempted: false, hashes: [], confirmed: 0, sent: 0 } : {}) }); pump();
  },
  retry(id) {
    const value = item(id);
    if (!value || jobs.has(id) || value.phase === 'cancelling' || value.phase === 'completed') return;
    const restart = value.phase === 'cancelled' || value.phase === 'expired';
    patch(id, { revision: value.revision + 1, phase: value.file ? 'queued' : 'awaiting_file', error: null,
      ...(restart ? { intent: null, requestKey: crypto.randomUUID(), attempted: false, confirmed: 0, sent: 0 } : {}) });
    pump();
  },
  async cancel(id) {
    const value = item(id);
    if (!value || terminal.has(value.phase) || value.phase === 'cancelling') return;
    const ticket = epoch;
    patch(id, { phase: 'cancelling' });
    const job = jobs.get(id);
    if (job) { job.cancelled = true; job.controller.abort(); await job.done; }
    if (ticket !== epoch || !item(id)) return;
    if (!item(id)!.attempted && !item(id)!.intent) { patch(id, { phase: 'cancelled', error: null }); return; }
    await control(id, async (current, signal) => {
      let intent = current.intent;
      if (!intent) {
        const reply = await requestIntent(id, signal);
        if (!('intent' in reply)) throw new Error('上传身份待核实。');
        intent = reply.intent;
      }
      return uploadRequest<UploadReply>(`/api/uploads/${intent.id}`, { method: 'DELETE', signal });
    });
    if (ticket === epoch && item(id)?.phase === 'completed') {
      patch(id, { error: '取消请求到达时文件已上传完成，已保留文件，尚未自动引用。' });
    }
  },
  async refresh(id) {
    if (jobs.has(id) || item(id)?.phase === 'cancelling') return;
    if (!item(id)?.attempted && !item(id)?.intent) return;
    await control(id, async (value, signal) => value.intent
      ? uploadRequest<UploadReply>(`/api/uploads/${value.intent.id}`, { signal }) : requestIntent(id, signal));
  },
  async asData(id) {
    if (!item(id) || item(id)!.kind === 'data' || jobs.has(id)) return;
    await get().cancel(id);
    const value = item(id);
    if (!value || value.phase !== 'cancelled') return;
    patch(id, { kind: 'data', intent: null, requestKey: crypto.randomUUID(), attempted: false, confirmed: 0, sent: 0,
      revision: value.revision + 1, phase: value.file ? 'queued' : 'awaiting_file', error: null });
    pump();
  },
  remove(id) {
    const value = item(id);
    if (!value || !terminal.has(value.phase) || jobs.has(id)) return;
    set({ items: get().items.filter((value) => value.id !== id), error: null });
  },
  clearFinished() { set({ items: get().items.filter((value) => !terminal.has(value.phase) || jobs.has(value.id)), error: null }); },
  reset() {
    epoch++; loading++;
    limitsController?.abort(); limitsController = null; limitsPending = null;
    for (const job of jobs.values()) { job.cancelled = true; job.controller.abort(); }
    jobs.clear();
    for (const controller of controlRequests) controller.abort(); controlRequests.clear();
    set({ items: [], limits: null, error: null });
  },
}));

const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) useUploadStore.getState().reset();
});
const warnBeforeUnload = (event: BeforeUnloadEvent) => {
  if (useUploadStore.getState().items.some((value) => !terminal.has(value.phase) && (value.file || value.phase === 'unknown' || value.phase === 'cancelling'))) {
    event.preventDefault(); event.returnValue = '';
  }
};
window.addEventListener('beforeunload', warnBeforeUnload);
if (import.meta.hot) import.meta.hot.dispose(() => {
  unsubscribe(); window.removeEventListener('beforeunload', warnBeforeUnload); useUploadStore.getState().reset();
});
