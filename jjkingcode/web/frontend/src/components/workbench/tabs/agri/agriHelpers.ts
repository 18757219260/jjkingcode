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
  fertilization: 'bg-ochre/10 text-ochre',
  irrigation: 'bg-mineral/10 text-mineral',
  protection: 'bg-agri/10 text-agri',
  observation: 'bg-secondary text-foreground/80',
  tillage: 'bg-ochre/10 text-ochre',
  phenology: 'bg-agri/10 text-agri',
  harvest: 'bg-seal/10 text-seal',
  cost: 'bg-secondary text-muted-foreground',
  sale: 'bg-agri/10 text-agri',
};

export const ECONOMIC_CATEGORIES = new Set(['cost', 'sale']);

export function formatAreaMu(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '';
  return String(Number(value.toFixed(2)));
}

export function formatSeasonTabLabel(label: string, cropType?: string | null, wheatType?: string | null): string {
  const crop = cropDisplayLabel(cropType, wheatType);
  if (!crop || crop === '作物未指定' || label.includes(crop)) return label;
  return `${label} · ${crop}`;
}

export const QUANTITY_CATEGORIES = new Set([
  'fertilization',
  'irrigation',
  'protection',
  'harvest',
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

export function eventDisplayTitle(event: Record<string, JsonValue>): string {
  const explicit = eventContentText(event).trim();
  const category = typeof event.category === 'string' ? event.category : '';
  if (explicit) {
    // Avoid using long reconciliation notes as the main title when a clearer agronomic heading exists
    if (
      event.notes === explicit &&
      !event.fertilizer_name &&
      !event.pesticide_name &&
      !event.operation &&
      !event.observation &&
      !event.stage &&
      !event.cost_category &&
      !event.harvest_method
    ) {
      if (category === 'protection') {
        const parts = [asCleanString(event.purpose), asCleanString(event.target)].filter(Boolean);
        if (parts.length > 0) return parts.join(' · ');
      }
      if (category === 'irrigation') {
        const alt = asCleanString(event.method) ?? asCleanString(event.water_depth_description);
        if (alt) return alt;
      }
    }
    return explicit;
  }
  if (category === 'protection') {
    const parts = [asCleanString(event.purpose), asCleanString(event.target)].filter(Boolean);
    if (parts.length > 0) return parts.join(' · ');
  }
  if (category === 'irrigation') {
    const alt = asCleanString(event.method) ?? asCleanString(event.water_depth_description);
    if (alt) return alt;
  }
  if (category === 'tillage') {
    const alt = asCleanString(event.method);
    if (alt) return `${alt}整地`;
  }
  if (category === 'harvest') return '作物收获';
  if (category === 'sale') return '农产品销售';
  return EVENT_NAMES[category] ?? display(event.category);
}

export function eventQuantityValue(event: Record<string, JsonValue>): JsonValue | undefined {
  if (event.category === 'cost') return event.amount;
  if (event.category === 'sale') return event.reported_revenue;
  return event.quantity ?? event.water_quantity ?? event.dosage;
}

export function eventQuantityObject(event: Record<string, JsonValue>): Record<string, JsonValue> {
  return asRecordObject(eventQuantityValue(event));
}

export function numericText(amount: Record<string, JsonValue>): string {
  if (Array.isArray(amount.bounds) && amount.bounds.length === 2 && amount.bounds.every(Number.isFinite)) {
    return amount.bounds.join('–');
  }
  return asFiniteNumber(amount.value)?.toString() ?? '';
}

function normalizeRawMeasurement(raw: string): string {
  return raw
    .replace(/(\d)(元|斤|公斤|kg|g|L|mL)/g, '$1 $2')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

export function formatMeasurementParts(value: JsonValue | undefined, approximate = false) {
  if (value == null) return null;
  const amount = asRecordObject(value);
  const raw = asCleanString(amount.raw) ?? asCleanString(value) ?? (typeof value === 'number' ? String(value) : null);
  const number = numericText(amount);
  const unit = asCleanString(amount.unit) ?? '';
  const prefix = approximate || /约|大概|左右/.test(raw ?? '') ? '约' : '';
  let primary = number ? `${prefix}${number}${unit ? ` ${unit}` : ''}` : (raw ? normalizeRawMeasurement(raw) : null);
  if (!primary) return null;
  if (amount.basis === 'per_mu' && !/每亩|[/／]亩|亩用|亩产/.test(primary)) {
    primary += number && unit ? '/亩' : '（每亩）';
  }
  return { primary, basis: amount.basis === 'total' && !/总量|合计|总共/.test(primary) ? '总量' : null };
}

export function measurementText(value: JsonValue | undefined, approximate = false) {
  const parts = formatMeasurementParts(value, approximate);
  return parts ? [parts.primary, parts.basis].filter(Boolean).join(' ') : '';
}

export function sowingFacts(sowing: Record<string, JsonValue>, meta: Record<string, JsonValue> = {}) {
  const facts: { key: string; label: string; text: string }[] = [];
  const scope = sowing.seed_quantity_scope === 'nursery' ? '秧田' : sowing.seed_quantity_scope === 'main_field' ? '大田' : '';
  const labels = { planting_method: '种植方式', nursery_method: '育秧方式', nursery_sowing_date: '育秧播期',
    field_sowing_date: '大田播期', transplanting_date: '移栽日期', seed_quantity: `${scope}播量`,
    base_seedlings_wan_per_mu: '基本苗（万株/亩）' };
  for (const [key, label] of Object.entries(labels)) {
    const info = asRecordObject(meta[`sowing_info.${key}`]);
    const approx = info.precision === 'approximate';
    const v = sowing[key];
    const text = key === 'seed_quantity' ? measurementText(v, approx) : v != null ? `${approx ? '约' : ''}${v}` : '';
    const shown = text || asCleanString(info.raw);
    if (shown) facts.push({ key, label, text: key.endsWith('_date') ? displayDateText(shown) : shown });
  }
  return facts;
}

// 只转换日历中的月、日记号，证据、农历和品种名保持原文。
const dateNumbers = new Map<string, string>();
for (let i = 1; i <= 31; i++) {
  const digits = '零一二三四五六七八九';
  const name = (i >= 20 ? digits[Math.floor(i / 10)] : '') + (i >= 10 ? '十' : '') + (i % 10 ? digits[i % 10] : '');
  dateNumbers.set(name, String(i));
}

export function displayDateText(text: string) {
  if (/农历|阴历|正月|腊月|月初[一二三四五六七八九十]/.test(text)) return text;
  return text.replace(/[一二三四五六七八九十]+(?=[月日号])/g, token => dateNumbers.get(token) ?? token);
}

export function eventSortKey(event: Record<string, JsonValue>, context: Record<string, JsonValue>) {
  const exact = asCleanString(event.date);
  if (exact) return exact;
  const raw = displayDateText(asCleanString(event.date_raw) ?? '');
  // 月内位置只用于列表排序，不生成或写回推测的日期。
  const match = /^(?:大约|约)?(?:(\d{4})年)?(\d{1,2})月(\d{1,2}|上旬|中旬|下旬|初|底|末)?/.exec(raw);
  if (!match) return '9999';
  const month = Number(match[2]);
  const day = match[3] ?? '';
  const position = Number(day) || ({ 初: 1, 上旬: 5, 中旬: 15, 下旬: 25, 底: 31, 末: 31 } as Record<string, number>)[day] || 0;
  const label = String(context.season_label ?? '');
  const years = label.match(/(?:19|20)\d{2}/g);
  const harvestYear = Number(context.crop_year ?? years?.at(-1));
  const winter = context.wheat_type === 'winter' || label.includes('冬小麦');
  const year = match[1] ?? (harvestYear ? harvestYear - Number(winter && month >= 8) : 9998);
  return `${year}-${String(month).padStart(2, '0')}-${String(position).padStart(2, '0')}`;
}

export function operationGroupLabel(events: Record<string, JsonValue>[]) {
  const parcels = events.map(e => Array.isArray(e.parcel_uids) ? [...e.parcel_uids].sort().join(',') : '');
  if (parcels.every(Boolean) && new Set(parcels).size > 1) return '同批次分田差异化作业';
  if (events.every(e => e.category === 'fertilization')) return '同批次施肥';
  return '同批次作业';
}

export function extractEventTiming(event: Record<string, JsonValue>, approximate = false): {
  primary: string;
  secondary: string | null;
  isUnknownDate: boolean;
} {
  const exactDate = asCleanString(event.date);
  const rawDate = asCleanString(event.date_raw);
  const period = asCleanString(event.period);
  const growthStage = asCleanString(event.growth_stage);
  const stageHint = [period, growthStage && growthStage !== period ? `${growthStage}${growthStage.endsWith('期') ? '' : '期'}` : null]
    .filter(Boolean)
    .join(' · ');

  if (exactDate) {
    return { primary: approximate ? `约${exactDate}` : exactDate, secondary: stageHint || null, isUnknownDate: false };
  }
  if (rawDate) {
    return { primary: displayDateText(rawDate), secondary: stageHint || null, isUnknownDate: false };
  }
  if (stageHint) {
    return { primary: stageHint, secondary: '日期待补', isUnknownDate: true };
  }
  const category = typeof event.category === 'string' ? event.category : '';
  if (category === 'cost' || category === 'sale') {
    return { primary: '本季核算', secondary: null, isUnknownDate: true };
  }
  return { primary: '日期待补', secondary: null, isUnknownDate: true };
}

export function extractEventStructuredDetails(
  event: Record<string, JsonValue>,
  displayedTitle?: string,
): { specs: string[]; note: string | null } {
  const specs: string[] = [];
  const titleText = (displayedTitle ?? eventDisplayTitle(event)).trim();
  const push = (text: string | null) => {
    if (text && text !== titleText && !specs.includes(text)) specs.push(text);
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

  // Protection details (omit purpose/target if already surfaced cleanly in displayedTitle)
  const purpose = asCleanString(event.purpose);
  const target = asCleanString(event.target);
  if (purpose && !titleText.includes(purpose)) push(purpose);
  if (target && !titleText.includes(target)) push(`对象：${target}`);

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

  const rawNote = asCleanString(event.notes);
  const note = rawNote && rawNote !== titleText ? rawNote : null;
  return { specs, note };
}

export function extractEventDetailTags(event: Record<string, JsonValue>): string[] {
  const { specs, note } = extractEventStructuredDetails(event);
  return note ? [...specs, note] : specs;
}

export interface SeasonCostItem {
  id: string;
  label: string;
  displayText: string;
  midValue: number | null;
}

export interface SeasonAgronomicSummary {
  totalEvents: number;
  fieldOpCount: number;
  economicCount: number;
  yieldPrimary: string | null;
  yieldSub: string | null;
  fertCount: number;
  fertPrimary: string | null;
  fertSub: string | null;
  protectionCount: number;
  protectionTargets: string[];
  irrigationCount: number;
  tillageCount: number;
  costCount: number;
  costPrimary: string | null;
  costSub: string | null;
  costItems: SeasonCostItem[];
  salePrimary: string | null;
  saleSub: string | null;
}

function parsePerMuCostRange(amount: Record<string, JsonValue>): { low: number; high: number; approx: boolean } | null {
  const unit = asCleanString(amount.unit) ?? '';
  const raw = asCleanString(amount.raw) ?? '';
  const isYuan = unit === '元' || unit === '元/亩' || /元/.test(raw);
  const isPerMu = amount.basis === 'per_mu' || unit.endsWith('/亩') || /[/／]亩|每亩/.test(raw);
  if (!isYuan || !isPerMu) return null;

  if (Array.isArray(amount.bounds) && amount.bounds.length === 2 && amount.bounds.every(Number.isFinite)) {
    const [lo, hi] = amount.bounds as number[];
    return { low: lo, high: hi, approx: true };
  }
  const rangeMatch = /(\d+(?:\.\d+)?)\s*[-–—~～至]\s*(\d+(?:\.\d+)?)/.exec(raw);
  if (rangeMatch) {
    const lo = Number(rangeMatch[1]);
    const hi = Number(rangeMatch[2]);
    if (Number.isFinite(lo) && Number.isFinite(hi) && lo <= hi) {
      return { low: lo, high: hi, approx: true };
    }
  }
  const val = asFiniteNumber(amount.value);
  if (val !== null) {
    return { low: val, high: val, approx: /约|大概|左右|不到|低于|以上|多/.test(raw) };
  }
  return null;
}

function formatCompactYuan(n: number): string {
  return Number.isInteger(n) ? n.toLocaleString('zh-CN') : Number(n.toFixed(1)).toLocaleString('zh-CN');
}

export function computeSeasonSummary(
  entries: Array<{ value: Record<string, JsonValue>; fieldMeta?: Record<string, JsonValue> }>,
): SeasonAgronomicSummary {
  let fieldOpCount = 0;
  let economicCount = 0;

  let yieldPrimary: string | null = null;
  let yieldSub: string | null = null;

  let fertCount = 0;
  const fertNames: string[] = [];
  const fertMeasures: Array<{ val: number; unit: string; basis: string; approx: boolean }> = [];

  let protectionCount = 0;
  const protectionTargets: string[] = [];
  let irrigationCount = 0;
  let tillageCount = 0;

  let costCount = 0;
  let costLowSum = 0;
  let costHighSum = 0;
  let costSummedCount = 0;
  let costApprox = false;
  const costItems: SeasonCostItem[] = [];

  let salePrimary: string | null = null;
  let saleSub: string | null = null;

  for (const entry of entries) {
    const ev = entry.value;
    const cat = typeof ev.category === 'string' ? ev.category : '';
    const id = typeof ev.event_id === 'string' ? ev.event_id : '';
    const isApprox = (key: string) =>
      asRecordObject(entry.fieldMeta?.[`events[${JSON.stringify(id)}].${key}`]).precision === 'approximate';

    if (ECONOMIC_CATEGORIES.has(cat)) economicCount += 1;
    else fieldOpCount += 1;

    if (cat === 'harvest') {
      const text = measurementText(ev.quantity, isApprox('quantity'));
      if (text) {
        yieldPrimary = text;
        const timing = extractEventTiming(ev, isApprox('date'));
        const method = asCleanString(ev.harvest_method);
        yieldSub = [timing.isUnknownDate ? null : timing.primary, method].filter(Boolean).join(' · ') || null;
      }
    } else if (cat === 'fertilization') {
      fertCount += 1;
      const name = asCleanString(ev.fertilizer_name);
      if (name) {
        const shortName = name.replace(/[（(].*?[）)]/g, '').trim() || name;
        if (!fertNames.includes(shortName)) fertNames.push(shortName);
      }
      const qty = asRecordObject(ev.quantity);
      const val = asFiniteNumber(qty.value);
      const unit = asCleanString(qty.unit);
      const basis = asCleanString(qty.basis) ?? 'unknown';
      const raw = asCleanString(qty.raw) ?? '';
      if (val !== null && unit) {
        fertMeasures.push({ val, unit, basis, approx: isApprox('quantity') || /约|大概|左右|不到|多/.test(raw) });
      }
    } else if (cat === 'protection') {
      protectionCount += 1;
      const target = asCleanString(ev.target);
      const purpose = asCleanString(ev.purpose);
      const tag = target && target !== '虫害' && target !== '病害' ? target : (purpose ?? target);
      if (tag && !protectionTargets.includes(tag)) protectionTargets.push(tag);
    } else if (cat === 'irrigation') {
      irrigationCount += 1;
    } else if (cat === 'tillage') {
      tillageCount += 1;
    } else if (cat === 'cost') {
      costCount += 1;
      const label = asCleanString(ev.cost_category) ?? asCleanString(ev.notes) ?? '其他费用';
      const amtObj = asRecordObject(ev.amount);
      const priceObj = asRecordObject(ev.unit_price);
      const displayVal = measurementText(ev.amount, isApprox('amount')) || measurementText(ev.unit_price, isApprox('unit_price'));
      const parsed = parsePerMuCostRange(amtObj) ?? parsePerMuCostRange(priceObj);
      if (parsed) {
        costLowSum += parsed.low;
        costHighSum += parsed.high;
        costSummedCount += 1;
        if (parsed.approx) costApprox = true;
      }
      if (displayVal) {
        costItems.push({
          id: id || `${label}-${costCount}`,
          label,
          displayText: displayVal,
          midValue: parsed ? (parsed.low + parsed.high) / 2 : null,
        });
      }
    } else if (cat === 'sale') {
      const price = measurementText(ev.unit_price, isApprox('unit_price'));
      const rev = measurementText(ev.reported_revenue, isApprox('reported_revenue'));
      const qty = measurementText(ev.quantity, isApprox('quantity'));
      if (rev) {
        salePrimary = rev;
        saleSub = [price, qty].filter(Boolean).join(' · ') || null;
      } else if (price) {
        salePrimary = price;
        saleSub = qty || null;
      }
    }
  }

  // Format fertilization summary only when units & bases match cleanly
  let fertPrimary: string | null = null;
  let fertSub: string | null = null;
  if (fertCount > 0) {
    const units = new Set(fertMeasures.map((m) => `${m.unit}|${m.basis}`));
    if (fertMeasures.length > 0 && units.size === 1) {
      const total = Number(fertMeasures.reduce((acc, m) => acc + m.val, 0).toFixed(2));
      const { unit, basis } = fertMeasures[0];
      const anyApprox = fertMeasures.some((m) => m.approx);
      const suffix = basis === 'per_mu' ? ` ${unit}/亩` : basis === 'total' ? ` ${unit} 总量` : ` ${unit}`;
      fertPrimary = `${anyApprox ? '约 ' : ''}${total}${suffix}`;
      const partialNote = fertMeasures.length < fertCount ? `（含 ${fertMeasures.length}/${fertCount} 次可计）` : '';
      fertSub = `${fertCount} 次${fertNames.length ? ` · 含${fertNames.slice(0, 3).join('、')}` : ''}${partialNote}`;
    } else {
      fertPrimary = `${fertCount} 次施肥`;
      fertSub = fertNames.length ? `含${fertNames.slice(0, 3).join('、')}` : null;
    }
  }

  // Sort cost items descending by value so biggest drivers appear first
  costItems.sort((a, b) => (b.midValue ?? -1) - (a.midValue ?? -1));

  let costPrimary: string | null = null;
  let costSub: string | null = null;
  if (costCount > 0) {
    if (costSummedCount > 0) {
      const isRange = costHighSum > costLowSum;
      const prefix = costApprox || costSummedCount < costCount ? '约 ' : '';
      costPrimary = isRange
        ? `${prefix}${formatCompactYuan(costLowSum)}–${formatCompactYuan(costHighSum)} 元/亩`
        : `${prefix}${formatCompactYuan(costLowSum)} 元/亩`;
      costSub =
        costSummedCount < costCount
          ? `${costSummedCount}/${costCount} 项亩均成本可计`
          : `共 ${costCount} 项亩均成本`;
    } else {
      costPrimary = `${costCount} 项费用`;
      costSub = costItems[0] ? `${costItems[0].label} ${costItems[0].displayText}` : null;
    }
  }

  return {
    totalEvents: entries.length,
    fieldOpCount,
    economicCount,
    yieldPrimary,
    yieldSub,
    fertCount,
    fertPrimary,
    fertSub,
    protectionCount,
    protectionTargets,
    irrigationCount,
    tillageCount,
    costCount,
    costPrimary,
    costSub,
    costItems,
    salePrimary,
    saleSub,
  };
}

function eventIdFromPath(path: string): string | null {
  const match = /^events\[("(?:[^"\\]|\\.)*")\](?:\.|$)/.exec(path);
  if (!match) return null;
  try { return JSON.parse(match[1]); } catch { return null; }
}

export function eventQuotes(sources: Record<string, JsonValue>[] = []) {
  const quotes = new Map<string, string[]>();
  for (const source of sources) {
    if (!source.attachment_id || typeof source.raw !== 'string' || typeof source.field !== 'string') continue;
    const id = eventIdFromPath(source.field);
    if (!id) continue;
    const texts = quotes.get(id) ?? [];
    const time = asFiniteNumber(source.start_seconds);
    const quote = `${time === null ? '' : `${time.toFixed(1)} 秒 · `}${source.raw}`;
    if (!texts.includes(quote)) texts.push(quote);
    quotes.set(id, texts);
  }
  return quotes;
}

export function eventStates(meta: Record<string, JsonValue>): Map<string, string[]> {
  const states = new Map<string, Set<string>>();
  Object.entries(meta).forEach(([path, value]) => {
    const id = eventIdFromPath(path);
    if (!id) return;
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
  let seedSummary: string | null = null;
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
  const notesBySeason = new Map<string, string[]>();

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

    const sowingMeta = item.field_meta ?? asRecordObject(asRecordObject(body.metadata).field_meta);
    const facts = new Map(sowingFacts(sowing, sowingMeta).map(fact => [fact.key, fact]));
    const seed = facts.get('seed_quantity');
    if (seed) seedSummary = seed.label === '播量' ? seed.text : `${seed.label} ${seed.text}`;
    plantingMethod = asCleanString(sowing.planting_method) ?? plantingMethod;
    const tpDate = facts.get('transplanting_date')?.text;
    const sowDate = facts.get('field_sowing_date')?.text;
    const nurseryDate = facts.get('nursery_sowing_date')?.text;
    if (tpDate) {
      plantingDate = tpDate;
      plantingDateKind = '移栽';
    } else if (sowDate) {
      plantingDate = sowDate;
      plantingDateKind = '直播';
    } else if (nurseryDate) {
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
      const seasonKey = item.season_id ?? item.id;
      const cleanNotes = body.notes
        .map((n) => asCleanString(n))
        .filter((n): n is string => Boolean(n));
      notesBySeason.set(seasonKey, cleanNotes);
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
    seedSummary,
    spacingSummary: spacingParts.length ? spacingParts.join(' · ') : null,
    tillageSummary: tillageParts.length ? tillageParts.join(' · ') : null,
    waterSummary: waterParts.length ? waterParts.join(' · ') : null,
    soilSummary: soilParts.length ? soilParts.join(' · ') : null,
    notes: [...new Set([...notesBySeason.values()].flat())],
  };
}

export function buildQuantityPayload(
  category: string,
  qtyValue: string,
  qtyUnit: string,
  qtyBasis: 'per_mu' | 'total' | 'unknown',
): JsonValue | undefined {
  if (!QUANTITY_CATEGORIES.has(category) && category !== 'cost' && category !== 'sale') return undefined;
  const trimmedVal = qtyValue.trim();
  const trimmedUnit = qtyUnit.trim();
  if (!trimmedVal && !trimmedUnit) return null;
  if (trimmedVal) {
    const range = /^(\d+(?:\.\d+)?)\s*[-–—~～至]\s*(\d+(?:\.\d+)?)$/.exec(trimmedVal);
    if (range) {
      const bounds = [Number(range[1]), Number(range[2])];
      if (!bounds.every(Number.isFinite) || bounds[0] > bounds[1]) throw new Error('请按从小到大填写区间。');
      return { bounds, basis: qtyBasis, unit: trimmedUnit || null, raw: `${trimmedVal} ${trimmedUnit}`.trim() };
    }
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
  throw new Error('请填写数值或区间，例如 20–30；清空时请同时清空单位。');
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
