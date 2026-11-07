import type { Position } from 'geojson';
import type { AmapEvent, AmapInstance, AmapOverlay, AmapPoint, AmapSdk } from '@/lib/amapSdk';

export class FakeOverlay implements AmapOverlay {
  readonly options: Record<string, unknown>;
  private readonly handlers = new Map<string, Set<(event: AmapEvent) => void>>();

  constructor(options: Record<string, unknown> = {}) {
    this.options = { ...options };
  }

  on(event: string, handler: (event: AmapEvent) => void): void {
    const handlers = this.handlers.get(event) ?? new Set<(event: AmapEvent) => void>();
    handlers.add(handler);
    this.handlers.set(event, handlers);
  }

  off(event: string, handler?: (event: AmapEvent) => void): void {
    if (!handler) {
      this.handlers.delete(event);
      return;
    }
    const handlers = this.handlers.get(event);
    handlers?.delete(handler);
    if (handlers?.size === 0) this.handlers.delete(event);
  }

  setOptions(options: Record<string, unknown>): void {
    Object.assign(this.options, options);
  }

  setRadius(radius: number): void {
    this.options.radius = radius;
  }

  setPath(path: unknown): void {
    this.options.path = path;
  }

  setCenter(center: unknown): void {
    this.options.center = center;
  }

  show(): void {
    this.options.visible = true;
  }

  hide(): void {
    this.options.visible = false;
  }

  emit(event: string, payload: AmapEvent = {}): void {
    for (const handler of this.handlers.get(event) ?? []) handler(payload);
  }
}

function point(position: Position): AmapPoint {
  return { getLng: () => position[0], getLat: () => position[1] };
}

function asPosition(value: unknown): Position | undefined {
  if (!Array.isArray(value) || typeof value[0] !== 'number' || typeof value[1] !== 'number') return undefined;
  return [value[0], value[1]];
}

export class FakeBounds {
  constructor(readonly southWest: Position, readonly northEast: Position) {}

  getSouthWest(): AmapPoint { return point(this.southWest); }
  getNorthEast(): AmapPoint { return point(this.northEast); }
}

export class FakeMap implements AmapInstance {
  readonly added: AmapOverlay[] = [];
  readonly removed: AmapOverlay[] = [];
  readonly options: Record<string, unknown>;
  readonly host: HTMLElement;
  center: Position;
  zoom: number;
  destroyed = false;
  private readonly handlers = new Map<string, Set<(event: AmapEvent) => void>>();

  constructor(host: HTMLElement, options: Record<string, unknown>) {
    this.host = host;
    this.options = { ...options };
    this.center = asPosition(options.center) ?? [0, 0];
    this.zoom = typeof options.zoom === 'number' ? options.zoom : 10;
  }

  private assertAlive(): void {
    if (this.destroyed) throw new Error('地图已销毁');
  }

  on(event: string, handler: (event: AmapEvent) => void): void {
    const handlers = this.handlers.get(event) ?? new Set<(event: AmapEvent) => void>();
    handlers.add(handler);
    this.handlers.set(event, handlers);
  }

  off(event: string, handler?: (event: AmapEvent) => void): void {
    if (!handler) {
      this.handlers.delete(event);
      return;
    }
    const handlers = this.handlers.get(event);
    handlers?.delete(handler);
    if (handlers?.size === 0) this.handlers.delete(event);
  }

  emit(event: string, payload: AmapEvent = {}): void {
    for (const handler of this.handlers.get(event) ?? []) handler(payload);
  }

  add(overlays: AmapOverlay | AmapOverlay[]): void {
    this.assertAlive();
    this.added.push(...(Array.isArray(overlays) ? overlays : [overlays]));
  }

  remove(overlays: AmapOverlay | AmapOverlay[]): void {
    this.assertAlive();
    this.removed.push(...(Array.isArray(overlays) ? overlays : [overlays]));
  }

  getCenter(): AmapPoint { return point(this.center); }
  getZoom(): number { return this.zoom; }

  getBounds(): { getSouthWest(): AmapPoint; getNorthEast(): AmapPoint } {
    return new FakeBounds([this.center[0] - 0.01, this.center[1] - 0.01], [this.center[0] + 0.01, this.center[1] + 0.01]);
  }

  setZoomAndCenter(zoom: number, center: Position, _immediately?: boolean): void {
    this.zoom = zoom;
    this.center = [center[0], center[1]];
    this.emit('moveend');
    this.emit('zoomend');
  }

  setFitView(overlays: AmapOverlay[] = [], _immediately?: boolean, _padding?: number[], _maxZoom?: number): void {
    const candidate = overlays.map((overlay) => {
      const options = overlay instanceof FakeOverlay ? overlay.options : {};
      const direct = asPosition(options.center);
      if (direct) return direct;
      const path = options.path;
      return Array.isArray(path) ? asPosition(path[0]) : undefined;
    }).find((position): position is Position => position !== undefined);
    if (candidate) this.center = [candidate[0], candidate[1]];
    this.emit('moveend');
  }

  setStatus(_options: Record<string, boolean>): void {}

  setBounds(bounds: unknown, _immediately?: boolean, _padding?: number[], _maxZoom?: number): void {
    if (bounds instanceof FakeBounds) {
      this.center = [(bounds.southWest[0] + bounds.northEast[0]) / 2, (bounds.southWest[1] + bounds.northEast[1]) / 2];
      this.emit('moveend');
    }
  }

  lngLatToContainer(lnglat: AmapPoint | [number, number]): { x: number; y: number; getX(): number; getY(): number } {
    const lng = Array.isArray(lnglat) ? lnglat[0] : typeof lnglat.getLng === 'function' ? lnglat.getLng() : 0;
    const lat = Array.isArray(lnglat) ? lnglat[1] : typeof lnglat.getLat === 'function' ? lnglat.getLat() : 0;
    const x = Math.round((lng - this.center[0]) * 10000 + 400);
    const y = Math.round((this.center[1] - lat) * 10000 + 300);
    return { x, y, getX: () => x, getY: () => y };
  }

  lnglatToPixel(lnglat: AmapPoint | [number, number]): { x: number; y: number; getX(): number; getY(): number } {
    return this.lngLatToContainer(lnglat);
  }

  addControl(_control: unknown): void {}

  resize(): void { this.assertAlive(); }

  destroy(): void {
    this.destroyed = true;
    this.handlers.clear();
  }
}

export function createAmapFixture(): { sdk: AmapSdk; maps: FakeMap[]; overlays: FakeOverlay[] } {
  const maps: FakeMap[] = [];
  const overlays: FakeOverlay[] = [];
  class MapConstructor extends FakeMap {
    constructor(host: HTMLElement, options: Record<string, unknown>) {
      super(host, options);
      maps.push(this);
    }
  }
  class OverlayConstructor extends FakeOverlay {
    constructor(options: Record<string, unknown>) {
      super(options);
      overlays.push(this);
    }
  }
  class TileLayerConstructor {
    opacity = 1;
    zIndex = 110;
    map: unknown = null;
    visible = true;
    constructor(readonly options: Record<string, unknown> = {}) {
      if (typeof options.opacity === 'number') this.opacity = options.opacity;
      if (typeof options.zIndex === 'number') this.zIndex = options.zIndex;
    }
    setOpacity(opacity: number) { this.opacity = opacity; }
    setzIndex(zIndex: number) { this.zIndex = zIndex; }
    setMap(map: unknown) { this.map = map; }
    show() { this.visible = true; }
    hide() { this.visible = false; }
    static Satellite = class {};
    static RoadNet = class {};
  }
  class FakeLngLat implements AmapPoint {
    constructor(private readonly lng: number, private readonly lat: number) {}
    getLng(): number { return this.lng; }
    getLat(): number { return this.lat; }
  }
  const sdk: AmapSdk = {
    Map: MapConstructor,
    Polygon: OverlayConstructor,
    Polyline: OverlayConstructor,
    CircleMarker: OverlayConstructor,
    Bounds: FakeBounds,
    LngLat: FakeLngLat as any,
    Scale: class {},
    TileLayer: TileLayerConstructor as any,
  };
  return { sdk, maps, overlays };
}
