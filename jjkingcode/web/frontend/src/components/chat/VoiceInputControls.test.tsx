import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ChatInputArea } from './ChatInputArea';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMediaStore } from '@/store/useMediaStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';

const fingerprint = `dashscope|${'a'.repeat(64)}`;
const originalStart = useVoiceInputStore.getState().start;
const originalStop = useVoiceInputStore.getState().stop;
const originalSend = useChatStore.getState().sendPrompt;
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: { ...emptySession(), draft: '原草稿' } } });
  useMediaStore.getState().reset(); useVoiceInputStore.getState().reset();
  vi.mocked(fetch).mockResolvedValue({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => ({ live: { selected: 'dashscope', backends: [{ id: 'dashscope', label: '语音服务', cloud: true, ready: true,
      target_fingerprint: fingerprint, cloud_consent_granted: false }] } }) } as Response);
});
afterEach(() => {
  useVoiceInputStore.setState({ start: originalStart, stop: originalStop });
  useChatStore.setState({ sendPrompt: originalSend });
  useChatStore.getState().bindUser(null);
});

describe('real voice controls and composer integration', () => {
  it('does not open the microphone without showing and accepting the active backend', async () => {
    const start = vi.fn(async () => {}); useVoiceInputStore.setState({ start });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    expect((await screen.findByRole('alertdialog')).textContent).toContain('语音服务');
    expect(start).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(start).not.toHaveBeenCalled();
  });
  it('passes the current text selection directly when starting speech', async () => {
    const start = vi.fn(async () => {}); useVoiceInputStore.setState({ start });
    render(<ChatInputArea />);
    const input = screen.getByLabelText('输入任务、农事记录或咨询') as HTMLTextAreaElement;
    input.setSelectionRange(1, 2);
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    fireEvent.click(await screen.findByRole('button', { name: '同意并开始' }));
    await waitFor(() => expect(start).toHaveBeenCalledWith('s', expect.objectContaining({ value: '原草稿', start: 1, end: 2 }), 'dashscope', fingerprint));
  });
  it('sends the final draft after stop resolves, not the earlier partial snapshot', async () => {
    let resolve!: () => void;
    const stop = vi.fn(() => new Promise<void>((done) => { resolve = done; }));
    const send = vi.fn(async () => 'accepted-key');
    useVoiceInputStore.setState({ stop, phase: 'listening', sessionId: 's' });
    useChatStore.setState({ sendPrompt: send });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expect(send).not.toHaveBeenCalled();
    await act(async () => { useChatStore.getState().setDraft('最终识别文字'); resolve(); });
    await waitFor(() => expect(send).toHaveBeenCalledWith('最终识别文字', [], expect.any(String)));
    expect(send).toHaveBeenCalledOnce();
  });
  it('does not send when stopping fails and keeps the draft available', async () => {
    const stop = vi.fn(async () => { throw new Error('语音停止超时'); });
    const send = vi.fn(async () => 'should-not-send');
    useVoiceInputStore.setState({ stop, phase: 'listening', sessionId: 's' }); useChatStore.setState({ sendPrompt: send });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await screen.findByText('语音停止超时');
    expect(send).not.toHaveBeenCalled();
    expect(screen.getByLabelText('输入任务、农事记录或咨询')).toHaveProperty('value', '原草稿');
  });
  it('shows startup feedback immediately while checking the voice backend', async () => {
    let respond!: (value: Response) => void;
    vi.mocked(fetch).mockReturnValueOnce(new Promise<Response>((resolve) => { respond = resolve; }));
    const start = vi.fn(async () => {}); useVoiceInputStore.setState({ start });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    expect(screen.getByRole('button', { name: '正在准备实时语音' })).toHaveProperty('disabled', true);
    expect(screen.queryByRole('button', { name: '停止实时语音' })).toBeNull();
    expect(start).not.toHaveBeenCalled();
    await act(async () => respond({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => ({ selected: 'fixture_local', backends: [{ id: 'fixture_local', label: '本地语音', cloud: false, ready: true }] }) } as Response));
    expect(start).toHaveBeenCalledOnce();
  });
  it('starts local X-ASR directly without a cloud-consent dialog', async () => {
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => ({ selected: 'xasr_local', backends: [{ id: 'xasr_local', label: '本地 X-ASR', cloud: false, ready: true }] }),
    } as Response);
    const start = vi.fn(async () => {});
    useVoiceInputStore.setState({ start });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    await waitFor(() => expect(start).toHaveBeenCalledWith('s', expect.objectContaining({ value: '原草稿' }), 'xasr_local'));
    expect(screen.queryByRole('alertdialog')).toBeNull();
  });
  it('starts directly for pre-confirmed cloud target without re-prompting, and persists consent when confirmed in dialog', async () => {
    const start = vi.fn(async () => {});
    useVoiceInputStore.setState({ start });
    vi.mocked(fetch).mockImplementation(async (input) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path === '/api/speech/capabilities') {
        return {
          ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
          json: async () => ({
            selected: 'dashscope',
            backends: [{
              id: 'dashscope', label: '阿里云 DashScope', cloud: true, ready: true,
              target_endpoint: 'dashscope.aliyuncs.com · qwen-audio',
              target_fingerprint: fingerprint,
              cloud_consent_granted: true,
            }],
          }),
        } as Response;
      }
      return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => ({}) } as Response;
    });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    await waitFor(() => expect(start).toHaveBeenCalledWith('s', expect.objectContaining({ value: '原草稿' }), 'dashscope', fingerprint));
    expect(screen.queryByRole('alertdialog')).toBeNull();

    start.mockClear();
    vi.mocked(fetch).mockImplementation(async (input) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path === '/api/speech/capabilities') {
        return {
          ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
          json: async () => ({
            selected: 'dashscope',
            backends: [{
              id: 'dashscope', label: '阿里云 DashScope', cloud: true, ready: true,
              target_endpoint: 'dashscope.aliyuncs.com · qwen-audio',
              target_fingerprint: fingerprint,
              cloud_consent_granted: false,
            }],
          }),
        } as Response;
      }
      return {
        ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
        json: async () => ({ model: 'zhipu/fixture', api_keys_configured: {} }),
      } as Response;
    });
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    expect((await screen.findByRole('alertdialog')).textContent).toContain('dashscope.aliyuncs.com');
    fireEvent.click(screen.getByRole('button', { name: '同意并开始' }));
    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, o]) => o?.method === 'PATCH');
      expect(patches.map(([, o]) => JSON.parse(String(o?.body)).config)).toContainEqual({
        speech_cloud_consent_target: fingerprint,
      });
    });
    await waitFor(() => expect(start).toHaveBeenCalledWith('s', expect.any(Object), 'dashscope', fingerprint));
  });
  it('tells the user when local pickup starts and can stop it before recognition is ready', () => {
    const stop = vi.fn(async () => {}); useVoiceInputStore.setState({ stop, phase: 'connecting', buffering: true, sessionId: 's' });
    render(<ChatInputArea />);
    expect(screen.getByText('已开始收音，可以说话。识别引擎启动中…')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '停止实时语音' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '停止收音' }));
    expect(stop).toHaveBeenCalledOnce();
  });
  it('indicates live speech owns the microphone and allows stopping it', () => {
    useVoiceInputStore.setState({ phase: 'listening', sessionId: 's' });
    render(<ChatInputArea />);
    expect(screen.getByRole('button', { name: '停止实时语音' })).toBeTruthy();
  });
});
