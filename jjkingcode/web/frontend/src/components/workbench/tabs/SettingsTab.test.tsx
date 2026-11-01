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
