import schema from '@/generated/preview.schema.json';
import rasterInfoSchema from '@/generated/raster-info.schema.json';
import rasterPointSchema from '@/generated/raster-point.schema.json';
import rasterZonalResultSchema from '@/generated/raster-zonal-result.schema.json';
import vectorTileInfoSchema from '@/generated/vector-tile-info.schema.json';
import vectorPointSchema from '@/generated/vector-point.schema.json';
import vectorFieldStatsSchema from '@/generated/vector-field-stats.schema.json';
import vectorSearchSchema from '@/generated/vector-search.schema.json';
import type {
  PreviewResponse,
  RasterInfo,
  RasterPointInfo,
  RasterZonalResult,
  VectorFieldStats,
  VectorPointInfo,
  VectorSearchResult,
  VectorTileInfo,
} from '@/generated/protocol';
import type { PreviewTab } from '@/types/preview';
import { compileLazy } from './ajv';

const validate = compileLazy<PreviewResponse>(schema);
const validateRasterInfo = compileLazy<RasterInfo>(rasterInfoSchema);
const validateRasterPoint = compileLazy<RasterPointInfo>(rasterPointSchema);
const validateRasterZonalResult = compileLazy<RasterZonalResult>(rasterZonalResultSchema);
const validateVectorTileInfo = compileLazy<VectorTileInfo>(vectorTileInfoSchema);
const validateVectorPoint = compileLazy<VectorPointInfo>(vectorPointSchema);
const validateVectorFieldStats = compileLazy<VectorFieldStats>(vectorFieldStatsSchema);
const validateVectorSearch = compileLazy<VectorSearchResult>(vectorSearchSchema);
export function parseRasterInfo(value: unknown): RasterInfo {
  if (!validateRasterInfo(value)) throw new Error('栅格信息加载失败，无法显示。');
  return value;
}
export function parseRasterPoint(value: unknown): RasterPointInfo {
  if (!validateRasterPoint(value)) throw new Error('像元数据加载失败，无法显示。');
  return value;
}
export function parseRasterZonalResult(value: unknown): RasterZonalResult {
  if (!validateRasterZonalResult(value)) throw new Error('栅格区域统计加载失败，无法显示。');
  return value;
}
export function parseVectorTileInfo(value: unknown): VectorTileInfo {
  if (!validateVectorTileInfo(value)) throw new Error('矢量瓦片信息加载失败，无法显示。');
  return value;
}
export function parseVectorPoint(value: unknown): VectorPointInfo {
  if (!validateVectorPoint(value)) throw new Error('矢量要素属性加载失败，无法显示。');
  return value;
}
export function parseVectorFieldStats(value: unknown): VectorFieldStats {
  if (!validateVectorFieldStats(value)) throw new Error('矢量分类统计加载失败，无法显示。');
  return value;
}
export function parseVectorSearchResult(value: unknown): VectorSearchResult {
  if (!validateVectorSearch(value)) throw new Error('矢量搜索结果解析失败，无法显示。');
  return value;
}
export function parsePreview(value: unknown): PreviewResponse {
  if (!validate(value)) throw new Error('预览加载失败，请刷新重试。');
  return value;
}
export function previewUrl(target: Pick<PreviewTab, 'source' | 'id' | 'sha256'>, action: 'preview' | 'content' | 'download' | 'media' | 'pdf-page', query: Record<string, string> = {}) {
  const params = new URLSearchParams(query);
  if (target.sha256) params.set('sha256', target.sha256);
  const base = target.source === 'artifact' ? 'artifacts' : 'data-assets';
  const suffix = params.toString();
  return `/api/${base}/${encodeURIComponent(target.id)}/${action}${suffix ? '?' + suffix : ''}`;
}
