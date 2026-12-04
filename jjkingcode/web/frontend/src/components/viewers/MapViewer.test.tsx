import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { FeatureCollection } from 'geojson';
import * as L from 'leaflet';
import { useChatStore } from '@/store/useChatStore';
import * as mapTiles from '@/lib/mapTiles';
import { LeafletMapViewer as MapViewer } from './LeafletMapViewer';

const data: FeatureCollection = {
  type: 'FeatureCollection',
  features: [
    {
      type: 'Feature',
      properties: { name: '测试地块' },
      geometry: { type: 'Point', coordinates: [116.404, 39.915] },
    },
  ],
};

// In jsdom without native canvas, prevent Leaflet Canvas from throwing on clearRect/save
(L.Canvas.prototype as any)._redraw = () => {};

describe('MapViewer Leaflet lifecycle and memory safety', () => {
  beforeEach(() => {
    useChatStore.setState({ userId: 1, activeSessionId: 's1', identityVersion: 1, navigationVersion: 1 });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('preserves the geographic center and records new bounds when its layout resizes', () => {
    let height = 480;
    const callbacks: ResizeObserverCallback[] = [];
    const OriginalObserver = globalThis.ResizeObserver;
    globalThis.ResizeObserver = class implements ResizeObserver {
      constructor(callback: ResizeObserverCallback) { callbacks.push(callback); }
      observe() {}
      unobserve() {}
      disconnect() {}
    };
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(640);
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(() => height);
    const setView = vi.spyOn(L.Map.prototype, 'setView');
    const changed = vi.fn();
    const empty: FeatureCollection = { type: 'FeatureCollection', features: [] };
    const view = render(<MapViewer geoJson={empty} fitData={false} onStateChange={changed}
      initialState={{ center: [39.915, 116.404], zoom: 14 }} />);
    try {
      const map = setView.mock.contexts[0] as L.Map;
      const before = map.getCenter();
      act(() => { height = 720; callbacks[0]([], {} as ResizeObserver); });
      expect(map.getCenter().lat).toBeCloseTo(before.lat, 8);
      expect(map.getCenter().lng).toBeCloseTo(before.lng, 8);
      const extent = map.getBounds();
      expect(changed.mock.calls.at(-1)?.[0].bounds).toEqual([
        Number(extent.getWest().toFixed(5)), Number(extent.getSouth().toFixed(5)),
        Number(extent.getEast().toFixed(5)), Number(extent.getNorth().toFixed(5)),
      ]);
    } finally { view.unmount(); globalThis.ResizeObserver = OriginalObserver; }
  });

  it('renders untrusted location descriptions and addresses as literal popup text', () => {
    const description = '<img src=x onerror="alert(1)">试验田';
    const address = '<svg onload="alert(2)"> & 北区';
    const empty: FeatureCollection = { type: 'FeatureCollection', features: [] };
    const view = render(<MapViewer geoJson={empty} fitData={false}
      location={{ source: 'nominatim', description, address, latitude: 30, longitude: 120, accuracyM: null }} />);
    try {
      const popup = view.container.querySelector('.leaflet-popup-content');
      expect(popup).not.toBeNull();
      expect(popup?.textContent).toBe(description + address);
      expect(popup?.querySelector('img,svg,script,iframe')).toBeNull();
    } finally { view.unmount(); }
  });

  it('mounts and cleans up Leaflet map instance and listeners without throwing', () => {
    const offSpy = vi.spyOn(L.Map.prototype, 'off');
    const removeSpy = vi.spyOn(L.Map.prototype, 'remove');

    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        initialState={{ center: [39.915, 116.404], zoom: 14 }}
      />
    );
    expect(view.container.querySelector('[data-library="leaflet"]')).not.toBeNull();
    view.unmount();

    expect(offSpy).toHaveBeenCalled();
    expect(removeSpy).toHaveBeenCalled();
  });

  it('unregisters all event listeners including mousemove, mouseout, popupopen on unmount', () => {
    const removedEvents: string[] = [];
    const originalOff = L.Map.prototype.off;

    vi.spyOn(L.Map.prototype, 'off').mockImplementation(function (this: any, types?: any, fn?: any) {
      if (typeof types === 'string') {
        removedEvents.push(types);
      } else if (!types) {
        removedEvents.push('*all*');
      }
      return originalOff.apply(this, arguments as any);
    });

    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        initialState={{ center: [39.915, 116.404], zoom: 14, mode: 'polygon', points: [[116.404, 39.915], [116.405, 39.916]] }}
      />
    );

    view.unmount();

    // Check that mousemove, mouseout, popupopen are explicitly unregistered
    expect(removedEvents.some((ev) => ev.includes('mousemove')) || removedEvents.includes('*all*')).toBe(true);
    expect(removedEvents.some((ev) => ev.includes('mouseout')) || removedEvents.includes('*all*')).toBe(true);
    expect(removedEvents.some((ev) => ev.includes('popupopen')) || removedEvents.includes('*all*')).toBe(true);
  });

  it('cancels pending animation frame on mouseout and unmount', () => {
    const cancelRafSpy = vi.spyOn(window, 'cancelAnimationFrame');

    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        initialState={{ center: [39.915, 116.404], zoom: 14, mode: 'polygon', points: [[116.404, 39.915], [116.405, 39.916]] }}
      />
    );

    const mapEl = view.container.querySelector('[aria-label="GeoJSON结果地图"]');
    expect(mapEl).not.toBeNull();

    // Simulate mouse move to trigger RAF scheduling
    fireEvent.mouseMove(mapEl!, { clientX: 100, clientY: 100 });
    // Simulate mouse out
    fireEvent.mouseOut(mapEl!);

    view.unmount();
    expect(cancelRafSpy).toHaveBeenCalled();
  });

  it('detects ctrl/cmd key and notifies onSelectFeature on layer click', () => {
    const onSelect = vi.fn();
    let capturedLayer: L.GeoJSON | null = null;
    const origAddLayer = L.Map.prototype.addLayer;
    vi.spyOn(L.Map.prototype, 'addLayer').mockImplementation(function (this: any, layer: any) {
      if (layer instanceof L.GeoJSON) {
        capturedLayer = layer;
      }
      return origAddLayer.call(this, layer);
    });

    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        fitData={false}
        initialState={{ center: [39.915, 116.404], zoom: 14 }}
        onSelectFeature={onSelect}
        featureKey={() => 'feat-test-1'}
      />
    );

    expect(capturedLayer).not.toBeNull();
    const sublayers = (capturedLayer as unknown as L.GeoJSON).getLayers();
    expect(sublayers.length).toBeGreaterThan(0);

    // Regular click without Ctrl
    (sublayers[0] as L.Path).fire('click', { originalEvent: new MouseEvent('click') } as unknown as L.LeafletMouseEvent);
    expect(onSelect).toHaveBeenCalledWith('feat-test-1', false);

    // Ctrl + Click
    (sublayers[0] as L.Path).fire('click', { originalEvent: new MouseEvent('click', { ctrlKey: true }) } as unknown as L.LeafletMouseEvent);
    expect(onSelect).toHaveBeenCalledWith('feat-test-1', true);

    // Child element blur must not wipe held Ctrl modifier
    const childInput = document.createElement('input');
    document.body.appendChild(childInput);
    try {
      act(() => {
        window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Control', ctrlKey: true }));
        childInput.dispatchEvent(new FocusEvent('blur', { bubbles: false }));
      });
      (sublayers[0] as L.Path).fire('click', {} as unknown as L.LeafletMouseEvent);
      expect(onSelect).toHaveBeenLastCalledWith('feat-test-1', true);
    } finally {
      childInput.remove();
      window.dispatchEvent(new KeyboardEvent('keyup', { key: 'Control', ctrlKey: false }));
    }

    view.unmount();
  });

  it('renders Leaflet rectangle live preview and 2-point draft polygon instead of diagonal polyline', async () => {
    const addedToFeatureGroups: L.Layer[] = [];
    const origFgAddLayer = L.FeatureGroup.prototype.addLayer;
    vi.spyOn(L.FeatureGroup.prototype, 'addLayer').mockImplementation(function (this: L.FeatureGroup, layer: L.Layer) {
      addedToFeatureGroups.push(layer);
      return origFgAddLayer.call(this, layer);
    });
    const setView = vi.spyOn(L.Map.prototype, 'setView');
    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        fitData={false}
        initialState={{ center: [39.915, 116.404], zoom: 14, mode: 'rectangle', points: [[116.404, 39.915]] }}
      />
    );
    try {
      const map = setView.mock.contexts[0] as L.Map;
      const rafCallbacks: FrameRequestCallback[] = [];
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
        rafCallbacks.push(cb);
        return rafCallbacks.length;
      });
      map.fire('mousemove', { latlng: L.latLng(39.92, 116.41) } as unknown as L.LeafletMouseEvent);
      act(() => { rafCallbacks.forEach((cb) => cb(performance.now())); });

      const liveRectPolys = addedToFeatureGroups.filter((layer) => layer instanceof L.Polygon);
      expect(liveRectPolys.length).toBeGreaterThan(0);

      // Click second corner -> draft overlay renders L.Polygon (4 corners) instead of diagonal L.Polyline
      addedToFeatureGroups.length = 0;
      act(() => {
        map.fire('click', {
          latlng: L.latLng(39.92, 116.41),
          originalEvent: new MouseEvent('click'),
        } as unknown as L.LeafletMouseEvent);
      });
      const draftPolys = addedToFeatureGroups.filter((layer) => layer instanceof L.Polygon);
      const draftPolylines = addedToFeatureGroups.filter(
        (layer) => layer instanceof L.Polyline && !(layer instanceof L.Polygon)
      );
      expect(draftPolys.length).toBeGreaterThan(0);
      expect(draftPolylines).toHaveLength(0);
    } finally {
      view.unmount();
    }
  });

  it('renders escaped centroid name label on Leaflet polygon and styles agri_plot features', () => {
    const labeledFc: FeatureCollection = {
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        properties: { name: '<script>x</script>东1号田', origin: 'agri_plot', computed_area_mu: 8.5 },
        geometry: { type: 'Polygon', coordinates: [[[116.404, 39.915], [116.405, 39.915], [116.405, 39.916], [116.404, 39.916], [116.404, 39.915]]] },
      }],
    };
    const view = render(
      <MapViewer
        geoJson={labeledFc}
        sessionId="s1"
        fullCanvas={true}
        fitData={false}
        initialState={{ center: [39.9155, 116.4045], zoom: 14 }}
      />
    );
    try {
      const labelEl = view.container.querySelector('.map-polygon-centroid-label');
      expect(labelEl).not.toBeNull();
      expect(labelEl?.textContent).toBe('<script>x</script>东1号田 · 8.5亩');
      expect(labelEl?.querySelector('script')).toBeNull();
    } finally {
      view.unmount();
    }
  });

  it('clears selection on empty map click and omits duplicate Leaflet card popup in fullCanvas mode', () => {
    const onSelect = vi.fn();
    const onClear = vi.fn();
    let capturedLayer: L.GeoJSON | null = null;
    const origAddLayer = L.Map.prototype.addLayer;
    vi.spyOn(L.Map.prototype, 'addLayer').mockImplementation(function (this: any, layer: any) {
      if (layer instanceof L.GeoJSON) {
        capturedLayer = layer;
      }
      return origAddLayer.call(this, layer);
    });
    const setView = vi.spyOn(L.Map.prototype, 'setView');

    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        fitData={false}
        initialState={{ center: [39.915, 116.404], zoom: 14 }}
        onSelectFeature={onSelect}
        onClearSelection={onClear}
        featureKey={() => 'feat-1'}
      />
    );
    try {
      const map = setView.mock.contexts[0] as L.Map;
      const sublayers = (capturedLayer as unknown as L.GeoJSON).getLayers();
      // Full-canvas mode uses the unified bottom action bar instead of a redundant Leaflet popup
      expect((sublayers[0] as L.Layer).getPopup()).toBeUndefined();

      const featureClickEvent = new MouseEvent('click');
      (sublayers[0] as L.Path).fire('click', { originalEvent: featureClickEvent } as unknown as L.LeafletMouseEvent);
      expect(onSelect).toHaveBeenCalledWith('feat-1', false);
      expect(onClear).not.toHaveBeenCalled();

      // Clicking empty map area clears selection
      map.fire('click', {
        latlng: L.latLng(39.92, 116.42),
        originalEvent: new MouseEvent('click'),
      } as unknown as L.LeafletMouseEvent);
      expect(onClear).toHaveBeenCalledTimes(1);
    } finally {
      view.unmount();
    }
  });

  it('updates raster opacity in-place via setOpacity without tearing down TileLayer', () => {
    const setOpacitySpy = vi.spyOn(L.TileLayer.prototype, 'setOpacity');
    const removeSpy = vi.spyOn(L.TileLayer.prototype, 'remove');
    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        fitData={false}
        initialState={{ center: [39.915, 116.404], zoom: 14 }}
        rasterLayers={[{ id: 'r1', url: '/api/projects/p1/raster-tiles/{z}/{x}/{y}.png?mode=rgb', opacity: 1, zIndex: 300 }]}
      />
    );
    try {
      expect(removeSpy).not.toHaveBeenCalled();
      view.rerender(
        <MapViewer
          geoJson={data}
          sessionId="s1"
          fullCanvas={true}
          fitData={false}
          initialState={{ center: [39.915, 116.404], zoom: 14 }}
          rasterLayers={[{ id: 'r1', url: '/api/projects/p1/raster-tiles/{z}/{x}/{y}.png?mode=rgb', opacity: 0.35, zIndex: 300 }]}
        />
      );
      expect(setOpacitySpy).toHaveBeenCalledWith(0.35);
      expect(removeSpy).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  });

  it('renders a floating dismissible alert in fullCanvas mode when basemap tile loading fails without onError', () => {
    let reportTileError: ((message: string) => void) | null = null;
    vi.spyOn(mapTiles, 'attachBasemap').mockImplementation((_map, _sid, _selection, onError) => {
      reportTileError = onError;
      return () => {};
    });
    const view = render(
      <MapViewer
        geoJson={data}
        sessionId="s1"
        fullCanvas={true}
        fitData={false}
        initialState={{ center: [39.915, 116.404], zoom: 14 }}
        basemap={{
          provider: 'esri-imagery',
          title: 'Esri 卫星影像',
          renderer: 'leaflet',
          implemented: true,
          attribution: 'Esri',
          terms_url: 'https://www.esri.com/',
          max_zoom: 18,
          layers: ['map'],
          requires_key: false,
          key_configured: true,
          security_key_configured: true,
          enabled: true,
          status: 'ready_unverified',
          message: '已就绪',
          revision: 'a'.repeat(32),
          expires_at: Date.now() / 1000 + 3600,
          contact: '',
          network_consent: true,
          license_confirmed: true,
          public_web_key_allowed: false,
        }}
      />
    );
    try {
      expect(reportTileError).not.toBeNull();
      act(() => {
        reportTileError?.('地图服务连接失败，未自动换源或重试');
      });
      const alert = screen.getByRole('alert');
      expect(alert.textContent).toContain('地图服务连接失败，未自动换源或重试');
      fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
      expect(screen.queryByRole('alert')).toBeNull();
    } finally {
      view.unmount();
    }
  });
});
