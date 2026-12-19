import type { Feature, FeatureCollection } from 'geojson';
import type { VectorFieldInfo } from '@/generated/protocol';

export const LAYER_COLOR_PALETTE = [
  '#2563eb',
  '#059669',
  '#d97706',
  '#7c3aed',
  '#db2777',
  '#0891b2',
  '#65a30d',
  '#ea580c',
  '#4f46e5',
  '#0d9488',
  '#e11d48',
  '#0284c7',
] as const;

export const NUMERIC_COLOR_RAMP = [
  '#bae6fd',
  '#60a5fa',
  '#2563eb',
  '#1d4ed8',
  '#1e3a8a',
] as const;

const INTERNAL_PROPERTY_KEYS = new Set([
  'origin',
  'plot_id',
  'geometry_id',
  'plot_name',
  'approximate',
  'area_mu',
  'parcel_uid',
  'version_id',
  'version_no',
  'revision_no',
  'base_survey_version_id',
  'coord_source_grade',
  'qa_flag',
  'membership_role',
  'has_survey_base',
  'geom_sha256',
  'rtree_id',
  'geom_area_m2',
  'geom_area_mu',
  'bbox',
  'lifecycle_status',
  'source_dataset',
  'source_fid',
  'drift_from_base_m',
  'change_source',
  'path',
  'vertex_count',
  'centroid',
  '__mapKey',
  '__layerId',
  '__tileHighlight',
]);

export function pickDistinctLayerColor(existingColors: readonly (string | undefined | null)[]): string {
  const used = new Set(existingColors.filter((c): c is string => Boolean(c)).map((c) => c.toLowerCase()));
  for (const hex of LAYER_COLOR_PALETTE) {
    if (!used.has(hex.toLowerCase())) return hex;
  }
  return LAYER_COLOR_PALETTE[existingColors.length % LAYER_COLOR_PALETTE.length];
}

export function resolveLayerColor(layers: readonly { id: string; color?: string }[], layerId: string): string {
  const used: Array<string | undefined | null> = [];
  for (const item of layers) {
    if (item.id === layerId) {
      return item.color || pickDistinctLayerColor(used);
    }
    used.push(item.color || pickDistinctLayerColor(used));
  }
  return LAYER_COLOR_PALETTE[0];
}

export function extractLayerFields(fcOrFeatures: FeatureCollection | Feature[]): VectorFieldInfo[] {
  const features = Array.isArray(fcOrFeatures) ? fcOrFeatures : (fcOrFeatures?.features ?? []);
  if (!features.length) return [];

  const keys: string[] = [];
  const seenKeys = new Set<string>();
  for (const f of features.slice(0, 200)) {
    const props = f.properties;
    if (!props || typeof props !== 'object') continue;
    for (const k of Object.keys(props)) {
      if (k.startsWith('_') || INTERNAL_PROPERTY_KEYS.has(k) || seenKeys.has(k)) continue;
      seenKeys.add(k);
      keys.push(k);
      if (keys.length >= 40) break;
    }
    if (keys.length >= 40) break;
  }

  const out: VectorFieldInfo[] = [];
  for (const name of keys) {
    const counts = new Map<string, number>();
    const nums: number[] = [];
    let totalNonNull = 0;

    for (const f of features) {
      const val = f.properties?.[name];
      if (val === undefined || val === null || val === '') continue;
      totalNonNull += 1;
      if (typeof val === 'number' && Number.isFinite(val)) {
        nums.push(val);
      } else if (typeof val === 'string') {
        const parsed = Number(val);
        if (val.trim() !== '' && Number.isFinite(parsed)) nums.push(parsed);
      }
      if (counts.size <= 12) {
        const keyStr = String(val).trim();
        if (keyStr) counts.set(keyStr, (counts.get(keyStr) ?? 0) + 1);
      }
    }

    if (totalNonNull === 0) continue;
    const isNumeric = nums.length >= Math.max(2, Math.floor(totalNonNull * 0.8));
    if (counts.size >= 1 && counts.size <= 12 && !(isNumeric && counts.size > 6)) {
      const ordered = [...counts.entries()].sort((a, b) => b[1] - a[1]);
      out.push({
        name,
        kind: 'categorical',
        distinct_count: ordered.length,
        legend: ordered.map(([label, count], idx) => ({
          label,
          color: LAYER_COLOR_PALETTE[idx % LAYER_COLOR_PALETTE.length],
          count,
        })),
      });
      continue;
    }

    if (isNumeric) {
      const sorted = [...nums].sort((a, b) => a - b);
      const vmin = sorted[0];
      const vmax = sorted[sorted.length - 1];
      if (vmax > vmin) {
        const breaks = [0, 0.2, 0.4, 0.6, 0.8, 1.0].map((q) => {
          const idx = Math.min(sorted.length - 1, Math.floor(q * (sorted.length - 1)));
          return sorted[idx];
        });
        out.push({
          name,
          kind: 'numeric',
          distinct_count: counts.size > 12 ? 13 : counts.size,
          legend: NUMERIC_COLOR_RAMP.map((color, idx) => {
            const lo = breaks[idx];
            const hi = breaks[idx + 1];
            return {
              label: `${Number(lo.toPrecision(4))} ~ ${Number(hi.toPrecision(4))}`,
              color,
              min_value: lo,
              max_value: hi,
            };
          }),
        });
      }
    }
  }
  return out;
}

export function computeFeatureChoroplethColor(
  feature: Feature | undefined,
  fieldInfo: VectorFieldInfo | undefined,
  fallbackColor: string,
): string {
  const legend = fieldInfo?.legend ?? [];
  if (!feature || !fieldInfo || legend.length === 0) return fallbackColor;
  const raw = feature.properties?.[fieldInfo.name];
  if (raw === undefined || raw === null || raw === '') return '#94a3b8';

  if (fieldInfo.kind === 'categorical') {
    const key = String(raw).trim();
    const hit = legend.find((item) => item.label === key);
    return hit?.color ?? '#94a3b8';
  }

  if (fieldInfo.kind === 'numeric') {
    const num = typeof raw === 'number' ? raw : Number(raw);
    if (!Number.isFinite(num)) return '#94a3b8';
    for (let i = 0; i < legend.length; i += 1) {
      const item = legend[i];
      const lo = item.min_value ?? -Infinity;
      const hi = item.max_value ?? Infinity;
      if ((i === legend.length - 1 && num <= hi) || (num >= lo && num <= hi)) {
        return item.color;
      }
    }
    return num > (legend[legend.length - 1]?.max_value ?? Infinity)
      ? legend[legend.length - 1].color
      : legend[0].color;
  }

  return fallbackColor;
}

export function buildVectorTileUrl(
  tileUrl: string,
  opts: {
    color: string;
    styleField?: string | null;
    filterField?: string | null;
    filterValue?: string | null;
    labelField?: string | null;
    labelMinZoom?: number;
    reload?: string | null;
  },
): string {
  const qs = new URLSearchParams({ color: opts.color });
  if (opts.styleField) qs.set('style_field', opts.styleField);
  if (opts.filterField && opts.filterValue !== undefined && opts.filterValue !== null && opts.filterValue !== '') {
    qs.set('filter_field', opts.filterField);
    qs.set('filter_value', opts.filterValue);
  }
  if (opts.labelField) {
    qs.set('label_field', opts.labelField);
    if (typeof opts.labelMinZoom === 'number' && Number.isFinite(opts.labelMinZoom)) {
      qs.set('label_min_zoom', String(opts.labelMinZoom));
    }
  }
  if (opts.reload) qs.set('reload', opts.reload);
  return `${tileUrl}${tileUrl.includes('?') ? '&' : '?'}${qs.toString()}`;
}

export type RasterPalette = 'viridis' | 'RdYlGn' | 'terrain' | 'hot' | 'gray';
export type RgbStretchMode = 'native' | 'per_channel' | 'shared' | 'fixed';

export function inferDefaultSinglebandPalette(info: {
  driver?: string | null;
  filename?: string | null;
}): RasterPalette {
  const driver = (info.driver ?? '').trim();
  if (driver === 'USGSDEM' || driver === 'SRTMHGT' || driver === 'AAIGrid') {
    return 'terrain';
  }
  if (/\.(dem|hgt|asc)$/i.test(info.filename ?? '')) {
    return 'terrain';
  }
  return 'viridis';
}

export const RGB_STRETCH_OPTIONS: ReadonlyArray<{ value: RgbStretchMode; label: string }> = [
  { value: 'native', label: '原生 (0–255)' },
  { value: 'per_channel', label: '分通道' },
  { value: 'shared', label: '共享' },
  { value: 'fixed', label: '固定范围' },
];

export const RGB_CLIP_PRESETS = [
  { value: '2,98', label: '2–98%' },
  { value: '1,99', label: '1–99%' },
  { value: '5,95', label: '5–95%' },
  { value: '0,100', label: '0–100%' },
] as const;

export const RASTER_PALETTE_GRADIENTS: Record<RasterPalette, string> = {
  viridis: 'linear-gradient(to right, #440154, #3b528b, #21918c, #5ec962, #fde725)',
  RdYlGn: 'linear-gradient(to right, #a50026, #f46d43, #ffffbf, #a6d96a, #006837)',
  terrain: 'linear-gradient(to right, #333399, #2c7bb6, #abd9e9, #ffffbf, #a6d96a, #1a9641, #a6611a, #ffffff)',
  hot: 'linear-gradient(to right, #000000, #e60000, #ffd200, #ffffff)',
  gray: 'linear-gradient(to right, #000000, #ffffff)',
};

export interface RasterBandStyleMeta {
  index?: number;
  band?: number;
  dtype?: string;
  color_interpretation?: string;
  scale?: number;
  offset?: number;
  p2?: number | null;
  p98?: number | null;
  min_value?: number | null;
  max_value?: number | null;
  valid_pixels?: number | null;
}

export function inferDefaultRgbBands(bands: readonly RasterBandStyleMeta[] | undefined): [number, number, number] | null {
  if (!bands || bands.length < 3) return null;
  const mapping: number[] = [];
  for (const targetColor of ['red', 'green', 'blue'] as const) {
    const hits = bands.filter(
      (b) => (b.color_interpretation ?? '').trim().toLowerCase() === targetColor && (b.valid_pixels ?? 1) > 0,
    );
    if (hits.length !== 1) return null;
    const idx = hits[0].index ?? hits[0].band;
    if (typeof idx !== 'number') return null;
    mapping.push(idx);
  }
  if (mapping.length === 3 && new Set(mapping).size === 3) {
    return mapping as [number, number, number];
  }
  return null;
}

export function inferDefaultRgbStretch(
  bands: readonly RasterBandStyleMeta[] | undefined,
  rgbBands: readonly [number, number, number],
): RgbStretchMode {
  if (!bands || !bands.length) return 'per_channel';
  const isNative = rgbBands.every((idx) => {
    const detail = bands.find((b) => (b.index ?? b.band) === idx);
    return (
      detail?.dtype === 'uint8' &&
      (detail.scale ?? 1) === 1 &&
      (detail.offset ?? 0) === 0
    );
  });
  return isNative ? 'native' : 'per_channel';
}

export function inferDefaultRgbFixedRange(
  bands: readonly RasterBandStyleMeta[] | undefined,
  rgbBands: readonly [number, number, number],
): [number, number] {
  if (!bands || !bands.length) return [0, 255];
  if (inferDefaultRgbStretch(bands, rgbBands) === 'native') return [0, 255];
  const lows: number[] = [];
  const highs: number[] = [];
  for (const idx of rgbBands) {
    const detail = bands.find((b) => (b.index ?? b.band) === idx);
    if (!detail) continue;
    const [lo, hi] = defaultBandRange(detail);
    lows.push(lo);
    highs.push(hi);
  }
  if (!lows.length) return [0, 1];
  const minVal = Math.min(...lows);
  const maxVal = Math.max(...highs);
  return minVal < maxVal ? [minVal, maxVal] : [minVal, minVal + 1];
}

export function defaultBandRange(band: {
  p2?: number | null;
  p98?: number | null;
  min_value?: number | null;
  max_value?: number | null;
  dtype?: string;
  scale?: number;
  offset?: number;
} | undefined): [number, number] {
  const integerRanges: Record<string, [number, number]> = {
    uint8: [0, 255],
    int8: [-128, 127],
    uint16: [0, 65535],
    int16: [-32768, 32767],
    uint32: [0, 4294967295],
    int32: [-2147483648, 2147483647],
  };
  if (
    band?.p2 != null &&
    band?.p98 != null &&
    Number.isFinite(band.p2) &&
    Number.isFinite(band.p98) &&
    band.p2 < band.p98
  ) {
    return [Number(band.p2.toPrecision(6)), Number(band.p98.toPrecision(6))];
  }
  if (
    band?.min_value != null &&
    band?.max_value != null &&
    Number.isFinite(band.min_value) &&
    Number.isFinite(band.max_value)
  ) {
    const low = band.min_value < band.max_value ? band.min_value : band.min_value - 1;
    const high = band.min_value < band.max_value ? band.max_value : band.max_value + 1;
    return [Number(low.toPrecision(6)), Number(high.toPrecision(6))];
  }
  if (band?.dtype && integerRanges[band.dtype]) {
    const limits = integerRanges[band.dtype];
    const scale = band.scale ?? 1;
    const offset = band.offset ?? 0;
    const a = limits[0] * scale + offset;
    const b = limits[1] * scale + offset;
    if (Number.isFinite(a) && Number.isFinite(b) && b > a) {
      return [a, b];
    }
  }
  return [0, 1];
}

export function buildRasterLayerUrl(
  tileUrlBase: string,
  opts: {
    mode: 'singleband' | 'rgb';
    band?: number;
    vmin?: number;
    vmax?: number;
    palette?: RasterPalette;
    rgbBands?: [number, number, number];
    rgbStretch?: RgbStretchMode;
    rgbClip?: string;
    rgbVmin?: number;
    rgbVmax?: number;
    variable?: string | null;
    timeIndex?: number;
  },
): string {
  const qs = new URLSearchParams();
  if (opts.mode === 'rgb') {
    const [r, g, b] = opts.rgbBands ?? [1, 2, 3];
    qs.set('mode', 'rgb');
    qs.set('bands', `${r},${g},${b}`);
    if (opts.rgbStretch) {
      qs.set('stretch', opts.rgbStretch);
      if (opts.rgbStretch === 'fixed') {
        qs.set('vmin', String(opts.rgbVmin ?? 0));
        qs.set('vmax', String(opts.rgbVmax ?? 255));
      } else if (opts.rgbStretch === 'per_channel' || opts.rgbStretch === 'shared') {
        qs.set('clip', opts.rgbClip ?? '2,98');
      }
    }
  } else {
    qs.set('mode', 'singleband');
    qs.set('band', String(opts.band ?? 1));
    qs.set('vmin', String(opts.vmin ?? 0));
    qs.set('vmax', String(opts.vmax ?? 1));
    qs.set('palette', opts.palette ?? 'viridis');
  }
  if (opts.variable) {
    qs.set('variable', opts.variable);
    qs.set('time_index', String(opts.timeIndex ?? 0));
  }
  return `${tileUrlBase}${tileUrlBase.includes('?') ? '&' : '?'}${qs.toString()}`;
}

export function nonInternalFeatureProperties(properties: Record<string, unknown> | null | undefined): Array<[string, unknown]> {
  if (!properties || typeof properties !== 'object') return [];
  return Object.entries(properties).filter(
    ([key, val]) => !key.startsWith('_') && !INTERNAL_PROPERTY_KEYS.has(key) && val !== undefined && val !== null && val !== '',
  );
}

const FEATURE_NAME_KEYS = ['name', 'Name', 'NAME', '名称', '地块名称', 'PlotName', 'plot_name', 'title', 'TITLE', 'id', 'ID', 'fid'];

export function extractIdentifiedFeatureName(
  properties: Record<string, unknown> | null | undefined,
  featureId: number | null | undefined,
  fallbackPrefix = '要素',
): string {
  if (properties && typeof properties === 'object') {
    for (const key of FEATURE_NAME_KEYS) {
      const value = properties[key];
      if (typeof value === 'string' && value.trim()) return value.trim();
      if (typeof value === 'number' && Number.isFinite(value)) return String(value);
    }
    const entries = nonInternalFeatureProperties(properties);
    for (const [, value] of entries) {
      if (typeof value === 'string' && value.trim()) return value.trim();
    }
  }
  return featureId !== null && featureId !== undefined ? `${fallbackPrefix} #${featureId}` : fallbackPrefix;
}
