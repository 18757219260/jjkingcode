import { create } from 'zustand';
import type { DataAssetInfo, UploadCreate, UploadIndex, UploadInfo, UploadLimits, UploadReply } from '@/generated/protocol';
import type { FeatureCollection } from 'geojson';
import { ApiError, apiRequest } from '@/lib/api';
import { chunkHash, sendUploadChunk, uploadRequest } from '@/lib/uploads';
import { parseVectorImport } from '@/lib/vectorImport';
import { parseVectorTileInfo } from '@/lib/previews';
import { RASTER_EXT_RE, VECTOR_UPLOAD_EXT_RE } from '@/lib/mapConstants';
import { computeBoundsCenterAndZoom, computeGeoJsonCenterAndZoom } from '@/lib/mapCoordinates';
import { openAssetSpatialInMap } from '@/lib/openInMap';
import { useChatStore } from './useChatStore';
import { useMediaStore } from './useMediaStore';
import { useReferenceStore } from './useReferenceStore';
import { useMapStore, wouldExceedInlineBudget } from './useMapStore';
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
  mapGroupKey?: string | null;
  mapGroupIncomplete?: boolean;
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
  refresh: (id: string, autoAttach?: boolean) => Promise<void>;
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
const autoMediaExtensions = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'wav', 'webm', 'ogg', 'mp3', 'm4a', 'mp4']);
const AUDIO_MEDIA_EXTS = new Set(['wav', 'webm', 'ogg', 'mp3', 'm4a', 'mp4']);
const MAX_AUDIO_MEDIA_BYTES = 100 * 1024 * 1024;
const MAX_NON_AUDIO_MEDIA_BYTES = 32 * 1024 * 1024;
const mediaMime: Record<string, string> = { txt: 'text/plain', log: 'text/plain', csv: 'text/csv', json: 'application/json',
  pdf: 'application/pdf', xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  xls: 'application/vnd.ms-excel',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif', bmp: 'image/bmp',
  wav: 'audio/wav', webm: 'audio/webm', ogg: 'audio/ogg',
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
        throw new Error('无法获取上传限制。');
      }
      if (epoch === ticket) useUploadStore.setState({ limits: value });
      return value;
    }).finally(() => { if (epoch === ticket) { limitsPending = null; limitsController = null; } });
  }
  return limitsPending;
}
function validateFile(value: UploadItem, cap: UploadLimits) {
  const suffix = value.filename.toLowerCase().split('.').pop() ?? '';
  const isAudio = AUDIO_MEDIA_EXTS.has(suffix) || value.contentType.startsWith('audio/') || value.contentType.startsWith('video/');
  const mediaLimit = isAudio ? cap.media_max_bytes : Math.min(cap.media_max_bytes, MAX_NON_AUDIO_MEDIA_BYTES);
  const limit = value.kind === 'media' ? mediaLimit : cap.data_max_bytes;
  if (!value.size || value.size > limit) {
    const limitMB = Math.floor(limit / 1024 / 1024);
    throw new Error(value.kind === 'media' ? `附件须非空且不超过 ${limitMB} MB；大文件请改传资料。` : `文件须非空且不超过 ${limitMB} MB。`);
  }
  if (value.kind === 'media' && !mediaMime[suffix]) throw new Error('该类型请作为资料上传。');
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
const SHP_SIDECAR_EXTS = new Set(['shp', 'shx', 'dbf', 'prj', 'cpg']);

function fileExt(filename: string): string {
  const idx = filename.lastIndexOf('.');
  return idx >= 0 ? filename.slice(idx + 1).toLowerCase() : '';
}

function fileStem(filename: string): string {
  const idx = filename.lastIndexOf('.');
  return (idx >= 0 ? filename.slice(0, idx) : filename).toLowerCase();
}

function formatMapImportError(label: string, cause: unknown): string {
  const raw = cause instanceof Error ? cause.message : '矢量图层解析失败。';
  if (/\.json$/i.test(label) && !/\.geojson$/i.test(label)) {
    return `「${label}」导入失败：${raw}（请确认该 .json 是标准 GeoJSON 矢量文件）。`;
  }
  if (/PRJ|CRS|EPSG|编码|DBF/i.test(raw)) {
    return `「${label}」导入失败：${raw}。可点击上方「指定坐标系 / 编码重导」手动选择 EPSG 或 GBK 编码。`;
  }
  return `「${label}」导入失败：${raw}`;
}

const INLINE_IMPORT_MAX_BYTES = 8 * 1024 * 1024;

function shouldFallbackToVectorTiles(cause: unknown): boolean {
  if (cause instanceof ApiError) {
    if (cause.status === 413 || cause.code === 'vector_too_large') return true;
  }
  const msg = cause instanceof Error ? cause.message : String(cause ?? '');
  return /vector_too_large|超过.*?(?:MiB|MB|要素|顶点|预算)/i.test(msg);
}

async function addTiledMapVectorSources(
  sid: string,
  body: {
    sources: Array<{ kind: 'data'; id: string; sha256: string }>;
    crs: string | null;
    override_crs: boolean;
    encoding: string;
  },
  displayLabel: string,
  assets: DataAssetInfo[],
) {
  const response = await apiRequest<unknown>(`/api/map-imports/${encodeURIComponent(sid)}/tiled`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  const info = parseVectorTileInfo(response);
  const bounds = info.bounds_wgs84 && info.bounds_wgs84.length === 4
    ? (info.bounds_wgs84 as [number, number, number, number])
    : null;
  const added = useMapStore.getState().addVectorTileLayer(sid, {
    id: `vtile_${info.tile_id}`,
    tileId: info.tile_id,
    label: displayLabel.slice(0, 100),
    tileUrl: info.tile_url,
    pointUrl: info.point_url,
    bounds,
    opacity: 1,
    visible: true,
    zIndex: 350,
    styleField: null,
    featureCount: info.feature_count,
    vertexCount: info.vertex_count,
    sourceCrs: info.source_crs ?? null,
    format: info.format,
    outlineMinZoom: info.outline_min_zoom ?? 13,
    fields: info.fields ?? [],
    sourceRefs: assets.map((asset) => ({ kind: 'data' as const, id: asset.id, sha256: asset.sha256 })),
  });
  if (added) {
    if (bounds) {
      const centerInfo = computeBoundsCenterAndZoom(bounds);
      if (centerInfo) {
        useMapStore.getState().focus(sid, centerInfo.center[0], centerInfo.center[1], centerInfo.zoom);
      }
    }
    useWorkbenchStore.getState().setActiveTab('map');
  }
}

async function importMapVectorSources(sid: string, assets: DataAssetInfo[], displayLabel: string) {
  const body = {
    sources: assets.map((asset) => ({ kind: 'data' as const, id: asset.id, sha256: asset.sha256 })),
    crs: null,
    override_crs: false,
    encoding: 'UTF-8',
  };
  try {
    useMapStore.getState().ensure(sid);
    useMapStore.getState().setError(sid, null);
    const totalBytes = assets.reduce((sum, asset) => sum + (asset.size_bytes ?? 0), 0);
    if (totalBytes > INLINE_IMPORT_MAX_BYTES) {
      await addTiledMapVectorSources(sid, body, displayLabel, assets);
      return;
    }
    const response = await apiRequest(`/api/map-imports/${encodeURIComponent(sid)}`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
    const result = parseVectorImport(response);
    const { format, source_crs, crs_source, transformed, topology_checked, warnings } = result;
    const data = result.data as unknown as FeatureCollection;
    const draft = useMapStore.getState().sessions[sid];
    if (wouldExceedInlineBudget(draft, data)) {
      await addTiledMapVectorSources(sid, body, displayLabel, assets);
      return;
    }
    const added = useMapStore.getState().addLayer(sid, {
      id: crypto.randomUUID(),
      label: displayLabel.slice(0, 100),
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
  } catch (err) {
    if (shouldFallbackToVectorTiles(err)) {
      try {
        await addTiledMapVectorSources(sid, body, displayLabel, assets);
        return;
      } catch (tileErr) {
        console.error('大规模矢量瓦片导入失败:', tileErr);
        useMapStore.getState().setError(sid, formatMapImportError(displayLabel, tileErr));
        return;
      }
    }
    console.error('自动导入地图图层失败:', err);
    useMapStore.getState().setError(sid, formatMapImportError(displayLabel, err));
  }
}

async function importMapLayerFromAsset(sid: string, asset: DataAssetInfo) {
  try {
    const isVector = VECTOR_UPLOAD_EXT_RE.test(asset.filename);
    const isRaster = RASTER_EXT_RE.test(asset.filename);
    if (!isVector && !isRaster) {
      useMapStore.getState().ensure(sid);
      useMapStore.getState().setError(
        sid,
        `「${asset.filename}」不是支持的地图格式（支持 .geojson / .json / .zip / .shp+.shx+.dbf / .kml / .gpx / .gpkg / .tif / .tiff / .geotiff）。`,
      );
      return;
    }

    useMapStore.getState().ensure(sid);

    if (isVector) {
      await importMapVectorSources(sid, [asset], asset.filename);
    } else if (isRaster) {
      await openAssetSpatialInMap({
        sid,
        source: 'data',
        assetId: asset.id,
        sha256: asset.sha256,
        filename: asset.filename,
        kindHint: 'raster',
      });
    }
  } catch (err) {
    console.error('自动导入地图图层失败:', err);
    useMapStore.getState().setError(sid, formatMapImportError(asset.filename, err));
  }
}
function remember(id: string, reply: UploadReply, autoAttach = true) {
  const value = item(id);
  if (!value || !('intent' in reply)) throw new Error('上传状态异常，请重试。');
  const intent = reply.intent;
  if (intent.session_id !== value.sid || intent.filename !== value.filename || intent.size_bytes !== value.size || intent.kind !== value.kind ||
      (value.intent && intent.id !== value.intent.id)) throw new Error('上传状态异常，请重试。');
  patch(id, { intent, confirmed: intent.received_bytes, sent: intent.received_bytes });
  if (intent.status !== 'completed') return false;
  if (value.kind === 'media') {
    if (!reply.attachment || reply.attachment.id !== intent.asset_id || reply.attachment.session_id !== value.sid) throw new Error('上传完成但未找到对应附件。');
    if (autoAttach) useMediaStore.getState().acceptUploaded(value.sid, reply.attachment, value.identity);
  } else if (!reply.asset || reply.asset.id !== intent.asset_id) {
    throw new Error('上传完成但未找到对应文件。');
  }
  patch(id, { phase: 'completed', file: null, hashes: [], asset: reply.asset ?? null, confirmed: value.size, sent: value.size, error: null });
  if (value.kind === 'data' && autoAttach && reply.asset) {
    if (value.target === 'map') {
      if (value.mapGroupKey) {
        if (!value.mapGroupIncomplete) {
          const groupItems = useUploadStore.getState().items.filter(
            (entry) => entry.mapGroupKey === value.mapGroupKey && entry.sid === value.sid,
          );
          if (groupItems.length > 0 && groupItems.every((entry) => entry.phase === 'completed' && entry.asset)) {
            const shpItem = groupItems.find((entry) => fileExt(entry.filename) === 'shp') ?? groupItems[0];
            const assets = groupItems.map((entry) => entry.asset!);
            void importMapVectorSources(value.sid, assets, shpItem.filename);
          }
        }
      } else {
        void importMapLayerFromAsset(value.sid, reply.asset);
      }
    } else {
      useReferenceStore.getState().add(
        value.sid,
        { kind: 'data', id: reply.asset.id, sha256: reply.asset.sha256 },
        reply.asset.filename,
        reply.asset.size_bytes
      );
    }
  }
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
      throw new Error('重选的文件与原文件不一致，请取消后重新上传。');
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
      patch(id, { phase: intent.status === 'expired' ? 'expired' : intent.status === 'cancelled' ? 'cancelled' : 'unknown', error: intent.error || '请检查上传状态。' });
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
        if (prior.sha256 !== hashes[number] || prior.size_bytes !== chunk.size) throw new Error('文件内容与已传部分不一致，请取消后重传。');
        continue;
      }
      // Recheck the bytes actually sent, including changes to the selected file.
      if (await chunkHash(chunk) !== hashes[number]) throw new Error('文件在上传期间被修改，已停止。');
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
    if (!remember(id, reply)) throw new Error('服务器未确认上传完成，请重试。');
  } catch (error) {
    if (!owns(id, job)) return;
    const current = item(id)!;
    const unknown = current.attempted && !(error instanceof ApiError && [400, 401, 403, 404, 413, 415, 422, 429].includes(error.status));
    const msg = error instanceof Error ? error.message : '上传未完成，请重试。';
    patch(id, { phase: unknown ? 'unknown' : 'failed', sent: current.confirmed, error: msg });
    if (current.target === 'map') {
      useMapStore.getState().ensure(current.sid);
      useMapStore.getState().setError(current.sid, `「${current.filename}」上传失败：${msg}`);
    }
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
async function control(id: string, action: (value: UploadItem, signal: AbortSignal) => Promise<UploadReply>, autoAttach = true) {
  const value = item(id);
  if (!value) return;
  const ticket = epoch, revision = value.revision + 1;
  patch(id, { revision });
  const controller = new AbortController(); controlRequests.add(controller);
  try {
    const reply = await action(value, controller.signal);
    if (ticket !== epoch || item(id)?.revision !== revision) return;
    if (!remember(id, reply, autoAttach)) {
      const status = reply.intent.status;
      patch(id, { phase: status === 'expired' ? 'expired' : status === 'cancelled' ? 'cancelled' : item(id)!.file ? 'paused' : 'awaiting_file',
        error: reply.intent.error || null });
    }
  } catch (error) {
    if (ticket === epoch && item(id)?.revision === revision) patch(id, { phase: 'unknown', error: error instanceof Error ? error.message : '上传状态未知，请检查。' });
  } finally { controlRequests.delete(controller); }
}

export function uploadIsActive(value: UploadItem): boolean {
  return ['queued', 'hashing', 'checking', 'uploading', 'finalizing', 'cancelling'].includes(value.phase);
}

export const useUploadStore = create<State>((set, get) => ({
  items: [], limits: null, error: null,
  enqueue(files, sid, mode = 'auto', target = 'chat') {
    const state = useChatStore.getState();
    if (state.userId === null || !state.sessions[sid]) { set({ error: '请先打开一个对话。' }); return; }
    if (target === 'map') {
      const remaining = get().items.filter((entry) => !(entry.target === 'map' && terminal.has(entry.phase)));
      if (remaining.length !== get().items.length) set({ items: remaining });
    }
    if (get().items.length + files.length > 10) {
      const msg = '队列最多 10 项，请先清理已完成项。';
      set({ error: msg });
      if (target === 'map') {
        useMapStore.getState().ensure(sid);
        useMapStore.getState().setError(sid, msg);
      }
      return;
    }

    const batchId = crypto.randomUUID().slice(0, 8);
    const shpStems = new Map<string, Set<string>>();
    if (target === 'map') {
      useMapStore.getState().ensure(sid);
      useMapStore.getState().setError(sid, null);
      for (const file of files) {
        const ext = fileExt(file.name);
        if (SHP_SIDECAR_EXTS.has(ext)) {
          const stem = fileStem(file.name);
          const setForStem = shpStems.get(stem) ?? new Set<string>();
          setForStem.add(ext);
          shpStems.set(stem, setForStem);
        }
      }
      const missingNotices: string[] = [];
      for (const [stem, exts] of shpStems.entries()) {
        const missing = (['shp', 'shx', 'dbf'] as const).filter((req) => !exts.has(req));
        if (missing.length > 0) {
          missingNotices.push(
            `「${stem}」缺少配套文件（.${missing.join('、.')}）。请打包为 .zip，或同时多选同名 .shp/.shx/.dbf，也可在图层管理高级导入中组合。`,
          );
        }
      }
      if (missingNotices.length > 0) {
        useMapStore.getState().setError(sid, missingNotices.join(' '));
      }
    }

    const additions: UploadItem[] = files.map((file) => {
      const suffix = fileExt(file.name);
      const isAudioAuto = AUDIO_MEDIA_EXTS.has(suffix) || file.type.startsWith('audio/') || file.type.startsWith('video/');
      const autoLimit = isAudioAuto ? MAX_AUDIO_MEDIA_BYTES : MAX_NON_AUDIO_MEDIA_BYTES;
      const kind = mode === 'auto' ? autoMediaExtensions.has(suffix) && file.size <= autoLimit ? 'media' : 'data' : mode;
      const isShpSidecar = target === 'map' && SHP_SIDECAR_EXTS.has(suffix);
      const stem = isShpSidecar ? fileStem(file.name) : '';
      const exts = isShpSidecar ? shpStems.get(stem) : undefined;
      const incompleteShp = Boolean(isShpSidecar && exts && (['shp', 'shx', 'dbf'].some((req) => !exts.has(req))));
      return { id: crypto.randomUUID(), sid, identity: state.identityVersion, revision: 0, requestKey: crypto.randomUUID(),
        filename: file.name, contentType: file.type.split(';')[0].trim().toLowerCase() || mediaMime[suffix] || 'application/octet-stream',
        size: file.size, kind, file, hashes: [], attempted: false, intent: null, asset: null,
        phase: 'queued', confirmed: 0, sent: 0, hashed: 0, error: null, target, fullSha256: null,
        mapGroupKey: isShpSidecar ? `shp:${batchId}:${stem}` : null,
        mapGroupIncomplete: incompleteShp };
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
      if (!('uploads' in index)) throw new Error('未能读取上传记录。');
      const rows = [...index.uploads].sort((a, b) => Number(!['uploading', 'finalizing'].includes(a.status)) - Number(!['uploading', 'finalizing'].includes(b.status)));
      for (const intent of rows) {
        if (intent.session_id !== sid) throw new Error('上传记录不属于当前对话。');
        const existing = get().items.find((value) => value.intent?.id === intent.id);
        if (existing || ['cancelled', 'expired'].includes(intent.status)) continue;
        if (get().items.length >= 10) { set({ error: '队列已满（最多 10 项），请清理已完成项后再恢复。' }); break; }
        const value: UploadItem = { id: crypto.randomUUID(), sid, identity: useChatStore.getState().identityVersion, revision: 0,
          requestKey: crypto.randomUUID(), filename: intent.filename, contentType: intent.content_type, size: intent.size_bytes,
          kind: intent.kind, file: null, hashes: intent.chunk_hashes, attempted: true, intent, asset: null,
          phase: 'awaiting_file', confirmed: intent.received_bytes, sent: intent.received_bytes, hashed: 0, error: null };
        set({ items: [...get().items, value] });
        if (intent.status === 'completed') await get().refresh(value.id, false);
        if (ticket !== epoch || sequence !== loading) return;
      }
    } catch (error) {
      if (ticket === epoch && sequence === loading) set({ error: error instanceof Error ? error.message : '无法恢复上传记录。' });
    } finally { controlRequests.delete(controller); }
  },
  reselect(id, file) {
    const value = item(id);
    if (!value || jobs.has(id) || value.phase === 'completed' || value.phase === 'cancelling') return;
    if (file.name !== value.filename || file.size !== value.size) { patch(id, { error: '重选的文件名称或大小与原文件不符。' }); return; }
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
        if (!('intent' in reply)) throw new Error('无法确认上传记录。');
        intent = reply.intent;
      }
      return uploadRequest<UploadReply>(`/api/uploads/${intent.id}`, { method: 'DELETE', signal });
    });
    if (ticket === epoch && item(id)?.phase === 'completed') {
      patch(id, { error: '取消前文件已上传完成并保留，尚未引用。' });
    }
  },
  async refresh(id, autoAttach = true) {
    if (jobs.has(id) || item(id)?.phase === 'cancelling') return;
    if (!item(id)?.attempted && !item(id)?.intent) return;
    await control(id, async (value, signal) => value.intent
      ? uploadRequest<UploadReply>(`/api/uploads/${value.intent.id}`, { signal }) : requestIntent(id, signal), autoAttach);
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
