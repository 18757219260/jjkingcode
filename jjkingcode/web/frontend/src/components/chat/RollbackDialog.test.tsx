import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { emptySession, type SessionView } from '@/store/chatReducer';
import { useChatStore } from '@/store/useChatStore';
import { MessageList } from './MessageList';
import { ChatInputArea } from './ChatInputArea';
import type { RollbackPreview, RollbackResult } from '@/lib/rollback';

function setSession(overrides: Partial<SessionView>) {
  useChatStore.setState({
    userId: 1,
    activeSessionId: 's1',
    rollbackFocusNonce: 0,
    sessions: {
      s1: {
        ...emptySession(),
        connected: true,
        ready: true,
        state: {
          session_id: 's1',
          event_stream: 'stream-1',
          event_cursor: 2,
          run_id: 'run-1',
          busy: false,
          run_status: 'completed',
          run_sequence: 1,
          replay_after: 0,
          replay_truncated: false,
          pending_permission: null,
          request_key: null,
        },
        ...overrides,
      },
    },
  });
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  useChatStore.setState({ userId: null, activeSessionId: null, sessions: {}, rollbackFocusNonce: 0 });
});

it('copies user message content and disables rollback while busy', async () => {
  setSession({
    state: {
      session_id: 's1',
      event_stream: 'stream-1',
      event_cursor: 2,
      run_id: 'run-1',
      busy: true,
      run_status: 'running',
      run_sequence: 1,
      replay_after: 0,
      replay_truncated: false,
      pending_permission: null,
      request_key: null,
    },
    messages: [
      { id: 'msg:10', role: 'user', content: '查看昨天的施肥记录', created_at: 1, tool_calls: [] },
      { id: 'history:1', role: 'user', content: '未持久化消息', created_at: 2, tool_calls: [] },
    ],
  });

  render(<MessageList />);

  const copyButtons = screen.getAllByRole('button', { name: '复制消息' });
  expect(copyButtons).toHaveLength(2);
  fireEvent.click(copyButtons[0]);
  await waitFor(() => {
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('查看昨天的施肥记录');
  });

  const rollbackButtons = screen.getAllByRole('button', { name: '回滚到此消息' });
  expect(rollbackButtons).toHaveLength(1);
  expect((rollbackButtons[0] as HTMLButtonElement).disabled).toBe(true);
});

it('opens rollback confirmation modal, submits options, and restores prompt to input', async () => {
  const preview: RollbackPreview = {
    session_id: 's1',
    target_message_id: 12,
    restored_prompt: '修改 Sidebar.tsx 并保存一条灌水记录',
    removed_messages: 4,
    removed_turns: 2,
    has_file_checkpoint: true,
    scan_truncated: false,
    files: [
      {
        path: 'Sidebar.tsx',
        action: 'revert',
        status: 'ready',
        conflict_reason: null,
        is_text: true,
        added_lines: 5,
        removed_lines: 5,
        before_exists: true,
        after_exists: true,
      },
      {
        path: 'data/yield.csv',
        action: 'delete',
        status: 'conflict',
        conflict_reason: '文件在之后被外部或其他对话修改',
        is_text: true,
        added_lines: 3,
        removed_lines: 0,
        before_exists: false,
        after_exists: true,
      },
    ],
    agri_commits: [
      {
        record_id: 'rec-1',
        table_name: 'records',
        plot_id: 'p1',
        season_id: 'se1',
        plot_name: '东田',
        season_label: '2026',
        crop_type: 'rice',
        save_mode: 'assigned',
        action_summary: '保存农事记录',
        created_at: '2026-05-01T10:00:00Z',
        status: 'ready',
        conflict_reason: null,
      },
    ],
    draft_change: {
      changed: true,
      before_exists: false,
      after_exists: true,
      summary: '将清空本轮之后产生的待核对农事草稿',
    },
    artifacts: [
      { id: 'art-1', run_id: 'run-2', filename: 'summary.xlsx', kind: 'workbook', size_bytes: 1200 },
    ],
    other_active_sessions: [],
  };

  const result: RollbackResult = {
    ok: true,
    session_id: 's1',
    target_message_id: 12,
    restored_prompt: '修改 Sidebar.tsx 并保存一条灌水记录',
    removed_messages: 4,
    reverted_files: ['Sidebar.tsx'],
    skipped_files: [{ path: 'data/yield.csv', reason: '文件在之后被外部或其他对话修改' }],
    reverted_agri: preview.agri_commits,
    skipped_agri: [],
    draft_restored: true,
    removed_artifacts: 1,
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString();
    if (url.includes('/rollback/preview')) {
      return new Response(JSON.stringify(preview), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.endsWith('/rollback') && init?.method === 'POST') {
      return new Response(JSON.stringify(result), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.includes('/snapshot')) {
      return new Response(JSON.stringify({
        version: '1.0.0',
        ts: 2,
        session_id: 's1',
        event_stream: 'stream-1',
        event_cursor: 3,
        run_id: null,
        run_sequence: null,
        type: 'ui_snapshot',
        data: {
          session_id: 's1',
          event_stream: 'stream-1',
          event_cursor: 3,
          messages: [],
          state: {
            session_id: 's1',
            event_stream: 'stream-1',
            event_cursor: 3,
            run_id: null,
            busy: false,
            run_status: null,
            run_sequence: 0,
            replay_after: 0,
            replay_truncated: false,
            pending_permission: null,
            request_key: null,
            project_other_active_sessions: [],
          },
          tool_calls: [],
          current_output: '',
          current_thinking: '',
          current_message_id: null,
          truncated: false,
          acknowledged_keys: [],
          user_interactions: [],
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    return new Response(JSON.stringify({ commands: [], skills: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetchMock);

  setSession({
    messages: [
      { id: 'msg:12', role: 'user', content: '修改 Sidebar.tsx 并保存一条灌水记录', created_at: 1, tool_calls: [] },
      { id: 'run-1:assistant', role: 'assistant', content: '已完成', created_at: 2, tool_calls: [] },
    ],
  });

  render(<><MessageList /><ChatInputArea /></>);

  fireEvent.click(screen.getByRole('button', { name: '回滚到此消息' }));

  await waitFor(() => {
    expect(screen.getByRole('heading', { name: '确认回滚' })).toBeTruthy();
    expect(screen.getByText('Sidebar.tsx')).toBeTruthy();
  });

  expect(screen.getByText('+5')).toBeTruthy();
  expect(screen.getByText('-5')).toBeTruthy();
  expect(screen.getByText('东田 · 2026')).toBeTruthy();
  expect(screen.getByText(/summary\.xlsx/)).toBeTruthy();

  const forceCheckbox = screen.getByRole('checkbox', { name: '强制覆盖外部已修改的文件' });
  expect(forceCheckbox.getAttribute('aria-checked')).toBe('false');
  fireEvent.click(forceCheckbox);
  expect(forceCheckbox.getAttribute('aria-checked')).toBe('true');

  fireEvent.click(screen.getByRole('button', { name: '确认回滚' }));

  await waitFor(() => {
    const postCall = fetchMock.mock.calls.find(
      ([u, opt]) => String(u).endsWith('/api/sessions/s1/rollback') && opt?.method === 'POST',
    );
    expect(postCall).toBeTruthy();
    const sent = JSON.parse(String(postCall![1]?.body));
    expect(sent).toEqual({
      message_id: 12,
      revert_files: true,
      revert_agri: true,
      force_file_conflicts: true,
    });
  });

  await waitFor(() => {
    const textarea = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    expect(textarea.value).toBe('修改 Sidebar.tsx 并保存一条灌水记录');
    expect(useChatStore.getState().sessions.s1.draft).toBe('修改 Sidebar.tsx 并保存一条灌水记录');
  });
});
