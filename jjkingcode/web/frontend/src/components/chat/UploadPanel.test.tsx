import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { UploadControls, UploadQueue } from './UploadPanel';
import { ChatInputArea } from './ChatInputArea';
import { useUploadStore } from '@/store/useUploadStore';
import type { UploadItem } from '@/store/useUploadStore';
import { useChatStore } from '@/store/useChatStore';
import { useMediaStore, EMPTY_MEDIA } from '@/store/useMediaStore';
import { emptySession } from '@/store/chatReducer';
import { uploadIntent, uploadReply } from '@/test/uploadFixtures';

const originalEnqueue = useUploadStore.getState().enqueue;
const originalLoad = useUploadStore.getState().load;
const originalRefresh = useUploadStore.getState().refresh;
const seed = (values: Partial<UploadItem> = {}): UploadItem => ({ id: 'row-1', sid: 's', identity: useChatStore.getState().identityVersion,
  revision: 0, requestKey: 'request-key', filename: 'fixture.wav', contentType: 'audio/wav', size: 9, kind: 'media', file: null,
  hashes: [], attempted: true, intent: uploadIntent(), asset: null, phase: 'awaiting_file', confirmed: 4, sent: 4, hashed: 0, error: null, ...values });
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession(), b: emptySession() } });
  useUploadStore.getState().reset();
});
afterEach(() => { useUploadStore.setState({ enqueue: originalEnqueue, load: originalLoad, refresh: originalRefresh }); useChatStore.getState().bindUser(null); });

describe('multi-file and recovery UI', () => {
  it('keeps unknown transfers recoverable through the production composer directly on the item', () => {
    const refresh = vi.fn(async () => {});
    useUploadStore.setState({ refresh, items: [seed({ phase: 'unknown', file: new File(['123456789'], 'fixture.wav') })] });
    render(<ChatInputArea />);
    expect(screen.getByRole('button', { name: '重试：fixture.wav' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '移除：fixture.wav' })).toBeTruthy();
    expect(screen.getAllByRole('button', { name: '上传文件' })).toHaveLength(1);
    expect(screen.queryByText(/上传列表/)).toBeNull();
  });
  it('offers explicit recovery in standalone UploadQueue', () => {
    const load = vi.fn(async () => {});
    useUploadStore.setState({ load });
    render(<UploadQueue sid="s" />);
    fireEvent.click(screen.getByText(/上传列表/));
    fireEvent.click(screen.getByRole('button', { name: '恢复记录' }));
    expect(load).toHaveBeenCalledWith('s');
    expect(fetch).not.toHaveBeenCalled();
  });
  it('offers multiple files and camera input without redundant camera button or mic prompt', async () => {
    const enqueue = vi.fn(); useUploadStore.setState({ enqueue });
    const view = render(<UploadControls />);
    const picker = view.container.querySelector('#media-file-input') as HTMLInputElement;
    const camera = view.container.querySelector('#media-camera-input') as HTMLInputElement;
    expect(picker.multiple).toBe(true);
    expect(camera.accept).toBe('image/*'); expect(camera.getAttribute('capture')).toBe('environment');
    expect(screen.queryByRole('button', { name: '拍照上传' })).toBeNull();
    const first = new File(['a'], 'first.txt'), second = new File(['b'], 'second.tif');
    fireEvent.change(picker, { target: { files: [first, second] } });
    await waitFor(() => expect(enqueue).toHaveBeenCalledWith([first, second], 's', 'auto'));
    expect(fetch).not.toHaveBeenCalled();
  });
  it('enqueues files automatically in auto mode without redundant selection UI', async () => {
    const enqueue = vi.fn(); useUploadStore.setState({ enqueue });
    const view = render(<UploadControls />);
    expect(screen.queryByLabelText('上传用途')).toBeNull();
    const file = new File(['data'], 'table.csv');
    fireEvent.change(view.container.querySelector('#media-file-input')!, { target: { files: [file] } });
    await waitFor(() => expect(enqueue).toHaveBeenCalledWith([file], 's', 'auto'));
  });
  it('does not label all transmitted bytes as success before server commit', () => {
    useUploadStore.setState({ items: [seed({ phase: 'finalizing', sent: 9, confirmed: 9 })] });
    render(<UploadQueue sid="s" />);
    expect(screen.getByRole('progressbar', { name: 'fixture.wav上传进度' }).getAttribute('value')).toBe('9');
    expect(screen.getByText('处理中…')).toBeTruthy();
    expect(screen.queryByText(/^已上传$/)).toBeNull();
  });
  it('keeps other-session transfers separate until explicitly shown', () => {
    useUploadStore.setState({ items: [seed(), seed({ id: 'row-2', sid: 'b', filename: 'other.tif', kind: 'data' })] });
    render(<UploadQueue sid="s" />);
    expect(screen.queryByText('other.tif')).toBeNull();
    fireEvent.click(screen.getByRole('checkbox'));
    expect(screen.getByText('other.tif')).toBeTruthy();
    expect(screen.getByText(/其他对话 b/)).toBeTruthy();
  });
  it('does not restart a cancelled file just because the user opens a file chooser', () => {
    useUploadStore.setState({ items: [seed({ phase: 'cancelled', file: new File(['123456789'], 'fixture.wav') })] });
    render(<UploadQueue sid="s" />);
    fireEvent.click(screen.getByRole('button', { name: '重选文件' }));
    expect(useUploadStore.getState().items[0].phase).toBe('cancelled');
    expect(fetch).not.toHaveBeenCalled();
  });
  it('only removes a completed queue entry and never deletes the server file', () => {
    const complete = uploadReply(uploadIntent(), true);
    useUploadStore.setState({ items: [seed({ intent: complete.intent, phase: 'completed', sent: 9, confirmed: 9 })] });
    render(<UploadQueue sid="s" />);
    fireEvent.click(screen.getByRole('button', { name: '移除：fixture.wav' }));
    expect(useUploadStore.getState().items).toEqual([]);
    expect(fetch).not.toHaveBeenCalled();
  });
  it('revokes ObjectURL when an image upload chip unmounts', () => {
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    const createMock = vi.fn(() => 'blob:mock-preview-1');
    const revokeMock = vi.fn();
    URL.createObjectURL = createMock;
    URL.revokeObjectURL = revokeMock;
    try {
      const imgFile = new File(['pngbytes'], 'leaf.png', { type: 'image/png' });
      useUploadStore.setState({
        items: [seed({ phase: 'failed', contentType: 'image/png', filename: 'leaf.png', file: imgFile })],
      });
      const view = render(<ChatInputArea />);
      expect(createMock).toHaveBeenCalledWith(imgFile);
      view.unmount();
      expect(revokeMock).toHaveBeenCalledWith('blob:mock-preview-1');
    } finally {
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
    }
  });
  it('never mounts MediaPanel inside ChatInputArea even when media errors or unselected attachments exist', () => {
    useMediaStore.setState({
      sessions: {
        s: { ...EMPTY_MEDIA, error: '待确认媒体识别错误' },
      },
    });
    render(<ChatInputArea />);
    expect(screen.queryByLabelText('附件校对')).toBeNull();
    expect(screen.getByText('待确认媒体识别错误')).toBeTruthy();
  });
});
