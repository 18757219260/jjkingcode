import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as api from '@/lib/api';
import { emptySession } from '@/store/chatReducer';
import { useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { RunPicker, RunsTab } from './RunsTab';

afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it('refreshes subscribed runs on coalesced events and falls back to polling after disconnect', async () => {
  vi.useFakeTimers();
  useChatStore.getState().bindUser(1);
  useWorkbenchStore.setState({ scope: 'session' });
  const sid = 'owned-session';
  const now = () => useChatStore.getState().sessions[sid];
  const setSession = (changes: Partial<ReturnType<typeof emptySession>>) =>
    useChatStore.setState({ activeSessionId: sid, sessions: { [sid]: { ...now(), ...changes } } });
  setSession({ ...emptySession(), connected: true, ready: true, eventStream: 'test-stream' });
  const request = vi.spyOn(api, 'apiRequest').mockResolvedValue({ runs: [] });
  await act(async () => { render(<RunPicker onSelect={() => {}} />); });
  expect(screen.getByText('暂无任务。')).toBeTruthy();
  expect(request).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(7500); });
  expect(request).toHaveBeenCalledTimes(1);

  act(() => setSession({ resourceVersion: 1 }));
  await act(async () => { await vi.advanceTimersByTimeAsync(30); });
  act(() => setSession({ resourceVersion: 2 }));
  await act(async () => { await vi.advanceTimersByTimeAsync(200); });
  expect(request).toHaveBeenCalledTimes(2);

  await act(async () => setSession({ connected: false, ready: false }));
  expect(request).toHaveBeenCalledTimes(3);
  await act(async () => { await vi.advanceTimersByTimeAsync(2600); });
  expect(request).toHaveBeenCalledTimes(4);
  await act(async () => setSession({ connected: true, ready: true }));
  expect(request).toHaveBeenCalledTimes(5);
  await act(async () => { await vi.advanceTimersByTimeAsync(7500); });
  expect(request).toHaveBeenCalledTimes(5);
});

it('refreshes current run detail but does not treat a process exit as the run ending', async () => {
  vi.useFakeTimers();
  useChatStore.getState().bindUser(1);
  const sid = 'owned-session';
  const rid = 'run';
  const view = { ...emptySession(), connected: true, ready: true, eventStream: 'test-stream',
    state: { session_id: sid, run_id: rid, busy: true, pending_permission: null, event_stream: 'test-stream',
      event_cursor: 1, replay_after: 0, replay_truncated: false, run_status: 'running' as const,
      run_sequence: 1, request_key: null } };
  useChatStore.setState({ activeSessionId: sid, sessions: { [sid]: view } });
  useWorkbenchStore.setState({ selectedRunId: rid, scope: 'session' });
  let status = 'running';
  const request = vi.spyOn(api, 'apiRequest').mockImplementation(async (path) => path === `/api/runs/${rid}`
    ? { id: rid, session_id: sid, title: 'Example run', status, events: [], artifacts: [] }
    : { entries: [], cursor: 0, more: false, truncated: false });
  const detailRequests = () => request.mock.calls.filter(([path]) => path === `/api/runs/${rid}`).length;
  await act(async () => { render(<RunsTab />); });
  expect(screen.getByRole('button', { name: '停止此任务' })).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(detailRequests()).toBe(1);

  act(() => useChatStore.setState({ sessions: { [sid]: { ...view, resourceVersion: 1 } } }));
  await act(async () => { await vi.advanceTimersByTimeAsync(200); });
  expect(detailRequests()).toBe(2);
  expect(screen.getByRole('button', { name: '停止此任务' })).toBeTruthy();

  status = 'completed';
  act(() => useChatStore.setState({ sessions: { [sid]: { ...view, resourceVersion: 2,
    state: { ...view.state, busy: false, run_status: 'completed' } } } }));
  await act(async () => { await vi.advanceTimersByTimeAsync(200); });
  expect(detailRequests()).toBe(3);
  expect(screen.queryByRole('button', { name: '停止此任务' })).toBeNull();
});
