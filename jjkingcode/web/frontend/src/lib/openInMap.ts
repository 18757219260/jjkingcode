import type { Feature, FeatureCollection } from 'geojson';
import type { FileReference, RasterInfo } from '@/generated/protocol';
import type { ProjectFileDocument } from '@/types/project';
import { apiRequest } from './api';
import { RASTER_EXT_RE, VECTOR_PREVIEW_EXT_RE } from './mapConstants';
import { computeBoundsCenterAndZoom, computeGeoJsonCenterAndZoom } from './mapCoordinates';
import { parsePreview } from './previews';
import { useChatStore } from '@/store/useChatStore';
import { useMapStore } from '@/store/useMapStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';

export function isRasterFilename(name: string): boolean {
  return RASTER_EXT_RE.test(name);
}

export function isVectorFilename(name: string): boolean {
  return VECTOR_PREVIEW_EXT_RE.test(name);
}

export function isSpatialFilename(name: string): boolean {
  return isRasterFilename(name) || isVectorFilename(name);
}

async function resolveSessionId(preferredSid?: string | null): Promise<string | null> {
  const chat = useChatStore.getState();
  let sid = preferredSid ?? chat.activeSessionId;
  if (!sid) {
    sid = await chat.ensureSession();
  }
  if (!sid) return null;
  useMapStore.getState().ensure(sid);
  return sid;
}

function normalizeCollection(rawData: unknown): FeatureCollection {
  const raw = rawData as Record<string, unknown> | null | undefined;
  if (raw?.type === 'FeatureCollection') {
    return rawData as FeatureCollection;
  }
  if (raw?.type === 'Feature') {
    return { type: 'FeatureCollection', features: [rawData as Feature] };
  }
  return { type: 'FeatureCollection', features: [] };
}

function buildRasterTileSpec(
  baseUrl: string,
  qs: URLSearchParams,
  info: RasterInfo,
): { tileUrl: string; mode: 'singleband' | 'rgb'; bounds: [number, number, number, number] | null } {
  const bounds = info.bounds_wgs84 && info.bounds_wgs84.length === 4
    ? (info.bounds_wgs84 as [number, number, number, number])
    : null;
  const isRgb = (info.bands?.length ?? 0) >= 3 && info.bands.slice(0, 3).every((b) => (b.valid_pixels ?? 1) > 0);
  if (isRgb) {
    return {
      mode: 'rgb',
      tileUrl: `${baseUrl}/raster-tiles/{z}/{x}/{y}.png?${qs}&mode=rgb&bands=1,2,3`,
      bounds,
    };
  }
  const integerRanges: Record<string, [number, number]> = {
    uint8: [0, 255],
    int8: [-128, 127],
    uint16: [0, 65535],
    int16: [-32768, 32767],
    uint32: [0, 4294967295],
    int32: [-2147483648, 2147483647],
  };
  const firstBand = info.bands.find((b) => (b.valid_pixels ?? 1) > 0) ?? info.bands[0];
  let vmin = 0;
  let vmax = 1;
  if (
    firstBand?.p2 != null &&
    firstBand?.p98 != null &&
    Number.isFinite(firstBand.p2) &&
    Number.isFinite(firstBand.p98) &&
    firstBand.p2 < firstBand.p98
  ) {
    vmin = firstBand.p2;
    vmax = firstBand.p98;
  } else if (
    firstBand?.min_value != null &&
    firstBand?.max_value != null &&
    Number.isFinite(firstBand.min_value) &&
    Number.isFinite(firstBand.max_value)
  ) {
    vmin = firstBand.min_value < firstBand.max_value ? firstBand.min_value : firstBand.min_value - 1;
    vmax = firstBand.min_value < firstBand.max_value ? firstBand.max_value : firstBand.max_value + 1;
  } else if (firstBand && integerRanges[firstBand.dtype]) {
    const limits = integerRanges[firstBand.dtype];
    const scale = firstBand.scale ?? 1;
    const offset = firstBand.offset ?? 0;
    const a = limits[0] * scale + offset;
    const b = limits[1] * scale + offset;
    if (Number.isFinite(a) && Number.isFinite(b) && b > a) {
      vmin = a;
      vmax = b;
    }
  }
  const bandIndex = firstBand?.index ?? 1;
  return {
    mode: 'singleband',
    tileUrl: `${baseUrl}/raster-tiles/{z}/{x}/{y}.png?${qs}&mode=singleband&band=${bandIndex}&vmin=${vmin}&vmax=${vmax}&palette=viridis`,
    bounds,
  };
}

function addRasterToMap(
  sid: string,
  id: string,
  label: string,
  source: 'artifact' | 'data',
  assetId: string,
  sha256: string,
  baseUrl: string,
  qs: URLSearchParams,
  info: RasterInfo,
) {
  const { tileUrl, mode, bounds } = buildRasterTileSpec(baseUrl, qs, info);
  useMapStore.getState().addRasterLayer(sid, {
    id,
    label: label.slice(0, 100),
    source,
    assetId,
    sha256,
    url: tileUrl,
    bounds,
    opacity: 1,
    visible: true,
    zIndex: 300,
    bands: info.bands.map((b) => ({ index: b.index, dtype: b.dtype })),
    mode,
  });
  if (bounds) {
    const focused = computeBoundsCenterAndZoom(bounds);
    if (focused) {
      useMapStore.getState().focus(sid, focused.center[0], focused.center[1], focused.zoom);
    }
  }
  useWorkbenchStore.getState().setActiveTab('map');
}

function addVectorCollectionToMap(
  sid: string,
  label: string,
  rawData: unknown,
  sourceRefs: FileReference[],
) {
  const data = normalizeCollection(rawData);
  const added = useMapStore.getState().addLayer(sid, {
    id: crypto.randomUUID(),
    label: label.slice(0, 100),
    data,
    sourceRefs,
    visible: true,
  });
  if (!added) {
    throw new Error(useMapStore.getState().sessions[sid]?.error ?? '无法加入地图，可能已达到图层上限。');
  }
  const centerInfo = computeGeoJsonCenterAndZoom(data);
  if (centerInfo) {
    useMapStore.getState().focus(sid, centerInfo.center[0], centerInfo.center[1], centerInfo.zoom);
  }
  useWorkbenchStore.getState().setActiveTab('map');
}

export async function openProjectSpatialInMap(
  projectId: string,
  path: string,
  filename: string,
  existingDoc?: Pick<ProjectFileDocument, 'kind' | 'sha256' | 'data'> | null,
): Promise<void> {
  const sid = await resolveSessionId();
  if (!sid) return;

  if (existingDoc?.kind === 'geojson' && existingDoc.data) {
    addVectorCollectionToMap(sid, filename, existingDoc.data, []);
    return;
  }

  if (existingDoc?.kind === 'raster' || isRasterFilename(filename)) {
    const base = `/api/projects/${encodeURIComponent(projectId)}`;
    const info = await apiRequest<RasterInfo>(`${base}/raster-info?path=${encodeURIComponent(path)}`);
    const resolvedSha = existingDoc?.sha256 || info.sha256;
    const qs = new URLSearchParams({ path, sha256: resolvedSha });
    addRasterToMap(
      sid,
      `raster_project_${projectId}_${path}`,
      filename,
      'data',
      projectId,
      resolvedSha,
      base,
      qs,
      info,
    );
    return;
  }

  if (isVectorFilename(filename)) {
    const doc = await apiRequest<ProjectFileDocument>(
      `/api/projects/${encodeURIComponent(projectId)}/file?path=${encodeURIComponent(path)}`,
    );
    if (doc.kind === 'geojson' && doc.data) {
      addVectorCollectionToMap(sid, doc.name || filename, doc.data, []);
      return;
    }
    throw new Error(doc.reason || '该矢量文件暂无法直接打开到地图。');
  }
}

export async function openAssetSpatialInMap(params: {
  sid?: string | null;
  source: 'artifact' | 'data';
  assetId: string;
  sha256: string;
  filename: string;
  kindHint?: 'raster' | 'geojson';
  existingGeoJson?: unknown;
}): Promise<void> {
  const sid = await resolveSessionId(params.sid);
  if (!sid) return;

  const base = params.source === 'artifact'
    ? `/api/artifacts/${encodeURIComponent(params.assetId)}`
    : `/api/data-assets/${encodeURIComponent(params.assetId)}`;
  const qs = new URLSearchParams({ sha256: params.sha256 });

  if (params.kindHint === 'raster' || (!params.kindHint && isRasterFilename(params.filename))) {
    const info = await apiRequest<RasterInfo>(`${base}/raster-info?${qs}`);
    addRasterToMap(
      sid,
      `raster_${params.assetId}`,
      params.filename,
      params.source,
      params.assetId,
      params.sha256,
      base,
      qs,
      info,
    );
    return;
  }

  if (params.existingGeoJson) {
    addVectorCollectionToMap(sid, params.filename, params.existingGeoJson, [
      { kind: params.source, id: params.assetId, sha256: params.sha256 },
    ]);
    return;
  }

  const rawPreview = await apiRequest<unknown>(`${base}/preview?${qs}`);
  const preview = parsePreview(rawPreview);
  if (preview.kind === 'geojson') {
    addVectorCollectionToMap(sid, params.filename, preview.data, [
      { kind: params.source, id: params.assetId, sha256: preview.asset.sha256 },
    ]);
    return;
  }
  throw new Error(preview.reason || '该矢量文件暂无法直接打开到地图。');
}
