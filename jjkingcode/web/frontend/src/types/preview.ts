import type { Geometry, Position } from 'geojson';
import type { ChartPreferences } from '@/components/viewers/chartOptions';

export interface MapPreviewState {
  center?: [number, number]; zoom?: number; bounds?: [number, number, number, number] | null;
  mode?: 'pan' | 'point' | 'rectangle' | 'polygon' | 'path';
  points?: Position[]; geometry?: Geometry | null; pointsApproximate?: boolean; geometryApproximate?: boolean;
  selectedIndex?: number | null; selectedKey?: string | null; isMultiSelect?: boolean;
  resultsVisible?: boolean; annotationsVisible?: boolean;
}
export interface PreviewViewState {
  chart?: ChartPreferences;
  chartTablePage?: number;
  map?: MapPreviewState;
  tablePage?: number;
  page?: number;
  pdfMode?: 'page' | 'text';
  sheet?: string;
  viz?: { order: string[]; visible: Record<string, boolean>; opacity: Record<string, number> };
}
export interface PreviewTab {
  key: string;
  source: 'artifact' | 'data';
  id: string;
  sha256: string | null;
  label: string;
  view: PreviewViewState;
}
export const previewKey = (source: PreviewTab['source'], id: string) => `${source}:${id}`;
