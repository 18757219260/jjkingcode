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
  Unlock,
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
  buildQuantityPayload,
  cropDisplayLabel,
  cropOptionValue,
  eventContentText,
  eventQuantityObject,
  eventSortKey,
  numericText,
  asRecordObject,
  eventStates,
  eventQuotes,
  extractAgronomicSnapshot,
  formatShortTimestamp,
  parseCropOption,
  parseOptionalAreaMu,
} from './agri/agriHelpers';
import { AgriBoundaryDrawer } from './agri/AgriBoundaryDrawer';
import { AgriEventForm, type ParcelScopeOption } from './agri/AgriEventForm';
import { tradeFields, tradePatch } from './agri/AgriTradeFields';
import { AgriEventsLedger } from './agri/AgriEventsLedger';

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
    if (!window.confirm('确定归档移除该田块？图形将作为草稿保留在地图上，历史版本与已提交农事记录不受影响。')) return;
    setSaving(true);
    setActionError(null);
    try {
      await apiRequest(`/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(parcelUid)}`, {
        method: 'DELETE',
        body: JSON.stringify({
          season_id: season !== 'all' ? season : undefined,
          acknowledge_warnings: true,
        }),
      });
      const sid = chat.activeSessionId;
      if (sid && useMapStore.getState().ensure(sid)) {
        useMapStore.getState().detachAgriLayers(sid, plotId, parcelUid);
      }
      bumpAgriDataVersion();
      refreshAll();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '归档田块失败，请重试。');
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
            <AlertDialogTitle>归档地块「{deletePlotTarget?.name ?? ''}」</AlertDialogTitle>
            <AlertDialogDescription>
              该农场包含 {deletePlotTarget?.seasonCount ?? 0} 个作季、{deletePlotTarget?.eventCount ?? 0} 条农事记录与 {deletePlotTarget?.geomCount ?? 0} 块不可变田块边界。
              系统已永久禁用物理级联删库（cascade），确认后将执行安全软归档，完整保护所有历史空间与农事档案。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter className="flex-wrap gap-2">
            <AlertDialogCancel disabled={saving}>取消</AlertDialogCancel>
            <AlertDialogAction
              disabled={saving}
              onClick={(e) => {
                e.preventDefault();
                void handleDeletePlot('archive');
              }}
            >
              {saving ? '归档中…' : '确认软归档'}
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

    return (
      <section className="space-y-4 p-4" aria-label="农事数据工作区">
        {/* Top Bar */}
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
          <div className="flex items-center gap-1">
            {geomCount > 0 && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 gap-1 px-2.5 text-xs"
                onClick={() => void handleLocatePlot(activePlot.id)}
              >
                <Locate className="size-3.5 text-agri" />
                在地图查看
              </Button>
            )}
            <Button size="icon" variant="ghost" className="h-8 w-8" aria-label="刷新农事数据" onClick={refreshAll}>
              <RefreshCw className="size-3.5" />
            </Button>
          </div>
        </div>

        <ErrorNotice message={actionError ?? records.error ?? context.error ?? recordDetail.error} onRetry={refreshAll} />

        {/* Zone 1: Plot Identity & Spatial Boundaries (clean, focused ONLY on the plot itself) */}
        <div
          data-plot-card={activePlot.id}
          className="space-y-3 rounded-xl border border-border/80 bg-background/65 p-4 text-xs"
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
                className="h-8 w-24 text-xs"
                value={plotAreaDraft}
                onChange={(e) => setPlotAreaDraft(e.target.value)}
              />
              <Button size="sm" className="h-8 px-3 text-xs" disabled={saving} onClick={() => void handleSavePlot(activePlot.id)}>
                保存
              </Button>
              <Button size="sm" variant="ghost" className="h-8 px-2.5 text-xs" disabled={saving} onClick={() => setEditingPlotId(null)}>
                取消
              </Button>
            </div>
          ) : (
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-baseline gap-2">
                  <h2 className="font-serif text-base font-bold text-foreground">{activePlot.name}</h2>
                  <span className="text-xs font-medium tabular-nums text-muted-foreground">
                    {activePlot.area_mu !== null ? `${activePlot.area_mu} 亩` : '面积未记录'}
                  </span>
                </div>
                {detailSnapshot.location && (
                  <p className="flex items-center gap-1 text-xs text-muted-foreground">
                    <MapPin className="size-3 shrink-0" />
                    <span>{detailSnapshot.location}</span>
                  </p>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 shrink-0 px-2 text-xs text-muted-foreground hover:text-foreground"
                  aria-label={`编辑地块 ${activePlot.name}`}
                  onClick={() => {
                    setActionError(null);
                    setEditingPlotId(activePlot.id);
                    setPlotNameDraft(activePlot.name);
                    setPlotAreaDraft(activePlot.area_mu !== null ? String(activePlot.area_mu) : '');
                  }}
                >
                  <Pencil className="mr-1 size-3" />
                  编辑
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 shrink-0 px-2 text-xs text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                  aria-label={`删除地块 ${activePlot.name}`}
                  disabled={saving}
                  onClick={() => openDeletePlotDialog(activePlot)}
                >
                  <Trash2 className="mr-1 size-3" />
                  删除地块
                </Button>
              </div>
            </div>
          )}

          <AgriBoundaryDrawer
            plot={activePlot}
            parcels={activePlotParcels}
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

        {/* Zone 2: Season Selector + Agronomic Dossier + Trial Notes */}
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <button
              type="button"
              onClick={() => {
                setSeason('all');
                setCategoryFilter('all');
              }}
              className={`rounded-lg border px-2.5 py-1 text-xs transition-[color,background-color,border-color] duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40 ${
                season === 'all'
                  ? 'border-primary bg-primary font-medium text-primary-foreground'
                  : 'border-border/80 bg-background/75 text-foreground hover:bg-muted/70'
              }`}
            >
              全部作季
            </button>
            {plotSeasons.map((s) => (
              <div
                key={s.id}
                className={`inline-flex items-center rounded-lg border transition-[color,background-color,border-color] duration-150 ${
                  season === s.id
                    ? 'border-primary bg-primary/10 font-medium text-foreground'
                    : 'border-border/80 bg-background/75 text-foreground hover:bg-muted/70'
                }`}
              >
                <button
                  type="button"
                  onClick={() => {
                    setSeason(s.id);
                    setCategoryFilter('all');
                  }}
                  className="inline-flex items-center gap-1 rounded-l-lg px-2.5 py-1 text-xs focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40"
                >
                  <span>{s.label} · {cropDisplayLabel(s.crop_type, s.wheat_type)}</span>
                  <span className="rounded bg-muted px-1 py-0.5 font-mono text-[10px] text-muted-foreground">
                    v{s.version}
                  </span>
                  {s.status === 'locked' && (
                    <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1 py-0.5 text-[10px] font-medium text-amber-800 dark:text-amber-300">
                      <Lock className="size-2.5" />
                      已封存
                    </span>
                  )}
                </button>
                {s.status !== 'locked' && (
                  <>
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
                      className="rounded-md p-1 text-muted-foreground hover:bg-muted hover:text-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40"
                    >
                      <Pencil className="size-3" />
                    </button>
                    <button
                      type="button"
                      aria-label={`删除作季 ${s.label}`}
                      title="软归档作季"
                      disabled={saving}
                      onClick={() => void handleDeleteSeason(s.id, s.label)}
                      className="mr-0.5 rounded-md p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/40 disabled:opacity-50"
                    >
                      <Trash2 className="size-3" />
                    </button>
                  </>
                )}
              </div>
            ))}
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-7 rounded-lg px-2 text-xs text-muted-foreground hover:text-foreground"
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
              <Plus className="mr-0.5 size-3" />
              新增作季
            </Button>
          </div>

          {/* 4-Way Season Area Reconciliation Bar + Explicit Season Seal/Unlock */}
          {activeSeasonObj && (
            <div className="space-y-2 rounded-xl border border-border/80 bg-background/70 p-3 text-xs" aria-label="作季四口径面积对账条">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-foreground">
                    四口径面积对账（当前折算分母：
                    {activeSeasonObj.effective_area_mu != null ? `${activeSeasonObj.effective_area_mu} 亩` : '待补充'}
                    ）
                  </span>
                  <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                    策略：{activeSeasonObj.area_basis_policy === 'confirmed_geom_first' ? '实种测地优先' : '台账优先 (ledger_first)'}
                  </span>
                </div>
                <div className="flex items-center gap-1.5">
                  {activeSeasonObj.status === 'locked' ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 gap-1 px-2.5 text-xs text-amber-800 dark:text-amber-300"
                      disabled={saving}
                      onClick={() => {
                        setUnlockingSeasonId(unlockingSeasonId === activeSeasonObj.id ? null : activeSeasonObj.id);
                        setUnlockReasonDraft('');
                      }}
                    >
                      <Unlock className="size-3" />
                      审计解封
                    </Button>
                  ) : (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 gap-1 px-2.5 text-xs"
                      disabled={saving}
                      onClick={() => void handleLockSeason(activeSeasonObj.id, activeSeasonObj.label)}
                    >
                      <Lock className="size-3" />
                      结季封存
                    </Button>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <div className="rounded-lg border border-border/60 bg-card px-2.5 py-1.5">
                  <div className="text-[11px] text-muted-foreground">合同 / 上报台账面积</div>
                  <div className="mt-0.5 font-semibold tabular-nums text-foreground">
                    {activeSeasonObj.ledger_area_mu != null ? `${activeSeasonObj.ledger_area_mu} 亩` : '未录入'}
                  </div>
                </div>
                <div className="rounded-lg border border-emerald-600/25 bg-emerald-500/5 px-2.5 py-1.5">
                  <div className="text-[11px] text-emerald-800 dark:text-emerald-300">
                    本季实种测地 ({activeSeasonObj.confirmed_parcel_cnt ?? 0} 块)
                  </div>
                  <div className="mt-0.5 font-semibold tabular-nums text-emerald-900 dark:text-emerald-200">
                    {activeSeasonObj.confirmed_geom_area_mu ?? 0} 亩
                  </div>
                </div>
                <div className="rounded-lg border border-sky-600/25 bg-sky-500/5 px-2.5 py-1.5">
                  <div className="text-[11px] text-sky-800 dark:text-sky-300">
                    候选池未确认 ({activeSeasonObj.candidate_parcel_cnt ?? 0} 块)
                  </div>
                  <div className="mt-0.5 font-semibold tabular-nums text-sky-900 dark:text-sky-200">
                    {activeSeasonObj.candidate_pool_area_mu ?? 0} 亩
                    <span className="ml-1 text-[10px] font-normal opacity-80">不参与折算</span>
                  </div>
                </div>
                <div className="rounded-lg border border-border/60 bg-card px-2.5 py-1.5">
                  <div className="text-[11px] text-muted-foreground">
                    碎面隔离 / GCJ近似
                  </div>
                  <div className="mt-0.5 font-semibold tabular-nums text-foreground">
                    {activeSeasonObj.quarantined_parcel_cnt ?? 0} 块 / {activeSeasonObj.amap_approx_cnt ?? 0} 块
                  </div>
                </div>
              </div>

              {activeSeasonObj.area_gap_warning && (
                <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-900 dark:text-amber-200">
                  台账面积与已确认实种测地面积偏差 {activeSeasonObj.area_gap_pct}%（超过 5% 阈值），请核对实种田块勾选范围或修订本季台账面积。
                </div>
              )}

              {seasonEnvQuery.data && (
                <div
                  aria-label="作季气象与土壤参考状态"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/60 bg-card/80 px-2.5 py-2 text-[11px]"
                >
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <span className="text-muted-foreground">
                      气象：
                      {seasonEnvQuery.data.weather.sync.status === 'pending_window' ? (
                        <span className="font-medium text-amber-700 dark:text-amber-300">待补日期</span>
                      ) : seasonEnvQuery.data.weather.sync.status === 'pending_location' ? (
                        <span className="font-medium text-amber-700 dark:text-amber-300">待绑田块</span>
                      ) : seasonEnvQuery.data.weather.sync.status === 'failed' ? (
                        <span className="font-medium text-destructive" title={seasonEnvQuery.data.weather.sync.last_error ?? undefined}>
                          同步失败
                        </span>
                      ) : (
                        <span className="font-medium text-foreground tabular-nums">
                          已同步 {seasonEnvQuery.data.weather.summary.days_count} 天 · 积温 {seasonEnvQuery.data.weather.summary.gdd_c_days}°C·d · 降水 {seasonEnvQuery.data.weather.summary.total_precip_mm} mm
                        </span>
                      )}
                    </span>
                    <span className="text-muted-foreground">
                      土壤：
                      {seasonEnvQuery.data.soil.sync.status === 'pending_location' ? (
                        <span className="font-medium text-amber-700 dark:text-amber-300">待绑田块</span>
                      ) : seasonEnvQuery.data.soil.sync.status === 'failed' ? (
                        <span className="font-medium text-destructive" title={seasonEnvQuery.data.soil.sync.last_error ?? undefined}>
                          同步失败
                        </span>
                      ) : (
                        <span className="font-medium text-foreground tabular-nums">
                          {seasonEnvQuery.data.soil.sync.layer_count} 层剖面
                          {seasonEnvQuery.data.soil.layers[0]?.texture_cn ? ` · ${seasonEnvQuery.data.soil.layers[0].texture_cn}` : ''}
                          {seasonEnvQuery.data.soil.layers[0]?.ph != null ? ` · pH ${seasonEnvQuery.data.soil.layers[0].ph}` : ''}
                          {seasonEnvQuery.data.soil.layers[0]?.om_g_kg != null ? ` · 有机质 ${seasonEnvQuery.data.soil.layers[0].om_g_kg} g/kg` : ''}
                        </span>
                      )}
                    </span>
                  </div>
                  {activeSeasonObj.status !== 'locked' && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 gap-1 px-2 text-[11px]"
                      disabled={syncingEnv || saving}
                      onClick={() => void handleSyncSeasonEnvironment(activeSeasonObj.id)}
                    >
                      <RefreshCw className={`size-3 ${syncingEnv ? 'animate-spin' : ''}`} />
                      刷新环境数据
                    </Button>
                  )}
                </div>
              )}

              {unlockingSeasonId === activeSeasonObj.id && (
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2">
                  <Input
                    aria-label="解封审计理由"
                    className="h-7 min-w-48 flex-1 text-xs"
                    placeholder="必填：请输入解封修订原因（留存不可篡改审计日志）"
                    value={unlockReasonDraft}
                    onChange={(e) => setUnlockReasonDraft(e.target.value)}
                  />
                  <Button size="sm" className="h-7 px-2.5 text-xs" disabled={saving} onClick={() => void handleUnlockSeason(activeSeasonObj.id)}>
                    确认解封
                  </Button>
                  <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => setUnlockingSeasonId(null)}>
                    取消
                  </Button>
                </div>
              )}
            </div>
          )}

          {editingSeasonId && plotSeasons.some((s) => s.id === editingSeasonId) && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-muted/25 p-2.5 text-xs">
              <Input
                aria-label="编辑作季名称"
                className="h-7 w-36 text-xs"
                value={seasonLabelDraft}
                onChange={(e) => setSeasonLabelDraft(e.target.value)}
              />
              <Select
                value={seasonCropDraft || '__unspecified__'}
                onValueChange={(value) => setSeasonCropDraft(value === '__unspecified__' ? '' : value)}
              >
                <SelectTrigger aria-label="编辑作季作物" size="sm" className="h-7 min-w-24 text-xs">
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
                className="h-7 w-28 text-xs"
                value={seasonLedgerDraft}
                onChange={(e) => setSeasonLedgerDraft(e.target.value)}
              />
              <Select
                value={seasonPolicyDraft}
                onValueChange={(val) => setSeasonPolicyDraft(val as 'ledger_first' | 'confirmed_geom_first')}
              >
                <SelectTrigger aria-label="面积折算策略" size="sm" className="h-7 min-w-32 text-xs">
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
                className="h-7 w-32 text-xs"
                value={seasonStartDateDraft}
                onChange={(e) => setSeasonStartDateDraft(e.target.value)}
              />
              <Input
                type="date"
                aria-label="编辑作季结束日期"
                title="作季结束日期（可选，用于气象同步）"
                className="h-7 w-32 text-xs"
                value={seasonEndDateDraft}
                onChange={(e) => setSeasonEndDateDraft(e.target.value)}
              />
              <Button size="sm" className="h-7 px-2.5 text-xs" disabled={saving} onClick={() => void handleSaveSeason(editingSeasonId)}>
                保存
              </Button>
              <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" disabled={saving} onClick={() => setEditingSeasonId(null)}>
                取消
              </Button>
            </div>
          )}

          {isAddingSeason && (
            <form
              onSubmit={(e) => void handleCreateSeasonForPlot(e, activePlot.id)}
              className="flex flex-wrap items-end gap-2 rounded-lg border border-border bg-muted/25 p-2.5 text-xs"
            >
              <label className="grid gap-1">
                <span className="text-muted-foreground">作季名称</span>
                <Input
                  aria-label="独立新建作季名称"
                  className="h-7 w-40 text-xs"
                  placeholder="例如：2026 早稻季"
                  value={newSeasonLabel}
                  onChange={(e) => setNewSeasonLabel(e.target.value)}
                />
              </label>
              <div className="grid gap-1">
                <span className="text-muted-foreground">作物</span>
                <Select value={newSeasonCrop} onValueChange={setNewSeasonCrop}>
                  <SelectTrigger aria-label="独立新建作季作物" size="sm" className="h-7 min-w-28 text-xs">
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
                <span className="text-muted-foreground">开始日期（可选）</span>
                <Input
                  type="date"
                  aria-label="独立新建作季开始日期"
                  className="h-7 w-32 text-xs"
                  value={newSeasonStartDate}
                  onChange={(e) => setNewSeasonStartDate(e.target.value)}
                />
              </label>
              <label className="grid gap-1">
                <span className="text-muted-foreground">结束日期（可选）</span>
                <Input
                  type="date"
                  aria-label="独立新建作季结束日期"
                  className="h-7 w-32 text-xs"
                  value={newSeasonEndDate}
                  onChange={(e) => setNewSeasonEndDate(e.target.value)}
                />
              </label>
              <Button type="submit" size="sm" className="h-7 px-2.5 text-xs" disabled={saving}>保存作季</Button>
              <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => setAddingSeasonPlotId(null)}>取消</Button>
            </form>
          )}

          {/* Agronomic Dossier Card — surfaces REAL structured cultivation info from DB */}
          {dossierItems.length > 0 && (
            <div
              aria-label="种植概况"
              className="grid gap-x-4 gap-y-2 rounded-xl border border-border/75 bg-background/55 p-3 text-xs sm:grid-cols-2"
            >
              {dossierItems.map((item) => (
                <div key={item.label} className="min-w-0">
                  <span className="text-[11px] text-muted-foreground">{item.label}</span>
                  <div className="mt-0.5 font-medium text-foreground">{item.value}</div>
                </div>
              ))}
            </div>
          )}

          {/* Field / Trial Notes Collapsible Card */}
          {detailSnapshot.notes.length > 0 && (
            <div className="rounded-xl border border-border/75 bg-background/55 text-xs">
              <button
                type="button"
                onClick={() => setNotesExpanded((prev) => !prev)}
                className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition-colors hover:bg-muted/40"
              >
                <span className="flex items-center gap-1.5 font-medium text-foreground">
                  <FileText className="size-3.5 text-muted-foreground" />
                  田间备注与试验设计（{detailSnapshot.notes.length} 条）
                </span>
                <ChevronDown
                  className={`size-3.5 text-muted-foreground transition-transform ${notesExpanded ? 'rotate-180' : ''}`}
                />
              </button>
              {notesExpanded && (
                <ul className="space-y-1.5 border-t border-border/60 px-3 py-2.5 leading-relaxed text-foreground/90">
                  {detailSnapshot.notes.map((note, idx) => (
                    <li key={idx} className="flex items-start gap-2">
                      <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-seal" />
                      <span>{note}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>

        {/* Zone 3: Farm Operations Ledger — with its actions RIGHT HERE where they belong */}
        <div className="space-y-2.5 pt-1">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-baseline gap-2">
              <h3 className="font-serif text-base font-bold tracking-tight text-foreground">
                农事操作记录
              </h3>
              <span className="text-xs tabular-nums text-muted-foreground">
                {detailEventEntries.length} 条
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                className="ink-primary-btn h-7.5 gap-1.5 px-3 text-xs"
                onClick={() => void goToChatAgri()}
              >
                <MessageSquarePlus className="size-3.5" />
                去聊天记农事
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7.5 gap-1 px-2.5 text-xs shadow-none"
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

          {/* Category filter pills — only appear when multiple categories exist */}
          {categoryCounts.size > 1 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs" role="group" aria-label="按操作类别筛选">
              <button
                type="button"
                onClick={() => setCategoryFilter('all')}
                className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
                  categoryFilter === 'all'
                    ? 'bg-primary font-medium text-primary-foreground'
                    : 'bg-muted/70 text-muted-foreground hover:text-foreground'
                }`}
              >
                全部 ({detailEventEntries.length})
              </button>
              {[...categoryCounts.entries()].map(([cat, count]) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setCategoryFilter(cat)}
                  className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
                    categoryFilter === cat
                      ? 'bg-primary font-medium text-primary-foreground'
                      : 'bg-muted/70 text-muted-foreground hover:text-foreground'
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
              seasonLocked={isSeasonLocked}
              saving={saving}
              editingEventId={editingEventId}
              editDate={editDate}
              editContent={editContent}
              editQtyValue={editQtyValue}
              editQtyUnit={editQtyUnit}
              editQtyBasis={editQtyBasis}
              trade={editTrade} onTradeChange={setEditTrade}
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
          <details className="rounded-xl border border-border/70 bg-background/40 px-3 py-2 text-xs">
            <summary className="cursor-pointer select-none font-medium text-muted-foreground hover:text-foreground">
              原始档案与 JSON 导出（{detailRecords.length} 份）
            </summary>
            <div className="mt-2.5 space-y-2">
              {detailRecords.map((record) => (
                <article key={record.id} className="space-y-2 rounded-lg border border-border/70 bg-card p-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-medium text-foreground">
                        {display(record.context?.season_label ?? '农事档案')}
                      </div>
                      <div className="text-[11px] tabular-nums text-muted-foreground">
                        记录于 {formatShortTimestamp(record.created_at)}
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-7 px-2 text-xs"
                        onClick={() => setDetail(detail === record.id ? null : record.id)}
                      >
                        {detail === record.id ? '收起 JSON' : '查看详情'}
                      </Button>
                      <Button asChild size="sm" variant="outline" className="h-7 gap-1 px-2 text-xs">
                        <a href={`/api/agri/records/${encodeURIComponent(record.id)}/export`} download>
                          <Download className="size-3" />
                          导出 JSON
                        </a>
                      </Button>
                    </div>
                  </div>
                  {detail === record.id && (
                    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-2.5 font-mono text-[11px]">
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
        return (
          p.name.toLowerCase().includes(normalizedQuery) ||
          (snap?.location?.toLowerCase().includes(normalizedQuery) ?? false) ||
          (snap?.variety?.toLowerCase().includes(normalizedQuery) ?? false)
        );
      })
    : existingPlots;

  return (
    <section className="space-y-4 p-4" aria-label="农事数据工作区">
      {/* Header with calm summary metrics */}
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="font-serif text-lg font-bold tracking-tight text-foreground">农事台账</h2>
          {existingPlots.length > 0 && (
            <p className="mt-0.5 text-xs tabular-nums text-muted-foreground">
              {existingPlots.length} 块农田
              {totalAreaMu > 0 ? ` · 共 ${Number(totalAreaMu.toFixed(2))} 亩` : ''}
              {` · ${totalEventsCount} 条农事记录`}
            </p>
          )}
        </div>
        <Button size="icon" variant="ghost" className="h-8 w-8 text-muted-foreground hover:text-foreground" aria-label="刷新农事数据" onClick={refreshAll}>
          <RefreshCw className="size-4" />
        </Button>
      </div>

      {/* Clear Action Hierarchy: Primary AI Entry + Secondary Manual Actions */}
      <div className="flex flex-wrap items-center gap-2 border-b border-border/70 pb-3.5">
        <Button size="sm" className="ink-primary-btn h-8 gap-1.5 px-3 text-xs" onClick={() => void goToChatAgri()}>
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
          className="ink-card flex flex-wrap items-end gap-2 p-3 text-xs"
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
          <label className="grid w-28 gap-1">
            <span className="text-muted-foreground">面积（亩，选填）</span>
            <Input
              type="number"
              step="any"
              min="0"
              aria-label="独立新建地块面积"
              className="h-8 text-xs"
              placeholder="如 10.5"
              value={newPlotArea}
              onChange={(e) => setNewPlotArea(e.target.value)}
            />
          </label>
          <Button type="submit" size="sm" className="h-8 px-3 text-xs" disabled={saving}>
            保存地块
          </Button>
          <Button type="button" size="sm" variant="ghost" className="h-8 px-2 text-xs" onClick={() => setCreatingPlot(false)}>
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
            className="h-8 pl-8 text-xs"
            value={plotSearch}
            onChange={(e) => setPlotSearch(e.target.value)}
          />
        </div>
      )}

      {(context.loading && !context.data) || (records.loading && !records.data) ? <Loading /> : null}

      {/* Rich, Scannable Plot Cards */}
      {visiblePlots.length > 0 && (
        <div className="space-y-2.5">
          {visiblePlots.map((item) => {
            const plotGeoms = item.geometries ?? [];
            const geomCount = item.geometry_count ?? (plotGeoms.length || (item.has_geometry ? 1 : 0));
            const totalMu = item.total_computed_area_mu ?? item.computed_area_mu;
            const plotSeasons = existingSeasons.filter((s) => s.plot_id === item.id);
            const eventCount = eventCountByPlot.get(item.id) ?? 0;
            const snap = snapshotByPlot.get(item.id);
            const latestSeason = plotSeasons[plotSeasons.length - 1];
            const seasonSummary =
              plotSeasons.length === 0
                ? '暂无作季'
                : plotSeasons.length === 1
                  ? `${plotSeasons[0].label}（${cropDisplayLabel(plotSeasons[0].crop_type, plotSeasons[0].wheat_type)}）`
                  : `${plotSeasons.length} 个作季 · 最新：${latestSeason.label}`;

            return (
              <div
                key={item.id}
                data-plot-card={item.id}
                className="group relative rounded-xl border border-border/80 bg-background/60 transition-[border-color,background-color,box-shadow] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] hover:border-foreground/25 hover:bg-background hover:shadow-[0_2px_10px_-6px_rgba(25,24,21,0.14)]"
              >
                <div className="flex items-start">
                  <button
                    type="button"
                    aria-label={`进入地块 ${item.name}`}
                    onClick={() => enterPlot(item.id)}
                    className="flex-1 space-y-2.5 p-4 pr-2 text-left"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-baseline gap-2">
                          <span className="font-serif text-base font-bold text-foreground">
                            {item.name}
                          </span>
                          <span className="text-xs font-medium tabular-nums text-muted-foreground">
                            {item.area_mu !== null ? `${item.area_mu} 亩` : '面积未记录'}
                          </span>
                        </div>
                        {(snap?.location || snap?.plantingSummary) && (
                          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-xs text-muted-foreground">
                            {snap.location && (
                              <span className="inline-flex items-center gap-1">
                                <MapPin className="size-3 shrink-0" />
                                {snap.location}
                              </span>
                            )}
                            {snap.plantingSummary && (
                              <span>{snap.plantingSummary}</span>
                            )}
                          </div>
                        )}
                      </div>

                      <div className="flex shrink-0 items-center gap-2 pt-0.5">
                        {geomCount > 0 ? (
                          <span className="inline-flex items-center gap-1.5 text-xs font-medium tabular-nums text-agri">
                            <span className="size-1.5 rounded-full bg-agri" aria-hidden="true" />
                            已关联 {geomCount} 块边界{totalMu ? ` · ${totalMu} 亩` : ''}
                          </span>
                        ) : (
                          <span className="text-xs text-muted-foreground">
                            未画边界
                          </span>
                        )}
                        <ChevronRight className="size-4 text-muted-foreground transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-foreground" />
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-2.5 text-xs text-muted-foreground">
                      <span>{seasonSummary}</span>
                      <span className="font-medium tabular-nums text-foreground/85">
                        {eventCount} 条农事
                      </span>
                    </div>
                  </button>

                  <button
                    type="button"
                    aria-label={`删除地块 ${item.name}`}
                    disabled={saving}
                    onClick={() => openDeletePlotDialog(item)}
                    className="m-3 ml-0 shrink-0 rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive disabled:opacity-40"
                    title={`删除地块 ${item.name}`}
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </div>

                {geomCount > 0 && (
                  <div className="flex justify-end border-t border-border/50 px-3.5 py-1.5">
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6.5 gap-1 px-2 text-xs text-agri hover:bg-agri/10 hover:text-agri"
                      aria-label={`在地图定位 ${item.name}`}
                      onClick={() => void handleLocatePlot(item.id)}
                    >
                      <Locate className="size-3.5" />
                      在地图定位
                    </Button>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {existingPlots.length > 0 && visiblePlots.length === 0 && (
        <EmptyState>未找到匹配「{plotSearch}」的地块。</EmptyState>
      )}

      {existingPlots.length === 0 && orphanEventEntries.length === 0 && !context.loading && !records.loading && (
        <EmptyState>
          暂无地块与记录。可在左侧对话中描述农事，或点击「新建地块」添加。
        </EmptyState>
      )}

      {pendingGroups.length > 0 && (
        <div className="space-y-3 pt-1">
          <h3 className="text-xs font-semibold text-muted-foreground">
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
                className="space-y-2.5 rounded-xl border border-amber-500/30 bg-amber-500/5 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-foreground">{groupTitle}</span>
                      <span className="rounded-full bg-background/80 px-2 py-0.5 text-[11px] text-muted-foreground">
                        {group.entries.length} 条农事
                      </span>
                      {group.seasonLabel && (
                        <span className="text-[11px] text-muted-foreground">{group.seasonLabel}</span>
                      )}
                      {group.cropType && (
                        <span className="text-[11px] text-muted-foreground">
                          {cropDisplayLabel(group.cropType, group.wheatType)}
                        </span>
                      )}
                      {dateRange && <span className="text-[11px] text-muted-foreground">{dateRange}</span>}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {group.suggestedPlotName && !exactPlotExists && (
                      <Button
                        type="button"
                        size="sm"
                        className="h-7 px-2.5 text-xs"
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
                      className="h-7 px-2.5 text-xs"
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
                      className="h-7 px-2 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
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
                      className="h-7 px-2 text-xs text-muted-foreground"
                      onClick={() =>
                        setExpandedPendingGroups((prev) => ({
                          ...prev,
                          [group.recordId]: !expanded,
                        }))
                      }
                    >
                      {expanded ? <ChevronDown className="mr-1 size-3.5" /> : <ChevronRight className="mr-1 size-3.5" />}
                      {expanded ? '收起' : '查看明细'}
                    </Button>
                  </div>
                </div>

                {assigning && (
                  <div className="flex flex-wrap items-end gap-2 rounded-lg border border-border bg-background p-2.5">
                    <label className="space-y-1">
                      <span className="block text-[11px] text-muted-foreground">选择已有地块</span>
                      <select
                        aria-label="选择归入的地块"
                        value={assignTargetPlotId}
                        onChange={(e) => {
                          const nextPid = e.target.value;
                          setAssignTargetPlotId(nextPid);
                          const seasons = existingSeasons.filter((s) => s.plot_id === nextPid);
                          setAssignTargetSeasonId(seasons.length === 1 ? seasons[0].id : '__new__');
                        }}
                        className="h-7 rounded border border-input bg-background px-2 text-xs"
                      >
                        {existingPlots.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.name}
                            {p.area_mu !== null ? ` (${p.area_mu} 亩)` : ''}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="space-y-1">
                      <span className="block text-[11px] text-muted-foreground">选择或新建作季</span>
                      <select
                        aria-label="选择归入的作季"
                        value={assignTargetSeasonId}
                        onChange={(e) => setAssignTargetSeasonId(e.target.value)}
                        className="h-7 rounded border border-input bg-background px-2 text-xs"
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
                        <span className="block text-[11px] text-muted-foreground">作季名称（留空设为“未分作季”）</span>
                        <Input
                          className="h-7 w-36 text-xs"
                          placeholder="未分作季"
                          value={assignSeasonLabel}
                          onChange={(e) => setAssignSeasonLabel(e.target.value)}
                        />
                      </label>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      className="h-7 px-3 text-xs"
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
                      className="h-7 px-2 text-xs"
                      onClick={() => setAssigningGroupKey(null)}
                    >
                      取消
                    </Button>
                  </div>
                )}

                {expanded && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                      <label className="inline-flex items-center gap-1.5">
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
                      trade={editTrade} onTradeChange={setEditTrade}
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
