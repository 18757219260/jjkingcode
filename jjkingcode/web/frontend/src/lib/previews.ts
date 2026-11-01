import Ajv2020 from 'ajv/dist/2020';
import schema from '@/generated/preview.schema.json';
import rasterInfoSchema from '@/generated/raster-info.schema.json';
import rasterPointSchema from '@/generated/raster-point.schema.json';
import type { PreviewResponse, RasterInfo, RasterPointInfo } from '@/generated/protocol';
import type { PreviewTab } from '@/types/preview';

const validate = new Ajv2020({ strict: true }).compile<PreviewResponse>(schema);
const validateRasterInfo = new Ajv2020({ strict: true }).compile<RasterInfo>(rasterInfoSchema);
const validateRasterPoint = new Ajv2020({ strict: true }).compile<RasterPointInfo>(rasterPointSchema);
export function parseRasterInfo(value: unknown): RasterInfo {
  if (!validateRasterInfo(value)) throw new Error('栅格元数据响应不符合当前协议，已拒绝显示。');
  return value;
}
export function parseRasterPoint(value: unknown): RasterPointInfo {
  if (!validateRasterPoint(value)) throw new Error('栅格像元响应不符合当前协议，已拒绝显示。');
  return value;
}
export function parsePreview(value: unknown): PreviewResponse {
  if (!validate(value)) throw new Error('预览响应不符合当前协议，请刷新后重试。');
  return value;
}
export function previewUrl(target: Pick<PreviewTab, 'source' | 'id' | 'sha256'>, action: 'preview' | 'content' | 'download', query: Record<string, string> = {}) {
  const params = new URLSearchParams(query);
  if (target.sha256) params.set('sha256', target.sha256);
  const base = target.source === 'artifact' ? 'artifacts' : 'data-assets';
  const suffix = params.toString();
  return `/api/${base}/${encodeURIComponent(target.id)}/${action}${suffix ? '?' + suffix : ''}`;
}
