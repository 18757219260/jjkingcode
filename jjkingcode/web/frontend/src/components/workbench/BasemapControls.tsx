import { useCallback, useEffect, useRef, useState } from 'react';
import { Check } from 'lucide-react';
import type { GisProviderInfo } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { parseGisProviders, usableBasemap } from '@/lib/gis';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useMapStore } from '@/store/useMapStore';
import { ErrorNotice } from '@/components/Feedback';

const PROVIDER_TITLES: Record<string, string> = {
  'amap-vector': '高德矢量',
  'amap-imagery': '高德卫星',
  'osm': 'OpenStreetMap',
  'tianditu-vector': '天地图矢量',
  'tianditu-imagery': '天地图影像',
  'mapbox-imagery': 'Mapbox 卫星影像',
  'google-imagery': 'Google 卫星影像',
  'esri-imagery': 'Esri 卫星影像',
};

function providerKindTag(provider: string): string {
  return provider.includes('imagery') ? '影像' : '矢量';
}

export function BasemapControls({
  sid,
  selected,
  onSelect,
  preferred,
}: {
  sid: string;
  selected: GisProviderInfo | null;
  onSelect: (value: GisProviderInfo | null) => void;
  preferred?: string;
}) {
  const mapConfigVersion = useMapStore((state) => state.configVersion);
  const parse = useCallback((value: unknown) => {
    const result = parseGisProviders(value);
    if (result.session_id !== sid) throw new Error('底图配置与当前对话不匹配。');
    return { ...result, _configVersion: mapConfigVersion };
  }, [sid, mapConfigVersion]);

  const query = useOwnedQuery(`/api/map-providers/${encodeURIComponent(sid)}`, { parse, pollMs: 30000, watch: mapConfigVersion });
  const [error, setError] = useState<string | null>(null);
  const change = useRef(onSelect);
  change.current = onSelect;

  // Auto select default amap-vector if none is selected, and keep active basemap revision in sync
  useEffect(() => {
    if (!query.data || query.data._configVersion !== mapConfigVersion) return;
    if (!selected) {
      const target = query.data.providers.find((p) => p.provider === (preferred || 'amap-vector'));
      if (target && usableBasemap(target)) {
        change.current(target);
      }
      return;
    }
    const current = query.data.providers.find((item) => item.provider === selected.provider);
    if (current && !usableBasemap(current)) {
      if (usableBasemap(selected) || current.revision !== selected.revision) {
        change.current(null);
      }
    } else if (current && (current.revision !== selected.revision || current.expires_at !== selected.expires_at)) {
      change.current(current);
    }
  }, [query.data, selected, preferred, mapConfigVersion]);

  const handleSelect = async (provider: GisProviderInfo | null) => {
    if (!provider) {
      change.current(null);
      setError(null);
      return;
    }

    if (usableBasemap(provider)) {
      change.current(provider);
      setError(null);
      return;
    }

    try {
      setError(null);
      const res = parseGisProviders(
        await apiRequest(`/api/map-providers/${encodeURIComponent(sid)}/${provider.provider}`, {
          method: 'PUT',
          body: JSON.stringify({
            enabled: true,
            network_consent: true,
            license_confirmed: true,
            public_web_key_allowed: provider.renderer === 'amap',
            contact: provider.contact || 'https://jjkingcode.local',
          }),
        })
      );
      query.accept({ ...res, _configVersion: mapConfigVersion });
      const next = res.providers.find((item) => item.provider === provider.provider);
      if (next && usableBasemap(next)) {
        change.current(next);
      } else {
        change.current(provider);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法启用该底图');
    }
  };

  const providers = query.data?.providers ?? [];
  const activeError = error || query.error;

  return (
    <div
      className="w-52 overflow-hidden rounded-xl border border-border bg-card/95 text-foreground shadow-xl backdrop-blur"
      aria-label="底图切换菜单"
    >
      <div className="border-b border-border/70 bg-muted/40 px-3 py-2 text-xs font-semibold text-muted-foreground">
        底图来源
      </div>
      {activeError && (
        <div className="p-2 text-xs">
          <ErrorNotice message={activeError} onClose={() => setError(null)} />
        </div>
      )}
      <div className="flex flex-col py-1">
        {providers.map((item) => {
          const isSelected = selected?.provider === item.provider;
          return (
            <button
              key={item.provider}
              type="button"
              className={`flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-xs transition-colors select-none ${
                isSelected
                  ? 'bg-primary/10 font-semibold text-foreground'
                  : 'text-foreground/85 hover:bg-muted/70'
              }`}
              onClick={() => handleSelect(item)}
            >
              <span className="flex min-w-0 items-center gap-1.5 truncate">
                <Check className={`h-3.5 w-3.5 shrink-0 ${isSelected ? 'text-seal opacity-100' : 'opacity-0'}`} />
                <span className="truncate">{PROVIDER_TITLES[item.provider] || item.title || item.provider}</span>
              </span>
              <span aria-hidden="true" className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[10px] font-normal text-muted-foreground">
                {providerKindTag(item.provider)}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
