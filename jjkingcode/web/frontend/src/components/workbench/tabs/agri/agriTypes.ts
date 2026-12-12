import type { JsonValue } from '@/generated/protocol';

export interface BoundGeometrySummary {
  id: string;
  name: string;
  computed_area_mu?: number | null;
  centroid?: [number, number] | null;
  geometry_type?: string | null;
  approximate?: boolean;
  source?: string;
}

export interface PlotItem {
  id: string;
  name: string;
  area_mu: number | null;
  season_count?: number;
  event_count?: number;
  has_geometry?: boolean;
  geometry_count?: number;
  total_computed_area_mu?: number | null;
  centroid?: [number, number] | null;
  computed_area_mu?: number | null;
  geometry_approximate?: boolean | null;
  geometries?: BoundGeometrySummary[];
}

export interface SeasonItem {
  id: string;
  plot_id: string;
  label: string;
  crop_type: string | null;
  wheat_type?: string | null;
  version: number;
}

export interface AgriContext {
  plots: PlotItem[];
  seasons: SeasonItem[];
}

export interface RecordItem {
  id: string;
  created_at: string;
  plot_id?: string | null;
  season_id?: string | null;
  context?: Record<string, JsonValue>;
  events?: Array<Record<string, JsonValue>>;
  field_meta?: Record<string, JsonValue>;
  record?: Record<string, JsonValue>;
  data?: Record<string, JsonValue>;
}

export interface EventEntry {
  value: Record<string, JsonValue>;
  context: Record<string, JsonValue>;
  states: string[];
  recordId: string;
  plotId: string | null;
  seasonId: string | null;
}

export interface AgronomicSnapshot {
  location: string | null;
  variety: string | null;
  croppingSystem: string | null;
  seasonRole: string | null;
  plantingSummary: string | null;
  spacingSummary: string | null;
  tillageSummary: string | null;
  waterSummary: string | null;
  soilSummary: string | null;
  notes: string[];
}
