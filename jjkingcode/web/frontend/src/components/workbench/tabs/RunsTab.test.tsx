import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as api from '@/lib/api';
import { emptySession } from '@/store/chatReducer';
import { useChatStore } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { RunsTab } from './RunsTab';

afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
  useConfigStore.getState().reset();
  useWorkbenchStore.getState().reset();
  vi.restoreAllMocks();
});

const trajectoryFixture = {
  session_id: 's',
  created_at: 1,
  status: 'active',
  stats: {
    total_duration_ms: 903.198,
    total_turns: 1,
    total_steps: 1,
    total_tool_calls: 1,
    tokens: { input: 1, output: 1, reasoning: 0, cache_read: 0 },
    approvals: { total: 0, pending: 0, approved: 0, rejected: 0 },
  },
  turns: [{
    turn: 1,
    started_at: 1,
    completed_at: 1,
    records: [{
      record_id: 'r1',
      index: 1,
      lane: 2,
      kind: 'tool',
      turn: 1,
      step: 1,
      title: 'ToolCall: Bash',
      summary: 'ok',
      started_at: 1,
      duration_ms: 903.198,
      details: {},
    }],
  }],
};

it('renders trajectory timeline directly without legacy task list, file viewer, retry, or plan tab when no plan exists', async () => {
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  vi.spyOn(api, 'apiRequest').mockImplementation(async (path) => {
    if (path.includes('/plan')) {
      return { exists: false, active: false, content: '', updated_at: null };
    }
    if (path.includes('/trajectory')) {
      return trajectoryFixture;
    }
    return {};
  });

  await act(async () => { render(<RunsTab />); });
  await screen.findByText('Bash');
  expect(screen.getAllByText(/903ms/).length).toBeGreaterThan(0);
  expect(screen.queryByRole('tab', { name: '执行计划' })).toBeNull();
  expect(screen.queryByText('任务列表')).toBeNull();
  expect(screen.queryByRole('button', { name: '查看文件' })).toBeNull();
  expect(screen.queryByRole('button', { name: '重跑' })).toBeNull();
});

it('shows 执行计划 tab when session has a plan and renders markdown content', async () => {
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useConfigStore.setState({ bySession: { s: { permission_mode: 'plan', api_keys_configured: {} } } });
  vi.spyOn(api, 'apiRequest').mockImplementation(async (path) => {
    if (path.includes('/plan')) {
      return { exists: true, active: true, content: '# Plan: 联合改造\n\n- 步骤一：完成计划渲染', updated_at: 1700000000 };
    }
    if (path.includes('/trajectory')) {
      return trajectoryFixture;
    }
    return {};
  });

  await act(async () => { render(<RunsTab />); });
  await screen.findByText('Bash');
  expect(screen.getByText('规划中')).toBeTruthy();

  const planTab = screen.getByRole('tab', { name: '执行计划' });
  fireEvent.click(planTab);
  await screen.findByText(/步骤一：完成计划渲染/);
});
