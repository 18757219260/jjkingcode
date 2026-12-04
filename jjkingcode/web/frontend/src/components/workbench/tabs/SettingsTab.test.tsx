import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SettingsDialog } from './SettingsTab';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useConfigStore } from '@/store/useConfigStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';

const modes = ['auto', 'accept-edits', 'accept-all', 'manual', 'plan'];
const config = { model: 'zhipu/fixture', permission_mode: 'auto', tool_profile: 'full',
  max_tokens: 1024, api_keys_configured: { zhipu: true, dashscope: false } };
function json(value: unknown): Response {
  return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => value } as Response;
}
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useConfigStore.getState().reset();
  useWorkbenchStore.getState().setSettingsOpen(true);
  vi.mocked(fetch).mockImplementation(async (input) => {
    const path = new URL(String(input), location.origin).pathname;
    if (path.startsWith('/api/models')) return json({ providers: [] });
    if (path === '/api/speech/capabilities') return json({ recording: { selected: null, backends: [] }, live: { selected: null, backends: [] } });
    if (path.startsWith('/api/platform/capabilities')) return json({ permission_modes: modes, profiles: ['full'] });
    if (path.startsWith('/api/config')) return json(config);
    throw new Error('Unexpected settings endpoint');
  });
});
afterEach(() => { useWorkbenchStore.getState().reset(); useChatStore.getState().bindUser(null); });

describe('settings parity', () => {
  it('scopes basic and advanced tabs and omits legacy sections', async () => {
    render(<SettingsDialog />);
    expect(await screen.findByText('识图模型')).toBeDefined();

    // Minimalist 2-tab sidebar only; legacy shells removed
    expect(screen.getByRole('button', { name: '基础配置' })).toBeDefined();
    expect(screen.getByRole('button', { name: '高级' })).toBeDefined();
    expect(screen.queryByRole('button', { name: '账号与余额' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Agent 预设' })).toBeNull();
    expect(screen.queryByRole('button', { name: '内置插件' })).toBeNull();
    expect(screen.queryByRole('combobox', { name: '权限模式' })).toBeNull();
    expect(screen.queryByText('会话隔离')).toBeNull();

    // Default '基础配置' shows merged LLM + preference + media settings, without '高级' panels
    expect(screen.getByText('语音识别设置')).toBeDefined();
    expect(screen.getByText('地图底图密钥（高德 / 天地图）')).toBeDefined();
    expect(screen.getByLabelText('单次任务请求上限')).toBeDefined();
    expect(screen.getByLabelText('最大生成Token数')).toBeDefined();
    expect(screen.getByText('展示思考过程')).toBeDefined();
    expect(screen.queryByText('详细输出')).toBeNull();
    expect(screen.queryByText('输入建议')).toBeNull();
    expect(screen.queryByText('反向代理与本地模型接口')).toBeNull();
    expect(screen.queryByText('对话与运行环境')).toBeNull();

    // Switch to '高级' tab
    fireEvent.click(screen.getByRole('button', { name: '高级' }));
    expect(screen.getByText('反向代理与本地模型接口')).toBeDefined();
    expect(screen.getByText('可选功能配置（JSON）')).toBeDefined();
    expect(screen.getByText('对话与运行环境')).toBeDefined();
    expect(screen.queryByText('识图模型')).toBeNull();
    expect(screen.queryByText('语音识别设置')).toBeNull();
    expect(screen.queryByText('地图底图密钥（高德 / 天地图）')).toBeNull();
  });
  it('does not select a provider or a model on behalf of a credential-only connection', async () => {
    localStorage.removeItem('jjkingcode_added_providers');
    render(<SettingsDialog />);
    fireEvent.click(await screen.findByRole('button', { name: /添加模型提供商/ }));
    const provider = screen.getByRole('combobox', { name: '服务提供商' });
    const model = screen.getByLabelText('默认生效模型（可选）');
    expect(provider.textContent).toContain('选择服务商');
    expect(model).toHaveProperty('value', '');
    provider.focus();
    fireEvent.keyDown(provider, { key: 'ArrowDown' });
    fireEvent.click(await screen.findByRole('option', { name: /Google Gemini/ }));
    expect(model).toHaveProperty('value', '');
    fireEvent.change(screen.getByLabelText('API 密钥'), { target: { value: 'fixture-only-key' } });
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    await screen.findByRole('button', { name: /添加模型提供商/ });
    const writes = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PATCH');
    expect(writes.map(([, options]) => JSON.parse(String(options?.body)).config)).toEqual([{ gemini_api_key: 'fixture-only-key' }]);
    localStorage.removeItem('jjkingcode_added_providers');
  });

  it('adds a gateway using a complete routed model ID without persisting its key in the browser', async () => {
    localStorage.removeItem('jjkingcode_added_providers');
    render(<SettingsDialog />);
    fireEvent.click(await screen.findByRole('button', { name: /添加模型提供商/ }));
    const provider = screen.getByRole('combobox', { name: '服务提供商' });
    provider.focus();
    fireEvent.keyDown(provider, { key: 'ArrowDown' });
    fireEvent.click(await screen.findByRole('option', { name: /Requesty/ }));
    fireEvent.change(screen.getByLabelText('API 密钥'), { target: { value: 'private-gateway-key' } });
    fireEvent.change(screen.getByLabelText('默认生效模型（可选）'), { target: { value: 'Vendor/Family/Model@eu' } });
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
    await waitFor(() => {
      const writes = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PATCH');
      expect(writes.map(([, options]) => JSON.parse(String(options?.body)).config)).toContainEqual({ model: 'requesty/Vendor/Family/Model@eu' });
    });
    expect(document.body.textContent).not.toContain('private-gateway-key');
    expect(localStorage.getItem('jjkingcode_added_providers')).not.toContain('private-gateway-key');
  });

  it('refreshes gateway capabilities only after an explicit click', async () => {
    localStorage.setItem('jjkingcode_added_providers', JSON.stringify(['requesty']));
    const previous = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, options) => {
      if (String(input).includes('/api/models/refresh')) return json({ provider: 'requesty', source: 'gateway',
        models: [{ id: 'Vendor/Model@eu', context_window: null, max_output_tokens: 2048, source: 'gateway' }],
        fetched_at: 1, cached: false, inference_verified: false });
      return previous(input, options);
    });
    render(<SettingsDialog />);
    const [firstEdit] = await screen.findAllByRole('button', { name: '编辑' });
    fireEvent.click(firstEdit);
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/api/models/refresh'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: '刷新模型列表' }));
    expect(await screen.findByRole('button', { name: /Vendor\/Model@eu/ })).toBeDefined();
    const refresh = vi.mocked(fetch).mock.calls.find(([url]) => String(url).includes('/api/models/refresh'))!;
    expect(refresh[1]?.method).toBe('POST');
    expect(JSON.parse(String(refresh[1]?.body))).toEqual({ session_id: 's', provider: 'requesty' });
    expect(screen.getByText(/点击下方按钮获取最新模型列表/)).toBeDefined();
    localStorage.removeItem('jjkingcode_added_providers');
  });

  it('writes bounded model request limits from the model limits controls without billing budgets', async () => {
    render(<SettingsDialog />);
    const requests = await screen.findByLabelText('单次任务请求上限');
    expect(screen.queryByLabelText('会话美元估算限额')).toBeNull();
    expect(screen.queryByLabelText('输入单价（USD／百万 Token）')).toBeNull();
    fireEvent.change(requests, { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: '保存请求上限' }));
    await waitFor(() => {
      const writes = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PATCH');
      expect(writes.map(([, options]) => JSON.parse(String(options?.body)).config)).toContainEqual({ max_model_requests_per_run: 12 });
    });
  });

  it('selects a backup image model across providers without changing chat model or credentials', async () => {
    const initialModel = 'openai/first-fixture';
    const selectedModel = 'gemini/second-fixture';
    const previous = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, options) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path === '/api/models') return json({ providers: [
        { provider: 'openai', models: ['first-fixture'] },
        { provider: 'gemini', models: ['gemini/second-fixture'] },
        { provider: 'runcrate', models: ['Vendor/Third@eu'] },
      ] });
      if (path === '/api/config') return json({ ...config,
        image_vision_model: options?.method === 'PATCH' ? selectedModel : initialModel });
      return previous(input, options);
    });
    render(<SettingsDialog />);
    fireEvent.click(await screen.findByText('识图模型'));
    const input = screen.getByLabelText('备用识图模型（留空清除）') as HTMLInputElement;
    expect(input.value).toBe(initialModel);
    await waitFor(() => {
      const list = document.getElementById(input.getAttribute('list')!);
      expect(Array.from(list?.querySelectorAll('option') ?? []).map((item) => item.value)).toEqual([
        initialModel, selectedModel, 'runcrate/Vendor/Third@eu',
      ]);
    });
    fireEvent.change(input, { target: { value: selectedModel } });
    fireEvent.click(screen.getByRole('button', { name: '保存识图模型' }));
    await waitFor(() => expect(useConfigStore.getState().bySession.s.image_vision_model).toBe(selectedModel));
    const writes = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PATCH');
    expect(writes).toHaveLength(1);
    expect(JSON.parse(String(writes[0][1]?.body))).toEqual({ session_id: 's', config: { image_vision_model: selectedModel } });
  });

  it('shows independent ASR credentials for a different chat provider and clears a saved secret', async () => {
    const previous = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, options) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path === '/api/speech/capabilities') {
        return json({
          selected: 'dashscope',
          backends: [
            {
              id: 'dashscope', label: '阿里云 DashScope', cloud: true, configured: false,
              sdk_available: true, ready: false, supports_live: true, supports_file: true,
              hotword_mode: 'vocabulary', target_endpoint: 'dashscope.aliyuncs.com · qwen-audio-3.1-asr-flash-streaming',
              target_fingerprint: `dashscope|${'d'.repeat(64)}`, cloud_consent_granted: false,
              credential_fields: [
                { name: 'api_key', label: 'DashScope API Key', secret: true, required: true, configured: false },
                { name: 'workspace_id', label: 'Workspace ID（可选）', secret: false, required: false, configured: false },
              ],
            },
          ],
        });
      }
      if (path === '/api/speech/credentials/dashscope' && options?.method === 'PUT') {
        return json({
          selected: 'dashscope',
          backends: [
            {
              id: 'dashscope', label: '阿里云 DashScope', cloud: true, configured: true,
              sdk_available: true, ready: true, target_endpoint: 'dashscope.aliyuncs.com · qwen-audio-3.1-asr-flash-streaming',
              target_fingerprint: `dashscope|${'d'.repeat(64)}`, cloud_consent_granted: true,
              credential_fields: [
                { name: 'api_key', label: 'DashScope API Key', secret: true, required: true, configured: true },
              ],
            },
          ],
        });
      }
      return previous(input, options);
    });
    render(<SettingsDialog />);
    fireEvent.click(await screen.findByText('语音识别设置'));
    const asr = await screen.findByLabelText(/DashScope API Key/);
    expect(asr.closest('.sr-only')).toBeNull();
    expect(asr.closest('details')?.querySelectorAll('input[type="password"]')).toHaveLength(1);
    expect(asr).toHaveProperty('type', 'password');
    fireEvent.change(asr, { target: { value: 'offline-asr-key' } });
    fireEvent.click(screen.getByLabelText('保存并授权向该云端服务发送语音'));
    fireEvent.click(screen.getByRole('button', { name: '保存并启用' }));
    await waitFor(() => expect(asr).toHaveProperty('value', ''));
    const puts = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PUT');
    expect(puts).toHaveLength(1);
    expect(JSON.parse(String(puts[0][1]?.body))).toEqual({
      session_id: 's',
      credentials: { api_key: 'offline-asr-key' },
      activate: true,
      confirm_cloud_target: true,
      target_fingerprint: `dashscope|${'d'.repeat(64)}`,
    });
    expect(document.body.textContent).not.toContain('offline-asr-key');
    expect(JSON.stringify(useConfigStore.getState().bySession.s)).not.toContain('offline-asr-key');
  });

  it('supports unified speech engine selection, multi-field credential save, chat-key opt-in, hotwords, and bound custom vision declaration', async () => {
    const previous = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, options) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path.startsWith('/api/config')) {
        return json({
          ...config,
          model: 'custom/my-vl',
          custom_base_url: 'https://custom.example/v1',
        });
      }
      if (path === '/api/speech/capabilities') {
        return json({
          selected: 'volcengine',
          backends: [
            {
              id: 'xasr_local', label: '本地 X-ASR', cloud: false, configured: true,
              sdk_available: true, ready: true, supports_live: true, supports_file: true,
              hotword_mode: 'none', credential_fields: [],
            },
            {
              id: 'volcengine', label: '火山引擎 / 豆包语音 v3', cloud: true, configured: false,
              sdk_available: true, ready: false, supports_live: true, supports_file: false,
              hotword_mode: 'vocabulary', verified: false,
              target_endpoint: 'openspeech.bytedance.com/api/v3/sauc/bigmodel_async',
              target_fingerprint: `volcengine|${'c'.repeat(64)}`,
              cloud_consent_granted: false,
              reuse_llm_provider: 'qwen', reuse_llm_enabled: false, llm_key_available: true,
              credential_fields: [
                { name: 'app_id', label: 'App Key', secret: false, required: true, configured: false },
                { name: 'access_key', label: 'Access Key', secret: true, required: true, configured: false },
              ],
            },
          ],
          hotwords: {
            packs: [
              { id: 'agri', label: '农事', count: 10 },
              { id: 'rs_gis', label: '遥感与 GIS', count: 10 },
            ],
            selected_packs: ['agri'],
            custom_terms: ['南粳46'],
            custom_count: 1,
            send_custom_to_cloud: false,
            effective_count: 10,
          },
        });
      }
      if (path === '/api/speech/credentials/volcengine' && options?.method === 'PUT') {
        return json({ selected: 'volcengine', backends: [] });
      }
      return previous(input, options);
    });
    render(<SettingsDialog />);
    fireEvent.click(await screen.findByText('语音识别设置'));
    const engineSelect = await screen.findByLabelText('语音引擎');
    fireEvent.change(engineSelect, { target: { value: 'xasr_local' } });
    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, o]) => o?.method === 'PATCH');
      expect(patches.map(([, o]) => JSON.parse(String(o?.body)).config)).toContainEqual({ speech_backend: 'xasr_local' });
    });

    fireEvent.click(screen.getByLabelText('复用 qwen 聊天密钥'));
    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, o]) => o?.method === 'PATCH');
      expect(patches.map(([, o]) => JSON.parse(String(o?.body)).config)).toContainEqual({
        speech_reuse_llm_keys: ['volcengine'],
      });
    });

    fireEvent.change(screen.getByLabelText(/App Key/), { target: { value: 'app-123' } });
    fireEvent.change(screen.getByLabelText(/Access Key/), { target: { value: 'tok-456' } });
    const confirmCloud = screen.getByLabelText('保存并授权向该云端服务发送语音');
    expect((confirmCloud as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/修改参数后，请先保存再勾选授权/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '保存并启用' }));
    await waitFor(() => {
      const puts = vi.mocked(fetch).mock.calls.filter(([, o]) => o?.method === 'PUT');
      expect(puts).toHaveLength(1);
      expect(JSON.parse(String(puts[0][1]?.body))).toEqual({
        session_id: 's',
        credentials: { app_id: 'app-123', access_key: 'tok-456' },
        activate: true,
        confirm_cloud_target: false,
      });
    });

    fireEvent.click(screen.getByText(/遥感与 GIS/));
    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, o]) => o?.method === 'PATCH');
      expect(patches.map(([, o]) => JSON.parse(String(o?.body)).config)).toContainEqual({
        speech_keyterm_packs: ['agri', 'rs_gis'],
      });
    });

    fireEvent.click(screen.getByText('识图模型'));
    const toolCheckbox = screen.getByLabelText('声明支持图片与工具调用');
    expect((toolCheckbox as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('声明支持图片输入'));
    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, o]) => o?.method === 'PATCH');
      expect(patches.map(([, o]) => JSON.parse(String(o?.body)).config)).toContainEqual({
        custom_vision_declaration: {
          provider: 'custom',
          endpoint: 'https://custom.example/v1',
          model: 'my-vl',
          image_input: true,
          with_tools: false,
        },
      });
    });
  });

  it('pre-fills active model and key status on edit, auto-selects model on first key-only add, and supports manual connectivity check', async () => {
    localStorage.removeItem('jjkingcode_added_providers');
    const previous = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, options) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path === '/api/models') {
        return json({
          providers: [
            { provider: 'deepseek', models: ['deepseek-v4-flash', 'deepseek-v4-pro'], context_limit: 1000000, needs_api_key: true, has_api_key: true },
          ],
        });
      }
      if (path === '/api/providers/check' && options?.method === 'POST') {
        return json({ ok: true, status: 'ok', http_status: 200, latency_ms: 88, message: '连通正常' });
      }
      if (path.startsWith('/api/config')) {
        if (options?.method === 'PATCH') {
          const patch = JSON.parse(String(options.body)).config;
          return json({
            ...config,
            model: patch.model ?? 'ollama/gemma4:e4b',
            api_keys_configured: { deepseek: true },
          });
        }
        return json({
          ...config,
          model: 'ollama/gemma4:e4b',
          api_keys_configured: {},
        });
      }
      return previous(input, options);
    });

    render(<SettingsDialog />);
    fireEvent.click(await screen.findByRole('button', { name: /添加模型提供商/ }));
    const provider = screen.getByRole('combobox', { name: '服务提供商' });
    provider.focus();
    fireEvent.keyDown(provider, { key: 'ArrowDown' });
    fireEvent.click(await screen.findByRole('option', { name: /DeepSeek/ }));
    fireEvent.change(screen.getByLabelText('API 密钥'), { target: { value: 'sk-ds-test' } });
    fireEvent.click(screen.getByRole('button', { name: '确认添加' }));

    await waitFor(() => {
      const writes = vi.mocked(fetch).mock.calls.filter(([, o]) => o?.method === 'PATCH');
      expect(writes.map(([, o]) => JSON.parse(String(o?.body)).config)).toContainEqual({
        model: 'deepseek/deepseek-v4-flash',
      });
    });

    // Click 测连通 on DeepSeek row
    fireEvent.click(await screen.findByRole('button', { name: '测连通' }));
    expect(await screen.findByText('连通 · 88ms')).toBeDefined();

    // Click 编辑 -> pre-fills deepseek-v4-flash and shows configured status
    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    expect(screen.getByText('已配置 API 密钥（留空保持不变）')).toBeDefined();
    expect(screen.getByPlaceholderText('已配置——输入新密钥可替换')).toBeDefined();
    expect((screen.getByLabelText('默认模型（留空不改）') as HTMLInputElement).value).toBe('deepseek-v4-flash');
    localStorage.removeItem('jjkingcode_added_providers');
  });
});
