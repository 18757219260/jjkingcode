import type { Geometry } from 'geojson';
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

export interface ParcelItem {
  parcel_uid: string;
  plot_id: string;
  plot_name?: string;
  parcel_code?: string | null;
  name: string;
  version_id: string;
  version_no: number;
  revision_no: number;
  has_survey_base: boolean;
  lifecycle_status: string;
  membership_role: 'candidate' | 'confirmed' | 'excluded' | 'sliver_quarantined';
  qa_flag: 'ok' | 'sliver_quarantined';
  coord_source_grade: string;
  drift_from_base_m?: number | null;
  geom_area_m2: number;
  geom_area_mu: number;
  vertex_count: number;
  bbox?: [number, number, number, number];
  centroid?: [number, number];
  geometry?: Geometry;
}

export interface PlotItem {
  id: string;
  name: string;
  status?: 'active' | 'archived' | 'voided';
  area_mu: number | null;
  default_ledger_area_mu?: number | null;
  season_count?: number;
  event_count?: number;
  has_geometry?: boolean;
  geometry_count?: number;
  parcel_count?: number;
  sliver_quarantined_count?: number;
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
  variety_name?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  version: number;
  status?: 'open' | 'locked' | 'archived' | 'voided';
  locked_at?: string | null;
  active_lock_id?: string | null;
  ledger_area_mu?: number | null;
  manual_override_mu?: number | null;
  manual_override_reason?: string | null;
  area_source?: string | null;
  area_basis_policy?: 'ledger_first' | 'confirmed_geom_first' | 'manual_override';
  effective_area_mu?: number | null;
  effective_area_source?: string;
  confirmed_geom_area_mu?: number;
  candidate_pool_area_mu?: number;
  quarantined_area_mu?: number;
  confirmed_parcel_cnt?: number;
  candidate_parcel_cnt?: number;
  quarantined_parcel_cnt?: number;
  amap_approx_cnt?: number;
  area_gap_pct?: number | null;
  area_gap_warning?: boolean;
  event_count?: number;
}

export interface SeasonEnvironment {
  season_id: string;
  season_status: string;
  start_date?: string | null;
  end_date?: string | null;
  weather: {
    sync: {
      status: 'pending_window' | 'pending_location' | 'ongoing' | 'complete' | 'failed';
      coord_source?: string | null;
      window_from?: string | null;
      window_to?: string | null;
      covered_from?: string | null;
      covered_until?: string | null;
      elevation_m?: number | null;
      row_count: number;
      last_error?: string | null;
    };
    summary: {
      days_count: number;
      gdd_base_c: number;
      gdd_c_days: number;
      total_precip_mm: number;
      total_srad_mj: number;
      total_sunshine_hours: number;
      total_et0_mm: number;
      avg_tmean_c?: number | null;
    };
  };
  soil: {
    sync: {
      status: 'pending_location' | 'ready' | 'partial' | 'failed';
      coord_source?: string | null;
      layer_count: number;
      last_error?: string | null;
    };
    layers: Array<{
      depth_label: string;
      texture_cn?: string | null;
      ph?: number | null;
      om_g_kg?: number | null;
      bd_g_cm3?: number | null;
      wv0033_m3_m3?: number | null;
      wv1500_m3_m3?: number | null;
    }>;
  };
}

export interface AgriContext {
  plots: PlotItem[];
  seasons: SeasonItem[];
  unassigned_count?: number;
}

export interface RecordItem {
  id: string;
  created_at: string;
  plot_id?: string | null;
  season_id?: string | null;
  season_status?: string;
  context?: Record<string, JsonValue>;
  events?: Array<Record<string, JsonValue>>;
  sources?: Array<Record<string, JsonValue>>;
  field_meta?: Record<string, JsonValue>;
  record?: Record<string, JsonValue>;
  data?: Record<string, JsonValue>;
  area_reconciliation?: Record<string, JsonValue>;
}

export interface EventEntry {
  fieldMeta?: Record<string, JsonValue>;
  quotes?: string[];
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
  seedSummary: string | null;
  spacingSummary: string | null;
  tillageSummary: string | null;
  waterSummary: string | null;
  soilSummary: string | null;
  notes: string[];
}
