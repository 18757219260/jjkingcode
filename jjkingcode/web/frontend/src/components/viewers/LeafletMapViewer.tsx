import { useCallback, useEffect, useRef, useState } from 'react';
import * as L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import type { Feature, FeatureCollection, GeoJsonObject, Geometry, Position } from 'geojson';
import type { MapPreviewState } from '@/types/preview';
import type { MapFocusRequest, MapLocation } from '@/types/map';
import type { GisProviderInfo } from '@/generated/protocol';
import { attachBasemap } from '@/lib/mapTiles';
import { MAX_MAP_ZOOM, resolveAgriParcelStyle } from '@/lib/mapConstants';
import { computeFeatureLabelPoint, computeGeometryAreaMu, formatPolygonCanvasLabel } from '@/lib/mapCoordinates';
import { createLocationLabel } from '@/lib/mapLocation';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { ErrorNotice, display, downloadBlob } from '@/components/Feedback';
import { appendDrawingPoint, drawingProperties, finishDrawing, isPathSelfIntersecting, isPolygonSelfIntersecting, minimumPoints as minimum, popDrawingPoint, type MapMode as Mode } from '@/lib/mapDrawing';
import { isOpenRingSelfIntersecting } from '@/lib/parcelGeometryEdit';

const baseStyle: L.PathOptions = { color: '#2a78d6', fillColor: '#2a78d6', weight: 2, fillOpacity: .12 };

export interface MapViewerActionHandle {
  fit: () => void;
  finish: () => void;
  clear: () => void;
  setMode: (mode: Mode) => void;
  popVertex: () => void;
  redoVertex?: () => void;
  zoomIn?: () => void;
  zoomOut?: () => void;
}

export interface RasterMapLayer {
  id: string;
  url: string;
  opacity: number;
  zIndex: number;
  bounds?: [number, number, number, number] | null;
}

export interface EditingVertexEntry {
  /** Original vertex index on the persisted WGS-84 ring, or null for newly inserted vertices */
  origIndex: number | null;
  /** Display coordinate [lon, lat]: WGS-84 on Leaflet, GCJ-02 on Amap */
  coord: [number, number];
  modified?: boolean;
}

export interface EditingParcelOverlay {
  parcelUid: string;
  vertices: EditingVertexEntry[];
  selectedVertexIdx?: number | null;
  hideHandles?: boolean;
  onSelectVertex?: (idx: number | null) => void;
  onMoveVertex: (idx: number, nextCoord: [number, number]) => void;
  onInsertVertex: (afterIdx: number, nextCoord: [number, number]) => void;
  onDeleteVertex: (idx: number) => void;
  onLivePreview?: (coords: [number, number][]) => void;
}

export interface MapViewerProps {
  geoJson: GeoJsonObject;
  initialState?: MapPreviewState;
  onStateChange?: (state: MapPreviewState) => void;
  onFinishDrawing?: (geometry: Geometry, approximate?: boolean) => void;
  featureStyle?: (feature: Feature | undefined) => L.PathOptions;
  popupFields?: (feature: Feature) => string[];
  featureKey?: (feature: Feature, index: number) => string;
  selectedKeys?: string[];
  onSelectFeature?: (key: string, isMulti: boolean) => void;
  onClearSelection?: () => void;
  onSendFeature?: (key: string) => void;
  initialBounds?: L.LatLngBoundsExpression;
  viewRequest?: MapFocusRequest | null;
  onViewRequestApplied?: (revision: number) => void;
  sessionId?: string;
  basemap?: GisProviderInfo | null;
  fitData?: boolean;
  showScale?: boolean;
  showProperties?: boolean;
  className?: string;
  fullCanvas?: boolean;
  actionRef?: React.MutableRefObject<MapViewerActionHandle | null>;
  rasterLayers?: RasterMapLayer[];
  onRasterClick?: (longitude: number, latitude: number) => void;
  deleteMode?: boolean;
  onDeleteFeature?: (key: string) => void;
  onOpenAgriPlot?: (plotId: string) => void;
  location?: MapLocation | null;
  readOnly?: boolean;
  drawingVisible?: boolean;
  editingParcel?: EditingParcelOverlay | null;
  overlapHighlights?: FeatureCollection | null;
  onError?: (message: string | null) => void;
}

function getVertexCount(geom: Geometry | null | undefined): number {
  if (!geom) return 0;
  if (geom.type === 'Point') return 1;
  if (geom.type === 'MultiPoint') return geom.coordinates.length;
  if (geom.type === 'LineString') return geom.coordinates.length;
  if (geom.type === 'MultiLineString') return geom.coordinates.reduce((sum, line) => sum + line.length, 0);
  if (geom.type === 'Polygon') {
    return geom.coordinates.reduce((sum, ring) => {
      const len = ring.length;
      return sum + Math.max(0, len > 1 && ring[0][0] === ring[len - 1][0] && ring[0][1] === ring[len - 1][1] ? len - 1 : len);
    }, 0);
  }
  if (geom.type === 'MultiPolygon') {
    return geom.coordinates.reduce((sum, poly) => {
      return sum + poly.reduce((rSum, ring) => {
        const len = ring.length;
        return rSum + Math.max(0, len > 1 && ring[0][0] === ring[len - 1][0] && ring[0][1] === ring[len - 1][1] ? len - 1 : len);
      }, 0);
    }, 0);
  }
  return 0;
}

export function LeafletMapViewer({
  geoJson,
  initialState,
  onStateChange,
  onFinishDrawing,
  featureStyle,
  popupFields,
  featureKey,
  selectedKeys,
  onSendFeature,
  initialBounds,
  viewRequest,
  onViewRequestApplied,
  sessionId,
  basemap,
  fitData = true,
  showScale = true,
  showProperties = true,
  className,
  fullCanvas = false,
  actionRef,
  rasterLayers,
  onRasterClick,
  deleteMode = false,
  onDeleteFeature,
  onOpenAgriPlot,
  onSelectFeature,
  onClearSelection,
  location,
  readOnly = false,
  drawingVisible = true,
  editingParcel = null,
  overlapHighlights = null,
  onError,
}: MapViewerProps) {
  const snapshot = useRef<MapPreviewState>({ ...initialState });
  const change = useRef(onStateChange);
  change.current = onStateChange;
  const onOpenAgriPlotRef = useRef(onOpenAgriPlot);
  onOpenAgriPlotRef.current = onOpenAgriPlot;
  const finishCallback = useRef(onFinishDrawing);
  finishCallback.current = onFinishDrawing;
  const rasterClick = useRef(onRasterClick);
  rasterClick.current = onRasterClick;
  const applied = useRef(onViewRequestApplied);
  applied.current = onViewRequestApplied;
  const deleteModeRef = useRef(deleteMode);
  deleteModeRef.current = deleteMode;
  const onDeleteFeatureRef = useRef(onDeleteFeature);
  onDeleteFeatureRef.current = onDeleteFeature;
  const onSelectFeatureRef = useRef(onSelectFeature);
  onSelectFeatureRef.current = onSelectFeature;
  const onClearSelectionRef = useRef(onClearSelection);
  onClearSelectionRef.current = onClearSelection;
  const selectedKeysRef = useRef(selectedKeys);
  selectedKeysRef.current = selectedKeys;
  const onSendFeatureRef = useRef(onSendFeature);
  onSendFeatureRef.current = onSendFeature;
  const ctrlPressed = useRef(false);
  const pointerModifierRef = useRef(false);
  const pointerModifierTsRef = useRef(0);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Control' || e.key === 'Meta' || e.key === 'Shift' || e.ctrlKey || e.metaKey || e.shiftKey) {
        ctrlPressed.current = true;
      }
    };
    const handleKeyUp = (e: KeyboardEvent) => {
      if (!e.ctrlKey && !e.metaKey && !e.shiftKey) {
        ctrlPressed.current = false;
      }
    };
    const handleMouseDown = (e: MouseEvent) => {
      const held = Boolean(e.ctrlKey || e.metaKey || e.shiftKey);
      pointerModifierRef.current = held;
      pointerModifierTsRef.current = Date.now();
      if (held) ctrlPressed.current = true;
    };
    const handleBlur = (e: FocusEvent) => {
      if (e.target === window) {
        ctrlPressed.current = false;
        pointerModifierRef.current = false;
      }
    };
    window.addEventListener('keydown', handleKeyDown, true);
    window.addEventListener('keyup', handleKeyUp, true);
    window.addEventListener('mousedown', handleMouseDown, true);
    window.addEventListener('blur', handleBlur, false);
    return () => {
      window.removeEventListener('keydown', handleKeyDown, true);
      window.removeEventListener('keyup', handleKeyUp, true);
      window.removeEventListener('mousedown', handleMouseDown, true);
      window.removeEventListener('blur', handleBlur, false);
    };
  }, []);

  const isMultiSelectEvent = useCallback((event: L.LeafletMouseEvent) => {
    const winEvent = typeof window !== 'undefined' ? (window.event as MouseEvent | undefined) : undefined;
    const recentPointerMod = pointerModifierRef.current && Date.now() - pointerModifierTsRef.current < 1000;
    return Boolean(
      event.originalEvent?.ctrlKey ||
      event.originalEvent?.metaKey ||
      event.originalEvent?.shiftKey ||
      (event as any).originEvent?.ctrlKey ||
      (event as any).originEvent?.metaKey ||
      (event as any).originEvent?.shiftKey ||
      winEvent?.ctrlKey ||
      winEvent?.metaKey ||
      winEvent?.shiftKey ||
      recentPointerMod ||
      ctrlPressed.current
    );
  }, []);
  const handledOriginEvents = useRef(new WeakSet<Event>());
  const [localSelectedKeys, setLocalSelectedKeys] = useState<string[]>([]);
  const [tableOpen, setTableOpen] = useState(false);
  const activeSelectedKeys = selectedKeys ?? localSelectedKeys;
  const featureEntriesRef = useRef<Array<{ feature: Feature; layer: L.Layer; key: string }>>([]);
  const host = useRef<HTMLDivElement>(null);
  const coordinatesRef = useRef<HTMLDivElement>(null);
  const coordinatesNonFullRef = useRef<HTMLDivElement>(null);
  const srCoordinatesRef = useRef<HTMLParagraphElement>(null);
  const [map, setMap] = useState<L.Map | null>(null);
  const results = useRef<L.GeoJSON | null>(null);
  const draft = useRef<L.FeatureGroup | null>(null);
  const annotations = useRef<L.FeatureGroup | null>(null);
  const liveGuide = useRef<L.FeatureGroup | null>(null);
  const highlighted = useRef<L.Path | null>(null);
  const [mode, setMode] = useState<Mode>(initialState?.mode ?? 'pan');
  const modeRef = useRef<Mode>(initialState?.mode ?? 'pan');
  const pointsRef = useRef<Position[]>(initialState?.points ?? []);
  const undonePointsRef = useRef<Position[]>([]);
  const editingParcelRef = useRef(editingParcel);
  editingParcelRef.current = editingParcel;
  const [points, setPoints] = useState<Position[]>(initialState?.points ?? []);
  const lastEmittedPointsRef = useRef<Position[] | undefined>(initialState?.points);
  const [geometry, setGeometry] = useState<Geometry | null>(initialState?.geometry ?? null);
  const pointsApproximate = useRef(initialState?.pointsApproximate ?? false);
  const geometryApproximate = useRef(initialState?.geometryApproximate ?? false);
  const [entries, setEntries] = useState<Array<{ feature: Feature; layer: L.Layer }>>([]);
  const [selected, setSelected] = useState<Feature | null>(null);
  const [selectedIndex, setSelectedIndex] = useState<number | null>(initialState?.selectedIndex ?? null);
  const [selectedKey, setSelectedKey] = useState<string | null>(initialState?.selectedKey ?? null);
  const snappedToStart = useRef(false);

  const updateFeatureStyles = useCallback(() => {
    if (!results.current) return;
    featureEntriesRef.current.forEach(({ layer: item, key, feature }) => {
      if (item instanceof L.Path) {
        const isSelected = activeSelectedKeys.includes(key);
        if (isSelected) {
          item.setStyle({
            color: '#ea6734',
            fillColor: '#ea6734',
            weight: 3,
            fillOpacity: item instanceof L.CircleMarker ? 0.9 : 0.25,
          });
          if (item instanceof L.CircleMarker) item.setRadius(10);
        } else {
          const isAgriOrigin = feature.properties?.origin === 'agri_plot';
          const agriVisual = isAgriOrigin ? resolveAgriParcelStyle(feature) : null;
          const fallbackBase: L.PathOptions = agriVisual
            ? {
                color: agriVisual.color,
                fillColor: agriVisual.fillColor,
                weight: agriVisual.weight,
                fillOpacity: agriVisual.fillOpacity,
                dashArray: agriVisual.dashArray,
              }
            : baseStyle;
          const custom = featureStyle ? featureStyle(feature) : undefined;
          const hasCustomOverride = Boolean(custom && Object.keys(custom).length > 0);
          const defaultStyle = hasCustomOverride
            ? (item instanceof L.CircleMarker ? { ...fallbackBase, ...custom } : { ...fallbackBase, ...custom })
            : (item instanceof L.CircleMarker ? { ...fallbackBase, fillOpacity: 0.85 } : fallbackBase);
          item.setStyle(defaultStyle);
          if (item instanceof L.CircleMarker) item.setRadius(8);
        }
      }
    });
  }, [activeSelectedKeys, featureStyle]);

  const updateFeatureStylesRef = useRef(updateFeatureStyles);
  updateFeatureStylesRef.current = updateFeatureStyles;

  useEffect(() => {
    updateFeatureStyles();
  }, [updateFeatureStyles]);

  const notifyChange = (patch?: Partial<MapPreviewState>) => {
    snapshot.current = {
      ...snapshot.current,
      mode: modeRef.current,
      points: pointsRef.current,
      geometry,
      pointsApproximate: !!pointsRef.current.length && pointsApproximate.current,
      geometryApproximate: !!geometry && geometryApproximate.current,
      selectedIndex,
      selectedKey,
      ...patch,
    };
    lastEmittedPointsRef.current = snapshot.current.points;
    change.current?.({ ...snapshot.current });
  };

  useEffect(() => {
    if (initialState?.mode && initialState.mode !== modeRef.current) {
      changeMode(initialState.mode, false);
    }
  }, [initialState?.mode]);

  useEffect(() => {
    if (initialState?.geometry === null && geometry !== null) {
      setGeometry(null);
      geometryApproximate.current = false;
      annotations.current?.clearLayers();
    }
  }, [initialState?.geometry]);

  useEffect(() => {
    if (
      initialState?.points &&
      initialState.points.length === 0 &&
      pointsRef.current.length > 0 &&
      initialState.points !== lastEmittedPointsRef.current
    ) {
      updatePoints([], false);
      draft.current?.clearLayers();
      liveGuide.current?.clearLayers();
    }
  }, [initialState?.points]);

  const [error, setError] = useState<string | null>(null);
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  const reportError = useCallback((message: string | null) => {
    setError(message);
    onErrorRef.current?.(message);
  }, []);

  const updatePoints = (values: Position[], approximate = false) => {
    pointsApproximate.current = approximate;
    pointsRef.current = values;
    setPoints(values);
  };

  const fit = () => {
    const bounds = results.current?.getBounds();
    const annoBounds = annotations.current?.getBounds();
    if (bounds?.isValid()) {
      map?.fitBounds(bounds, { padding: [24, 24], maxZoom: 17 });
    } else if (annoBounds?.isValid()) {
      map?.fitBounds(annoBounds, { padding: [24, 24], maxZoom: 17 });
    } else if (initialBounds) {
      map?.fitBounds(initialBounds, { padding: [24, 24], maxZoom: 17 });
    } else if (rasterLayers?.length) {
      const validRasters = rasterLayers.filter(
        (r) => r.bounds && r.bounds.every(Number.isFinite) && r.bounds[0] < r.bounds[2] && r.bounds[1] < r.bounds[3]
      );
      if (validRasters.length > 0) {
        let minLat = Infinity, maxLat = -Infinity, minLng = Infinity, maxLng = -Infinity;
        for (const r of validRasters) {
          const b = r.bounds!;
          if (b[0] < minLng) minLng = b[0];
          if (b[2] > maxLng) maxLng = b[2];
          if (b[1] < minLat) minLat = b[1];
          if (b[3] > maxLat) maxLat = b[3];
        }
        map?.fitBounds([[minLat, minLng], [maxLat, maxLng]], { padding: [24, 24], maxZoom: 17 });
        return;
      }
      map?.setView([0, 0], 2);
    } else {
      map?.setView([0, 0], 2);
    }
  };

  const changeMode = (next: Mode, notify = true) => {
    modeRef.current = next;
    setMode(next);
    undonePointsRef.current = [];
    updatePoints([], false);
    liveGuide.current?.clearLayers();
    snappedToStart.current = false;
    map?.closePopup();
    if (next === 'pan') map?.doubleClickZoom.enable();
    else map?.doubleClickZoom.disable();
    if (notify) notifyChange({ mode: next, points: [] });
  };

  const popVertex = () => {
    if (pointsRef.current.length > 0) {
      const removed = pointsRef.current[pointsRef.current.length - 1];
      undonePointsRef.current = [...undonePointsRef.current, removed];
    }
    if (pointsRef.current.length > 1) {
      const next = popDrawingPoint(pointsRef.current);
      updatePoints(next, next.length > 1 && pointsApproximate.current);
      liveGuide.current?.clearLayers();
      snappedToStart.current = false;
      reportError(null);
      notifyChange({ points: next });
    } else if (pointsRef.current.length === 1) {
      updatePoints([], false);
      liveGuide.current?.clearLayers();
      snappedToStart.current = false;
      reportError(null);
      notifyChange({ points: [] });
    }
  };

  const redoVertex = () => {
    if (undonePointsRef.current.length === 0) return;
    const restored = undonePointsRef.current[undonePointsRef.current.length - 1];
    undonePointsRef.current = undonePointsRef.current.slice(0, -1);
    const next = appendDrawingPoint(modeRef.current, pointsRef.current, restored);
    updatePoints(next, next.length > 1 && pointsApproximate.current);
    liveGuide.current?.clearLayers();
    snappedToStart.current = false;
    if (modeRef.current === 'path' && isPathSelfIntersecting(next)) {
      reportError('折线不能交叉，请调整或撤回顶点。');
    } else if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(next)) {
      reportError('边界不能交叉，请调整或撤回顶点。');
    } else {
      reportError(null);
    }
    notifyChange({ points: next });
  };

  const finish = () => {
    if (!annotations.current) return;
    if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(pointsRef.current)) {
      reportError('边界不能交叉，请调整或撤回顶点。');
      return;
    }
    if (modeRef.current === 'path' && isPathSelfIntersecting(pointsRef.current)) {
      reportError('折线不能交叉，请调整或撤回顶点。');
      return;
    }
    const shape = finishDrawing(modeRef.current, pointsRef.current);
    if (shape) {
      const approx = pointsApproximate.current;
      geometryApproximate.current = approx;
      setGeometry(shape);
      updatePoints([], false);
      liveGuide.current?.clearLayers();
      snappedToStart.current = false;
      changeMode('pan', false);
      reportError(null);
      notifyChange({ geometry: shape, points: [], mode: 'pan', geometryApproximate: approx });
      finishCallback.current?.(shape, approx);
    }
  };

  const clear = () => {
    undonePointsRef.current = [];
    updatePoints([], false);
    geometryApproximate.current = false;
    setGeometry(null);
    annotations.current?.clearLayers();
    draft.current?.clearLayers();
    liveGuide.current?.clearLayers();
    snappedToStart.current = false;
    reportError(null);
    notifyChange({ points: [], geometry: null });
  };

  useEffect(() => {
    if (actionRef) {
      actionRef.current = {
        fit,
        finish,
        clear,
        setMode: (m) => changeMode(m, true),
        popVertex,
        redoVertex,
        zoomIn: () => { map?.zoomIn(); },
        zoomOut: () => { map?.zoomOut(); },
      };
    }
    return () => {
      if (actionRef) actionRef.current = null;
    };
  }, [map, mode, points, geometry]);

  useEffect(() => {
    if (L.version !== '1.9.4') {
      reportError('地图库版本必须为 Leaflet 1.9.4。');
      return;
    }
    const canvasRenderer = L.canvas({ tolerance: 10 });
    const instance = L.map(host.current!, {
      attributionControl: false,
      zoomControl: !fullCanvas,
      maxZoom: MAX_MAP_ZOOM,
      preferCanvas: true,
      fadeAnimation: false,
      renderer: canvasRenderer,
    })
      .setView(initialState?.center ?? [0, 0], initialState?.zoom ?? 2);
    if (initialBounds && !initialState?.center) instance.fitBounds(initialBounds, { padding: [24, 24], maxZoom: 17 });
    if (modeRef.current !== 'pan') instance.doubleClickZoom.disable();
    L.control.attribution({ prefix: false }).addAttribution('Leaflet 1.9.4 · GeoJSON / WGS84').addTo(instance);
    if (showScale) L.control.scale({ imperial: false }).addTo(instance);

    draft.current = L.featureGroup().addTo(instance);
    annotations.current = L.featureGroup().addTo(instance);
    liveGuide.current = L.featureGroup().addTo(instance);

    const remember = () => {
      const center = instance.getCenter().wrap();
      const lat = Number(center.lat.toFixed(5));
      const lng = Number(center.lng.toFixed(5));
      const zoom = instance.getZoom();

      const extent = instance.getBounds();
      const bounds: [number, number, number, number] = [
        Number(extent.getWest().toFixed(5)),
        Number(extent.getSouth().toFixed(5)),
        Number(extent.getEast().toFixed(5)),
        Number(extent.getNorth().toFixed(5)),
      ];
      const bounded =
        bounds.every(Number.isFinite) &&
        bounds[0] >= -180 &&
        bounds[2] <= 180 &&
        bounds[1] >= -90 &&
        bounds[3] <= 90 &&
        bounds[0] < bounds[2] &&
        bounds[1] < bounds[3];
      const nextBounds = bounded ? bounds : null;
      const previous = snapshot.current;
      if (previous.center && Math.abs(previous.center[0] - lat) < 0.00001 && Math.abs(previous.center[1] - lng) < 0.00001
        && previous.zoom === zoom && JSON.stringify(previous.bounds) === JSON.stringify(nextBounds)) return;
      snapshot.current = { ...previous, center: [lat, lng], zoom, bounds: nextBounds };
      change.current?.({ ...snapshot.current });
    };

    instance.on('moveend', remember);
    instance.on('overlayadd overlayremove', (event: L.LeafletEvent) => {
      const control = event as L.LayersControlEvent;
      const visible = event.type === 'overlayadd';
      snapshot.current = {
        ...snapshot.current,
        ...(control.name === '结果图层' ? { resultsVisible: visible } : { annotationsVisible: visible }),
      };
      remember();
    });

    const handled = new WeakSet<Event>();
    const capture = (event: L.LeafletMouseEvent) => {
      if (modeRef.current === 'pan') {
        if (editingParcelRef.current && !editingParcelRef.current.hideHandles) {
          const origin = event.originalEvent;
          const hitFeature = Boolean(origin && handledOriginEvents.current.has(origin));
          if (!hitFeature) {
            editingParcelRef.current.onSelectVertex?.(null);
          }
          return;
        }
        const origin = event.originalEvent;
        const hitFeature = Boolean(origin && handledOriginEvents.current.has(origin));
        if (!hitFeature) {
          rasterClick.current?.(event.latlng.lng, event.latlng.lat);
        }
        if (!hitFeature && !isMultiSelectEvent(event)) {
          if (!selectedKeysRef.current) {
            setLocalSelectedKeys([]);
          }
          setSelected(null);
          setSelectedIndex(null);
          setSelectedKey(null);
          onClearSelectionRef.current?.();
        }
        return;
      }
      if (pointsRef.current.length >= 2000) return;
      if (event.originalEvent) {
        if (handled.has(event.originalEvent)) return;
        handled.add(event.originalEvent);
      }

      // If clicked while snapped to start vertex, auto-finish polygon!
      if (modeRef.current === 'polygon' && pointsRef.current.length >= 3 && snappedToStart.current) {
        if (isPolygonSelfIntersecting(pointsRef.current)) {
          reportError('边界不能交叉，请调整或撤回顶点。');
          return;
        }
        finish();
        liveGuide.current?.clearLayers();
        snappedToStart.current = false;
        return;
      }

      const point = event.latlng.wrap();
      undonePointsRef.current = [];
      const values = appendDrawingPoint(modeRef.current, pointsRef.current, [point.lng, point.lat]);
      updatePoints(values, values.length > 1 && pointsApproximate.current);
      if (modeRef.current === 'rectangle' && values.length >= 2) {
        liveGuide.current?.clearLayers();
      }

      if (modeRef.current === 'path' && isPathSelfIntersecting(values)) {
        reportError('折线不能交叉，请调整或撤回顶点。');
      } else if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(values)) {
        reportError('边界不能交叉，请调整或撤回顶点。');
      } else {
        reportError(null);
      }

      if (modeRef.current === 'point' && values.length >= 1) {
        const shape = finishDrawing('point', values);
        if (shape) {
          setGeometry(shape);
          updatePoints([], false);
          changeMode('pan', false);
          notifyChange({ geometry: shape, points: [], mode: 'pan' });
          finishCallback.current?.(shape, pointsApproximate.current);
        }
      } else {
        notifyChange({ points: values });
      }
    };

    instance.on('click', capture);

    const onContextMenu = (event: L.LeafletMouseEvent) => {
      event.originalEvent?.preventDefault();
      if (modeRef.current === 'pan') return;

      const count = pointsRef.current.length;
      if (modeRef.current === 'polygon') {
        if (count >= 3) {
          if (isPolygonSelfIntersecting(pointsRef.current)) {
            reportError('边界不能交叉，请调整或撤回顶点。');
            return;
          }
          finish();
        } else {
          clear();
          changeMode('pan', true);
        }
      } else if (modeRef.current === 'path') {
        if (count >= 2) {
          if (isPathSelfIntersecting(pointsRef.current)) {
            reportError('折线不能交叉，请调整或撤回顶点。');
            return;
          }
          finish();
        } else {
          clear();
          changeMode('pan', true);
        }
      } else if (modeRef.current === 'point') {
        if (count >= 1) {
          finish();
        } else {
          clear();
          changeMode('pan', true);
        }
      } else if (modeRef.current === 'rectangle') {
        if (count >= 2) {
          finish();
        } else {
          clear();
          changeMode('pan', true);
        }
      }
    };

    instance.on('contextmenu', onContextMenu);

    let pendingPoint: { lat: number; lng: number } | null = null;
    let pendingEventLatLng: L.LatLng | null = null;
    let rafId: number | null = null;

    const handleMouseMove = (event: L.LeafletMouseEvent) => {
      pendingEventLatLng = event.latlng;
      pendingPoint = event.latlng.wrap();
      if (rafId !== null) return;
      rafId = requestAnimationFrame(() => {
        rafId = null;
        if (!pendingPoint || !pendingEventLatLng) return;
        const point = pendingPoint;
        const latlng = pendingEventLatLng;
        const coordText = `经度 ${point.lng.toFixed(5)} · 纬度 ${point.lat.toFixed(5)}（WGS84）`;
        if (coordinatesRef.current) coordinatesRef.current.textContent = coordText;
        if (coordinatesNonFullRef.current) coordinatesNonFullRef.current.textContent = coordText;
        if (srCoordinatesRef.current) srCoordinatesRef.current.textContent = coordText;

        if ((modeRef.current !== 'polygon' && modeRef.current !== 'path' && modeRef.current !== 'rectangle') || pointsRef.current.length === 0) {
          liveGuide.current?.clearLayers();
          snappedToStart.current = false;
          return;
        }

        liveGuide.current?.clearLayers();
        const pts = pointsRef.current;
        const lastPt: L.LatLngTuple = [pts[pts.length - 1][1], pts[pts.length - 1][0]];
        const mousePt: L.LatLngTuple = [point.lat, point.lng];

        if (modeRef.current === 'rectangle') {
          snappedToStart.current = false;
          if (pts.length !== 1) return;
          if (Math.abs(pts[0][0] - point.lng) > 1e-9 || Math.abs(pts[0][1] - point.lat) > 1e-9) {
            const rect = finishDrawing('rectangle', [pts[0], [point.lng, point.lat]]);
            if (rect?.type === 'Polygon') {
              const ringLatLng: L.LatLngTuple[] = rect.coordinates[0].map((c) => [c[1], c[0]]);
              L.polygon(ringLatLng, {
                color: '#ea6734',
                fillColor: '#38bdf8',
                fillOpacity: 0.22,
                weight: 2,
                dashArray: '5 4',
              }).addTo(liveGuide.current!);
            }
          }
          return;
        }

        // Auto snap to start for polygon when points >= 3
        if (modeRef.current === 'polygon' && pts.length >= 3) {
          const startPt: L.LatLngTuple = [pts[0][1], pts[0][0]];
          const mouseContainerPt = instance.latLngToContainerPoint(latlng);
          const startContainerPt = instance.latLngToContainerPoint(startPt);
          const dist = mouseContainerPt.distanceTo(startContainerPt);

          if (dist <= 20) {
            snappedToStart.current = true;
            const isCrossing = isPolygonSelfIntersecting(pts);
            const snapColor = isCrossing ? '#ef4444' : '#10b981';
            const snapFill = isCrossing ? '#f87171' : '#34d399';

            // Pulsing circle at start vertex
            L.circleMarker(startPt, {
              radius: 8,
              color: snapColor,
              fillColor: snapFill,
              fillOpacity: 0.85,
              weight: 3,
            }).addTo(liveGuide.current!);

            // Guide line to start
            L.polyline([lastPt, startPt], {
              color: snapColor,
              dashArray: '4 4',
              weight: 2,
            }).addTo(liveGuide.current!);

            // Preview closing polygon
            const closingCoords: L.LatLngTuple[] = [
              ...pts.map((p) => [p[1], p[0]] as L.LatLngTuple),
              startPt,
            ];
            L.polygon(closingCoords, {
              color: snapColor,
              fillColor: snapColor,
              fillOpacity: 0.25,
              weight: 1,
              dashArray: '4 4',
            }).addTo(liveGuide.current!);
            return;
          }
        }

        snappedToStart.current = false;

        // Check self-intersection for preview candidate
        let isCrossing = false;
        if (modeRef.current === 'polygon' && pts.length >= 2) {
          const candidate: Position[] = [...pts, [point.lng, point.lat]];
          isCrossing = isPolygonSelfIntersecting(candidate);
        } else if (modeRef.current === 'path' && pts.length >= 2) {
          const candidate: Position[] = [...pts, [point.lng, point.lat]];
          isCrossing = isPathSelfIntersecting(candidate);
        }

        const guideColor = isCrossing ? '#ef4444' : '#ea6734';

        // Dashed rubber-band guide line from last vertex to cursor
        L.polyline([lastPt, mousePt], {
          color: guideColor,
          dashArray: '4 4',
          weight: 2,
        }).addTo(liveGuide.current!);

        // Translucent fill preview for polygon when points >= 2
        if (modeRef.current === 'polygon' && pts.length >= 2) {
          const previewCoords: L.LatLngTuple[] = [
            ...pts.map((p) => [p[1], p[0]] as L.LatLngTuple),
            mousePt,
          ];
          L.polygon(previewCoords, {
            color: isCrossing ? '#ef4444' : '#38bdf8',
            fillColor: isCrossing ? '#ef4444' : '#38bdf8',
            fillOpacity: isCrossing ? 0.28 : 0.22,
            weight: 1.5,
            dashArray: '4 4',
          }).addTo(liveGuide.current!);
        }
      });
    };

    instance.on('mousemove', handleMouseMove);

    const handleMouseOut = () => {
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      liveGuide.current?.clearLayers();
      snappedToStart.current = false;
    };

    instance.on('mouseout', handleMouseOut);

    const handlePopupOpen = () => {
      if (modeRef.current !== 'pan') instance.closePopup();
    };

    instance.on('popupopen', handlePopupOpen);

    (instance as L.Map & { captureDrawingPoint?: typeof capture }).captureDrawingPoint = capture;

    const observer = new ResizeObserver(() => {
      if (host.current?.clientWidth && host.current.clientHeight) {
        const center = instance.getCenter(), zoom = instance.getZoom();
        instance.invalidateSize({ pan: true, animate: false });
        if (!instance.getCenter().equals(center, 1e-10)) {
          // Leaflet 1.9.4 supports reset, but its type declarations omit it.
          const options: L.ZoomPanOptions & { reset: boolean } = { animate: false, reset: true };
          instance.setView(center, zoom, options);
        }
        remember();
      }
    });
    observer.observe(host.current!);

    setMap(instance);

    return () => {
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      remember();
      instance.off('moveend', remember);
      instance.off('overlayadd overlayremove');
      instance.off('click', capture);
      instance.off('contextmenu', onContextMenu);
      instance.off('mousemove', handleMouseMove);
      instance.off('mouseout', handleMouseOut);
      instance.off('popupopen', handlePopupOpen);
      instance.off();
      observer.disconnect();
      liveGuide.current?.clearLayers();
      draft.current?.clearLayers();
      annotations.current?.clearLayers();
      results.current?.clearLayers();
      results.current = null;
      draft.current = null;
      annotations.current = null;
      liveGuide.current = null;
      instance.remove();
    };
  }, []);

  useEffect(() => {
    if (!map) return;
    reportError(null);
    if (sessionId && basemap) return attachBasemap(map, sessionId, basemap, (msg) => reportError(msg));
  }, [map, sessionId, basemap, reportError]);

  const lastFittedBoundsRef = useRef<string>('');
  useEffect(() => {
    if (!map || !initialBounds || initialState?.center) return;
    const serialized = JSON.stringify(initialBounds);
    if (lastFittedBoundsRef.current === serialized) return;
    lastFittedBoundsRef.current = serialized;
    map.fitBounds(initialBounds, { padding: [24, 24], maxZoom: 17 });
  }, [map, initialBounds, initialState?.center]);

  const activeRasterMap = useRef<Map<string, { layer: L.TileLayer; url: string; failed: () => void }>>(new Map());

  useEffect(() => {
    if (!map) return;
    const currentMap = activeRasterMap.current;
    const nextIds = new Set((rasterLayers ?? []).map((r) => r.id));

    // Remove deleted layers
    for (const [id, item] of Array.from(currentMap.entries())) {
      if (!nextIds.has(id)) {
        item.layer.off('tileerror', item.failed);
        item.layer.remove();
        currentMap.delete(id);
      }
    }

    // Add or update layers
    (rasterLayers ?? []).forEach(({ id, url, opacity, zIndex, bounds }) => {
      const layerBounds = bounds && bounds.length === 4 && bounds.every(Number.isFinite)
        && bounds[0] >= -180 && bounds[2] <= 180 && bounds[1] >= -90 && bounds[3] <= 90
        && bounds[0] < bounds[2] && bounds[1] < bounds[3]
        ? ([[bounds[1], bounds[0]], [bounds[3], bounds[2]]] as L.LatLngBoundsExpression)
        : undefined;
      const tileOptions: L.TileLayerOptions = {
        opacity, zIndex, minZoom: 0, maxZoom: MAX_MAP_ZOOM, maxNativeZoom: MAX_MAP_ZOOM, noWrap: true,
        ...(layerBounds ? { bounds: layerBounds } : {}),
      };
      const existing = currentMap.get(id);
      if (existing) {
        if (existing.url !== url) {
          existing.layer.off('tileerror', existing.failed);
          existing.layer.remove();
          const layer = L.tileLayer(url, tileOptions);
          const failed = () => reportError('影像图层加载失败，请重试。');
          layer.on('tileerror', failed);
          layer.addTo(map);
          currentMap.set(id, { layer, url, failed });
        } else {
          existing.layer.setOpacity(opacity);
          existing.layer.setZIndex(zIndex);
        }
      } else {
        const layer = L.tileLayer(url, tileOptions);
        const failed = () => reportError('影像图层加载失败，请重试。');
        layer.on('tileerror', failed);
        layer.addTo(map);
        currentMap.set(id, { layer, url, failed });
      }
    });
  }, [map, rasterLayers]);

  useEffect(() => {
    if (!map) return;
    const currentMap = activeRasterMap.current;
    return () => {
      for (const [id, item] of Array.from(currentMap.entries())) {
        item.layer.off('tileerror', item.failed);
        item.layer.remove();
        currentMap.delete(id);
      }
    };
  }, [map]);

  useEffect(() => {
    if (map && viewRequest) {
      map.setView(viewRequest.center, viewRequest.zoom, { animate: false });
      applied.current?.(viewRequest.revision);
    }
  }, [map, viewRequest]);

  const locationMarkerRef = useRef<L.Marker | null>(null);
  const locationPopupRef = useRef<L.Popup | null>(null);
  useEffect(() => {
    if (!map) return;
    if (!location || !Number.isFinite(location.latitude) || !Number.isFinite(location.longitude)) {
      if (locationMarkerRef.current) {
        locationMarkerRef.current.remove();
        locationMarkerRef.current = null;
      }
      if (locationPopupRef.current) {
        locationPopupRef.current.remove();
        locationPopupRef.current = null;
      }
      return;
    }

    const isPoi = Boolean(location.address || (location.source === 'nominatim' && location.description !== '我的位置'));

    if (isPoi) {
      // 搜索地点POI标记与信息卡片 (图5)
      const pinIcon = L.divIcon({
        className: 'poi-location-pin',
        html: `
          <div style="display:flex;flex-direction:column;align-items:center;transform:translate(-50%,-100%);pointer-events:auto;cursor:pointer;">
            <div style="filter:drop-shadow(0 2px 5px rgba(0,0,0,0.4));">
              <svg viewBox="0 0 24 24" width="34" height="34" fill="#2563eb" stroke="#ffffff" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                <path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/>
                <circle cx="12" cy="10" r="3" fill="#ffffff"/>
              </svg>
            </div>
          </div>
        `,
        iconSize: [0, 0],
        iconAnchor: [0, 0],
      });

      if (locationMarkerRef.current) {
        locationMarkerRef.current.setLatLng([location.latitude, location.longitude]);
        locationMarkerRef.current.setIcon(pinIcon);
      } else {
        locationMarkerRef.current = L.marker([location.latitude, location.longitude], {
          icon: pinIcon,
          zIndexOffset: 1500,
        }).addTo(map);
      }

      const popupContent = createLocationLabel(location, 'popup');

      if (locationPopupRef.current) {
        locationPopupRef.current.setLatLng([location.latitude, location.longitude]).setContent(popupContent);
      } else {
        locationPopupRef.current = L.popup({
          offset: [0, -32],
          closeButton: true,
          autoClose: false,
          closeOnClick: false,
        })
          .setLatLng([location.latitude, location.longitude])
          .setContent(popupContent)
          .openOn(map);
      }
    } else {
      // 回到我的位置：无文字，纯蓝色的点 (图1要求)
      if (locationPopupRef.current) {
        locationPopupRef.current.remove();
        locationPopupRef.current = null;
      }

      const dotIcon = L.divIcon({
        className: 'current-location-dot',
        html: `
          <div style="position:relative;display:flex;align-items:center;justify-content:center;width:24px;height:24px;transform:translate(-50%,-50%);pointer-events:none;">
            <div style="position:absolute;width:22px;height:22px;border-radius:50%;background:rgba(37,99,235,0.22);animation:ping 2s cubic-bezier(0, 0, 0.2, 1) infinite;"></div>
            <div style="position:absolute;width:18px;height:18px;border-radius:50%;background:rgba(37,99,235,0.35);"></div>
            <div style="width:12px;height:12px;border-radius:50%;background:#2563eb;border:2px solid #ffffff;box-shadow:0 2px 4px rgba(0,0,0,0.35);"></div>
          </div>
        `,
        iconSize: [0, 0],
        iconAnchor: [0, 0],
      });

      if (locationMarkerRef.current) {
        locationMarkerRef.current.setLatLng([location.latitude, location.longitude]);
        locationMarkerRef.current.setIcon(dotIcon);
      } else {
        locationMarkerRef.current = L.marker([location.latitude, location.longitude], {
          icon: dotIcon,
          zIndexOffset: 1500,
          interactive: false,
        }).addTo(map);
      }
    }

    return () => {
      if (locationMarkerRef.current) {
        locationMarkerRef.current.remove();
        locationMarkerRef.current = null;
      }
      if (locationPopupRef.current) {
        locationPopupRef.current.remove();
        locationPopupRef.current = null;
      }
    };
  }, [map, location]);

  useEffect(() => {
    if (!map) return;
    const featureEntries: Array<{ feature: Feature; layer: L.Layer; key: string }> = [];
    const hitBuffers: (L.Polyline | L.CircleMarker)[] = [];
    const labelMarkers: L.Marker[] = [];
    const escapeHtmlText = (value: string) =>
      value.replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch] ?? ch);
    const totalFeatureCount = (geoJson as FeatureCollection)?.type === 'FeatureCollection'
      ? ((geoJson as FeatureCollection).features?.length ?? 0)
      : 1;
    const supportsHtml5Canvas =
      typeof document !== 'undefined' && Boolean(document.createElement('canvas').getContext?.('2d'));
    const canvasRenderer = supportsHtml5Canvas ? L.canvas({ padding: 0.5 }) : undefined;
    const shouldMountLabelsNow = () => totalFeatureCount <= 40 || map.getZoom() >= 15;

    const layer = L.geoJSON(geoJson, {
      ...(canvasRenderer ? { renderer: canvasRenderer } : {}),
      style: (feature) => {
        const isAgriOrigin = feature?.properties?.origin === 'agri_plot';
        const agriVisual = isAgriOrigin ? resolveAgriParcelStyle(feature) : null;
        const custom = featureStyle ? featureStyle(feature) : undefined;
        if (custom && Object.keys(custom).length > 0) {
          return agriVisual ? { ...agriVisual, ...custom } : custom;
        }
        if (agriVisual) {
          return {
            color: agriVisual.color,
            fillColor: agriVisual.fillColor,
            weight: agriVisual.weight,
            fillOpacity: agriVisual.fillOpacity,
            dashArray: agriVisual.dashArray,
          };
        }
        return baseStyle;
      },
      pointToLayer: (feature, latlng) => {
        const isAgriOrigin = feature?.properties?.origin === 'agri_plot';
        const agriVisual = isAgriOrigin ? resolveAgriParcelStyle(feature) : null;
        const fallbackPoint = agriVisual
          ? { color: agriVisual.color, fillColor: agriVisual.fillColor, weight: 2, fillOpacity: 0.85 }
          : baseStyle;
        return L.circleMarker(
          latlng,
          featureStyle
            ? { ...fallbackPoint, radius: 8, ...featureStyle(feature) }
            : { ...fallbackPoint, radius: 8, fillOpacity: 0.85, weight: 2 }
        );
      },
      onEachFeature(feature, item) {
        const index = featureEntries.length;
        const key = (feature as any).__mapKey ?? (featureKey?.(feature, index) ?? String(index));
        featureEntries.push({ feature, layer: item, key });

        const labelText = formatPolygonCanvasLabel(feature);
        const labelPoint = labelText ? computeFeatureLabelPoint(feature.geometry) : null;
        if (labelText && labelPoint) {
          const escaped = escapeHtmlText(labelText);
          const labelIcon = L.divIcon({
            className: 'map-polygon-centroid-label',
            html: `<div style="pointer-events:none;transform:translate(-50%,-50%);white-space:nowrap;border-radius:9999px;background:rgba(255,255,255,0.9);color:#0f172a;font-size:11px;font-weight:600;line-height:1.2;padding:2px 7px;border:1px solid rgba(15,23,42,0.18);box-shadow:0 1px 3px rgba(0,0,0,0.18);display:inline-block;">${escaped}</div>`,
            iconSize: [0, 0],
            iconAnchor: [0, 0],
          });
          const labelMarker = L.marker([labelPoint[1], labelPoint[0]], {
            icon: labelIcon,
            interactive: false,
            zIndexOffset: 600,
          });
          if (initialState?.resultsVisible !== false && shouldMountLabelsNow()) {
            labelMarker.addTo(map);
          }
          labelMarkers.push(labelMarker);
        }

        // Actionable card popup (only in standalone non-fullCanvas viewers; fullCanvas uses the single bottom selection bar)
        if (!fullCanvas) {
          const customName = feature.properties?.name;
          const hasCustomName = typeof customName === 'string' && customName.trim() !== '' && customName !== '地图范围';
          const geomType = feature.geometry?.type;
          const fallbackTitle = (geomType === 'Polygon' || geomType === 'MultiPolygon')
            ? '多边形标注'
            : (geomType === 'LineString' || geomType === 'MultiLineString')
            ? '折线标注'
            : (geomType === 'Point' || geomType === 'MultiPoint')
            ? '点标注'
            : '地图要素';
          const title = hasCustomName ? customName : fallbackTitle;
          const vertexCount = getVertexCount(feature.geometry);
          const estMu = computeGeometryAreaMu(feature.geometry);
          const isAgriOrigin = feature.properties?.origin === 'agri_plot';
          const agriPlotId = typeof feature.properties?.plot_id === 'string' ? feature.properties.plot_id : null;
          const agriPlotName = typeof feature.properties?.plot_name === 'string' ? feature.properties.plot_name : null;

          const popupContainer = document.createElement('div');
          popupContainer.className = 'feature-card-popup';
          popupContainer.style.cssText = 'padding: 4px 2px; min-width: 155px; font-family: inherit;';

          const titleEl = document.createElement('div');
          titleEl.style.cssText = 'font-weight: 600; font-size: 13px; color: #1f1d1a; line-height: 1.4;';
          titleEl.textContent = title;
          popupContainer.appendChild(titleEl);

          const subtitleParts: string[] = [];
          if (isAgriOrigin && agriPlotName && agriPlotName !== title) subtitleParts.push(`所属：${agriPlotName}`);
          if (estMu !== null) subtitleParts.push(`约 ${estMu} 亩`);
          else if (vertexCount > 0) subtitleParts.push(`${vertexCount} 个顶点`);

          const subtitleEl = document.createElement('div');
          subtitleEl.style.cssText = 'font-size: 12px; color: #635d55; margin-top: 2px; margin-bottom: 8px;';
          subtitleEl.textContent = subtitleParts.join(' · ');
          popupContainer.appendChild(subtitleEl);

          const visibleFields = popupFields?.(feature);
          if (visibleFields && visibleFields.length > 0) {
            Object.entries(feature.properties ?? {})
              .filter(([name]) => visibleFields.includes(name) && name !== 'name')
              .slice(0, 4)
              .forEach(([name, value]) => {
                const line = document.createElement('p');
                line.style.cssText = 'font-size: 11px; color: #475569; margin: 2px 0;';
                line.textContent = `${name}：${display(value).slice(0, 100)}`;
                popupContainer.appendChild(line);
              });
          }

          const btnRow = document.createElement('div');
          btnRow.style.cssText = 'display: flex; flex-wrap: wrap; gap: 6px; align-items: center; justify-content: flex-start;';

          // 引用到对话按钮
          const sendBtn = document.createElement('button');
          sendBtn.type = 'button';
          sendBtn.textContent = '引用到对话';
          sendBtn.style.cssText = 'padding: 3px 9px; font-size: 12px; border-radius: 6px; border: 1px solid #24221f; background: #24221f; color: #f6f3ec; cursor: pointer; transition: opacity 0.15s; font-weight: 500;';
          sendBtn.onmouseover = () => { sendBtn.style.opacity = '0.88'; };
          sendBtn.onmouseout = () => { sendBtn.style.opacity = '1'; };
          sendBtn.onclick = (e) => {
            e.stopPropagation();
            item.closePopup();
            if (onSendFeatureRef.current && key) {
              onSendFeatureRef.current(key);
            }
          };
          btnRow.appendChild(sendBtn);

          if (isAgriOrigin && agriPlotId && onOpenAgriPlotRef.current) {
            const agriBtn = document.createElement('button');
            agriBtn.type = 'button';
            agriBtn.textContent = '查看农事';
            agriBtn.style.cssText = 'padding: 3px 9px; font-size: 12px; border-radius: 6px; border: 1px solid #a7f3d0; background: #ecfdf5; color: #047857; cursor: pointer; font-weight: 500;';
            agriBtn.onclick = (e) => {
              e.stopPropagation();
              item.closePopup();
              onOpenAgriPlotRef.current?.(agriPlotId);
            };
            btnRow.appendChild(agriBtn);
          }

          // 缩放按钮
          const zoomBtn = document.createElement('button');
          zoomBtn.type = 'button';
          zoomBtn.textContent = '定位';
          zoomBtn.style.cssText = 'padding: 3px 9px; font-size: 12px; border-radius: 6px; border: 1px solid #ddd6c8; background: #fbfaf6; color: #1f1d1a; cursor: pointer; font-weight: 500;';
          zoomBtn.onclick = (e) => {
            e.stopPropagation();
            if (item instanceof L.Polyline || item instanceof L.Polygon) {
              const bounds = item.getBounds();
              if (bounds.isValid()) {
                map.fitBounds(bounds, { padding: [50, 50], maxZoom: 17 });
              }
            } else if (item instanceof L.CircleMarker || item instanceof L.Marker) {
              map.setView(item.getLatLng(), Math.max(map.getZoom(), 16));
            }
          };
          btnRow.appendChild(zoomBtn);

          if (onDeleteFeatureRef.current) {
            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.textContent = '删除';
            delBtn.style.cssText = 'padding: 3px 9px; font-size: 12px; border-radius: 6px; border: 1px solid #fecaca; background: #fef2f2; color: #b23a2c; cursor: pointer; font-weight: 500;';
            delBtn.onclick = (e) => {
              e.stopPropagation();
              item.closePopup();
              if (onDeleteFeatureRef.current && key) {
                onDeleteFeatureRef.current(key);
              }
            };
            btnRow.appendChild(delBtn);
          }

          popupContainer.appendChild(btnRow);
          item.bindPopup(popupContainer);
        }

        item.on('mouseover', () => {
          if (map) map.getContainer().style.cursor = 'pointer';
          if (deleteModeRef.current && item instanceof L.Path) {
            item.setStyle({ color: '#ef4444', fillColor: '#ef4444', fillOpacity: 0.45, weight: 3 });
          }
        });
        item.on('mouseout', () => {
          if (map) map.getContainer().style.cursor = '';
          if (deleteModeRef.current && item instanceof L.Path) {
            updateFeatureStylesRef.current();
          }
        });
        item.on('click', (event: L.LeafletMouseEvent) => {
          if (deleteModeRef.current) {
            L.DomEvent.stopPropagation(event);
            if (key && onDeleteFeatureRef.current) {
              onDeleteFeatureRef.current(key);
            }
            return;
          }
          if (modeRef.current === 'pan') {
            L.DomEvent.stopPropagation(event);
            const origin = (event as any).originalEvent as Event | undefined;
            if (origin && handledOriginEvents.current.has(origin)) return;
            if (origin) handledOriginEvents.current.add(origin);

            const isCtrl = isMultiSelectEvent(event);
            if (!fullCanvas && isCtrl) {
              item.closePopup();
              setTimeout(() => item.closePopup(), 0);
            }
            if (!selectedKeys) {
              setLocalSelectedKeys((prev) =>
                isCtrl ? (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]) : [key]
              );
            }
            if (onSelectFeatureRef.current) {
              onSelectFeatureRef.current(key, isCtrl);
            }
            setSelected(feature);
            setSelectedIndex(index);
            setSelectedKey(key);
            notifyChange({ selectedKey: key, selectedIndex: index, isMultiSelect: isCtrl });
          } else {
            map.closePopup();
            (map as L.Map & { captureDrawingPoint?: (event: L.LeafletMouseEvent) => void }).captureDrawingPoint?.(event);
          }
        });

        // Generous invisible hit buffer (radius 20) for point markers to prevent arrow cursor angle misses
        if (item instanceof L.CircleMarker) {
          const hitBuffer = L.circleMarker(item.getLatLng(), {
            radius: 20,
            opacity: 0,
            fillOpacity: 0,
            color: '#000',
            interactive: true,
          });
          hitBuffer.on('mouseover', () => {
            if (map) map.getContainer().style.cursor = 'pointer';
            if (deleteModeRef.current && item instanceof L.Path) {
              item.setStyle({ color: '#ef4444', fillColor: '#ef4444', fillOpacity: 0.45, weight: 3 });
            }
          });
          hitBuffer.on('mouseout', () => {
            if (map) map.getContainer().style.cursor = '';
            if (deleteModeRef.current && item instanceof L.Path) {
              updateFeatureStylesRef.current();
            }
          });
          hitBuffer.on('click', (event: L.LeafletMouseEvent) => {
            const isCtrl = isMultiSelectEvent(event);
            item.fire('click', event);
            if (!fullCanvas && !isCtrl && !deleteModeRef.current) {
              item.openPopup(event.latlng);
            }
          });
          if (initialState?.resultsVisible !== false) hitBuffer.addTo(map);
          hitBuffers.push(hitBuffer);
        }

        if (item instanceof L.Polyline && !(item instanceof L.Polygon)) {
          const hitBuffer = L.polyline(item.getLatLngs() as any, {
            weight: 18,
            opacity: 0,
            color: '#000',
            interactive: true,
          });
          hitBuffer.on('mouseover', () => {
            if (deleteModeRef.current && item instanceof L.Path) {
              item.setStyle({ color: '#ef4444', fillColor: '#ef4444', fillOpacity: 0.45, weight: 3 });
            }
          });
          hitBuffer.on('mouseout', () => {
            if (deleteModeRef.current && item instanceof L.Path) {
              updateFeatureStylesRef.current();
            }
          });
          hitBuffer.on('click', (event: L.LeafletMouseEvent) => {
            const isCtrl = isMultiSelectEvent(event);
            item.fire('click', event);
            if (!fullCanvas && !isCtrl && !deleteModeRef.current) {
              item.openPopup(event.latlng);
            }
          });
          if (initialState?.resultsVisible !== false) hitBuffer.addTo(map);
          hitBuffers.push(hitBuffer);
        }
      },
    });

    if (initialState?.resultsVisible !== false) layer.addTo(map);
    results.current = layer;

    // Position at bottomleft so it NEVER collides with the top-right MapFloatingToolbar!
    // In fullCanvas mode, Leaflet's native overlay control is omitted since toolbar manages layers
    const controls = fullCanvas
      ? null
      : L.control
          .layers(undefined, { 结果图层: layer, 临时选区: annotations.current! }, { position: 'bottomleft' })
          .addTo(map);

    setEntries(featureEntries);
    featureEntriesRef.current = featureEntries;
    updateFeatureStylesRef.current();
    const restored =
      featureKey && initialState?.selectedKey
        ? featureEntries.find((entry, index) => featureKey(entry.feature, index) === initialState.selectedKey)
        : featureEntries[initialState?.selectedIndex ?? -1];
    setSelected(restored?.feature ?? null);

    const bounds = layer.getBounds();
    if (!initialState?.center && !initialBounds && fitData && bounds.isValid()) {
      map.fitBounds(bounds, { padding: [24, 24], maxZoom: 17 });
    }

    const syncZoomLabels = () => {
      if (totalFeatureCount <= 40 || initialState?.resultsVisible === false) return;
      const show = map.getZoom() >= 15;
      labelMarkers.forEach((m) => {
        if (show && !map.hasLayer(m)) m.addTo(map);
        else if (!show && map.hasLayer(m)) m.remove();
      });
    };
    map.on('zoomend', syncZoomLabels);

    return () => {
      map.off('zoomend', syncZoomLabels);
      controls?.remove();
      hitBuffers.forEach((b) => b.remove());
      labelMarkers.forEach((m) => m.remove());
      layer.clearLayers();
      layer.remove();
      canvasRenderer?.remove();
      setEntries([]);
      featureEntriesRef.current = [];
      if (results.current === layer) results.current = null;
    };
  }, [map, geoJson, featureStyle, popupFields, featureKey, fullCanvas]);

  // Red highlight overlay for >1.0 m² confirmed parcel overlap conflicts
  useEffect(() => {
    if (!map || !overlapHighlights || !overlapHighlights.features?.length) return;
    const ovLayer = L.geoJSON(overlapHighlights, {
      style: {
        color: '#dc2626',
        fillColor: '#ef4444',
        weight: 3,
        fillOpacity: 0.48,
        dashArray: '4 3',
      },
      interactive: false,
    }).addTo(map);
    return () => {
      ovLayer.remove();
    };
  }, [map, overlapHighlights]);

  // Single-parcel live interactive SVG/DOM vertex editor (mounted ONLY for the 1 edited parcel)
  const editingParcelUid = editingParcel?.parcelUid ?? null;
  const editingVertices = editingParcel?.vertices ?? null;
  const editingSelectedIdx = editingParcel?.selectedVertexIdx ?? null;
  const editingHideHandles = Boolean(editingParcel?.hideHandles);

  useEffect(() => {
    if (!map || !editingParcelUid || !editingVertices || editingVertices.length < 3) return;
    const group = L.layerGroup().addTo(map);
    const verts = editingVertices;
    const liveCoords: [number, number][] = verts.map((v) => [v.coord[0], v.coord[1]]);
    const initialCrossing = isOpenRingSelfIntersecting(liveCoords);

    const poly = L.polygon(
      liveCoords.map((c) => [c[1], c[0]] as L.LatLngTuple),
      editingHideHandles
        ? {
            color: '#2d6a4f',
            fillColor: '#2d6a4f',
            weight: 2.5,
            fillOpacity: 0.12,
            dashArray: '6 4',
            interactive: false,
          }
        : {
            color: initialCrossing ? '#dc2626' : '#2d6a4f',
            fillColor: initialCrossing ? '#ef4444' : '#2d6a4f',
            weight: 2.5,
            fillOpacity: 0.16,
            dashArray: '6 4',
            interactive: false,
          },
    ).addTo(group);

    if (editingHideHandles) {
      return () => {
        group.clearLayers();
        group.remove();
      };
    }

    let rafId: number | null = null;
    const schedulePreview = (coords: [number, number][]) => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        rafId = null;
        editingParcelRef.current?.onLivePreview?.(coords);
      });
    };

    const syncPolyVisual = (coords: [number, number][]) => {
      poly.setLatLngs(coords.map((c) => [c[1], c[0]] as L.LatLngTuple));
      const crossing = isOpenRingSelfIntersecting(coords);
      poly.setStyle({
        color: crossing ? '#dc2626' : '#2d6a4f',
        fillColor: crossing ? '#ef4444' : '#2d6a4f',
      });
    };

    const isDense = verts.length > 80;
    const midMarkers: L.Marker[] = [];

    if (!isDense) {
      verts.forEach((v, idx) => {
        const next = verts[(idx + 1) % verts.length];
        const midLng = Number(((v.coord[0] + next.coord[0]) * 0.5).toFixed(7));
        const midLat = Number(((v.coord[1] + next.coord[1]) * 0.5).toFixed(7));
        const midIcon = L.divIcon({
          className: 'parcel-midpoint-handle',
          html: `<div title="拖拽拉出新顶点，或单击此处插入顶点" style="width:22px;height:22px;display:flex;align-items:center;justify-content:center;transform:translate(-50%,-50%);cursor:copy;"><span style="width:10px;height:10px;border-radius:50%;background:rgba(45,106,79,0.8);border:1.5px solid #ffffff;box-shadow:0 1px 3px rgba(0,0,0,0.3);display:block;"></span></div>`,
          iconSize: [0, 0],
          iconAnchor: [0, 0],
        });
        const midMarker = L.marker([midLat, midLng], {
          icon: midIcon,
          draggable: true,
          zIndexOffset: 1700,
        }).addTo(group);
        let midDragged = false;
        midMarker.on('dragstart', () => {
          midDragged = true;
        });
        midMarker.on('drag', () => {
          const ll = midMarker.getLatLng();
          const preview: [number, number][] = [
            ...liveCoords.slice(0, idx + 1),
            [ll.lng, ll.lat],
            ...liveCoords.slice(idx + 1),
          ];
          syncPolyVisual(preview);
          schedulePreview(preview);
        });
        midMarker.on('dragend', () => {
          const ll = midMarker.getLatLng();
          editingParcelRef.current?.onInsertVertex(idx, [Number(ll.lng.toFixed(7)), Number(ll.lat.toFixed(7))]);
        });
        midMarker.on('click', (ev: L.LeafletMouseEvent) => {
          L.DomEvent.stopPropagation(ev);
          if (!midDragged) {
            editingParcelRef.current?.onInsertVertex(idx, [midLng, midLat]);
          }
          midDragged = false;
        });
        midMarkers.push(midMarker);
      });
    }

    verts.forEach((v, idx) => {
      const isSelected = editingSelectedIdx === idx;
      const dotBg = isSelected ? '#b63b2e' : v.modified ? '#b45309' : '#ffffff';
      const dotBorder = isSelected ? '#ffffff' : v.modified ? '#ffffff' : '#2d6a4f';
      const dotSize = isSelected ? 14 : isDense ? 8 : 13;
      const dotBorderWidth = isDense && !isSelected ? 1.5 : 2.5;
      const dotRing = isSelected ? '0 0 0 2.5px rgba(182,59,46,0.45), 0 2px 6px rgba(0,0,0,0.35)' : '0 1px 3px rgba(0,0,0,0.3)';
      const handleIcon = L.divIcon({
        className: 'parcel-vertex-handle',
        html: `<div title="拖拽调整顶点；单击选中后按 Delete 删除；右键直接删除" style="width:${isDense ? 16 : 24}px;height:${isDense ? 16 : 24}px;display:flex;align-items:center;justify-content:center;transform:translate(-50%,-50%);cursor:grab;"><span style="width:${dotSize}px;height:${dotSize}px;border-radius:50%;background:${dotBg};border:${dotBorderWidth}px solid ${dotBorder};box-shadow:${dotRing};display:block;"></span></div>`,
        iconSize: [0, 0],
        iconAnchor: [0, 0],
      });
      const marker = L.marker([v.coord[1], v.coord[0]], {
        icon: handleIcon,
        draggable: true,
        zIndexOffset: isSelected ? 1900 : 1800,
      }).addTo(group);
      marker.on('drag', () => {
        const ll = marker.getLatLng();
        liveCoords[idx] = [ll.lng, ll.lat];
        const n = liveCoords.length;
        const nextPt = liveCoords[(idx + 1) % n];
        const prevIdx = (idx - 1 + n) % n;
        const prevPt = liveCoords[prevIdx];
        midMarkers[idx]?.setLatLng([(ll.lat + nextPt[1]) * 0.5, (ll.lng + nextPt[0]) * 0.5]);
        midMarkers[prevIdx]?.setLatLng([(prevPt[1] + ll.lat) * 0.5, (prevPt[0] + ll.lng) * 0.5]);
        syncPolyVisual(liveCoords);
        schedulePreview(liveCoords.slice());
      });
      marker.on('dragend', () => {
        const ll = marker.getLatLng();
        editingParcelRef.current?.onMoveVertex(idx, [Number(ll.lng.toFixed(7)), Number(ll.lat.toFixed(7))]);
      });
      const tryDelete = (ev: L.LeafletEvent) => {
        L.DomEvent.stopPropagation(ev as any);
        if (verts.length > 3) {
          editingParcelRef.current?.onDeleteVertex(idx);
        }
      };
      marker.on('contextmenu', tryDelete);
      marker.on('click', (ev: L.LeafletMouseEvent) => {
        L.DomEvent.stopPropagation(ev);
        if (ev.originalEvent?.altKey && verts.length > 3) {
          tryDelete(ev);
          return;
        }
        editingParcelRef.current?.onSelectVertex?.(idx);
      });
    });

    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      group.clearLayers();
      group.remove();
    };
  }, [map, editingParcelUid, editingVertices, editingSelectedIdx, editingHideHandles]);

  useEffect(() => {
    if (!map) return;
    const container = map.getContainer();
    if (deleteMode) {
      container.style.cursor = 'crosshair';
    } else {
      container.style.cursor = '';
    }
  }, [map, deleteMode]);

  useEffect(() => {
    if (!map) return;
    draft.current?.clearLayers();
    if (drawingVisible === false) return;
    const isPathCrossing = modeRef.current === 'path' && isPathSelfIntersecting(points);
    const isPolyCrossing = modeRef.current === 'polygon' && isPolygonSelfIntersecting(points);
    const strokeColor = isPathCrossing || isPolyCrossing ? '#ef4444' : '#ea6734';

    points.forEach((point) =>
      L.circleMarker([point[1], point[0]], {
        radius: 4.5,
        color: '#ffffff',
        fillColor: strokeColor,
        fillOpacity: 1,
        weight: 1.5,
      }).addTo(draft.current!)
    );
    if (mode === 'rectangle' && points.length >= 2) {
      const rectGeom = finishDrawing('rectangle', points);
      if (rectGeom?.type === 'Polygon') {
        const ringLatLng: L.LatLngTuple[] = rectGeom.coordinates[0].map((c) => [c[1], c[0]]);
        L.polygon(ringLatLng, {
          color: strokeColor,
          fillColor: '#38bdf8',
          fillOpacity: 0.22,
          dashArray: '5 4',
          weight: 2,
        }).addTo(draft.current!);
      }
    } else if (points.length > 1) {
      L.polyline(
        points.map((point) => [point[1], point[0]] as L.LatLngTuple),
        { color: strokeColor, dashArray: '5 4', weight: 2 }
      ).addTo(draft.current!);
    }
    return () => {
      draft.current?.clearLayers();
    };
  }, [map, mode, points, drawingVisible]);

  useEffect(() => {
    if (!map || !annotations.current) return;
    annotations.current.clearLayers();
    if (geometry && drawingVisible !== false) {
      L.geoJSON(geometry, {
        style: { color: '#f59e0b', weight: 2.5, fillColor: '#f59e0b', fillOpacity: 0.16 },
        pointToLayer: (_, location) =>
          L.circleMarker(location, {
            radius: 5,
            color: '#f59e0b',
            fillColor: '#f59e0b',
            fillOpacity: 0.85,
            weight: 2,
          }),
      }).addTo(annotations.current);
    }
    return () => {
      annotations.current?.clearLayers();
    };
  }, [map, geometry, drawingVisible]);

  if (fullCanvas) {
    return (
      <section
        className="relative h-full w-full overflow-hidden isolate"
        data-library="leaflet"
        data-library-version={L.version}
      >
        <div ref={host} className={className ?? "h-full w-full"} aria-label="GeoJSON结果地图" />
        {error && !onError && (
          <div className="pointer-events-auto absolute top-14 left-3 z-[950] max-w-[min(calc(100%-4.5rem),24rem)] rounded-xl bg-card/95 shadow-xl backdrop-blur">
            <ErrorNotice message={error} onClose={() => reportError(null)} />
          </div>
        )}
        <div ref={coordinatesRef} className="pointer-events-none absolute bottom-10 left-3 z-[400] rounded-md border border-border/70 bg-card/85 px-2 py-0.5 text-[11px] text-muted-foreground shadow-xs backdrop-blur tabular-nums select-none">
          WGS84
        </div>
        {/* Accessible hidden controls for compatibility with headless acceptance tests */}
        <div className="sr-only">
          <Select value={mode} onValueChange={(val) => changeMode(val as Mode, true)}>
            <SelectTrigger aria-label="地图模式"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="pan">浏览地图</SelectItem>
              <SelectItem value="point">标记点</SelectItem>
              <SelectItem value="rectangle">矩形选区</SelectItem>
              <SelectItem value="polygon">多边形选区</SelectItem>
              <SelectItem value="path">绘制路径</SelectItem>
            </SelectContent>
          </Select>
          <Button onClick={fit}>适合视图</Button>
          <Button disabled={points.length < minimum[mode]} onClick={finish}>完成绘制</Button>
          <Button onClick={clear}>清除临时选区</Button>
          <Button disabled={!geometry} onClick={() => {
            if (geometry) {
              const collection: FeatureCollection = { type: 'FeatureCollection', features: [{ type: 'Feature', properties: drawingProperties('临时选区', geometryApproximate.current), geometry }] };
              downloadBlob(new Blob([JSON.stringify(collection, null, 2)], { type: 'application/geo+json' }), 'selection.geojson');
            }
          }}>导出选区</Button>
        </div>
      </section>
    );
  }

  return (
    <section className="space-y-2" data-library="leaflet" data-library-version={L.version}>
      <ErrorNotice message={error} onClose={() => reportError(null)} />
      {readOnly ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-muted-foreground">
            WGS84 经纬度{basemap ? ` · 当前底图：${basemap.title}` : ''}
          </p>
          <Button size="sm" variant="outline" className="h-7 px-2.5 text-xs" onClick={fit}>适合视图</Button>
        </div>
      ) : (
        <>
          <p className="text-xs text-muted-foreground">
            WGS84 经纬度{basemap ? ` · 当前底图：${basemap.title}` : ''}
          </p>
          <div className="flex flex-wrap gap-2">
            <Select value={mode} onValueChange={(value) => changeMode(value as Mode, true)}>
              <SelectTrigger className="h-8 w-32 text-xs" aria-label="地图模式">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {([
                  ['pan', '浏览地图'],
                  ['point', '标记点'],
                  ['rectangle', '矩形选区'],
                  ['polygon', '多边形选区'],
                  ['path', '绘制路径'],
                ] as const).map(([id, label]) => (
                  <SelectItem key={id} value={id}>
                    {label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button size="sm" variant="outline" onClick={fit}>适合视图</Button>
            <Button size="sm" variant="outline" disabled={points.length < minimum[mode]} onClick={finish}>完成绘制</Button>
            <Button size="sm" variant="outline" onClick={clear}>清除临时选区</Button>
            <Button
              size="sm"
              variant="outline"
              disabled={!geometry}
              onClick={() => {
                if (geometry) {
                  const collection: FeatureCollection = {
                    type: 'FeatureCollection',
                    features: [{ type: 'Feature', properties: drawingProperties('临时选区', geometryApproximate.current), geometry }],
                  };
                  downloadBlob(new Blob([JSON.stringify(collection, null, 2)], { type: 'application/geo+json' }), 'selection.geojson');
                }
              }}
            >
              导出选区
            </Button>
          </div>
        </>
      )}
      {!readOnly && geometry && geometryApproximate.current && (
        <p className="text-xs text-muted-foreground">此选区来自高德底图，坐标为近似 WGS84。</p>
      )}
      <div className="relative w-full isolate">
        <div ref={host} className={className ?? "h-[400px] min-h-[320px] w-full rounded-lg border bg-muted"} aria-label="GeoJSON结果地图" />
        <div ref={coordinatesNonFullRef} className="pointer-events-none absolute bottom-3 left-1/2 -translate-x-1/2 z-[400] rounded-full bg-background/90 px-3 py-1 text-xs shadow-md border backdrop-blur text-foreground tabular-nums select-none">
          移动鼠标查看经纬度
        </div>
      </div>
      <p ref={srCoordinatesRef} className="sr-only tabular-nums">移动鼠标查看经纬度</p>
      {!readOnly && mode !== 'pan' && (
        <p role="status" className="text-xs text-muted-foreground">
          已标记 {points.length} 个点，至少 {minimum[mode]} 点可完成绘制。
        </p>
      )}
      {showProperties && (
        <section className="space-y-2" aria-label="要素属性">
          <h3 className="text-sm font-semibold">要素属性</h3>
          {selected ? (
            <dl className="grid grid-cols-[minmax(4rem,1fr)_3fr] gap-2 text-xs">
              {Object.entries(selected.properties ?? {}).slice(0, 50).map(([name, value]) => (
                <div key={name} className="contents">
                  <dt className="break-all text-muted-foreground">{name}</dt>
                  <dd className="whitespace-pre-wrap break-all">{display(value).slice(0, 1000)}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="text-xs text-muted-foreground">选择一个要素查看属性。</p>
          )}
        </section>
      )}
      {(!readOnly || entries.length > 0) && (
        <details className="rounded-lg border p-3" open={tableOpen} onToggle={(e) => setTableOpen(e.currentTarget.open)}>
          <summary className="cursor-pointer text-sm font-medium">要素表（{entries.length}）</summary>
          {tableOpen && <div className="mt-2 max-h-64 space-y-2 overflow-auto">
            {entries.map((entry, index) => (
              <div key={index} className="flex items-start gap-2 border-b pb-2 text-xs">
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    changeMode('pan', true);
                    setSelected(entry.feature);
                    setSelectedIndex(index);
                    const key = featureKey?.(entry.feature, index) ?? null;
                    setSelectedKey(key);
                    notifyChange({ selectedKey: key, selectedIndex: index });
                    const layer = entry.layer;
                    if (layer instanceof L.Polyline || layer instanceof L.FeatureGroup) map?.fitBounds(layer.getBounds(), { padding: [24, 24], maxZoom: 17 });
                    else if (layer instanceof L.CircleMarker || layer instanceof L.Marker) map?.setView(layer.getLatLng(), 17);
                    layer.openPopup();
                  }}
                >
                  {String(entry.feature.id ?? index + 1)}
                </Button>
                <span className="min-w-0 break-all">
                  {entry.feature.geometry?.type ?? '空几何'} · {JSON.stringify(entry.feature.properties ?? {}).slice(0, 300)}
                </span>
              </div>
            ))}
          </div>}
        </details>
      )}
    </section>
  );
}
