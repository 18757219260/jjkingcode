import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { BrowserEntry } from '@/generated/protocol';
import { browserDocument, browserEntry, browserListing, editableRun } from '@/test/fileFixtures';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useReferenceStore } from '@/store/useReferenceStore';
import { useMapStore } from '@/store/useMapStore';
import { fileKey, useFileStore } from '@/store/useFileStore';
import { SessionFileBrowserDialog } from './SessionFileBrowser';

vi.mock('@/components/viewers/VectorAssetViewer', () => ({
  VectorAssetViewer: ({ data }: { data: { features?: unknown[] } }) => (
    <div aria-label="会话矢量预览">features:{data?.features?.length ?? 0}</div>
  ),
}));
vi.mock('@/components/viewers/RasterAssetViewer', () => ({
  RasterAssetViewer: ({ target }: { target: { id: string } }) => (
    <div aria-label="会话栅格预览">raster:{target.id}</div>
  ),
}));

function json(body: unknown): Response { return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => body } as Response; }
function mockFiles(entry = browserEntry) {
  vi.mocked(fetch).mockImplementation(async (input) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname === '/api/runs/run-1') return json(editableRun);
    return json(url.pathname.endsWith('/file') ? browserDocument(entry) : browserListing(entry));
  });
}
async function select(name = 'source.csv') {
  const listing = screen.getByRole('region', { name: '文件列表' });
  fireEvent.click(await within(listing).findByRole('button', { name: new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) }));
  await screen.findByText(/group,value\s+A,10/);
}
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: { ...emptySession(), draft: '保留原草稿' } } });
  useReferenceStore.getState().reset(); useFileStore.getState().reset();
  useWorkbenchStore.getState().openFilesBrowser('uploads');
});
afterEach(() => useChatStore.getState().bindUser(null));

describe('owned session and upload browser', () => {
  it('quotes only the explicit version and keeps the existing chat draft unchanged', async () => {
    mockFiles(); render(<SessionFileBrowserDialog />);
    await select();
    fireEvent.click(screen.getByRole('button', { name: '引用到对话' }));
    expect(useWorkbenchStore.getState().filesBrowserOpen).toBe(false);
    expect(useChatStore.getState().sessions.s.draft).toBe('保留原草稿');
    expect(Object.values(useReferenceStore.getState().sessions.s)[0].reference).toEqual(browserEntry.reference);
    expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
  });
  it('renders HTML-looking file text without executing or embedding it', async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = new URL(String(input), location.origin);
      return json(url.pathname.endsWith('/file') ? browserDocument(browserEntry, '<img src=x onerror="window.__fileXss=1"><script>bad()</script>') : browserListing());
    });
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '文件列表' });
    fireEvent.click(await within(listing).findByRole('button', { name: /source.csv/ }));
    await screen.findByText('<img src=x onerror="window.__fileXss=1"><script>bad()</script>');
    const preview = screen.getByRole('region', { name: '文件预览' });
    expect(preview.querySelector('img,script,iframe')).toBeNull();
    expect((window as unknown as { __fileXss?: number }).__fileXss).toBeUndefined();
  });
  it('does not bypass the review path for existing media attachments', async () => {
    const entry: BrowserEntry = { ...browserEntry, name: 'recording.wav', path: 'attachments/attachment-1', source: 'attachment',
      reference: null, attachment_id: 'attachment-1', session_id: 's', content_type: 'audio/wav' };
    mockFiles(entry); render(<SessionFileBrowserDialog />);
    await select('recording.wav');
    expect(screen.queryByRole('button', { name: '引用到对话' })).toBeNull();
    expect(screen.getByRole('button', { name: '去原对话查看' })).toBeTruthy();
    expect(useReferenceStore.getState().sessions.s).toBeUndefined();
  });
  it('blocks copying over a browser draft before issuing a write request', async () => {
    mockFiles(); useWorkbenchStore.getState().selectRun('run-1');
    const key = useFileStore.getState().create('s', 'run-1', 'source.csv');
    useFileStore.getState().setText(key, 'unsaved draft');
    render(<SessionFileBrowserDialog />); await select();
    await waitFor(() => expect(screen.getByRole('button', { name: '复制到当前任务' }).hasAttribute('disabled')).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: '复制到当前任务' }));
    await screen.findByText('该路径已有未保存草稿，请先保存或换个名称。');
    expect(useFileStore.getState().documents[fileKey('s', 'run-1', 'source.csv')].text).toBe('unsaved draft');
    expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
  });
  it('rejects a preview with mismatched filename or version', async () => {
    vi.mocked(fetch).mockImplementation(async (input) => json(new URL(String(input), location.origin).pathname.endsWith('/file')
      ? { ...browserDocument(), sha256: 'c'.repeat(64) } : browserListing()));
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '文件列表' });
    fireEvent.click(await within(listing).findByRole('button', { name: /source.csv/ }));
    await screen.findByText('文件预览已过期，请刷新后重试。');
    expect(screen.getByRole('button', { name: '引用到对话' }).hasAttribute('disabled')).toBe(true);
  });
  it('does not let an old-user preview reappear after an identity change', async () => {
    let resolve!: (value: Response) => void;
    vi.mocked(fetch).mockImplementation(async (input) => new URL(String(input), location.origin).pathname.endsWith('/file')
      ? new Promise<Response>((done) => { resolve = done; }) : json(browserListing()));
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '文件列表' });
    fireEvent.click(await within(listing).findByRole('button', { name: /source.csv/ }));
    await waitFor(() => expect(resolve).toBeTypeOf('function'));
    await act(async () => { useChatStore.getState().bindUser(2); resolve(json(browserDocument(browserEntry, 'PRIVATE OLD USER'))); });
    expect(screen.queryByText('PRIVATE OLD USER')).toBeNull();
    expect(useReferenceStore.getState().sessions).toEqual({});
    expect(useWorkbenchStore.getState().filesBrowserOpen).toBe(false);
  });
  it('hides messages.jsonl and labels internal session folders cleanly', async () => {
    useWorkbenchStore.getState().openFilesBrowser('session');
    const rootListing = {
      space: 'session', session_id: 's', path: '', truncated: false,
      entries: [
        { ...browserEntry, name: 'skill_inputs', path: 'skill_inputs', kind: 'directory', source: 'folder', size_bytes: null, content_type: '', reference: null },
        { ...browserEntry, name: 'run_files', path: 'run_files', kind: 'directory', source: 'folder', size_bytes: null, content_type: '', reference: null },
        { ...browserEntry, name: 'artifacts', path: 'artifacts', kind: 'directory', source: 'folder', size_bytes: null, content_type: '', reference: null },
        { ...browserEntry, name: 'messages.jsonl', path: 'messages.jsonl', kind: 'file', source: 'history', size_bytes: 120, content_type: 'application/x-ndjson', reference: null },
      ],
    };
    vi.mocked(fetch).mockResolvedValue(json(rootListing));
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '文件列表' });
    await within(listing).findByText('输出文件');
    expect(within(listing).getByText('输入文件')).toBeTruthy();
    expect(within(listing).getByText('中间文件')).toBeTruthy();
    expect(within(listing).queryByText('messages.jsonl')).toBeNull();
  });
  it('renders an inline image preview for jpg entries instead of binary fallback text', async () => {
    useWorkbenchStore.getState().openFilesBrowser('session');
    const jpgEntry: BrowserEntry = {
      ...browserEntry, name: 'photo.jpg', path: 'skill_inputs/attachment/att-1',
      source: 'attachment', reference: null, attachment_id: 'att-1', session_id: 's', content_type: 'image/jpeg',
    };
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/file')) {
        return json({ ...browserDocument(jpgEntry), text: null, reason: '此文件不是可直接显示的UTF-8文本，可下载或作为版本输入引用。' });
      }
      return json({ ...browserListing(jpgEntry), space: 'session' });
    });
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '文件列表' });
    fireEvent.click(await within(listing).findByRole('button', { name: /photo\.jpg/ }));
    const preview = screen.getByRole('region', { name: '文件预览' });
    const img = await within(preview).findByRole('img', { name: 'photo.jpg' });
    expect(img.getAttribute('src')).toBe('/api/session-files/s/content?space=session&path=skill_inputs%2Fattachment%2Fatt-1');
    expect(within(preview).queryByText(/UTF-8文本/)).toBeNull();
  });

  it('renders inline vector/raster previews directly for .shp and .tif instead of UTF-8 fallback', async () => {
    useWorkbenchStore.getState().openFilesBrowser('session');
    const shpEntry: BrowserEntry = {
      ...browserEntry, name: 'taixing.shp', path: 'skill_inputs/upload/asset-shp',
      source: 'upload', content_type: 'application/octet-stream',
      reference: { kind: 'data', id: 'a'.repeat(32), sha256: 'b'.repeat(64) },
    };
    const tifEntry: BrowserEntry = {
      ...browserEntry, name: 'ndvi.tif', path: 'skill_inputs/upload/asset-tif',
      source: 'upload', content_type: 'image/tiff',
      reference: { kind: 'data', id: 'c'.repeat(32), sha256: 'd'.repeat(64) },
    };
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/file')) {
        const entry = url.searchParams.get('path')?.includes('tif') ? tifEntry : shpEntry;
        return json({ ...browserDocument(entry), text: null, reason: '此文件不是可直接显示的UTF-8文本，可下载或作为版本输入引用。' });
      }
      if (url.pathname.includes('/preview')) {
        return json({
          kind: 'geojson',
          truncated: false,
          reason: '',
          asset: {
            source: 'data', id: 'a'.repeat(32), run_id: null, session_id: 's',
            filename: 'taixing.shp', content_type: 'application/geo+json', kind: 'geojson',
            size_bytes: 100, sha256: 'b'.repeat(64), metadata: {},
          },
          artifact: null,
          data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [120, 32] } }] },
          metadata: {},
        });
      }
      return json({ ...browserListing(shpEntry), entries: [shpEntry, tifEntry], space: 'session' });
    });

    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '文件列表' });
    expect(await within(listing).findByRole('button', { name: '在地图中打开 taixing.shp' })).toBeTruthy();
    expect(within(listing).getByRole('button', { name: '在地图中打开 ndvi.tif' })).toBeTruthy();

    fireEvent.click(within(listing).getByRole('button', { name: /^taixing\.shp/ }));
    const preview = screen.getByRole('region', { name: '文件预览' });
    expect(await within(preview).findByLabelText('会话矢量预览')).toBeTruthy();
    expect(within(preview).queryByText(/UTF-8文本/)).toBeNull();
    expect(within(preview).getByRole('button', { name: '在地图中打开' })).toBeTruthy();

    fireEvent.click(within(listing).getByRole('button', { name: /^ndvi\.tif/ }));
    expect(await within(preview).findByLabelText('会话栅格预览')).toBeTruthy();
    expect(within(preview).queryByText(/UTF-8文本/)).toBeNull();

    // Direct open from list row without needing preview button
    fireEvent.click(within(listing).getByRole('button', { name: '在地图中打开 taixing.shp' }));
    await waitFor(() => {
      expect(useMapStore.getState().sessions.s?.layers).toHaveLength(1);
      expect(useWorkbenchStore.getState().activeTab).toBe('map');
    });
  });

  it('toggles referenced state when already quoted in the current session', async () => {
    mockFiles();
    useReferenceStore.getState().add('s', browserEntry.reference!, browserEntry.name, browserEntry.size_bytes ?? 0);
    render(<SessionFileBrowserDialog />);
    await select();
    const cancelRefBtn = await screen.findByRole('button', { name: '已引用（点击取消）' });
    fireEvent.click(cancelRefBtn);
    expect(useReferenceStore.getState().sessions.s).toEqual({});
    expect(await screen.findByRole('button', { name: '引用到对话' })).toBeTruthy();
  });
});
