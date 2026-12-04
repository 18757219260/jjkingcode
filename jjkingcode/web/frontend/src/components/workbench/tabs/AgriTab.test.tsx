import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { JsonValue } from '@/generated/protocol';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMapStore } from '@/store/useMapStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { AgriTab } from './AgriTab';

const mockApiRequest = vi.fn();
const refreshMock = vi.fn();

const query = vi.hoisted(() => ({
  plots: [] as Array<{
    id: string;
    name: string;
    area_mu: number | null;
    has_geometry?: boolean;
    geometry_count?: number;
    total_computed_area_mu?: number | null;
    computed_area_mu?: number | null;
    geometries?: Array<{ id: string; name: string; computed_area_mu?: number | null }>;
  }>,
  seasons: [] as Array<{
    id: string;
    plot_id: string;
    label: string;
    crop_type: string;
    wheat_type?: string;
    version: number;
  }>,
  records: [] as Array<Record<string, unknown>>,
}));

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    apiRequest: (...args: unknown[]) => mockApiRequest(...args),
  };
});

vi.mock('@/lib/useOwnedQuery', () => ({ useOwnedQuery: (url: string | null) => ({
  data: url === '/api/agri/context' ? { plots: query.plots, seasons: query.seasons }
    : url?.startsWith('/api/agri/records?') ? { records: query.records } : undefined,
  error: null, loading: false, refresh: refreshMock,
}) }));

beforeEach(() => {
  query.plots = [];
  query.seasons = [];
  query.records = [];
  mockApiRequest.mockReset();
  mockApiRequest.mockResolvedValue({});
  refreshMock.mockReset();
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});
afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
});

function record(id: string, events: Array<Record<string, JsonValue>>, meta: Record<string, JsonValue>) {
  return { id, created_at: '2026-05-16', context: { plot_name: '东田', season_label: '2026' }, events, field_meta: meta };
}
function quantityPath(id: string) { return `events[${JSON.stringify(id)}].quantity`; }
function event(id: string, name: string) { return { event_id: id, category: 'fertilization', fertilizer_name: name }; }

describe('agri workbench UI and event field states', () => {
  it('renders state labels for escaped stable event identifiers', () => {
    const id = '田间.1 "记录"\\[]';
    query.records = [record('r1', [event(id, '尿素')], { [quantityPath(id)]: { state: 'unknown' } })];
    render(<AgriTab />);
    const row = screen.getByText('尿素').closest('tr')!;
    expect(within(row).getByText(/含未知项/)).toBeTruthy();
  });

  it('keeps field states with their event when display order changes', () => {
    query.records = [record('r1', [event('second', '复合肥'), event('first', '尿素')], {
      [quantityPath('first')]: { state: 'unknown' },
    })];
    render(<AgriTab />);
    expect(within(screen.getByText('尿素').closest('tr')!).getByText(/含未知项/)).toBeTruthy();
    expect(within(screen.getByText('复合肥').closest('tr')!).queryByText(/含未知项/)).toBeNull();
  });

  it('updates event labels from a later metadata-only record', () => {
    query.records = [
      record('r2', [], { [quantityPath('first')]: { state: 'unknown' } }),
      record('r1', [event('first', '尿素')], {}),
    ];
    render(<AgriTab />);
    expect(screen.getAllByText('尿素')).toHaveLength(1);
    expect(within(screen.getByText('尿素').closest('tr')!).getByText(/含未知项/)).toBeTruthy();
  });

  it('hides plot operations outside on level 1 and drills into plot detail to edit/create events', async () => {
    query.plots = [{ id: 'p1', name: '东田', area_mu: 10 }];
    query.seasons = [{ id: 's1', plot_id: 'p1', label: '2026', crop_type: 'rice', version: 3 }];
    query.records = [
      { ...record('r2', [{ event_id: 'gone', deleted: true }], {}), plot_id: 'p1', season_id: 's1' },
      { ...record('r1', [event('keep', '尿素'), event('gone', '磷酸二铵')], {}), plot_id: 'p1', season_id: 's1' },
    ];
    render(<AgriTab />);

    const cards = document.querySelectorAll('[data-plot-card]');
    expect(cards).toHaveLength(1);
    expect(within(cards[0] as HTMLElement).getByText('2026（水稻）')).toBeTruthy();
    expect(within(cards[0] as HTMLElement).getByText(/1 条农事/)).toBeTruthy();
    expect(screen.queryByText('尿素')).toBeNull();
    expect(screen.queryByText('磷酸二铵')).toBeNull();

    // Click into the plot detail page
    fireEvent.click(screen.getByRole('button', { name: '进入地块 东田' }));
    expect(screen.queryByText('磷酸二铵')).toBeNull();
    expect(screen.getByText('尿素')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '编辑事件 keep' }));
    fireEvent.change(screen.getByLabelText('编辑内容'), { target: { value: '复合肥' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/records/r1/events/keep',
        expect.objectContaining({
          method: 'PATCH',
          body: JSON.stringify({
            date: null,
            content: '复合肥',
            notes: null,
            expected_version: 3,
            quantity: null,
          }),
        }),
      );
    });
    expect(refreshMock).toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '手动新增农事' }));
    fireEvent.change(screen.getByLabelText('新增农事内容'), { target: { value: '氯化钾' } });
    fireEvent.click(screen.getByRole('button', { name: '保存新增' }));

    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/events',
        expect.objectContaining({ method: 'POST' }),
      );
    });
  });

  it('creates a new plot and season inline when adding an event in an empty database', async () => {
    mockApiRequest.mockImplementation(async (url: string) => {
      if (url === '/api/agri/plots') return { id: 'p_new', name: '新建试验田', area_mu: 8 };
      if (url === '/api/agri/seasons') return { id: 's_new', plot_id: 'p_new', label: '2026 早稻', version: 1 };
      return {};
    });

    render(<AgriTab />);
    fireEvent.click(screen.getByRole('button', { name: '手动新增农事' }));

    expect(screen.queryByLabelText('新增农事地块')).toBeNull();
    expect(screen.queryByLabelText('新增农事作季')).toBeNull();

    fireEvent.change(screen.getByLabelText('新地块名称'), { target: { value: '新建试验田' } });
    fireEvent.change(screen.getByLabelText('新地块面积'), { target: { value: '8' } });
    fireEvent.change(screen.getByLabelText('新作季名称'), { target: { value: '2026 早稻' } });
    fireEvent.change(screen.getByLabelText('新作季作物'), { target: { value: 'winter_wheat' } });
    fireEvent.change(screen.getByLabelText('新增农事内容'), { target: { value: '基肥复合肥' } });
    fireEvent.click(screen.getByRole('button', { name: '保存新增' }));

    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/plots',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ name: '新建试验田', area_mu: 8 }),
        }),
      );
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/seasons',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            plot_id: 'p_new',
            label: '2026 早稻',
            crop_type: 'wheat',
            wheat_type: 'winter',
          }),
        }),
      );
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/events',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            plot_id: 'p_new',
            season_id: 's_new',
            category: 'fertilization',
            expected_version: 1,
            content: '基肥复合肥',
            quantity: null,
          }),
        }),
      );
    });
  });

  it('supports drilling into plot detail, editing season chips without technical version labels, binding map layers, and navigating back', async () => {
    query.plots = [{ id: 'p1', name: '东田', area_mu: null, has_geometry: false }];
    query.seasons = [{ id: 's1', plot_id: 'p1', label: '2026', crop_type: 'rice', version: 2 }];
    useMapStore.getState().ensure('s');
    useMapStore.getState().addLayer('s', {
      id: 'draw_1',
      label: '手绘地块 1',
      visible: true,
      sourceRefs: [],
      data: {
        type: 'FeatureCollection',
        features: [{
          type: 'Feature',
          properties: {},
          geometry: {
            type: 'Polygon',
            coordinates: [[[118.0, 32.0], [118.001, 32.0], [118.001, 32.001], [118.0, 32.001], [118.0, 32.0]]],
          },
        }],
      },
    });

    render(<AgriTab />);

    // Toggling between existing dropdowns and in-place new inputs hides/restores selects
    fireEvent.click(screen.getByRole('button', { name: '手动新增农事' }));
    expect(screen.getByLabelText('新增农事地块')).toBeDefined();
    expect(screen.getByLabelText('新增农事作季')).toBeDefined();
    fireEvent.change(screen.getByLabelText('新增农事地块'), { target: { value: '__new__' } });
    expect(screen.queryByLabelText('新增农事地块')).toBeNull();
    expect(screen.queryByLabelText('新增农事作季')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '选已有' }));
    expect(screen.getByLabelText('新增农事地块')).toBeDefined();
    expect(screen.getByLabelText('新增农事作季')).toBeDefined();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));

    // Enter plot detail view — season chip shows human label without DB lock version
    fireEvent.click(screen.getByRole('button', { name: '进入地块 东田' }));
    expect(screen.getByText('2026 · 水稻')).toBeTruthy();
    expect(screen.queryByText(/版本 2/)).toBeNull();

    // Edit season via season chip pencil button
    fireEvent.click(screen.getByRole('button', { name: '编辑作季 2026' }));
    fireEvent.change(screen.getByLabelText('编辑作季名称'), { target: { value: '2026 晚稻' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/seasons/s1',
        expect.objectContaining({
          method: 'PATCH',
          body: JSON.stringify({ label: '2026 晚稻', crop_type: 'rice', wheat_type: null }),
        }),
      );
    });

    // Multi-select bind map layers to plot
    act(() => {
      useMapStore.getState().addLayer('s', {
        id: 'draw_2',
        label: '西侧补充地块',
        visible: true,
        sourceRefs: [],
        data: {
          type: 'FeatureCollection',
          features: [{
            type: 'Feature',
            properties: {},
            geometry: {
              type: 'Polygon',
              coordinates: [[[118.002, 32.0], [118.003, 32.0], [118.003, 32.001], [118.002, 32.001], [118.002, 32.0]]],
            },
          }],
        },
      });
    });

    fireEvent.click(screen.getByRole('button', { name: '关联边界 东田' }));
    fireEvent.click(screen.getByRole('button', { name: '在地图查看 西侧补充地块' }));
    expect(useMapStore.getState().sessions.s.selected).toEqual(['draw_2:0']);

    fireEvent.click(screen.getByLabelText('选择候选边界 手绘地块 1'));
    fireEvent.click(screen.getByLabelText('选择候选边界 西侧补充地块'));
    fireEvent.click(screen.getByRole('button', { name: '关联所选（2 块）' }));
    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/plots/p1/geometries',
        expect.objectContaining({ method: 'POST' }),
      );
    });
    expect(useMapStore.getState().sessions.s.layers.some((l) => l.id === 'draw_1')).toBe(false);
    expect(useMapStore.getState().sessions.s.layers.some((l) => l.id === 'draw_2')).toBe(false);

    // Navigate back to level 1 list
    fireEvent.click(screen.getByRole('button', { name: '返回地块列表' }));
    expect(screen.getByRole('button', { name: '进入地块 东田' })).toBeTruthy();
  });

  it('supports renaming and unbinding individual bound geometries under one plot detail view', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    query.plots = [{
      id: 'p1',
      name: '试验基地',
      area_mu: 20,
      has_geometry: true,
      geometry_count: 2,
      total_computed_area_mu: 22.5,
      geometries: [
        { id: 'g1', name: '东1号田', computed_area_mu: 10.2 },
        { id: 'g2', name: '西2号田', computed_area_mu: 12.3 },
      ],
    }];
    query.seasons = [{ id: 's1', plot_id: 'p1', label: '2026 早稻', crop_type: 'rice', version: 1 }];

    render(<AgriTab />);
    fireEvent.click(screen.getByRole('button', { name: '进入地块 试验基地' }));

    expect(screen.getByText('已关联 2 块边界 · 图测 22.5 亩')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '改名边界 东1号田' }));
    fireEvent.change(screen.getByLabelText('编辑地块边界名称 东1号田'), { target: { value: '东区主田' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/plots/p1/geometries/g1',
        expect.objectContaining({
          method: 'PATCH',
          body: JSON.stringify({ name: '东区主田' }),
        }),
      );
    });

    const polyWest = {
      type: 'Polygon' as const,
      coordinates: [[[118.002, 32.0], [118.003, 32.0], [118.003, 32.001], [118.002, 32.001], [118.002, 32.0]]],
    };
    useMapStore.getState().ensure('s');
    useMapStore.getState().syncAgriPlotLayers('s', {
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          id: 'g2',
          geometry: polyWest,
          properties: { geometry_id: 'g2', plot_id: 'p1', plot_name: '试验基地', name: '西2号田' },
        },
      ],
    });
    mockApiRequest.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/agri/plots/p1/geometries/g2' && init?.method === 'DELETE') {
        return {
          plot_id: 'p1',
          geometry_id: 'g2',
          deleted: true,
          unbound_geometries: [{ id: 'g2', name: '西2号田', geometry: polyWest, meta: { approximate: false } }],
        };
      }
      return {};
    });

    fireEvent.click(screen.getByRole('button', { name: '取消关联边界 西2号田' }));
    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/plots/p1/geometries/g2',
        expect.objectContaining({ method: 'DELETE' }),
      );
    });
    const layersAfter = useMapStore.getState().sessions.s.layers;
    expect(layersAfter.some((l) => l.id === 'agri_geom_g2')).toBe(false);
    expect(layersAfter.some((l) => l.id.startsWith('draw_') && l.label === '西2号田')).toBe(true);
  });

  it('surfaces real agronomic dossier, field notes, rich event tags, and category filters', () => {
    query.plots = [{ id: 'p1', name: '南繁试验田', area_mu: 1.92 }];
    query.seasons = [{ id: 's1', plot_id: 'p1', label: '2025-2026 南繁季', crop_type: 'rice', version: 1 }];
    query.records = [{
      id: 'r1',
      created_at: '2026-11-29T13:14:32.000000+00:00',
      plot_id: 'p1',
      season_id: 's1',
      context: { plot_name: '南繁试验田', season_label: '2025-2026 南繁季' },
      record: {
        basic_info: { field_location: '海南省三亚市南繁园区' },
        season_info: { variety_name: '200 个品种', cropping_system: '水稻单季（南繁）' },
        sowing_info: { planting_method: '移栽', transplanting_date: '2025-11-21', row_spacing_cm: 30, plant_spacing_cm: 10 },
        notes: ['目标施肥量 N:P2O5:K2O = 150:45:120 kg/ha'],
      },
      events: [
        {
          event_id: 'e1',
          category: 'fertilization',
          period: '基肥',
          fertilizer_name: '尿素',
          application_method: '撒施后耙田',
          npk_ratio: '46-0-0',
          quantity: { value: 18.33, unit: 'kg', basis: 'total' },
        },
        {
          event_id: 'e2',
          category: 'irrigation',
          date: '2025-11-22',
          operation: '浅水护苗',
          water_layer_after_cm: 3,
        },
      ],
      field_meta: {},
    }];

    render(<AgriTab />);
    // Level 1 shows location & planting summary directly on card
    expect(screen.getByText('海南省三亚市南繁园区')).toBeTruthy();
    expect(screen.getByText('移栽（2025-11-21）')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '进入地块 南繁试验田' }));
    // Agronomic dossier visible
    const dossier = screen.getByLabelText('种植概况');
    expect(within(dossier).getByText('200 个品种')).toBeTruthy();
    expect(within(dossier).getByText('行距 30 cm × 株距 10 cm')).toBeTruthy();

    // Rich event details visible instead of bare fertilizer name
    const fertRow = screen.getByText('尿素').closest('tr')!;
    expect(within(fertRow).getByText('基肥')).toBeTruthy();
    expect(within(fertRow).getByText('撒施后耙田')).toBeTruthy();
    expect(within(fertRow).getByText('NPK 46-0-0')).toBeTruthy();

    // Category filter works
    fireEvent.click(screen.getByRole('button', { name: '灌排 (1)' }));
    expect(screen.queryByText('尿素')).toBeNull();
    expect(screen.getByText('浅水护苗')).toBeTruthy();

    // Trial notes expandable
    fireEvent.click(screen.getByRole('button', { name: /田间备注与试验设计/ }));
    expect(screen.getByText(/目标施肥量/)).toBeTruthy();
  });

  it('jumps directly into the matching plot detail view when focusAgriPlot is triggered from map', async () => {
    query.plots = [{ id: 'p1', name: '南繁试验田', area_mu: 5 }];
    query.seasons = [{ id: 's1', plot_id: 'p1', label: '2026', crop_type: 'rice', version: 1 }];
    query.records = [{ ...record('r1', [event('e1', '返青肥')], {}), plot_id: 'p1', season_id: 's1' }];

    render(<AgriTab />);
    expect(screen.queryByText('返青肥')).toBeNull();

    act(() => {
      useWorkbenchStore.getState().openAgriPlot('p1');
    });

    expect(await screen.findByRole('button', { name: '返回地块列表' })).toBeTruthy();
    expect(screen.getByText('返青肥')).toBeTruthy();
  });

  it('omits standalone 作季 label and deletes a season with confirmation', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    query.plots = [{ id: 'p1', name: '南繁试验田', area_mu: 1.92 }];
    query.seasons = [
      { id: 's1', plot_id: 'p1', label: '2025-2026 南繁季', crop_type: 'rice', version: 1 },
      { id: 's2', plot_id: 'p1', label: '2026 早稻', crop_type: 'rice', version: 1 },
    ];
    mockApiRequest.mockResolvedValue({ id: 's2', plot_id: 'p1', label: '2026 早稻', deleted: true, deleted_records: 0 });

    render(<AgriTab />);
    fireEvent.click(screen.getByRole('button', { name: '进入地块 南繁试验田' }));

    expect(screen.queryByText('作季')).toBeNull();
    const allBtn = screen.getByRole('button', { name: '全部作季' });
    fireEvent.click(screen.getByRole('button', { name: '2026 早稻 · 水稻' }));
    fireEvent.click(screen.getByRole('button', { name: '删除作季 2026 早稻' }));

    expect(confirmSpy).toHaveBeenCalled();
    await waitFor(() => {
      expect(mockApiRequest).toHaveBeenCalledWith(
        '/api/agri/seasons/s2',
        expect.objectContaining({ method: 'DELETE' }),
      );
    });
    expect(allBtn.className).toContain('bg-primary');
    expect(refreshMock).toHaveBeenCalled();
    confirmSpy.mockRestore();
  });
});
