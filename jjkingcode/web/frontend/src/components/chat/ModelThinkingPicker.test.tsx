import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ModelThinkingPicker } from './ModelThinkingPicker';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useConfigStore, type SafeConfig } from '@/store/useConfigStore';

function json(value: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => value,
  } as Response;
}

const baseConfig: SafeConfig = {
  model: 'deepseek/deepseek-flash',
  thinking: true,
  show_thinking: true,
  thinking_budget: 10000,
  reasoning_effort: 'high',
  thinking_capability: {
    mode: 'effort',
    options: ['off', 'low', 'high', 'max'],
    default: 'high',
    effective: 'high',
    supports_thought_stream: true,
    source: 'static',
  },
  api_keys_configured: { deepseek: true, openai: true, zhipu: true, kimi: true, minimax: true },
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
            models: ['deepseek-flash', 'deepseek-v4-pro'],
            context_limit: 1000000,
            needs_api_key: true,
            has_api_key: true,
          },
          {
            provider: 'openai',
            models: ['gpt-5', 'gpt-4o'],
            context_limit: 1050000,
            needs_api_key: true,
            has_api_key: true,
          },
          {
            provider: 'zhipu',
            models: ['glm-5.3'],
            context_limit: 32768,
            needs_api_key: true,
            has_api_key: true,
          },
          {
            provider: 'kimi',
            models: ['kimi-k2.6'],
            context_limit: 1048576,
            needs_api_key: true,
            has_api_key: true,
          },
          {
            provider: 'minimax',
            models: ['MiniMax-M2.7'],
            context_limit: 4194304,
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
  it('renders backend-verified effort options without K token badges and allows switching', async () => {
    useConfigStore.setState((state) => ({
      bySession: { ...state.bySession, s: baseConfig },
    }));

    render(<ModelThinkingPicker />);
    const trigger = screen.getByRole('button', { name: '切换模型与思考强度' });
    expect(trigger.textContent).toContain('deepseek-flash');
    expect(trigger.textContent).toContain('高');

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

    // Re-open root menu -> 思考强度 -> verify exact options & no 4K/10K/24K
    fireEvent.click(trigger);
    const dialog2 = screen.getByRole('dialog', { name: '模型与思考强度' });
    fireEvent.click(within(dialog2).getByRole('button', { name: /^思考强度/ }));

    expect(dialog2.textContent).not.toContain('4K');
    expect(dialog2.textContent).not.toContain('10K');
    expect(dialog2.textContent).not.toContain('24K');
    expect(within(dialog2).queryByRole('button', { name: /^中/ })).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: /^最大/ }));

    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, opt]) => opt?.method === 'PATCH');
      expect(patches.map(([, opt]) => JSON.parse(String(opt?.body)).config)).toContainEqual({
        reasoning_effort: 'max',
      });
    });
  });

  it('hides thinking controls completely for unsupported (mode=none) and fixed_on models', async () => {
    for (const [model, mode] of [
      ['openai/gpt-4o', 'none'],
      ['minimax/MiniMax-M2.7', 'fixed_on'],
    ] as const) {
      cleanup();
      const nonControllable: SafeConfig = {
        ...baseConfig,
        model,
        thinking_capability: {
          mode,
          options: [],
          default: null,
          effective: null,
          supports_thought_stream: mode === 'fixed_on',
          source: 'static',
        },
      };
      vi.mocked(fetch).mockImplementation(async (input) => {
        const path = new URL(String(input), location.origin).pathname;
        if (path === '/api/models') {
          return json({
            providers: [
              { provider: 'openai', models: ['gpt-4o', 'gpt-5'], context_limit: 128000, needs_api_key: true, has_api_key: true },
              { provider: 'minimax', models: ['MiniMax-M2.7'], context_limit: 4194304, needs_api_key: true, has_api_key: true },
            ],
          });
        }
        return json(nonControllable);
      });
      useConfigStore.setState((state) => ({
        bySession: { ...state.bySession, s: nonControllable },
      }));

      render(<ModelThinkingPicker />);
      const trigger = screen.getByRole('button', { name: '切换模型' });
      expect(trigger.textContent).not.toContain('高');
      expect(trigger.textContent).not.toContain('中');

      fireEvent.click(trigger);
      const dialog = screen.getByRole('dialog', { name: '选择模型' });
      expect(within(dialog).queryByText('思考强度')).toBeNull();
      expect(within(dialog).queryByText('深度思考')).toBeNull();
      expect(await screen.findByRole('button', { name: 'gpt-5' })).toBeDefined();
    }
  });

  it('renders binary toggle UI for toggle-only models and stream note when thought stream is unavailable', async () => {
    const toggleConfig: SafeConfig = {
      ...baseConfig,
      model: 'kimi/kimi-k2.6',
      reasoning_effort: 'on',
      thinking_capability: {
        mode: 'toggle',
        options: ['off', 'on'],
        default: 'on',
        effective: 'on',
        supports_thought_stream: false,
        source: 'static',
      },
    };
    vi.mocked(fetch).mockImplementation(async (input) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path === '/api/models') {
        return json({
          providers: [
            { provider: 'kimi', models: ['kimi-k2.6'], context_limit: 1048576, needs_api_key: true, has_api_key: true },
          ],
        });
      }
      return json(toggleConfig);
    });
    useConfigStore.setState((state) => ({
      bySession: { ...state.bySession, s: toggleConfig },
    }));

    render(<ModelThinkingPicker />);
    const trigger = screen.getByRole('button', { name: '切换模型与思考强度' });
    expect(trigger.textContent).toContain('开启');

    fireEvent.click(trigger);
    const dialog = screen.getByRole('dialog', { name: '模型与思考强度' });
    fireEvent.click(within(dialog).getByRole('button', { name: /^深度思考/ }));
    expect(within(dialog).getByRole('button', { name: /^开启/ })).toBeDefined();
    expect(within(dialog).getByRole('button', { name: /^关闭/ })).toBeDefined();
    expect(within(dialog).queryByRole('button', { name: /^中/ })).toBeNull();
    expect(dialog.textContent).toContain('此接口不返回思考过程文本');
  });

  it('hides unconfigured providers and unconfigured ollama fallback model, and refreshes on open', async () => {
    const fallbackConfig: SafeConfig = {
      ...baseConfig,
      model: 'ollama/gemma4:e4b',
      thinking_capability: {
        mode: 'none',
        options: [],
        default: null,
        effective: null,
        supports_thought_stream: true,
        source: 'unknown',
      },
      api_keys_configured: { deepseek: true },
    };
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
              models: ['deepseek-flash', 'deepseek-v4-pro'],
              context_limit: 1000000,
              needs_api_key: true,
              has_api_key: true,
              configured_in_app: true,
            },
          ],
        });
      }
      if (path.startsWith('/api/config')) {
        return json(fallbackConfig);
      }
      return json({});
    });

    useConfigStore.setState((state) => ({
      bySession: { ...state.bySession, s: fallbackConfig },
    }));

    render(<ModelThinkingPicker />);
    const trigger = screen.getByRole('button', { name: '切换模型' });
    expect(trigger.textContent).toContain('未配置模型');
    expect(trigger.textContent).not.toContain('gemma4:e4b');

    fireEvent.click(trigger);
    expect(await screen.findByRole('button', { name: 'deepseek-flash' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'gemma4:e4b' })).toBeNull();
    expect(screen.queryByText('Qwen 通义')).toBeNull();
  });
});
