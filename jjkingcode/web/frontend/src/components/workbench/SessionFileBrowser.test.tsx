import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { BrowserEntry } from '@/generated/protocol';
import { browserDocument, browserEntry, browserListing, editableRun } from '@/test/fileFixtures';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useReferenceStore } from '@/store/useReferenceStore';
import { fileKey, useFileStore } from '@/store/useFileStore';
import { SessionFileBrowserDialog } from './SessionFileBrowser';

function json(body: unknown): Response { return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => body } as Response; }
function mockFiles(entry = browserEntry) {
  vi.mocked(fetch).mockImplementation(async (input) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname === '/api/runs/run-1') return json(editableRun);
    return json(url.pathname.endsWith('/file') ? browserDocument(entry) : browserListing(entry));
  });
}
async function select(name = 'source.csv') {
  const listing = screen.getByRole('region', { name: '会话文件列表' });
  fireEvent.click(await within(listing).findByRole('button', { name: new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) }));
  await screen.findByText(/group,value\s+A,10/);
}
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: { ...emptySession(), draft: '保留原草稿' } } });
  useReferenceStore.getState().reset(); useFileStore.getState().reset();
  useWorkbenchStore.getState().openFilesBrowser('uploads');
});
afterEach(() => useChatStore.getState().bindUser(null));

describe('owned session and upload browser', () => {
  it('quotes only the explicit version and keeps the existing chat draft unchanged', async () => {
    mockFiles(); render(<SessionFileBrowserDialog />);
    await select();
    fireEvent.click(screen.getByRole('button', { name: '引用到本轮对话' }));
    expect(useWorkbenchStore.getState().filesBrowserOpen).toBe(false);
    expect(useChatStore.getState().sessions.s.draft).toBe('保留原草稿');
    expect(Object.values(useReferenceStore.getState().sessions.s)[0].reference).toEqual(browserEntry.reference);
    expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
  });
  it('renders HTML-looking file text without executing or embedding it', async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = new URL(String(input), location.origin);
      return json(url.pathname.endsWith('/file') ? browserDocument(browserEntry, '<img src=x onerror="window.__fileXss=1"><script>bad()</script>') : browserListing());
    });
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '会话文件列表' });
    fireEvent.click(await within(listing).findByRole('button', { name: /source.csv/ }));
    await screen.findByText('<img src=x onerror="window.__fileXss=1"><script>bad()</script>');
    const preview = screen.getByRole('region', { name: '会话文件预览' });
    expect(preview.querySelector('img,script,iframe')).toBeNull();
    expect((window as unknown as { __fileXss?: number }).__fileXss).toBeUndefined();
  });
  it('does not bypass the review path for existing media attachments', async () => {
    const entry: BrowserEntry = { ...browserEntry, name: 'recording.wav', path: 'attachments/attachment-1', source: 'attachment',
      reference: null, attachment_id: 'attachment-1', session_id: 's', content_type: 'audio/wav' };
    mockFiles(entry); render(<SessionFileBrowserDialog />);
    await select('recording.wav');
    expect(screen.queryByRole('button', { name: '引用到本轮对话' })).toBeNull();
    expect(screen.getByRole('button', { name: '回所属会话校对／引用' })).toBeTruthy();
    expect(useReferenceStore.getState().sessions.s).toBeUndefined();
  });
  it('blocks copying over a browser draft before issuing a write request', async () => {
    mockFiles(); useWorkbenchStore.getState().selectRun('run-1');
    const key = useFileStore.getState().create('s', 'run-1', 'source.csv');
    useFileStore.getState().setText(key, 'unsaved draft');
    render(<SessionFileBrowserDialog />); await select();
    await waitFor(() => expect(screen.getByRole('button', { name: '复制到当前任务' }).hasAttribute('disabled')).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: '复制到当前任务' }));
    await screen.findByText('目标路径有未保存草稿，请先保存或另选名称；没有覆盖草稿。');
    expect(useFileStore.getState().documents[fileKey('s', 'run-1', 'source.csv')].text).toBe('unsaved draft');
    expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
  });
  it('rejects a preview with mismatched filename or version', async () => {
    vi.mocked(fetch).mockImplementation(async (input) => json(new URL(String(input), location.origin).pathname.endsWith('/file')
      ? { ...browserDocument(), sha256: 'c'.repeat(64) } : browserListing()));
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '会话文件列表' });
    fireEvent.click(await within(listing).findByRole('button', { name: /source.csv/ }));
    await screen.findByText('文件预览的身份或版本不一致。');
    expect(screen.getByRole('button', { name: '引用到本轮对话' }).hasAttribute('disabled')).toBe(true);
  });
  it('does not let an old-user preview reappear after an identity change', async () => {
    let resolve!: (value: Response) => void;
    vi.mocked(fetch).mockImplementation(async (input) => new URL(String(input), location.origin).pathname.endsWith('/file')
      ? new Promise<Response>((done) => { resolve = done; }) : json(browserListing()));
    render(<SessionFileBrowserDialog />);
    const listing = screen.getByRole('region', { name: '会话文件列表' });
    fireEvent.click(await within(listing).findByRole('button', { name: /source.csv/ }));
    await waitFor(() => expect(resolve).toBeTypeOf('function'));
    await act(async () => { useChatStore.getState().bindUser(2); resolve(json(browserDocument(browserEntry, 'PRIVATE OLD USER'))); });
    expect(screen.queryByText('PRIVATE OLD USER')).toBeNull();
    expect(useReferenceStore.getState().sessions).toEqual({});
    expect(useWorkbenchStore.getState().filesBrowserOpen).toBe(false);
  });
});
