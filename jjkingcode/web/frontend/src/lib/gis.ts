import type { GisProviderInfo, GisProviderList } from '@/generated/protocol';
import schema from '@/generated/gis-providers.schema.json';
import { compileLazy } from './ajv';

const validate = compileLazy<GisProviderList>(schema);
export function parseGisProviders(value: unknown): GisProviderList {
  if (!validate(value) || value.providers.length < 6 || value.providers.some((item) => item.provider === 'none')
    || new Set(value.providers.map((item) => item.provider)).size !== value.providers.length) {
    throw new Error('地图来源加载失败。');
  }
  return value;
}
export function usableBasemap(value: GisProviderInfo | null | undefined): value is GisProviderInfo & { revision: string } {
  return !!value && value.provider !== 'none'
    && (value.renderer === 'leaflet' || (value.renderer === 'amap' && value.public_web_key_allowed && value.security_key_configured))
    && value.implemented && value.enabled && value.network_consent && value.license_confirmed
    && value.status === 'ready_unverified' && !!value.revision;
}
