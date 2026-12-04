import type { MapSearchInfo, MapSearchResponse, MapSearchResult } from '@/generated/protocol';
import schema from '@/generated/map-search-response.schema.json';
import { compileLazy } from './ajv';

const validate = compileLazy<MapSearchResponse>(schema);
export function parseSearchInfo(value: unknown, sid: string): MapSearchInfo {
  if (!validate(value) || value.session_id !== sid) throw new Error('地名搜索结果与当前对话不匹配。');
  return value;
}
export function parseSearchResult(value: unknown, sid: string, host: string): MapSearchResult {
  const result = parseSearchInfo(value, sid);
  if (!('results' in result) || !Array.isArray(result.results) || result.service_host !== host || !result.enabled) throw new Error('地名来源已变化或搜索结果无效。');
  return result as MapSearchResult;
}
