import Ajv2020 from 'ajv/dist/2020';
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
    Satellite: new () => unknown;
    RoadNet: new () => unknown;
  };
}

declare global { interface Window { AMap?: AmapSdk; _AMapSecurityConfig?: { serviceHost: string } } }
const validate = new Ajv2020({ strict: true }).compile<AmapLaunch>(schema);
export function parseAmapLaunch(value: unknown, sid: string, provider: string, revision: string): AmapLaunch {
  const expected = `/api/map-amap/${sid}/${provider}/${revision}/_AMapService`;
  if (!validate(value) || value.session_id !== sid || value.provider !== provider || value.revision !== revision || value.service_host !== expected) throw new Error('高德SDK授权响应归属、修订或代理地址不一致。');
  return value;
}

let loaded: { identity: string; promise: Promise<AmapSdk> } | null = null;
export function loadAmap(launch: AmapLaunch): Promise<AmapSdk> {
  const identity = JSON.stringify([launch.session_id, launch.revision, launch.public_key]);
  if (loaded) {
    if (loaded.identity !== identity) return Promise.reject(new Error('本页面高德SDK已绑定另一会话/Key/授权修订，不能安全热切换。请先导出未保存选区，再手动刷新页面并选择已授权底图；不会自动刷新或混用Key。'));
    if (window._AMapSecurityConfig) {
      window._AMapSecurityConfig.serviceHost = new URL(launch.service_host, window.location.origin).href;
    }
    return loaded.promise;
  }
  if (window.AMap || window._AMapSecurityConfig) return Promise.reject(new Error('页面已有未知来源的高德SDK配置，已拒绝覆盖；请保存草稿后刷新。'));
  const promise = new Promise<AmapSdk>((resolve, reject) => {
    const script = document.createElement('script');
    let settled = false;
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
      if (error) { script.remove(); reject(error); } else resolve(window.AMap!);
    };
    window._AMapSecurityConfig = { serviceHost: new URL(launch.service_host, window.location.origin).href };
    script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(launch.public_key)}&plugin=AMap.Scale`;
    script.async = true; script.referrerPolicy = 'origin'; script.dataset.amapOfficialSdk = 'true';
    script.onload = () => {
      if (!window.AMap || typeof window.AMap.Map !== 'function' || typeof window.AMap.Polygon !== 'function' || typeof window.AMap.CircleMarker !== 'function') finish(new Error('官方高德SDK未返回所需接口；不会换用裸瓦片。请保存草稿后刷新并手动重试。'));
      else finish();
    };
    script.onerror = () => finish(new Error('官方高德SDK加载失败；不会自动重试或换源，请保存草稿后刷新再试。'));
    const timeout = setTimeout(() => finish(new Error('官方高德SDK加载超时；本次不会创建地图，迟到回调失效。重试前请保存草稿并刷新页面。')), 15000);
    document.head.appendChild(script);
  });
  loaded = { identity, promise };
  return promise;
}
