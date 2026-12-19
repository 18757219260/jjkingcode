import type { JsonValue } from '@/generated/protocol';
import { asRecordObject, buildQuantityPayload, numericText } from './agriHelpers';

type Event = Record<string, JsonValue>;

function inputPair(value: JsonValue | undefined) {
  const amount = asRecordObject(value);
  const unit = typeof amount.unit === 'string' ? amount.unit : '';
  return {
    number: numericText(amount),
    unit: amount.basis === 'per_mu' && !unit.endsWith('/亩') ? `${unit}/亩` : unit,
    raw: typeof amount.raw === 'string' ? amount.raw : '',
  };
}

export function tradeFields(event: Event = {}) {
  return {
    unit_price: inputPair(event.unit_price),
    sold_quantity: inputPair(event.category === 'sale' ? event.quantity : null),
    amount: inputPair(event.category === 'sale' ? event.reported_revenue : event.amount),
  };
}

export type TradeFields = ReturnType<typeof tradeFields>;

export function tradePatch(category: string, current: TradeFields, original = tradeFields()) {
  const patch: Event = {};
  if (category !== 'cost' && category !== 'sale') return patch;
  for (const key of ['unit_price', 'sold_quantity', 'amount'] as const) {
    if (key === 'sold_quantity' && category !== 'sale') continue;
    const { number, unit } = current[key];
    if (number === original[key].number && unit === original[key].unit) continue;
    const target = key === 'amount' && category === 'sale' ? 'reported_revenue' : key;
    if (!number.trim()) {
      if (!original[key].number && unit.trim()) throw new Error('请填写对应的数值或区间。');
      patch[target] = null;
      continue;
    }
    const cleanUnit = unit.trim() || (key === 'amount' ? '元' : '');
    if (!cleanUnit) throw new Error(key === 'unit_price' ? '请填写计价单位，例如元/袋。' : '请填写售出数量单位。');
    patch[target] = buildQuantityPayload(
      category,
      number,
      cleanUnit,
      key === 'unit_price' || cleanUnit.endsWith('/亩') ? 'unknown' : 'total',
    );
  }
  return patch;
}

const INPUT_CLASS =
  'h-8 rounded-md border border-input bg-card px-2.5 text-xs text-foreground outline-none transition-[border-color,box-shadow] duration-150 focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14';

export function AgriTradeFields({
  category,
  prefix,
  fields,
  onChange,
}: {
  category: string;
  prefix: string;
  fields: TradeFields;
  onChange: (value: TradeFields) => void;
}) {
  if (category !== 'cost' && category !== 'sale') return null;
  const sale = category === 'sale';
  const row = (key: keyof TradeFields, label: string, unitLabel: string, placeholder: string) => {
    const pair = fields[key];
    const update = (name: 'number' | 'unit', value: string) =>
      onChange({ ...fields, [key]: { ...pair, [name]: value } });
    return (
      <div className="grid items-center gap-2 sm:grid-cols-[7.5rem_1fr_1fr]">
        <span className="text-xs text-muted-foreground">{label}</span>
        <input
          aria-label={`${prefix} ${key === 'unit_price' ? '单价' : label}`}
          value={pair.number}
          placeholder="数值或区间"
          onChange={(e) => update('number', e.target.value)}
          className={`${INPUT_CLASS} w-full tabular-nums`}
        />
        <input
          aria-label={`${prefix} ${unitLabel}`}
          value={pair.unit}
          placeholder={placeholder}
          onChange={(e) => update('unit', e.target.value)}
          className={`${INPUT_CLASS} w-full`}
        />
        {pair.raw && !pair.number && (
          <span className="text-xs text-muted-foreground sm:col-span-3 sm:pl-[8rem]">
            原述：{pair.raw}
          </span>
        )}
      </div>
    );
  };
  return (
    <div className="space-y-2 sm:col-span-full">
      {row('unit_price', sale ? '销售单价' : '采购或服务单价', '计价单位', sale ? '元/斤' : '元/袋、元/亩')}
      {sale && row('sold_quantity', '售出数量', '售出单位', '斤、公斤')}
      {row('amount', sale ? '实际收入' : '实际支出', '金额单位', '元')}
    </div>
  );
}
