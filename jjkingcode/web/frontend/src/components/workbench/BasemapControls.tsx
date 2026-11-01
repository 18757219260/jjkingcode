import { useCallback, useEffect, useRef, useState } from 'react';
import type { GisProviderConfig, GisProviderInfo } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { parseGisProviders, usableBasemap } from '@/lib/gis';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useChatStore } from '@/store/useChatStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ErrorNotice, Loading } from '@/components/Feedback';

export function BasemapControls({ sid, selected, onSelect, preferred }: {
  sid: string; selected: GisProviderInfo | null; onSelect: (value: GisProviderInfo | null) => void; preferred?: string;
}) {
  const parse = useCallback((value: unknown) => {
    const result = parseGisProviders(value);
    if (result.session_id !== sid) throw new Error('地图配置返回的会话不一致。');
    return result;
  }, [sid]);
  const query = useOwnedQuery(`/api/map-providers/${encodeURIComponent(sid)}`, { parse, pollMs: 30000 });
  const [choice, setChoice] = useState(selected?.provider ?? (preferred && preferred !== 'none' ? preferred : 'tianditu-vector'));
  const [key, setKey] = useState(''), [securityKey, setSecurityKey] = useState(''), [contact, setContact] = useState('');
  const [network, setNetwork] = useState(false), [license, setLicense] = useState(false), [publicKey, setPublicKey] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const identity = useChatStore((state) => state.identityVersion);
  const controller = useRef<AbortController | null>(null);
  const alive = useRef(true), change = useRef(onSelect); change.current = onSelect;
  const provider = query.data?.providers.find((item) => item.provider === choice);
  useEffect(() => { alive.current = true; return () => { alive.current = false; controller.current?.abort(); }; }, []);
  useEffect(() => { setKey(''); setSecurityKey(''); setContact(''); setNetwork(false); setLicense(false); setPublicKey(false); setError(null); }, [choice, sid, identity]);
  useEffect(() => {
    if (!selected || !query.data) return;
    const current = query.data.providers.find((item) => item.provider === selected.provider);
    if (!usableBasemap(current) || current.revision !== selected.revision) change.current(null);
  }, [query.data, selected]);
  const save = async (enabled: boolean, clearCredentials = false) => {
    if (!provider || controller.current) return;
    const chat = useChatStore.getState(), navigation = chat.navigationVersion;
    if (chat.activeSessionId !== sid) return;
    const abort = new AbortController(); controller.current = abort; setBusy(true); setError(null);
    const body: GisProviderConfig = { enabled, network_consent: enabled && network, license_confirmed: license,
      key: !clearCredentials && key ? key : null, security_key: !clearCredentials && securityKey ? securityKey : null,
      clear_credentials: clearCredentials, public_web_key_allowed: provider.renderer === 'amap' && publicKey,
      contact: contact || provider.contact };
    const current = () => alive.current && !abort.signal.aborted && identity === useChatStore.getState().identityVersion
      && navigation === useChatStore.getState().navigationVersion && sid === useChatStore.getState().activeSessionId;
    try {
      const result = parseGisProviders(await apiRequest(`/api/map-providers/${encodeURIComponent(sid)}/${provider.provider}`, {
        method: 'PUT', signal: abort.signal, body: JSON.stringify(body),
      }));
      if (!current()) return;
      if (result.session_id !== sid) throw new Error('地图配置返回的会话不一致。');
      setKey(''); setSecurityKey(''); query.accept(result);
      const next = result.providers.find((item) => item.provider === provider.provider);
      if (enabled && usableBasemap(next)) change.current(next);
      else if (selected?.provider === provider.provider) change.current(null);
    } catch (cause) { if (current()) setError(cause instanceof Error ? cause.message : '地图配置未确认，不会自动联网。'); }
    finally { if (controller.current === abort) controller.current = null; if (alive.current) setBusy(false); }
  };
  return <section className="space-y-3 rounded-lg border p-3" aria-label="在线底图配置">
    <h3 className="text-sm font-medium">在线底图（默认关闭）</h3>
    <details className="space-y-3"><summary className="cursor-pointer text-xs font-medium">配置来源与联网授权</summary>
    <p className="text-xs text-muted-foreground">启用后当前视口瓦片坐标会交给所选第三方，可能消耗其额度或产生费用。查看配置不联网；应用不会自动换源或预取离线地图。服务端凭据授权仅保留内存1小时，退出登录/删除会话/服务重启会清除；与Agent、模型和语音配置隔离。高德经单独同意会交付专用公开Web Key并加载官方SDK，已交付的Key/脚本不能收回；安全密钥仍只用于后端代理。</p>
    {preferred && preferred !== 'none' && <p className="text-xs text-muted-foreground">文件声明底图：{preferred}；打开文件不等于授权联网，请在这里明确选择。</p>}
    <ErrorNotice message={error ?? query.error} />
    {query.loading && !query.data ? <Loading text="读取地图来源状态…" /> : <>
      <label className="flex flex-wrap items-center gap-2 text-xs">地图来源<select aria-label="底图来源" className="max-w-full rounded border bg-background p-2" disabled={busy} value={choice} onChange={(event) => setChoice(event.target.value)}>
        {query.data?.providers.map((item) => <option key={item.provider} value={item.provider}>{item.title}{!item.implemented ? '（官方SDK待接入）' : ''}</option>)}
      </select></label>
      {provider && <>
        <p role="status" className="text-xs">{provider.title}：{provider.message}</p>
        <p className="text-xs text-muted-foreground">{provider.attribution} · <a className="underline" href={provider.terms_url} target="_blank" rel="noopener noreferrer">核对来源规则与资格</a></p>
        {provider.requires_key && <label className="block space-y-1 text-xs">独立{provider.renderer === 'amap' ? '公开Web ' : ''}Key（{provider.key_configured ? '已配置，留空保留' : '未配置'}）<Input aria-label="地图专用Key" type="password" autoComplete="new-password" data-1p-ignore="true" data-lpignore="true" data-form-type="other" value={key} disabled={busy} onChange={(event) => setKey(event.target.value)} /></label>}
        {provider.renderer === 'amap' && <>
          <label className="block space-y-1 text-xs">高德安全密钥（仅后端，{provider.security_key_configured ? '已配置' : '未配置'}）<Input aria-label="高德安全密钥" type="password" autoComplete="new-password" data-1p-ignore="true" data-lpignore="true" data-form-type="other" value={securityKey} disabled={busy} onChange={(event) => setSecurityKey(event.target.value)} /></label>
          <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={publicKey} disabled={busy} onChange={(event) => setPublicKey(event.target.checked)} />允许此独立Web Key在官方SDK浏览器请求中可见，并已设置域名限制；安全密钥仍不公开。我同意加载并执行高德官方第三方脚本，其可见显示的地图坐标/要素与当前页面运行环境。SDK更换会话/Key/授权修订须先保存草稿再手动刷新，不会自动刷新。</label>
          <p className="text-xs text-muted-foreground">官方SDK自行发出地图资源请求，不经过Leaflet瓦片队列，不能承诺其并发/缓存/内部重试策略。只读安全密钥代理有白名单；不支持的SDK请求会拒绝。WGS84原件不改，GCJ02仅作近似显示，真实控制点套合尚未验收。</p>
        </>}
        {provider.provider === 'osm' && <label className="block space-y-1 text-xs">服务联系信息（作为User-Agent发给OSM）<Input aria-label="地图服务联系信息" value={contact} disabled={busy} placeholder={provider.contact || 'https://自有网址 或 mailto:管理员邮箱'} onChange={(event) => setContact(event.target.value)} /></label>}
        <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={network} disabled={busy} onChange={(event) => setNetwork(event.target.checked)} />我同意将当前视口瓦片坐标/服务联系信息发送给此第三方，并知悉可能的额度或费用。</label>
        <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={license} disabled={busy} onChange={(event) => setLicense(event.target.checked)} />我已核对当前使用资格、署名、额度与有效期；公共URL不代表无条件免费授权。</label>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={busy} onClick={() => { void save(false); }}>保存配置（不联网）</Button>
          <Button size="sm" disabled={busy || !network || !license || !provider.implemented || provider.renderer === 'amap' && !publicKey} onClick={() => { void save(true); }}>启用此底图／手动重试</Button>
          {usableBasemap(provider) && <Button size="sm" variant="outline" disabled={busy} onClick={() => change.current(provider)}>使用已授权的此底图</Button>}
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => { void save(false, true); }}>关闭此来源并清除凭据</Button>
        </div>
      </>}
      <Button size="sm" variant="ghost" onClick={query.refresh}>刷新来源状态</Button>
    </>}
    </details>
    <div className="flex flex-wrap items-center gap-2 text-xs"><span>当前显示：{selected?.title ?? '无底图（仅本地矢量）'}</span><Button size="sm" variant="ghost" onClick={() => change.current(null)}>仅显示本地矢量</Button></div>
  </section>;
}
