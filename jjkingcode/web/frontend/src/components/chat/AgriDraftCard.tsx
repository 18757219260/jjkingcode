import { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, ExternalLink, Plus, Sparkles, Trash2, X } from 'lucide-react';
import type { JsonValue } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import type { PlotItem, SeasonItem } from '@/components/workbench/tabs/agri/agriTypes';
import {
  EVENT_CONTENT_PLACEHOLDERS,
  EVENT_NAMES,
  QUANTITY_CATEGORIES,
  buildQuantityPayload,
  cropDisplayLabel,
  cropOptionValue,
  eventContentText,
  eventQuantityObject,
  numericText,
  displayDateText,
  sowingFacts,
  parseCropOption,
} from '@/components/workbench/tabs/agri/agriHelpers';
import { AgriTradeFields, tradeFields, tradePatch, type TradeFields } from '@/components/workbench/tabs/agri/AgriTradeFields';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { MarkdownContent } from './MarkdownContent';

type FieldEvidence = {
  id: string;
  field: string;
  label: string;
  raw: string;
  attachment_id: string;
  attachment_version: string | null;
  playable: boolean;
  page?: number;
  sheet?: string;
  cell_range?: string;
  start_seconds?: number;
  end_seconds?: number;
};

type AssignmentHint = {
  recommended_action: 'use_existing' | 'create_new' | 'unassigned';
  candidate_plot_ids?: string[];
  reason?: string | null;
};

type DraftContext = {
  plot_name?: string;
  season_label?: string;
  area_mu?: number;
  crop_type?: string;
  wheat_type?: string;
};

type Saved = {
  status: 'saved';
  record_id: string;
  save_mode: 'assigned' | 'unassigned';
  plot_id?: string | null;
  season_id?: string | null;
};

type SuggestedScope = {
  parcel_scope: string;
  raw?: string | null;
};

type ConfirmedParcelOption = {
  parcel_uid: string;
  name: string;
  snapshot_area_mu: number;
};

type ParcelScopeValue = 'unknown' | 'whole_season' | 'selected_parcels' | 'partial_area';

type Pending = {
  status: 'preview' | 'expired';
  digest: string;
  base_version?: number;
  rebased?: boolean;
  markdown: string;
  warnings: { message: string }[];
  notices?: { message: string }[];
  inherited_event_ids?: string[];
  suggested_scopes?: Record<string, SuggestedScope>;
  confirmed_parcels?: ConfirmedParcelOption[];
  possible_duplicates: unknown[];
  field_evidence: FieldEvidence[];
  save_mode?: 'assigned' | 'unassigned';
  plot_id?: string | null;
  season_id?: string | null;
  context?: DraftContext;
  season_info?: { variety_name?: string; crop_type?: string; wheat_type?: string; season_label?: string };
  sowing_info?: Record<string, JsonValue>;
  sowing_meta?: Record<string, JsonValue>;
  events?: Record<string, JsonValue>[];
  assignment_hint?: AssignmentHint | null;
  existing_plots?: PlotItem[];
  existing_seasons?: SeasonItem[];
};

type Draft = { preview_id: string } & (Saved | Pending);

type AssignmentMode = 'existing_plot' | 'new_plot' | 'unassigned';

type EditableEventRow = {
  event_id: string;
  category: string;
  date: string;
  date_raw: string;
  content: string;
  trade: TradeFields;
  qtyRaw: string;
  qtyValue: string;
  qtyUnit: string;
  qtyBasis: 'per_mu' | 'total' | 'unknown';
  parcelScope: ParcelScopeValue;
  coveredAreaMu: string;
  parcelUids: string[];
  notes: string;
};

function makeLocalEventId(): string {
  return typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `evt-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function toEditableRows(events: Record<string, JsonValue>[] | undefined): EditableEventRow[] {
  if (!Array.isArray(events)) return [];
  return events.map((ev) => {
    const qtyObj = eventQuantityObject(ev);
    const basisRaw = qtyObj.basis;
    const qtyBasis: 'per_mu' | 'total' | 'unknown' =
      basisRaw === 'per_mu' || basisRaw === 'total' ? basisRaw : 'unknown';
    const rawScope = ev.parcel_scope;
    const parcelScope: ParcelScopeValue =
      rawScope === 'whole_season' || rawScope === 'selected_parcels' || rawScope === 'partial_area'
        ? rawScope
        : 'unknown';
    const coveredAreaMu =
      typeof ev.covered_area_mu === 'number' && Number.isFinite(ev.covered_area_mu)
        ? String(ev.covered_area_mu)
        : '';
    const parcelUids = Array.isArray(ev.parcel_uids)
      ? ev.parcel_uids.filter((u): u is string => typeof u === 'string' && u.length > 0)
      : [];
    return {
      event_id: typeof ev.event_id === 'string' && ev.event_id ? ev.event_id : makeLocalEventId(),
      category: typeof ev.category === 'string' && EVENT_NAMES[ev.category] ? ev.category : 'fertilization',
      date: typeof ev.date === 'string' ? ev.date : '',
      date_raw: typeof ev.date_raw === 'string' ? ev.date_raw : '',
      content: eventContentText(ev),
      trade: tradeFields(ev),
      qtyValue: numericText(qtyObj),
      qtyUnit: typeof qtyObj.unit === 'string' ? qtyObj.unit : '',
      qtyRaw: typeof qtyObj.raw === 'string' ? qtyObj.raw : '',
      qtyBasis,
      parcelScope,
      coveredAreaMu,
      parcelUids,
      notes: typeof ev.notes === 'string' ? ev.notes : '',
    };
  });
}

function deriveInitialAssignmentMode(draft: Pending): AssignmentMode {
  if (draft.save_mode === 'assigned') {
    return draft.plot_id ? 'existing_plot' : 'new_plot';
  }
  return 'unassigned';
}

export function AgriDraftCard({ sessionId, watch, busy }: { sessionId: string; watch: string; busy: boolean }) {
  const path = `/api/agri/drafts/${encodeURIComponent(sessionId)}`;
  const query = useOwnedQuery<{ draft: Draft | null }>(path, { watch });
  const [dismissedReceiptId, setDismissedReceiptId] = useState<string | null>(null);
  const [discardingExpired, setDiscardingExpired] = useState(false);
  const [failure, setFailure] = useState<{ id: string; message: string } | null>(null);

  const draft = query.data?.draft;
  if (!draft) return null;

  if (draft.status === 'saved') {
    if (dismissedReceiptId === draft.preview_id) return null;
    return (
      <aside
        className="mx-4 mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-agri/30 bg-agri/8 px-3 py-2 text-xs"
        role="status"
        aria-label="农事保存结果"
      >
        <div className="flex items-center gap-2">
          <span className="font-medium text-foreground">
            {draft.save_mode === 'assigned' ? '农事记录已保存' : '已暂存（待关联地块）'} · {draft.record_id}
          </span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-6 px-2 text-xs text-agri hover:text-agri"
            onClick={() => {
              const wb = useWorkbenchStore.getState();
              if (draft.plot_id) {
                wb.openAgriPlot(draft.plot_id);
              } else {
                wb.setIsOpen(true);
                wb.setActiveTab('agri');
              }
            }}
          >
            <ExternalLink className="mr-1 h-3 w-3" />
            在农事台账查看
          </Button>
        </div>
        <button
          type="button"
          className="rounded p-1 text-muted-foreground hover:bg-secondary hover:text-foreground"
          aria-label="关闭保存回执"
          onClick={() => setDismissedReceiptId(draft.preview_id)}
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </aside>
    );
  }

  if (draft.status === 'expired') {
    const discardExpired = async () => {
      setDiscardingExpired(true);
      try {
        await apiRequest<{ status: string }>(
          `${path}/${draft.preview_id}?expected_digest=${encodeURIComponent(draft.digest)}`,
          { method: 'DELETE' },
        );
        query.accept({ draft: null });
      } finally {
        setDiscardingExpired(false);
      }
    };
    return (
      <aside className="mx-4 mb-2 flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs">
        <span>草稿已过期且未保存，请在对话中重新确认或放弃。</span>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={discardingExpired}
          onClick={() => void discardExpired()}
        >
          {discardingExpired ? '清理中…' : '放弃草稿'}
        </Button>
      </aside>
    );
  }

  return (
    <DraftReview
      key={`${draft.preview_id}:${draft.digest}`}
      path={path}
      error={failure?.id === draft.preview_id ? failure.message : ''}
      setError={(message) => setFailure(message ? { id: draft.preview_id, message } : null)}
      draft={draft}
      busy={busy}
      onSaved={(receipt) => {
        useWorkbenchStore.getState().bumpAgriDataVersion();
        query.accept({ draft: { ...receipt, preview_id: draft.preview_id } });
      }}
      onUpdated={(updated) => {
        query.accept({ draft: updated });
      }}
      onDiscarded={() => {
        query.accept({ draft: null });
      }}
      refresh={query.refresh}
    />
  );
}

function DraftReview({
  error,
  setError,
  path,
  draft,
  busy,
  onSaved,
  onUpdated,
  onDiscarded,
  refresh,
}: {
  path: string;
  error: string;
  setError: (message: string) => void;
  draft: Pending & { preview_id: string };
  busy: boolean;
  onSaved: (value: Saved) => void;
  onUpdated: (value: Draft) => void;
  onDiscarded: () => void;
  refresh: () => void;
}) {
  const planting = sowingFacts(draft.sowing_info ?? {}, draft.sowing_meta);
  const existingPlots = draft.existing_plots ?? [];
  const existingSeasons = draft.existing_seasons ?? [];
  const confirmedParcels = draft.confirmed_parcels ?? [];
  const suggestedScopes = draft.suggested_scopes ?? {};
  const initialMode = deriveInitialAssignmentMode(draft);
  const initialCropValue = cropOptionValue(draft.context?.crop_type, draft.context?.wheat_type);
  const initialVarietyValue = draft.season_info?.variety_name ?? '';

  const [showPrevious, setShowPrevious] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [assignmentMode, setAssignmentMode] = useState<AssignmentMode>(initialMode);
  const [assignmentTouched, setAssignmentTouched] = useState(false);
  const [plotId, setPlotId] = useState<string>(draft.plot_id ?? existingPlots[0]?.id ?? '');
  const [plotName, setPlotName] = useState<string>(draft.context?.plot_name ?? '');
  const [areaMu, setAreaMu] = useState<string>(
    draft.context?.area_mu !== undefined && draft.context?.area_mu !== null ? String(draft.context.area_mu) : '',
  );
  const [seasonId, setSeasonId] = useState<string>(draft.season_id ?? '__new__');
  const [seasonLabel, setSeasonLabel] = useState<string>(draft.context?.season_label ?? '');
  const [cropOption, setCropOption] = useState<string>(initialCropValue);
  const [cropTouched, setCropTouched] = useState(false);
  const [varietyName, setVarietyName] = useState<string>(initialVarietyValue);
  const [varietyTouched, setVarietyTouched] = useState(false);
  const [eventRows, setEventRows] = useState<EditableEventRow[]>(() => toEditableRows(draft.events));
  const inherited = new Set(draft.inherited_event_ids);
  const intents = new Map(draft.events?.map(event => [event.event_id, event.intent]));
  const previousCount = eventRows.filter((row) => inherited.has(row.event_id)).length;
  const [dirty, setDirty] = useState(false);

  const [warnings, setWarnings] = useState(false);
  const [duplicates, setDuplicates] = useState(false);
  const [sending, setSending] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [playing, setPlaying] = useState<string | null>(null);

  const candidatePlots = useMemo(() => {
    const ids = draft.assignment_hint?.candidate_plot_ids ?? [];
    return ids
      .map((id) => existingPlots.find((p) => p.id === id))
      .filter((p): p is PlotItem => Boolean(p));
  }, [draft.assignment_hint, existingPlots]);

  const orderedPlots = useMemo(() => {
    const candidateIds = new Set(candidatePlots.map((p) => p.id));
    return [...candidatePlots, ...existingPlots.filter((p) => !candidateIds.has(p.id))];
  }, [candidatePlots, existingPlots]);

  const seasonsForPlot = useMemo(
    () => existingSeasons.filter((s) => s.plot_id === plotId),
    [existingSeasons, plotId],
  );

  const selectedExistingSeason = useMemo(
    () => (assignmentMode === 'existing_plot' && seasonId !== '__new__' ? seasonsForPlot.find((s) => s.id === seasonId) ?? null : null),
    [assignmentMode, seasonId, seasonsForPlot],
  );

  const effectiveAreaDisplay = useMemo(() => {
    const val = selectedExistingSeason?.effective_area_mu ?? selectedExistingSeason?.ledger_area_mu ?? draft.context?.area_mu;
    if (typeof val === 'number' && Number.isFinite(val) && val > 0) return ` ${val} 亩`;
    if (assignmentMode === 'new_plot' && areaMu.trim()) {
      const n = Number(areaMu.trim());
      if (Number.isFinite(n) && n > 0) return ` ${n} 亩`;
    }
    return '田块';
  }, [selectedExistingSeason, draft.context?.area_mu, assignmentMode, areaMu]);

  const markDirty = () => {
    setDirty(true);
    setWarnings(false);
    setDuplicates(false);
    if (error) setError('');
  };

  const syncTargetSeasonDisplay = (picked: SeasonItem | undefined) => {
    setCropTouched(false);
    setVarietyTouched(false);
    if (picked) {
      setSeasonLabel(picked.label);
      setCropOption(picked.crop_type ? cropOptionValue(picked.crop_type, picked.wheat_type) : '');
      setVarietyName(picked.variety_name ?? '');
    } else {
      setVarietyName('');
    }
  };

  const applyHintPlot = (plot: PlotItem) => {
    setAssignmentMode('existing_plot');
    setAssignmentTouched(true);
    setPlotId(plot.id);
    const matchedSeasons = existingSeasons.filter((s) => s.plot_id === plot.id);
    const sameLabel = draft.context?.season_label
      ? matchedSeasons.find((s) => s.label === draft.context?.season_label)
      : undefined;
    if (sameLabel) {
      setSeasonId(sameLabel.id);
      syncTargetSeasonDisplay(sameLabel);
    } else if (matchedSeasons.length === 1) {
      setSeasonId(matchedSeasons[0].id);
      syncTargetSeasonDisplay(matchedSeasons[0]);
    } else {
      setSeasonId('__new__');
      syncTargetSeasonDisplay(undefined);
    }
    markDirty();
  };

  const updateEventRow = (idx: number, patch: Partial<EditableEventRow>) => {
    setEventRows((prev) =>
      prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)),
    );
    markDirty();
  };

  const addEventRow = () => {
    const defaultCat = eventRows.at(-1)?.category || 'fertilization';
    setEventRows((prev) => [
      ...prev,
      {
        event_id: makeLocalEventId(),
        category: defaultCat,
        date: '',
        date_raw: '',
        content: '',
        trade: tradeFields(),
        qtyRaw: '',
        qtyValue: '',
        qtyUnit: '',
        qtyBasis: 'per_mu',
        parcelScope: 'unknown',
        coveredAreaMu: '',
        parcelUids: [],
        notes: '',
      },
    ]);
    markDirty();
  };

  const removeEventRow = (idx: number) => {
    if (eventRows.length <= 1) return;
    setEventRows((prev) => prev.filter((_, i) => i !== idx));
    markDirty();
  };

  const buildPatchPayload = () => {
    const payload: Record<string, JsonValue> = {
      expected_digest: draft.digest,
    };

    if (cropTouched) {
      const { crop_type, wheat_type } = parseCropOption(cropOption);
      payload.crop_type = crop_type;
      payload.wheat_type = wheat_type;
    }

    if (varietyTouched) {
      payload.variety_name = varietyName.trim() || null;
    }

    if (assignmentTouched) {
      payload.assignment_mode = assignmentMode;
      if (assignmentMode === 'existing_plot') {
        if (!plotId) throw new Error('请选择目标地块。');
        payload.plot_id = plotId;
        payload.season_id = seasonId && seasonId !== '__new__' ? seasonId : null;
        if (!payload.season_id) {
          payload.season_label = seasonLabel.trim() || '未分作季';
        }
      } else if (assignmentMode === 'new_plot') {
        const cleanName = plotName.trim();
        if (!cleanName) throw new Error('请填写新建地块名称。');
        payload.plot_name = cleanName;
        payload.season_label = seasonLabel.trim() || '未分作季';
        if (areaMu.trim()) {
          const parsedArea = Number(areaMu.trim());
          if (!Number.isFinite(parsedArea) || parsedArea <= 0) throw new Error('地块面积须为正数。');
          payload.area_mu = parsedArea;
        } else {
          payload.area_mu = null;
        }
      } else {
        payload.plot_name = plotName.trim() || null;
        payload.season_label = seasonLabel.trim() || null;
      }
    }

    if (eventRows.length > 0) {
      const originals = new Map(toEditableRows(draft.events).map((row) => [row.event_id, row]));
      payload.events = eventRows.map((row) => {
        const prev = originals.get(row.event_id);
        const original = prev?.category === row.category ? prev : undefined;
        const ev: Record<string, JsonValue> = { event_id: row.event_id, category: row.category };
        if (row.date !== prev?.date) ev.date = row.date || null;
        if (row.content !== original?.content) ev.content = row.content.trim() || null;
        if (row.notes !== original?.notes) ev.notes = row.notes.trim() || null;
        if (QUANTITY_CATEGORIES.has(row.category) && (row.qtyValue !== original?.qtyValue ||
            row.qtyUnit !== original?.qtyUnit || row.qtyBasis !== original?.qtyBasis)) {
          const qty = buildQuantityPayload(row.category, row.qtyValue, row.qtyUnit, row.qtyBasis);
          if (qty !== undefined) ev.quantity = qty;
        }
        if (row.parcelScope !== (prev?.parcelScope ?? 'unknown')) {
          ev.parcel_scope = row.parcelScope;
        }
        if (row.parcelScope === 'partial_area' || row.parcelScope === 'selected_parcels') {
          if (row.coveredAreaMu !== (prev?.coveredAreaMu ?? '')) {
            const trimmedArea = row.coveredAreaMu.trim();
            if (!trimmedArea) {
              ev.covered_area_mu = null;
            } else {
              const parsed = Number(trimmedArea);
              if (!Number.isFinite(parsed) || parsed <= 0) throw new Error('作业覆盖面积须为正数。');
              ev.covered_area_mu = parsed;
            }
          }
        }
        if (row.parcelScope === 'selected_parcels') {
          const prevUids = (prev?.parcelUids ?? []).join(',');
          if (row.parcelUids.join(',') !== prevUids) {
            ev.parcel_uids = row.parcelUids;
          }
        }
        Object.assign(ev, tradePatch(row.category, row.trade, original?.trade));
        return ev;
      });
    }
    return payload;
  };

  const isStillCurrent = (snap: { activeSessionId: string | null; identityVersion: number; navigationVersion: number }) => {
    const state = useChatStore.getState();
    return (
      state.activeSessionId === snap.activeSessionId &&
      state.identityVersion === snap.identityVersion &&
      state.navigationVersion === snap.navigationVersion
    );
  };

  const confirm = async () => {
    const snap = useChatStore.getState();
    setSending(true);
    setError('');
    try {
      let targetPreviewId = draft.preview_id;
      let targetDigest = draft.digest;
      if (dirty) {
        const patchBody = buildPatchPayload();
        const patched = await apiRequest<{ draft: Draft }>(`${path}/${draft.preview_id}`, {
          method: 'PATCH',
          body: JSON.stringify(patchBody),
        });
        if (!isStillCurrent(snap)) return;
        if (patched.draft.preview_id !== draft.preview_id) {
          setError('草稿已切换为更新版本，请重新核对后再保存。');
          refresh();
          return;
        }
        if (patched.draft.status === 'saved') {
          onSaved(patched.draft);
          return;
        }
        setDirty(false);
        if (
          patched.draft.status !== 'preview'
          || patched.draft.rebased
          || patched.draft.warnings.length
          || patched.draft.possible_duplicates.length
        ) {
          onUpdated(patched.draft);
          setWarnings(false);
          setDuplicates(false);
          setCollapsed(false);
          return;
        }
        targetPreviewId = patched.draft.preview_id;
        targetDigest = patched.draft.digest;
      }
      const receipt = await apiRequest<Saved>(`${path}/${targetPreviewId}/confirm`, {
        method: 'POST',
        body: JSON.stringify({
          digest: targetDigest,
          acknowledge_warnings: warnings,
          allow_duplicate: duplicates,
        }),
      });
      if (isStillCurrent(snap)) onSaved(receipt);
    } catch (cause) {
      if (isStillCurrent(snap)) {
        setError(cause instanceof Error ? cause.message : '保存未确认，请刷新页面查看。');
        refresh();
      }
    } finally {
      if (isStillCurrent(snap)) setSending(false);
    }
  };

  const discard = async () => {
    const snap = useChatStore.getState();
    setDiscarding(true);
    setError('');
    try {
      await apiRequest<{ status: string }>(
        `${path}/${draft.preview_id}?expected_digest=${encodeURIComponent(draft.digest)}`,
        { method: 'DELETE' },
      );
      if (isStillCurrent(snap)) onDiscarded();
    } catch (cause) {
      if (isStillCurrent(snap)) {
        setError(cause instanceof Error ? cause.message : '放弃草稿失败，请刷新查看。');
      }
    } finally {
      if (isStillCurrent(snap)) setDiscarding(false);
    }
  };

  const blocked = busy ? '对话正在处理，结束后即可保存。'
    : !dirty && draft.warnings.length && !warnings ? '请展开草稿，核对并勾选提醒。'
    : !dirty && draft.possible_duplicates.length && !duplicates ? '请核对疑似重复记录是否为另一次作业。' : '';

  const modeBadgeLabel =
    assignmentMode === 'existing_plot'
      ? '归入已有地块'
      : assignmentMode === 'new_plot'
        ? '新建地块归档'
        : '暂不关联（待归属）';

  return (
    <aside
      className="ink-card mx-4 mb-2 text-xs"
      data-tone="agri"
      aria-label="待确认农事记录"
    >
      <div className="flex items-center justify-between gap-2 border-b border-border/70 px-4 py-2.5">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
          <span className="font-serif text-sm font-bold text-foreground">待确认农事记录 · 未保存</span>
          <span className="text-xs text-muted-foreground">{modeBadgeLabel}</span>
          {dirty && <span className="text-xs font-medium text-ochre">已修改待保存</span>}
        </div>
        <button
          type="button"
          className="inline-flex items-center gap-1 rounded px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
          onClick={() => setCollapsed((v) => !v)}
          aria-expanded={!collapsed}
        >
          {collapsed ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          {collapsed ? '展开表单' : '收起'}
        </button>
      </div>

      {!collapsed && (
        <fieldset disabled={sending || discarding} className="max-h-[50dvh] min-w-0 space-y-3.5 overflow-y-auto px-4 py-3">
          {draft.assignment_hint && (draft.assignment_hint.reason || candidatePlots.length > 0) && (
            <div className="border-l-2 border-agri bg-agri/[0.06] px-3 py-2 text-xs text-foreground">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-start gap-1.5 leading-relaxed">
                  <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-agri" />
                  <span>{draft.assignment_hint.reason || '检测到语义相近的已有地块，可直接确认归属：'}</span>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {candidatePlots.map((plot) => (
                    <Button
                      key={plot.id}
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 border-agri/40 bg-card px-2.5 text-xs text-agri shadow-none hover:bg-agri/10 hover:text-agri"
                      onClick={() => applyHintPlot(plot)}
                    >
                      归入「{plot.name}」
                    </Button>
                  ))}
                  {draft.assignment_hint.recommended_action === 'create_new' && draft.context?.plot_name && assignmentMode !== 'new_plot' && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 border-agri/40 bg-card px-2.5 text-xs text-agri shadow-none hover:bg-agri/10 hover:text-agri"
                      onClick={() => {
                        setAssignmentMode('new_plot');
                        setAssignmentTouched(true);
                        setPlotName(draft.context?.plot_name ?? '');
                        markDirty();
                      }}
                    >
                      新建「{draft.context.plot_name}」并归档
                    </Button>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* Section 1: Plot & Season assignment */}
          <section className="space-y-2.5 border-b border-border/70 pb-3" aria-label="地块与作季归属">
            <div className="inline-flex flex-wrap items-center gap-0.5 rounded-lg bg-muted/65 p-0.5" role="group" aria-label="归属方式">
              <button
                type="button"
                disabled={existingPlots.length === 0}
                onClick={() => {
                  setAssignmentMode('existing_plot');
                  setAssignmentTouched(true);
                  const targetPid = plotId || existingPlots[0]?.id || '';
                  if (!plotId && targetPid) setPlotId(targetPid);
                  const nextSeasons = existingSeasons.filter((s) => s.plot_id === targetPid);
                  const picked = nextSeasons.find((s) => s.id === seasonId) ?? (nextSeasons.length === 1 ? nextSeasons[0] : undefined);
                  if (picked) {
                    setSeasonId(picked.id);
                    syncTargetSeasonDisplay(picked);
                  }
                  markDirty();
                }}
                className={`rounded-md px-3 py-1 text-xs transition-colors ${
                  assignmentMode === 'existing_plot'
                    ? 'bg-card font-medium text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground disabled:opacity-45'
                }`}
              >
                归入已有地块
              </button>
              <button
                type="button"
                onClick={() => {
                  setAssignmentMode('new_plot');
                  setAssignmentTouched(true);
                  markDirty();
                }}
                className={`rounded-md px-3 py-1 text-xs transition-colors ${
                  assignmentMode === 'new_plot'
                    ? 'bg-card font-medium text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                新建地块
              </button>
              <button
                type="button"
                onClick={() => {
                  setAssignmentMode('unassigned');
                  setAssignmentTouched(true);
                  markDirty();
                }}
                className={`rounded-md px-3 py-1 text-xs transition-colors ${
                  assignmentMode === 'unassigned'
                    ? 'bg-card font-medium text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                暂不关联（稍后归类）
              </button>
            </div>

            {assignmentMode === 'existing_plot' && (
              <div className="grid gap-2.5 sm:grid-cols-2">
                <div className="space-y-1">
                  <span className="block text-xs text-muted-foreground">所属地块</span>
                  <Select
                    value={plotId}
                    onValueChange={(nextPid) => {
                      setPlotId(nextPid);
                      setAssignmentTouched(true);
                      const nextSeasons = existingSeasons.filter((s) => s.plot_id === nextPid);
                      const picked = nextSeasons.length === 1 ? nextSeasons[0] : undefined;
                      setSeasonId(picked ? picked.id : '__new__');
                      syncTargetSeasonDisplay(picked);
                      markDirty();
                    }}
                  >
                    <SelectTrigger aria-label="所属地块" size="sm" className="h-8 w-full text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {orderedPlots.map((p) => (
                        <SelectItem key={p.id} value={p.id}>
                          {p.name}
                          {p.area_mu !== null ? ` (${p.area_mu} 亩)` : ''}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>

                <div className="space-y-1">
                  <span className="block text-xs text-muted-foreground">所属作季</span>
                  <Select
                    value={seasonId}
                    onValueChange={(nextSid) => {
                      setSeasonId(nextSid);
                      setAssignmentTouched(true);
                      const picked = seasonsForPlot.find((s) => s.id === nextSid);
                      syncTargetSeasonDisplay(picked);
                      markDirty();
                    }}
                  >
                    <SelectTrigger aria-label="所属作季" size="sm" className="h-8 w-full text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {seasonsForPlot.map((s) => (
                        <SelectItem key={s.id} value={s.id}>
                          {s.label}
                          {s.crop_type ? ` · ${cropDisplayLabel(s.crop_type, s.wheat_type)}` : ''}
                        </SelectItem>
                      ))}
                      <SelectItem value="__new__">+ 新建作季 / 自动「未分作季」</SelectItem>
                    </SelectContent>
                  </Select>
                </div>

                {seasonId === '__new__' && (
                  <label className="space-y-1 sm:col-span-2">
                    <span className="block text-xs text-muted-foreground">新作季名称（留空自动归入“未分作季”）</span>
                    <input
                      type="text"
                      aria-label="新作季名称"
                      value={seasonLabel}
                      onChange={(e) => {
                        setSeasonLabel(e.target.value);
                        setAssignmentTouched(true);
                        markDirty();
                      }}
                      placeholder="例如：2026 小麦季（留空默认“未分作季”）"
                      className="h-8 w-full rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                    />
                  </label>
                )}
              </div>
            )}

            {assignmentMode === 'new_plot' && (
              <div className="grid gap-2.5 sm:grid-cols-3">
                <label className="space-y-1">
                  <span className="block text-xs text-muted-foreground">新地块名称 *</span>
                  <input
                    type="text"
                    aria-label="新地块名称"
                    value={plotName}
                    onChange={(e) => {
                      setPlotName(e.target.value);
                      setAssignmentTouched(true);
                      markDirty();
                    }}
                    placeholder="例如：秦武兵地块"
                    className="h-8 w-full rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                  />
                </label>
                <label className="space-y-1">
                  <span className="block text-xs text-muted-foreground">面积（亩，选填）</span>
                  <input
                    type="number"
                    step="0.01"
                    min="0"
                    aria-label="面积（亩）"
                    value={areaMu}
                    onChange={(e) => {
                      setAreaMu(e.target.value);
                      setAssignmentTouched(true);
                      markDirty();
                    }}
                    placeholder="例如：2.5"
                    className="h-8 w-full rounded-md border border-input bg-card px-2.5 text-xs tabular-nums outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                  />
                </label>
                <label className="space-y-1">
                  <span className="block text-xs text-muted-foreground">作季（留空默认“未分作季”）</span>
                  <input
                    type="text"
                    aria-label="作季名称"
                    value={seasonLabel}
                    onChange={(e) => {
                      setSeasonLabel(e.target.value);
                      setAssignmentTouched(true);
                      markDirty();
                    }}
                    placeholder="未分作季"
                    className="h-8 w-full rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                  />
                </label>
              </div>
            )}

            {assignmentMode === 'unassigned' && (
              <div className="grid gap-2.5 sm:grid-cols-2">
                <label className="space-y-1">
                  <span className="block text-xs text-muted-foreground">备注地块名（选填，用于待归属分组）</span>
                  <input
                    type="text"
                    aria-label="备注地块名称"
                    value={plotName}
                    onChange={(e) => {
                      setPlotName(e.target.value);
                      setAssignmentTouched(true);
                      markDirty();
                    }}
                    placeholder="未定归属时可保留口述地块名"
                    className="h-8 w-full rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                  />
                </label>
                <div className="flex items-end pb-1 text-xs text-muted-foreground">
                  暂存到待归属记录，可在右侧「农事」台账中按组一键新建或合并地块。
                </div>
              </div>
            )}

            <div className="grid gap-2.5 sm:grid-cols-2">
              <div className="space-y-1">
                <span className="block text-xs text-muted-foreground">作物类型（选填）</span>
                <Select
                  disabled={Boolean(selectedExistingSeason?.crop_type)}
                  value={cropOption || '__unspecified__'}
                  onValueChange={(value) => {
                    setCropOption(value === '__unspecified__' ? '' : value);
                    setCropTouched(true);
                    markDirty();
                  }}
                >
                  <SelectTrigger aria-label="作物类型" size="sm" className="h-8 w-full text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="__unspecified__">暂不指定</SelectItem>
                    <SelectItem value="rice">水稻</SelectItem>
                    <SelectItem value="winter_wheat">冬小麦</SelectItem>
                    <SelectItem value="spring_wheat">春小麦</SelectItem>
                    <SelectItem value="wheat">小麦（不区分冬春）</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <label className="space-y-1">
                <span className="block text-xs text-muted-foreground">品种名称（选填，留空清除）</span>
                <input
                  type="text"
                  aria-label="品种名称"
                  value={varietyName}
                  onChange={(e) => {
                    setVarietyName(e.target.value);
                    setVarietyTouched(true);
                    markDirty();
                  }}
                  placeholder="例如：南粳9108"
                  className="h-8 w-full rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                />
              </label>
            </div>
          </section>

          {planting.length > 0 && (
            <section aria-label="播种与移栽" className="space-y-1.5 border-b border-border/70 pb-3">
              <h3 className="font-serif text-sm font-bold text-foreground">播种与移栽</h3>
              <dl className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">
                {planting.map(({ key, label, text }) => (
                  <div key={key} className="flex flex-wrap items-baseline gap-2">
                    <dt className="text-xs text-muted-foreground">{label}</dt>
                    <dd className="text-xs font-medium tabular-nums text-foreground">{text}</dd>
                  </div>
                ))}
              </dl>
              <p className="text-xs text-muted-foreground">如需更正播期或播量，请在对话中说明。</p>
            </section>
          )}

          {/* Section 2: Editable event rows */}
          {eventRows.length > 0 && (
            <section className="space-y-2" aria-label="农事事件明细">
              <div className="flex items-center justify-between">
                <h3 className="font-serif text-sm font-bold text-foreground">
                  农事事件明细（{eventRows.length} 条，可直接修改）
                </h3>
                <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={addEventRow}>
                  <Plus className="mr-1 h-3.5 w-3.5" />
                  新增农事
                </Button>
              </div>
              {previousCount > 0 && (
                <button
                  type="button"
                  className="text-xs font-medium text-agri hover:underline"
                  aria-expanded={showPrevious}
                  onClick={() => setShowPrevious(!showPrevious)}
                >
                  {showPrevious ? '收起' : '展开'}上轮待保存 {previousCount} 条 · 将与本轮一起保存
                </button>
              )}
              <div className="divide-y divide-border/70 border-y border-border/75 bg-background/50">
                {eventRows.map((row, idx) => (!inherited.has(row.event_id) || showPrevious) && (() => {
                  const intent = intents.get(row.event_id);
                  const intentText = inherited.has(row.event_id)
                    ? '上轮待保存'
                    : intent === 'correct'
                      ? '本轮更正'
                      : intent === 'supplement'
                        ? '本轮补充'
                        : '本轮新增';
                  const intentColor = inherited.has(row.event_id)
                    ? 'text-muted-foreground'
                    : intent === 'correct'
                      ? 'text-ochre'
                      : intent === 'supplement'
                        ? 'text-mineral'
                        : 'text-agri';

                  return (
                    <div
                      key={row.event_id}
                      className="grid items-center gap-2 px-2.5 py-2.5 sm:grid-cols-[96px_132px_1fr_auto]"
                    >
                      <span className={`text-xs font-medium sm:col-span-4 ${intentColor}`}>
                        {intentText}
                        {!row.date && row.date_raw && (
                          <span className="font-normal text-muted-foreground"> · {displayDateText(row.date_raw)}</span>
                        )}
                      </span>
                      <Select
                        value={row.category}
                        onValueChange={(value) =>
                          updateEventRow(idx, {
                            category: value,
                            trade: tradeFields(),
                            qtyRaw: '',
                            qtyValue: '',
                            qtyUnit: '',
                            qtyBasis: 'unknown',
                          })
                        }
                      >
                        <SelectTrigger aria-label={`事件 ${idx + 1} 类别`} size="sm" className="h-8 w-full px-2 text-xs">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {Object.entries(EVENT_NAMES).map(([code, label]) => (
                            <SelectItem key={code} value={code}>
                              {label}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      <input
                        type="date"
                        aria-label={`事件 ${idx + 1} 日期`}
                        value={row.date}
                        onChange={(e) => updateEventRow(idx, { date: e.target.value })}
                        className="h-8 rounded-md border border-input bg-card px-2 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                      />
                      <input
                        type="text"
                        aria-label={`事件 ${idx + 1} 内容`}
                        value={row.content}
                        onChange={(e) => updateEventRow(idx, { content: e.target.value })}
                        placeholder={EVENT_CONTENT_PLACEHOLDERS[row.category] || '输入农事操作内容'}
                        className="h-8 rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                      />
                      <button
                        type="button"
                        disabled={eventRows.length <= 1}
                        aria-label={`删除第 ${idx + 1} 条事件`}
                        title={eventRows.length <= 1 ? '至少保留一条农事事件' : '删除该事件'}
                        onClick={() => removeEventRow(idx)}
                        className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-transparent text-muted-foreground hover:bg-destructive/10 hover:text-destructive disabled:opacity-30"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>

                      <AgriTradeFields
                        category={row.category}
                        prefix={`事件 ${idx + 1}`}
                        fields={row.trade}
                        onChange={(trade) => updateEventRow(idx, { trade })}
                      />
                      {row.category === 'cost' && (
                        <input
                          aria-label={`事件 ${idx + 1} 备注`}
                          value={row.notes}
                          placeholder="备注（选填）"
                          className="h-8 rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14 sm:col-span-full"
                          onChange={(e) => updateEventRow(idx, { notes: e.target.value })}
                        />
                      )}
                      {QUANTITY_CATEGORIES.has(row.category) && (
                        <div className="flex flex-wrap items-center gap-2 sm:col-span-4">
                          {row.qtyRaw && !row.qtyValue && (
                            <span className="w-full text-xs text-muted-foreground">原述：{row.qtyRaw}</span>
                          )}
                          <span className="text-xs text-muted-foreground">用量</span>
                          <input
                            type="text"
                            aria-label={`事件 ${idx + 1} 用量`}
                            value={row.qtyValue}
                            onChange={(e) => updateEventRow(idx, { qtyValue: e.target.value })}
                            placeholder="值或区间"
                            className="h-8 w-24 rounded-md border border-input bg-card px-2 text-xs tabular-nums outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                          />
                          <input
                            type="text"
                            aria-label={`事件 ${idx + 1} 单位`}
                            value={row.qtyUnit}
                            onChange={(e) => updateEventRow(idx, { qtyUnit: e.target.value })}
                            placeholder="单位(斤/kg)"
                            className="h-8 w-24 rounded-md border border-input bg-card px-2 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                          />
                          <Select
                            value={row.qtyBasis}
                            onValueChange={(value) =>
                              updateEventRow(idx, { qtyBasis: value as 'per_mu' | 'total' | 'unknown' })
                            }
                          >
                            <SelectTrigger aria-label={`事件 ${idx + 1} 基准`} size="sm" className="h-8 w-28 px-2 text-xs">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="per_mu">每亩</SelectItem>
                              <SelectItem value="total">总量</SelectItem>
                              <SelectItem value="unknown">基准待补</SelectItem>
                            </SelectContent>
                          </Select>
                          <input
                            type="text"
                            aria-label={`事件 ${idx + 1} 备注`}
                            value={row.notes}
                            onChange={(e) => updateEventRow(idx, { notes: e.target.value })}
                            placeholder="备注（选填）"
                            className="h-8 min-w-[130px] flex-1 rounded-md border border-input bg-card px-2.5 text-xs outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                          />
                        </div>
                      )}
                      {(QUANTITY_CATEGORIES.has(row.category) || Boolean(suggestedScopes[row.event_id]) || row.parcelScope !== 'unknown') && (
                        <div className="flex flex-wrap items-center gap-2 sm:col-span-4">
                          <span className="text-xs text-muted-foreground">作业范围</span>
                          <Select
                            value={row.parcelScope}
                            onValueChange={(value) => {
                              const nextScope = value as ParcelScopeValue;
                              updateEventRow(idx, {
                                parcelScope: nextScope,
                                ...(nextScope === 'unknown' || nextScope === 'whole_season' ? { coveredAreaMu: '', parcelUids: [] } : {}),
                              });
                            }}
                          >
                            <SelectTrigger aria-label={`事件 ${idx + 1} 作业范围`} size="sm" className="h-8 w-40 px-2 text-xs">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="unknown">尚不明确</SelectItem>
                              <SelectItem value="whole_season">全部{effectiveAreaDisplay}</SelectItem>
                              <SelectItem value="partial_area">部分面积</SelectItem>
                              <SelectItem value="selected_parcels" disabled={confirmedParcels.length === 0 && row.parcelUids.length === 0}>
                                指定田块
                              </SelectItem>
                            </SelectContent>
                          </Select>
                          {row.parcelScope === 'partial_area' && (
                            <input
                              type="number"
                              step="0.01"
                              min="0"
                              aria-label={`事件 ${idx + 1} 覆盖亩数`}
                              value={row.coveredAreaMu}
                              onChange={(e) => updateEventRow(idx, { coveredAreaMu: e.target.value })}
                              placeholder="作业亩数"
                              className="h-8 w-28 rounded-md border border-input bg-card px-2 text-xs tabular-nums outline-none focus-visible:border-seal/70 focus-visible:ring-[2px] focus-visible:ring-seal/14"
                            />
                          )}
                          {row.parcelScope === 'selected_parcels' && confirmedParcels.length > 0 && (
                            <div className="flex flex-wrap items-center gap-2">
                              {confirmedParcels.map((parcel) => {
                                const checked = row.parcelUids.includes(parcel.parcel_uid);
                                return (
                                  <label key={parcel.parcel_uid} className="inline-flex items-center gap-1.5 text-xs">
                                    <input
                                      type="checkbox"
                                      checked={checked}
                                      onChange={(e) => {
                                        const next = e.target.checked
                                          ? [...row.parcelUids, parcel.parcel_uid]
                                          : row.parcelUids.filter((u) => u !== parcel.parcel_uid);
                                        updateEventRow(idx, { parcelUids: next });
                                      }}
                                    />
                                    <span>
                                      {parcel.name} ({parcel.snapshot_area_mu}亩)
                                    </span>
                                  </label>
                                );
                              })}
                            </div>
                          )}
                          {suggestedScopes[row.event_id]?.parcel_scope === 'whole_season' && row.parcelScope !== 'whole_season' && (
                            <div className="flex flex-wrap items-center gap-2 border-l-2 border-ochre bg-ochre/8 px-2.5 py-1 text-xs text-foreground">
                              <span>
                                模型建议全田
                                {suggestedScopes[row.event_id]?.raw ? `（原述：“${suggestedScopes[row.event_id]?.raw}”）` : ''}
                                ，默认不乘整季面积
                              </span>
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                className="h-6 border-ochre/45 px-2 text-xs text-ochre shadow-none hover:bg-ochre/10 hover:text-ochre"
                                onClick={() => updateEventRow(idx, { parcelScope: 'whole_season', coveredAreaMu: '', parcelUids: [] })}
                              >
                                采纳全部{effectiveAreaDisplay}
                              </Button>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })())}
              </div>
            </section>
          )}

          {/* Section 3: Collapsible Original Markdown & Evidence */}
          <details className="border-t border-border/70 pt-2.5 text-xs">
            <summary className="cursor-pointer select-none font-medium text-muted-foreground hover:text-foreground">
              {draft.field_evidence.length ? `原文依据（${draft.field_evidence.length}）与完整结构预览` : '完整结构预览'}
            </summary>
            <div className="mt-2.5 space-y-2.5">
              <section className="space-y-2 border-t border-border/60 pt-2.5" aria-label="原文依据">
                <h3 className="font-semibold text-foreground">原文依据</h3>
                {draft.field_evidence.length === 0 && <p className="text-muted-foreground">暂无可对照的原文片段。</p>}
                {draft.field_evidence.map((source) => (
                  <div key={source.id} className="space-y-1 border-l-2 border-agri/40 bg-background/70 px-3 py-2">
                    <p className="break-words">
                      <strong title={source.field}>{source.label}：</strong>
                      {source.raw}
                    </p>
                    {source.page != null && <p className="text-muted-foreground">PDF 第 {source.page} 页</p>}
                    {source.sheet && (
                      <p className="text-muted-foreground">
                        {source.sheet} {source.cell_range}
                      </p>
                    )}
                    {source.start_seconds != null && (
                      <p className="tabular-nums text-muted-foreground">
                        音频 {source.start_seconds.toFixed(1)} 秒
                        {source.end_seconds != null && `–${source.end_seconds.toFixed(1)} 秒`}
                      </p>
                    )}
                    {source.playable && source.attachment_version && (
                      <>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-7 px-2 text-xs"
                          onClick={() => setPlaying(playing === source.id ? null : source.id)}
                        >
                          {playing === source.id ? '关闭' : '听原音'}
                        </Button>
                        {playing === source.id && (
                          <EvidenceAudio source={source} path={path} version={source.attachment_version} />
                        )}
                      </>
                    )}
                  </div>
                ))}
              </section>
              <MarkdownContent content={draft.markdown} compact />
            </div>
          </details>

          {draft.notices?.map((notice, idx) => <p key={idx} className="text-xs text-muted-foreground">{notice.message}</p>)}
          {!dirty && !!draft.warnings.length && (
            <div className="space-y-1.5 border-l-2 border-ochre bg-ochre/8 px-3 py-2.5 text-xs">
              {draft.warnings.map((w, idx) => (
                <p key={idx} className="leading-relaxed text-foreground">
                  {w.message}
                </p>
              ))}
              <label className="flex items-center gap-2 font-medium text-foreground">
                <input
                  type="checkbox"
                  checked={warnings}
                  onChange={(event) => setWarnings(event.target.checked)}
                />
                已确认上述提醒
              </label>
            </div>
          )}

          {!dirty && !!draft.possible_duplicates.length && (
            <label className="flex items-center gap-2 border-l-2 border-ochre bg-ochre/8 px-3 py-2.5 text-xs font-medium text-foreground">
              <input
                type="checkbox"
                checked={duplicates}
                onChange={(event) => setDuplicates(event.target.checked)}
              />
              确认非重复记录
            </label>
          )}
        </fieldset>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/70 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            className="ink-primary-btn h-8 px-3.5 text-xs"
            disabled={!!blocked || sending || discarding}
            onClick={() => void confirm()}
          >
            {sending ? '保存中…' : '确认保存'}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-8 px-3 text-xs shadow-none"
            disabled={busy || sending || discarding}
            onClick={() => void discard()}
          >
            {discarding ? '放弃中…' : '不保存 / 放弃草稿'}
          </Button>
        </div>
        <span role="status" className="text-xs text-muted-foreground">{blocked || '可直接修改后保存，或在对话中补充说明'}</span>
      </div>
      {error && (
        <p role="alert" className="border-t border-destructive/20 px-4 py-2 text-xs text-destructive">
          {error}
        </p>
      )}
    </aside>
  );
}

function EvidenceAudio({ source, path, version }: { source: FieldEvidence; path: string; version: string }) {
  const [audio, setAudio] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const uri = `${path}/evidence?${new URLSearchParams({ attachment_id: source.attachment_id, version })}`;
  useEffect(() => {
    const control = new AbortController();
    let objectUrl: string | undefined;
    void (async () => {
      try {
        const result = await fetch(uri, { credentials: 'same-origin', signal: control.signal });
        if (!result.ok) throw new Error('Evidence unavailable');
        const blob = await result.blob();
        if (control.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setAudio(objectUrl);
      } catch {
        if (!control.signal.aborted) setError(true);
      }
    })();
    return () => {
      control.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [uri]);
  if (error) return <p role="alert">原音无法播放，请查看原附件。</p>;
  if (!audio) return <p role="status">加载原音中…</p>;
  return (
    <audio
      controls
      preload="metadata"
      className="max-w-full"
      aria-label={`原音：${source.label}`}
      src={audio}
      onLoadedMetadata={(event) => {
        if (source.start_seconds != null) event.currentTarget.currentTime = source.start_seconds;
      }}
      onPlay={(event) => {
        const player = event.currentTarget;
        if (source.end_seconds != null && player.currentTime >= source.end_seconds) player.currentTime = source.start_seconds ?? 0;
      }}
      onTimeUpdate={(event) => {
        if (source.end_seconds != null && event.currentTarget.currentTime >= source.end_seconds) {
          event.currentTarget.pause();
        }
      }}
      onError={() => setError(true)}
    />
  );
}
