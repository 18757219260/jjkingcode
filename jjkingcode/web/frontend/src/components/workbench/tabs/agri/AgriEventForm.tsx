import { useState } from 'react';
import { AgriTradeFields, type TradeFields } from './AgriTradeFields';
import { ChevronDown } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { ParcelItem, PlotItem, SeasonItem } from './agriTypes';
import { EVENT_CONTENT_PLACEHOLDERS, EVENT_NAMES, QUANTITY_CATEGORIES, formatAreaMu } from './agriHelpers';

export type ParcelScopeOption = 'unknown' | 'whole_season' | 'selected_parcels' | 'partial_area';

interface AgriEventFormProps {
  saving: boolean;
  existingPlots: PlotItem[];
  existingSeasons: SeasonItem[];
  confirmedParcels?: ParcelItem[];
  lockedPlotId: string | null;
  addPlotId: string;
  addNewPlotName: string;
  addNewPlotArea: string;
  addSeasonId: string;
  addNewSeasonLabel: string;
  addNewSeasonCrop: string;
  addCategory: string;
  addDate: string;
  addContent: string;
  addQtyValue: string;
  addQtyUnit: string;
  addQtyBasis: 'per_mu' | 'total' | 'unknown';
  trade: TradeFields;
  onTradeChange: (trade: TradeFields) => void;
  addNotes: string;
  addParcelScope?: ParcelScopeOption;
  addCoveredAreaMu?: string;
  addParcelUids?: string[];
  onChangePlotId: (id: string) => void;
  onSwitchToExistingPlot: () => void;
  onChangeNewPlotName: (v: string) => void;
  onChangeNewPlotArea: (v: string) => void;
  onChangeSeasonId: (id: string) => void;
  onChangeNewSeasonLabel: (v: string) => void;
  onChangeNewSeasonCrop: (v: string) => void;
  onChangeCategory: (v: string) => void;
  onChangeDate: (v: string) => void;
  onChangeContent: (v: string) => void;
  onChangeQtyValue: (v: string) => void;
  onChangeQtyUnit: (v: string) => void;
  onChangeQtyBasis: (v: 'per_mu' | 'total' | 'unknown') => void;
  onChangeNotes: (v: string) => void;
  onChangeParcelScope?: (v: ParcelScopeOption) => void;
  onChangeCoveredAreaMu?: (v: string) => void;
  onToggleParcelUid?: (uid: string, checked: boolean) => void;
  onSubmit: (e: React.FormEvent) => void;
  onCancel: () => void;
}

export function AgriEventForm(props: AgriEventFormProps) {
  const {
    saving,
    existingPlots,
    existingSeasons,
    confirmedParcels = [],
    lockedPlotId,
    addPlotId,
    addNewPlotName,
    addNewPlotArea,
    addSeasonId,
    addNewSeasonLabel,
    addNewSeasonCrop,
    addCategory,
    addDate,
    addContent,
    addQtyValue,
    addQtyUnit,
    addQtyBasis,
    addNotes,
    addParcelScope = 'unknown',
    addCoveredAreaMu = '',
    addParcelUids = [],
    onChangePlotId,
    onSwitchToExistingPlot,
    onChangeNewPlotName,
    onChangeNewPlotArea,
    onChangeSeasonId,
    onChangeNewSeasonLabel,
    onChangeNewSeasonCrop,
    onChangeCategory,
    onChangeDate,
    onChangeContent,
    onChangeQtyValue,
    onChangeQtyUnit,
    onChangeQtyBasis,
    onChangeNotes,
    onChangeParcelScope,
    onChangeCoveredAreaMu,
    onToggleParcelUid,
    onSubmit,
    onCancel,
  } = props;

  const [scopeOpen, setScopeOpen] = useState(false);

  const availableSeasons = existingSeasons.filter((s) => !addPlotId || s.plot_id === addPlotId);
  const isNewPlot = addPlotId === '__new__';
  const isNewSeason = isNewPlot || addSeasonId === '__new__';
  const hasExistingPlots = existingPlots.length > 0;
  const hasExistingSeasons = !isNewPlot && availableSeasons.length > 0;

  const plotSelect = (
    <div className="grid gap-1">
      <div className="flex items-center justify-between gap-2">
        <span className="text-muted-foreground">地块</span>
        <button
          type="button"
          className="text-xs font-medium text-seal hover:underline"
          onClick={() => onChangePlotId('__new__')}
        >
          + 新建
        </button>
      </div>
      <Select value={addPlotId} onValueChange={onChangePlotId}>
        <SelectTrigger aria-label="新增农事地块" size="sm" className="h-8 w-full min-w-0 text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {existingPlots.map((item) => (
            <SelectItem key={item.id} value={item.id}>
              {item.name}
            </SelectItem>
          ))}
          <SelectItem value="__new__">+ 新建地块…</SelectItem>
        </SelectContent>
      </Select>
    </div>
  );

  const seasonSelect = (
    <div className="grid gap-1">
      <div className="flex items-center justify-between gap-2">
        <span className="text-muted-foreground">作季</span>
        <button
          type="button"
          className="text-xs font-medium text-seal hover:underline"
          onClick={() => onChangeSeasonId('__new__')}
        >
          + 新建
        </button>
      </div>
      <Select value={addSeasonId} onValueChange={onChangeSeasonId}>
        <SelectTrigger aria-label="新增农事作季" size="sm" className="h-8 w-full min-w-0 text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {availableSeasons.map((item) => (
            <SelectItem key={item.id} value={item.id}>
              {item.label}
              {item.status === 'locked' ? '（已封存）' : ''}
            </SelectItem>
          ))}
          <SelectItem value="__new__">+ 新建作季…</SelectItem>
        </SelectContent>
      </Select>
    </div>
  );

  const categorySelect = (
    <div className="grid gap-1">
      <span className="text-muted-foreground">操作类别</span>
      <Select value={addCategory} onValueChange={onChangeCategory}>
        <SelectTrigger aria-label="新增农事类别" size="sm" className="h-8 w-full min-w-0 text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {Object.entries(EVENT_NAMES).map(([key, label]) => (
            <SelectItem key={key} value={key}>
              {label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );

  const dateInput = (
    <label className="grid gap-1">
      <span className="text-muted-foreground">操作日期（选填）</span>
      <Input
        type="date"
        aria-label="新增农事日期"
        className="h-8 text-xs"
        value={addDate}
        onChange={(e) => onChangeDate(e.target.value)}
      />
    </label>
  );

  const contentInput = (
    <label className="grid gap-1">
      <span className="text-muted-foreground">具体内容</span>
      <Input
        aria-label="新增农事内容"
        className="h-8 text-xs"
        placeholder={EVENT_CONTENT_PLACEHOLDERS[addCategory] ?? '填写肥料、药剂或作业内容'}
        value={addContent}
        onChange={(e) => onChangeContent(e.target.value)}
      />
    </label>
  );

  const newPlotRow = (
    <div className="grid gap-2.5 sm:grid-cols-2">
      <div className="grid gap-1">
        <div className="flex items-center justify-between gap-2">
          <span className="text-muted-foreground">新地块名称</span>
          {hasExistingPlots && (
            <button
              type="button"
              className="text-xs font-medium text-seal hover:underline"
              onClick={onSwitchToExistingPlot}
            >
              选已有
            </button>
          )}
        </div>
        <Input
          aria-label="新地块名称"
          className="h-8 text-xs"
          placeholder="例如：试验田北区"
          value={addNewPlotName}
          onChange={(e) => onChangeNewPlotName(e.target.value)}
        />
      </div>
      <label className="grid gap-1">
        <span className="text-muted-foreground">面积（亩，选填）</span>
        <Input
          type="number"
          step="any"
          min="0"
          aria-label="新地块面积"
          className="h-8 text-xs tabular-nums"
          placeholder="例如：12.5"
          value={addNewPlotArea}
          onChange={(e) => onChangeNewPlotArea(e.target.value)}
        />
      </label>
    </div>
  );

  const newSeasonRow = (
    <div className="grid gap-2.5 sm:grid-cols-2">
      <div className="grid gap-1">
        <div className="flex items-center justify-between gap-2">
          <span className="text-muted-foreground">新作季名称</span>
          {hasExistingSeasons && (
            <button
              type="button"
              className="text-xs font-medium text-seal hover:underline"
              onClick={() => onChangeSeasonId(availableSeasons[0].id)}
            >
              选已有
            </button>
          )}
        </div>
        <Input
          aria-label="新作季名称"
          className="h-8 text-xs"
          placeholder="例如：2026 早稻季"
          value={addNewSeasonLabel}
          onChange={(e) => onChangeNewSeasonLabel(e.target.value)}
        />
      </div>
      <div className="grid gap-1">
        <span className="text-muted-foreground">作物</span>
        <Select value={addNewSeasonCrop} onValueChange={onChangeNewSeasonCrop}>
          <SelectTrigger aria-label="新作季作物" size="sm" className="h-8 w-full min-w-0 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="rice">水稻</SelectItem>
            <SelectItem value="wheat">小麦</SelectItem>
            <SelectItem value="winter_wheat">冬小麦</SelectItem>
            <SelectItem value="spring_wheat">春小麦</SelectItem>
          </SelectContent>
        </Select>
      </div>
    </div>
  );

  return (
    <form onSubmit={onSubmit} className="ink-card space-y-3.5 p-4 text-xs" data-tone="agri">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-border/65 pb-2.5">
        <span className="font-serif text-base font-bold text-foreground">手动新增农事</span>
        <span className="text-xs text-muted-foreground">未知项可留空，稍后补充</span>
      </div>

      {lockedPlotId ? (
        <>
          {isNewSeason ? (
            <>
              {newSeasonRow}
              <div className="grid gap-2.5 sm:grid-cols-2">
                {categorySelect}
                {dateInput}
              </div>
              {contentInput}
            </>
          ) : (
            <>
              <div className="grid gap-2.5 sm:grid-cols-3">
                {seasonSelect}
                {categorySelect}
                {dateInput}
              </div>
              {contentInput}
            </>
          )}
        </>
      ) : (
        <>
          {!isNewPlot && !isNewSeason && (
            <>
              <div className="grid gap-2.5 sm:grid-cols-3">
                {plotSelect}
                {seasonSelect}
                {categorySelect}
              </div>
              <div className="grid gap-2.5 sm:grid-cols-2">
                {dateInput}
                {contentInput}
              </div>
            </>
          )}
          {isNewPlot && (
            <>
              {newPlotRow}
              {newSeasonRow}
              <div className="grid gap-2.5 sm:grid-cols-3">
                {categorySelect}
                {dateInput}
                {contentInput}
              </div>
            </>
          )}
          {!isNewPlot && isNewSeason && (
            <>
              <div className="grid gap-2.5 sm:grid-cols-2">
                {plotSelect}
                {categorySelect}
              </div>
              {newSeasonRow}
              <div className="grid gap-2.5 sm:grid-cols-2">
                {dateInput}
                {contentInput}
              </div>
            </>
          )}
        </>
      )}

      <AgriTradeFields prefix="新增农事" category={addCategory} fields={props.trade} onChange={props.onTradeChange} />
      {QUANTITY_CATEGORIES.has(addCategory) && (
        <div className="grid gap-2.5 sm:grid-cols-3">
          <label className="grid gap-1">
            <span className="text-muted-foreground">用量 / 金额</span>
            <Input
              type="text"
              aria-label="新增农事数值"
              className="h-8 text-xs tabular-nums"
              placeholder="数值或区间"
              value={addQtyValue}
              onChange={(e) => onChangeQtyValue(e.target.value)}
            />
          </label>
          <label className="grid gap-1">
            <span className="text-muted-foreground">单位</span>
            <Input
              aria-label="新增农事单位"
              className="h-8 text-xs"
              placeholder="kg / L / 元"
              value={addQtyUnit}
              onChange={(e) => onChangeQtyUnit(e.target.value)}
            />
          </label>
          <div className="grid gap-1">
            <span className="text-muted-foreground">统计基准</span>
            <Select
              value={addQtyBasis}
              onValueChange={(value) => onChangeQtyBasis(value as 'per_mu' | 'total' | 'unknown')}
            >
              <SelectTrigger aria-label="新增农事基准" size="sm" className="h-8 w-full min-w-0 text-xs">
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

      {addCategory !== 'sale' && (
        <label className="grid gap-1">
          <span className="text-muted-foreground">补充备注（选填）</span>
          <Input
            aria-label="新增农事备注"
            className="h-8 text-xs"
            placeholder="如作业方式、天气情况或特别说明"
            value={addNotes}
            onChange={(e) => onChangeNotes(e.target.value)}
          />
        </label>
      )}

      {onChangeParcelScope && (
        <div className="border-t border-border/65 pt-2.5">
          <button
            type="button"
            className="flex w-full items-center justify-between text-left text-xs font-medium text-muted-foreground hover:text-foreground"
            onClick={() => setScopeOpen((prev) => !prev)}
          >
            <span>
              作业范围与覆盖面积（选填
              {addParcelScope !== 'unknown' || addCoveredAreaMu.trim() ? ' · 已设置' : ' · 默认不乘整场面积'}）
            </span>
            <ChevronDown className={`size-3.5 transition-transform duration-150 ${scopeOpen ? 'rotate-180' : ''}`} />
          </button>
          {scopeOpen && (
            <div className="mt-2.5 space-y-2.5">
              <div className="grid gap-2.5 sm:grid-cols-2">
                <div className="grid gap-1">
                  <span className="text-muted-foreground">作业空间范围</span>
                  <Select
                    value={addParcelScope}
                    onValueChange={(val) => onChangeParcelScope(val as ParcelScopeOption)}
                  >
                    <SelectTrigger aria-label="新增农事作业范围" size="sm" className="h-8 w-full text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="unknown">未指定范围（仅记已知量）</SelectItem>
                      <SelectItem value="whole_season">整季全部田块统一作业</SelectItem>
                      <SelectItem value="partial_area">局部区域作业（填实际亩数）</SelectItem>
                      <SelectItem value="selected_parcels">指定部分实种田块</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <label className="grid gap-1">
                  <span className="text-muted-foreground">实际作业覆盖亩数（选填）</span>
                  <Input
                    type="number"
                    step="any"
                    min="0"
                    aria-label="新增农事覆盖亩数"
                    className="h-8 text-xs tabular-nums"
                    placeholder="如局部补追 80 亩"
                    value={addCoveredAreaMu}
                    onChange={(e) => onChangeCoveredAreaMu?.(e.target.value)}
                  />
                </label>
              </div>
              {addParcelScope === 'selected_parcels' && (
                <div className="space-y-1.5">
                  <span className="text-xs text-muted-foreground">
                    勾选关联实种田块（已选 {addParcelUids.length} 块）
                  </span>
                  {confirmedParcels.length > 0 ? (
                    <div className="grid max-h-32 grid-cols-2 gap-1.5 overflow-y-auto rounded-lg border border-border/70 bg-background p-2.5 sm:grid-cols-3">
                      {confirmedParcels.map((p) => {
                        const checked = addParcelUids.includes(p.parcel_uid);
                        return (
                          <label key={p.parcel_uid} className="flex cursor-pointer items-center gap-1.5 truncate text-xs">
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={(e) => onToggleParcelUid?.(p.parcel_uid, e.target.checked)}
                            />
                            <span className="truncate">{p.name}</span>
                            <span className="shrink-0 tabular-nums text-muted-foreground">
                              ({formatAreaMu(p.geom_area_mu)}亩)
                            </span>
                          </label>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="text-xs text-ochre">
                      当前作季尚无实种状态田块，请先在上方边界列表或地图中将候选田块设为实种。
                    </p>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border/70 pt-3">
        <Button type="button" size="sm" variant="ghost" className="h-8 px-3 text-xs" onClick={onCancel} disabled={saving}>
          取消
        </Button>
        <Button type="submit" size="sm" className="ink-primary-btn h-8 px-4 text-xs" disabled={saving}>
          {saving ? '保存中…' : '保存新增'}
        </Button>
      </div>
    </form>
  );
}
