import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MessageList } from './MessageList';
import { emptySession } from '@/store/chatReducer';
import { useChatStore } from '@/store/useChatStore';

const interaction = {
  interaction_id: 'input-1', session_id: 's', origin_run_id: 'source-1',
  status: 'pending' as const, question: '请确认缺少的参数。', title: '检查参数', version: 1 as const,
  schema_sha256: 'a'.repeat(64), source_sha256: null, skill_name: null,
  created_at: 1, expires_at: 4102444800, values: null, response_run_id: null, response_request_key: null,
  form: { version: 1 as const, title: '检查参数', description: '', schema_id: null, rules: [], fields: [
    { name: 'date', label: '开始日期', type: 'date' as const, required: true, default: null, options: [], allow_custom: false, minimum: null, maximum: null, integer: false, min_length: null, max_length: null },
    { name: 'count', label: '检查数量', type: 'number' as const, required: true, default: 3, options: [], allow_custom: false, minimum: 1, maximum: 10, integer: true, min_length: null, max_length: null },
    { name: 'report', label: '生成报告', type: 'checkbox' as const, required: false, default: false, options: [], allow_custom: false, minimum: null, maximum: null, integer: false, min_length: null, max_length: null },
  ] },
};

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: Object.assign(emptySession(), {
    ready: true, userInteractions: [structuredClone(interaction)],
  }) } });
});
afterEach(() => { useChatStore.getState().bindUser(null); });

it('renders an optional card in the real chat and submits typed values without an ordinary prompt', async () => {
  const submissions: Record<string, unknown>[] = [];
  vi.mocked(fetch).mockImplementation(async (url, options) => {
    const path = new URL(String(url)).pathname;
    if (path === '/api/interactions/input-1/responses') {
      const body = JSON.parse(String(options?.body));
      submissions.push(body);
      return new Response(JSON.stringify({ interaction_id: 'input-1', session_id: 's', status: 'submitted', response_run_id: 'reply-1', request_key: body.request_key }), { headers: { 'Content-Type': 'application/json' } });
    }
    if (path === '/api/interactions/input-1') {
      return new Response(JSON.stringify({ ...interaction, status: 'submitted', form: null, response_run_id: 'reply-1', response_request_key: submissions[0]?.request_key }), { headers: { 'Content-Type': 'application/json' } });
    }
    throw new Error(`Unexpected request: ${path}`);
  });
  render(<MessageList />);
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-01' } });
  fireEvent.change(screen.getByLabelText('检查数量'), { target: { value: '4' } });
  expect((screen.getByLabelText('生成报告') as HTMLInputElement).checked).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: '提交' }));
  await screen.findByText('已提交');
  expect(submissions).toHaveLength(1);
  expect(submissions[0]).toMatchObject({ action: 'submit', version: 1, schema_sha256: 'a'.repeat(64), values: { date: '2026-11-01', count: 4, report: false } });
  expect(typeof submissions[0].request_key).toBe('string');
  await waitFor(() => expect(screen.queryByRole('button', { name: '提交' })).toBeNull());
});

it('submits a bounded multiselect as stable values in selection order', async () => {
  const submissions: Record<string, unknown>[] = [];
  const multi = { ...interaction, form: { ...interaction.form, submit_label: '确认所选样例', fields: [
    { ...interaction.form.fields[0], name: 'samples', label: '演示样例', type: 'multiselect' as const,
      default: ['sample_b'], min_selected: 1, max_selected: 2,
      options: [{ label: '样例 A', value: 'sample_a' }, { label: '样例 B', value: 'sample_b' }, { label: '样例 C', value: 'sample_c' }] },
  ] } };
  useChatStore.setState({ sessions: { s: Object.assign(emptySession(), { ready: true, userInteractions: [multi] }) } });
  vi.mocked(fetch).mockImplementation(async (url, options) => {
    const path = new URL(String(url)).pathname;
    if (path === '/api/interactions/input-1/responses') {
      const body = JSON.parse(String(options?.body));
      submissions.push(body);
      return new Response(JSON.stringify({ interaction_id: 'input-1', session_id: 's', status: 'submitted', response_run_id: 'reply-1', request_key: body.request_key }), { headers: { 'Content-Type': 'application/json' } });
    }
    if (path === '/api/interactions/input-1') return new Response(JSON.stringify({ ...multi, status: 'submitted', form: null, response_run_id: 'reply-1', response_request_key: submissions[0]?.request_key }), { headers: { 'Content-Type': 'application/json' } });
    throw new Error(`Unexpected request: ${path}`);
  });
  render(<MessageList />);
  expect((screen.getByLabelText('样例 B') as HTMLInputElement).checked).toBe(true);
  fireEvent.click(screen.getByLabelText('样例 B'));
  fireEvent.click(screen.getByRole('button', { name: '确认所选样例' }));
  await screen.findByText('演示样例：请选择 1–2 项。');
  expect(submissions).toHaveLength(0);
  fireEvent.click(screen.getByLabelText('样例 B'));
  fireEvent.click(screen.getByLabelText('样例 A'));
  expect((screen.getByLabelText('样例 C') as HTMLInputElement).disabled).toBe(true);
  fireEvent.click(screen.getByLabelText('样例 A'));
  expect((screen.getByLabelText('样例 C') as HTMLInputElement).disabled).toBe(false);
  fireEvent.click(screen.getByLabelText('样例 A'));
  fireEvent.click(screen.getByRole('button', { name: '确认所选样例' }));
  await screen.findByText('已提交');
  expect(submissions).toHaveLength(1);
  expect(submissions[0]).toMatchObject({ values: { samples: ['sample_b', 'sample_a'] } });
});

it('keeps an unknown submission frozen and checks status before retrying its original key', async () => {
  const submissions: Record<string, unknown>[] = [];
  const requests: string[] = [];
  vi.mocked(fetch).mockImplementation(async (url, options) => {
    const path = new URL(String(url)).pathname;
    requests.push(`${options?.method ?? 'GET'} ${path}`);
    if (path.endsWith('/responses')) {
      const body = JSON.parse(String(options?.body));
      submissions.push(body);
      if (submissions.length === 1) throw new TypeError('connection lost after sending');
      return new Response('{}', { headers: { 'Content-Type': 'application/json' } });
    }
    return new Response(JSON.stringify(submissions.length === 1 ? interaction : {
      ...interaction, status: 'submitted', form: null, response_run_id: 'reply-1', response_request_key: submissions[0].request_key,
    }), { headers: { 'Content-Type': 'application/json' } });
  });
  render(<MessageList />);
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-01' } });
  fireEvent.click(screen.getByRole('button', { name: '提交' }));
  await screen.findByText('提交未确认，内容已保留，请重试。');
  expect((screen.getByLabelText('开始日期') as HTMLInputElement).value).toBe('2026-11-01');
  expect((screen.getByRole('button', { name: '提交' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  await screen.findByText('已提交');
  expect(submissions).toHaveLength(2);
  expect(submissions[1]).toEqual(submissions[0]);
    expect(requests.slice(0, 3)).toEqual([
      'POST /api/interactions/input-1/responses', 'GET /api/interactions/input-1', 'POST /api/interactions/input-1/responses',
    ]);
  });

it('anchors a submitted interaction card after AskUserQuestion and displays submitted parameter labels and values', () => {
  Element.prototype.scrollIntoView = vi.fn();
  const submitted = {
    ...interaction,
    status: 'submitted' as const,
    origin_run_id: 'run-ask',
    created_at: 2,
    values: { date: '2026-11-01', count: 4, report: true },
  };
  useChatStore.setState({
    activeSessionId: 's',
    sessions: {
      s: {
        ...emptySession(),
        ready: true,
        messages: [
          { id: 'u-1', role: 'user', content: '查找 Sentinel-2', created_at: 1, tool_calls: [] },
          {
            id: 'a-ask', role: 'assistant', content: '', created_at: 2,
            tool_calls: [{ name: 'AskUserQuestion', tool_call_id: 'tc-ask', run_id: 'run-ask', inputs: {}, status: 'done', result: '{"interaction_id":"input-1"}' }],
          },
          { id: 'u-submit', role: 'user', content: '已提交“检查参数”的参数（3项）。', created_at: 3, tool_calls: [] },
          { id: 'a-final', role: 'assistant', content: '已按参数完成检索。', created_at: 4, tool_calls: [] },
        ],
        userInteractions: [submitted],
      },
    },
  });

  const { container } = render(<MessageList />);
  const askEl = container.querySelector('[data-message-id="a-ask"]');
  const cardEl = container.querySelector('[data-user-interaction="input-1"]');
  const submitMsgEl = container.querySelector('[data-message-id="u-submit"]');
  const finalEl = container.querySelector('[data-message-id="a-final"]');

  expect(askEl).not.toBeNull();
  expect(cardEl).not.toBeNull();
  expect(submitMsgEl).not.toBeNull();
  expect(finalEl).not.toBeNull();
  expect(askEl!.compareDocumentPosition(cardEl!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(cardEl!.compareDocumentPosition(submitMsgEl!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(submitMsgEl!.compareDocumentPosition(finalEl!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

  expect(screen.getByText('已提交')).toBeTruthy();
  expect(screen.getByText('2026-11-01')).toBeTruthy();
  expect(screen.getByText('4')).toBeTruthy();
  expect(screen.getByText('是')).toBeTruthy();
});
