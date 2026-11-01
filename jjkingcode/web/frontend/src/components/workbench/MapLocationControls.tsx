import { useCallback, useEffect, useRef, useState } from 'react';
import type { MapSearchPlace, MapSearchRequest, MapSearchResult } from '@/generated/protocol';
import type { MapLocation } from '@/types/map';
import { apiRequest } from '@/lib/api';
import { parseSearchInfo, parseSearchResult } from '@/lib/mapSearch';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useChatStore } from '@/store/useChatStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ErrorNotice } from '@/components/Feedback';

export function MapLocationControls({ sid, online, location, onLocate }: {
  sid: string; online: boolean; location?: MapLocation | null; onLocate: (value: MapLocation) => void;
}) {
  const identity = useChatStore((state) => state.identityVersion), navigation = useChatStore((state) => state.navigationVersion);
  const parse = useCallback((value: unknown) => parseSearchInfo(value, sid), [sid]);
  const info = useOwnedQuery(`/api/map-search/${encodeURIComponent(sid)}`, { parse });
  const [query, setQuery] = useState(''), [contact, setContact] = useState('');
  const [network, setNetwork] = useState(false), [license, setLicense] = useState(false), [deviceConsent, setDeviceConsent] = useState(false);
  const [result, setResult] = useState<MapSearchResult | null>(null), [device, setDevice] = useState<MapLocation | null>(null);
  const [busy, setBusy] = useState<'search' | 'device' | null>(null), [error, setError] = useState<string | null>(null);
  const generation = useRef(0), alive = useRef(true), abort = useRef<AbortController | null>(null), timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cancel = () => {
    ++generation.current; abort.current?.abort(); abort.current = null;
    if (timer.current !== null) clearTimeout(timer.current); timer.current = null; setBusy(null);
  };
  useEffect(() => {
    alive.current = true;
    setQuery(''); setContact(''); setNetwork(false); setLicense(false); setDeviceConsent(false); setResult(null); setDevice(null); setError(null); setBusy(null);
    return () => {
      alive.current = false; ++generation.current; abort.current?.abort(); abort.current = null;
      if (timer.current !== null) clearTimeout(timer.current); timer.current = null;
    };
  }, [sid, identity, navigation]);
  const current = (ticket: number) => {
    const chat = useChatStore.getState();
    return alive.current && ticket === generation.current && chat.identityVersion === identity && chat.navigationVersion === navigation && chat.activeSessionId === sid;
  };
  const search = async () => {
    if (busy || !network || !license || !info.data?.enabled || !query.trim() || !contact.trim()) return;
    cancel(); const ticket = generation.current, controller = new AbortController(); abort.current = controller;
    setBusy('search'); setError(null); setResult(null);
    const body: MapSearchRequest = { query: query.trim(), contact: contact.trim(), service_host: info.data.service_host, network_consent: true, license_confirmed: true };
    try {
      const value = parseSearchResult(await apiRequest(`/api/map-search/${encodeURIComponent(sid)}`, { method: 'POST', signal: controller.signal, body: JSON.stringify(body) }), sid, body.service_host);
      if (current(ticket)) setResult(value);
    } catch (cause) { if (current(ticket)) setError(cause instanceof Error ? cause.message : '搜索未完成，不会自动重试。'); }
    finally { if (current(ticket)) { setBusy(null); abort.current = null; } }
  };
  const locateDevice = () => {
    if (busy || !deviceConsent) return;
    setError(null); setDevice(null);
    if (!window.isSecureContext || !navigator.geolocation) { setError('当前浏览器或非安全上下文不支持设备定位；可使用本地坐标定位。'); return; }
    cancel(); const ticket = generation.current; setBusy('device');
    const finish = () => { if (timer.current !== null) clearTimeout(timer.current); timer.current = null; setBusy(null); };
    timer.current = setTimeout(() => {
      if (current(ticket)) { ++generation.current; finish(); setError('设备定位超时，迟到结果将丢弃；不会自动重试。'); }
    }, 11000);
    try {
      navigator.geolocation.getCurrentPosition((position) => {
        if (!current(ticket)) return;
        ++generation.current; finish();
        const { latitude, longitude, accuracy } = position.coords;
        if (![latitude, longitude, accuracy].every(Number.isFinite) || Math.abs(latitude) > 90 || Math.abs(longitude) > 180 || accuracy < 0) { setError('设备返回的位置或精度无效，未采用。'); return; }
        setDevice({ source: 'device', description: '浏览器设备定位（WGS84，近似位置，非测绘保证）', latitude, longitude, accuracyM: accuracy });
      }, (cause) => {
        if (!current(ticket)) return;
        ++generation.current; finish();
        setError(cause.code === 1 ? '设备定位权限被拒绝；不会重试或更换定位方式。' : cause.code === 3 ? '设备定位超时；不会自动重试。' : '设备位置不可用；可使用本地坐标定位。');
      }, { enableHighAccuracy: false, timeout: 10000, maximumAge: 0 });
    } catch { if (current(ticket)) { ++generation.current; finish(); setError('浏览器未能启动设备定位；不会自动重试。'); } }
  };
  const choose = (place: MapSearchPlace) => onLocate({ source: 'nominatim', description: `地名搜索（${result!.service_host}）：${place.name}`, latitude: place.latitude, longitude: place.longitude, accuracyM: null });
  return <section className="space-y-2 rounded-lg border p-3 text-xs" aria-label="地点搜索与设备定位">
    {location && <p role="status" className="break-words">最近定位来源：{location.description}；经度 {location.longitude}，纬度 {location.latitude}{location.accuracyM !== null ? `；设备报告精度约 ${location.accuracyM} 米（不是保证误差）` : '；精度未知'}。</p>}
    <details className="space-y-3"><summary className="cursor-pointer font-medium">地点搜索与设备定位（均须主动操作）</summary>
      <p className="text-muted-foreground">坐标为WGS84。搜索/定位不会添加图层、选择要素、发送消息或启动Agent。{online ? '当前在线底图已启用：使用结果移动视口会把该位置的瓦片坐标交给底图服务。' : '当前无在线底图；使用结果只移动本地视口。'}</p>
      <ErrorNotice message={error ?? info.error} />
      <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); void search(); }}>
        <p className="font-medium">地名搜索（Nominatim兼容服务）</p>
        <p className="break-all text-muted-foreground">请求对象：{info.data?.service_host || '未启用'}；只在点击提交时外发查询和服务联系信息，不附带视口/设备坐标。不提交私人住址、个人或保密信息，不提供自动补全。全应用最多1请求/秒，失败不自动重试。</p>
        <Input aria-label="搜索地名" placeholder="输入公开地名（2至200字符）" minLength={2} maxLength={200} value={query} disabled={!!busy} onChange={(event) => { setQuery(event.target.value); setResult(null); }} />
        <Input aria-label="地名服务联系信息" placeholder="自有https://网址或mailto:邮箱（会外发）" maxLength={200} value={contact} disabled={!!busy} onChange={(event) => setContact(event.target.value)} />
        <label className="flex items-start gap-2"><input type="checkbox" checked={network} disabled={!!busy} onChange={(event) => setNetwork(event.target.checked)} />我同意将手动提交的地名与联系信息交给上述搜索服务，不含个人或保密信息。</label>
        <label className="flex items-start gap-2"><input type="checkbox" checked={license} disabled={!!busy} onChange={(event) => setLicense(event.target.checked)} />我已核对搜索服务规则与使用资格，并知悉配额或费用。</label>
        <Button size="sm" type="submit" variant="outline" disabled={!!busy || !network || !license || !info.data?.enabled || query.trim().length < 2 || !contact.trim()}>{busy === 'search' ? '查询中…' : '提交地名搜索'}</Button>
      </form>
      {result && <div className="space-y-2" aria-label="地名搜索结果"><p role="status">{result.results.length ? `${result.results.length}个结果，请明确选择；${result.cached ? '来自本会话缓存' : '来自所选服务'}` : '未找到地名，不会猜测或自动换源。'}</p>
        {result.results.map((place, index) => <div key={index} className="space-y-1 rounded border p-2"><p className="break-words">{place.name}</p><p>经度 {place.longitude}，纬度 {place.latitude}；位置精度未知</p><Button size="sm" variant="outline" disabled={!!busy} onClick={() => choose(place)}>定位到结果 {index + 1}</Button></div>)}
      </div>}
      <p className="text-muted-foreground">© OpenStreetMap contributors · <a className="underline" href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">ODbL与署名</a> · <a className="underline" href="https://operations.osmfoundation.org/policies/nominatim/" target="_blank" rel="noopener noreferrer">公共Nominatim使用政策</a></p>
      <div className="space-y-2 border-t pt-3">
        <p className="font-medium">主动设备定位</p><p className="text-muted-foreground">浏览器可能将网络/设备信息交给其定位服务，且会请求位置权限；不会自动调用。位置先仅供本地核对，点击使用后才移动地图，不是测绘坐标保证。</p>
        <label className="flex items-start gap-2"><input type="checkbox" checked={deviceConsent} disabled={!!busy} onChange={(event) => { setDeviceConsent(event.target.checked); setDevice(null); }} />我同意主动请求浏览器定位，并知悉浏览器定位服务的数据共享。</label>
        <Button size="sm" variant="outline" disabled={!!busy || !deviceConsent} onClick={locateDevice}>{busy === 'device' ? '等待设备定位…' : '请求设备位置'}</Button>
        {device && <div className="space-y-2" aria-label="设备位置核对"><p>设备近似位置：经度 {device.longitude}，纬度 {device.latitude}；设备报告精度约 {device.accuracyM} 米（不是保证误差）。</p><Button size="sm" variant="outline" disabled={!!busy} onClick={() => onLocate(device)}>使用此设备位置定位</Button></div>}
      </div>
      {busy && <Button size="sm" variant="ghost" onClick={() => { cancel(); setError('已停止等待；已发出请求/浏览器权限弹窗不保证能撤回，迟到结果会丢弃。'); }}>停止等待并丢弃结果</Button>}
    </details>
  </section>;
}
