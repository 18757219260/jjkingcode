import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/lib/api';
import { emptySession } from '@/store/chatReducer';
import { useChatStore } from '@/store/useChatStore';
import { TrajectoryView, formatDuration, type TrajectorySnapshot } from './TrajectoryView';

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
    expect(screen.getByText(/请选择或新建/)).not.toBeNull();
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
    await screen.findByText(/过程记录加载失败，请刷新页面。|过程记录不属于当前对话。/);
    expect(screen.queryByText('FOREIGN_RESPONSE')).toBeNull();
    expect(screen.queryByText('INVALID_RESPONSE')).toBeNull();
  });

  it('never offers execution authorization from a historical record', async () => {
    const data = snapshot('a', 'Historical approval');
    data.turns[0].records[0].kind = 'approval';
    data.turns[0].records[0].approval_status = 'pending';
    vi.spyOn(api, 'apiRequest').mockResolvedValue(data);
    render(<TrajectoryView />);
    await screen.findByText(/请在对话中确认此操作。/);
    expect(screen.queryByRole('button', { name: '同意执行' })).toBeNull();
  });

  it('formats sub-second, second, minute, and hour durations cleanly without raw float precision', () => {
    expect(formatDuration(0)).toBe('');
    expect(formatDuration(903.1985550027457)).toBe('903ms');
    expect(formatDuration(1212.0267749996856)).toBe('1.21s');
    expect(formatDuration(60_000)).toBe('1m');
    expect(formatDuration(125_400)).toBe('2m 5s');
    expect(formatDuration(3_599_600)).toBe('1h');
    expect(formatDuration(3_665_000)).toBe('1h 1m 5s');
  });

  it('enriches trajectory rows with chat messages, thinking, tool inputs/outputs, and hides payload omitted', async () => {
    const reactSnap: TrajectorySnapshot = {
      session_id: 'a',
      created_at: 1000,
      status: 'completed',
      metadata_only: true,
      stats: {
        total_duration_ms: 1400,
        total_turns: 1,
        total_steps: 2,
        total_tool_calls: 1,
        tokens: { input: 300, output: 80, reasoning: 20, cache_read: 0 },
        approvals: { total: 0, pending: 0, approved: 0, rejected: 0 },
      },
      turns: [{
        turn: 1,
        started_at: 10_000,
        completed_at: 11_400,
        records: [
          {
            record_id: 'event:1', index: 1, lane: 0, kind: 'user', turn: 1, step: 0,
            title: 'User Message', summary: '9 chars (payload omitted)', started_at: 10_000, duration_ms: 0, details: {},
          },
          {
            record_id: 'event:2', index: 2, lane: 1, kind: 'message', turn: 1, step: 1,
            title: 'Assistant Response', summary: '0 chars (payload omitted)', started_at: 10_100, duration_ms: 300,
            metrics: { input_tokens: 150, output_tokens: 30, reasoning_tokens: 20 }, details: {},
          },
          {
            record_id: 'event:3', index: 3, lane: 2, kind: 'tool', turn: 1, step: 1,
            title: 'ToolCall: Bash', summary: 'success; 120 chars (payload omitted)', started_at: 10_400, duration_ms: 941,
            details: { exit_code: 0 },
          },
          {
            record_id: 'event:4', index: 4, lane: 1, kind: 'message', turn: 1, step: 2,
            title: 'Assistant Response', summary: '22 chars (payload omitted)', started_at: 11_350, duration_ms: 50,
            metrics: { input_tokens: 150, output_tokens: 50, reasoning_tokens: 0 }, details: {},
          },
        ],
      }],
    };

    const sess = emptySession();
    sess.messages = [
      { id: 'u-slash', role: 'user', content: '/help', created_at: 5, tool_calls: [] },
      { id: 'u1', role: 'user', content: '查看当前项目下的关键模块', created_at: 10, tool_calls: [] },
      {
        id: 'a1-tools',
        role: 'assistant',
        content: '',
        thinking: '先列出目录结构确认入口位置',
        created_at: 10.2,
        tool_calls: [{
          name: 'Bash',
          tool_call_id: 'tc-1',
          run_id: 'run-1',
          inputs: { command: 'ls -la agri_structed' },
          status: 'done',
          result: 'storage.py\nagent_tools.py',
        }],
      },
      {
        id: 'a2-final',
        role: 'assistant',
        content: '核心模块位于 agri_structed 目录。',
        thinking: '已获取到目录列表，可直接回答。',
        created_at: 11.35,
        tool_calls: [],
      },
    ];
    useChatStore.setState({ activeSessionId: 'a', sessions: { a: sess } });
    vi.spyOn(api, 'apiRequest').mockResolvedValue(reactSnap);

    const { container } = render(<TrajectoryView />);
    await screen.findByText('查看当前项目下的关键模块');
    expect(screen.getByText('先列出目录结构确认入口位置')).toBeDefined();
    expect(screen.getByText('Bash')).toBeDefined();
    expect(screen.getByText(/ls -la agri_structed/)).toBeDefined();
    expect(screen.getByText(/storage\.py agent_tools\.py/)).toBeDefined();
    expect(screen.getByText('核心模块位于 agri_structed 目录。')).toBeDefined();
    expect(screen.queryByText(/payload omitted/i)).toBeNull();

    // Expand tool row to inspect full formatted JSON input & output
    fireEvent.click(screen.getByText('Bash'));
    expect(screen.getByText('输入参数 (JSON)')).toBeDefined();
    expect(screen.getByText('输出结果')).toBeDefined();

    // Click waterfall bar for final assistant message (#4) to expand its thinking + response
    const bar = container.querySelector('[data-waterfall-id="event:4"]') as HTMLButtonElement;
    expect(bar).not.toBeNull();
    fireEvent.click(bar);
    expect(screen.getByText('思考过程')).toBeDefined();
    expect(screen.getByText('已获取到目录列表，可直接回答。')).toBeDefined();
    expect(screen.getByText('回复内容')).toBeDefined();

    // Filter by keyword narrows visible rows
    const filter = screen.getByLabelText('筛选执行轨迹');
    fireEvent.change(filter, { target: { value: 'storage.py' } });
    expect(screen.getByText('Bash')).toBeDefined();
    expect(screen.queryByText('查看当前项目下的关键模块')).toBeNull();
  });

  it('uses native overflow layout without Radix ScrollArea, omits scroll percentage chrome, toggles full height, and appends inline truncation marker', async () => {
    const longOutput = Array.from({ length: 30 }, (_, i) => `M jjkingcode/file_${i}.py`).join('\n');
    const snap: TrajectorySnapshot = {
      session_id: 'a',
      created_at: 1000,
      status: 'completed',
      metadata_only: true,
      stats: {
        total_duration_ms: 941,
        total_turns: 1,
        total_steps: 1,
        total_tool_calls: 1,
        tokens: { input: 100, output: 50, reasoning: 0, cache_read: 0 },
        approvals: { total: 0, pending: 0, approved: 0, rejected: 0 },
      },
      turns: [{
        turn: 1,
        started_at: 10_000,
        completed_at: 10_941,
        records: [{
          record_id: 'event:1', index: 1, lane: 2, kind: 'tool', turn: 1, step: 1,
          title: 'ToolCall: Bash', summary: 'success; 7000 chars (payload omitted)',
          started_at: 10_000, duration_ms: 941, details: { exit_code: 0 },
        }],
      }],
    };
    const sess = emptySession();
    sess.messages = [
      { id: 'u1', role: 'user', content: 'git status', created_at: 10, tool_calls: [] },
      {
        id: 'a1', role: 'assistant', content: '', created_at: 10.1,
        tool_calls: [{
          name: 'Bash', tool_call_id: 'tc-1', run_id: 'run-1',
          inputs: { command: 'git status -s' }, status: 'done', result: longOutput,
        }],
      },
    ];
    useChatStore.setState({ activeSessionId: 'a', sessions: { a: sess } });
    vi.spyOn(api, 'apiRequest').mockResolvedValue(snap);

    const { container } = render(<TrajectoryView />);
    await screen.findByText('Bash');
    expect(container.querySelector('[data-slot="scroll-area"]')).toBeNull();

    fireEvent.click(screen.getByText('Bash'));
    expect(screen.getByText(/30 行/)).toBeDefined();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.queryByText(/滚动 \d+%/)).toBeNull();
    expect(screen.queryByText(/当前仅保留/)).toBeNull();

    const pre = Array.from(container.querySelectorAll('pre')).find((el) =>
      el.textContent?.includes('M jjkingcode/file_29.py'),
    ) as HTMLPreElement;
    expect(pre).toBeDefined();
    expect(pre.className).toContain('trajectory-scrollbox');
    expect(pre.className).toContain('overflow-y-auto');
    expect(pre.className).toContain('max-h-72');
    expect(pre.textContent?.endsWith(`[... 已截断，仅保留前 ${longOutput.length.toLocaleString()} / 7,000 字符]`)).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: '展开全部' }));
    expect(screen.getByRole('button', { name: '收起' })).toBeDefined();
    expect(pre.className).not.toContain('max-h-72');
  });
});
