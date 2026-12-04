import { useEffect, useRef, useState } from 'react';
import { ChevronDown, Map as MapIcon } from 'lucide-react';
import type { GisProviderInfo } from '@/generated/protocol';
import { BasemapControls } from '@/components/workbench/BasemapControls';
import { Button } from '@/components/ui/button';

const BASEMAP_LABELS: Record<string, string> = {
  'amap-vector': '高德矢量',
  'amap-imagery': '高德卫星',
  'osm': 'OpenStreetMap',
  'tianditu-vector': '天地图矢量',
  'tianditu-imagery': '天地图影像',
  'mapbox-imagery': 'Mapbox 卫星影像',
  'google-imagery': 'Google 卫星影像',
  'esri-imagery': 'Esri 卫星影像',
};

export function BasemapDropdown({
  sid,
  selected,
  onSelect,
  preferred,
  allowClear = false,
  align = 'left',
}: {
  sid: string;
  selected: GisProviderInfo | null;
  onSelect: (value: GisProviderInfo | null) => void;
  preferred?: string;
  allowClear?: boolean;
  align?: 'left' | 'right';
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const currentLabel = selected
    ? (BASEMAP_LABELS[selected.provider] || selected.title || selected.provider)
    : '无底图';

  return (
    <div ref={rootRef} className="relative inline-block">
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="h-7 gap-1.5 px-2 text-xs font-normal"
        aria-label="选择底图"
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((prev) => !prev)}
      >
        <MapIcon className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="max-w-36 truncate">底图：{currentLabel}</span>
        <ChevronDown className={`size-3 shrink-0 text-muted-foreground transition-transform ${open ? 'rotate-180' : ''}`} />
      </Button>

      <div
        hidden={!open}
        className={`absolute ${align === 'right' ? 'right-0' : 'left-0'} top-full z-[1100] mt-1`}
      >
        <div className="space-y-1">
          <BasemapControls
            sid={sid}
            selected={selected}
            preferred={preferred}
            onSelect={(provider) => {
              onSelect(provider);
              setOpen(false);
            }}
          />
          {allowClear && selected !== null && (
            <button
              type="button"
              className="w-48 rounded border border-neutral-200 bg-white px-3 py-1.5 text-left text-xs text-neutral-700 shadow-lg transition-colors hover:bg-neutral-100 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
              onClick={() => {
                onSelect(null);
                setOpen(false);
              }}
            >
              关闭底图
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
