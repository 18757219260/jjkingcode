import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ChatInputArea } from './ChatInputArea';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMediaStore } from '@/store/useMediaStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';

const originalStart = useVoiceInputStore.getState().start;
const originalStop = useVoiceInputStore.getState().stop;
const originalSend = useChatStore.getState().sendPrompt;
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: { ...emptySession(), draft: '原草稿' } } });
  useMediaStore.getState().reset(); useVoiceInputStore.getState().reset();
});
afterEach(() => {
  useVoiceInputStore.setState({ start: originalStart, stop: originalStop });
  useChatStore.setState({ sendPrompt: originalSend });
  useChatStore.getState().bindUser(null);
});

describe('real voice controls and composer integration', () => {
  it('starts real-time speech directly on button click without popup', async () => {
    const start = vi.fn(async () => {}); useVoiceInputStore.setState({ start });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    await waitFor(() => expect(start).toHaveBeenCalledWith('s', expect.objectContaining({ value: '原草稿' })));
  });
  it('passes the current text selection directly when starting speech', async () => {
    const start = vi.fn(async () => {}); useVoiceInputStore.setState({ start });
    render(<ChatInputArea />);
    const input = screen.getByLabelText('输入任务、农事记录或咨询') as HTMLTextAreaElement;
    input.setSelectionRange(1, 2);
    fireEvent.click(screen.getByRole('button', { name: '实时语音输入' }));
    await waitFor(() => expect(start).toHaveBeenCalledWith('s', expect.objectContaining({ value: '原草稿', start: 1, end: 2 })));
    expect(fetch).not.toHaveBeenCalled();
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
  it('indicates live speech owns the microphone and allows stopping it', () => {
    useVoiceInputStore.setState({ phase: 'listening', sessionId: 's' });
    render(<ChatInputArea />);
    expect(screen.getByRole('button', { name: '停止实时语音' })).toBeTruthy();
  });
});
