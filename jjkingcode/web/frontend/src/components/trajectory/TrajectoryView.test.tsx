import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';
import { TrajectoryView, type TrajectorySnapshot } from './TrajectoryView';

function snapshot(session: string, title: string): TrajectorySnapshot {
  return {
    session_id: session, created_at: 1, status: 'active',
    stats: { total_duration_ms: 1, total_turns: 1, total_steps: 1, total_tool_calls: 0,
      tokens: { input: 1, output: 1, reasoning: 0, cache_read: 0 },
      approvals: { total: 0, pending: 0, approved: 0, rejected: 0 } },
    turns: [{ turn: 1, started_at: 1, completed_at: 1,
      records: [{ record_id: 'event:1', index: 1, lane: 1, kind: 'message', turn: 1,
        step: 1, title, summary: 'metadata', started_at: 1, duration_ms: 0, details: {} }] }],
  };
}

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 'a' });
});
afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
  vi.restoreAllMocks();
});

describe('TrajectoryView owned requests', () => {
  it('discards an old session response even when the transport ignores abort', async () => {
    let finishOld!: (value: TrajectorySnapshot) => void;
    vi.spyOn(api, 'apiRequest').mockImplementation((path) => path.includes('/a/')
      ? new Promise((resolve) => { finishOld = resolve as typeof finishOld; })
      : Promise.resolve(snapshot('b', 'CURRENT_B')));
    render(<TrajectoryView />);
    await waitFor(() => expect(finishOld).toBeDefined());
    act(() => useChatStore.setState({ activeSessionId: 'b' }));
    await screen.findByText('CURRENT_B');
    await act(async () => { finishOld(snapshot('a', 'PRIVATE_OLD_A')); });
    expect(screen.queryByText('PRIVATE_OLD_A')).toBeNull();
    expect(screen.getByText('CURRENT_B')).not.toBeNull();
  });

  it('clears the old trajectory when there is no active session', async () => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(snapshot('a', 'OLD_A'));
    render(<TrajectoryView />);
    await screen.findByText('OLD_A');
    act(() => useChatStore.setState({ activeSessionId: null }));
    expect(screen.queryByText('OLD_A')).toBeNull();
    expect(screen.getByText(/请先选择或新建/)).not.toBeNull();
  });

  it('discards the previous identity response for the same session id', async () => {
    let finishOld!: (value: TrajectorySnapshot) => void;
    vi.spyOn(api, 'apiRequest')
      .mockImplementationOnce(() => new Promise((resolve) => { finishOld = resolve as typeof finishOld; }))
      .mockResolvedValue(snapshot('a', 'NEW_OWNER'));
    render(<TrajectoryView />);
    await waitFor(() => expect(finishOld).toBeDefined());
    act(() => {
      useChatStore.getState().bindUser(2);
      useChatStore.setState({ activeSessionId: 'a' });
    });
    await screen.findByText('NEW_OWNER');
    await act(async () => { finishOld(snapshot('a', 'PRIVATE_PREVIOUS_OWNER')); });
    expect(screen.queryByText('PRIVATE_PREVIOUS_OWNER')).toBeNull();
  });

  it.each([
    snapshot('other-session', 'FOREIGN_RESPONSE'),
    { ...snapshot('a', 'INVALID_RESPONSE'), unexpected_private_payload: 'not allowed' },
  ])('rejects malformed or foreign-session snapshots before rendering', async (response) => {
    vi.spyOn(api, 'apiRequest').mockResolvedValue(response);
    render(<TrajectoryView />);
    await screen.findByText(/执行轨迹不符合当前协议|执行轨迹不属于当前对话/);
    expect(screen.queryByText('FOREIGN_RESPONSE')).toBeNull();
    expect(screen.queryByText('INVALID_RESPONSE')).toBeNull();
  });

  it('never offers execution authorization from a historical record', async () => {
    const data = snapshot('a', 'Historical approval');
    data.turns[0].records[0].kind = 'approval';
    data.turns[0].records[0].approval_status = 'pending';
    vi.spyOn(api, 'apiRequest').mockResolvedValue(data);
    render(<TrajectoryView />);
    await screen.findByText(/审批以聊天中的当前权限卡为准/);
    expect(screen.queryByRole('button', { name: '同意执行' })).toBeNull();
  });
});
