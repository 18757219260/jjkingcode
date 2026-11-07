import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SettingsDialog, permissionLabels } from './SettingsTab';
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
    if (path.startsWith('/api/platform/capabilities')) return json({ permission_modes: modes, profiles: ['full'] });
    if (path.startsWith('/api/config')) return json(config);
    throw new Error('Unexpected settings endpoint');
  });
});
afterEach(() => { useWorkbenchStore.getState().reset(); useChatStore.getState().bindUser(null); });

describe('settings parity', () => {
  it('renders every server-declared permission mode and writes the exact choice', async () => {
    render(<SettingsDialog />);
    const trigger = await screen.findByRole('combobox', { name: '权限模式' });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(modes.length));
    for (const mode of modes) expect(screen.getByRole('option', { name: `${permissionLabels[mode]}（${mode}）` })).toBeDefined();
    fireEvent.click(screen.getByRole('option', { name: '手动确认（manual）' }));
    await waitFor(() => {
      const writes = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PATCH');
      expect(writes).toHaveLength(1);
      expect(JSON.parse(String(writes[0][1]?.body))).toEqual({ session_id: 's', config: { permission_mode: 'manual' } });
    });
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
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/api/models/refresh'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: '刷新网关模型与能力' }));
    expect(await screen.findByRole('button', { name: /Vendor\/Model@eu/ })).toBeDefined();
    const refresh = vi.mocked(fetch).mock.calls.find(([url]) => String(url).includes('/api/models/refresh'))!;
    expect(refresh[1]?.method).toBe('POST');
    expect(JSON.parse(String(refresh[1]?.body))).toEqual({ session_id: 's', provider: 'requesty' });
    expect(screen.getByText(/目录可达不代表推理成功/)).toBeDefined();
    localStorage.removeItem('jjkingcode_added_providers');
  });

  it('writes bounded model request limits from the runtime budget controls', async () => {
    render(<SettingsDialog />);
    const requests = await screen.findByLabelText('每任务模型请求上限');
    fireEvent.change(requests, { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: '保存运行预算' }));
    await waitFor(() => {
      const writes = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PATCH');
      expect(writes.map(([, options]) => JSON.parse(String(options?.body)).config)).toContainEqual({ max_model_requests_per_run: 12 });
    });
  });

  it('shows independent ASR credentials for a different chat provider and clears a saved secret', async () => {
    render(<SettingsDialog />);
    fireEvent.click(await screen.findByText('媒体识别独立密钥'));
    const asr = await screen.findByLabelText('阿里云DashScope语音识别密钥');
    expect(asr.closest('.sr-only')).toBeNull();
    expect(screen.getByLabelText('智谱图片识别密钥')).toBeDefined();
    expect(asr).toHaveProperty('type', 'password');
    fireEvent.change(asr, { target: { value: 'offline-asr-key' } });
    fireEvent.submit(asr.closest('form')!);
    await waitFor(() => expect(asr).toHaveProperty('value', ''));
    const writes = vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PATCH');
    expect(writes).toHaveLength(1);
    expect(JSON.parse(String(writes[0][1]?.body))).toEqual({ session_id: 's', config: { dashscope_api_key: 'offline-asr-key' } });
    expect(document.body.textContent).not.toContain('offline-asr-key');
    expect(JSON.stringify(useConfigStore.getState().bySession.s)).not.toContain('offline-asr-key');
  });
});
