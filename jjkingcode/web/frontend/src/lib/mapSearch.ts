import Ajv2020 from 'ajv/dist/2020';
import type { MapSearchInfo, MapSearchResponse, MapSearchResult } from '@/generated/protocol';
import schema from '@/generated/map-search-response.schema.json';

const validate = new Ajv2020({ strict: true }).compile<MapSearchResponse>(schema);
export function parseSearchInfo(value: unknown, sid: string): MapSearchInfo {
  if (!validate(value) || value.session_id !== sid) throw new Error('地名响应协议或所属会话不一致。');
  return value;
}
export function parseSearchResult(value: unknown, sid: string, host: string): MapSearchResult {
  const result = parseSearchInfo(value, sid);
  if (!('results' in result) || !Array.isArray(result.results) || result.service_host !== host || !result.enabled) throw new Error('地名来源已变化或搜索结果无效。');
  return result as MapSearchResult;
}
