import { useEffect, useRef, useState } from 'react';
import type { FeatureCollection } from 'geojson';
import type { BrowserEntry, VectorImportRequest } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { parseVectorImport } from '@/lib/vectorImport';
import { useChatStore } from '@/store/useChatStore';
import { useMapStore } from '@/store/useMapStore';
import { SessionFileBrowserBody } from '../SessionFileBrowser';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { ErrorNotice } from '@/components/Feedback';

export function VectorImportPanel({ sid, dependencies }: { sid: string; dependencies?: Record<string, boolean> }) {
  const [open, setOpen] = useState(false);
  const [sources, setSources] = useState<BrowserEntry[]>([]);
  const [crs, setCrs] = useState('');
  const [override, setOverride] = useState(false);
  const [encoding, setEncoding] = useState<VectorImportRequest['encoding']>('UTF-8');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; controller.current?.abort(); }; }, []);
  const pick = (entry: BrowserEntry) => {
    if (!entry.reference) return;
    setError(null);
    if (!/\.(geojson|json|kml|gpx|shp|shx|dbf|prj|cpg|zip)$/i.test(entry.name)) { setError('请选择矢量原件、SHP配套文件或单数据集ZIP。'); return; }
    if (sources.some((value) => value.reference?.kind === entry.reference!.kind && value.reference.id === entry.reference!.id)) return;
    if (sources.length >= 10 || sources.reduce((sum, value) => sum + (value.size_bytes ?? 0), entry.size_bytes ?? 0) > 8 * 1024 * 1024) {
      setError('导入最多10个文件、原件合计8MiB；没有截断或替换清单。'); return;
    }
    setSources([...sources, structuredClone(entry)]); setNotice(null);
  };
  const importFiles = async () => {
    if (controller.current || !sources.length) return;
    const declared = crs.trim().toUpperCase();
    if (declared && !/^EPSG:[0-9]{4,6}$/.test(declared) || override && !declared) { setError('请明确输入已知EPSG编号，例如EPSG:32650；覆盖时不能留空。'); return; }
    const chat = useChatStore.getState(), identity = chat.identityVersion, navigation = chat.navigationVersion;
    if (chat.activeSessionId !== sid) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy(true); setError(null); setNotice(null);
    const body: VectorImportRequest = { sources: sources.map((entry) => ({ ...entry.reference! })), crs: declared || null, override_crs: override, encoding };
    const current = () => alive.current && !abort.signal.aborted && identity === useChatStore.getState().identityVersion
      && navigation === useChatStore.getState().navigationVersion && sid === useChatStore.getState().activeSessionId;
    try {
      const result = parseVectorImport(await apiRequest(`/api/map-imports/${encodeURIComponent(sid)}`, { method: 'POST', signal: abort.signal, body: JSON.stringify(body) }));
      if (!current()) return;
      if (result.source_refs.length !== body.sources.length || result.source_refs.some((value, index) => {
        const expected = body.sources[index]; return value.kind !== expected.kind || value.id !== expected.id || value.sha256 !== expected.sha256;
      })) throw new Error('导入结果的来源或版本不一致。');
      const { format, source_crs, crs_source, transformed, topology_checked, warnings } = result;
      if (!useMapStore.getState().addLayer(sid, { id: crypto.randomUUID(), label: sources[0].name.slice(0, 100),
        data: result.data as unknown as FeatureCollection, sourceRefs: result.source_refs, visible: true,
        importInfo: { format, source_crs, crs_source, transformed, topology_checked, warnings } })) {
        throw new Error(useMapStore.getState().sessions[sid]?.error ?? '地图图层未加入。');
      }
      setSources([]); setNotice(`已加入地图图层：${result.feature_count}个要素、${result.vertex_count}个顶点。未选择任何引用，也未发给Agent；可点击“适合视图”查看。`);
    } catch (cause) { if (current()) setError(cause instanceof Error ? cause.message : '矢量导入失败；原件和清单未更改。'); }
    finally { if (controller.current === abort) controller.current = null; if (current()) setBusy(false); }
  };
  return <section className="space-y-3 rounded-lg border p-3" aria-label="矢量资料导入地图">
    <h3 className="text-sm font-medium">矢量资料导入</h3>
    <p className="text-xs text-muted-foreground">先通过原上传入口上传，再从会话目录或本人上传池选择。支持GeoJSON、KML/GPX、SHP配套文件或单数据集ZIP；原件合计8MiB，解压最多128条目/32MiB。导入仅建立本地显示图层，不自动引用全部数据。</p>
    <p className="text-xs text-muted-foreground">当前依赖：XML解析{dependencies?.xml ? '已检测到' : '未就绪'}；SHP{dependencies?.shapefile ? '已检测到' : '未就绪'}；CRS转换{dependencies?.crs ? '已检测到' : '未就绪'}；多边形拓扑{dependencies?.topology ? '已检测到' : '未就绪'}。检测不代表所有格式已验收；缺依赖会明确拒绝相应导入，不跳过校验。</p>
    <ErrorNotice message={error} />
    <Button size="sm" variant="outline" disabled={busy} onClick={() => setOpen(true)}>选择矢量原件／配套文件</Button>
    {!!sources.length && <ul className="space-y-2 text-xs">{sources.map((entry) => <li key={`${entry.reference!.kind}:${entry.reference!.id}`} className="flex items-center gap-2">
      <span className="min-w-0 flex-1 break-all">{entry.name} · {((entry.size_bytes ?? 0) / 1024).toFixed(1)} KiB</span>
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => setSources(sources.filter((value) => value !== entry))}>移除</Button>
    </li>)}</ul>}
    <label className="block space-y-1 text-xs">源CRS（SHP缺PRJ时必填；不猜测）<Input aria-label="矢量源CRS" disabled={busy} value={crs} maxLength={20} placeholder="自动按文件/格式识别，或EPSG:32650" onChange={(event) => setCrs(event.target.value)} /></label>
    <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={override} disabled={busy} onChange={(event) => setOverride(event.target.checked)} />我已核对原件，确认以所填EPSG覆盖源CRS声明（KML/GPX固定WGS84，不允许覆盖）</label>
    <label className="flex flex-wrap items-center gap-2 text-xs">DBF缺CPG时的编码<select aria-label="SHP属性编码" disabled={busy} className="rounded border bg-background p-2" value={encoding} onChange={(event) => setEncoding(event.target.value as typeof encoding)}>
      <option value="UTF-8">UTF-8</option><option value="GBK">GBK</option><option value="CP1252">CP1252</option><option value="LATIN1">LATIN1</option>
    </select></label>
    <Button size="sm" disabled={busy || !sources.length} onClick={() => { void importFiles(); }}>{busy ? '受限解析中…' : '导入为地图图层'}</Button>
    {notice && <p role="status" className="text-xs">{notice}</p>}
    <Dialog open={open} onOpenChange={setOpen}><DialogContent className="flex h-[85dvh] w-[95vw] max-w-none flex-col overflow-hidden sm:max-w-5xl">
      <DialogHeader><DialogTitle>选择地图导入原件</DialogTitle><DialogDescription>可逐个加入同基名SHP/SHX/DBF及可选PRJ/CPG；其他格式一次一个数据集。选择不会加入聊天引用。当前已选{sources.length}/10。</DialogDescription></DialogHeader>
      <ErrorNotice message={error} /><SessionFileBrowserBody sid={sid} initialSpace="uploads" onPick={pick} />
      <Button size="sm" onClick={() => setOpen(false)}>完成选择（{sources.length}个文件）</Button>
    </DialogContent></Dialog>
  </section>;
}
