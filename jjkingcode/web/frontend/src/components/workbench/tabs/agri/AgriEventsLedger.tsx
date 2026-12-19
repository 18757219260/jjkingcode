import { AgriTradeFields, type TradeFields } from './AgriTradeFields';
import { Layers, Lock, Pencil, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { display } from '@/components/Feedback';
import type { EventEntry } from './agriTypes';
import {
  ECONOMIC_CATEGORIES,
  EVENT_BADGE_STYLES,
  EVENT_NAMES,
  QUANTITY_CATEGORIES,
  asRecordObject,
  eventDisplayTitle,
  eventQuantityValue,
  extractEventStructuredDetails,
  extractEventTiming,
  measurementText,
  operationGroupLabel,
} from './agriHelpers';

interface AgriEventsLedgerProps {
  entries: Array<[string, EventEntry]>;
  showPlotName: boolean;
  showSeasonSublabel: boolean;
  groupByDomain?: boolean;
  seasonLocked?: boolean;
  saving: boolean;
  editingEventId: string | null;
  editDate: string;
  editContent: string;
  editQtyValue: string;
  editQtyUnit: string;
  editQtyBasis: 'per_mu' | 'total' | 'unknown';
  trade: TradeFields;
  onTradeChange: (trade: TradeFields) => void;
  editNotes: string;
  onChangeEditDate: (v: string) => void;
  onChangeEditContent: (v: string) => void;
  onChangeEditQtyValue: (v: string) => void;
  onChangeEditQtyUnit: (v: string) => void;
  onChangeEditQtyBasis: (v: 'per_mu' | 'total' | 'unknown') => void;
  onChangeEditNotes: (v: string) => void;
  onStartEdit: (id: string, event: EventEntry['value']) => void;
  onSaveEdit: (recordId: string, eventId: string, seasonId: string | null, category: string) => void;
  onCancelEdit: () => void;
  onDeleteEvent: (recordId: string, eventId: string, seasonId: string | null) => void;
  selectedEventIds?: Set<string>;
  onToggleSelectEvent?: (eventId: string) => void;
}

function formatScopeNotes(event: EventEntry['value']): string[] {
  const items: string[] = [];
  const scope = typeof event.parcel_scope === 'string' ? event.parcel_scope : 'unknown';
  const parcelUids = Array.isArray(event.parcel_uids) ? event.parcel_uids : [];
  const coveredMu = typeof event.covered_area_mu === 'number' ? event.covered_area_mu : null;
  const rateTiers = Array.isArray(event.rate_tiers) ? event.rate_tiers : [];

  if (scope === 'whole_season') {
    items.push('整季全田');
  } else if (scope === 'selected_parcels' && parcelUids.length > 0) {
    items.push(`指定 ${parcelUids.length} 块田`);
  } else if (scope === 'partial_area') {
    items.push('局部作业');
  }
  if (coveredMu !== null && coveredMu > 0) {
    items.push(`覆盖 ${coveredMu} 亩`);
  }
  if (rateTiers.length > 0) {
    items.push(`分档 ${rateTiers.length} 档`);
  }
  return items;
}

interface GroupedBlock {
  groupKey: string | null;
  items: Array<[string, EventEntry]>;
}

function buildOperationGroups(entries: Array<[string, EventEntry]>): GroupedBlock[] {
  const groupedBlocks: GroupedBlock[] = [];
  const groupIndexMap = new Map<string, number>();

  for (const pair of entries) {
    const rawGrp = pair[1].value.operation_group;
    const grp =
      typeof rawGrp === 'string' && rawGrp.trim()
        ? JSON.stringify([pair[1].plotId, pair[1].seasonId ?? pair[1].recordId, rawGrp.trim()])
        : null;
    if (grp && groupIndexMap.has(grp)) {
      groupedBlocks[groupIndexMap.get(grp)!].items.push(pair);
    } else {
      if (grp) groupIndexMap.set(grp, groupedBlocks.length);
      groupedBlocks.push({ groupKey: grp, items: [pair] });
    }
  }
  return groupedBlocks;
}

export function AgriEventsLedger({
  entries,
  showPlotName,
  showSeasonSublabel,
  groupByDomain = true,
  seasonLocked = false,
  saving,
  editingEventId,
  editDate,
  editContent,
  editQtyValue,
  editQtyUnit,
  editQtyBasis,
  trade,
  onTradeChange,
  editNotes,
  onChangeEditDate,
  onChangeEditContent,
  onChangeEditQtyValue,
  onChangeEditQtyUnit,
  onChangeEditQtyBasis,
  onChangeEditNotes,
  onStartEdit,
  onSaveEdit,
  onCancelEdit,
  onDeleteEvent,
  selectedEventIds,
  onToggleSelectEvent,
}: AgriEventsLedgerProps) {
  const fieldEntries = entries.filter(([, e]) => !ECONOMIC_CATEGORIES.has(String(e.value.category ?? '')));
  const economicEntries = entries.filter(([, e]) => ECONOMIC_CATEGORIES.has(String(e.value.category ?? '')));
  const shouldSplitSections = groupByDomain && fieldEntries.length > 0 && economicEntries.length > 0;

  const sections: Array<{ key: string; heading: string | null; blocks: GroupedBlock[] }> = shouldSplitSections
    ? [
        { key: 'field', heading: `田间农事作业（${fieldEntries.length} 条）`, blocks: buildOperationGroups(fieldEntries) },
        { key: 'economic', heading: `成本与销售核算（${economicEntries.length} 项）`, blocks: buildOperationGroups(economicEntries) },
      ]
    : [{ key: 'all', heading: null, blocks: buildOperationGroups(entries) }];

  const renderRow = (id: string, entry: EventEntry, isMultiGroup: boolean) => {
    const event = entry.value;
    const category = String(event.category ?? '');
    const isEditing = editingEventId === id;

    if (isEditing) {
      return (
        <tr key={id} className="block bg-background/80 sm:table-row">
          <td colSpan={4} className="block p-3.5 sm:table-cell">
            <div className="space-y-3 text-xs">
              <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-border/60 pb-2">
                <span className="font-serif text-sm font-semibold text-foreground">
                  编辑{EVENT_NAMES[category] ?? display(category)}
                </span>
                <span className="text-xs text-muted-foreground">
                  {display(entry.context.plot_name ?? '未关联地块')} · {display(entry.context.season_label ?? '未关联作季')}
                </span>
              </div>
              <div className="grid gap-2.5 sm:grid-cols-3">
                <label className="grid gap-1">
                  <span className="text-muted-foreground">日期</span>
                  <Input
                    type="date"
                    aria-label="编辑日期"
                    className="h-8 text-xs"
                    value={editDate}
                    onChange={(e) => onChangeEditDate(e.target.value)}
                  />
                </label>
                <label className="grid gap-1 sm:col-span-2">
                  <span className="text-muted-foreground">内容（肥料 / 药剂 / 作业）</span>
                  <Input
                    aria-label="编辑内容"
                    className="h-8 text-xs"
                    value={editContent}
                    onChange={(e) => onChangeEditContent(e.target.value)}
                  />
                </label>
              </div>
              <AgriTradeFields prefix="编辑" category={category} fields={trade} onChange={onTradeChange} />
              {!editDate && !!event.date_raw && (
                <p className="text-xs text-muted-foreground">时间原述：{String(event.date_raw)}</p>
              )}
              {QUANTITY_CATEGORIES.has(category) && !editQtyValue && !!asRecordObject(eventQuantityValue(event)).raw && (
                <p className="text-xs text-muted-foreground">
                  用量原述：{String(asRecordObject(eventQuantityValue(event)).raw)}
                </p>
              )}
              {QUANTITY_CATEGORIES.has(category) && (
                <div className="grid gap-2.5 sm:grid-cols-3">
                  <label className="grid gap-1">
                    <span className="text-muted-foreground">用量 / 金额</span>
                    <Input
                      type="text"
                      placeholder="数值或区间"
                      aria-label="编辑数值"
                      className="h-8 text-xs tabular-nums"
                      value={editQtyValue}
                      onChange={(e) => onChangeEditQtyValue(e.target.value)}
                    />
                  </label>
                  <label className="grid gap-1">
                    <span className="text-muted-foreground">单位</span>
                    <Input
                      aria-label="编辑单位"
                      className="h-8 text-xs"
                      value={editQtyUnit}
                      onChange={(e) => onChangeEditQtyUnit(e.target.value)}
                    />
                  </label>
                  <div className="grid gap-1">
                    <span className="text-muted-foreground">统计基准</span>
                    <Select
                      value={editQtyBasis}
                      onValueChange={(value) => onChangeEditQtyBasis(value as 'per_mu' | 'total' | 'unknown')}
                    >
                      <SelectTrigger aria-label="编辑基准" size="sm" className="h-8 w-full min-w-0 text-xs">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="total">总量</SelectItem>
                        <SelectItem value="per_mu">每亩</SelectItem>
                        <SelectItem value="unknown">基准未知</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>
              )}
              {category !== 'sale' && (
                <label className="grid gap-1">
                  <span className="text-muted-foreground">备注</span>
                  <Input
                    aria-label="编辑备注"
                    className="h-8 text-xs"
                    value={editNotes}
                    onChange={(e) => onChangeEditNotes(e.target.value)}
                  />
                </label>
              )}
              <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-8 px-3 text-xs"
                  disabled={saving}
                  onClick={onCancelEdit}
                >
                  取消
                </Button>
                <Button
                  type="button"
                  size="sm"
                  className="ink-primary-btn h-8 px-3.5 text-xs"
                  disabled={saving}
                  onClick={() => onSaveEdit(entry.recordId, id, entry.seasonId, category)}
                >
                  {saving ? '保存中…' : '保存'}
                </Button>
              </div>
            </div>
          </td>
        </tr>
      );
    }

    const mainTitle = eventDisplayTitle(event);
    const { specs, note } = extractEventStructuredDetails(event, mainTitle);
    const scopeNotes = formatScopeNotes(event);
    const isApproximate = (key: string) =>
      asRecordObject(entry.fieldMeta?.[`events[${JSON.stringify(id)}].${key}`]).precision === 'approximate';
    const timing = extractEventTiming(event, isApproximate('date'));
    const measures =
      category === 'sale'
        ? [
            ['单价', 'unit_price'],
            ['售出', 'quantity'],
            ['收入', 'reported_revenue'],
          ]
        : category === 'cost'
          ? [
              ['单价', 'unit_price'],
              ['支出', 'amount'],
            ]
          : [['', category === 'irrigation' ? 'water_quantity' : category === 'protection' ? 'dosage' : 'quantity']];
    const amounts = measures
      .map(([label, key]) => ({ label, text: measurementText(event[key], isApproximate(key)) }))
      .filter((row) => row.text);
    const badgeStyle = EVENT_BADGE_STYLES[category] ?? 'bg-secondary text-muted-foreground';

    return (
      <tr
        key={id}
        className={`group grid grid-cols-[1fr_auto] gap-x-2 gap-y-1.5 px-3 py-3 transition-colors duration-150 hover:bg-muted/35 sm:table-row sm:p-0 ${isMultiGroup ? 'bg-agri/[0.025]' : ''}`}
      >
        {/* Column 1: Timing / Period */}
        <td
          className={`col-start-1 row-start-1 block align-top sm:table-cell sm:w-[6.75rem] sm:whitespace-nowrap sm:py-3 sm:pr-2 sm:pl-3 ${isMultiGroup ? 'sm:pl-5' : ''}`}
        >
          <div className="flex items-start gap-2">
            {onToggleSelectEvent && (
              <input
                type="checkbox"
                className="mt-0.5 shrink-0"
                aria-label={`选择农事事件 ${mainTitle}`}
                checked={selectedEventIds?.has(id) ?? false}
                onChange={() => onToggleSelectEvent(id)}
              />
            )}
            <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5 sm:block">
              <div
                className={`text-xs leading-snug tabular-nums ${
                  timing.isUnknownDate && !timing.secondary
                    ? 'text-muted-foreground'
                    : 'font-medium text-foreground'
                }`}
              >
                {timing.primary}
              </div>
              {timing.secondary && (
                <div className="text-xs leading-snug text-muted-foreground sm:mt-0.5">{timing.secondary}</div>
              )}
              {(showPlotName || showSeasonSublabel) && (
                <div className="max-w-44 truncate text-xs text-muted-foreground/85 sm:mt-1 sm:max-w-32">
                  {showPlotName
                    ? `${display(entry.context.plot_name ?? '未关联地块')} · ${display(entry.context.season_label ?? '未关联作季')}`
                    : display(entry.context.season_label ?? '未关联作季')}
                </div>
              )}
            </div>
          </div>
        </td>

        {/* Column 2: Category + Concrete Operation Title + Structured Specs + Distinct Note */}
        <td className="col-span-2 row-start-2 block align-top sm:table-cell sm:px-2.5 sm:py-3">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <span
              className={`inline-flex shrink-0 items-center rounded px-1.5 py-0.5 text-xs font-medium leading-tight ${badgeStyle}`}
            >
              {EVENT_NAMES[category] ?? display(event.category)}
            </span>
            <span className="text-sm font-medium leading-snug text-foreground">{mainTitle}</span>
          </div>

          {(specs.length > 0 || scopeNotes.length > 0 || entry.states.length > 0) && (
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs leading-relaxed text-muted-foreground">
              {specs.map((spec, idx) => (
                <span key={idx}>{spec}</span>
              ))}
              {scopeNotes.map((st) => (
                <span key={st} className="font-medium text-mineral">
                  {st}
                </span>
              ))}
              {entry.states.map((st, idx) => (
                <span key={`st-${idx}`} className="font-medium text-ochre">
                  {st}
                </span>
              ))}
            </div>
          )}

          {note && (
            <p className="mt-1.5 border-l-2 border-border pl-2 text-xs leading-relaxed text-muted-foreground">
              {note}
            </p>
          )}

          {!!entry.quotes?.length && (
            <details className="mt-1.5 text-xs text-muted-foreground">
              <summary className="cursor-pointer select-none hover:text-foreground">
                原文依据（{entry.quotes.length}）
              </summary>
              <div className="mt-1 space-y-1 border-l-2 border-agri/35 pl-2.5 text-foreground/85">
                {entry.quotes.map((quote) => (
                  <p key={quote} className="break-words leading-relaxed">
                    {quote}
                  </p>
                ))}
              </div>
            </details>
          )}
        </td>

        {/* Column 3: Clean Right-Aligned Measurement */}
        <td className="col-start-2 row-start-1 block whitespace-nowrap text-right align-top tabular-nums sm:table-cell sm:px-2.5 sm:py-3">
          {amounts.length ? (
            <div className="space-y-0.5">
              {amounts.map(({ label, text }) => (
                <div key={label} className="leading-snug">
                  {label && amounts.length > 1 && (
                    <span className="mr-1 text-xs font-normal text-muted-foreground">{label}</span>
                  )}
                  <span className="text-sm font-semibold text-foreground">{text}</span>
                </div>
              ))}
            </div>
          ) : (
            <span className="text-sm text-muted-foreground/45">—</span>
          )}
        </td>

        {/* Column 4: Compact Row Actions */}
        <td className="col-span-2 row-start-3 block whitespace-nowrap text-right align-top sm:table-cell sm:w-[3.75rem] sm:py-2.5 sm:pr-2 sm:pl-1">
          {seasonLocked ? (
            <span
              className="inline-flex items-center gap-1 pt-0.5 text-xs text-muted-foreground"
              title="作季已结季封存"
            >
              <Lock className="size-3.5" />
            </span>
          ) : (
            <div className="inline-flex items-center justify-end gap-0.5">
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-7 w-7 text-muted-foreground/75 transition-colors hover:text-foreground"
                aria-label={`编辑事件 ${id}`}
                title="编辑"
                disabled={saving}
                onClick={() => onStartEdit(id, event)}
              >
                <Pencil className="size-3.5" />
              </Button>
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-7 w-7 text-muted-foreground/75 transition-colors hover:text-destructive"
                aria-label={`删除事件 ${id}`}
                title="删除"
                disabled={saving}
                onClick={() => onDeleteEvent(entry.recordId, id, entry.seasonId)}
              >
                <Trash2 className="size-3.5" />
              </Button>
            </div>
          )}
        </td>
      </tr>
    );
  };

  return (
    <div className="overflow-x-auto border-y border-border/80 bg-card">
      <table className="block w-full text-xs sm:table">
        <thead className="hidden sm:table-header-group">
          <tr className="border-b border-border/80 bg-muted/40 text-xs font-medium text-muted-foreground">
            <th className="py-2 pr-2 pl-3 text-left font-medium">时间 / 时期</th>
            <th className="py-2 px-2.5 text-left font-medium">农事操作与说明</th>
            <th className="py-2 px-2.5 text-right font-medium">用量 / 金额</th>
            <th className="w-[3.75rem] py-2 pr-2.5 pl-1 text-right font-medium">操作</th>
          </tr>
        </thead>
        <tbody className="block divide-y divide-border/55 sm:table-row-group">
          {sections.flatMap((section) => {
            const sectionRows: React.ReactNode[] = [];
            if (section.heading) {
              sectionRows.push(
                <tr key={`sec-${section.key}`} className="block bg-background/85 sm:table-row">
                  <td
                    colSpan={4}
                    className="block px-3 py-1.5 text-xs font-semibold text-muted-foreground sm:table-cell"
                  >
                    {section.heading}
                  </td>
                </tr>,
              );
            }
            for (const block of section.blocks) {
              const isMultiGroup = Boolean(block.groupKey && block.items.length > 1);
              if (isMultiGroup) {
                const title = operationGroupLabel(block.items.map(([, entry]) => entry.value));
                sectionRows.push(
                  <tr key={`grp-${section.key}-${block.groupKey}`} className="block bg-agri/6 sm:table-row">
                    <td colSpan={4} className="block px-3 py-1.5 text-xs font-medium text-agri sm:table-cell">
                      <span className="inline-flex items-center gap-1.5">
                        <Layers className="size-3.5" />
                        {title}（共 {block.items.length} 条明细）
                      </span>
                    </td>
                  </tr>,
                );
              }
              for (const [id, entry] of block.items) {
                sectionRows.push(renderRow(id, entry, isMultiGroup));
              }
            }
            return sectionRows;
          })}
        </tbody>
      </table>
    </div>
  );
}
