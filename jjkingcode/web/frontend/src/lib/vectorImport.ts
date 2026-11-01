import Ajv2020 from 'ajv/dist/2020';
import type { VectorImportResult } from '@/generated/protocol';
import resultSchema from '@/generated/vector-result.schema.json';

const validate = new Ajv2020({ strict: true }).compile<VectorImportResult>(resultSchema);
export function parseVectorImport(value: unknown): VectorImportResult {
  if (!validate(value) || value.data.type !== 'FeatureCollection' || !Array.isArray(value.data.features)
    || value.data.features.length !== value.feature_count) throw new Error('矢量导入响应不符合当前协议。');
  return value;
}
