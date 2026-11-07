import { useCallback, useEffect, useRef, useState } from 'react';
import type { GisProviderInfo } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { parseGisProviders, usableBasemap } from '@/lib/gis';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useChatStore } from '@/store/useChatStore';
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
  const parse = useCallback((value: unknown) => {
    const result = parseGisProviders(value);
    if (result.session_id !== sid) throw new Error('地图配置返回的会话不一致。');
    return result;
  }, [sid]);

  const query = useOwnedQuery(`/api/map-providers/${encodeURIComponent(sid)}`, { parse, pollMs: 30000 });
  const [error, setError] = useState<string | null>(null);
  const identity = useChatStore((state) => state.identityVersion);
  const change = useRef(onSelect);
  change.current = onSelect;

  // Auto select default amap-vector if none is selected
  useEffect(() => {
    if (!query.data) return;
    if (!selected) {
      const amap = query.data.providers.find((p) => p.provider === (preferred || 'amap-vector'));
      if (amap && usableBasemap(amap)) {
        change.current(amap);
      }
      return;
    }
    const current = query.data.providers.find((item) => item.provider === selected.provider);
    if (current && !usableBasemap(current) && current.revision !== selected.revision) {
      change.current(null);
    }
  }, [query.data, selected, preferred]);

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
      query.accept(res);
      const next = res.providers.find((item) => item.provider === provider.provider);
      if (next && usableBasemap(next)) {
        change.current(next);
      } else {
        change.current(provider);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法启用该地图底图');
    }
  };

  const providers = query.data?.providers ?? [];

  const activeError = error || query.error;

  return (
    <div className="w-48 overflow-hidden rounded border border-neutral-200 bg-white text-foreground shadow-lg dark:border-zinc-700 dark:bg-zinc-900" aria-label="底图切换菜单">
      {activeError && (
        <div className="p-2 text-xs">
          <ErrorNotice message={activeError} />
        </div>
      )}
      <div className="flex flex-col">
        {providers.map((item, index) => {
          const isSelected = selected?.provider === item.provider;
          return (
            <button
              key={item.provider}
              type="button"
              className={`w-full px-3 py-2 text-left text-sm transition-colors cursor-pointer select-none border-b border-neutral-100 last:border-b-0 dark:border-zinc-800 ${
                isSelected
                  ? 'border border-[#2563eb] bg-[#ebf3fe] font-medium text-[#1d4ed8] dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-300'
                  : 'text-neutral-800 hover:bg-neutral-100 dark:text-neutral-200 dark:hover:bg-zinc-800'
              }`}
              onClick={() => handleSelect(item)}
            >
              {PROVIDER_TITLES[item.provider] || item.title || item.provider}
            </button>
          );
        })}

      </div>
    </div>
  );
}
