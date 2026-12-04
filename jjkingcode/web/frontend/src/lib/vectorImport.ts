import type { VectorImportResult } from '@/generated/protocol';
import resultSchema from '@/generated/vector-result.schema.json';
import { compileLazy } from './ajv';

const validate = compileLazy<VectorImportResult>(resultSchema);
export function parseVectorImport(value: unknown): VectorImportResult {
  if (!validate(value) || value.data.type !== 'FeatureCollection' || !Array.isArray(value.data.features)
    || value.data.features.length !== value.feature_count) throw new Error('矢量导入结果异常，请重试。');
  return value;
}
