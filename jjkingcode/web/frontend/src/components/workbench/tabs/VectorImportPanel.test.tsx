import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import * as api from '@/lib/api';
import type { BrowserEntry, VectorImportResult } from '@/generated/protocol';
import { useChatStore } from '@/store/useChatStore';
import { useMapStore } from '@/store/useMapStore';
import { emptySession } from '@/store/chatReducer';
import { VectorImportPanel } from './VectorImportPanel';

const reference = { kind: 'data' as const, id: 'a'.repeat(32), sha256: 'b'.repeat(64) };
const entry = { name: 'point.geojson', reference, size_bytes: 100 } as BrowserEntry;
vi.mock('../SessionFileBrowser', () => ({ SessionFileBrowserBody: ({ onPick }: { onPick: (entry: BrowserEntry) => void }) =>
  <button onClick={() => onPick(entry)}>选取测试原件</button> }));
const result = (): VectorImportResult => ({ data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { name: '测试点' }, geometry: { type: 'Point', coordinates: [120, 30] } }] },
  format: 'geojson', source_crs: 'EPSG:4326', target_crs: 'EPSG:4326', crs_source: 'file_or_format', transformed: false, topology_checked: false,
  warnings: ['原件保留'], source_refs: [reference], feature_count: 1, vertex_count: 1 });

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useMapStore.getState().ensure('s');
});
afterEach(() => { useChatStore.getState().bindUser(null); vi.restoreAllMocks(); });
async function choose() {
  fireEvent.click(screen.getByRole('button', { name: '选择矢量原件／配套文件' }));
  fireEvent.click(screen.getByRole('button', { name: '选取测试原件' }));
  fireEvent.click(screen.getByRole('button', { name: '完成选择（1个文件）' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '导入为地图图层' })).not.toBeNull());
}

describe('explicit vector import, separate from chat references', () => {
  it('imports an owned version as a visible layer without selecting or quoting it', async () => {
    const call = vi.spyOn(api, 'apiRequest').mockResolvedValue(result());
    render(<VectorImportPanel sid="s" />); await choose();
    expect(call).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '导入为地图图层' }));
    await waitFor(() => expect(useMapStore.getState().sessions.s.layers).toHaveLength(1));
    const draft = useMapStore.getState().sessions.s;
    expect(draft.selected).toEqual([]); expect(draft.reference).toBeNull(); expect(draft.pending).toBeNull();
    expect(draft.layers[0].sourceRefs).toEqual([reference]);
    expect(draft.layers[0].importInfo?.warnings).toEqual(['原件保留']);
    expect(call).toHaveBeenCalledTimes(1);
    const [url, options] = call.mock.calls[0];
    expect(url).toBe('/api/map-imports/s');
    expect(JSON.parse(options!.body as string)).toEqual({ sources: [reference], crs: null, override_crs: false, encoding: 'UTF-8' });
  });
  it('retains the selection and reports missing dependencies instead of skipping checks', async () => {
    const call = vi.spyOn(api, 'apiRequest').mockRejectedValue(new Error('受限GIS解析依赖或运行环境尚未就绪'));
    render(<VectorImportPanel sid="s" />); await choose();
    fireEvent.click(screen.getByRole('button', { name: '导入为地图图层' }));
    await screen.findByText('受限GIS解析依赖或运行环境尚未就绪');
    expect(useMapStore.getState().sessions.s.layers).toHaveLength(0);
    expect(screen.getByText('point.geojson · 0.1 KiB')).not.toBeNull();
    expect(call).toHaveBeenCalledTimes(1);
  });
  it('refuses CRS overrides without an explicit EPSG', async () => {
    const call = vi.spyOn(api, 'apiRequest').mockResolvedValue(result());
    render(<VectorImportPanel sid="s" />); await choose();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: '导入为地图图层' }));
    expect(await screen.findByText('请明确输入已知EPSG编号，例如EPSG:32650；覆盖时不能留空。')).not.toBeNull();
    expect(call).not.toHaveBeenCalled();
  });
  it('rejects mismatched source versions and does not add a layer', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue({ ...result(), source_refs: [{ ...reference, sha256: 'c'.repeat(64) }] });
    render(<VectorImportPanel sid="s" />); await choose();
    fireEvent.click(screen.getByRole('button', { name: '导入为地图图层' }));
    await screen.findByText('导入结果的来源或版本不一致。');
    expect(useMapStore.getState().sessions.s.layers).toHaveLength(0);
  });
  it('ignores late import results after identity changes', async () => {
    let resolve!: (value: unknown) => void;
    vi.spyOn(api, 'apiRequest').mockImplementation(() => new Promise((done) => { resolve = done; }));
    const view = render(<VectorImportPanel sid="s" />); await choose();
    fireEvent.click(screen.getByRole('button', { name: '导入为地图图层' }));
    act(() => { useChatStore.getState().bindUser(2); });
    await act(async () => { resolve(result()); });
    expect(useMapStore.getState().sessions).toEqual({}); view.unmount();
  });
});
