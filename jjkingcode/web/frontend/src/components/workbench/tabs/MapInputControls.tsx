import { useState } from 'react';
import type { MapSnapshot } from '@/generated/protocol';
import { featureKey } from '@/lib/maps';
import { useMapStore, EMPTY_MAP_DRAFT } from '@/store/useMapStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { downloadBlob } from '@/components/Feedback';
import { VectorImportPanel } from './VectorImportPanel';

export function MapInputControls({ sid, dependencies, selection, open, onToggle }: {
  sid: string;
  dependencies?: Record<string, boolean>;
  selection: { snapshot: MapSnapshot | null; count: number; vertices: number; error: string | null };
  open: boolean;
  onToggle: (open: boolean) => void;
}) {
  const draft = useMapStore((state) => state.sessions[sid] ?? EMPTY_MAP_DRAFT);
  const [longitude, setLongitude] = useState(''), [latitude, setLatitude] = useState('');
  return <details open={open} onToggle={(event) => onToggle(event.currentTarget.open)}
    className="max-h-[42dvh] shrink-0 space-y-3 overflow-auto rounded-lg border p-3 text-xs" aria-label="地图输入与引用">
    <summary className="cursor-pointer font-medium">地图输入与引用</summary>
    <p className="text-muted-foreground">草稿仅保留在当前会话内存。上传、导入、选择与加入对话引用分开操作，不默认发送全部图层。</p>
    <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
      event.preventDefault();
      useMapStore.getState().focus(sid, latitude.trim() ? Number(latitude) : NaN, longitude.trim() ? Number(longitude) : NaN);
    }}>
      <label className="grid min-w-0 flex-1 gap-1">WGS84经度<Input aria-label="地图定位经度" value={longitude} onChange={(event) => setLongitude(event.target.value)} /></label>
      <label className="grid min-w-0 flex-1 gap-1">WGS84纬度<Input aria-label="地图定位纬度" value={latitude} onChange={(event) => setLatitude(event.target.value)} /></label>
      <Button type="submit" size="sm" variant="outline">定位坐标</Button>
    </form>
    <VectorImportPanel sid={sid} dependencies={dependencies} />
    <section className="space-y-2 rounded border p-3" aria-label="地图图层和引用要素">
      <details><summary className="cursor-pointer font-medium">选择要引用的要素</summary>
        {draft.layers.map((layer) => <div key={layer.id} className="space-y-2 border-t py-2">
          <label className="flex items-center gap-2"><input type="checkbox" checked={layer.visible}
            onChange={(event) => useMapStore.getState().setLayerVisible(sid, layer.id, event.target.checked)} />显示图层：{layer.label}</label>
          {layer.data.features.map((feature, index) => {
            const key = featureKey(layer.id, index);
            const label = String(feature.properties?.name ?? layer.label);
            return <label key={key} className="flex items-start gap-2 break-all"><input type="checkbox"
              aria-label={`引用要素 ${index + 1}：${label}`} checked={draft.selected.includes(key)}
              onChange={(event) => useMapStore.getState().selectFeature(sid, key, event.target.checked)} />{index + 1}：{label}</label>;
          })}
        </div>)}
      </details>
    </section>
    <section className="space-y-2 rounded border p-3" aria-label="地图范围选择">
      <label className="grid gap-1">引用名称<Input aria-label="地图引用名称" value={draft.label} maxLength={100}
        onChange={(event) => useMapStore.getState().setLabel(sid, event.target.value)} /></label>
      <label className="flex flex-wrap items-center gap-2">引用范围<select aria-label="地图引用范围" value={draft.selection}
        className="rounded border bg-background p-2" disabled={!!draft.pending} onChange={(event) => useMapStore.getState().setSelection(sid, event.target.value as typeof draft.selection)}>
        <option value="drawing">当前未保存绘制</option><option value="features">明确选择的要素</option><option value="viewport">仅当前视口</option>
      </select></label>
      <p role="status">{selection.error ?? `将引用 ${selection.count} 个要素、${selection.vertices} 个顶点；不会自动发送消息。`}</p>
      {selection.snapshot?.origin.display_crs === 'GCJ02' && <p role="status">所选范围源自GCJ02近似显示/反变换；WGS84原件与近似来源标记保留，不是独立控制点套合或测绘保证。</p>}
      <Button type="button" size="sm" variant="outline" disabled={!selection.snapshot || !selection.count} onClick={() => {
        if (selection.snapshot) downloadBlob(new Blob([JSON.stringify(selection.snapshot.features, null, 2)], { type: 'application/geo+json' }), 'map-selection.geojson');
      }}>导出选区</Button>
      {selection.snapshot && <details><summary className="cursor-pointer font-medium">核对将引用的内容</summary>
        <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(selection.snapshot, null, 2)}</pre>
      </details>}
      {draft.pending && <p role="status">上次引用结果待核实；再次操作仍使用原输入与编号，不会采用当前画布替换它。</p>}
    </section>
  </details>;
}
