import type { Geometry } from 'geojson';
import type { JsonValue } from '@/generated/protocol';
import { display } from '@/components/Feedback';
import type { AgronomicSnapshot, RecordItem } from './agriTypes';

export const CROP_NAMES: Record<string, string> = {
  rice: '水稻',
  wheat: '小麦',
  winter_wheat: '冬小麦',
  spring_wheat: '春小麦',
};

export const EVENT_NAMES: Record<string, string> = {
  fertilization: '施肥',
  irrigation: '灌排',
  protection: '植保',
  observation: '巡田',
  tillage: '整地',
  phenology: '生育期',
  harvest: '收获',
  cost: '费用',
  sale: '销售',
};

export const EVENT_CONTENT_PLACEHOLDERS: Record<string, string> = {
  fertilization: '例如：尿素 / 复合肥 / 过磷酸钙',
  irrigation: '例如：浅水勤灌 / 烤田 / 排水晒田',
  protection: '例如：氯虫苯甲酰胺 / 三环唑',
  observation: '例如：叶色转黄、零星卷叶螟',
  tillage: '例如：旋耕整地 / 秸秆还田',
  phenology: '例如：分蘖盛期 / 齐穗期',
  harvest: '例如：机械联合收割 / 小区测产',
  cost: '例如：机耕费 / 人工插秧费',
  sale: '例如：湿谷出售',
};

export const EVENT_BADGE_STYLES: Record<string, string> = {
  fertilization: 'bg-amber-600/12 text-amber-800 border-amber-600/25 dark:text-amber-300',
  irrigation: 'bg-sky-700/12 text-sky-800 border-sky-700/25 dark:text-sky-300',
  protection: 'bg-teal-700/12 text-teal-800 border-teal-700/25 dark:text-teal-300',
  observation: 'bg-stone-500/12 text-stone-700 border-stone-500/25 dark:text-stone-300',
  tillage: 'bg-orange-800/10 text-orange-900 border-orange-800/20 dark:text-orange-300',
  phenology: 'bg-emerald-700/12 text-emerald-800 border-emerald-700/25 dark:text-emerald-300',
  harvest: 'bg-rose-700/12 text-rose-800 border-rose-700/25 dark:text-rose-300',
  cost: 'bg-muted text-muted-foreground border-border',
  sale: 'bg-emerald-800/12 text-emerald-900 border-emerald-800/25 dark:text-emerald-300',
};

export const QUANTITY_CATEGORIES = new Set([
  'fertilization',
  'irrigation',
  'protection',
  'harvest',
  'cost',
  'sale',
]);

const STATE_NAMES: Record<string, string> = {
  unknown: '含未知项',
  unrecorded: '含未记录项',
  not_implemented: '含未实施项',
};

export function asRecordObject(value: JsonValue | undefined): Record<string, JsonValue> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, JsonValue>)
    : {};
}

function asCleanString(value: JsonValue | undefined): string | null {
  if (typeof value !== 'string') return null;
  const clean = value.trim();
  return clean.length > 0 ? clean : null;
}

function asFiniteNumber(value: JsonValue | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export function eventContentText(event: Record<string, JsonValue>): string {
  const val =
    event.fertilizer_name ??
    event.pesticide_name ??
    event.operation ??
    event.observation ??
    event.stage ??
    event.cost_category ??
    event.harvest_method ??
    event.notes;
  return typeof val === 'string' ? val : '';
}

export function eventQuantityValue(event: Record<string, JsonValue>): JsonValue | undefined {
  return (
    event.quantity ??
    event.water_quantity ??
    event.dosage ??
    event.amount ??
    event.reported_revenue ??
    event.unit_price
  );
}

export function eventQuantityObject(event: Record<string, JsonValue>): Record<string, JsonValue> {
  return asRecordObject(eventQuantityValue(event));
}

export function formatMeasurementParts(
  value: JsonValue | undefined,
): { primary: string; basis: string | null } | null {
  if (value === undefined || value === null) return null;
  const amount = asRecordObject(value);
  if (!Object.keys(amount).length) {
    const raw = display(value).trim();
    return raw ? { primary: raw, basis: null } : null;
  }
  const hasNumeric = amount.value !== undefined && amount.value !== null;
  const primary =
    typeof amount.raw === 'string' && amount.raw.trim()
      ? amount.raw.trim()
      : hasNumeric
        ? `${display(amount.value)}${amount.unit ? ` ${display(amount.unit)}` : ''}`
        : null;
  if (!primary) return null;
  const basis =
    amount.basis === 'per_mu'
      ? '每亩'
      : amount.basis === 'total'
        ? '总量'
        : null;
  return { primary, basis };
}

export function extractEventTiming(event: Record<string, JsonValue>): {
  primary: string;
  secondary: string | null;
  isUnknownDate: boolean;
} {
  const exactDate = asCleanString(event.date);
  const rawDate = asCleanString(event.date_raw);
  const period = asCleanString(event.period);
  const growthStage = asCleanString(event.growth_stage);
  const stageHint = [period, growthStage && growthStage !== period ? `${growthStage}期` : null]
    .filter(Boolean)
    .join(' · ');

  if (exactDate) {
    return { primary: exactDate, secondary: stageHint || null, isUnknownDate: false };
  }
  if (rawDate) {
    return { primary: rawDate, secondary: stageHint || null, isUnknownDate: false };
  }
  if (stageHint) {
    return { primary: stageHint, secondary: '日期待补', isUnknownDate: true };
  }
  return { primary: '日期待补', secondary: null, isUnknownDate: true };
}

export function extractEventDetailTags(event: Record<string, JsonValue>): string[] {
  const tags: string[] = [];
  const mainContent = eventContentText(event).trim();
  const push = (text: string | null) => {
    if (text && text !== mainContent && !tags.includes(text)) tags.push(text);
  };

  // Fertilization details
  const appMethod = asCleanString(event.application_method);
  const npk = asCleanString(event.npk_ratio);
  if (appMethod) push(appMethod);
  if (npk) push(`NPK ${npk}`);

  // Irrigation details
  const method = asCleanString(event.method);
  const waterDesc = asCleanString(event.water_depth_description);
  const waterLayer = asFiniteNumber(event.water_layer_after_cm);
  const depthCm = asFiniteNumber(event.depth_cm);
  const durationDays = asFiniteNumber(event.duration_days);
  if (method) push(method);
  if (waterDesc) push(waterDesc);
  if (waterLayer !== null) push(`水层 ${waterLayer} cm`);
  if (depthCm !== null) push(`深度 ${depthCm} cm`);
  if (durationDays !== null) push(`持续 ${durationDays} 天`);

  // Protection details
  const purpose = asCleanString(event.purpose);
  const target = asCleanString(event.target);
  if (purpose) push(purpose);
  if (target) push(`对象：${target}`);

  // Observation / Scouting details
  const issueType = asCleanString(event.issue_type);
  const leafAge = asFiniteNumber(event.leaf_age);
  if (issueType) push(issueType);
  if (leafAge !== null) push(`叶龄 ${leafAge}`);

  // Harvest details
  const harvestArea = asFiniteNumber(event.harvested_area_mu);
  const moisture = asFiniteNumber(event.moisture_content_pct);
  if (harvestArea !== null) push(`收割 ${harvestArea} 亩`);
  if (moisture !== null) push(`含水率 ${moisture}%`);

  // Notes (only if not already used as main content)
  const notes = asCleanString(event.notes);
  if (notes && notes !== mainContent) push(notes);

  return tags;
}

export function eventStates(meta: Record<string, JsonValue>): Map<string, string[]> {
  const states = new Map<string, Set<string>>();
  Object.entries(meta).forEach(([path, value]) => {
    const match = /^events\[("(?:[^"\\]|\\.)*")\](?:\.|$)/.exec(path);
    if (!match) return;
    let id: string;
    try {
      id = JSON.parse(match[1]);
    } catch {
      return;
    }
    const labels = states.get(id) ?? new Set<string>();
    const label = STATE_NAMES[String(asRecordObject(value).state)];
    if (label) labels.add(label);
    states.set(id, labels);
  });
  return new Map([...states].map(([id, labels]) => [id, [...labels]]));
}

export function extractAgronomicSnapshot(records: RecordItem[]): AgronomicSnapshot {
  let location: string | null = null;
  let variety: string | null = null;
  let croppingSystem: string | null = null;
  let seasonRole: string | null = null;
  let plantingMethod: string | null = null;
  let plantingDate: string | null = null;
  let plantingDateKind = '';
  let rowSpacing: number | null = null;
  let plantSpacing: number | null = null;
  let baseSeedlings: number | null = null;
  let prevCrop: string | null = null;
  let strawMgmt: string | null = null;
  let irrigationMode: string | null = null;
  let waterNotes: string | null = null;
  const soilParts: string[] = [];
  const noteSet = new Set<string>();

  // Traverse oldest -> newest so latest values override older ones cleanly
  const ordered = [...records].reverse();
  for (const item of ordered) {
    const body = asRecordObject(item.record ?? asRecordObject(item.data).record);
    const basic = asRecordObject(body.basic_info);
    const seasonInfo = asRecordObject(body.season_info);
    const sowing = asRecordObject(body.sowing_info);
    const tillage = asRecordObject(body.tillage_info);
    const water = asRecordObject(body.water_management);
    const soil = asRecordObject(asRecordObject(body.extensions).soil_info);

    location = asCleanString(basic.field_location) ?? location;
    variety = asCleanString(seasonInfo.variety_name) ?? variety;
    croppingSystem = asCleanString(seasonInfo.cropping_system) ?? croppingSystem;
    seasonRole = asCleanString(seasonInfo.season_role) ?? seasonRole;

    plantingMethod = asCleanString(sowing.planting_method) ?? plantingMethod;
    const tpDate = asCleanString(sowing.transplanting_date);
    const sowDate = asCleanString(sowing.field_sowing_date);
    const nurseryDate = asCleanString(sowing.nursery_sowing_date);
    if (tpDate) {
      plantingDate = tpDate;
      plantingDateKind = '移栽';
    } else if (sowDate && !plantingDate) {
      plantingDate = sowDate;
      plantingDateKind = '直播';
    } else if (nurseryDate && !plantingDate) {
      plantingDate = nurseryDate;
      plantingDateKind = '育秧';
    }
    rowSpacing = asFiniteNumber(sowing.row_spacing_cm) ?? rowSpacing;
    plantSpacing = asFiniteNumber(sowing.plant_spacing_cm) ?? plantSpacing;
    baseSeedlings = asFiniteNumber(sowing.base_seedlings_wan_per_mu) ?? baseSeedlings;

    prevCrop = asCleanString(tillage.previous_crop) ?? prevCrop;
    strawMgmt = asCleanString(tillage.straw_management) ?? strawMgmt;

    irrigationMode = asCleanString(water.irrigation_mode) ?? irrigationMode;
    waterNotes = asCleanString(water.management_notes) ?? waterNotes;

    const texture = asCleanString(soil.texture);
    const ph = asFiniteNumber(soil.ph);
    const om = asFiniteNumber(soil.organic_matter_g_per_kg);
    if (texture && !soilParts.includes(texture)) soilParts.push(texture);
    if (ph !== null && !soilParts.some((s) => s.startsWith('pH'))) soilParts.push(`pH ${ph}`);
    if (om !== null && !soilParts.some((s) => s.startsWith('有机质'))) soilParts.push(`有机质 ${om} g/kg`);

    if (Array.isArray(body.notes)) {
      for (const n of body.notes) {
        const clean = asCleanString(n);
        if (clean) noteSet.add(clean);
      }
    }
  }

  let plantingSummary: string | null = null;
  if (plantingMethod && plantingDate) {
    plantingSummary = `${plantingMethod}（${plantingDate}）`;
  } else if (plantingDate) {
    plantingSummary = `${plantingDate}${plantingDateKind ? ` ${plantingDateKind}` : ''}`;
  } else if (plantingMethod) {
    plantingSummary = plantingMethod;
  }

  const spacingParts: string[] = [];
  if (rowSpacing !== null && plantSpacing !== null) {
    spacingParts.push(`行距 ${rowSpacing} cm × 株距 ${plantSpacing} cm`);
  } else if (rowSpacing !== null) {
    spacingParts.push(`行距 ${rowSpacing} cm`);
  } else if (plantSpacing !== null) {
    spacingParts.push(`株距 ${plantSpacing} cm`);
  }
  if (baseSeedlings !== null) spacingParts.push(`基本苗 ${baseSeedlings} 万/亩`);

  const tillageParts = [
    prevCrop ? `前茬：${prevCrop}` : null,
    strawMgmt ? `秸秆：${strawMgmt}` : null,
  ].filter((x): x is string => Boolean(x));

  const waterParts = [irrigationMode, waterNotes].filter((x): x is string => Boolean(x));

  return {
    location,
    variety,
    croppingSystem,
    seasonRole,
    plantingSummary,
    spacingSummary: spacingParts.length ? spacingParts.join(' · ') : null,
    tillageSummary: tillageParts.length ? tillageParts.join(' · ') : null,
    waterSummary: waterParts.length ? waterParts.join(' · ') : null,
    soilSummary: soilParts.length ? soilParts.join(' · ') : null,
    notes: [...noteSet],
  };
}

export function buildQuantityPayload(
  category: string,
  qtyValue: string,
  qtyUnit: string,
  qtyBasis: 'per_mu' | 'total' | 'unknown',
): JsonValue | undefined {
  if (!QUANTITY_CATEGORIES.has(category)) return undefined;
  const trimmedVal = qtyValue.trim();
  const trimmedUnit = qtyUnit.trim();
  if (!trimmedVal && !trimmedUnit) return null;
  if (trimmedVal) {
    const num = Number(trimmedVal);
    if (!Number.isFinite(num) || num < 0) {
      throw new Error('用量/金额必须为非负数字。');
    }
    const obj: Record<string, JsonValue> = { value: num, basis: qtyBasis };
    if (trimmedUnit) {
      obj.unit = trimmedUnit;
      obj.raw = `${trimmedVal} ${trimmedUnit}`;
    }
    return obj;
  }
  return { raw: trimmedUnit, basis: qtyBasis };
}

export function parseCropOption(value: string): { crop_type: string | null; wheat_type: string | null } {
  if (value === 'rice') return { crop_type: 'rice', wheat_type: null };
  if (value === 'wheat') return { crop_type: 'wheat', wheat_type: null };
  if (value === 'winter_wheat') return { crop_type: 'wheat', wheat_type: 'winter' };
  if (value === 'spring_wheat') return { crop_type: 'wheat', wheat_type: 'spring' };
  return { crop_type: null, wheat_type: null };
}

export function cropOptionValue(cropType?: string | null, wheatType?: string | null): string {
  if (cropType === 'wheat' && wheatType === 'winter') return 'winter_wheat';
  if (cropType === 'wheat' && wheatType === 'spring') return 'spring_wheat';
  if (cropType === 'rice' || cropType === 'wheat') return cropType;
  return '';
}

export function cropDisplayLabel(cropType?: string | null, wheatType?: string | null): string {
  if (cropType === 'wheat' && wheatType === 'winter') return '冬小麦';
  if (cropType === 'wheat' && wheatType === 'spring') return '春小麦';
  return (cropType && CROP_NAMES[cropType]) || cropType || '作物未指定';
}

export function parseOptionalAreaMu(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    throw new Error('面积须为正数。');
  }
  return parsed;
}

export function geometryKindLabel(geomType?: string): string {
  if (geomType === 'Polygon' || geomType === 'MultiPolygon') return '多边形';
  if (geomType === 'LineString' || geomType === 'MultiLineString') return '折线';
  if (geomType === 'Point' || geomType === 'MultiPoint') return '标点';
  return '矢量';
}

export function briefLayerCoord(geom: Geometry | undefined): string {
  if (!geom) return '';
  if (geom.type === 'Point') {
    return `${geom.coordinates[0].toFixed(3)}, ${geom.coordinates[1].toFixed(3)}`;
  }
  if (geom.type === 'Polygon' && geom.coordinates[0]?.[0]) {
    const ring = geom.coordinates[0];
    let minLng = Infinity, maxLng = -Infinity, minLat = Infinity, maxLat = -Infinity;
    for (const p of ring) {
      if (p[0] < minLng) minLng = p[0];
      if (p[0] > maxLng) maxLng = p[0];
      if (p[1] < minLat) minLat = p[1];
      if (p[1] > maxLat) maxLat = p[1];
    }
    return `${((minLng + maxLng) / 2).toFixed(3)}, ${((minLat + maxLat) / 2).toFixed(3)}`;
  }
  return '';
}

export function formatShortTimestamp(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}
