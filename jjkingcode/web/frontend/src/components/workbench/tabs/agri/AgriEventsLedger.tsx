import { Pencil, Trash2 } from 'lucide-react';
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
  formatMeasurementParts,
} from './agriHelpers';

interface AgriEventsLedgerProps {
  entries: Array<[string, EventEntry]>;
  showPlotName: boolean;
  showSeasonSublabel: boolean;
  saving: boolean;
  editingEventId: string | null;
  editDate: string;
  editContent: string;
  editQtyValue: string;
  editQtyUnit: string;
  editQtyBasis: 'per_mu' | 'total' | 'unknown';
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

export function AgriEventsLedger({
  entries,
  showPlotName,
  showSeasonSublabel,
  saving,
  editingEventId,
  editDate,
  editContent,
  editQtyValue,
  editQtyUnit,
  editQtyBasis,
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
          {entries.map(([id, entry]) => {
            const event = entry.value;
            const category = String(event.category ?? '');
            const isEditing = editingEventId === id;

            if (isEditing) {
              return (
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
                      {QUANTITY_CATEGORIES.has(category) && (
                        <div className="grid gap-2 sm:grid-cols-3">
                          <label className="grid gap-1">
                            <span className="text-muted-foreground">用量 / 金额</span>
                            <Input
                              type="number"
                              step="any"
                              min="0"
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
                      <label className="grid gap-1">
                        <span className="text-muted-foreground">备注</span>
                        <Input
                          aria-label="编辑备注"
                          className="h-8 text-xs"
                          value={editNotes}
                          onChange={(e) => onChangeEditNotes(e.target.value)}
                        />
                      </label>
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
                </tr>
              );
            }

            const timing = extractEventTiming(event);
            const mainTitle = eventContentText(event) || (EVENT_NAMES[category] ?? display(event.category));
            const detailTags = extractEventDetailTags(event);
            const measurement = formatMeasurementParts(eventQuantityValue(event));
            const badgeStyle = EVENT_BADGE_STYLES[category] ?? 'bg-muted text-muted-foreground border-border';

            return (
              <tr key={id} className="group transition-colors hover:bg-muted/35">
                {/* Column 1: Timing / Period */}
                <td className="whitespace-nowrap px-3 py-2.5 align-top">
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

                {/* Column 2: Category badge + Title + Rich Metadata Tags */}
                <td className="px-3 py-2.5 align-top">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className={`inline-flex shrink-0 items-center rounded border px-1.5 py-0.5 text-[11px] font-medium leading-none ${badgeStyle}`}>
                      {EVENT_NAMES[category] ?? display(event.category)}
                    </span>
                    <span className="font-medium text-foreground">{mainTitle}</span>
                  </div>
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
                  {measurement ? (
                    <div>
                      <span className="font-medium text-foreground">{measurement.primary}</span>
                      {measurement.basis && (
                        <span className="ml-1 text-[11px] text-muted-foreground">
                          {measurement.basis}
                        </span>
                      )}
                    </div>
                  ) : (
                    <span className="text-muted-foreground/50">—</span>
                  )}
                </td>

                {/* Column 4: Subtle Row Actions */}
                <td className="whitespace-nowrap px-2.5 py-2 text-right align-top">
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
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
