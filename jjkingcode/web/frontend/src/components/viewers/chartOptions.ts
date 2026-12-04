import type { EChartsOption } from 'echarts';
import type { ChartSpec } from '@/types/workbench';

// Preserve the previously validated local viewer palettes, in fixed series order.
export const palettes = {
  light: { colors: ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300', '#4a3aa7', '#e34948'],
    surface: '#fcfcfb', ink: '#0b0b0b', muted: '#52514e', grid: '#ecece7', border: '#deded9' },
  dark: { colors: ['#3987e5', '#d95926', '#199e70', '#c98500', '#d55181', '#008300', '#9085e9', '#e66767'],
    surface: '#1a1a19', ink: '#ffffff', muted: '#c3c2b7', grid: '#33332f', border: '#4b4b45' },
};
export interface ChartPreferences {
  mode: 'light' | 'dark'; texture: boolean; table: boolean;
  selected: Record<string, boolean>; zoom: { start: number; end: number };
}
export function chartOption(spec: ChartSpec, preferences: ChartPreferences): EChartsOption {
  const p = palettes[preferences.mode];
  const scatter = spec.chart_type === 'scatter';
  const series = spec.series.map((item, index) => {
    const common = { name: item.name, symbolSize: 8,
      itemStyle: { color: p.colors[index % p.colors.length], borderColor: p.surface, borderWidth: spec.chart_type === 'bar' ? 0 : 2 },
      emphasis: { focus: 'series' as const },
    };
    const symbols = ['circle', 'diamond', 'triangle'] as const;
    if (scatter) return { ...common, type: 'scatter' as const, symbol: symbols[index % symbols.length],
      data: item.values.map((value, position) => [Number(spec.x[position]), value]),
    };
    if (spec.chart_type === 'bar') return { ...common, type: 'bar' as const, barMaxWidth: 24, barGap: '30%',
      data: item.values.map((value) => ({ value, itemStyle: { borderRadius: value !== null && value >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4] } })),
    };
    return { ...common, type: 'line' as const, data: item.values, showSymbol: spec.x.length <= 100,
      lineStyle: { width: 2, type: preferences.texture ? (['solid', 'dashed', 'dotted'] as const)[index % 3] : 'solid' as const },
      endLabel: { show: spec.series.length <= 4, formatter: '{a}', color: p.ink },
    };
  });
  return {
    animation: false, backgroundColor: p.surface, color: p.colors,
    textStyle: { color: p.ink, fontFamily: 'system-ui, sans-serif' },
    aria: { enabled: true, description: spec.title || '结构化结果图表', decal: { show: preferences.texture } },
    legend: { show: false, selected: preferences.selected },
    grid: { left: 42, right: spec.chart_type === 'line' && spec.series.length <= 4 ? 85 : 24, top: 20, bottom: 48, containLabel: true },
    tooltip: { renderMode: 'richText', trigger: spec.chart_type === 'line' ? 'axis' : 'item', confine: true,
      axisPointer: { type: 'line', snap: true } },
    xAxis: { type: scatter ? 'value' : 'category', data: scatter ? undefined : spec.x,
      boundaryGap: spec.chart_type === 'bar', axisLabel: { color: p.muted, hideOverlap: true },
      axisLine: { lineStyle: { color: p.grid } }, axisTick: { show: false },
      splitLine: { show: scatter, lineStyle: { color: p.grid } } },
    yAxis: { type: 'value', scale: scatter, axisLabel: { color: p.muted }, axisTick: { show: false },
      axisLine: { show: false }, splitLine: { lineStyle: { color: p.grid } } },
    dataZoom: [{ type: 'inside', xAxisIndex: 0, filterMode: 'none', ...preferences.zoom }],
    series,
  };
}
