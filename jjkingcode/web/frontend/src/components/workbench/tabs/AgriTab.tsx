import { useEffect, useMemo, useState } from 'react';
import {
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  Download,
  FileText,
  Locate,
  Lock,
  MapPin,
  MessageSquarePlus,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Sprout,
  Trash2,
  Undo2,
  X,
} from 'lucide-react';
import type { Feature } from 'geojson';
import type { JsonValue } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { isAgriLayerId } from '@/lib/mapConstants';
import { extractFeatureDisplayName } from '@/lib/mapCoordinates';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useMapStore } from '@/store/useMapStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { EmptyState, ErrorNotice, Loading, display } from '@/components/Feedback';
import type { AgriContext, EventEntry, ParcelItem, PlotItem, RecordItem, SeasonEnvironment } from './agri/agriTypes';
import {
  EVENT_NAMES,
  QUANTITY_CATEGORIES,
  asRecordObject,
  buildQuantityPayload,
  computeSeasonSummary,
  cropDisplayLabel,
  cropOptionValue,
  eventContentText,
  eventQuantityObject,
  eventQuotes,
  eventSortKey,
  eventStates,
  extractAgronomicSnapshot,
  formatAreaMu,
  formatSeasonTabLabel,
  formatShortTimestamp,
  numericText,
  parseCropOption,
  parseOptionalAreaMu,
} from './agri/agriHelpers';
import { AgriBoundaryDrawer } from './agri/AgriBoundaryDrawer';
import { AgriEventForm, type ParcelScopeOption } from './agri/AgriEventForm';
import { tradeFields, tradePatch } from './agri/AgriTradeFields';
import { AgriEventsLedger } from './agri/AgriEventsLedger';
import {
  MultiSeasonComparisonList,
  SeasonKpiOverview,
  SeasonReconciliationPanel,
} from './agri/AgriSeasonSummary';

export function AgriTab() {
  const chat = useActiveChat();
  const agriDataVersion = useWorkbenchStore((state) => state.agriDataVersion);
  const agriFocusPlotId = useWorkbenchStore((state) => state.agriFocusPlotId);
  const bumpAgriDataVersion = useWorkbenchStore((state) => state.bumpAgriDataVersion);
  const clearAgriFocusPlot = useWorkbenchStore((state) => state.clearAgriFocusPlot);

  const [selectedPlotId, setSelectedPlotId] = useState<string | null>(null);
  const [season, setSeason] = useState('all');
  const [categoryFilter, setCategoryFilter] = useState('all');
  const [plotSearch, setPlotSearch] = useState('');
  const [notesExpanded, setNotesExpanded] = useState(false);
  const [detail, setDetail] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Plot creating & editing state
  const [creatingPlot, setCreatingPlot] = useState(false);
  const [newPlotName, setNewPlotName] = useState('');
  const [newPlotArea, setNewPlotArea] = useState('');
  const [editingPlotId, setEditingPlotId] = useState<string | null>(null);
  const [plotNameDraft, setPlotNameDraft] = useState('');
  const [plotAreaDraft, setPlotAreaDraft] = useState('');
  const [deletePlotTarget, setDeletePlotTarget] = useState<{
    id: string;
    name: string;
    seasonCount: number;
    eventCount: number;
    geomCount: number;
  } | null>(null);
  const [deletePendingTarget, setDeletePendingTarget] = useState<{
    recordId: string;
    title: string;
    count: number;
    eventIds?: string[];
  } | null>(null);
  const [expandedPendingGroups, setExpandedPendingGroups] = useState<Record<string, boolean>>({});
  const [assigningGroupKey, setAssigningGroupKey] = useState<string | null>(null);
  const [assignTargetPlotId, setAssignTargetPlotId] = useState('');
  const [assignTargetSeasonId, setAssignTargetSeasonId] = useState('__new__');
  const [assignSeasonLabel, setAssignSeasonLabel] = useState('');
  const [selectedPendingEventIds, setSelectedPendingEventIds] = useState<Record<string, string[]>>({});
  const [bindingPlotId, setBindingPlotId] = useState<string | null>(null);
  const [selectedBindLayerIds, setSelectedBindLayerIds] = useState<string[]>([]);
  const [bindApplyArea, setBindApplyArea] = useState(false);
  const [editingGeomId, setEditingGeomId] = useState<string | null>(null);
  const [geomNameDraft, setGeomNameDraft] = useState('');

  // Season creating & editing state
  const [addingSeasonPlotId, setAddingSeasonPlotId] = useState<string | null>(null);
  const [newSeasonLabel, setNewSeasonLabel] = useState('');
  const [newSeasonCrop, setNewSeasonCrop] = useState('rice');
  const [newSeasonStartDate, setNewSeasonStartDate] = useState('');
  const [newSeasonEndDate, setNewSeasonEndDate] = useState('');
  const [editingSeasonId, setEditingSeasonId] = useState<string | null>(null);
  const [seasonLabelDraft, setSeasonLabelDraft] = useState('');
  const [seasonCropDraft, setSeasonCropDraft] = useState('rice');
  const [seasonLedgerDraft, setSeasonLedgerDraft] = useState('');
  const [seasonPolicyDraft, setSeasonPolicyDraft] = useState<'ledger_first' | 'confirmed_geom_first'>('ledger_first');
  const [seasonStartDateDraft, setSeasonStartDateDraft] = useState('');
  const [seasonEndDateDraft, setSeasonEndDateDraft] = useState('');
  const [syncingEnv, setSyncingEnv] = useState(false);
  const [unlockingSeasonId, setUnlockingSeasonId] = useState<string | null>(null);
  const [unlockReasonDraft, setUnlockReasonDraft] = useState('');

  // Inline event editing state
  const [editingEventId, setEditingEventId] = useState<string | null>(null);
  const [editDate, setEditDate] = useState('');
  const [editContent, setEditContent] = useState('');
  const [editQtyValue, setEditQtyValue] = useState('');
  const [editQtyUnit, setEditQtyUnit] = useState('');
  const [editQtyBasis, setEditQtyBasis] = useState<'per_mu' | 'total' | 'unknown'>('unknown');
  const [editTrade, setEditTrade] = useState(() => tradeFields());
  const [addTrade, setAddTrade] = useState(() => tradeFields());
  const [editOriginal, setEditOriginal] = useState<Record<string, JsonValue>>({});
  const [editNotes, setEditNotes] = useState('');

  // Add new event form state
  const [adding, setAdding] = useState(false);
  const [addPlotId, setAddPlotId] = useState('');
  const [addNewPlotName, setAddNewPlotName] = useState('');
  const [addNewPlotArea, setAddNewPlotArea] = useState('');
  const [addSeasonId, setAddSeasonId] = useState('');
  const [addNewSeasonLabel, setAddNewSeasonLabel] = useState('');
  const [addNewSeasonCrop, setAddNewSeasonCrop] = useState('rice');
  const [addCategory, setAddCategory] = useState('fertilization');
  const [addDate, setAddDate] = useState('');
  const [addContent, setAddContent] = useState('');
  const [addQtyValue, setAddQtyValue] = useState('');
  const [addQtyUnit, setAddQtyUnit] = useState('');
  const [addQtyBasis, setAddQtyBasis] = useState<'per_mu' | 'total' | 'unknown'>('total');
  const [addNotes, setAddNotes] = useState('');
  const [addParcelScope, setAddParcelScope] = useState<ParcelScopeOption>('unknown');
  const [addCoveredAreaMu, setAddCoveredAreaMu] = useState('');
  const [addParcelUids, setAddParcelUids] = useState<string[]>([]);
  const [parcelUndoNotice, setParcelUndoNotice] = useState<{ commitId: string; label: string } | null>(null);

  const watchKey = `${chat.resourceVersion}:${agriDataVersion}`;
  const context = useOwnedQuery<AgriContext>('/api/agri/context', { watch: watchKey });
  const params = new URLSearchParams();
  if (selectedPlotId) {
    params.set('plot_id', selectedPlotId);
    if (season !== 'all') params.set('season_id', season);
  }
  const records = useOwnedQuery<{ records: RecordItem[] }>(`/api/agri/records?${params}`, {
    watch: watchKey,
  });
  const plotParcelsQuery = useOwnedQuery<{ total: number; items: ParcelItem[] }>(
    selectedPlotId
      ? `/api/agri/plots/${encodeURIComponent(selectedPlotId)}/parcels?limit=500${season !== 'all' ? `&season_id=${encodeURIComponent(season)}` : ''}`
      : null,
    { watch: watchKey },
  );
  const recordDetail = useOwnedQuery<Record<string, JsonValue>>(
    detail ? `/api/agri/records/${encodeURIComponent(detail)}` : null,
  );
  const seasonEnvQuery = useOwnedQuery<SeasonEnvironment>(
    selectedPlotId && season !== 'all'
      ? `/api/agri/seasons/${encodeURIComponent(season)}/environment`
      : null,
    { watch: watchKey },
  );

  const activeSid = chat.activeSessionId;
  const mapDraft = useMapStore((state) => (activeSid ? (state.sessions[activeSid] ?? state.canvas) : state.canvas));
  const bindableMapLayers = (mapDraft?.layers ?? []).filter(
    (layer) => !isAgriLayerId(layer.id) && layer.data.features.length > 0,
  );

  const resetSubForms = () => {
    setSeason('all');
    setCategoryFilter('all');
    setNotesExpanded(false);
    setCreatingPlot(false);
    setAdding(false);
    setEditingPlotId(null);
    setBindingPlotId(null);
    setSelectedBindLayerIds([]);
    setEditingGeomId(null);
    setAddingSeasonPlotId(null);
    setEditingSeasonId(null);
    setEditingEventId(null);
    setDetail(null);
    setActionError(null);
  };

  const enterPlot = (plotId: string) => {
    resetSubForms();
    setSelectedPlotId(plotId);
  };

  const leavePlot = () => {
    resetSubForms();
    setSelectedPlotId(null);
  };

  useEffect(() => {
    if (agriFocusPlotId) {
      enterPlot(agriFocusPlotId);
      clearAgriFocusPlot();
    }
  }, [agriFocusPlotId, clearAgriFocusPlot]);

  useEffect(() => {
    if (selectedPlotId !== null && context.data && !context.data.plots.some((p) => p.id === selectedPlotId)) {
      leavePlot();
    }
  }, [selectedPlotId, context.data]);

  const events = useMemo(() => {
    const map = new Map<string, EventEntry>();
    [...(records.data?.records ?? [])].reverse().forEach((record) => {
      const states = eventStates(record.field_meta ?? {});
      const quotes = eventQuotes(record.sources);
      (record.events ?? []).forEach((event) => {
        if (typeof event.event_id !== 'string' || !event.event_id.trim()) return;
        const id = event.event_id;
        if (event.deleted === true) {
          map.delete(id);
          return;
        }
        map.set(id, {
          value: event,
          context: { ...asRecordObject(record.record?.season_info), ...record.context },
          fieldMeta: record.field_meta,
          quotes: quotes.get(id),
          states: states.get(id) ?? map.get(id)?.states ?? [],
          recordId: record.id,
          plotId: record.plot_id ?? null,
          seasonId: record.season_id ?? null,
        });
      });
      states.forEach((labels, id) => {
        const entry = map.get(id);
        if (entry) entry.states = labels;
      });
    });
    return map;
  }, [records.data?.records]);

  const seasonVersion = (sid: string | null) =>
    sid ? context.data?.seasons.find((s) => s.id === sid)?.version : undefined;

  const refreshAll = () => {
    context.refresh();
    records.refresh();
    plotParcelsQuery.refresh();
    if (detail) recordDetail.refresh();
  };

  const openAddForm = () => {
    setActionError(null);
    setCreatingPlot(false);
    const plots = context.data?.plots ?? [];
    const seasons = context.data?.seasons ?? [];
    if (!plots.length) {
      setAddPlotId('__new__');
      setAddSeasonId('__new__');
    } else {
      const defaultPlot =
        selectedPlotId && plots.some((p) => p.id === selectedPlotId) ? selectedPlotId : plots[0].id;
      const matchingSeasons = seasons.filter((s) => s.plot_id === defaultPlot);
      const defaultSeason =
        season !== 'all' && matchingSeasons.some((s) => s.id === season)
          ? season
          : (matchingSeasons[0]?.id ?? '__new__');
      setAddPlotId(defaultPlot);
      setAddSeasonId(defaultSeason);
    }
    setAddNewPlotName('');
    setAddNewPlotArea('');
    setAddNewSeasonLabel('');
    setAddNewSeasonCrop('rice');
    setAddCategory('fertilization');
    setAddTrade(tradeFields());
    setAddDate('');
    setAddContent('');
    setAddQtyValue('');
    setAddQtyUnit('');
    setAddQtyBasis('total');
    setAddNotes('');
    setAddParcelScope('unknown');
    setAddCoveredAreaMu('');
    setAddParcelUids([]);
    setAdding(true);
  };

  const handleCreateEvent = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setActionError(null);
    try {
      const economic = tradePatch(addCategory, addTrade);
      const qtyPayload = QUANTITY_CATEGORIES.has(addCategory)
        ? buildQuantityPayload(addCategory, addQtyValue, addQtyUnit, addQtyBasis) : undefined;
      let targetPlotId = addPlotId;
      let targetSeasonId = addSeasonId;
      let expected: number | undefined;

      if (targetPlotId === '__new__') {
        const cleanPlot = addNewPlotName.trim();
        if (!cleanPlot) throw new Error('请输入新地块名称。');
        const createdPlot = await apiRequest<{ id: string }>('/api/agri/plots', {
          method: 'POST',
          body: JSON.stringify({
            name: cleanPlot,
            area_mu: parseOptionalAreaMu(addNewPlotArea),
          }),
        });
        targetPlotId = createdPlot.id;
        targetSeasonId = '__new__';
      }

      if (targetSeasonId === '__new__') {
        const cleanSeason = addNewSeasonLabel.trim();
        if (!cleanSeason) throw new Error('请输入新作季名称。');
        const createdSeason = await apiRequest<{ id: string; version?: number }>('/api/agri/seasons', {
          method: 'POST',
          body: JSON.stringify({
            plot_id: targetPlotId,
            label: cleanSeason,
            ...parseCropOption(addNewSeasonCrop),
          }),
        });
        targetSeasonId = createdSeason.id;
        expected = createdSeason.version ?? 1;
      } else {
        expected = seasonVersion(targetSeasonId);
      }

      if (!targetPlotId || !targetSeasonId) {
        throw new Error('请选择或新建地块与作季。');
      }

      const body: Record<string, JsonValue> = {
        plot_id: targetPlotId,
        season_id: targetSeasonId,
        category: addCategory,
      };
      if (expected !== undefined) body.expected_version = expected;
      if (addDate.trim()) body.date = addDate.trim();
      if (addContent.trim()) body.content = addContent.trim();
      if (addCategory !== 'sale' && addNotes.trim()) body.notes = addNotes.trim();
      Object.assign(body, economic);
      if (qtyPayload !== undefined) body.quantity = qtyPayload;
      if (addParcelScope && addParcelScope !== 'unknown') {
        body.parcel_scope = addParcelScope;
      }
      if (addParcelScope === 'selected_parcels' && addParcelUids.length > 0) {
        body.parcel_uids = addParcelUids;
      }
      const parsedCovered = parseOptionalAreaMu(addCoveredAreaMu);
      if (parsedCovered !== null && parsedCovered !== undefined) {
        body.covered_area_mu = parsedCovered;
      }

      await apiRequest('/api/agri/events', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      setAdding(false);
      setDetail(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '添加失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const startEditEvent = (id: string, event: Record<string, JsonValue>) => {
    setActionError(null);
    setEditingEventId(id);
    setEditDate(typeof event.date === 'string' ? event.date : '');
    setEditContent(eventContentText(event));
    const qtyObj = eventQuantityObject(event);
    setEditOriginal(event);
    setEditTrade(tradeFields(event));
    setEditQtyValue(numericText(qtyObj));
    setEditQtyUnit(typeof qtyObj.unit === 'string' ? qtyObj.unit : '');
    const basis = qtyObj.basis;
    setEditQtyBasis(basis === 'per_mu' || basis === 'total' ? basis : 'unknown');
    setEditNotes(typeof event.notes === 'string' ? event.notes : '');
  };

  const handleSaveEvent = async (
    recordId: string,
    eventId: string,
    seasonId: string | null,
    category: string,
  ) => {
    setSaving(true);
    setActionError(null);
    try {
      const body: Record<string, JsonValue> = tradePatch(category, editTrade, tradeFields(editOriginal));
      if (editDate !== (editOriginal.date ?? '')) body.date = editDate || null;
      if (editContent !== eventContentText(editOriginal)) body.content = editContent.trim() || null;
      if (category !== 'sale' && editNotes !== (editOriginal.notes ?? '')) body.notes = editNotes.trim() || null;
      const initial = eventQuantityObject(editOriginal);
      if (editQtyValue !== numericText(initial) || editQtyUnit !== (initial.unit ?? '') || editQtyBasis !== (initial.basis ?? 'unknown')) {
        const quantity = buildQuantityPayload(category, editQtyValue, editQtyUnit, editQtyBasis);
        if (quantity !== undefined) body.quantity = quantity;
      }
      if (!Object.keys(body).length) {
        setEditingEventId(null);
        return;
      }
      const expected = seasonVersion(seasonId);
      if (expected !== undefined) body.expected_version = expected;

      await apiRequest(`/api/agri/records/${encodeURIComponent(recordId)}/events/${encodeURIComponent(eventId)}`, {
        method: 'PATCH',
        body: JSON.stringify(body),
      });
      setEditingEventId(null);
      setDetail(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '保存失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteEvent = async (recordId: string, eventId: string, seasonId: string | null) => {
    if (!window.confirm('确定删除这条记录？删除后无法恢复。')) return;
    setSaving(true);
    setActionError(null);
    try {
      const expected = seasonVersion(seasonId);
      const qs = expected !== undefined ? `?expected_version=${encodeURIComponent(String(expected))}` : '';
      await apiRequest(`/api/agri/records/${encodeURIComponent(recordId)}/events/${encodeURIComponent(eventId)}${qs}`, {
        method: 'DELETE',
      });
      if (editingEventId === eventId) setEditingEventId(null);
      setDetail(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '删除失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleCreatePlot = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newPlotName.trim()) {
      setActionError('请输入地块名称。');
      return;
    }
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest('/api/agri/plots', {
        method: 'POST',
        body: JSON.stringify({
          name: newPlotName.trim(),
          area_mu: parseOptionalAreaMu(newPlotArea),
        }),
      });
      setCreatingPlot(false);
      setNewPlotName('');
      setNewPlotArea('');
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '创建失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleSavePlot = async (plotId: string) => {
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/plots/${encodeURIComponent(plotId)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          name: plotNameDraft.trim(),
          area_mu: parseOptionalAreaMu(plotAreaDraft),
        }),
      });
      setEditingPlotId(null);
      setDetail(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '保存失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleCreateSeasonForPlot = async (e: React.FormEvent, targetPlotId: string) => {
    e.preventDefault();
    if (!targetPlotId || !newSeasonLabel.trim()) {
      setActionError('请输入作季名称。');
      return;
    }
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest('/api/agri/seasons', {
        method: 'POST',
        body: JSON.stringify({
          plot_id: targetPlotId,
          label: newSeasonLabel.trim(),
          start_date: newSeasonStartDate.trim() || null,
          end_date: newSeasonEndDate.trim() || null,
          ...parseCropOption(newSeasonCrop),
        }),
      });
      setAddingSeasonPlotId(null);
      setNewSeasonLabel('');
      setNewSeasonStartDate('');
      setNewSeasonEndDate('');
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '创建失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleSaveSeason = async (seasonId: string) => {
    if (!seasonLabelDraft.trim()) {
      setActionError('作季名称不能为空。');
      return;
    }
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/seasons/${encodeURIComponent(seasonId)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          label: seasonLabelDraft.trim(),
          ledger_area_mu: parseOptionalAreaMu(seasonLedgerDraft),
          area_basis_policy: seasonPolicyDraft,
          start_date: seasonStartDateDraft.trim() || null,
          end_date: seasonEndDateDraft.trim() || null,
          ...parseCropOption(seasonCropDraft),
        }),
      });
      setEditingSeasonId(null);
      setDetail(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '保存失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleSyncSeasonEnvironment = async (seasonId: string) => {
    setSyncingEnv(true);
    setActionError(null);
    try {
      const updated = await apiRequest<SeasonEnvironment>(`/api/agri/seasons/${encodeURIComponent(seasonId)}/environment/sync`, {
        method: 'POST',
        body: JSON.stringify({ force: false }),
      });
      seasonEnvQuery.accept(updated);
      bumpAgriDataVersion();
      seasonEnvQuery.refresh();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '同步气象/土壤参考数据失败，请重试。');
    } finally {
      setSyncingEnv(false);
    }
  };

  const handleLockSeason = async (seasonId: string, label: string) => {
    if (!window.confirm(`确定对作季「${label}」执行结季封存？封存后将冻结当前汇总、面积分母与田块边界快照（后续如需修订须填写审计解封理由）。`)) {
      return;
    }
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/seasons/${encodeURIComponent(seasonId)}/lock`, {
        method: 'POST',
        body: JSON.stringify({ reason: '工作台显式结季封存' }),
      });
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '结季封存失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleUnlockSeason = async (seasonId: string) => {
    const cleanReason = unlockReasonDraft.trim();
    if (cleanReason.length < 2) {
      setActionError('解封已封存作季必须输入至少 2 个字符的审计理由。');
      return;
    }
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/seasons/${encodeURIComponent(seasonId)}/unlock`, {
        method: 'POST',
        body: JSON.stringify({ reason: cleanReason }),
      });
      setUnlockingSeasonId(null);
      setUnlockReasonDraft('');
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '审计解封失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteSeason = async (seasonId: string, label: string) => {
    const activeCount = [...events.values()].filter((entry) => entry.seasonId === seasonId).length;
    const message = activeCount > 0
      ? `确定删除作季「${label}」？该作季下的 ${activeCount} 条农事记录也会一并删除，删除后无法恢复。`
      : `确定删除作季「${label}」？`;
    if (!window.confirm(message)) return;
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/seasons/${encodeURIComponent(seasonId)}`, {
        method: 'DELETE',
      });
      if (season === seasonId) {
        setSeason('all');
        setCategoryFilter('all');
      }
      if (editingSeasonId === seasonId) {
        setEditingSeasonId(null);
      }
      setDetail(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '删除失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleLocatePlot = async (plotId: string, parcelUid?: string) => {
    setActionError(null);
    try {
      const sid = chat.activeSessionId ?? (await chat.ensureSession());
      useMapStore.getState().ensure(sid);
      const fc = await apiRequest<{ type: 'FeatureCollection'; features: Feature[] }>(
        `/api/agri/plots/${encodeURIComponent(plotId)}/parcels?geojson=1${season !== 'all' ? `&season_id=${encodeURIComponent(season)}` : ''}`,
      );
      if (!fc.features || fc.features.length === 0) {
        setActionError('该农场尚未入库田块边界，请先导入图层或绘制。');
        return;
      }
      // Sync or focus aggregated agri_plot_${plotId} layer without breaking other plots
      const allResp = await apiRequest<{ feature_collection: { type: 'FeatureCollection'; features: Feature[] } }>(
        `/api/agri/parcels${season !== 'all' ? `?season_id=${encodeURIComponent(season)}` : ''}`,
      );
      if (allResp?.feature_collection) {
        useMapStore.getState().syncAgriPlotLayers(sid, allResp.feature_collection);
      }
      useMapStore.getState().focusAgriPlot(sid, plotId, undefined, parcelUid);
      useWorkbenchStore.getState().setActiveTab('map');
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '加载田块边界失败。');
    }
  };

  const handleInspectMapLayer = (layerId: string) => {
    if (!activeSid) return;
    if (useMapStore.getState().focusLayer(activeSid, layerId)) {
      useWorkbenchStore.getState().setActiveTab('map');
    }
  };

  const handleGoDrawPlotBoundary = async (plotId: string, plotName: string) => {
    setActionError(null);
    try {
      const sid = chat.activeSessionId ?? (await chat.ensureSession());
      useMapStore.getState().ensure(sid);
      useMapStore.getState().setPendingPlotBind(sid, { plotId, plotName });
      setBindingPlotId(null);
      setSelectedBindLayerIds([]);
      useWorkbenchStore.getState().setActiveTab('map');
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '无法打开地图绘制。');
    }
  };

  const handleBindSelectedLayers = async (plotId: string) => {
    const layers = bindableMapLayers.filter(
      (item) => selectedBindLayerIds.includes(item.id) && item.data.features.length > 0,
    );
    if (layers.length === 0) {
      setActionError('请至少选择一个图层。');
      return;
    }
    // Full-feature preservation: extract ALL polygon features across selected layers (NEVER truncate to features[0]!)
    const allFeatures: Feature[] = [];
    let anyApprox = false;
    let allHandDrawn = true;
    for (const layer of layers) {
      if (layer.coordinateApproximate) anyApprox = true;
      if (!layer.id.startsWith('draw_')) allHandDrawn = false;
      layer.data.features.forEach((feat, idx) => {
        if (feat.geometry?.type === 'Polygon' || feat.geometry?.type === 'MultiPolygon') {
          allFeatures.push({
            type: 'Feature',
            ...(feat.id !== undefined ? { id: feat.id } : {}),
            properties: {
              ...(feat.properties ?? {}),
              name: extractFeatureDisplayName(feat, layer.label, idx, layer.data.features.length),
            },
            geometry: feat.geometry,
          });
        }
      });
    }
    if (allFeatures.length === 0) {
      setActionError('所选图层不包含有效的多边形田块要素。');
      return;
    }

    setSaving(true);
    setActionError(null);
    try {
      const plan = await apiRequest<{
        plan_id: string;
        digest: string;
        can_commit: boolean;
        blocking_reasons?: string[];
        diff_summary?: { raw_sum_mu?: number };
      }>(`/api/agri/plots/${encodeURIComponent(plotId)}/parcels/import-preview`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: activeSid ?? 'web_workbench',
          season_id: season !== 'all' ? season : undefined,
          features: allFeatures,
          source_name: layers.map((l) => l.label).join('+').slice(0, 80),
          default_status: 'candidate',
          coord_source_grade: anyApprox ? 'gcj02_approx_sketch' : (allHandDrawn ? 'web_wgs84_edit' : 'survey_wgs84'),
        }),
      });
      if (!plan.can_commit) {
        throw new Error((plan.blocking_reasons ?? ['存在阻断性空间冲突']).join('；'));
      }
      await apiRequest(`/api/agri/plots/${encodeURIComponent(plotId)}/parcels/commit`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: activeSid ?? 'web_workbench',
          plan_id: plan.plan_id,
          digest: plan.digest,
          acknowledge_warnings: true,
        }),
      });
      if (bindApplyArea && plan.diff_summary?.raw_sum_mu) {
        await apiRequest(`/api/agri/plots/${encodeURIComponent(plotId)}`, {
          method: 'PATCH',
          body: JSON.stringify({ area_mu: plan.diff_summary.raw_sum_mu }),
        });
      }
      if (activeSid) {
        layers.forEach((layer) => {
          if (layer.id.startsWith('draw_')) {
            useMapStore.getState().removeLayer(activeSid, layer.id);
          }
        });
      }
      setBindingPlotId(null);
      setSelectedBindLayerIds([]);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '导入田块图层失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleSwitchParcelRole = async (
    plotId: string,
    parcelUids: string[],
    nextRole: 'candidate' | 'confirmed' | 'excluded',
  ) => {
    setSaving(true);
    setActionError(null);
    try {
      const res = await apiRequest<{
        mode: 'committed' | 'preview';
        plan?: { blocking_reasons?: string[] };
      }>(`/api/agri/plots/${encodeURIComponent(plotId)}/parcels/status`, {
        method: 'POST',
        body: JSON.stringify({
          targets: parcelUids,
          membership_role: nextRole,
          season_id: season !== 'all' ? season : undefined,
          acknowledge_warnings: true,
        }),
      });
      if (res.mode === 'preview' && res.plan?.blocking_reasons?.length) {
        throw new Error(res.plan.blocking_reasons.join('；'));
      }
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '切换田块状态失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleSaveBoundGeomName = async (plotId: string, parcelUid: string) => {
    const clean = geomNameDraft.trim();
    if (!clean) {
      setActionError('田块名称不能为空。');
      return;
    }
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(
        `/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(parcelUid)}`,
        {
          method: 'PATCH',
          body: JSON.stringify({ name: clean }),
        },
      );
      setEditingGeomId(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '重命名失败。');
    } finally {
      setSaving(false);
    }
  };

  const handleUnbindGeometry = async (plotId: string, parcelUid?: string) => {
    if (!parcelUid) return;
    const targetParcel = (plotParcelsQuery.data?.items ?? []).find((p) => p.parcel_uid === parcelUid);
    const parcelName = targetParcel?.name ?? '该田块';
    setSaving(true);
    setActionError(null);
    try {
      const res = await apiRequest<{ receipt?: { commit_id?: string } }>(
        `/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(parcelUid)}`,
        {
          method: 'DELETE',
          body: JSON.stringify({
            session_id: activeSid ?? 'web_workbench',
            season_id: season !== 'all' ? season : undefined,
            acknowledge_warnings: true,
          }),
        },
      );
      const sid = chat.activeSessionId;
      if (sid && useMapStore.getState().ensure(sid)) {
        useMapStore.getState().removeFeature(sid, `agri_plot_${plotId}:${parcelUid}`);
      }
      const cid = res?.receipt?.commit_id;
      if (cid) {
        setParcelUndoNotice({ commitId: cid, label: `已删除田块「${parcelName}」` });
      }
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '删除田块失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleUndoParcelCommit = async () => {
    if (!parcelUndoNotice) return;
    const target = parcelUndoNotice;
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/commits/${encodeURIComponent(target.commitId)}/undo`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      setParcelUndoNotice(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '撤销失败，请刷新后重试。');
    } finally {
      setSaving(false);
    }
  };

  const goToChatAgri = async () => {
    const sid = await chat.ensureSession();
    if (useChatStore.getState().activeSessionId === sid) {
      chat.setGuide(true);
      useWorkbenchStore.getState().setMobileView('chat');
      requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
    }
  };

  const existingPlots = (context.data?.plots ?? []).filter((p) => p.status !== 'archived' && p.status !== 'voided');
  const existingSeasons = (context.data?.seasons ?? []).filter((s) => s.status !== 'archived' && s.status !== 'voided');
  const allRecords = records.data?.records ?? [];

  const switchToExistingPlot = () => {
    if (!existingPlots.length) return;
    const nextPlot =
      selectedPlotId && existingPlots.some((p) => p.id === selectedPlotId)
        ? selectedPlotId
        : existingPlots[0].id;
    const matching = existingSeasons.filter((s) => s.plot_id === nextPlot);
    setAddPlotId(nextPlot);
    setAddSeasonId(
      season !== 'all' && matching.some((s) => s.id === season)
        ? season
        : (matching[0]?.id ?? '__new__'),
    );
  };

  const handleAddPlotChange = (nextPlot: string) => {
    setAddPlotId(nextPlot);
    if (nextPlot === '__new__') {
      setAddSeasonId('__new__');
    } else {
      const firstSeason = existingSeasons.find((s) => s.plot_id === nextPlot);
      setAddSeasonId(firstSeason?.id ?? '__new__');
    }
  };

  const plotIdSet = useMemo(() => new Set(existingPlots.map((p) => p.id)), [existingPlots]);

  const eventCountByPlot = useMemo(() => {
    const counts = new Map<string, number>();
    for (const entry of events.values()) {
      if (entry.plotId) {
        counts.set(entry.plotId, (counts.get(entry.plotId) ?? 0) + 1);
      }
    }
    return counts;
  }, [events]);

  const snapshotByPlot = useMemo(() => {
    const grouped = new Map<string, RecordItem[]>();
    for (const rec of allRecords) {
      if (rec.plot_id) {
        const list = grouped.get(rec.plot_id) ?? [];
        list.push(rec);
        grouped.set(rec.plot_id, list);
      }
    }
    const result = new Map<string, ReturnType<typeof extractAgronomicSnapshot>>();
    grouped.forEach((recs, pid) => result.set(pid, extractAgronomicSnapshot(recs)));
    return result;
  }, [allRecords]);

  const sortEventEntries = (list: Array<[string, EventEntry]>) =>
    list.sort(([, left], [, right]) =>
      eventSortKey(left.value, left.context).localeCompare(eventSortKey(right.value, right.context)),
    );

  const orphanEventEntries = sortEventEntries(
    [...events.entries()].filter(([, entry]) => entry.plotId === null || !plotIdSet.has(entry.plotId)),
  );

  const pendingGroups = useMemo(() => {
    const groups = new Map<
      string,
      {
        recordId: string;
        suggestedPlotName: string | null;
        seasonLabel: string | null;
        cropType: string | null;
        wheatType: string | null;
        entries: Array<[string, EventEntry]>;
      }
    >();
    for (const pair of orphanEventEntries) {
      const [, entry] = pair;
      const rid = entry.recordId;
      let grp = groups.get(rid);
      if (!grp) {
        const rawPlotName = typeof entry.context.plot_name === 'string' && entry.context.plot_name.trim()
          ? entry.context.plot_name.trim()
          : null;
        const rawSeasonLabel = typeof entry.context.season_label === 'string' && entry.context.season_label.trim()
          ? entry.context.season_label.trim()
          : null;
        const rawCrop = typeof entry.context.crop_type === 'string' && entry.context.crop_type.trim()
          ? entry.context.crop_type.trim()
          : null;
        const rawWheat = typeof entry.context.wheat_type === 'string' && entry.context.wheat_type.trim()
          ? entry.context.wheat_type.trim()
          : null;
        grp = {
          recordId: rid,
          suggestedPlotName: rawPlotName,
          seasonLabel: rawSeasonLabel,
          cropType: rawCrop,
          wheatType: rawWheat,
          entries: [],
        };
        groups.set(rid, grp);
      }
      grp.entries.push(pair);
    }
    return [...groups.values()];
  }, [orphanEventEntries]);

  const openDeletePlotDialog = (item: PlotItem) => {
    setActionError(null);
    const geomCount = item.geometry_count ?? (item.geometries?.length ?? (item.has_geometry ? 1 : 0));
    const seasonCount = item.season_count ?? existingSeasons.filter((s) => s.plot_id === item.id).length;
    const eventCount = item.event_count ?? eventCountByPlot.get(item.id) ?? 0;
    setDeletePlotTarget({
      id: item.id,
      name: item.name,
      seasonCount,
      eventCount,
      geomCount,
    });
  };

  const handleDeletePlot = async (mode: 'archive' = 'archive') => {
    if (!deletePlotTarget) return;
    const targetId = deletePlotTarget.id;
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/plots/${encodeURIComponent(targetId)}?mode=${mode}`, {
        method: 'DELETE',
      });
      setDeletePlotTarget(null);
      if (selectedPlotId === targetId) {
        setSelectedPlotId(null);
        setSeason('all');
        setCategoryFilter('all');
        setDetail(null);
      }
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '归档地块失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleAssignPendingGroup = async (
    group: (typeof pendingGroups)[number],
    opts: { createPlotName?: string; plotId?: string; seasonId?: string; seasonLabel?: string },
  ) => {
    setSaving(true);
    setActionError(null);
    try {
      const selected = selectedPendingEventIds[group.recordId] ?? [];
      const eventIds =
        selected.length > 0 && selected.length < group.entries.length ? selected : undefined;
      await apiRequest('/api/agri/pending/assign', {
        method: 'POST',
        body: JSON.stringify({
          record_ids: [group.recordId],
          create_plot_name: opts.createPlotName,
          plot_id: opts.plotId,
          season_id: opts.seasonId && opts.seasonId !== '__new__' ? opts.seasonId : undefined,
          season_label: opts.seasonLabel || group.seasonLabel || '未分作季',
          crop_type: group.cropType,
          wheat_type: group.wheatType,
          event_ids: eventIds,
        }),
      });
      setAssigningGroupKey(null);
      setSelectedPendingEventIds((prev) => {
        const next = { ...prev };
        delete next[group.recordId];
        return next;
      });
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '归入地块失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const handleConfirmDeletePending = async () => {
    if (!deletePendingTarget) return;
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest('/api/agri/pending/delete', {
        method: 'POST',
        body: JSON.stringify({
          record_ids: [deletePendingTarget.recordId],
          event_ids: deletePendingTarget.eventIds,
        }),
      });
      setSelectedPendingEventIds((prev) => {
        const next = { ...prev };
        delete next[deletePendingTarget.recordId];
        return next;
      });
      setDeletePendingTarget(null);
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '删除暂存记录失败，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const deleteDialogs = (
    <>
      <AlertDialog open={deletePlotTarget !== null} onOpenChange={(open) => { if (!open && !saving) setDeletePlotTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除地块「{deletePlotTarget?.name ?? ''}」</AlertDialogTitle>
            <AlertDialogDescription>
              该地块包含 {deletePlotTarget?.seasonCount ?? 0} 个作季、{deletePlotTarget?.eventCount ?? 0} 条农事记录与 {deletePlotTarget?.geomCount ?? 0} 块田块边界。
              删除后会移出当前列表，历史数据仍保留在本地库中以免误删。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter className="flex-wrap gap-2">
            <AlertDialogCancel disabled={saving}>取消</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              disabled={saving}
              onClick={(e) => {
                e.preventDefault();
                void handleDeletePlot('archive');
              }}
            >
              {saving ? '删除中…' : '确认删除'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={deletePendingTarget !== null} onOpenChange={(open) => { if (!open && !saving) setDeletePendingTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除待归属记录「{deletePendingTarget?.title ?? ''}」</AlertDialogTitle>
            <AlertDialogDescription>
              将永久删除本次选中的 {deletePendingTarget?.count ?? 0} 条待归属农事记录，删除后无法恢复。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={saving}>取消</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              disabled={saving}
              onClick={(e) => {
                e.preventDefault();
                void handleConfirmDeletePending();
              }}
            >
              {saving ? '删除中…' : '确认删除'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );

  const activePlot = selectedPlotId
    ? (existingPlots.find((p) => p.id === selectedPlotId) ?? null)
    : null;

  const detailEventEntries = activePlot
    ? sortEventEntries(
        [...events.entries()].filter(
          ([, entry]) =>
            (!entry.plotId || entry.plotId === activePlot.id) &&
            (season === 'all' || entry.seasonId === season),
        ),
      )
    : [];

  const detailRecords = activePlot
    ? allRecords.filter(
        (record) =>
          (!record.plot_id || record.plot_id === activePlot.id) &&
          (season === 'all' || record.season_id === season),
      )
    : [];

  const detailSnapshot = useMemo(
    () => extractAgronomicSnapshot(detailRecords),
    [detailRecords],
  );

  const detailSummary = useMemo(
    () => computeSeasonSummary(detailEventEntries.map(([, entry]) => entry)),
    [detailEventEntries],
  );

  const seasonSummaryBySeasonId = useMemo(() => {
    const bySeason = new Map<string, EventEntry[]>();
    for (const entry of events.values()) {
      if (entry.seasonId) {
        const list = bySeason.get(entry.seasonId) ?? [];
        list.push(entry);
        bySeason.set(entry.seasonId, list);
      }
    }
    const result = new Map<string, ReturnType<typeof computeSeasonSummary>>();
    bySeason.forEach((list, sid) => result.set(sid, computeSeasonSummary(list)));
    return result;
  }, [events]);

  const snapshotBySeasonId = useMemo(() => {
    const bySeason = new Map<string, RecordItem[]>();
    for (const rec of allRecords) {
      if (rec.season_id) {
        const list = bySeason.get(rec.season_id) ?? [];
        list.push(rec);
        bySeason.set(rec.season_id, list);
      }
    }
    const result = new Map<string, ReturnType<typeof extractAgronomicSnapshot>>();
    bySeason.forEach((list, sid) => result.set(sid, extractAgronomicSnapshot(list)));
    return result;
  }, [allRecords]);

  const activePlotParcels = plotParcelsQuery.data?.items ?? [];
  const confirmedParcels = useMemo(
    () => activePlotParcels.filter((p) => p.membership_role === 'confirmed'),
    [activePlotParcels],
  );

  const addEventFormElement = adding && (
    <AgriEventForm
      saving={saving}
      existingPlots={existingPlots}
      existingSeasons={existingSeasons}
      confirmedParcels={confirmedParcels}
      lockedPlotId={activePlot?.id ?? null}
      addPlotId={addPlotId}
      addNewPlotName={addNewPlotName}
      addNewPlotArea={addNewPlotArea}
      addSeasonId={addSeasonId}
      addNewSeasonLabel={addNewSeasonLabel}
      addNewSeasonCrop={addNewSeasonCrop}
      addCategory={addCategory}
      addDate={addDate}
      addContent={addContent}
      addQtyValue={addQtyValue}
      addQtyUnit={addQtyUnit}
      addQtyBasis={addQtyBasis}
      addNotes={addNotes}
      addParcelScope={addParcelScope}
      addCoveredAreaMu={addCoveredAreaMu}
      addParcelUids={addParcelUids}
      onChangePlotId={handleAddPlotChange}
      onSwitchToExistingPlot={switchToExistingPlot}
      onChangeNewPlotName={setAddNewPlotName}
      onChangeNewPlotArea={setAddNewPlotArea}
      onChangeSeasonId={setAddSeasonId}
      onChangeNewSeasonLabel={setAddNewSeasonLabel}
      onChangeNewSeasonCrop={setAddNewSeasonCrop}
      trade={addTrade}
      onTradeChange={setAddTrade}
      onChangeCategory={value => {
        setAddCategory(value);
        setAddTrade(tradeFields());
        setAddQtyValue('');
        setAddQtyUnit('');
      }}
      onChangeDate={setAddDate}
      onChangeContent={setAddContent}
      onChangeQtyValue={setAddQtyValue}
      onChangeQtyUnit={setAddQtyUnit}
      onChangeQtyBasis={setAddQtyBasis}
      onChangeNotes={setAddNotes}
      onChangeParcelScope={setAddParcelScope}
      onChangeCoveredAreaMu={setAddCoveredAreaMu}
      onToggleParcelUid={(uid, checked) =>
        setAddParcelUids((prev) => (checked ? [...new Set([...prev, uid])] : prev.filter((u) => u !== uid)))
      }
      onSubmit={(e) => void handleCreateEvent(e)}
      onCancel={() => setAdding(false)}
    />
  );

  // ==================== LEVEL 2: PLOT DETAIL VIEW ====================
  if (activePlot) {
    const geomCount = activePlot.parcel_count ?? activePlot.geometry_count ?? (activePlotParcels.length || (activePlot.has_geometry ? 1 : 0));
    const plotSeasons = existingSeasons.filter((s) => s.plot_id === activePlot.id);
    const activeSeasonObj = season !== 'all' ? (plotSeasons.find((s) => s.id === season) ?? null) : null;
    const isSeasonLocked = activeSeasonObj?.status === 'locked';
    const isBinding = bindingPlotId === activePlot.id;
    const isAddingSeason = addingSeasonPlotId === activePlot.id;

    // Category summary & filtering
    const categoryCounts = new Map<string, number>();
    for (const [, entry] of detailEventEntries) {
      const cat = String(entry.value.category ?? '');
      if (cat) categoryCounts.set(cat, (categoryCounts.get(cat) ?? 0) + 1);
    }
    const filteredEvents =
      categoryFilter === 'all'
        ? detailEventEntries
        : detailEventEntries.filter(([, entry]) => String(entry.value.category ?? '') === categoryFilter);

    const dossierItems = [
      detailSnapshot.variety ? { label: '品种 / 材料', value: detailSnapshot.variety } : null,
      detailSnapshot.seasonRole || detailSnapshot.croppingSystem
        ? {
            label: '种植制度',
            value: [detailSnapshot.croppingSystem, detailSnapshot.seasonRole].filter(Boolean).join(' · '),
          }
        : null,
      detailSnapshot.plantingSummary ? { label: '建植方式', value: detailSnapshot.plantingSummary } : null,
      detailSnapshot.seedSummary ? { label: '播种用量', value: detailSnapshot.seedSummary } : null,
      detailSnapshot.spacingSummary ? { label: '栽插密度', value: detailSnapshot.spacingSummary } : null,
      detailSnapshot.tillageSummary ? { label: '整地 / 前茬', value: detailSnapshot.tillageSummary } : null,
      detailSnapshot.waterSummary ? { label: '水浆管理', value: detailSnapshot.waterSummary } : null,
      detailSnapshot.soilSummary ? { label: '土壤理化', value: detailSnapshot.soilSummary } : null,
    ].filter((item): item is { label: string; value: string } => Boolean(item));

    const showSeasonSublabel = season === 'all' && plotSeasons.length > 1;
    const isMultiSeasonOverview = season === 'all' && plotSeasons.length > 1;
    const activeSeasonTitle = activeSeasonObj
      ? formatSeasonTabLabel(activeSeasonObj.label, activeSeasonObj.crop_type, activeSeasonObj.wheat_type)
      : plotSeasons.length === 1
        ? formatSeasonTabLabel(plotSeasons[0].label, plotSeasons[0].crop_type, plotSeasons[0].wheat_type)
        : undefined;

    return (
      <section className="space-y-5 p-4 sm:p-5" aria-label="农事数据工作区">
        {/* Top Navigation Bar */}
        <div className="flex items-center justify-between gap-2">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-8 gap-1.5 px-2 text-xs font-medium text-muted-foreground hover:text-foreground"
            aria-label="返回地块列表"
            onClick={leavePlot}
          >
            <ArrowLeft className="size-3.5" />
            返回地块列表
          </Button>
          <div className="flex items-center gap-1.5">
            {geomCount > 0 && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7.5 gap-1.5 px-2.5 text-xs shadow-none"
                onClick={() => void handleLocatePlot(activePlot.id)}
              >
                <Locate className="size-3.5 text-agri" />
                在地图查看
              </Button>
            )}
            <Button
              size="icon"
              variant="ghost"
              className="h-8 w-8 text-muted-foreground hover:text-foreground"
              aria-label="刷新农事数据"
              onClick={refreshAll}
            >
              <RefreshCw className="size-3.5" />
            </Button>
          </div>
        </div>

        <ErrorNotice message={actionError ?? records.error ?? context.error ?? recordDetail.error} onRetry={refreshAll} />

        {parcelUndoNotice && (
          <div
            role="status"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-agri/30 bg-agri/8 px-3 py-2 text-xs text-foreground"
          >
            <span>{parcelUndoNotice.label}</span>
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 gap-1 px-2.5 text-xs text-agri shadow-none hover:bg-agri/10"
                disabled={saving}
                onClick={() => void handleUndoParcelCommit()}
              >
                <Undo2 className="size-3.5" />
                撤销删除
              </Button>
              <button
                type="button"
                aria-label="关闭撤销提示"
                className="p-1 text-muted-foreground hover:text-foreground"
                onClick={() => setParcelUndoNotice(null)}
              >
                <X className="size-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* Zone 1: Plot Masthead & Spatial Boundaries (Flat architectural sheet, no card-in-card) */}
        <div
          data-plot-card={activePlot.id}
          className="space-y-3 border-y border-border/80 bg-background/55 px-4 py-3.5 text-xs"
        >
          {editingPlotId === activePlot.id ? (
            <div className="flex flex-wrap items-center gap-2">
              <Input
                aria-label="地块名称"
                className="h-8 w-44 text-xs"
                value={plotNameDraft}
                onChange={(e) => setPlotNameDraft(e.target.value)}
              />
              <Input
                type="number"
                step="any"
                min="0"
                aria-label="地块面积"
                placeholder="面积(亩)"
                className="h-8 w-28 text-xs tabular-nums"
                value={plotAreaDraft}
                onChange={(e) => setPlotAreaDraft(e.target.value)}
              />
              <Button
                size="sm"
                className="ink-primary-btn h-8 px-3 text-xs"
                disabled={saving}
                onClick={() => void handleSavePlot(activePlot.id)}
              >
                保存
              </Button>
              <Button
                size="sm"
                variant="ghost"
                className="h-8 px-2.5 text-xs"
                disabled={saving}
                onClick={() => setEditingPlotId(null)}
              >
                取消
              </Button>
            </div>
          ) : (
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0 space-y-1.5">
                <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
                  <h2 className="font-serif text-lg font-bold tracking-tight text-foreground">
                    {activePlot.name}
                  </h2>
                  <span className="text-xs font-medium tabular-nums text-muted-foreground">
                    {activePlot.area_mu !== null ? `${formatAreaMu(activePlot.area_mu)} 亩` : '面积未记录'}
                  </span>
                </div>
                {detailSnapshot.location && (
                  <p className="flex items-start gap-1.5 text-xs leading-relaxed text-muted-foreground">
                    <MapPin className="mt-0.5 size-3.5 shrink-0 text-muted-foreground/80" />
                    <span>{detailSnapshot.location}</span>
                  </p>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7.5 shrink-0 px-2 text-xs text-muted-foreground hover:text-foreground"
                  aria-label={`编辑地块 ${activePlot.name}`}
                  onClick={() => {
                    setActionError(null);
                    setEditingPlotId(activePlot.id);
                    setPlotNameDraft(activePlot.name);
                    setPlotAreaDraft(activePlot.area_mu !== null ? String(activePlot.area_mu) : '');
                  }}
                >
                  <Pencil className="mr-1 size-3.5" />
                  编辑
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7.5 shrink-0 px-2 text-xs text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                  aria-label={`删除地块 ${activePlot.name}`}
                  disabled={saving}
                  onClick={() => openDeletePlotDialog(activePlot)}
                >
                  <Trash2 className="mr-1 size-3.5" />
                  删除地块
                </Button>
              </div>
            </div>
          )}

          <AgriBoundaryDrawer
            plot={activePlot}
            parcels={activePlotParcels}
            hasActiveSeason={Boolean(activeSeasonObj)}
            activeSeasonLabel={activeSeasonObj ? activeSeasonTitle : undefined}
            seasonLocked={isSeasonLocked}
            saving={saving}
            bindableMapLayers={bindableMapLayers}
            isBinding={isBinding}
            selectedBindLayerIds={selectedBindLayerIds}
            bindApplyArea={bindApplyArea}
            editingGeomId={editingGeomId}
            geomNameDraft={geomNameDraft}
            onToggleBinding={() => {
              setActionError(null);
              if (isBinding) {
                setBindingPlotId(null);
                setSelectedBindLayerIds([]);
              } else {
                setBindingPlotId(activePlot.id);
                setSelectedBindLayerIds(bindableMapLayers.length === 1 ? [bindableMapLayers[0].id] : []);
                setBindApplyArea(activePlot.area_mu === null);
              }
            }}
            onCloseBinding={() => {
              setBindingPlotId(null);
              setSelectedBindLayerIds([]);
            }}
            onToggleSelectBindLayer={(layerId, checked) => {
              setSelectedBindLayerIds((prev) =>
                checked ? [...new Set([...prev, layerId])] : prev.filter((id) => id !== layerId),
              );
            }}
            onSetBindApplyArea={setBindApplyArea}
            onBindSelectedLayers={() => void handleBindSelectedLayers(activePlot.id)}
            onGoDrawBoundary={() => void handleGoDrawPlotBoundary(activePlot.id, activePlot.name)}
            onLocateBoundary={(gid) => void handleLocatePlot(activePlot.id, gid)}
            onInspectMapLayer={handleInspectMapLayer}
            onStartEditGeom={(gid, name) => {
              setActionError(null);
              setEditingGeomId(gid);
              setGeomNameDraft(name);
            }}
            onChangeGeomNameDraft={setGeomNameDraft}
            onSaveGeomName={(gid) => void handleSaveBoundGeomName(activePlot.id, gid)}
            onCancelEditGeom={() => setEditingGeomId(null)}
            onUnbindGeometry={(gid) => void handleUnbindGeometry(activePlot.id, gid)}
            onSwitchParcelRole={(uids, role) => void handleSwitchParcelRole(activePlot.id, uids, role)}
          />
        </div>

        {/* Zone 2: Season Selector + Concrete KPIs + Dossier + Reconciliation */}
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <button
              type="button"
              onClick={() => {
                setSeason('all');
                setCategoryFilter('all');
              }}
              className={`h-8 rounded-lg border px-3 text-xs transition-[color,background-color,border-color] duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40 ${
                season === 'all'
                  ? 'border-primary bg-primary font-medium text-primary-foreground'
                  : 'border-border/80 bg-card text-foreground hover:bg-muted/65'
              }`}
            >
              全部作季
            </button>
            {plotSeasons.map((s) => {
              const selected = season === s.id;
              const tabLabel = formatSeasonTabLabel(s.label, s.crop_type, s.wheat_type);
              return (
                <div
                  key={s.id}
                  className={`inline-flex h-8 items-center rounded-lg border transition-[color,background-color,border-color] duration-150 ${
                    selected
                      ? 'border-foreground/80 bg-secondary/75 font-medium text-foreground'
                      : 'border-border/80 bg-card text-foreground hover:bg-muted/60'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => {
                      setSeason(s.id);
                      setCategoryFilter('all');
                    }}
                    className="inline-flex h-full items-center gap-1.5 rounded-l-lg px-3 text-xs focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40"
                  >
                    <span>{tabLabel}</span>
                    {s.status === 'locked' && (
                      <span className="inline-flex items-center gap-0.5 text-xs font-medium text-ochre">
                        <Lock className="size-3" />
                        已封存
                      </span>
                    )}
                  </button>
                  {s.status !== 'locked' && (
                    <div className="flex items-center border-l border-border/60 pl-0.5 pr-1">
                      <button
                        type="button"
                        aria-label={`编辑作季 ${s.label}`}
                        onClick={() => {
                          setActionError(null);
                          setEditingSeasonId(s.id);
                          setSeasonLabelDraft(s.label);
                          setSeasonCropDraft(cropOptionValue(s.crop_type, s.wheat_type));
                          setSeasonLedgerDraft(s.ledger_area_mu != null ? String(s.ledger_area_mu) : '');
                          setSeasonPolicyDraft(
                            s.area_basis_policy === 'confirmed_geom_first' ? 'confirmed_geom_first' : 'ledger_first',
                          );
                          setSeasonStartDateDraft(s.start_date ?? '');
                          setSeasonEndDateDraft(s.end_date ?? '');
                        }}
                        className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40"
                      >
                        <Pencil className="size-3" />
                      </button>
                      <button
                        type="button"
                        aria-label={`删除作季 ${s.label}`}
                        title="删除作季"
                        disabled={saving}
                        onClick={() => void handleDeleteSeason(s.id, s.label)}
                        className="rounded p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40 disabled:opacity-50"
                      >
                        <Trash2 className="size-3" />
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-8 rounded-lg px-2.5 text-xs text-muted-foreground hover:text-foreground"
              disabled={saving}
              aria-label={`新增作季 ${activePlot.name}`}
              onClick={() => {
                setActionError(null);
                setAddingSeasonPlotId(isAddingSeason ? null : activePlot.id);
                setNewSeasonLabel('');
                setNewSeasonCrop('rice');
                setNewSeasonStartDate('');
                setNewSeasonEndDate('');
              }}
            >
              <Plus className="mr-0.5 size-3.5" />
              新增作季
            </Button>
          </div>

          {editingSeasonId && plotSeasons.some((s) => s.id === editingSeasonId) && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-background/80 p-3 text-xs">
              <Input
                aria-label="编辑作季名称"
                className="h-8 w-40 text-xs"
                value={seasonLabelDraft}
                onChange={(e) => setSeasonLabelDraft(e.target.value)}
              />
              <Select
                value={seasonCropDraft || '__unspecified__'}
                onValueChange={(value) => setSeasonCropDraft(value === '__unspecified__' ? '' : value)}
              >
                <SelectTrigger aria-label="编辑作季作物" size="sm" className="h-8 min-w-28 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__unspecified__">未指定</SelectItem>
                  <SelectItem value="rice">水稻</SelectItem>
                  <SelectItem value="wheat">小麦</SelectItem>
                  <SelectItem value="winter_wheat">冬小麦</SelectItem>
                  <SelectItem value="spring_wheat">春小麦</SelectItem>
                </SelectContent>
              </Select>
              <Input
                type="number"
                step="any"
                min="0"
                aria-label="编辑作季台账面积"
                placeholder="台账面积(亩)"
                className="h-8 w-32 text-xs tabular-nums"
                value={seasonLedgerDraft}
                onChange={(e) => setSeasonLedgerDraft(e.target.value)}
              />
              <Select
                value={seasonPolicyDraft}
                onValueChange={(val) => setSeasonPolicyDraft(val as 'ledger_first' | 'confirmed_geom_first')}
              >
                <SelectTrigger aria-label="面积折算策略" size="sm" className="h-8 min-w-36 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="ledger_first">台账面积优先</SelectItem>
                  <SelectItem value="confirmed_geom_first">实种测地面积优先</SelectItem>
                </SelectContent>
              </Select>
              <Input
                type="date"
                aria-label="编辑作季开始日期"
                title="作季开始日期（可选，用于气象同步）"
                className="h-8 w-36 text-xs"
                value={seasonStartDateDraft}
                onChange={(e) => setSeasonStartDateDraft(e.target.value)}
              />
              <Input
                type="date"
                aria-label="编辑作季结束日期"
                title="作季结束日期（可选，用于气象同步）"
                className="h-8 w-36 text-xs"
                value={seasonEndDateDraft}
                onChange={(e) => setSeasonEndDateDraft(e.target.value)}
              />
              <Button
                size="sm"
                className="ink-primary-btn h-8 px-3 text-xs"
                disabled={saving}
                onClick={() => void handleSaveSeason(editingSeasonId)}
              >
                保存
              </Button>
              <Button
                size="sm"
                variant="ghost"
                className="h-8 px-2.5 text-xs"
                disabled={saving}
                onClick={() => setEditingSeasonId(null)}
              >
                取消
              </Button>
            </div>
          )}

          {isAddingSeason && (
            <form
              onSubmit={(e) => void handleCreateSeasonForPlot(e, activePlot.id)}
              className="flex flex-wrap items-end gap-2.5 rounded-lg border border-border bg-background/80 p-3 text-xs"
            >
              <label className="grid gap-1">
                <span className="text-muted-foreground">作季名称</span>
                <Input
                  aria-label="独立新建作季名称"
                  className="h-8 w-44 text-xs"
                  placeholder="例如：2026 早稻季"
                  value={newSeasonLabel}
                  onChange={(e) => setNewSeasonLabel(e.target.value)}
                />
              </label>
              <div className="grid gap-1">
                <span className="text-muted-foreground">作物</span>
                <Select value={newSeasonCrop} onValueChange={setNewSeasonCrop}>
                  <SelectTrigger aria-label="独立新建作季作物" size="sm" className="h-8 min-w-28 text-xs">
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
              <label className="grid gap-1">
                <span className="text-muted-foreground">开始日期（选填）</span>
                <Input
                  type="date"
                  aria-label="独立新建作季开始日期"
                  className="h-8 w-36 text-xs"
                  value={newSeasonStartDate}
                  onChange={(e) => setNewSeasonStartDate(e.target.value)}
                />
              </label>
              <label className="grid gap-1">
                <span className="text-muted-foreground">结束日期（选填）</span>
                <Input
                  type="date"
                  aria-label="独立新建作季结束日期"
                  className="h-8 w-36 text-xs"
                  value={newSeasonEndDate}
                  onChange={(e) => setNewSeasonEndDate(e.target.value)}
                />
              </label>
              <Button type="submit" size="sm" className="ink-primary-btn h-8 px-3 text-xs" disabled={saving}>
                保存作季
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-8 px-2.5 text-xs"
                onClick={() => setAddingSeasonPlotId(null)}
              >
                取消
              </Button>
            </form>
          )}

          {/* Multi-season overview compares each season side-by-side instead of silently overwriting */}
          {isMultiSeasonOverview ? (
            <MultiSeasonComparisonList
              seasons={plotSeasons}
              records={detailRecords}
              events={events}
              onSelectSeason={(sid) => {
                setSeason(sid);
                setCategoryFilter('all');
              }}
            />
          ) : (
            <>
              <SeasonKpiOverview summary={detailSummary} scopeLabel={activeSeasonTitle} />

              {/* Agronomic Dossier Sheet */}
              {dossierItems.length > 0 && (
                <section aria-label="种植概况" className="space-y-2 border-t border-border/75 pt-3.5">
                  <h3 className="font-serif text-sm font-bold text-foreground">种植与农艺档案</h3>
                  <dl className="grid gap-x-6 gap-y-2.5 border-y border-border/65 bg-background/45 px-3.5 py-3 sm:grid-cols-2">
                    {dossierItems.map((item) => (
                      <div key={item.label} className="min-w-0">
                        <dt className="text-xs text-muted-foreground">{item.label}</dt>
                        <dd className="mt-0.5 text-sm font-medium leading-snug text-foreground">{item.value}</dd>
                      </div>
                    ))}
                  </dl>
                </section>
              )}
            </>
          )}

          {/* Field / Trial Notes Collapsible Disclosure */}
          {detailSnapshot.notes.length > 0 && (
            <div className="border-y border-border/75 bg-background/40 text-xs">
              <button
                type="button"
                onClick={() => setNotesExpanded((prev) => !prev)}
                className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left transition-colors hover:bg-muted/40"
              >
                <span className="flex items-center gap-2 font-medium text-foreground">
                  <FileText className="size-3.5 text-muted-foreground" />
                  田间备注与试验设计（{detailSnapshot.notes.length} 条）
                </span>
                <ChevronDown
                  className={`size-4 text-muted-foreground transition-transform duration-150 ${notesExpanded ? 'rotate-180' : ''}`}
                />
              </button>
              {notesExpanded && (
                <ul className="space-y-2 border-t border-border/60 px-3.5 py-3 text-sm leading-relaxed text-foreground/90">
                  {detailSnapshot.notes.map((note, idx) => (
                    <li key={idx} className="flex items-start gap-2.5">
                      <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-seal/80" />
                      <span>{note}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {/* Specific-season Area Reconciliation & Climate/Soil Panel */}
          {activeSeasonObj && (
            <SeasonReconciliationPanel
              seasonObj={activeSeasonObj}
              plotParcelCount={geomCount}
              envData={seasonEnvQuery.data}
              saving={saving}
              syncingEnv={syncingEnv}
              unlocking={unlockingSeasonId === activeSeasonObj.id}
              unlockReason={unlockReasonDraft}
              onChangeUnlockReason={setUnlockReasonDraft}
              onToggleUnlock={() => {
                setUnlockingSeasonId(unlockingSeasonId === activeSeasonObj.id ? null : activeSeasonObj.id);
                setUnlockReasonDraft('');
              }}
              onLockSeason={() => void handleLockSeason(activeSeasonObj.id, activeSeasonObj.label)}
              onConfirmUnlock={() => void handleUnlockSeason(activeSeasonObj.id)}
              onSyncEnv={() => void handleSyncSeasonEnvironment(activeSeasonObj.id)}
            />
          )}
        </div>

        {/* Zone 3: Farm Operations Ledger */}
        <div className="space-y-3 border-t border-border/80 pt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-baseline gap-2">
              <h3 className="font-serif text-base font-bold tracking-tight text-foreground">
                农事操作记录
              </h3>
              <span className="text-xs tabular-nums text-muted-foreground">{detailEventEntries.length} 条</span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                className="ink-primary-btn h-8 gap-1.5 px-3 text-xs"
                onClick={() => void goToChatAgri()}
              >
                <MessageSquarePlus className="size-3.5" />
                去聊天记农事
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-8 gap-1 px-2.5 text-xs shadow-none"
                onClick={openAddForm}
                disabled={saving || isSeasonLocked}
                title={isSeasonLocked ? '当前作季已结季封存，请先审计解封后再新增农事' : undefined}
              >
                <Plus className="size-3.5" />
                手动新增农事
              </Button>
            </div>
          </div>

          {addEventFormElement}

          {/* Clean connected category filter control */}
          {categoryCounts.size > 1 && (
            <div
              className="flex flex-wrap items-center gap-1 rounded-lg bg-muted/55 p-1 text-xs"
              role="group"
              aria-label="按操作类别筛选"
            >
              <button
                type="button"
                onClick={() => setCategoryFilter('all')}
                className={`rounded-md px-2.5 py-1 text-xs transition-colors ${
                  categoryFilter === 'all'
                    ? 'bg-card font-medium text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                全部 ({detailEventEntries.length})
              </button>
              {[...categoryCounts.entries()].map(([cat, count]) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setCategoryFilter(cat)}
                  className={`rounded-md px-2.5 py-1 text-xs transition-colors ${
                    categoryFilter === cat
                      ? 'bg-card font-medium text-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  {EVENT_NAMES[cat] ?? cat} ({count})
                </button>
              ))}
            </div>
          )}

          {records.loading && !records.data && <Loading />}

          {filteredEvents.length > 0 ? (
            <AgriEventsLedger
              entries={filteredEvents}
              showPlotName={false}
              showSeasonSublabel={showSeasonSublabel}
              groupByDomain={categoryFilter === 'all'}
              seasonLocked={isSeasonLocked}
              saving={saving}
              editingEventId={editingEventId}
              editDate={editDate}
              editContent={editContent}
              editQtyValue={editQtyValue}
              editQtyUnit={editQtyUnit}
              editQtyBasis={editQtyBasis}
              trade={editTrade}
              onTradeChange={setEditTrade}
              editNotes={editNotes}
              onChangeEditDate={setEditDate}
              onChangeEditContent={setEditContent}
              onChangeEditQtyValue={setEditQtyValue}
              onChangeEditQtyUnit={setEditQtyUnit}
              onChangeEditQtyBasis={setEditQtyBasis}
              onChangeEditNotes={setEditNotes}
              onStartEdit={startEditEvent}
              onSaveEdit={(rid, eid, sid, cat) => void handleSaveEvent(rid, eid, sid, cat)}
              onCancelEdit={() => setEditingEventId(null)}
              onDeleteEvent={(rid, eid, sid) => void handleDeleteEvent(rid, eid, sid)}
            />
          ) : (
            !records.loading && (
              <EmptyState>
                {detailEventEntries.length > 0
                  ? '该筛选类别下暂无农事记录。'
                  : '暂无记录，可在对话中口述，或点击上方「手动新增农事」。'}
              </EmptyState>
            )
          )}
        </div>

        {/* Zone 4: Subtle Raw Archive & JSON Export Footer */}
        {detailRecords.length > 0 && (
          <details className="border-t border-border/75 pt-3 text-xs">
            <summary className="cursor-pointer select-none font-medium text-muted-foreground hover:text-foreground">
              原始档案与 JSON 导出（{detailRecords.length} 份）
            </summary>
            <div className="mt-3 divide-y divide-border/60 border-y border-border/70 bg-card">
              {detailRecords.map((record) => (
                <article key={record.id} className="space-y-2.5 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-sm font-medium text-foreground">
                        {display(record.context?.season_label ?? '农事档案')}
                      </div>
                      <div className="text-xs tabular-nums text-muted-foreground">
                        记录于 {formatShortTimestamp(record.created_at)}
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-7.5 px-2.5 text-xs shadow-none"
                        onClick={() => setDetail(detail === record.id ? null : record.id)}
                      >
                        {detail === record.id ? '收起 JSON' : '查看详情'}
                      </Button>
                      <Button asChild size="sm" variant="outline" className="h-7.5 gap-1 px-2.5 text-xs shadow-none">
                        <a href={`/api/agri/records/${encodeURIComponent(record.id)}/export`} download>
                          <Download className="size-3.5" />
                          导出 JSON
                        </a>
                      </Button>
                    </div>
                  </div>
                  {detail === record.id && (
                    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-3 font-mono text-xs leading-relaxed">
                      {recordDetail.data ? JSON.stringify(recordDetail.data, null, 2) : '加载中…'}
                    </pre>
                  )}
                </article>
              ))}
            </div>
          </details>
        )}
        {deleteDialogs}
      </section>
    );
  }

  // ==================== LEVEL 1: PLOTS OVERVIEW ====================
  const totalAreaMu = existingPlots.reduce((sum, p) => sum + (p.area_mu ?? 0), 0);
  const totalEventsCount = events.size;
  const normalizedQuery = plotSearch.trim().toLowerCase();
  const visiblePlots = normalizedQuery
    ? existingPlots.filter((p) => {
        const snap = snapshotByPlot.get(p.id);
        const plotSeasons = existingSeasons.filter((s) => s.plot_id === p.id);
        return (
          p.name.toLowerCase().includes(normalizedQuery) ||
          (snap?.location?.toLowerCase().includes(normalizedQuery) ?? false) ||
          (snap?.variety?.toLowerCase().includes(normalizedQuery) ?? false) ||
          plotSeasons.some(
            (s) =>
              s.label.toLowerCase().includes(normalizedQuery) ||
              (s.variety_name?.toLowerCase().includes(normalizedQuery) ?? false),
          )
        );
      })
    : existingPlots;

  return (
    <section className="space-y-4 p-4 sm:p-5" aria-label="农事数据工作区">
      {/* Editorial Masthead */}
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="font-serif text-lg font-bold tracking-tight text-foreground">农事台账</h2>
          {existingPlots.length > 0 && (
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs tabular-nums text-muted-foreground">
              <span className="whitespace-nowrap">{existingPlots.length} 块农田</span>
              {totalAreaMu > 0 && <span className="whitespace-nowrap">· 共 {formatAreaMu(totalAreaMu)} 亩</span>}
              {existingSeasons.length > 0 && <span className="whitespace-nowrap">· {existingSeasons.length} 个作季</span>}
              <span className="whitespace-nowrap">· {totalEventsCount} 条农事</span>
            </div>
          )}
        </div>
        <Button
          size="icon"
          variant="ghost"
          className="h-8 w-8 text-muted-foreground hover:text-foreground"
          aria-label="刷新农事数据"
          onClick={refreshAll}
        >
          <RefreshCw className="size-4" />
        </Button>
      </div>

      {/* Clear Action Hierarchy: Primary AI Entry + Secondary Manual Actions */}
      <div className="flex flex-wrap items-center gap-2 border-b border-border/80 pb-3.5">
        <Button size="sm" className="ink-primary-btn h-8 gap-1.5 px-3.5 text-xs" onClick={() => void goToChatAgri()}>
          <Sprout className="size-3.5" />
          去聊天记农事
        </Button>
        <Button
          size="sm"
          variant="outline"
          className="h-8 gap-1 px-2.5 text-xs shadow-none"
          disabled={saving}
          onClick={() => {
            setActionError(null);
            setAdding(false);
            setCreatingPlot((prev) => !prev);
          }}
        >
          <Plus className="size-3.5" />
          新建地块
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="h-8 gap-1 px-2.5 text-xs text-muted-foreground hover:text-foreground"
          onClick={openAddForm}
          disabled={saving}
        >
          <Plus className="size-3.5" />
          手动新增农事
        </Button>
      </div>

      <ErrorNotice message={actionError ?? records.error ?? context.error ?? recordDetail.error} onRetry={refreshAll} />

      {creatingPlot && (
        <form
          onSubmit={(e) => void handleCreatePlot(e)}
          className="ink-card flex flex-wrap items-end gap-2.5 p-3.5 text-xs"
          data-tone="agri"
        >
          <label className="grid min-w-0 flex-1 gap-1">
            <span className="text-muted-foreground">地块名称</span>
            <Input
              aria-label="独立新建地块名称"
              className="h-8 text-xs"
              placeholder="例如：试验田东区"
              value={newPlotName}
              onChange={(e) => setNewPlotName(e.target.value)}
            />
          </label>
          <label className="grid w-32 gap-1">
            <span className="text-muted-foreground">面积（亩，选填）</span>
            <Input
              type="number"
              step="any"
              min="0"
              aria-label="独立新建地块面积"
              className="h-8 text-xs tabular-nums"
              placeholder="如 10.5"
              value={newPlotArea}
              onChange={(e) => setNewPlotArea(e.target.value)}
            />
          </label>
          <Button type="submit" size="sm" className="ink-primary-btn h-8 px-3.5 text-xs" disabled={saving}>
            保存地块
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-8 px-2.5 text-xs"
            onClick={() => setCreatingPlot(false)}
          >
            取消
          </Button>
        </form>
      )}

      {addEventFormElement}

      {existingPlots.length >= 4 && (
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="search"
            aria-label="搜索地块"
            placeholder="按地块名称、位置或品种筛选…"
            className="h-8.5 pl-8 text-xs"
            value={plotSearch}
            onChange={(e) => setPlotSearch(e.target.value)}
          />
        </div>
      )}

      {(context.loading && !context.data) || (records.loading && !records.data) ? <Loading /> : null}

      {/* Concrete, Scannable Farm Dossier Cards */}
      {visiblePlots.length > 0 && (
        <div className="space-y-3">
          {visiblePlots.map((item) => {
            const plotGeoms = item.geometries ?? [];
            const geomCount = item.parcel_count ?? item.geometry_count ?? (plotGeoms.length || (item.has_geometry ? 1 : 0));
            const totalMu = item.total_computed_area_mu ?? item.computed_area_mu;
            const formattedGeomMu = formatAreaMu(totalMu);
            const plotSeasons = existingSeasons.filter((s) => s.plot_id === item.id);
            const eventCount = eventCountByPlot.get(item.id) ?? 0;
            const snap = snapshotByPlot.get(item.id);

            return (
              <article
                key={item.id}
                data-plot-card={item.id}
                className="group relative rounded-xl border border-border/85 bg-background/55 transition-[border-color,background-color,box-shadow] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] hover:border-foreground/30 hover:bg-background hover:shadow-[0_2px_12px_-6px_rgba(25,24,21,0.14)]"
              >
                <div className="flex items-start">
                  <button
                    type="button"
                    aria-label={`进入地块 ${item.name}`}
                    onClick={() => enterPlot(item.id)}
                    className="min-w-0 flex-1 space-y-2.5 p-4 pr-2 text-left"
                  >
                    {/* Plot Header */}
                    <div className="flex items-baseline justify-between gap-2">
                      <div className="flex min-w-0 flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
                        <span className="font-serif text-base font-bold text-foreground transition-colors group-hover:text-agri">
                          {item.name}
                        </span>
                        <span className="text-xs font-medium tabular-nums text-muted-foreground">
                          {item.area_mu !== null ? `${formatAreaMu(item.area_mu)} 亩` : '面积未记录'}
                        </span>
                      </div>
                      <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-foreground" />
                    </div>

                    {/* Location & single-season planting summary */}
                    {(snap?.location || (plotSeasons.length <= 1 && snap?.plantingSummary)) && (
                      <div className="space-y-1 text-xs text-muted-foreground">
                        {snap?.location && (
                          <p
                            className="flex items-start gap-1.5 leading-relaxed"
                            title={snap.location}
                          >
                            <MapPin className="mt-0.5 size-3.5 shrink-0 text-muted-foreground/80" />
                            <span className="line-clamp-2">{snap.location}</span>
                          </p>
                        )}
                        {plotSeasons.length <= 1 && snap?.plantingSummary && (
                          <p className="tabular-nums text-foreground/80">{snap.plantingSummary}</p>
                        )}
                      </div>
                    )}

                    {/* Concrete Season Breakdown */}
                    {plotSeasons.length === 0 ? (
                      <div className="border-t border-border/55 pt-2 text-xs text-muted-foreground">暂无作季</div>
                    ) : plotSeasons.length === 1 ? (
                      (() => {
                        const s = plotSeasons[0];
                        const sSnap = snapshotBySeasonId.get(s.id);
                        const sSum = seasonSummaryBySeasonId.get(s.id);
                        const variety = sSnap?.variety ?? s.variety_name;
                        return (
                          <div className="space-y-1 border-t border-border/55 pt-2 text-xs">
                            <div className="flex flex-wrap items-baseline justify-between gap-2">
                              <span className="font-medium text-foreground/90">
                                {s.label}（{cropDisplayLabel(s.crop_type, s.wheat_type)}）
                              </span>
                              {sSum?.yieldPrimary && (
                                <span className="font-semibold tabular-nums text-agri">
                                  亩产 {sSum.yieldPrimary}
                                </span>
                              )}
                            </div>
                            {variety && (
                              <div className="truncate text-xs text-muted-foreground" title={variety}>
                                品种：{variety}
                              </div>
                            )}
                          </div>
                        );
                      })()
                    ) : (
                      <div className="divide-y divide-border/50 border-t border-border/60 pt-1">
                        {plotSeasons.slice(0, 3).map((s) => {
                          const sSnap = snapshotBySeasonId.get(s.id);
                          const sSum = seasonSummaryBySeasonId.get(s.id);
                          const variety = sSnap?.variety ?? s.variety_name;
                          const sTitle = formatSeasonTabLabel(s.label, s.crop_type, s.wheat_type);
                          const sCount = sSum?.totalEvents ?? s.event_count ?? 0;
                          return (
                            <div
                              key={s.id}
                              className="flex items-baseline justify-between gap-3 py-1.5 text-xs"
                            >
                              <div className="min-w-0 flex-1">
                                <div className="flex flex-wrap items-baseline gap-x-2">
                                  <span className="font-medium text-foreground/90">{sTitle}</span>
                                  {variety && (
                                    <span className="truncate text-muted-foreground" title={variety}>
                                      {variety}
                                    </span>
                                  )}
                                </div>
                              </div>
                              <div className="flex shrink-0 items-baseline gap-2.5 tabular-nums">
                                {sSum?.yieldPrimary && (
                                  <span className="font-medium text-agri">{sSum.yieldPrimary}</span>
                                )}
                                <span className="text-muted-foreground">{sCount} 条</span>
                              </div>
                            </div>
                          );
                        })}
                        {plotSeasons.length > 3 && (
                          <div className="pt-1.5 text-xs text-muted-foreground">
                            另有 {plotSeasons.length - 3} 个历史作季…
                          </div>
                        )}
                      </div>
                    )}
                  </button>

                  <button
                    type="button"
                    aria-label={`删除地块 ${item.name}`}
                    disabled={saving}
                    onClick={() => openDeletePlotDialog(item)}
                    className="mt-3 mr-3 shrink-0 rounded-md p-1.5 text-muted-foreground/75 transition-colors hover:bg-destructive/10 hover:text-destructive disabled:opacity-40"
                    title={`删除地块 ${item.name}`}
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </div>

                {/* Single integrated bottom bar: Spatial status + Event count + Inline Map Locate */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 px-4 py-2 text-xs">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 tabular-nums text-muted-foreground">
                    {geomCount > 0 ? (
                      <span
                        className="inline-flex items-center gap-1.5 font-medium text-agri"
                        title={totalMu != null ? `已关联田块测地总面积 ${totalMu} 亩` : undefined}
                      >
                        <span className="size-1.5 rounded-full bg-agri" aria-hidden="true" />
                        已关联 {geomCount} 块田{formattedGeomMu ? ` · 测地 ${formattedGeomMu} 亩` : ''}
                      </span>
                    ) : (
                      <span>未画边界</span>
                    )}
                    <span className="font-medium text-foreground/85">{eventCount} 条农事</span>
                  </div>

                  {geomCount > 0 && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7 gap-1 px-2 text-xs text-agri hover:bg-agri/10 hover:text-agri"
                      aria-label={`在地图定位 ${item.name}`}
                      onClick={() => void handleLocatePlot(item.id)}
                    >
                      <Locate className="size-3.5" />
                      在地图定位
                    </Button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      {existingPlots.length > 0 && visiblePlots.length === 0 && (
        <EmptyState>未找到匹配「{plotSearch}」的地块。</EmptyState>
      )}

      {existingPlots.length === 0 && orphanEventEntries.length === 0 && !context.loading && !records.loading && (
        <EmptyState>暂无地块与记录。可在左侧对话中描述农事，或点击「新建地块」添加。</EmptyState>
      )}

      {pendingGroups.length > 0 && (
        <div className="space-y-3 border-t border-border/80 pt-4">
          <h3 className="font-serif text-sm font-bold text-foreground">
            未关联地块的农事记录（共 {orphanEventEntries.length} 条，{pendingGroups.length} 组）
          </h3>
          {pendingGroups.map((group) => {
            const expanded = expandedPendingGroups[group.recordId] ?? pendingGroups.length === 1;
            const assigning = assigningGroupKey === group.recordId;
            const selectedIds = selectedPendingEventIds[group.recordId] ?? [];
            const selectedSet = new Set(selectedIds);
            const hasPartial = selectedIds.length > 0 && selectedIds.length < group.entries.length;
            const exactPlotExists = Boolean(
              group.suggestedPlotName && existingPlots.some((p) => p.name === group.suggestedPlotName),
            );
            const dated = group.entries
              .map(([, entry]) => (typeof entry.value.date === 'string' ? entry.value.date : null))
              .filter((d): d is string => Boolean(d))
              .sort();
            const dateRange =
              dated.length > 0
                ? dated[0] === dated[dated.length - 1]
                  ? dated[0]
                  : `${dated[0]} ~ ${dated[dated.length - 1]}`
                : null;
            const groupTitle = group.suggestedPlotName ?? '未指定地块';

            return (
              <div
                key={group.recordId}
                data-pending-group={group.recordId}
                className="space-y-3 rounded-xl border border-ochre/35 bg-ochre/[0.045] p-3.5 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
                    <span className="text-sm font-semibold text-foreground">{groupTitle}</span>
                    <span className="font-medium tabular-nums text-ochre">{group.entries.length} 条农事</span>
                    {group.seasonLabel && <span className="text-muted-foreground">{group.seasonLabel}</span>}
                    {group.cropType && (
                      <span className="text-muted-foreground">
                        {cropDisplayLabel(group.cropType, group.wheatType)}
                      </span>
                    )}
                    {dateRange && <span className="tabular-nums text-muted-foreground">{dateRange}</span>}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {group.suggestedPlotName && !exactPlotExists && (
                      <Button
                        type="button"
                        size="sm"
                        className="ink-primary-btn h-7.5 px-2.5 text-xs"
                        disabled={saving}
                        onClick={() =>
                          void handleAssignPendingGroup(group, { createPlotName: group.suggestedPlotName ?? undefined })
                        }
                      >
                        {hasPartial
                          ? `新建「${group.suggestedPlotName}」并归入 (${selectedIds.length}条)`
                          : `新建「${group.suggestedPlotName}」并归入`}
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7.5 px-2.5 text-xs shadow-none"
                      disabled={saving || existingPlots.length === 0}
                      onClick={() => {
                        if (assigning) {
                          setAssigningGroupKey(null);
                          return;
                        }
                        const matched = group.suggestedPlotName
                          ? existingPlots.find((p) => p.name === group.suggestedPlotName)
                          : undefined;
                        const defaultPid = matched?.id ?? existingPlots[0]?.id ?? '';
                        setAssignTargetPlotId(defaultPid);
                        const defaultSeasons = existingSeasons.filter((s) => s.plot_id === defaultPid);
                        setAssignTargetSeasonId(defaultSeasons.length === 1 ? defaultSeasons[0].id : '__new__');
                        setAssignSeasonLabel(group.seasonLabel ?? '');
                        setAssigningGroupKey(group.recordId);
                      }}
                    >
                      {hasPartial ? `归入已有地块 (${selectedIds.length}条)` : '归入已有地块'}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7.5 px-2 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
                      disabled={saving}
                      onClick={() =>
                        setDeletePendingTarget({
                          recordId: group.recordId,
                          title: groupTitle,
                          count: hasPartial ? selectedIds.length : group.entries.length,
                          eventIds: hasPartial ? selectedIds : undefined,
                        })
                      }
                    >
                      {hasPartial ? `删除所选 (${selectedIds.length}条)` : '删除整组'}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7.5 px-2 text-xs text-muted-foreground hover:text-foreground"
                      onClick={() =>
                        setExpandedPendingGroups((prev) => ({
                          ...prev,
                          [group.recordId]: !expanded,
                        }))
                      }
                    >
                      {expanded ? (
                        <ChevronDown className="mr-1 size-3.5" />
                      ) : (
                        <ChevronRight className="mr-1 size-3.5" />
                      )}
                      {expanded ? '收起' : '查看明细'}
                    </Button>
                  </div>
                </div>

                {assigning && (
                  <div className="flex flex-wrap items-end gap-2.5 rounded-lg border border-border bg-card p-3">
                    <label className="space-y-1">
                      <span className="block text-xs text-muted-foreground">选择已有地块</span>
                      <select
                        aria-label="选择归入的地块"
                        value={assignTargetPlotId}
                        onChange={(e) => {
                          const nextPid = e.target.value;
                          setAssignTargetPlotId(nextPid);
                          const seasons = existingSeasons.filter((s) => s.plot_id === nextPid);
                          setAssignTargetSeasonId(seasons.length === 1 ? seasons[0].id : '__new__');
                        }}
                        className="ink-select h-8 px-2.5 text-xs"
                      >
                        {existingPlots.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.name}
                            {p.area_mu !== null ? ` (${formatAreaMu(p.area_mu)} 亩)` : ''}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="space-y-1">
                      <span className="block text-xs text-muted-foreground">选择或新建作季</span>
                      <select
                        aria-label="选择归入的作季"
                        value={assignTargetSeasonId}
                        onChange={(e) => setAssignTargetSeasonId(e.target.value)}
                        className="ink-select h-8 px-2.5 text-xs"
                      >
                        {existingSeasons
                          .filter((s) => s.plot_id === assignTargetPlotId)
                          .map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.label}
                            </option>
                          ))}
                        <option value="__new__">+ 自动归入「未分作季」或输入名称</option>
                      </select>
                    </label>
                    {assignTargetSeasonId === '__new__' && (
                      <label className="space-y-1">
                        <span className="block text-xs text-muted-foreground">作季名称（留空设为“未分作季”）</span>
                        <Input
                          className="h-8 w-40 text-xs"
                          placeholder="未分作季"
                          value={assignSeasonLabel}
                          onChange={(e) => setAssignSeasonLabel(e.target.value)}
                        />
                      </label>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      className="ink-primary-btn h-8 px-3.5 text-xs"
                      disabled={saving || !assignTargetPlotId}
                      onClick={() =>
                        void handleAssignPendingGroup(group, {
                          plotId: assignTargetPlotId,
                          seasonId: assignTargetSeasonId,
                          seasonLabel: assignSeasonLabel.trim() || '未分作季',
                        })
                      }
                    >
                      确认归入
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-8 px-2.5 text-xs"
                      onClick={() => setAssigningGroupKey(null)}
                    >
                      取消
                    </Button>
                  </div>
                )}

                {expanded && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-xs text-muted-foreground">
                      <label className="inline-flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={selectedIds.length === group.entries.length && group.entries.length > 0}
                          onChange={(e) =>
                            setSelectedPendingEventIds((prev) => ({
                              ...prev,
                              [group.recordId]: e.target.checked ? group.entries.map(([id]) => id) : [],
                            }))
                          }
                        />
                        全选本组（{selectedIds.length}/{group.entries.length}）
                      </label>
                      {hasPartial && <span>当前操作将仅处理已勾选的 {selectedIds.length} 条记录</span>}
                    </div>
                    <AgriEventsLedger
                      entries={group.entries}
                      showPlotName={true}
                      showSeasonSublabel={false}
                      saving={saving}
                      editingEventId={editingEventId}
                      editDate={editDate}
                      editContent={editContent}
                      editQtyValue={editQtyValue}
                      editQtyUnit={editQtyUnit}
                      editQtyBasis={editQtyBasis}
                      trade={editTrade}
                      onTradeChange={setEditTrade}
                      editNotes={editNotes}
                      onChangeEditDate={setEditDate}
                      onChangeEditContent={setEditContent}
                      onChangeEditQtyValue={setEditQtyValue}
                      onChangeEditQtyUnit={setEditQtyUnit}
                      onChangeEditQtyBasis={setEditQtyBasis}
                      onChangeEditNotes={setEditNotes}
                      onStartEdit={startEditEvent}
                      onSaveEdit={(rid, eid, sid, cat) => void handleSaveEvent(rid, eid, sid, cat)}
                      onCancelEdit={() => setEditingEventId(null)}
                      onDeleteEvent={(rid, eid, sid) => void handleDeleteEvent(rid, eid, sid)}
                      selectedEventIds={selectedSet}
                      onToggleSelectEvent={(eid) =>
                        setSelectedPendingEventIds((prev) => {
                          const cur = new Set(prev[group.recordId] ?? []);
                          if (cur.has(eid)) cur.delete(eid);
                          else cur.add(eid);
                          return { ...prev, [group.recordId]: [...cur] };
                        })
                      }
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      {deleteDialogs}
    </section>
  );
}
