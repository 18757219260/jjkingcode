import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { PlotItem, SeasonItem } from './agriTypes';
import { EVENT_CONTENT_PLACEHOLDERS, EVENT_NAMES, QUANTITY_CATEGORIES } from './agriHelpers';

interface AgriEventFormProps {
  saving: boolean;
  existingPlots: PlotItem[];
  existingSeasons: SeasonItem[];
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
  addNotes: string;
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
  onSubmit: (e: React.FormEvent) => void;
  onCancel: () => void;
}

export function AgriEventForm(props: AgriEventFormProps) {
  const {
    saving,
    existingPlots,
    existingSeasons,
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
    onSubmit,
    onCancel,
  } = props;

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
          className="text-[11px] font-medium text-seal hover:underline"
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
          className="text-[11px] font-medium text-seal hover:underline"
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
    <div className="grid gap-2 sm:grid-cols-2">
      <div className="grid gap-1">
        <div className="flex items-center justify-between gap-2">
          <span className="text-muted-foreground">新地块名称</span>
          {hasExistingPlots && (
            <button
              type="button"
              className="text-[11px] font-medium text-seal hover:underline"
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
          className="h-8 text-xs"
          placeholder="例如：12.5"
          value={addNewPlotArea}
          onChange={(e) => onChangeNewPlotArea(e.target.value)}
        />
      </label>
    </div>
  );

  const newSeasonRow = (
    <div className="grid gap-2 sm:grid-cols-2">
      <div className="grid gap-1">
        <div className="flex items-center justify-between gap-2">
          <span className="text-muted-foreground">新作季名称</span>
          {hasExistingSeasons && (
            <button
              type="button"
              className="text-[11px] font-medium text-seal hover:underline"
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
    <form
      onSubmit={onSubmit}
      className="ink-card space-y-3 p-4 text-xs"
      data-tone="agri"
    >
      <div className="flex items-center justify-between">
        <span className="font-serif text-sm font-bold text-foreground">手动新增农事</span>
        <span className="text-[11px] text-muted-foreground">未知项可留空，稍后补充</span>
      </div>

      {lockedPlotId ? (
        <>
          {isNewSeason ? (
            <>
              {newSeasonRow}
              <div className="grid gap-2 sm:grid-cols-2">
                {categorySelect}
                {dateInput}
              </div>
              {contentInput}
            </>
          ) : (
            <>
              <div className="grid gap-2 sm:grid-cols-3">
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
              <div className="grid gap-2 sm:grid-cols-3">
                {plotSelect}
                {seasonSelect}
                {categorySelect}
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                {dateInput}
                {contentInput}
              </div>
            </>
          )}
          {isNewPlot && (
            <>
              {newPlotRow}
              {newSeasonRow}
              <div className="grid gap-2 sm:grid-cols-3">
                {categorySelect}
                {dateInput}
                {contentInput}
              </div>
            </>
          )}
          {!isNewPlot && isNewSeason && (
            <>
              <div className="grid gap-2 sm:grid-cols-2">
                {plotSelect}
                {categorySelect}
              </div>
              {newSeasonRow}
              <div className="grid gap-2 sm:grid-cols-2">
                {dateInput}
                {contentInput}
              </div>
            </>
          )}
        </>
      )}

      {QUANTITY_CATEGORIES.has(addCategory) && (
        <div className="grid gap-2 sm:grid-cols-3">
          <label className="grid gap-1">
            <span className="text-muted-foreground">用量 / 金额</span>
            <Input
              type="number"
              step="any"
              min="0"
              aria-label="新增农事数值"
              className="h-8 text-xs"
              placeholder="数值"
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
            <Select value={addQtyBasis} onValueChange={(value) => onChangeQtyBasis(value as 'per_mu' | 'total' | 'unknown')}>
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

      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border/70 pt-2.5">
        <Button type="button" size="sm" variant="ghost" className="h-8 px-2.5 text-xs" onClick={onCancel} disabled={saving}>
          取消
        </Button>
        <Button type="submit" size="sm" className="ink-primary-btn h-8 px-4 text-xs" disabled={saving}>
          {saving ? '保存中…' : '保存新增'}
        </Button>
      </div>
    </form>
  );
}
