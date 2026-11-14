import { describe, expect, it, vi } from 'vitest';
import { echarts } from './chartEngine';
import { SVGRenderer } from 'echarts/renderers';
import type { ChartSpec } from '@/types/workbench';
import { chartOption, palettes } from './chartOptions';
import type { ChartPreferences } from './chartOptions';

echarts.use(SVGRenderer);

const spec: ChartSpec = { type: 'chart', chart_type: 'line', title: '离线验收样例，非实测',
  x: [1, 2, 3, 4, 5, 6], x_label: '阶段', y_label: '同一单位', series: [
    { name: '方案 A', values: [520, 540, 560, 580, 600, 620] },
    { name: '方案 B', values: [510, 535, 555, 575, 595, 610] },
  ] };
const preferences: ChartPreferences = { mode: 'light', texture: true, table: false,
  selected: { '方案 A': true, '方案 B': true }, zoom: { start: 0, end: 100 } };

// JSDOM has no canvas font metrics. Only measurement is a fixture; the ECharts
// engine, option normalization, series data and disposal below are all real.
function realChart() {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => ({
    measureText: (text: string) => ({ width: text.length * 8 }),
  }) as unknown as CanvasRenderingContext2D);
  return echarts.init(null, undefined, { renderer: 'svg', ssr: true, width: 640, height: 400 });
}

describe('real ECharts option parity', () => {
  it.each(['line', 'bar', 'scatter'] as const)('registers the supported %s chart in the production engine', (chart_type) => {
    const chart = realChart();
    try {
      chart.setOption(chartOption({ ...spec, chart_type }, preferences));
      const option = chart.getOption() as { series: Array<{ type: string; data: unknown[] }>; dataZoom: Array<{ type: string }> };
      expect(option.series.map((series) => series.type)).toEqual([chart_type, chart_type]);
      expect(option.series[0].data).toHaveLength(spec.x.length);
      expect(option.dataZoom[0].type).toBe('inside');
      expect(chart.renderToSVGString()).toContain('<svg');
    } finally { chart.dispose(); }
  });
  it('normalizes exactly one y-axis and every sample value in the pinned real engine', () => {
    expect(echarts.version).toBe('5.6.0');
    const chart = realChart();
    try {
      chart.setOption(chartOption(spec, preferences));
      const option = chart.getOption() as { yAxis: unknown[]; series: Array<{ data: number[] }> };
      expect(option.yAxis).toHaveLength(1);
      expect(option.series).toHaveLength(2);
      expect(option.series[0].data).toEqual(spec.series[0].values);
      expect(option.series[1].data).toEqual(spec.series[1].values);
      expect(chart.renderToSVGString()).toContain('<svg');
    } finally { chart.dispose(); }
    expect(chart.isDisposed()).toBe(true);
  });
  it('keeps series identity, selected dark colors, legend filtering and line encoding', () => {
    const chart = realChart();
    try {
      chart.setOption(chartOption(spec, { ...preferences, mode: 'dark', selected: { '方案 A': true, '方案 B': false } }));
      const option = chart.getOption() as { backgroundColor: string; legend: Array<{ selected: Record<string, boolean> }>;
        series: Array<{ itemStyle: { color: string }; lineStyle: { type: string } }> };
      expect(option.backgroundColor).toBe('#1a1a19');
      expect(option.legend[0].selected['方案 B']).toBe(false);
      expect(option.series.map((series) => series.itemStyle.color)).toEqual(palettes.dark.colors.slice(0, 2));
      expect(option.series.map((series) => series.lineStyle.type)).toEqual(['solid', 'dashed']);
    } finally { chart.dispose(); }
  });
});
