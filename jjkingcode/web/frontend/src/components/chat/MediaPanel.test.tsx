import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MediaPanel } from './MediaPanel';
import { ChatInputArea } from './ChatInputArea';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useMediaStore } from '@/store/useMediaStore';
import type { AttachmentInfo } from '@/store/useMediaStore';

function seed(kind: 'audio' | 'image' | 'document') {
  const info: AttachmentInfo = { id: 'attachment-1', session_id: 's', size: 20, text: null,
    filename: kind === 'audio' ? 'fixture.wav' : kind === 'image' ? 'fixture.png' : 'fixture.pdf',
    content_type: kind === 'audio' ? 'audio/wav' : kind === 'image' ? 'image/png' : 'application/pdf',
    status: 'uploaded_pending', metadata: {} };
  useMediaStore.setState({ sessions: { s: { attachments: [info], selected: {}, editors: {}, uploading: 0, recording: false, error: null } } });
  return info;
}
function response(info: AttachmentInfo): Response {
  return { ok: true, status: 200, json: async () => ({ attachment: info }),
    headers: new Headers({ 'Content-Type': 'application/json' }) } as Response;
}
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useMediaStore.getState().reset();
});
afterEach(() => useChatStore.getState().bindUser(null));

describe('media consent UI parity', () => {
  it('lets the production composer explicitly reference a reviewed document with a single upload control', () => {
    const info = { ...seed('document'), text: '已核对的文档原文', status: 'text_extracted' };
    useMediaStore.getState().acceptUploaded('s', info, useChatStore.getState().identityVersion);
    render(<ChatInputArea />);

    expect(screen.queryByRole('button', { name: '移除附件：fixture.pdf' })).toBeNull();
    fireEvent.click(screen.getByText(/附件校对与引用/));
    fireEvent.click(screen.getByRole('button', { name: '引用到聊天' }));

    expect(screen.getByRole('button', { name: '移除附件：fixture.pdf' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '发送' }).hasAttribute('disabled')).toBe(false);
    expect(screen.getAllByRole('button', { name: '上传文件' })).toHaveLength(1);
    expect(document.querySelectorAll('#media-file-input')).toHaveLength(1);
  });
  for (const kind of ['audio', 'image'] as const) {
    it(`requires explicit ${kind} cloud consent and cancellation makes no request`, async () => {
      const info = seed(kind);
      vi.mocked(fetch).mockResolvedValue(response({ ...info, text: 'recognized text',
        status: kind === 'audio' ? 'transcribed_unreviewed' : 'vision_unreviewed', metadata: { review_required: true } }));
      render(<MediaPanel />);
      const button = screen.getByRole('button', { name: kind === 'audio' ? '云端语音转写' : '云端图片识别' });
      fireEvent.click(button);
      expect(screen.getByRole('alertdialog').textContent).toContain(kind === 'audio' ? '阿里云' : '智谱');
      fireEvent.click(screen.getByRole('button', { name: '取消' }));
      expect(fetch).not.toHaveBeenCalled();
      expect(button.hasAttribute('disabled')).toBe(false);
      fireEvent.click(button);
      fireEvent.click(screen.getByRole('button', { name: '同意并识别' }));
      await waitFor(() => expect(screen.getByLabelText(`${info.filename}校对文本`)).toHaveProperty('value', 'recognized text'));
      expect(fetch).toHaveBeenCalledTimes(1);
      expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body)).cloud_consent).toBe(true);
      expect(useMediaStore.getState().sessions.s.selected).toEqual({});
      expect(screen.getByRole('button', { name: '引用到聊天' }).hasAttribute('disabled')).toBe(true);
      fireEvent.click(screen.getByRole('button', { name: '撤销本次识别填入' }));
      expect(screen.getByLabelText(`${info.filename}校对文本`)).toHaveProperty('value', '');
      expect(fetch).toHaveBeenCalledTimes(1);
      expect(useMediaStore.getState().sessions.s.attachments[0].text).toBe('recognized text');
    });
  }
  it('extracts a local document without a cloud-consent dialog', async () => {
    const info = seed('document');
    vi.mocked(fetch).mockResolvedValue(response({ ...info, text: '本地PDF文字', status: 'text_extracted' }));
    render(<MediaPanel />);
    fireEvent.click(screen.getByRole('button', { name: '本地提取文字' }));
    await waitFor(() => expect(screen.getByLabelText('fixture.pdf校对文本')).toHaveProperty('value', '本地PDF文字'));
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body)).cloud_consent).toBe(false);
  });
  it('retains a manual editor, error, and enabled retry button on cloud failure', async () => {
    seed('audio');
    vi.mocked(fetch).mockRejectedValue(new Error('云端不可用'));
    render(<MediaPanel />);
    fireEvent.click(screen.getByRole('button', { name: '云端语音转写' }));
    fireEvent.click(screen.getByRole('button', { name: '同意并识别' }));
    await screen.findByText('云端不可用');
    expect(screen.getByLabelText('fixture.wav校对文本')).toHaveProperty('value', '');
    expect(screen.getByRole('button', { name: '云端语音转写' }).hasAttribute('disabled')).toBe(false);
    expect(useMediaStore.getState().sessions.s.attachments).toHaveLength(1);
  });
});
