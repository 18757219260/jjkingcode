import { useState } from 'react';
import type { GeoJsonObject } from 'geojson';
import type { GisProviderInfo } from '@/generated/protocol';
import type { MapPreviewState } from '@/types/preview';
import { useChatStore } from '@/store/useChatStore';
import { MapViewer } from '@/components/viewers/MapViewer';
import { BasemapDropdown } from '@/components/workbench/BasemapDropdown';

export function VectorAssetViewer({
  data,
  initialState,
  onStateChange,
}: {
  data: GeoJsonObject;
  initialState?: MapPreviewState;
  onStateChange?: (state: MapPreviewState) => void;
}) {
  const sessionId = useChatStore((state) => state.activeSessionId);
  const [basemap, setBasemap] = useState<GisProviderInfo | null>(null);

  return (
    <section className="min-w-0 space-y-2" aria-label="矢量地图预览">
      {sessionId && (
        <BasemapDropdown
          sid={sessionId}
          selected={basemap}
          onSelect={setBasemap}
          align="left"
        />
      )}
      <MapViewer
        readOnly
        geoJson={data}
        sessionId={sessionId ?? undefined}
        basemap={basemap}
        initialState={initialState}
        onStateChange={onStateChange}
        showScale
        showProperties
      />
    </section>
  );
}
