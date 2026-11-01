import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Feature, Geometry } from 'geojson';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useMapStore, EMPTY_MAP_DRAFT } from '@/store/useMapStore';
import { useUploadStore } from '@/store/useUploadStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { geometryVertices, mapLayerCollection, mapSnapshot, parseMapCapabilities } from '@/lib/maps';
import type { MapPreviewState } from '@/types/preview';
import { ErrorNotice, Loading } from '@/components/Feedback';
import { MapFloatingToolbar } from '../MapFloatingToolbar';
import type { MapLocation } from '@/types/map';
import type { GisProviderInfo } from '@/generated/protocol';
import type { MapViewerActionHandle } from '@/components/viewers/MapViewer';

const MapViewer = lazy(() => import('@/components/viewers/MapViewer').then((module) => ({ default: module.MapViewer })));
function polygon(geometry: Geometry | null): boolean {
  return !!geometry && (geometry.type === 'Polygon' || geometry.type === 'MultiPolygon'
    || geometry.type === 'GeometryCollection' && geometry.geometries.some(polygon));
}

function MapSession({ sid }: { sid: string }) {
  const identity = useChatStore((state) => state.identityVersion);
  const navigation = useChatStore((state) => state.navigationVersion);
  const ready = useMapStore((state) => !!state.sessions[sid]);
  const draft = useMapStore((state) => state.sessions[sid] ?? EMPTY_MAP_DRAFT);
  const storeError = useMapStore((state) => state.error);
  const capabilities = useOwnedQuery(`/api/map-capabilities/${encodeURIComponent(sid)}`, { parse: parseMapCapabilities });
  const [deleteMode, setDeleteMode] = useState(false);
  const [history, setHistory] = useState<Array<
    | { type: 'draw'; key: string }
    | { type: 'delete'; item: { layerId: string; layerLabel: string; feature: Feature; index: number } }
  >>([]);
  const alive = useRef(true);
  const mapActionRef = useRef<MapViewerActionHandle | null>(null);

  const handleFinishDrawing = useCallback((geom: Geometry, approximate?: boolean) => {
    const success = useMapStore.getState().addDrawing(sid, geom, approximate);
    if (success) {
      const updated = useMapStore.getState().sessions[sid];
      const key = updated?.selected[updated.selected.length - 1];
      if (key) {
        setHistory((prev) => [...prev, { type: 'draw', key }]);
        useMapStore.getState().selectOnlyFeature(sid, key);
      }
      useMapStore.getState().updateView(sid, { mode: 'pan', points: [], geometry: null, selectedKey: key });
      mapActionRef.current?.clear();
    }
  }, [sid]);

  const handleDeleteFeature = useCallback((key: string) => {
    const removed = useMapStore.getState().removeFeature(sid, key);
    if (removed) {
      setHistory((prev) => [...prev, { type: 'delete', item: removed }]);
    }
  }, [sid]);

  const handleUndo = useCallback(() => {
    const currentPoints = draft.view.points?.length ?? 0;
    if (currentPoints > 0) {
      mapActionRef.current?.popVertex();
      return;
    }
    if (history.length > 0) {
      const last = history[history.length - 1];
      setHistory((prev) => prev.slice(0, -1));
      if (last.type === 'draw') {
        useMapStore.getState().removeFeature(sid, last.key);
      } else if (last.type === 'delete') {
        useMapStore.getState().restoreFeature(sid, last.item);
      }
    }
  }, [sid, draft.view.points, history]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) {
        const target = e.target as HTMLElement | null;
        if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) {
          return;
        }
        e.preventDefault();
        handleUndo();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [handleUndo]);

  useEffect(() => {
    alive.current = true; useMapStore.getState().ensure(sid);
    return () => { alive.current = false; };
  }, [sid, identity]);

  const record = useCallback((view: MapPreviewState) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      useMapStore.getState().updateView(sid, view);
      if (view.selectedKey) {
        const current = useMapStore.getState().sessions[sid];
        if (view.isMultiSelect) {
          const isSelected = current?.selected.includes(view.selectedKey);
          useMapStore.getState().selectFeature(sid, view.selectedKey, !isSelected);
        } else {
          useMapStore.getState().selectOnlyFeature(sid, view.selectedKey);
        }
      }
    }
  }, [sid, identity, navigation]);
  const acknowledgeFocus = useCallback((revision: number) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) useMapStore.getState().acknowledgeFocus(sid, revision);
  }, [sid, identity, navigation]);
  const setBasemap = useCallback((provider: GisProviderInfo | null) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) useMapStore.getState().setBasemap(sid, provider);
  }, [sid, identity, navigation]);
  const locate = useCallback((location: MapLocation) => {
    const chat = useChatStore.getState();
    if (alive.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid) {
      useMapStore.getState().focus(sid, location.latitude, location.longitude, 14, location);
    }
  }, [sid, identity, navigation]);
  const collection = useMemo(() => mapLayerCollection(draft), [draft.layers]);
  const keyForFeature = useCallback((feature: Feature, index: number) => String((feature as Feature & { __mapKey?: string }).__mapKey ?? index), []);
  const selection = useMemo(() => {
    try {
      const snapshot = mapSnapshot(draft);
      const data = snapshot.features as unknown as { features: Feature[] };
      return { snapshot, count: data.features.length, vertices: data.features.reduce((sum, feature) => sum + geometryVertices(feature.geometry), 0),
        polygon: data.features.some((feature) => polygon(feature.geometry)), error: null };
    } catch (cause) { return { snapshot: null, count: 0, vertices: 0, polygon: false, error: cause instanceof Error ? cause.message : '请选择范围。' }; }
  }, [draft.label, draft.selection, draft.layers, draft.selected, draft.view, draft.basemap, draft.location]);
  const needsTopology = selection.polygon && !capabilities.data?.dependencies.topology;
  const quote = async () => {
    const ticket = useChatStore.getState().navigationVersion;
    const done = await useMapStore.getState().quote(sid);
    const chat = useChatStore.getState();
    if (done && alive.current && identity === chat.identityVersion && ticket === chat.navigationVersion && sid === chat.activeSessionId) {
      useWorkbenchStore.getState().setMobileView('chat');
      requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
    }
  };

  const handleSendSingleFeature = useCallback(async (key: string) => {
    useMapStore.getState().selectOnlyFeature(sid, key);
    useMapStore.getState().setSelection(sid, 'features');
    useMapStore.getState().updateView(sid, { points: [], geometry: null, selectedKey: key });
    const ticket = useChatStore.getState().navigationVersion;
    const done = await useMapStore.getState().quote(sid);
    const chat = useChatStore.getState();
    if (done && alive.current && identity === chat.identityVersion && ticket === chat.navigationVersion && sid === chat.activeSessionId) {
      useWorkbenchStore.getState().setMobileView('chat');
      requestAnimationFrame(() => document.getElementById('prompt-input')?.focus());
    }
  }, [sid, identity]);

  const handleVectorUpload = (files: File[]) => {
    if (!files.length) return;
    useUploadStore.getState().enqueue(files, sid, 'data');
  };

  return <section className="relative flex flex-col h-full min-h-0 w-full" aria-label="独立地图工作区">
    <ErrorNotice message={storeError ?? draft.error ?? capabilities.error} />
    {!ready ? <Loading text="准备当前会话地图…" /> : <>
      <div className="relative isolate min-h-64 flex-1 w-full overflow-hidden rounded-lg border bg-muted">
        <Suspense fallback={<Loading text="加载本地地图…" />}>
          <MapViewer
            geoJson={collection}
            initialState={draft.view}
            selectedKeys={draft.selected}
            onSendFeature={handleSendSingleFeature}
            onStateChange={record}
            onFinishDrawing={handleFinishDrawing}
            viewRequest={draft.focus}
            onViewRequestApplied={acknowledgeFocus}
            sessionId={sid}
            basemap={draft.basemap}
            fitData={false}
            featureKey={keyForFeature}
            fullCanvas={true}
            actionRef={mapActionRef}
            className="h-full w-full"
            deleteMode={deleteMode}
            onDeleteFeature={handleDeleteFeature}
          />
        </Suspense>

        <MapFloatingToolbar
          sid={sid}
          drawMode={draft.view.mode ?? 'pan'}
          onSelectDrawMode={(mode) => {
            if (deleteMode) setDeleteMode(false);
            useMapStore.getState().updateView(sid, { mode, points: [] });
            mapActionRef.current?.setMode(mode);
          }}
          pointsCount={draft.view.points?.length ?? 0}
          onFinishDraw={() => {
            mapActionRef.current?.finish();
          }}
          onCancelDraw={() => {
            mapActionRef.current?.clear();
            useMapStore.getState().updateView(sid, { mode: 'pan', points: [] });
          }}
          onFitView={() => {
            mapActionRef.current?.fit();
          }}
          hasSelection={!selection.error && !needsTopology && !draft.creating}
          onClear={() => {
            mapActionRef.current?.clear();
            useMapStore.getState().updateView(sid, { points: [], geometry: null, selectedKey: null, selectedIndex: null });
            draft.selected.forEach((k) => useMapStore.getState().selectFeature(sid, k, false));
          }}
          onSendToChat={() => { void quote(); }}
          onLocate={locate}
          location={draft.location}
          activeBasemap={draft.basemap}
          onSelectBasemap={setBasemap}
          onImportVector={handleVectorUpload}
          deleteMode={deleteMode}
          onToggleDeleteMode={() => setDeleteMode((prev) => !prev)}
          onUndo={handleUndo}
          canUndo={history.length > 0 || (draft.view.points?.length ?? 0) > 0}
          selectedCount={draft.selected.length}
        />
      </div>
    </>}
  </section>;
}

export function MapTab() {
  const { activeSessionId: sid, ensureSession } = useActiveChat();
  const identity = useChatStore((state) => state.identityVersion);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    if (!sid) void ensureSession().catch((cause) => { if (alive) setError(cause instanceof Error ? cause.message : '无法创建地图会话。'); });
    return () => { alive = false; };
  }, [sid, ensureSession, identity]);
  return sid ? <MapSession key={`${identity}:${sid}`} sid={sid} /> : <div className="p-4"><ErrorNotice message={error} /><Loading text="创建地图所属会话…" /></div>;
}
