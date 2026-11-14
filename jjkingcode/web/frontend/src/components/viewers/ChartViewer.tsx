import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { echarts } from './chartEngine';
import type { ChartSpec } from '@/types/workbench';
import { useChatStore } from '@/store/useChatStore';
import { chartOption, palettes } from './chartOptions';
import type { ChartPreferences } from './chartOptions';
import { TableViewer } from './TableViewer';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { ErrorNotice } from '@/components/Feedback';

export function ChartViewer({ spec, artifactId, initialState, onStateChange, tablePage, onTablePageChange }: {
  spec: ChartSpec; artifactId: string; initialState?: ChartPreferences; onStateChange?: (state: ChartPreferences) => void;
  tablePage?: number; onTablePageChange?: (page: number) => void;
}) {
  const identity = useChatStore((state) => state.identityVersion);
  const [settings, setSettings] = useState<ChartPreferences>(() => initialState ?? {
    mode: document.documentElement.classList.contains('dark') ? 'dark' : 'light', texture: false, table: false,
    selected: Object.fromEntries(spec.series.map((item) => [item.name, true])), zoom: { start: 0, end: 100 },
  });
  const root = useRef<HTMLDivElement>(null);
  const plot = useRef<HTMLDivElement>(null);
  const instance = useRef<echarts.ECharts | null>(null);
  const saved = useRef(settings);
  const change = useRef(onStateChange);
  change.current = onStateChange;
  const zoomRef = useRef(settings.zoom);
  saved.current = settings;
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (echarts.version !== '5.6.0') { setError('图表库版本必须为 ECharts 5.6.0。'); return; }
    const chart = echarts.init(plot.current!, undefined, { renderer: 'canvas' });
    instance.current = chart;
    const observer = new ResizeObserver(() => { if (plot.current?.clientWidth && plot.current.clientHeight) chart.resize(); });
    observer.observe(plot.current!);
    const updateZoom = () => {
      const option = chart.getOption() as { dataZoom?: Array<{ start?: number; end?: number }> };
      const zoom = option.dataZoom?.[0];
      if (typeof zoom?.start === 'number' && typeof zoom.end === 'number') {
        zoomRef.current = { start: zoom.start, end: zoom.end };
        saved.current = { ...saved.current, zoom: zoomRef.current };
        if (identity === useChatStore.getState().identityVersion) change.current?.(saved.current);
      }
    };
    chart.on('datazoom', updateZoom);
    return () => {
      updateZoom(); observer.disconnect(); chart.off('datazoom', updateZoom);
      instance.current = null; chart.dispose();
    };
  }, [artifactId, identity]);
  useEffect(() => {
    try {
      const latest = { ...settings, zoom: zoomRef.current };
      instance.current?.setOption(chartOption(spec, latest), { notMerge: true, lazyUpdate: false });
      if (identity === useChatStore.getState().identityVersion) change.current?.(latest);
      if (!settings.table) requestAnimationFrame(() => instance.current?.resize());
    } catch (cause) { setError(cause instanceof Error ? cause.message : '图表渲染失败。'); }
  }, [spec, settings, identity, artifactId]);
  const visible = spec.series.filter((item) => settings.selected[item.name] !== false);
  const palette = palettes[settings.mode];
  const themeStyle = { background: palette.surface, color: palette.ink,
    '--background': palette.surface, '--foreground': palette.ink, '--card': palette.surface,
    '--card-foreground': palette.ink, '--muted': palette.grid, '--muted-foreground': palette.muted,
    '--border': palette.border, '--input': palette.border } as CSSProperties;
  return <section ref={root} className="space-y-3 rounded-lg border p-3" data-library="echarts" data-library-version={echarts.version} data-mode={settings.mode} style={themeStyle}>
    <h3 className="text-sm font-semibold">{spec.title || '结果图表'}</h3>
    <ErrorNotice message={error} />
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" variant="outline" aria-pressed={!settings.table} onClick={() => setSettings((value) => ({ ...value, table: false }))}>图表</Button>
      <Button size="sm" variant="outline" aria-pressed={settings.table} onClick={() => setSettings((value) => ({ ...value, table: true }))}>数值表</Button>
      <Select value={settings.mode} onValueChange={(value) => setSettings((current) => ({ ...current, mode: value as 'light' | 'dark' }))}><SelectTrigger className="h-8 w-24 text-xs" aria-label="图表主题"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="light">浅色</SelectItem><SelectItem value="dark">深色</SelectItem></SelectContent></Select>
      <label className="flex items-center gap-1.5 text-xs"><Checkbox checked={settings.texture} onCheckedChange={(checked) => setSettings((value) => ({ ...value, texture: checked === true }))} />纹理／线型辅助</label>
      <Button size="sm" variant="outline" onClick={() => { zoomRef.current = { start: 0, end: 100 }; setSettings((value) => ({ ...value, zoom: { start: 0, end: 100 } })); }}>重置缩放</Button>
      <Button size="sm" variant="outline" onClick={() => {
        const chart = instance.current;
        if (!chart) return;
        const link = document.createElement('a'); link.download = `${artifactId}.png`;
        link.href = chart.getDataURL({ type: 'png', pixelRatio: 2, backgroundColor: palette.surface }); link.click();
      }}>导出 PNG</Button>
    </div>
    <div className="flex flex-wrap gap-x-4 gap-y-2">{spec.series.map((item, index) => <label key={item.name} className="flex items-center gap-1.5 text-xs"><Checkbox checked={settings.selected[item.name] !== false} onCheckedChange={(checked) => setSettings((value) => ({ ...value, selected: { ...value.selected, [item.name]: checked === true } }))} /><span className="h-0.5 w-4" style={{ background: palette.colors[index] }} />{item.name}</label>)}</div>
    <p className="text-xs" style={{ color: palette.muted }}>X：{spec.x_label ?? 'X'} · Y：{spec.y_label ?? '数值'}（单一纵轴）</p>
    <div ref={plot} role="img" aria-label={`${spec.title ?? '结果图表'}；数据可通过数值表访问`} className="h-[350px] min-h-[300px] w-full" hidden={settings.table} />
    {settings.table && <TableViewer initialPage={tablePage} onPageChange={onTablePageChange} columns={[spec.x_label ?? 'X', ...visible.map((item) => item.name)]} rows={spec.x.map((value, index) => [value, ...visible.map((item) => item.values[index])])} />}
    <p className="text-[11px]" style={{ color: palette.muted }}>缩放只改变图形视窗，数值表保留全部已选系列数据；不同单位须拆成多张图。</p>
  </section>;
}
