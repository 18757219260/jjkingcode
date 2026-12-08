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
const recording = { selected: 'dashscope', backends: [{ id: 'dashscope', label: '阿里云测试服务', cloud: true, ready: true }] };
function recordingOptions() {
  return { ok: true, status: 200, json: async () => ({ recording }), headers: new Headers({ 'Content-Type': 'application/json' }) } as Response;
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
    useMediaStore.getState().selectAttachment('s', info.id);
    render(<ChatInputArea />);

    expect(screen.getByRole('button', { name: '移除：fixture.pdf' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '发送' }).hasAttribute('disabled')).toBe(false);
    expect(screen.getAllByRole('button', { name: '上传文件' })).toHaveLength(1);
    expect(document.querySelectorAll('#media-file-input')).toHaveLength(1);
  });
  for (const kind of ['audio', 'image'] as const) {
    it(`requires explicit ${kind} cloud consent and cancellation makes no request`, async () => {
      const info = seed(kind);
      const target = 'openai/vision-fixture @ https://example.invalid/v1';
      const seenPosts = () => vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'POST');
      vi.mocked(fetch).mockImplementation(async (_url, options) => options?.method === 'POST'
        ? response({ ...info, text: 'recognized text', status: kind === 'audio' ? 'transcribed_unreviewed' : 'vision_unreviewed', metadata: { review_required: true } })
        : kind === 'audio' ? recordingOptions() : { ok: true, status: 200, json: async () => ({ target }), headers: new Headers({ 'Content-Type': 'application/json' }) } as Response);
      render(<MediaPanel />);
      const button = screen.getByRole('button', { name: kind === 'audio' ? '录音转写' : '云端识图' });
      fireEvent.click(button);
      expect((await screen.findByRole('alertdialog')).textContent).toContain(kind === 'audio' ? '阿里云' : target);
      fireEvent.click(screen.getByRole('button', { name: '取消' }));
      expect(seenPosts()).toHaveLength(0);
      expect(button.hasAttribute('disabled')).toBe(false);
      fireEvent.click(button);
      fireEvent.click(await screen.findByRole('button', { name: '同意并识别' }));
      await waitFor(() => expect(screen.getByLabelText(`${info.filename} 文本内容`)).toHaveProperty('value', 'recognized text'));
      expect(seenPosts()).toHaveLength(1);
      expect(JSON.parse(String(seenPosts()[0][1]?.body))).toEqual({ cloud_consent: true, ...(kind === 'image' ? { vision_target: target } : { backend: 'dashscope' }) });
      expect(useMediaStore.getState().sessions.s.selected).toEqual({});
      expect(screen.getByRole('button', { name: '引用到对话' }).hasAttribute('disabled')).toBe(true);
      fireEvent.click(screen.getByRole('button', { name: '撤销填入' }));
      expect(screen.getByLabelText(`${info.filename} 文本内容`)).toHaveProperty('value', '');
      expect(seenPosts()).toHaveLength(1);
      expect(useMediaStore.getState().sessions.s.attachments[0].text).toBe('recognized text');
    });
  }
  it('extracts a local document without a cloud-consent dialog', async () => {
    const info = seed('document');
    vi.mocked(fetch).mockResolvedValue(response({ ...info, text: '本地PDF文字', status: 'text_extracted' }));
    render(<MediaPanel />);
    fireEvent.click(screen.getByRole('button', { name: '提取文字' }));
    await waitFor(() => expect(screen.getByLabelText('fixture.pdf 文本内容')).toHaveProperty('value', '本地PDF文字'));
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body)).cloud_consent).toBe(false);
  });
  it('retains a manual editor, error, and enabled retry button on cloud failure', async () => {
    seed('audio');
    vi.mocked(fetch).mockResolvedValueOnce(recordingOptions()).mockRejectedValue(new Error('云端不可用'));
    render(<MediaPanel />);
    fireEvent.click(screen.getByRole('button', { name: '录音转写' }));
    fireEvent.click(await screen.findByRole('button', { name: '同意并识别' }));
    await screen.findByText('云端不可用');
    expect(screen.getByLabelText('fixture.wav 文本内容')).toHaveProperty('value', '');
    expect(screen.getByRole('button', { name: '录音转写' }).hasAttribute('disabled')).toBe(false);
    expect(useMediaStore.getState().sessions.s.attachments).toHaveLength(1);
  });
  it('offers the configured local adapter explicitly when the active cloud adapter has no file capability', async () => {
    const info = seed('audio');
    vi.mocked(fetch).mockImplementation(async (_url, options) => {
      if (options?.method === 'POST') {
        return response({ ...info, text: '本地转写结果', status: 'transcribed_unreviewed', metadata: { review_required: true } });
      }
      return {
        ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }),
        json: async () => ({
          selected: 'gemini_live',
          backends: [{ id: 'gemini_live', label: 'Google Gemini Live', cloud: true, ready: true, supports_file: false }],
          recording: { selected: null, backends: [{ id: 'fixture_local', label: '本地测试引擎', cloud: false, ready: true, supports_file: true }] },
        }),
      } as Response;
    });
    render(<MediaPanel />);
    fireEvent.click(screen.getByRole('button', { name: '录音转写' }));
    const fallback = await screen.findByRole('button', { name: '本地转写' });
    expect(vi.mocked(fetch).mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true);
    fireEvent.click(fallback);
    await waitFor(() => expect(screen.getByLabelText('fixture.wav 文本内容')).toHaveProperty('value', '本地转写结果'));
    const post = vi.mocked(fetch).mock.calls.find(([, options]) => options?.method === 'POST');
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ cloud_consent: false, backend: 'fixture_local' });
  });
  it('does not pop up MediaPanel after an uploaded image is sent and accepted', async () => {
    const img: AttachmentInfo = {
      id: 'img-1', session_id: 's', filename: 'pasted.png', content_type: 'image/png',
      size: 200, status: 'uploaded_pending', text: null, metadata: {},
    };
    const originalSend = useChatStore.getState().sendPrompt;
    const sendPrompt = vi.fn(async () => {
      useChatStore.setState((state) => ({
        sessions: {
          ...state.sessions,
          s: { ...state.sessions.s, receipts: { ...state.sessions.s.receipts, 'req-img-1': 'accepted' } },
        },
      }));
      return 'req-img-1';
    });
    useChatStore.setState({ sendPrompt });
    try {
      useMediaStore.getState().acceptUploaded('s', img, useChatStore.getState().identityVersion);
      render(<ChatInputArea />);
      expect(screen.queryByLabelText('附件校对')).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: '发送' }));
      await waitFor(() => expect(sendPrompt).toHaveBeenCalled());
      await waitFor(() => expect(useMediaStore.getState().sessions.s.attachments).toEqual([]));
      expect(screen.queryByLabelText('附件校对')).toBeNull();
      expect(screen.queryByRole('link', { name: '打开原文件' })).toBeNull();
      expect(screen.queryByRole('button', { name: '云端识图' })).toBeNull();
      expect(screen.queryByRole('button', { name: '本地识字' })).toBeNull();
    } finally {
      useChatStore.setState({ sendPrompt: originalSend });
    }
  });
  it('renders only pending/unselected attachments in MediaPanel when a selected image and unreviewed audio coexist', () => {
    const img: AttachmentInfo = {
      id: 'img-selected', session_id: 's', filename: 'field.png', content_type: 'image/png',
      size: 200, status: 'uploaded_pending', text: null, metadata: {},
    };
    const audio: AttachmentInfo = {
      id: 'aud-pending', session_id: 's', filename: 'note.wav', content_type: 'audio/wav',
      size: 300, status: 'uploaded_pending', text: null, metadata: {},
    };
    const identity = useChatStore.getState().identityVersion;
    useMediaStore.getState().acceptUploaded('s', img, identity);
    useMediaStore.getState().acceptUploaded('s', audio, identity);
    render(<MediaPanel />);
    expect(screen.queryByText('field.png')).toBeNull();
    expect(screen.getByText('note.wav')).toBeTruthy();
  });
  it('immediately clears image attachments and never pops up MediaPanel even when sendPrompt rejects', async () => {
    const img: AttachmentInfo = {
      id: 'img-reject', session_id: 's', filename: 'pasted-reject.png', content_type: 'image/png',
      size: 200, status: 'uploaded_pending', text: null, metadata: {},
    };
    const originalSend = useChatStore.getState().sendPrompt;
    const sendPrompt = vi.fn(async () => { throw new Error('当前有任务正在运行，请稍候'); });
    useChatStore.setState({ sendPrompt });
    try {
      useChatStore.getState().setDraft('保留文本草稿');
      useMediaStore.getState().acceptUploaded('s', img, useChatStore.getState().identityVersion);
      render(<ChatInputArea />);
      expect(screen.queryByLabelText('附件校对')).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: '发送' }));
      await screen.findByText('当前有任务正在运行，请稍候');
      expect(useMediaStore.getState().sessions.s.attachments).toEqual([]);
      expect(useMediaStore.getState().sessions.s.selected).toEqual({});
      expect(useChatStore.getState().sessions.s.draft).toBe('保留文本草稿');
      expect(screen.queryByLabelText('附件校对')).toBeNull();
    } finally {
      useChatStore.setState({ sendPrompt: originalSend });
    }
  });
});
