import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { FilesTab } from './FilesTab';
import { useChatStore } from '@/store/useChatStore';
import { useProjectStore } from '@/store/useProjectStore';
import { useReferenceStore } from '@/store/useReferenceStore';
import { useSessionStore } from '@/store/useSessionStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { emptySession } from '@/store/chatReducer';

const SHA_ART_1 = 'a'.repeat(64);
const SHA_PDF_1 = 'b'.repeat(64);
const SHA_OLD = 'c'.repeat(64);

vi.mock('@/components/viewers/VectorAssetViewer', () => ({
  VectorAssetViewer: ({ data }: { data: { features?: unknown[] } }) => (
    <div aria-label="矢量预览画布">features:{data?.features?.length ?? 0}</div>
  ),
}));

vi.mock('@/components/viewers/RasterAssetViewer', () => ({
  RasterAssetViewer: ({ target }: { target: { id: string } }) => (
    <div aria-label="栅格预览画布">raster:{target.id}</div>
  ),
}));

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('FilesTab unified layout and auto-preview', () => {
  beforeEach(() => {
    useProjectStore.setState({
      projects: [{
        id: 'proj-1',
        name: 'taixing',
        root_path: '/data/taixing',
        created_at: 1,
        last_opened_at: 1,
        session_count: 1,
        active_run_count: 0,
      }],
      activeProjectId: 'proj-1',
      loading: false,
      error: null,
    });
    useChatStore.getState().bindUser(null);
    useChatStore.getState().bindUser(1);
    useChatStore.setState({
      activeSessionId: 's1',
      sessions: { s1: emptySession() },
    });
    useWorkbenchStore.getState().reset();
    useWorkbenchStore.setState({
      filesSection: 'output',
      scope: 'session',
      selectedRunId: null,
    });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    useWorkbenchStore.getState().reset();
    useProjectStore.getState().reset();
    useReferenceStore.getState().reset();
    useSessionStore.getState().reset();
    useChatStore.getState().bindUser(null);
  });

  it('uses 输出文件 label, omits 中间文件 tab, avoids PreviewTabs blank gap on backToArtifacts, and auto-previews artifacts inline', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/artifacts?')) {
        return jsonResponse({
          artifacts: [{
            id: 'art-1',
            run_id: 'run-1',
            session_id: 's1',
            kind: 'text',
            filename: 'summary.md',
            content_type: 'text/markdown',
            size_bytes: 256,
            sha256: SHA_ART_1,
            scope_key: null,
            metadata: { title: '分析报告.md' },
            created_at: 1,
          }],
        });
      }
      if (url.includes('/api/artifacts/art-1/preview')) {
        return jsonResponse({
          asset: {
            source: 'artifact',
            id: 'art-1',
            run_id: 'run-1',
            session_id: 's1',
            filename: 'summary.md',
            content_type: 'text/markdown',
            kind: 'text',
            size_bytes: 256,
            sha256: SHA_ART_1,
            metadata: { title: '分析报告.md' },
          },
          artifact: null,
          truncated: false,
          reason: '',
          kind: 'text',
          text: '# 产量汇总\n\n泰兴示范区长势正常。',
        });
      }
      return jsonResponse({});
    }));

    // Simulate user previously opening a preview tab and clicking "← 文件列表" (backToArtifacts)
    useWorkbenchStore.getState().openPreview('data', 'd-old', SHA_OLD, 'taixing_boundary.shp');
    useWorkbenchStore.getState().backToArtifacts();

    render(<FilesTab />);

    const categoryTabs = screen.getByRole('tablist', { name: '文件分类' });
    expect(within(categoryTabs).getByRole('tab', { name: '输出文件' })).toBeTruthy();
    expect(within(categoryTabs).queryByRole('tab', { name: '中间文件' })).toBeNull();
    expect(within(categoryTabs).queryByRole('tab', { name: '结果文件' })).toBeNull();
    expect(within(categoryTabs).queryByRole('tab', { name: '已发布结果' })).toBeNull();

    // PreviewTabs strip stays shrink-0 instead of flex-1 when activePreviewKey is null
    const oldTab = screen.getByText('taixing_boundary.shp');
    const previewTabsRoot = oldTab.closest('div.shrink-0');
    expect(previewTabsRoot).toBeTruthy();
    expect(previewTabsRoot?.className).not.toContain('flex-1');

    const listing = await screen.findByRole('region', { name: '文件列表' });
    const grid = listing.parentElement;
    expect(grid?.className).toContain('md:grid-cols-[minmax(150px,196px)_minmax(0,1fr)]');

    const rowButton = await within(listing).findByRole('button', { name: /分析报告\.md/ });
    expect(within(listing).queryByRole('button', { name: '预览' })).toBeNull();

    fireEvent.click(rowButton);

    // Inline auto-preview renders without opening a PreviewTab
    expect(useWorkbenchStore.getState().activePreviewKey).toBeNull();
    const previewPane = screen.getByRole('region', { name: '文件预览' });
    await within(previewPane).findByText(/泰兴示范区长势正常/);
    expect(within(previewPane).queryByRole('button', { name: '预览' })).toBeNull();

    // Collapse/expand directory works cleanly
    fireEvent.click(screen.getByRole('button', { name: '收起文件列表' }));
    expect(screen.queryByRole('region', { name: '文件列表' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开文件列表' }));
    expect(screen.getByRole('region', { name: '文件列表' })).toBeTruthy();

    // Fullscreen dialog opens without duplicate editors or crashes
    fireEvent.click(screen.getByRole('button', { name: '全屏查看文件' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText(/泰兴示范区长势正常/);
  });

  it('auto-previews non-image rich files like PDF inline in 输入文件 without a 预览 button', async () => {
    useWorkbenchStore.setState({ filesSection: 'input' });

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/session-files/s1?') && url.includes('path=skill_inputs')) {
        return jsonResponse({
          session_id: 's1',
          space: 'session',
          path: 'skill_inputs',
          truncated: false,
          entries: [{
            name: 'field_report.pdf',
            path: 'skill_inputs/field_report.pdf',
            kind: 'file',
            source: 'input',
            size_bytes: 1024,
            content_type: 'application/pdf',
            reference: { kind: 'data', id: 'data-pdf-1', sha256: SHA_PDF_1 },
            artifact_id: null,
            attachment_id: null,
            session_id: 's1',
            run_id: null,
            editable: false,
          }],
        });
      }
      if (url.includes('/api/session-files/s1/file')) {
        return jsonResponse({
          name: 'field_report.pdf',
          sha256: SHA_PDF_1,
          text: null,
          truncated: false,
          reason: 'Binary PDF file',
        });
      }
      if (url.includes('/api/data-assets/data-pdf-1/preview')) {
        return jsonResponse({
          asset: {
            source: 'data',
            id: 'data-pdf-1',
            run_id: null,
            session_id: 's1',
            filename: 'field_report.pdf',
            content_type: 'application/pdf',
            kind: 'document',
            size_bytes: 1024,
            sha256: SHA_PDF_1,
            metadata: {},
          },
          artifact: null,
          truncated: false,
          reason: '',
          kind: 'document',
          page: 1,
          page_count: 3,
          status: 'text_extracted',
          text: '水稻苗情监测第一页内容',
        });
      }
      return jsonResponse({});
    }));

    render(<FilesTab />);

    const listing = await screen.findByRole('region', { name: '文件列表' });
    const grid = listing.parentElement;
    expect(grid?.className).toContain('md:grid-cols-[minmax(150px,196px)_minmax(0,1fr)]');

    const pdfBtn = await within(listing).findByRole('button', { name: /field_report\.pdf/ });
    fireEvent.click(pdfBtn);

    const previewPane = screen.getByRole('region', { name: '文件预览' });
    await waitFor(() => {
      expect(within(previewPane).getByText('水稻苗情监测第一页内容')).toBeTruthy();
    });
    expect(within(previewPane).queryByRole('button', { name: '预览' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '收起文件列表' }));
    expect(screen.queryByRole('region', { name: '文件列表' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开文件列表' }));
    expect(screen.getByRole('region', { name: '文件列表' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '全屏查看文件' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('水稻苗情监测第一页内容');
  });

  it('shows flat workspace run_files in 输出文件 with inline preview and project jump', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/artifacts?')) {
        return jsonResponse({ artifacts: [] });
      }
      if (url.includes('/api/session-files/s1?') && url.includes('path=run_files') && url.includes('flat=1')) {
        return jsonResponse({
          session_id: 's1',
          space: 'session',
          path: 'run_files',
          truncated: false,
          entries: [{
            name: 'outputs/notes.md',
            path: 'run_files/run-1/outputs/notes.md',
            kind: 'file',
            source: 'run',
            size_bytes: 42,
            content_type: '',
            reference: null,
            artifact_id: null,
            attachment_id: null,
            session_id: null,
            run_id: 'run-1',
            editable: true,
          }],
        });
      }
      if (url.includes('/api/session-files/s1/file')) {
        return jsonResponse({
          name: 'notes.md',
          sha256: SHA_ART_1,
          text: '# 中间笔记\n内容正常',
          truncated: false,
          reason: '',
        });
      }
      if (url.includes('/api/projects/proj-1/files')) {
        return jsonResponse({
          project_id: 'proj-1',
          project_name: 'taixing',
          root_path: '/data/taixing',
          path: 'outputs',
          entries: [{
            name: 'notes.md',
            path: 'outputs/notes.md',
            kind: 'file',
            size_bytes: 42,
            content_type: 'text/markdown',
            editable: true,
            modified_at: 100,
          }],
          truncated: false,
        });
      }
      if (url.includes('/api/projects/proj-1/file')) {
        return jsonResponse({
          path: 'outputs/notes.md',
          name: 'notes.md',
          kind: 'text',
          content_type: 'text/markdown',
          size_bytes: 42,
          sha256: SHA_ART_1,
          editable: true,
          text: '# 中间笔记\n内容正常',
          truncated: false,
        });
      }
      return jsonResponse({});
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<FilesTab />);

    const listing = await screen.findByRole('region', { name: '文件列表' });
    const fileBtn = await within(listing).findByRole('button', { name: /outputs\/notes\.md/ });
    fireEvent.click(fileBtn);

    const previewPane = screen.getByRole('region', { name: '文件预览' });
    await within(previewPane).findByText(/中间笔记/);

    fireEvent.click(within(previewPane).getByRole('button', { name: '在项目文件中编辑' }));
    expect(useWorkbenchStore.getState().filesSection).toBe('project');
    const editor = await screen.findByLabelText('项目文本编辑器') as HTMLTextAreaElement;
    expect(editor.value).toContain('中间笔记');
    expect(useWorkbenchStore.getState().projectFocusPath).toBeNull();
  });

  it('preserves 历史上传记录 inputSource across unmount and remount', async () => {
    useWorkbenchStore.setState({ filesSection: 'input' });

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/session-files/s1?') && url.includes('space=uploads')) {
        return jsonResponse({
          session_id: 's1',
          space: 'uploads',
          path: '',
          truncated: false,
          entries: [],
        });
      }
      if (url.includes('/api/session-files/s1?') && url.includes('path=skill_inputs')) {
        return jsonResponse({
          session_id: 's1',
          space: 'session',
          path: 'skill_inputs',
          truncated: false,
          entries: [],
        });
      }
      return jsonResponse({});
    }));

    const view = render(<FilesTab />);
    const historyTab = await screen.findByRole('tab', { name: '历史上传记录' });
    fireEvent.click(historyTab);
    expect(historyTab.getAttribute('aria-selected')).toBe('true');

    view.unmount();
    render(<FilesTab />);
    const remountedHistoryTab = await screen.findByRole('tab', { name: '历史上传记录' });
    expect(remountedHistoryTab.getAttribute('aria-selected')).toBe('true');
  });
});
