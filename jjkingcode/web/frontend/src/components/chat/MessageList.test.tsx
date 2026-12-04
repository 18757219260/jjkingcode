import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { emptySession, type SessionView } from '@/store/chatReducer';
import { useChatStore } from '@/store/useChatStore';
import { MessageList } from './MessageList';

function setSession(overrides: Partial<SessionView>) {
  useChatStore.setState({
    activeSessionId: 's1',
    sessions: {
      s1: {
        ...emptySession(),
        connected: true,
        ready: true,
        state: {
          session_id: 's1',
          event_stream: 'stream-1',
          event_cursor: 1,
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

function expectBefore(first: Element | null, second: Element | null) {
  expect(first).not.toBeNull();
  expect(second).not.toBeNull();
  expect(first!.compareDocumentPosition(second!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  cleanup();
  useChatStore.setState({ activeSessionId: null, sessions: {} });
});

it('renders multi-step chronological turn order and groups assistant header', () => {
  setSession({
    messages: [
      { id: 'u1', role: 'user', content: '查找最近的 sentinel2 影像', created_at: 1, tool_calls: [] },
      { id: 'a1', role: 'assistant', content: '收到请求，先检索本地目录。', created_at: 2, tool_calls: [] },
      {
        id: 'a2', role: 'assistant', content: '', created_at: 3,
        tool_calls: [{ name: 'Read', tool_call_id: 'tc-1', run_id: 'run-1', inputs: {}, status: 'done', result: 'ok' }],
      },
      { id: 'a3', role: 'assistant', content: '已找到边界文件，继续查询 STAC。', created_at: 4, tool_calls: [] },
      {
        id: 'a4', role: 'assistant', content: '', created_at: 5,
        tool_calls: [{ name: 'Bash', tool_call_id: 'tc-2', run_id: 'run-1', inputs: {}, status: 'done', result: 'ok' }],
      },
      { id: 'a5', role: 'assistant', content: '最终结论：共找到 5 景影像。', created_at: 6, tool_calls: [] },
    ],
  });

  const { container } = render(<MessageList />);

  expect(screen.queryByText('科研助手')).toBeNull();
  expect(container.querySelectorAll('.msg.assistant .moon')).toHaveLength(0);
  expect(screen.getAllByRole('button', { name: '复制回复' })).toHaveLength(3);
  expect(container.querySelector('[data-message-id="a2"] .bubble')).toBeNull();
  expect(container.querySelector('[data-message-id="a4"] .bubble')).toBeNull();

  const userEl = container.querySelector('[data-message-id="u1"]');
  const step1El = container.querySelector('[data-message-id="a1"] .bubble');
  const tool1El = container.querySelector('[data-tool-call-id="tc-1"]');
  const step2El = container.querySelector('[data-message-id="a3"] .bubble');
  const tool2El = container.querySelector('[data-tool-call-id="tc-2"]');
  const finalEl = container.querySelector('[data-message-id="a5"] .bubble');

  expectBefore(userEl, step1El);
  expectBefore(step1El, tool1El);
  expectBefore(tool1El, step2El);
  expectBefore(step2El, tool2El);
  expectBefore(tool2El, finalEl);
});

it('renders tool calls before final content on legacy single-message records', () => {
  setSession({
    messages: [
      { id: 'u1', role: 'user', content: '运行脚本', created_at: 1, tool_calls: [] },
      {
        id: 'a-legacy', role: 'assistant', content: '最终结论：执行完成。', created_at: 2,
        tool_calls: [{ name: 'Bash', tool_call_id: 'tc-legacy', run_id: 'run-1', inputs: {}, status: 'done', result: 'done' }],
      },
    ],
  });

  const { container } = render(<MessageList />);
  const toolEl = container.querySelector('[data-tool-call-id="tc-legacy"]');
  const bubbleEl = container.querySelector('[data-message-id="a-legacy"] .bubble');

  expectBefore(toolEl, bubbleEl);
});

it('renders live tools before post-tool streaming content and shows streaming thinking alone', () => {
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
      { id: 'u1', role: 'user', content: '查询数据', created_at: 1, tool_calls: [] },
      { id: 'a1', role: 'assistant', content: '先读取本地目录。', created_at: 2, tool_calls: [] },
    ],
    toolCalls: [
      { name: 'Bash', tool_call_id: 'tc-live', run_id: 'run-1', inputs: {}, status: 'done', result: 'ok' },
    ],
    streamingContent: '正在汇总最终结论…',
    streamingMessageId: 's1:answer:2',
    streamingThinking: '正在分析任务与核对输入。',
  });

  const { container } = render(<MessageList />);
  const liveToolEl = container.querySelector('[data-tool-call-id="tc-live"]');
  const liveBubbleEl = container.querySelector('[data-message-id="s1:answer:2"] .bubble');
  expectBefore(liveToolEl, liveBubbleEl);
  expect(screen.getByText('思考过程')).toBeTruthy();

  cleanup();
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
      { id: 'u1', role: 'user', content: '查询数据', created_at: 1, tool_calls: [] },
    ],
    streamingContent: '',
    streamingThinking: '正在分析任务与核对输入。',
  });

  const { container: thinkingOnlyContainer } = render(<MessageList />);
  expect(screen.getByText('思考过程')).toBeTruthy();
  expect(thinkingOnlyContainer.querySelector('.activity-indicator')).toBeNull();
});

it('allows dismissing a visible notice banner', () => {
  setSession({
    notices: ['旧的鉴权错误提示'],
    messages: [{ id: 'u1', role: 'user', content: '你好', created_at: 1, tool_calls: [] }],
  });

  render(<MessageList />);
  expect(screen.getByText('旧的鉴权错误提示')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
  expect(screen.queryByText('旧的鉴权错误提示')).toBeNull();
});

it('renders token usage with cache hit on its assistant message and not under local command output', () => {
  setSession({
    messages: [
      { id: 'u1', role: 'user', content: '你是什么模型', created_at: 1, tool_calls: [] },
      {
        id: 'a1',
        role: 'assistant',
        content: '我是 JjKingCode。',
        created_at: 2,
        tool_calls: [],
        usage: { input_tokens: 162, output_tokens: 62, cache_read_tokens: 11650, cache_write_tokens: 2 },
      },
      { id: 'u2', role: 'user', content: '/agents', created_at: 3, tool_calls: [] },
      { id: 'command:s:4', role: 'system', content: 'Sub-agent tasks (0):', created_at: 4, tool_calls: [], usage: null },
    ],
    usage: { input_tokens: 162, output_tokens: 62, cache_read_tokens: 11650, cache_write_tokens: 2 },
  });

  const { container } = render(<MessageList />);
  const usageLabels = container.querySelectorAll('[data-message-usage]');
  expect(usageLabels).toHaveLength(1);
  expect(usageLabels[0].textContent).toBe('输入 11,814（缓存命中 11,650） · 输出 62 Token');
  const assistantEl = container.querySelector('[data-message-id="a1"]');
  const commandEl = container.querySelector('[data-message-id="command:s:4"]');
  expect(assistantEl?.querySelector('[data-message-usage]')).toBeTruthy();
  expect(commandEl?.querySelector('[data-message-usage]')).toBeNull();
});

it('renders empty welcome state without subtitle text', () => {
  setSession({ messages: [] });
  render(<MessageList />);
  expect(screen.getByText('今天想处理什么？')).toBeTruthy();
  expect(screen.queryByText('输入问题、上传文件或记录农事即可开始。')).toBeNull();
});
