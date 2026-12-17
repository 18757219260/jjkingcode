import { lazy, Suspense } from 'react';
import { Loading } from '@/components/Feedback';
import type { MapViewerProps } from './LeafletMapViewer';

export type {
  EditingParcelOverlay,
  EditingVertexEntry,
  MapViewerActionHandle,
  MapViewerProps,
  RasterMapLayer,
} from './LeafletMapViewer';

// All callers share this lazy seam. Static imports of the public viewer must
// not pull Leaflet or the AMap renderer into the chat's initial bundle.
const LeafletMapViewer = lazy(() => import('./LeafletMapViewer').then((module) => ({ default: module.LeafletMapViewer })));
const AmapMapViewer = lazy(() => import('./AmapMapViewer').then((module) => ({ default: module.AmapMapViewer })));

export function MapViewer(props: MapViewerProps) {
  return <Suspense fallback={<Loading text="加载地图…" />}>
    {props.basemap?.renderer === 'amap' ? <AmapMapViewer {...props} /> : <LeafletMapViewer {...props} />}
  </Suspense>;
}
