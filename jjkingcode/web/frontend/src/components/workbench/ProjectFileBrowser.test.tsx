import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ProjectFileBrowser } from './ProjectFileBrowser';
import { ChatArea } from '@/components/chat/ChatArea';
import { useProjectStore } from '@/store/useProjectStore';
import { useChatStore } from '@/store/useChatStore';
import { useMapStore } from '@/store/useMapStore';
import { useSessionStore } from '@/store/useSessionStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { emptySession } from '@/store/chatReducer';

vi.mock('@/components/viewers/VectorAssetViewer', () => ({
  VectorAssetViewer: ({ data }: { data: { features?: unknown[] } }) => (
    <div aria-label="矢量预览画布">features:{data?.features?.length ?? 0}</div>
  ),
}));

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('ProjectFileBrowser and 3B-2 concurrency notice', () => {
  beforeEach(() => {
    useProjectStore.setState({
      projects: [{
        id: 'proj-1',
        name: 'taixing',
        root_path: '/data/taixing',
        created_at: 1,
        last_opened_at: 1,
        session_count: 2,
        active_run_count: 1,
      }],
      activeProjectId: 'proj-1',
      loading: false,
      error: null,
    });
    useChatStore.getState().bindUser(1);
    useChatStore.setState({
      activeSessionId: 's1',
      sessions: { s1: emptySession() },
    });
  });

  afterEach(() => {
    useProjectStore.getState().reset();
    useSessionStore.getState().reset();
    useChatStore.getState().bindUser(null);
  });

  it('lists project files, edits text, and inserts @path into chat draft', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/projects/proj-1/files')) {
        return jsonResponse({
          project_id: 'proj-1',
          project_name: 'taixing',
          root_path: '/data/taixing',
          path: '',
          entries: [{
            name: 'README.md',
            path: 'README.md',
            kind: 'file',
            size_bytes: 12,
            content_type: 'text/markdown',
            editable: true,
            modified_at: 100,
          }],
          truncated: false,
        });
      }
      if (url.includes('/api/projects/proj-1/file') && (!init?.method || init.method === 'GET')) {
        return jsonResponse({
          path: 'README.md',
          name: 'README.md',
          kind: 'text',
          content_type: 'text/markdown',
          size_bytes: 12,
          sha256: 'a'.repeat(64),
          editable: true,
          text: '# Initial note',
          truncated: false,
        });
      }
      if (url.includes('/api/projects/proj-1/file') && init?.method === 'PUT') {
        return jsonResponse({ path: 'README.md', sha256: 'b'.repeat(64), size_bytes: 14, saved: true });
      }
      return jsonResponse({ error: 'unexpected' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ProjectFileBrowser />);
    const fileBtn = await screen.findByRole('button', { name: /README\.md/ });
    fireEvent.click(fileBtn);

    const editor = await screen.findByLabelText('项目文本编辑器') as HTMLTextAreaElement;
    expect(editor.value).toBe('# Initial note');
    fireEvent.change(editor, { target: { value: '# Updated note' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByText('已保存');
    fireEvent.click(screen.getByRole('button', { name: '引用到对话' }));
    expect(useChatStore.getState().sessions.s1.draft).toContain('@README.md');
  });

  it('does not display the 3B-2 concurrency warning banner in ChatArea even when sibling session is running', async () => {
    useSessionStore.setState({
      sessions: [
        { id: 's1', project_id: 'proj-1', title: '当前对话', created_at: 1, last_active: 1, message_count: 0, folder_id: null, busy: false },
        { id: 's2', project_id: 'proj-1', title: '遥感下载', created_at: 1, last_active: 2, message_count: 1, folder_id: null, busy: true },
      ],
    });
    render(<ChatArea />);
    await waitFor(() => {
      expect(screen.queryByText(/另有 1 个对话正在运行/)).toBeNull();
      expect(screen.queryByRole('button', { name: '遥感下载' })).toBeNull();
    });
  });

  it('opens template only on 404 and preserves server error on 500 without clobbering', async () => {
    let fileStatus = 500;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/projects/proj-1/files')) {
        return jsonResponse({ project_id: 'proj-1', project_name: 'taixing', root_path: '/data/taixing', path: '', entries: [], truncated: false });
      }
      if (url.includes('/api/projects/proj-1/file')) {
        return jsonResponse(fileStatus === 404 ? { error: 'not found' } : { error: 'internal error' }, fileStatus);
      }
      return jsonResponse({ error: 'unexpected' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ProjectFileBrowser />);
    const agentsBtn = await screen.findByRole('button', { name: /AGENTS\.md/ });
    fireEvent.click(agentsBtn);
    await screen.findByText('internal error');
    expect(screen.queryByLabelText('项目文本编辑器')).toBeNull();

    fileStatus = 404;
    fireEvent.click(agentsBtn);
    const editor = await screen.findByLabelText('项目文本编辑器') as HTMLTextAreaElement;
    expect(editor.value).toContain('# 项目规则 (AGENTS.md)');
  });

  it('aborts stale file fetch when another file is requested before the first finishes', async () => {
    const signals: AbortSignal[] = [];
    let resolveFirst!: (resp: Response) => void;
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/projects/proj-1/files')) {
        return Promise.resolve(jsonResponse({
          project_id: 'proj-1', project_name: 'taixing', root_path: '/data/taixing', path: '',
          entries: [
            { path: 'a.txt', name: 'a.txt', kind: 'file', size_bytes: 1, content_type: 'text/plain', editable: true, modified_at: 1 },
            { path: 'b.txt', name: 'b.txt', kind: 'file', size_bytes: 1, content_type: 'text/plain', editable: true, modified_at: 1 },
          ],
          truncated: false,
        }));
      }
      if (url.includes('path=a.txt')) {
        if (init?.signal) signals.push(init.signal);
        return new Promise<Response>((resolve) => { resolveFirst = resolve; });
      }
      if (url.includes('path=b.txt')) {
        return Promise.resolve(jsonResponse({
          path: 'b.txt', name: 'b.txt', kind: 'text', content_type: 'text/plain',
          size_bytes: 6, sha256: 'b'.repeat(64), editable: true, text: 'from-b', truncated: false,
        }));
      }
      return Promise.resolve(jsonResponse({ error: 'unexpected' }, 404));
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ProjectFileBrowser />);
    const btnA = await screen.findByRole('button', { name: /a\.txt/ });
    const btnB = await screen.findByRole('button', { name: /b\.txt/ });
    fireEvent.click(btnA);
    fireEvent.click(btnB);
    expect(signals[0]?.aborted).toBe(true);
    const editor = await screen.findByLabelText('项目文本编辑器') as HTMLTextAreaElement;
    expect(editor.value).toBe('from-b');
    resolveFirst(jsonResponse({
      path: 'a.txt', name: 'a.txt', kind: 'text', content_type: 'text/plain',
      size_bytes: 6, sha256: 'a'.repeat(64), editable: true, text: 'from-a', truncated: false,
    }));
    await waitFor(() => expect((screen.getByLabelText('项目文本编辑器') as HTMLTextAreaElement).value).toBe('from-b'));
  });

  it('collapses and expands the left directory list and supports fullscreen file dialog without duplicate editors', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/projects/proj-1/files')) {
        return jsonResponse({
          project_id: 'proj-1',
          project_name: 'taixing',
          root_path: '/data/taixing',
          path: '',
          entries: [{
            name: 'notes.md',
            path: 'docs/notes.md',
            kind: 'file',
            size_bytes: 20,
            content_type: 'text/markdown',
            editable: true,
            modified_at: 100,
          }],
          truncated: false,
        });
      }
      if (url.includes('/api/projects/proj-1/file')) {
        return jsonResponse({
          path: 'docs/notes.md',
          name: 'notes.md',
          kind: 'text',
          content_type: 'text/markdown',
          size_bytes: 20,
          sha256: 'c'.repeat(64),
          editable: true,
          text: '# Field note',
          truncated: false,
        });
      }
      return jsonResponse({ error: 'unexpected' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ProjectFileBrowser />);
    const fileBtn = await screen.findByRole('button', { name: /notes\.md/ });
    expect(screen.getByText('notes.md')).toBeTruthy();

    fireEvent.click(fileBtn);
    await screen.findByLabelText('项目文本编辑器');

    const collapseBtn = screen.getByRole('button', { name: '收起文件列表' });
    fireEvent.click(collapseBtn);
    expect(screen.queryByRole('button', { name: /notes\.md/ })).toBeNull();

    const expandBtn = screen.getByRole('button', { name: '展开文件列表' });
    fireEvent.click(expandBtn);
    expect(screen.getByRole('button', { name: /notes\.md/ })).toBeTruthy();

    const fullscreenBtn = screen.getByRole('button', { name: '全屏查看文件' });
    fireEvent.click(fullscreenBtn);

    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('docs/notes.md');
    expect(screen.getAllByLabelText('项目文本编辑器')).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.getAllByLabelText('项目文本编辑器')).toHaveLength(1);
  });

  it('renders inline vector preview and supports opening .shp directly in the map tab', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/projects/proj-1/files')) {
        return jsonResponse({
          project_id: 'proj-1',
          project_name: 'taixing',
          root_path: '/data/taixing',
          path: '',
          entries: [{
            name: 'boundary.shp',
            path: 'boundary.shp',
            kind: 'file',
            size_bytes: 5120,
            content_type: 'application/octet-stream',
            editable: false,
            modified_at: 100,
          }],
          truncated: false,
        });
      }
      if (url.includes('/api/projects/proj-1/file')) {
        return jsonResponse({
          path: 'boundary.shp',
          name: 'boundary.shp',
          kind: 'geojson',
          content_type: 'application/geo+json',
          size_bytes: 5120,
          sha256: null,
          editable: false,
          text: null,
          truncated: false,
          data: {
            type: 'FeatureCollection',
            features: [{ type: 'Feature', properties: { name: '东区' }, geometry: { type: 'Point', coordinates: [120.1, 32.1] } }],
          },
          vector_meta: { format: 'shapefile', source_crs: 'EPSG:4326', feature_count: 1, warnings: [] },
        });
      }
      return jsonResponse({ error: 'unexpected' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ProjectFileBrowser />);
    fireEvent.click(await screen.findByRole('button', { name: /^boundary\.shp/ }));
    expect(await screen.findByLabelText('矢量预览画布')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '在地图中打开' }));
    await waitFor(() => {
      expect(useMapStore.getState().sessions.s1.layers).toHaveLength(1);
      expect(useMapStore.getState().sessions.s1.layers[0].label).toBe('boundary.shp');
      expect(useWorkbenchStore.getState().activeTab).toBe('map');
    });
  });

  it('opens .tif and .shp rows directly in the map tab from the directory list without opening preview first', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/projects/proj-1/files')) {
        return jsonResponse({
          project_id: 'proj-1',
          project_name: 'taixing',
          root_path: '/data/taixing',
          path: '',
          entries: [
            {
              name: 'rx.tif',
              path: 'rx.tif',
              kind: 'file',
              size_bytes: 2048000,
              content_type: 'image/tiff',
              editable: false,
              modified_at: 100,
            },
            {
              name: 'parcels.shp',
              path: 'parcels.shp',
              kind: 'file',
              size_bytes: 5120,
              content_type: 'application/octet-stream',
              editable: false,
              modified_at: 100,
            },
          ],
          truncated: false,
        });
      }
      if (url.includes('/api/projects/proj-1/raster-info')) {
        return jsonResponse({
          asset_id: 'proj-1',
          filename: 'rx.tif',
          sha256: 'e'.repeat(64),
          driver: 'GTiff',
          width: 100,
          height: 100,
          pixel_count: 10000,
          crs: 'EPSG:4326',
          bounds: [119.86, 33.18, 119.87, 33.19],
          bounds_wgs84: [119.86, 33.18, 119.87, 33.19],
          transform: [0.0001, 0, 119.86, 0, -0.0001, 33.19],
          bands: [{ index: 1, dtype: 'float32', color_interpretation: 'gray', scale: 1, offset: 0, p2: 0.1, p98: 0.8, valid_pixels: 100 }],
        });
      }
      if (url.includes('/api/projects/proj-1/file')) {
        return jsonResponse({
          path: 'parcels.shp',
          name: 'parcels.shp',
          kind: 'geojson',
          content_type: 'application/geo+json',
          size_bytes: 5120,
          sha256: null,
          editable: false,
          text: null,
          truncated: false,
          data: {
            type: 'FeatureCollection',
            features: [{ type: 'Feature', properties: { plot: 'P1' }, geometry: { type: 'Point', coordinates: [120.1, 32.1] } }],
          },
        });
      }
      return jsonResponse({ error: 'unexpected' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ProjectFileBrowser />);
    fireEvent.click(await screen.findByRole('button', { name: '在地图中打开 rx.tif' }));
    await waitFor(() => {
      expect(useMapStore.getState().sessions.s1.rasterLayers).toHaveLength(1);
      expect(useMapStore.getState().sessions.s1.rasterLayers[0].label).toBe('rx.tif');
      expect(useWorkbenchStore.getState().activeTab).toBe('map');
    });

    fireEvent.click(screen.getByRole('button', { name: '在地图中打开 parcels.shp' }));
    await waitFor(() => {
      expect(useMapStore.getState().sessions.s1.layers).toHaveLength(1);
      expect(useMapStore.getState().sessions.s1.layers[0].label).toBe('parcels.shp');
    });
  });

  it('preserves entered subdirectory and selected file across unmount/remount after opening in map', async () => {
    const requestedPaths: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/projects/proj-1/files')) {
        const parsed = new URL(url, 'http://localhost');
        const reqPath = parsed.searchParams.get('path') ?? '';
        requestedPaths.push(reqPath);
        if (reqPath === '') {
          return jsonResponse({
            project_id: 'proj-1',
            project_name: 'taixing',
            root_path: '/data/taixing',
            path: '',
            entries: [{
              name: 'geo_data',
              path: 'geo_data',
              kind: 'directory',
              size_bytes: null,
              content_type: 'inode/directory',
              editable: false,
              modified_at: 100,
            }],
            truncated: false,
          });
        }
        if (reqPath === 'geo_data') {
          return jsonResponse({
            project_id: 'proj-1',
            project_name: 'taixing',
            root_path: '/data/taixing',
            path: 'geo_data',
            entries: [{
              name: 'sub',
              path: 'geo_data/sub',
              kind: 'directory',
              size_bytes: null,
              content_type: 'inode/directory',
              editable: false,
              modified_at: 100,
            }],
            truncated: false,
          });
        }
        if (reqPath === 'geo_data/sub') {
          return jsonResponse({
            project_id: 'proj-1',
            project_name: 'taixing',
            root_path: '/data/taixing',
            path: 'geo_data/sub',
            entries: [{
              name: 'field.shp',
              path: 'geo_data/sub/field.shp',
              kind: 'file',
              size_bytes: 2048,
              content_type: 'application/octet-stream',
              editable: false,
              modified_at: 100,
            }],
            truncated: false,
          });
        }
      }
      if (url.includes('/api/projects/proj-1/file')) {
        return jsonResponse({
          path: 'geo_data/sub/field.shp',
          name: 'field.shp',
          kind: 'geojson',
          content_type: 'application/geo+json',
          size_bytes: 2048,
          sha256: null,
          editable: false,
          text: null,
          truncated: false,
          data: {
            type: 'FeatureCollection',
            features: [{ type: 'Feature', properties: { name: '地块1' }, geometry: { type: 'Point', coordinates: [120.1, 32.1] } }],
          },
        });
      }
      return jsonResponse({ error: 'unexpected' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    const view = render(<ProjectFileBrowser />);
    fireEvent.click(await screen.findByRole('button', { name: /geo_data/ }));
    fireEvent.click(await screen.findByRole('button', { name: /sub/ }));
    fireEvent.click(await screen.findByRole('button', { name: /^field\.shp/ }));
    expect(await screen.findByLabelText('矢量预览画布')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '在地图中打开' }));
    await waitFor(() => {
      expect(useWorkbenchStore.getState().activeTab).toBe('map');
    });

    requestedPaths.length = 0;
    view.unmount();

    render(<ProjectFileBrowser />);
    await screen.findByRole('button', { name: /^field\.shp/ });
    expect(requestedPaths).toEqual(['geo_data/sub']);
    expect(requestedPaths).not.toContain('');
    expect(await screen.findByLabelText('矢量预览画布')).toBeTruthy();
  });
});
