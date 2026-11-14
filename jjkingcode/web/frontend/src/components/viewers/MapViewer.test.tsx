import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render } from '@testing-library/react';
import type { FeatureCollection } from 'geojson';
import * as L from 'leaflet';
import { useChatStore } from '@/store/useChatStore';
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

    view.unmount();
  });
});
