import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { Sidebar } from './Sidebar';
import { useChatStore } from '@/store/useChatStore';
import { useProjectStore } from '@/store/useProjectStore';
import { useSessionStore } from '@/store/useSessionStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { emptySession } from '@/store/chatReducer';

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Sidebar unified layout and conversation controls', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', class {
      observe() {}
      unobserve() {}
      disconnect() {}
    });
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/platform/capabilities')) {
        return jsonResponse({ agri: true, map: true });
      }
      if (url.includes('/api/projects/browse')) {
        return jsonResponse({
          path: '/home/joe/vscode/post_graduate/agri_sturctred_note/__pycache__',
          parent: '/home/joe/vscode/post_graduate/agri_sturctred_note',
          entries: [],
        });
      }
      return jsonResponse({});
    }));

    useProjectStore.setState({
      projects: [{
        id: 'proj-1',
        name: 'agri_sturctred_note',
        root_path: '/home/joe/vscode/post_graduate/agri_sturctred_note',
        created_at: 1,
        last_opened_at: 1,
        session_count: 2,
        active_run_count: 0,
      }, {
        id: 'proj-2',
        name: 'other_project',
        root_path: '/home/joe/other_project',
        created_at: 2,
        last_opened_at: 2,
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
    useSessionStore.setState({
      sessions: [
        { id: 's1', title: '1', folder_id: null, created_at: 1, last_active: 10, message_count: 1 },
        { id: 's2', title: '允许十秒', folder_id: null, created_at: 2, last_active: 20, message_count: 1 },
      ],
      folders: [],
      searchQuery: '',
      loading: false,
      error: null,
    });
    useWorkbenchStore.getState().reset();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    useWorkbenchStore.getState().reset();
    useSessionStore.getState().reset();
    useProjectStore.getState().reset();
    useChatStore.getState().bindUser(null);
  });

  it('uses a single project switcher without redundant folder buttons or duplicated footer project name', () => {
    render(<Sidebar />);

    const switcher = screen.getByRole('button', { name: '切换当前项目' });
    expect(switcher).toBeTruthy();
    expect(within(switcher).getByText('agri_sturctred_note')).toBeTruthy();
    expect(screen.getByText('智农 AGENT')).toBeTruthy();
    expect(screen.queryByText('农业科研 · AGENT')).toBeNull();

    expect(screen.queryByRole('button', { name: '打开项目目录' })).toBeNull();

    const footer = document.querySelector('footer');
    expect(footer).toBeTruthy();
    expect(within(footer!).queryByText('agri_sturctred_note')).toBeNull();
    expect(within(footer!).getByText('同步中')).toBeTruthy();
  });

  it('places 2-column workbench navigation above new chat, search, and session list', () => {
    render(<Sidebar />);

    const nav = screen.getByRole('navigation', { name: '研究工作区' });
    expect(nav.className).toContain('grid-cols-2');

    for (const tab of ['files', 'runs', 'map', 'agri', 'skills']) {
      expect(nav.querySelector(`[data-platform-open="${tab}"]`)).toBeTruthy();
    }
    expect(within(nav).getByText('时间线')).toBeTruthy();
    expect(within(nav).queryByText('任务')).toBeNull();
    expect(nav.querySelector('[data-agri-open="records"]')).toBeTruthy();

    const newChatBtn = document.querySelector('button.new-btn') as HTMLElement | null;
    const searchInput = document.getElementById('sess-search-input');
    const sessionList = document.getElementById('session-list');
    expect(newChatBtn).toBeTruthy();
    expect(searchInput).toBeTruthy();
    expect(sessionList).toBeTruthy();

    expect(nav.compareDocumentPosition(newChatBtn!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(newChatBtn!.compareDocumentPosition(searchInput!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(searchInput!.compareDocumentPosition(sessionList!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('co-locates icon-only 新建分组 and 批量管理 buttons on the 全部对话 header and toggles inline batch bar', async () => {
    render(<Sidebar />);

    const groupBtn = screen.getByRole('button', { name: '新建分组' });
    const manageBtn = screen.getByRole('button', { name: '批量管理' });
    expect(groupBtn.textContent?.trim()).toBe('');
    expect(manageBtn.textContent?.trim()).toBe('');
    const headerRow = groupBtn.parentElement?.parentElement;
    expect(headerRow).toBeTruthy();
    expect(within(headerRow as HTMLElement).getByText('全部对话')).toBeTruthy();
    expect(within(headerRow as HTMLElement).getByRole('button', { name: '批量管理' })).toBe(manageBtn);

    const newChatRow = document.querySelector('button.new-btn')?.parentElement;
    expect(newChatRow).toBeTruthy();
    expect(within(newChatRow!).queryByRole('button', { name: '新建分组' })).toBeNull();
    expect(within(newChatRow!).queryByRole('button', { name: '新建文件夹' })).toBeNull();

    fireEvent.click(groupBtn);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('新建对话分组')).toBeTruthy();
    fireEvent.keyDown(dialog, { key: 'Escape' });

    fireEvent.click(manageBtn);
    const selectAllBtn = screen.getByRole('button', { name: '全选' });
    const exportBtn = screen.getByRole('button', { name: '导出' });
    const deleteBtn = screen.getByRole('button', { name: '删除' });
    const doneBtn = screen.getByRole('button', { name: '完成' });
    expect(selectAllBtn).toBeTruthy();
    expect(exportBtn).toBeTruthy();
    expect(deleteBtn).toBeTruthy();
    expect(doneBtn).toBeTruthy();

    const sessionList = document.getElementById('session-list')!;
    expect(selectAllBtn.compareDocumentPosition(sessionList) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    fireEvent.click(doneBtn);
    expect(screen.queryByRole('button', { name: '全选' })).toBeNull();
  });

  it('renders rotating 4-dot indicator for active and sibling running sessions', () => {
    useChatStore.setState({
      activeSessionId: 's1',
      sessions: {
        s1: {
          ...emptySession(),
          ready: true,
          connected: true,
          state: {
            session_id: 's1',
            run_id: 'run-1',
            busy: true,
            pending_permission: null,
            event_stream: 'stream-1',
            event_cursor: 1,
            replay_after: 0,
            replay_truncated: false,
            run_status: 'running',
            run_sequence: 1,
            request_key: null,
            project_other_active_sessions: [{ session_id: 's2', title: '允许十秒', run_id: 'run-2' }],
          },
        },
      },
    });

    render(<Sidebar />);

    const row1 = document.querySelector('[data-session-id="s1"]') as HTMLElement;
    const row2 = document.querySelector('[data-session-id="s2"]') as HTMLElement;
    expect(row1.getAttribute('data-session-running')).toBe('true');
    expect(row2.getAttribute('data-session-running')).toBe('true');
    expect(within(row1).getByRole('status', { name: '运行中' })).toBeTruthy();
    expect(within(row2).getByRole('status', { name: '运行中' })).toBeTruthy();
  });

  it('shows inline rename and remove buttons per project row and opens clean project picker without 浏览 button', async () => {
    render(<Sidebar />);

    const switcher = screen.getByRole('button', { name: '切换当前项目' });
    fireEvent.keyDown(switcher, { key: 'Enter' });

    const menu = await screen.findByRole('menu');
    expect(within(menu).getByRole('button', { name: '重命名项目 agri_sturctred_note' })).toBeTruthy();
    expect(within(menu).getByRole('button', { name: '移除项目 agri_sturctred_note' })).toBeTruthy();
    expect(within(menu).getByRole('button', { name: '重命名项目 other_project' })).toBeTruthy();
    expect(within(menu).getByRole('button', { name: '移除项目 other_project' })).toBeTruthy();

    // Old standalone footer menu items should not exist
    expect(within(menu).queryByRole('menuitem', { name: '重命名项目' })).toBeNull();
    expect(within(menu).queryByRole('menuitem', { name: '移除项目' })).toBeNull();

    // Clicking per-row rename opens the rename dialog
    fireEvent.click(within(menu).getByRole('button', { name: '重命名项目 other_project' }));
    const renameDialog = await screen.findByRole('dialog');
    expect((within(renameDialog).getByLabelText('名称') as HTMLInputElement).value).toBe('other_project');
    fireEvent.keyDown(renameDialog, { key: 'Escape' });

    // Re-open switcher and click 打开目录…
    fireEvent.keyDown(switcher, { key: 'Enter' });
    const reopenedMenu = await screen.findByRole('menu');
    fireEvent.click(within(reopenedMenu).getByRole('menuitem', { name: /打开目录/ }));

    const pickerDialog = await screen.findByRole('dialog');
    expect(within(pickerDialog).getByText('打开项目目录')).toBeTruthy();
    expect(within(pickerDialog).queryByRole('button', { name: '浏览' })).toBeNull();
    expect(pickerDialog.className).toContain('overflow-hidden');
    await within(pickerDialog).findByText('/home/joe/vscode/post_graduate/agri_sturctred_note/__pycache__');
  });
});
