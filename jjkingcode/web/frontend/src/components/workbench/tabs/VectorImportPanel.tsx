import { useEffect, useRef, useState } from 'react';
import type { FeatureCollection } from 'geojson';
import type { BrowserEntry, VectorImportRequest } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { MAX_VECTOR_IMPORT_BYTES, VECTOR_IMPORT_PICK_EXT_RE } from '@/lib/mapConstants';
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
  const [layerName, setLayerName] = useState('');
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
    if (!VECTOR_IMPORT_PICK_EXT_RE.test(entry.name)) { setError('请选择矢量文件、SHP 配套文件或 ZIP 压缩包。'); return; }
    if (sources.some((value) => value.reference?.kind === entry.reference!.kind && value.reference.id === entry.reference!.id)) return;
    if (sources.length >= 10 || sources.reduce((sum, value) => sum + (value.size_bytes ?? 0), entry.size_bytes ?? 0) > MAX_VECTOR_IMPORT_BYTES) {
      setError('最多导入 10 个文件，合计不超过 8 MB。'); return;
    }
    setSources([...sources, structuredClone(entry)]); setNotice(null);
  };
  const importFiles = async () => {
    if (controller.current || !sources.length) return;
    const declared = crs.trim().toUpperCase();
    if (declared && !/^EPSG:[0-9]{4,6}$/.test(declared) || override && !declared) { setError('请输入正确的 EPSG 编号，例如 EPSG:32650。'); return; }
    const chat = useChatStore.getState(), identity = chat.identityVersion, navigation = chat.navigationVersion;
    if (chat.activeSessionId !== sid) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy(true); setError(null); setNotice(null);
    const cleanLayer = layerName.trim();
    const body: VectorImportRequest = {
      sources: sources.map((entry) => ({ ...entry.reference! })),
      crs: declared || null,
      override_crs: override,
      encoding,
      ...(cleanLayer ? { layer: cleanLayer } : {}),
    };
    const current = () => alive.current && !abort.signal.aborted && identity === useChatStore.getState().identityVersion
      && navigation === useChatStore.getState().navigationVersion && sid === useChatStore.getState().activeSessionId;
    try {
      const result = parseVectorImport(await apiRequest(`/api/map-imports/${encodeURIComponent(sid)}`, { method: 'POST', signal: abort.signal, body: JSON.stringify(body) }));
      if (!current()) return;
      if (result.source_refs.length !== body.sources.length || result.source_refs.some((value, index) => {
        const expected = body.sources[index]; return value.kind !== expected.kind || value.id !== expected.id || value.sha256 !== expected.sha256;
      })) throw new Error('导入结果与所选文件不匹配，请重试。');
      const { format, source_crs, crs_source, transformed, topology_checked, warnings } = result;
      if (!useMapStore.getState().addLayer(sid, { id: crypto.randomUUID(), label: sources[0].name.slice(0, 100),
        data: result.data as unknown as FeatureCollection, sourceRefs: result.source_refs, visible: true,
        importInfo: { format, source_crs, crs_source, transformed, topology_checked, warnings } })) {
        throw new Error(useMapStore.getState().sessions[sid]?.error ?? '地图图层未加入。');
      }
      setSources([]); setNotice(`已导入图层：${result.feature_count} 个要素。`);
    } catch (cause) { if (current()) setError(cause instanceof Error ? cause.message : '矢量导入失败。'); }
    finally { if (controller.current === abort) controller.current = null; if (current()) setBusy(false); }
  };
  const missingDeps = dependencies
    ? [
        !dependencies.xml && 'XML',
        !dependencies.shapefile && 'SHP',
        !dependencies.crs && 'CRS转换',
        !dependencies.topology && '拓扑校验',
      ].filter(Boolean)
    : [];
  return <section className="space-y-3 rounded-lg border p-3" aria-label="矢量资料导入地图">
    <h3 className="text-sm font-medium">矢量导入</h3>
    <p className="text-xs text-muted-foreground">支持 GeoJSON、KML、GPX、GPKG、SHP（含配套文件）或 ZIP，总大小不超过 8 MB。</p>
    {missingDeps.length > 0 && <p className="text-xs text-amber-700">部分解析组件未就绪：{missingDeps.join('、')}。</p>}
    <ErrorNotice message={error} />
    <Button size="sm" variant="outline" disabled={busy} onClick={() => setOpen(true)}>从对话文件选择</Button>
    {!!sources.length && <ul className="space-y-2 text-xs">{sources.map((entry) => <li key={`${entry.reference!.kind}:${entry.reference!.id}`} className="flex items-center gap-2">
      <span className="min-w-0 flex-1 break-all">{entry.name} · {((entry.size_bytes ?? 0) / 1024).toFixed(1)} KB</span>
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => setSources(sources.filter((value) => value !== entry))}>移除</Button>
    </li>)}</ul>}
    <label className="block space-y-1 text-xs">图层名（多图层 GPKG 选填）<Input aria-label="矢量图层名" disabled={busy} value={layerName} maxLength={200} placeholder="留空则读取首个要素图层" onChange={(event) => setLayerName(event.target.value)} /></label>
    <label className="block space-y-1 text-xs">源坐标系（SHP 缺 .prj 时填写）<Input aria-label="矢量源CRS" disabled={busy} value={crs} maxLength={20} placeholder="自动识别，或输入 EPSG:32650" onChange={(event) => setCrs(event.target.value)} /></label>
    <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={override} disabled={busy} onChange={(event) => setOverride(event.target.checked)} />以所填 EPSG 覆盖文件自带坐标系</label>
    <label className="flex flex-wrap items-center gap-2 text-xs">属性表编码<select aria-label="SHP属性编码" disabled={busy} className="rounded border bg-background p-2" value={encoding} onChange={(event) => setEncoding(event.target.value as typeof encoding)}>
      <option value="UTF-8">UTF-8</option><option value="GBK">GBK</option><option value="CP1252">CP1252</option><option value="LATIN1">LATIN1</option>
    </select></label>
    <Button size="sm" disabled={busy || !sources.length} onClick={() => { void importFiles(); }}>{busy ? '导入中…' : '导入图层'}</Button>
    {notice && <p role="status" className="text-xs">{notice}</p>}
    <Dialog open={open} onOpenChange={setOpen}><DialogContent className="flex h-[85dvh] w-[95vw] max-w-none flex-col overflow-hidden sm:max-w-5xl">
      <DialogHeader><DialogTitle>从对话文件选择</DialogTitle><DialogDescription>SHP 需同时选择同名 .shp/.shx/.dbf 等配套文件。已选 {sources.length}/10。</DialogDescription></DialogHeader>
      <ErrorNotice message={error} /><SessionFileBrowserBody sid={sid} initialSpace="uploads" onPick={pick} />
      <Button size="sm" onClick={() => setOpen(false)}>确定（已选 {sources.length} 个）</Button>
    </DialogContent></Dialog>
  </section>;
}
