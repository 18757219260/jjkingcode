import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ModelThinkingPicker } from './ModelThinkingPicker';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useConfigStore } from '@/store/useConfigStore';

function json(value: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => value,
  } as Response;
}

const baseConfig = {
  model: 'deepseek/deepseek-reasoner',
  thinking: true,
  thinking_budget: 10000,
  reasoning_effort: 'medium' as const,
  api_keys_configured: { deepseek: true, openai: true },
};

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useConfigStore.getState().reset();

  vi.mocked(fetch).mockImplementation(async (input, options) => {
    const path = new URL(String(input), location.origin).pathname;
    if (path === '/api/models') {
      return json({
        providers: [
          {
            provider: 'deepseek',
            models: ['deepseek-chat', 'deepseek-reasoner'],
            context_limit: 65536,
            needs_api_key: true,
            has_api_key: true,
          },
          {
            provider: 'openai',
            models: ['gpt-5', 'o3'],
            context_limit: 128000,
            needs_api_key: true,
            has_api_key: true,
          },
        ],
      });
    }
    if (path.startsWith('/api/config') && options?.method === 'PATCH') {
      const body = JSON.parse(String(options.body));
      return json({ ...baseConfig, ...body.config });
    }
    if (path.startsWith('/api/config')) {
      return json(baseConfig);
    }
    return json({});
  });
});

afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
  useConfigStore.getState().reset();
});

describe('ModelThinkingPicker', () => {
  it('renders current model & thinking level and allows quick switching', async () => {
    useConfigStore.setState((state) => ({
      bySession: { ...state.bySession, s: baseConfig },
    }));

    render(<ModelThinkingPicker />);
    const trigger = screen.getByRole('button', { name: '切换模型与思考强度' });
    expect(trigger.textContent).toContain('deepseek-reasoner');
    expect(trigger.textContent).toContain('中');

    // Open root two-row menu -> Model
    fireEvent.click(trigger);
    const dialog1 = screen.getByRole('dialog', { name: '模型与思考强度' });
    fireEvent.click(within(dialog1).getByRole('button', { name: /^模型/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'gpt-5' }));

    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, opt]) => opt?.method === 'PATCH');
      expect(patches.map(([, opt]) => JSON.parse(String(opt?.body)).config)).toContainEqual({
        model: 'openai/gpt-5',
      });
    });

    // Re-open root menu -> Reasoning Effort -> High
    fireEvent.click(trigger);
    const dialog2 = screen.getByRole('dialog', { name: '模型与思考强度' });
    fireEvent.click(within(dialog2).getByRole('button', { name: /^思考强度/ }));
    fireEvent.click(await screen.findByRole('button', { name: /高/ }));

    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, opt]) => opt?.method === 'PATCH');
      expect(patches.map(([, opt]) => JSON.parse(String(opt?.body)).config)).toContainEqual({
        reasoning_effort: 'high',
      });
    });
  });

  it('hides unconfigured providers and unconfigured ollama fallback model, and refreshes on open', async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path === '/api/models') {
        return json({
          providers: [
            {
              provider: 'ollama',
              models: ['gemma4:e4b'],
              context_limit: 128000,
              needs_api_key: false,
              has_api_key: false,
              configured_in_app: false,
            },
            {
              provider: 'qwen',
              models: ['qwen3.8-flash'],
              context_limit: 1000000,
              needs_api_key: true,
              has_api_key: false,
              configured_in_app: false,
            },
            {
              provider: 'deepseek',
              models: ['deepseek-v4-flash', 'deepseek-v4-pro'],
              context_limit: 1000000,
              needs_api_key: true,
              has_api_key: true,
              configured_in_app: true,
            },
          ],
        });
      }
      if (path.startsWith('/api/config')) {
        return json({ ...baseConfig, model: 'ollama/gemma4:e4b', api_keys_configured: { deepseek: true } });
      }
      return json({});
    });

    useConfigStore.setState((state) => ({
      bySession: {
        ...state.bySession,
        s: { ...baseConfig, model: 'ollama/gemma4:e4b', api_keys_configured: { deepseek: true } },
      },
    }));

    render(<ModelThinkingPicker />);
    const trigger = screen.getByRole('button', { name: '切换模型与思考强度' });
    expect(trigger.textContent).toContain('未配置模型');
    expect(trigger.textContent).not.toContain('gemma4:e4b');

    fireEvent.click(trigger);
    const dialog = screen.getByRole('dialog', { name: '模型与思考强度' });
    fireEvent.click(within(dialog).getByRole('button', { name: /^模型/ }));

    expect(await screen.findByRole('button', { name: 'deepseek-v4-flash' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'gemma4:e4b' })).toBeNull();
    expect(screen.queryByText('Qwen 通义')).toBeNull();
  });
});
