import { ChevronRight, CloudSun, Layers, Lock, RefreshCw, Unlock } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { EventEntry, RecordItem, SeasonEnvironment, SeasonItem } from './agriTypes';
import {
  computeSeasonSummary,
  cropDisplayLabel,
  extractAgronomicSnapshot,
  formatAreaMu,
  formatSeasonTabLabel,
  type SeasonAgronomicSummary,
} from './agriHelpers';

const COST_BAR_COLORS = [
  'bg-seal/80',
  'bg-ochre/85',
  'bg-agri/80',
  'bg-mineral/80',
  'bg-foreground/45',
  'bg-muted-foreground/40',
];

export function SeasonKpiOverview({
  summary,
  scopeLabel,
}: {
  summary: SeasonAgronomicSummary;
  scopeLabel?: string;
}) {
  if (summary.totalEvents === 0) return null;

  const fieldOpsText = (() => {
    const parts: string[] = [];
    if (summary.protectionCount > 0) parts.push(`植保 ${summary.protectionCount} 次`);
    if (summary.irrigationCount > 0) parts.push(`灌排 ${summary.irrigationCount} 次`);
    if (summary.tillageCount > 0) parts.push(`整地 ${summary.tillageCount} 次`);
    return parts.join(' · ') || '暂无田管记录';
  })();

  const fieldOpsSub = summary.protectionTargets.length
    ? `防治对象：${summary.protectionTargets.slice(0, 3).join('、')}`
    : `${summary.fieldOpCount} 条田间作业`;

  const costTotalForBar = summary.costItems.reduce((acc, item) => acc + (item.midValue ?? 0), 0);
  const measurableCosts = summary.costItems.filter((item) => item.midValue !== null && item.midValue > 0);
  const showCostBreakdown = measurableCosts.length >= 2 && costTotalForBar > 0;

  return (
    <section aria-label="作季核心实绩" className="space-y-3 border-t border-border/75 pt-3.5">
      {scopeLabel && (
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="font-serif text-sm font-bold text-foreground">核心农事与成本实绩</h3>
          <span className="text-xs text-muted-foreground">{scopeLabel}</span>
        </div>
      )}

      <div className="grid grid-cols-2 gap-x-5 gap-y-3 border-y border-border/65 bg-background/50 px-3.5 py-3">
        <div className="min-w-0">
          <div className="text-xs text-muted-foreground">收获产量</div>
          <div className="mt-0.5 text-base font-semibold tabular-nums text-foreground">
            {summary.yieldPrimary ?? <span className="text-sm font-normal text-muted-foreground">未记录</span>}
          </div>
          {summary.yieldSub && (
            <div className="mt-0.5 text-xs leading-snug text-muted-foreground" title={summary.yieldSub}>
              {summary.yieldSub}
            </div>
          )}
        </div>

        <div className="min-w-0">
          <div className="text-xs text-muted-foreground">施肥投入</div>
          <div className="mt-0.5 text-base font-semibold tabular-nums text-foreground">
            {summary.fertPrimary ?? <span className="text-sm font-normal text-muted-foreground">未记录</span>}
          </div>
          {summary.fertSub && (
            <div className="mt-0.5 text-xs leading-snug text-muted-foreground" title={summary.fertSub}>
              {summary.fertSub}
            </div>
          )}
        </div>

        <div className="min-w-0 border-t border-border/50 pt-2.5">
          <div className="text-xs text-muted-foreground">植保与田管</div>
          <div className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">{fieldOpsText}</div>
          <div className="mt-0.5 text-xs leading-snug text-muted-foreground" title={fieldOpsSub}>
            {fieldOpsSub}
          </div>
        </div>

        <div className="min-w-0 border-t border-border/50 pt-2.5">
          <div className="text-xs text-muted-foreground">
            {summary.salePrimary && !summary.costPrimary ? '销售收入' : '亩均成本'}
          </div>
          <div className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
            {summary.costPrimary ?? summary.salePrimary ?? (
              <span className="font-normal text-muted-foreground">未记录</span>
            )}
          </div>
          {(summary.costSub || summary.saleSub) && (
            <div className="mt-0.5 text-xs leading-snug text-muted-foreground">
              {summary.costPrimary ? summary.costSub : summary.saleSub}
            </div>
          )}
        </div>
      </div>

      {showCostBreakdown && (
        <div className="space-y-2 px-0.5">
          <div className="flex items-baseline justify-between gap-2 text-xs">
            <span className="font-medium text-foreground">亩均成本构成</span>
            <span className="tabular-nums text-muted-foreground">按中值估算占比</span>
          </div>
          <div className="flex h-2 w-full overflow-hidden rounded-full bg-secondary">
            {measurableCosts.map((item, idx) => {
              const pct = ((item.midValue ?? 0) / costTotalForBar) * 100;
              return (
                <div
                  key={item.id}
                  style={{ width: `${Math.max(pct, 2)}%` }}
                  className={`${COST_BAR_COLORS[idx % COST_BAR_COLORS.length]} first:rounded-l-full last:rounded-r-full`}
                  title={`${item.label}：${item.displayText}（约 ${Math.round(pct)}%）`}
                />
              );
            })}
          </div>
          <div className="flex flex-wrap gap-x-3.5 gap-y-1 text-xs text-muted-foreground">
            {measurableCosts.slice(0, 6).map((item, idx) => {
              const pct = Math.round(((item.midValue ?? 0) / costTotalForBar) * 100);
              return (
                <span key={item.id} className="inline-flex items-center gap-1.5 tabular-nums">
                  <span
                    className={`size-2 shrink-0 rounded-full ${COST_BAR_COLORS[idx % COST_BAR_COLORS.length]}`}
                    aria-hidden="true"
                  />
                  <span className="text-foreground/90">{item.label}</span>
                  <span>{item.displayText}</span>
                  {pct >= 3 && <span className="text-muted-foreground/75">{pct}%</span>}
                </span>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}

export function SeasonReconciliationPanel({
  seasonObj,
  plotParcelCount,
  envData,
  saving,
  syncingEnv,
  unlocking,
  unlockReason,
  onChangeUnlockReason,
  onToggleUnlock,
  onLockSeason,
  onConfirmUnlock,
  onSyncEnv,
}: {
  seasonObj: SeasonItem;
  plotParcelCount: number;
  envData?: SeasonEnvironment;
  saving: boolean;
  syncingEnv: boolean;
  unlocking: boolean;
  unlockReason: string;
  onChangeUnlockReason: (v: string) => void;
  onToggleUnlock: () => void;
  onLockSeason: () => void;
  onConfirmUnlock: () => void;
  onSyncEnv: () => void;
}) {
  const policyText =
    seasonObj.area_basis_policy === 'confirmed_geom_first'
      ? '按勾选田块面积'
      : seasonObj.area_basis_policy === 'manual_override'
        ? '手动指定'
        : '按台账面积';

  const effectiveText =
    seasonObj.effective_area_mu != null ? `${formatAreaMu(seasonObj.effective_area_mu)} 亩` : '待补充';

  const confirmedCnt = seasonObj.confirmed_parcel_cnt ?? 0;
  const quarantinedCnt = seasonObj.quarantined_parcel_cnt ?? 0;
  const approxCnt = seasonObj.amap_approx_cnt ?? 0;

  const hasWeatherDays = Boolean(envData && envData.weather.summary.days_count > 0);
  const weatherSyncStatus = envData?.weather.sync.status;
  const soilSyncStatus = envData?.soil.sync.status;
  const topSoil = envData?.soil.layers[0];

  return (
    <section
      aria-label="作季面积与环境概况"
      className="space-y-3 border-t border-border/75 pt-3.5 text-xs"
    >
      {/* Header: title & seal action cleanly aligned on one row, strategy subtitle beneath */}
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 space-y-0.5">
          <h3 className="font-serif text-sm font-bold text-foreground">面积与环境概况</h3>
          <div className="tabular-nums text-muted-foreground">
            核算面积 {effectiveText} · {policyText}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {seasonObj.status === 'locked' ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 gap-1 border-ochre/40 px-2.5 text-xs text-ochre shadow-none hover:bg-ochre/10 hover:text-ochre"
              disabled={saving}
              onClick={onToggleUnlock}
            >
              <Unlock className="size-3.5" />
              解封作季
            </Button>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 gap-1 px-2.5 text-xs shadow-none"
              disabled={saving}
              onClick={onLockSeason}
            >
              <Lock className="size-3.5" />
              结季封存
            </Button>
          )}
        </div>
      </div>

      {/* Clean 2-column area summary */}
      <div className="grid grid-cols-2 gap-x-5 gap-y-2.5 border-y border-border/65 bg-background/45 px-3.5 py-2.5">
        <div className="min-w-0">
          <div className="text-xs text-muted-foreground">台账面积</div>
          <div className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
            {seasonObj.ledger_area_mu != null ? `${formatAreaMu(seasonObj.ledger_area_mu)} 亩` : '未录入'}
          </div>
        </div>

        <div className="min-w-0">
          <div className="text-xs text-muted-foreground">本季勾选田块面积</div>
          <div className="mt-0.5 flex flex-wrap items-baseline gap-x-1.5 text-sm font-semibold tabular-nums text-agri">
            <span>{formatAreaMu(seasonObj.confirmed_geom_area_mu ?? 0)} 亩</span>
            <span className="text-xs font-normal text-muted-foreground">({confirmedCnt} 块)</span>
          </div>
          {plotParcelCount > 0 && confirmedCnt === 0 && (
            <div className="mt-0.5 text-xs text-muted-foreground">
              可在上方田块列表中勾选本季种植范围（共 {plotParcelCount} 块）
            </div>
          )}
        </div>

        {(quarantinedCnt > 0 || approxCnt > 0) && (
          <div className="col-span-2 flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border/50 pt-2 text-xs text-muted-foreground tabular-nums">
            {approxCnt > 0 && <span>高德底图微调：{approxCnt} 块</span>}
            {quarantinedCnt > 0 && <span>已自动忽略极小碎面：{quarantinedCnt} 块</span>}
          </div>
        )}
      </div>

      {seasonObj.area_gap_warning && (
        <div className="border-l-2 border-ochre bg-ochre/8 px-3 py-2 text-xs leading-relaxed text-foreground">
          台账面积与本季勾选田块面积相差{' '}
          <strong className="tabular-nums">{seasonObj.area_gap_pct}%</strong>
          （超过 5%），可在上方田块列表核对勾选范围或修订本季台账面积。
        </div>
      )}

      {envData && (
        <div
          aria-label="作季气象与土壤参考状态"
          className="space-y-2 border-b border-border/65 pb-3 text-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
              <CloudSun className="size-3.5 text-mineral" />
              作季气象与土壤参考
            </span>
            {seasonObj.status !== 'locked' && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
                disabled={syncingEnv || saving}
                onClick={onSyncEnv}
              >
                <RefreshCw className={`size-3 ${syncingEnv ? 'animate-spin' : ''}`} />
                刷新环境数据
              </Button>
            )}
          </div>

          <div className="grid gap-2.5 sm:grid-cols-2">
            <div className="min-w-0 space-y-0.5">
              <div className="text-xs text-muted-foreground">气象序列</div>
              {weatherSyncStatus === 'pending_window' ? (
                <div className="font-medium text-ochre">待补充作季起止日期</div>
              ) : weatherSyncStatus === 'pending_location' ? (
                <div className="font-medium text-ochre">待关联田块位置坐标</div>
              ) : weatherSyncStatus === 'failed' ? (
                <div className="font-medium text-destructive" title={envData.weather.sync.last_error ?? undefined}>
                  同步失败，请稍后重试
                </div>
              ) : hasWeatherDays ? (
                <div className="font-medium tabular-nums text-foreground">
                  覆盖 {envData.weather.summary.days_count} 天 · 积温 {envData.weather.summary.gdd_c_days} °C·d · 降水{' '}
                  {envData.weather.summary.total_precip_mm} mm
                  {envData.weather.summary.avg_tmean_c != null ? ` · 均温 ${envData.weather.summary.avg_tmean_c} °C` : ''}
                </div>
              ) : (
                <div className="text-muted-foreground">
                  暂无气象日序列（补充作季起止日期与实种边界后可同步）
                </div>
              )}
            </div>

            <div className="min-w-0 space-y-0.5">
              <div className="text-xs text-muted-foreground">土壤剖面</div>
              {soilSyncStatus === 'pending_location' ? (
                <div className="font-medium text-ochre">待关联实种田块位置</div>
              ) : soilSyncStatus === 'failed' ? (
                <div className="font-medium text-destructive" title={envData.soil.sync.last_error ?? undefined}>
                  同步失败，请稍后重试
                </div>
              ) : envData.soil.sync.layer_count > 0 ? (
                <div className="font-medium tabular-nums text-foreground">
                  {envData.soil.sync.layer_count} 层剖面
                  {topSoil?.texture_cn ? ` · ${topSoil.texture_cn}` : ''}
                  {topSoil?.ph != null ? ` · pH ${topSoil.ph}` : ''}
                  {topSoil?.om_g_kg != null ? ` · 有机质 ${topSoil.om_g_kg} g/kg` : ''}
                </div>
              ) : (
                <div className="text-muted-foreground">暂无土壤剖面参考</div>
              )}
            </div>
          </div>
        </div>
      )}

      {unlocking && (
        <div className="flex flex-wrap items-center gap-2 border-l-2 border-ochre bg-ochre/8 p-2.5">
          <Input
            aria-label="解封审计理由"
            className="h-8 min-w-48 flex-1 text-xs"
            placeholder="必填：请输入解封修订原因（留存审计日志）"
            value={unlockReason}
            onChange={(e) => onChangeUnlockReason(e.target.value)}
          />
          <Button size="sm" className="ink-primary-btn h-8 px-3 text-xs" disabled={saving} onClick={onConfirmUnlock}>
            确认解封
          </Button>
          <Button size="sm" variant="ghost" className="h-8 px-2.5 text-xs" onClick={onToggleUnlock}>
            取消
          </Button>
        </div>
      )}
    </section>
  );
}

export function MultiSeasonComparisonList({
  seasons,
  records,
  events,
  onSelectSeason,
}: {
  seasons: SeasonItem[];
  records: RecordItem[];
  events: Map<string, EventEntry>;
  onSelectSeason: (seasonId: string) => void;
}) {
  return (
    <section aria-label="各作季实绩对比" className="space-y-2 border-t border-border/75 pt-3.5">
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="flex items-center gap-1.5 font-serif text-sm font-bold text-foreground">
          <Layers className="size-3.5 text-agri" />
          各作季种植实绩对比
        </h3>
        <span className="text-xs text-muted-foreground">点选作季查看完整档案与面积对账</span>
      </div>

      <div className="divide-y divide-border/65 border-y border-border/75 bg-card">
        {seasons.map((s) => {
          const seasonRecs = records.filter((r) => r.season_id === s.id);
          const seasonEvents = [...events.values()].filter((e) => e.seasonId === s.id);
          const snap = extractAgronomicSnapshot(seasonRecs);
          const summary = computeSeasonSummary(seasonEvents);
          const variety = snap.variety ?? s.variety_name;
          const tabTitle = formatSeasonTabLabel(s.label, s.crop_type, s.wheat_type);

          return (
            <div
              key={s.id}
              onClick={() => onSelectSeason(s.id)}
              className="group flex w-full cursor-pointer items-start justify-between gap-3 px-3 py-3 text-left transition-colors duration-150 hover:bg-muted/35"
            >
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                  <span className="text-sm font-semibold text-foreground transition-colors group-hover:text-agri">
                    {tabTitle}
                  </span>
                  {s.status === 'locked' && (
                    <span className="inline-flex items-center gap-0.5 text-xs font-medium text-ochre">
                      <Lock className="size-3" />
                      已封存
                    </span>
                  )}
                  {variety && <span className="text-xs text-muted-foreground">{variety}</span>}
                </div>

                <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs tabular-nums text-muted-foreground">
                  {snap.plantingSummary && <span>{snap.plantingSummary}</span>}
                  {summary.yieldPrimary && (
                    <span className="font-medium text-agri">亩产 {summary.yieldPrimary}</span>
                  )}
                  {summary.fertPrimary && <span>施肥 {summary.fertPrimary}</span>}
                  {summary.costPrimary && <span>成本 {summary.costPrimary}</span>}
                  {!snap.plantingSummary && !summary.yieldPrimary && !summary.fertPrimary && !summary.costPrimary && (
                    <span>
                      {cropDisplayLabel(s.crop_type, s.wheat_type)} · 暂无农事记录
                    </span>
                  )}
                </div>
              </div>

              <div className="flex shrink-0 items-center gap-1.5 pt-0.5 text-xs tabular-nums text-muted-foreground">
                <span className="font-medium text-foreground/85">{seasonEvents.length} 条</span>
                <button
                  type="button"
                  aria-label={`进入作季 ${s.label}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectSeason(s.id);
                  }}
                  className="inline-flex items-center rounded p-0.5 text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/40"
                >
                  <ChevronRight className="size-4 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-foreground" />
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
