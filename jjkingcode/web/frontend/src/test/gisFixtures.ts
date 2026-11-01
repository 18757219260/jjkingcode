import type { GisProviderInfo, GisProviderList } from '@/generated/protocol';

export function gisProviders(enabled = false): GisProviderList {
  const ids = ['tianditu-vector', 'tianditu-imagery', 'amap-vector', 'amap-imagery', 'osm', 'esri-imagery'] as const;
  return { session_id: 's', cache_max_bytes: 64 * 1024 * 1024, tile_max_bytes: 512 * 1024,
    providers: ids.map((provider): GisProviderInfo => ({ provider, title: provider, renderer: provider.startsWith('amap') ? 'amap' : 'leaflet',
      implemented: true, attribution: `© ${provider}`, terms_url: 'https://example.invalid/terms', max_zoom: 18,
      layers: provider.startsWith('amap') ? [] : provider.startsWith('tianditu') ? ['vec_w', 'cva_w'] : ['map'],
      requires_key: !['osm', 'esri-imagery'].includes(provider), key_configured: enabled && provider === 'tianditu-vector', security_key_configured: false,
      enabled: enabled && provider === 'tianditu-vector', status: enabled && provider === 'tianditu-vector' ? 'ready_unverified' : 'disabled',
      message: '测试状态；非真实联网验收', revision: enabled && provider === 'tianditu-vector' ? 'a'.repeat(32) : null, expires_at: null,
      contact: '', network_consent: enabled, license_confirmed: enabled, public_web_key_allowed: false })) };
}
