import { AgriTradeFields, type TradeFields } from './AgriTradeFields';
import { Layers, Lock, Pencil, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { display } from '@/components/Feedback';
import type { EventEntry } from './agriTypes';
import {
  EVENT_BADGE_STYLES,
  EVENT_NAMES,
  QUANTITY_CATEGORIES,
  eventContentText,
  eventQuantityValue,
  extractEventDetailTags,
  extractEventTiming,
  measurementText,
  operationGroupLabel,
  asRecordObject,
} from './agriHelpers';

interface AgriEventsLedgerProps {
  entries: Array<[string, EventEntry]>;
  showPlotName: boolean;
  showSeasonSublabel: boolean;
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

function formatScopeTags(event: EventEntry['value']): string[] {
  const tags: string[] = [];
  const scope = typeof event.parcel_scope === 'string' ? event.parcel_scope : 'unknown';
  const parcelUids = Array.isArray(event.parcel_uids) ? event.parcel_uids : [];
  const coveredMu = typeof event.covered_area_mu === 'number' ? event.covered_area_mu : null;
  const rateTiers = Array.isArray(event.rate_tiers) ? event.rate_tiers : [];

  if (scope === 'whole_season') {
    tags.push('整季全田');
  } else if (scope === 'selected_parcels' && parcelUids.length > 0) {
    tags.push(`指定 ${parcelUids.length} 块田`);
  } else if (scope === 'partial_area') {
    tags.push('局部作业');
  }
  if (coveredMu !== null && coveredMu > 0) {
    tags.push(`覆盖 ${coveredMu} 亩`);
  }
  if (rateTiers.length > 0) {
    tags.push(`分档 ${rateTiers.length} 档`);
  }
  return tags;
}

export function AgriEventsLedger({
  entries,
  showPlotName,
  showSeasonSublabel,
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
  // Group entries sharing the same non-empty operation_group so multi-parcel differential fertilization renders cleanly
  const groupedBlocks: Array<{ groupKey: string | null; items: Array<[string, EventEntry]> }> = [];
  const groupIndexMap = new Map<string, number>();

  for (const pair of entries) {
    const rawGrp = pair[1].value.operation_group;
    const grp = typeof rawGrp === 'string' && rawGrp.trim() ? JSON.stringify([pair[1].plotId, pair[1].seasonId ?? pair[1].recordId, rawGrp.trim()]) : null;
    if (grp && groupIndexMap.has(grp)) {
      groupedBlocks[groupIndexMap.get(grp)!].items.push(pair);
    } else {
      if (grp) groupIndexMap.set(grp, groupedBlocks.length);
      groupedBlocks.push({ groupKey: grp, items: [pair] });
    }
  }

  return (
    <div className="overflow-x-auto rounded-xl border border-border/80 bg-background/60">
      <table className="w-full text-xs">
        <thead>
          <tr className="border-b border-border/70 bg-muted/45 text-xs font-medium text-muted-foreground">
            <th className="px-3 py-2 text-left">时间 / 时期</th>
            <th className="px-3 py-2 text-left">农事操作</th>
            <th className="px-3 py-2 text-right">用量 / 金额</th>
            <th className="w-24 px-3 py-2 text-right">操作</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border/55">
          {groupedBlocks.flatMap((block) => {
            const isMultiGroup = Boolean(block.groupKey && block.items.length > 1);
            const rows: React.ReactNode[] = [];
            if (isMultiGroup) {
              const title = operationGroupLabel(block.items.map(([, entry]) => entry.value));
              rows.push(
                <tr key={`grp-${block.groupKey}`} className="bg-emerald-500/5 text-[11px]">
                  <td colSpan={4} className="px-3 py-1.5 font-medium text-emerald-900 dark:text-emerald-300">
                    <span className="inline-flex items-center gap-1.5">
                      <Layers className="size-3.5" />
                      {title}（共 {block.items.length} 条明细）
                    </span>
                  </td>
                </tr>,
              );
            }

            for (const [id, entry] of block.items) {
              const event = entry.value;
              const category = String(event.category ?? '');
              const isEditing = editingEventId === id;

              if (isEditing) {
                rows.push(
                  <tr key={id} className="bg-muted/25">
                    <td colSpan={4} className="p-3">
                      <div className="space-y-2.5 text-xs">
                        <div className="font-medium text-foreground">
                          编辑{EVENT_NAMES[category] ?? display(category)}
                          <span className="ml-1.5 font-normal text-muted-foreground">
                            {display(entry.context.plot_name ?? '未关联地块')} · {display(entry.context.season_label ?? '未关联作季')}
                          </span>
                        </div>
                        <div className="grid gap-2 sm:grid-cols-3">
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
                        {!editDate && !!event.date_raw && <p>时间原述：{String(event.date_raw)}</p>}
                        {QUANTITY_CATEGORIES.has(category) && !editQtyValue && !!asRecordObject(eventQuantityValue(event)).raw && (
                          <p>用量原述：{String(asRecordObject(eventQuantityValue(event)).raw)}</p>
                        )}
                        {QUANTITY_CATEGORIES.has(category) && (
                          <div className="grid gap-2 sm:grid-cols-3">
                            <label className="grid gap-1">
                              <span className="text-muted-foreground">用量 / 金额</span>
                              <Input
                                type="text"
                                placeholder="数值或区间"
                                aria-label="编辑数值"
                                className="h-8 text-xs"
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
                              <Select value={editQtyBasis} onValueChange={(value) => onChangeEditQtyBasis(value as 'per_mu' | 'total' | 'unknown')}>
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
                        {category !== 'sale' && <label className="grid gap-1">
                          <span className="text-muted-foreground">备注</span>
                          <Input
                            aria-label="编辑备注"
                            className="h-8 text-xs"
                            value={editNotes}
                            onChange={(e) => onChangeEditNotes(e.target.value)}
                          />
                        </label>}
                        <div className="flex flex-wrap gap-2">
                          <Button
                            type="button"
                            size="sm"
                            className="h-7 px-3 text-xs"
                            disabled={saving}
                            onClick={() => onSaveEdit(entry.recordId, id, entry.seasonId, category)}
                          >
                            {saving ? '保存中…' : '保存'}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            className="h-7 px-2.5 text-xs"
                            disabled={saving}
                            onClick={onCancelEdit}
                          >
                            取消
                          </Button>
                        </div>
                      </div>
                    </td>
                  </tr>,
                );
                continue;
              }

              const mainTitle = eventContentText(event) || (EVENT_NAMES[category] ?? display(event.category));
              const detailTags = extractEventDetailTags(event);
              const scopeTags = formatScopeTags(event);
              const isApproximate = (key: string) => asRecordObject(entry.fieldMeta?.[`events[${JSON.stringify(id)}].${key}`]).precision === 'approximate';
              const timing = extractEventTiming(event, isApproximate('date'));
              const measures = category === 'sale' ? [['单价', 'unit_price'], ['售出', 'quantity'], ['收入', 'reported_revenue']]
                : category === 'cost' ? [['单价', 'unit_price'], ['支出', 'amount']]
                : [['', category === 'irrigation' ? 'water_quantity' : category === 'protection' ? 'dosage' : 'quantity']];
              const amounts = measures.map(([label, key]) => ({ label, text: measurementText(event[key], isApproximate(key)) })).filter(row => row.text);
              const badgeStyle = EVENT_BADGE_STYLES[category] ?? 'bg-muted text-muted-foreground border-border';

              rows.push(
                <tr key={id} className={`group transition-colors hover:bg-muted/35 ${isMultiGroup ? 'bg-emerald-500/[0.02]' : ''}`}>
                  {/* Column 1: Timing / Period */}
                  <td className={`whitespace-nowrap px-3 py-2.5 align-top ${isMultiGroup ? 'pl-6' : ''}`}>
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
                      <div>
                        <div className={`tabular-nums ${timing.isUnknownDate && !timing.secondary ? 'text-muted-foreground' : 'font-medium text-foreground'}`}>
                          {timing.primary}
                        </div>
                        {timing.secondary && (
                          <div className="mt-0.5 text-[11px] text-muted-foreground">{timing.secondary}</div>
                        )}
                        {(showPlotName || showSeasonSublabel) && (
                          <div className="mt-0.5 max-w-36 truncate text-[11px] text-muted-foreground">
                            {showPlotName
                              ? `${display(entry.context.plot_name ?? '未关联地块')} · ${display(entry.context.season_label ?? '未关联作季')}`
                              : display(entry.context.season_label ?? '未关联作季')}
                          </div>
                        )}
                      </div>
                    </div>
                  </td>

                  {/* Column 2: Category badge + Title + Scope & Metadata Tags */}
                  <td className="px-3 py-2.5 align-top">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className={`inline-flex shrink-0 items-center rounded border px-1.5 py-0.5 text-[11px] font-medium leading-none ${badgeStyle}`}>
                        {EVENT_NAMES[category] ?? display(event.category)}
                      </span>
                      <span className="font-medium text-foreground">{mainTitle}</span>
                      {scopeTags.map((st) => (
                        <span
                          key={st}
                          className="rounded border border-sky-600/30 bg-sky-500/10 px-1.5 py-0.5 text-[10px] font-medium text-sky-800 dark:text-sky-300"
                        >
                          {st}
                        </span>
                      ))}
                    </div>
                    {!!entry.quotes?.length && <details className="mt-1 text-[11px] text-muted-foreground">
                      <summary className="cursor-pointer">原文依据（{entry.quotes.length}）</summary>
                      {entry.quotes.map(quote => <p key={quote} className="mt-1 break-words">{quote}</p>)}
                    </details>}
                    {(detailTags.length > 0 || entry.states.length > 0) && (
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground">
                        {detailTags.map((tag, idx) => (
                          <span key={idx} className="inline-flex items-center">
                            {idx > 0 && <span className="mr-2 opacity-40">·</span>}
                            {tag}
                          </span>
                        ))}
                        {entry.states.map((st, idx) => (
                          <span
                            key={`st-${idx}`}
                            className="rounded bg-amber-500/12 px-1.5 py-0.5 text-[10px] font-medium text-amber-800 dark:text-amber-300"
                          >
                            {st}
                          </span>
                        ))}
                      </div>
                    )}
                  </td>

                  {/* Column 3: Clean Measurement */}
                  <td className="whitespace-nowrap px-3 py-2.5 text-right align-top tabular-nums">
                    {amounts.length ? amounts.map(({ label, text }) => (
                      <div key={label}>
                        {label && <span className="mr-1 text-[11px] text-muted-foreground">{label}</span>}
                        <span className="font-medium text-foreground">{text}</span>
                      </div>
                    )) : <span className="text-muted-foreground/50">—</span>}
                  </td>

                  {/* Column 4: Subtle Row Actions */}
                  <td className="whitespace-nowrap px-2.5 py-2 text-right align-top">
                    {seasonLocked ? (
                      <span className="inline-flex items-center gap-1 text-[10px] text-muted-foreground" title="作季已结季封存">
                        <Lock className="size-3" />
                        已封存
                      </span>
                    ) : (
                      <div className="inline-flex items-center justify-end gap-0.5">
                        <Button
                          type="button"
                          size="icon"
                          variant="ghost"
                          className="h-7 w-7 text-muted-foreground hover:text-foreground"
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
                          className="h-7 w-7 text-muted-foreground hover:text-destructive"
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
                </tr>,
              );
            }
            return rows;
          })}
        </tbody>
      </table>
    </div>
  );
}
