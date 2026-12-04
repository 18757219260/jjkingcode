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
    } catch (cause) { if (current(ticket)) setError(cause instanceof Error ? cause.message : '搜索失败，请重试。'); }
    finally { if (current(ticket)) { setBusy(null); abort.current = null; } }
  };
  const locateDevice = () => {
    if (busy || !deviceConsent) return;
    setError(null); setDevice(null);
    if (!window.isSecureContext || !navigator.geolocation) { setError('当前环境不支持定位，请使用 HTTPS 或直接输入坐标。'); return; }
    cancel(); const ticket = generation.current; setBusy('device');
    const finish = () => { if (timer.current !== null) clearTimeout(timer.current); timer.current = null; setBusy(null); };
    timer.current = setTimeout(() => {
      if (current(ticket)) { ++generation.current; finish(); setError('设备定位超时。'); }
    }, 11000);
    try {
      navigator.geolocation.getCurrentPosition((position) => {
        if (!current(ticket)) return;
        ++generation.current; finish();
        const { latitude, longitude, accuracy } = position.coords;
        if (![latitude, longitude, accuracy].every(Number.isFinite) || Math.abs(latitude) > 90 || Math.abs(longitude) > 180 || accuracy < 0) { setError('定位结果无效，未采用。'); return; }
        setDevice({ source: 'device', description: '设备定位', latitude, longitude, accuracyM: accuracy });
      }, (cause) => {
        if (!current(ticket)) return;
        ++generation.current; finish();
        setError(cause.code === 1 ? '设备定位权限被拒绝。' : cause.code === 3 ? '设备定位超时。' : '无法获取设备位置。');
      }, { enableHighAccuracy: false, timeout: 10000, maximumAge: 0 });
    } catch { if (current(ticket)) { ++generation.current; finish(); setError('未能启动设备定位。'); } }
  };
  const choose = (place: MapSearchPlace) => onLocate({ source: 'nominatim', description: `地名搜索：${place.name}`, latitude: place.latitude, longitude: place.longitude, accuracyM: null });
  return <section className="space-y-2 rounded-lg border p-3 text-xs" aria-label="地点搜索与设备定位">
    {location && <p role="status" className="break-words">当前位置：{location.description}（{location.longitude}, {location.latitude}{location.accuracyM !== null ? ` · 精度约 ${location.accuracyM} 米` : ''}）</p>}
    <details className="space-y-3"><summary className="cursor-pointer font-medium">地点搜索与设备定位</summary>
      <ErrorNotice message={error ?? info.error} />
      <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); void search(); }}>
        <p className="font-medium">地名搜索</p>
        <p className="break-all text-muted-foreground">服务：{info.data?.service_host || '未启用'}（点击提交后查询）</p>
        <Input aria-label="搜索地名" placeholder="输入地名" minLength={2} maxLength={200} value={query} disabled={!!busy} onChange={(event) => { setQuery(event.target.value); setResult(null); }} />
        <Input aria-label="地名服务联系信息" placeholder="联系邮箱或网址（如 mailto:you@example.com）" maxLength={200} value={contact} disabled={!!busy} onChange={(event) => setContact(event.target.value)} />
        <label className="flex items-start gap-2"><input type="checkbox" checked={network} disabled={!!busy} onChange={(event) => setNetwork(event.target.checked)} />确认向上述服务发送搜索词和联系信息</label>
        <label className="flex items-start gap-2"><input type="checkbox" checked={license} disabled={!!busy} onChange={(event) => setLicense(event.target.checked)} />确认遵守该搜索服务使用条款</label>
        <Button size="sm" type="submit" variant="outline" disabled={!!busy || !network || !license || !info.data?.enabled || query.trim().length < 2 || !contact.trim()}>{busy === 'search' ? '查询中…' : '提交地名搜索'}</Button>
      </form>
      {result && <div className="space-y-2" aria-label="地名搜索结果"><p role="status">{result.results.length ? `找到 ${result.results.length} 个结果` : '未找到匹配地点。'}</p>
        {result.results.map((place, index) => <div key={index} className="space-y-1 rounded border p-2"><p className="break-words">{place.name}</p><p className="text-muted-foreground">经度 {place.longitude}，纬度 {place.latitude}</p><Button size="sm" variant="outline" disabled={!!busy} onClick={() => choose(place)}>定位到结果 {index + 1}</Button></div>)}
      </div>}
      <p className="text-muted-foreground">© OpenStreetMap contributors · <a className="underline" href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">署名</a></p>
      <div className="space-y-2 border-t pt-3">
        <p className="font-medium">设备定位</p>
        <label className="flex items-start gap-2"><input type="checkbox" checked={deviceConsent} disabled={!!busy} onChange={(event) => { setDeviceConsent(event.target.checked); setDevice(null); }} />允许浏览器获取当前设备位置</label>
        <Button size="sm" variant="outline" disabled={!!busy || !deviceConsent} onClick={locateDevice}>{busy === 'device' ? '定位中…' : '请求设备位置'}</Button>
        {device && <div className="space-y-2" aria-label="设备位置核对"><p>经度 {device.longitude}，纬度 {device.latitude}（精度约 {device.accuracyM} 米）</p><Button size="sm" variant="outline" disabled={!!busy} onClick={() => onLocate(device)}>使用此设备位置定位</Button></div>}
      </div>
      {busy && <Button size="sm" variant="ghost" onClick={() => { cancel(); setError('已取消定位。'); }}>取消定位</Button>}
    </details>
  </section>;
}
