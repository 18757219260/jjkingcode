import type { Feature, FeatureCollection } from 'geojson';
import type { FileReference, RasterInfo, VectorTileInfo } from '@/generated/protocol';
import type { ProjectFileDocument } from '@/types/project';
import { apiRequest } from './api';
import { RASTER_EXT_RE, TEMPORAL_RASTER_EXT_RE, VECTOR_PREVIEW_EXT_RE } from './mapConstants';
import { computeBoundsCenterAndZoom, computeGeoJsonCenterAndZoom } from './mapCoordinates';
import { parsePreview, parseVectorTileInfo } from './previews';
import {
  buildRasterLayerUrl,
  defaultBandRange,
  inferDefaultRgbBands,
  inferDefaultRgbFixedRange,
  inferDefaultRgbStretch,
  inferDefaultSinglebandPalette,
  type RasterPalette,
  type RgbStretchMode,
} from './vectorStyling';
import { useChatStore } from '@/store/useChatStore';
import { useMapStore, wouldExceedInlineBudget } from '@/store/useMapStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';

export function isRasterFilename(name: string): boolean {
  return RASTER_EXT_RE.test(name);
}

export function isTemporalRasterFilename(name: string): boolean {
  return TEMPORAL_RASTER_EXT_RE.test(name);
}

export function isGdbDirectoryName(name: string): boolean {
  return /\.gdb$/i.test(name);
}

export function isVectorFilename(name: string): boolean {
  return VECTOR_PREVIEW_EXT_RE.test(name) || /\.zip$/i.test(name);
}

export function isSpatialFilename(name: string): boolean {
  return isRasterFilename(name) || isTemporalRasterFilename(name) || VECTOR_PREVIEW_EXT_RE.test(name);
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
): {
  tileUrl: string;
  tileUrlBase: string;
  pointUrl: string;
  zonalUrl: string;
  infoUrlBase: string;
  overviewStatusUrl: string | null;
  mode: 'singleband' | 'rgb';
  bounds: [number, number, number, number] | null;
  band: number;
  vmin: number;
  vmax: number;
  palette: RasterPalette;
  rgbBands: [number, number, number];
  rgbStretch: RgbStretchMode;
  rgbClip: string;
  rgbVmin: number;
  rgbVmax: number;
  variable: string | null;
  timeIndex: number;
} {
  const tileUrlBase = `${baseUrl}/raster-tiles/{z}/{x}/{y}.png?${qs}`;
  const pointQs = new URLSearchParams(qs);
  const variable = info.temporal?.selected_variable ?? null;
  const timeIndex = info.temporal?.time_index ?? 0;
  if (variable) {
    pointQs.set('variable', variable);
    pointQs.set('time_index', String(timeIndex));
  }
  const pointUrl = `${baseUrl}/raster-point?${pointQs}`;
  const zonalUrl = `${baseUrl}/raster-zonal?${qs}`;
  const infoUrlBase = `${baseUrl}/raster-info?${qs}`;
  let overviewStatusUrl: string | null = null;
  if (info.crs && (info.pixel_count ?? 0) > 4_000_000 && !info.temporal) {
    if (baseUrl.startsWith('/api/projects/')) {
      const pathParam = qs.get('path');
      if (pathParam) {
        overviewStatusUrl = `${baseUrl}/raster-overview-status?${new URLSearchParams({ path: pathParam })}`;
      }
    } else {
      const shaParam = qs.get('sha256') || info.sha256;
      if (shaParam) {
        overviewStatusUrl = `${baseUrl}/raster-overview-status?${new URLSearchParams({ sha256: shaParam })}`;
      }
    }
  }
  const bounds = info.bounds_wgs84 && info.bounds_wgs84.length === 4
    ? (info.bounds_wgs84 as [number, number, number, number])
    : null;
  const firstBand = info.bands.find((b) => (b.valid_pixels ?? 1) > 0) ?? info.bands[0];
  const [vmin, vmax] = defaultBandRange(firstBand);
  const bandIndex = firstBand?.index ?? 1;
  const explicitRgb = inferDefaultRgbBands(info.bands);
  const rgbBands: [number, number, number] = explicitRgb ?? [1, 2, 3];
  const rgbStretch = inferDefaultRgbStretch(info.bands, rgbBands);
  const rgbClip = '2,98';
  const [rgbVmin, rgbVmax] = inferDefaultRgbFixedRange(info.bands, rgbBands);
  const palette = inferDefaultSinglebandPalette(info);
  const isRgb = Boolean(explicitRgb);
  if (isRgb) {
    return {
      mode: 'rgb',
      tileUrl: buildRasterLayerUrl(tileUrlBase, {
        mode: 'rgb',
        rgbBands,
        rgbStretch,
        rgbClip,
        rgbVmin,
        rgbVmax,
        variable,
        timeIndex,
      }),
      tileUrlBase,
      pointUrl,
      zonalUrl,
      infoUrlBase,
      overviewStatusUrl,
      bounds,
      band: bandIndex,
      vmin,
      vmax,
      palette,
      rgbBands,
      rgbStretch,
      rgbClip,
      rgbVmin,
      rgbVmax,
      variable,
      timeIndex,
    };
  }
  return {
    mode: 'singleband',
    tileUrl: buildRasterLayerUrl(tileUrlBase, {
      mode: 'singleband',
      band: bandIndex,
      vmin,
      vmax,
      palette,
      variable,
      timeIndex,
    }),
    tileUrlBase,
    pointUrl,
    zonalUrl,
    infoUrlBase,
    overviewStatusUrl,
    bounds,
    band: bandIndex,
    vmin,
    vmax,
    palette,
    rgbBands,
    rgbStretch,
    rgbClip,
    rgbVmin,
    rgbVmax,
    variable,
    timeIndex,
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
  const spec = buildRasterTileSpec(baseUrl, qs, info);
  useMapStore.getState().addRasterLayer(sid, {
    id,
    label: label.slice(0, 100),
    source,
    assetId,
    sha256,
    url: spec.tileUrl,
    tileUrlBase: spec.tileUrlBase,
    pointUrl: spec.pointUrl,
    zonalUrl: spec.zonalUrl,
    infoUrlBase: spec.infoUrlBase,
    overviewStatusUrl: spec.overviewStatusUrl,
    bounds: spec.bounds,
    opacity: 1,
    visible: true,
    zIndex: 300,
    bands: info.bands.map((b) => ({ index: b.index, dtype: b.dtype })),
    bandDetails: info.bands,
    mode: spec.mode,
    band: spec.band,
    vmin: spec.vmin,
    vmax: spec.vmax,
    palette: spec.palette,
    rgbBands: spec.rgbBands,
    rgbStretch: spec.rgbStretch,
    rgbClip: spec.rgbClip,
    rgbVmin: spec.rgbVmin,
    rgbVmax: spec.rgbVmax,
    temporal: info.temporal ?? null,
    variable: spec.variable,
    timeIndex: spec.timeIndex,
  });
  if (spec.bounds) {
    const focused = computeBoundsCenterAndZoom(spec.bounds);
    if (focused) {
      useMapStore.getState().focus(sid, focused.center[0], focused.center[1], focused.zoom);
    }
  }
  useWorkbenchStore.getState().setActiveTab('map');
}

function addVectorCollectionToMap(
  sid: string,
  label: string,
  data: FeatureCollection,
  sourceRefs: FileReference[],
) {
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

function addVectorTileToMap(
  sid: string,
  id: string,
  label: string,
  info: VectorTileInfo,
  sourceRefs: FileReference[] = [],
) {
  const bounds = info.bounds_wgs84 && info.bounds_wgs84.length === 4
    ? (info.bounds_wgs84 as [number, number, number, number])
    : null;
  useMapStore.getState().addVectorTileLayer(sid, {
    id,
    tileId: info.tile_id,
    label: label.slice(0, 100),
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
    defaultLabelField: info.default_label_field ?? null,
    labelMinZoom: info.label_min_zoom ?? 13,
    labelField: null,
    fields: info.fields ?? [],
    sourceRefs,
  });
  if (bounds) {
    const focused = computeBoundsCenterAndZoom(bounds);
    if (focused) {
      useMapStore.getState().focus(sid, focused.center[0], focused.center[1], focused.zoom);
    }
  }
  useWorkbenchStore.getState().setActiveTab('map');
}

async function addVectorCollectionOrTiledToMap(
  sid: string,
  tiledLayerId: string,
  label: string,
  rawData: unknown,
  sourceRefs: FileReference[],
  fetchTiledInfo: () => Promise<VectorTileInfo>,
) {
  const data = normalizeCollection(rawData);
  const draft = useMapStore.getState().sessions[sid];
  if (wouldExceedInlineBudget(draft, data)) {
    const info = await fetchTiledInfo();
    addVectorTileToMap(sid, tiledLayerId, label, info, sourceRefs);
    return;
  }
  addVectorCollectionToMap(sid, label, data, sourceRefs);
}

export async function openProjectSpatialInMap(
  projectId: string,
  path: string,
  filename: string,
  existingDoc?: Pick<ProjectFileDocument, 'kind' | 'sha256' | 'data' | 'vector_tile' | 'raster_capable'> | null,
): Promise<void> {
  const sid = await resolveSessionId();
  if (!sid) return;

  const tiledLayerId = `vtile_project_${projectId}_${path}`;
  const fetchProjectVectorInfo = async () =>
    parseVectorTileInfo(
      await apiRequest<unknown>(`/api/projects/${encodeURIComponent(projectId)}/vector-info?path=${encodeURIComponent(path)}`),
    );

  if (existingDoc?.kind === 'vector_tiles' && existingDoc.vector_tile) {
    addVectorTileToMap(sid, tiledLayerId, filename, existingDoc.vector_tile);
    return;
  }

  if (existingDoc?.kind === 'geojson' && existingDoc.data) {
    await addVectorCollectionOrTiledToMap(sid, tiledLayerId, filename, existingDoc.data, [], fetchProjectVectorInfo);
    return;
  }

  if (
    existingDoc?.kind === 'raster' ||
    existingDoc?.raster_capable ||
    isRasterFilename(filename) ||
    isTemporalRasterFilename(filename)
  ) {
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

  if (isVectorFilename(filename) || /\.parquet$/i.test(filename)) {
    const doc = await apiRequest<ProjectFileDocument>(
      `/api/projects/${encodeURIComponent(projectId)}/file?path=${encodeURIComponent(path)}`,
    );
    if (doc.kind === 'vector_tiles' && doc.vector_tile) {
      addVectorTileToMap(sid, tiledLayerId, doc.name || filename, doc.vector_tile);
      return;
    }
    if (doc.kind === 'geojson' && doc.data) {
      await addVectorCollectionOrTiledToMap(sid, tiledLayerId, doc.name || filename, doc.data, [], fetchProjectVectorInfo);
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
  kindHint?: 'raster' | 'geojson' | 'vector_tiles';
  existingGeoJson?: unknown;
  existingVectorTile?: VectorTileInfo;
}): Promise<void> {
  const sid = await resolveSessionId(params.sid);
  if (!sid) return;

  const base = params.source === 'artifact'
    ? `/api/artifacts/${encodeURIComponent(params.assetId)}`
    : `/api/data-assets/${encodeURIComponent(params.assetId)}`;
  const qs = new URLSearchParams({ sha256: params.sha256 });
  const sourceRefs: FileReference[] = [{ kind: params.source, id: params.assetId, sha256: params.sha256 }];
  const tiledLayerId = `vtile_${params.source}_${params.assetId}`;
  const fetchAssetVectorInfo = async () =>
    parseVectorTileInfo(await apiRequest<unknown>(`${base}/vector-info?${qs}`));

  if (params.kindHint === 'raster' || (!params.kindHint && (isRasterFilename(params.filename) || isTemporalRasterFilename(params.filename)))) {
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

  if (params.kindHint === 'vector_tiles') {
    const info = params.existingVectorTile ?? (await fetchAssetVectorInfo());
    addVectorTileToMap(sid, tiledLayerId, params.filename, info, sourceRefs);
    return;
  }

  if (params.existingGeoJson) {
    await addVectorCollectionOrTiledToMap(sid, tiledLayerId, params.filename, params.existingGeoJson, sourceRefs, fetchAssetVectorInfo);
    return;
  }

  const rawPreview = await apiRequest<unknown>(`${base}/preview?${qs}`);
  const preview = parsePreview(rawPreview);
  if (preview.kind === 'vector_tiles') {
    addVectorTileToMap(sid, tiledLayerId, params.filename, preview.info, [
      { kind: params.source, id: params.assetId, sha256: preview.asset.sha256 },
    ]);
    return;
  }
  if (preview.kind === 'geojson') {
    await addVectorCollectionOrTiledToMap(
      sid,
      tiledLayerId,
      params.filename,
      preview.data,
      [{ kind: params.source, id: params.assetId, sha256: preview.asset.sha256 }],
      fetchAssetVectorInfo,
    );
    return;
  }
  throw new Error(preview.reason || '该矢量文件暂无法直接打开到地图。');
}
