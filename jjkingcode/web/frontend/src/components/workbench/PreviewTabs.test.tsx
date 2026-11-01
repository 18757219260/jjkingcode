import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { PreviewResponse } from '@/generated/protocol';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { PreviewTabs } from './PreviewTabs';

const sha = 'a'.repeat(64);
const asset = (id: string) => ({ source: 'artifact' as const, id, run_id: 'run', session_id: 's', filename: `${id}.txt`,
  sha256: sha, content_type: 'text/plain', kind: 'text' as const, size_bytes: 5, metadata: {} });
const text = (id: string): PreviewResponse => ({ kind: 'text', asset: asset(id), artifact: null, truncated: false, reason: '', text: `${id} content` });
const json = (value: unknown) => ({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => value }) as Response;

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useWorkbenchStore.getState().reset();
  vi.mocked(fetch).mockImplementation(async (input) => json(text(new URL(String(input), location.origin).pathname.split('/')[3])));
});
afterEach(() => useChatStore.getState().bindUser(null));

describe('preview panel lifecycle and protocol', () => {
  it('mounts only the active preview and closes to the neighbour', async () => {
    useWorkbenchStore.getState().openArtifact('one'); useWorkbenchStore.getState().openArtifact('two');
    render(<PreviewTabs />);
    await screen.findByText('two content');
    expect(screen.queryByText('one content')).toBeNull();
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'one' }), { button: 0, ctrlKey: false });
    expect(useWorkbenchStore.getState().activePreviewKey).toBe('artifact:one');
    await screen.findByText('one content');
    expect(screen.queryByText('two content')).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: '关闭预览：one.txt' }));
    await screen.findByText('two content');
    expect(screen.getAllByRole('region', { name: '工件预览' })).toHaveLength(1);
  });
  it('keeps table pagination across a switch and fullscreen remount', async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const id = new URL(String(input), location.origin).pathname.split('/')[3];
      return json(id === 'one' ? { kind: 'table', asset: { ...asset(id), kind: 'table' }, artifact: null,
        truncated: false, reason: '', columns: ['number'], rows: Array.from({ length: 200 }, (_, index) => [String(index)]) } : text(id));
    });
    useWorkbenchStore.getState().openArtifact('one'); render(<PreviewTabs />);
    fireEvent.click(await screen.findByRole('button', { name: '下一页' }));
    expect(screen.getByText('101–200 / 200 行')).not.toBeNull();
    act(() => { useWorkbenchStore.getState().openArtifact('two'); }); await screen.findByText('two content');
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'one.txt' }), { button: 0, ctrlKey: false });
    await screen.findByText('101–200 / 200 行');
    fireEvent.click(screen.getByRole('button', { name: '全屏预览' }));
    await screen.findByRole('dialog', { name: '结果全屏预览' });
    await screen.findByText('101–200 / 200 行');
    fireEvent.click(screen.getByRole('button', { name: '退出预览全屏' }));
    await screen.findByText('101–200 / 200 行');
  });
  it('aborts a hidden preview and ignores its late response', async () => {
    let complete: (response: Response) => void = () => {};
    let signal: AbortSignal | undefined;
    vi.mocked(fetch).mockImplementation((input, options) => {
      const id = new URL(String(input), location.origin).pathname.split('/')[3];
      if (id === 'one') { signal = options?.signal as AbortSignal; return new Promise((resolve) => { complete = resolve; }); }
      return Promise.resolve(json(text(id)));
    });
    useWorkbenchStore.getState().openArtifact('one'); render(<PreviewTabs />);
    await waitFor(() => expect(signal).toBeDefined());
    act(() => { useWorkbenchStore.getState().openArtifact('two'); }); await screen.findByText('two content');
    expect(signal?.aborted).toBe(true);
    await act(async () => { complete(json(text('one'))); });
    expect(screen.queryByText('one content')).toBeNull();
  });
  it('rejects a wrong asset version instead of showing the body', async () => {
    useWorkbenchStore.getState().openPreview('artifact', 'one', 'b'.repeat(64)); render(<PreviewTabs />);
    await screen.findByText('预览响应的身份或文件版本不一致，已拒绝显示。');
    expect(screen.queryByText('one content')).toBeNull();
  });
  it('checks the generated protocol before rendering untrusted response data', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ ...text('one'), kind: 'script', text: 'not rendered' }));
    useWorkbenchStore.getState().openArtifact('one'); render(<PreviewTabs />);
    await screen.findByText('预览响应不符合当前协议，请刷新后重试。');
    expect(screen.queryByText('not rendered')).toBeNull();
  });
});
