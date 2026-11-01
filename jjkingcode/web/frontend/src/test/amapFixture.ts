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
    constructor(readonly options: Record<string, unknown> = {}) {}
  }
  const sdk: AmapSdk = {
    Map: MapConstructor,
    Polygon: OverlayConstructor,
    Polyline: OverlayConstructor,
    CircleMarker: OverlayConstructor,
    Bounds: FakeBounds,
    Scale: class {},
    TileLayer: { Satellite: TileLayerConstructor, RoadNet: TileLayerConstructor },
  };
  return { sdk, maps, overlays };
}
