import { compileLazy } from './ajv';
import type { AmapLaunch } from '@/generated/protocol';
import schema from '@/generated/amap-launch.schema.json';
import type { Position } from 'geojson';

export interface AmapPoint { getLng(): number; getLat(): number }
export interface AmapEvent { lnglat?: AmapPoint; originEvent?: Event }
export interface AmapOverlay {
  on(event: string, handler: (event: AmapEvent) => void): void;
  off(event: string, handler?: (event: AmapEvent) => void): void;
  setOptions(options: Record<string, unknown>): void;
  setRadius?(radius: number): void;
  setPath?(path: unknown): void;
  setCenter?(center: unknown): void;
  show?(): void;
  hide?(): void;
}
export interface AmapTileLayerInstance {
  setOpacity?(opacity: number): void;
  setzIndex?(zIndex: number): void;
  setMap?(map: AmapInstance | null): void;
  show?(): void;
  hide?(): void;
  destroy?(): void;
}
export interface AmapInstance {
  on(event: string, handler: (event: AmapEvent) => void): void;
  off(event: string, handler?: (event: AmapEvent) => void): void;
  add(overlays: AmapOverlay | AmapOverlay[] | unknown): void;
  remove(overlays: AmapOverlay | AmapOverlay[] | unknown): void;
  getCenter(): AmapPoint;
  getZoom(): number;
  getBounds(): { getSouthWest(): AmapPoint; getNorthEast(): AmapPoint };
  setZoomAndCenter(zoom: number, center: Position, immediately?: boolean): void;
  setFitView(overlays?: AmapOverlay[], immediately?: boolean, padding?: number[], maxZoom?: number): void;
  setStatus(options: Record<string, boolean>): void;
  setBounds(bounds: unknown, immediately?: boolean, padding?: number[]): void;
  addControl(control: unknown): void;
  destroy(): void;
}
export interface AmapSdk {
  Map: new (element: HTMLElement, options: Record<string, unknown>) => AmapInstance;
  CircleMarker: new (options: Record<string, unknown>) => AmapOverlay;
  Polyline: new (options: Record<string, unknown>) => AmapOverlay;
  Polygon: new (options: Record<string, unknown>) => AmapOverlay;
  Bounds: new (southWest: Position, northEast: Position) => unknown;
  LngLat?: new (lng: number, lat: number) => AmapPoint;
  Pixel?: new (x: number, y: number) => unknown;
  Scale?: new () => unknown;
  TileLayer: (new (options?: Record<string, unknown>) => AmapTileLayerInstance) & {
    Satellite: new (options?: Record<string, unknown>) => unknown;
    RoadNet: new (options?: Record<string, unknown>) => unknown;
  };
}

declare global { interface Window { AMap?: AmapSdk; _AMapSecurityConfig?: { serviceHost: string } } }
const validate = compileLazy<AmapLaunch>(schema);
export function parseAmapLaunch(value: unknown, sid: string, provider: string, revision: string): AmapLaunch {
  const expected = `/api/map-amap/${sid}/${provider}/${revision}/_AMapService`;
  if (!validate(value) || value.session_id !== sid || value.provider !== provider || value.revision !== revision || value.service_host !== expected) throw new Error('高德地图授权信息不匹配，请重试。');
  return value;
}

interface LoadedAmap {
  publicKey: string;
  loadedSessionId: string;
  launchKey: string;
  failed: boolean;
  promise: Promise<AmapSdk>;
  cancel?: () => void;
}

const AMAP_GLOBAL_KEY = /^(?:AMap[A-Za-z0-9_]*|_AMap[A-Za-z0-9_]*|Loca)$/;

let loaded: LoadedAmap | null = null;
let needsReload = false;
let loadEpoch = 0;

/** Mark the active AMap SDK to be torn down and reloaded on the next loadAmap call. */
export function markAmapNeedsReload(): void {
  if (loaded) needsReload = true;
}

/** Mark AMap for reload if the cleared/deleted session is the one that bootstrapped it. */
export function invalidateAmapSession(sessionId: string): void {
  if (loaded && loaded.loadedSessionId === sessionId) {
    needsReload = true;
  }
}

function teardownAmapSdk(): void {
  loadEpoch += 1;
  loaded?.cancel?.();
  if (typeof document !== 'undefined') {
    document.querySelectorAll('script').forEach((node) => {
      if (
        node.dataset.amapOfficialSdk !== undefined ||
        node.src.includes('webapi.amap.com/maps') ||
        node.src.includes('/_AMapService/')
      ) {
        node.remove();
      }
    });
  }
  if (typeof window !== 'undefined') {
    delete window.AMap;
    delete window._AMapSecurityConfig;
    for (const key of Object.keys(window)) {
      if (AMAP_GLOBAL_KEY.test(key)) {
        try {
          delete (window as unknown as Record<string, unknown>)[key];
        } catch {
          (window as unknown as Record<string, unknown>)[key] = undefined;
        }
      }
    }
  }
  loaded = null;
  needsReload = false;
}

export function loadAmap(launch: AmapLaunch): Promise<AmapSdk> {
  const launchKey = JSON.stringify([launch.session_id, launch.revision, launch.public_key]);
  const serviceHost = new URL(launch.service_host, window.location.origin).href;
  if (loaded) {
    if (!needsReload && !loaded.failed && loaded.publicKey === launch.public_key) {
      if (window._AMapSecurityConfig) {
        window._AMapSecurityConfig.serviceHost = serviceHost;
      } else {
        window._AMapSecurityConfig = { serviceHost };
      }
      return loaded.promise;
    }
    if (!needsReload && loaded.failed && loaded.launchKey === launchKey) {
      return loaded.promise;
    }
    teardownAmapSdk();
  }
  if (window.AMap || window._AMapSecurityConfig) return Promise.reject(new Error('页面中已有未知来源的高德地图配置，请保存草稿后刷新页面。'));
  const myEpoch = ++loadEpoch;
  let settled = false;
  let failed = false;
  let cancelLoad: (() => void) | undefined;
  let entryRef: LoadedAmap | null = null;
  const promise = new Promise<AmapSdk>((resolve, reject) => {
    const script = document.createElement('script');
    const originalAlert = typeof window !== 'undefined' ? window.alert : undefined;
    if (typeof window !== 'undefined') {
      window.alert = function (message?: unknown) {
        if (typeof message === 'string' && message.includes('_AMapService')) {
          console.warn('<AMap JSAPI> ' + message);
          return;
        }
        if (originalAlert) originalAlert.apply(this, arguments as any);
      };
    }
    const finish = (error?: Error) => {
      if (settled) return; settled = true; clearTimeout(timeout); script.onload = null; script.onerror = null;
      if (typeof window !== 'undefined' && originalAlert) window.alert = originalAlert;
      if (entryRef) entryRef.cancel = undefined;
      if (error) {
        script.remove();
        failed = true;
        if (entryRef) entryRef.failed = true;
        if (loadEpoch === myEpoch && typeof window !== 'undefined') {
          delete window._AMapSecurityConfig;
        }
        reject(error);
      } else if (loadEpoch !== myEpoch) {
        script.remove();
        failed = true;
        if (entryRef) entryRef.failed = true;
        reject(new Error('高德地图配置已更新，正在重新加载。'));
      } else {
        resolve(window.AMap!);
      }
    };
    cancelLoad = () => finish(new Error('高德地图配置已更新，正在重新加载。'));
    window._AMapSecurityConfig = { serviceHost };
    script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(launch.public_key)}&plugin=AMap.Scale`;
    script.async = true; script.referrerPolicy = 'origin'; script.dataset.amapOfficialSdk = 'true';
    script.onload = () => {
      if (!window.AMap || typeof window.AMap.Map !== 'function' || typeof window.AMap.Polygon !== 'function' || typeof window.AMap.CircleMarker !== 'function') finish(new Error('高德地图组件未加载完整，请刷新页面后重试。'));
      else finish();
    };
    script.onerror = () => finish(new Error('高德地图加载失败，请检查网络并刷新重试。'));
    const timeout = setTimeout(() => finish(new Error('高德地图加载超时，请刷新页面后重试。')), 15000);
    document.head.appendChild(script);
  });
  entryRef = {
    publicKey: launch.public_key,
    loadedSessionId: launch.session_id,
    launchKey,
    failed,
    promise,
    cancel: settled ? undefined : cancelLoad,
  };
  loaded = entryRef;
  return promise;
}
