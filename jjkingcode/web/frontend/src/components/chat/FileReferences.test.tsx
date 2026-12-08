import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { FileReference } from '@/generated/protocol';
import { ChatInputArea } from './ChatInputArea';
import { FileReferences } from './FileReferences';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useReferenceStore } from '@/store/useReferenceStore';
import { useMediaStore } from '@/store/useMediaStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';

const reference: FileReference = { kind: 'data', id: 'file-1', sha256: 'a'.repeat(64) };
const originalSend = useChatStore.getState().sendPrompt;
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useReferenceStore.getState().reset(); useMediaStore.getState().reset(); useVoiceInputStore.getState().reset();
  useWorkbenchStore.getState().reset();
});
afterEach(() => { useChatStore.setState({ sendPrompt: originalSend }); useChatStore.getState().bindUser(null); });

describe('explicit file reference composer', () => {
  it('sends a file-only request with the exact version and compact display text', async () => {
    useReferenceStore.getState().add('s', reference, 'source.csv', 50);
    const send = vi.fn(async () => 'request-12345'); useChatStore.setState({ sendPrompt: send });
    render(<ChatInputArea />);
    expect(screen.getByRole('button', { name: '发送' }).hasAttribute('disabled')).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledWith('', [], '请处理所选资料文件。\n\n资料：source.csv', [reference]));
    expect(Object.values(useReferenceStore.getState().sessions.s ?? {})).toHaveLength(0);
  });
  it('does not execute file-looking names or remove any server file when unquoting', () => {
    useReferenceStore.getState().add('s', reference, '<img src=x onerror=bad>.csv', 50);
    render(<FileReferences sid="s" />);
    expect(screen.getByText('<img src=x onerror=bad>.csv')).toBeTruthy();
    expect(document.querySelector('[aria-label="已引用文件"] img')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '取消引用：<img src=x onerror=bad>.csv' }));
    expect(useReferenceStore.getState().sessions.s).toEqual({});
    expect(fetch).not.toHaveBeenCalled();
  });
  it('clears file references while keeping the text draft intact when sending is rejected', async () => {
    useChatStore.getState().setDraft('原始任务'); useReferenceStore.getState().add('s', reference, 'source.csv', 50);
    const send = vi.fn(async () => { throw new Error('版本已变化，请核对'); }); useChatStore.setState({ sendPrompt: send });
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await screen.findByText('版本已变化，请核对');
    expect(useChatStore.getState().sessions.s.draft).toBe('原始任务');
    expect(Object.values(useReferenceStore.getState().sessions.s ?? {})).toHaveLength(0);
  });
  it('opens the unified file workbench directly when clicking 选择已有文件', () => {
    render(<ChatInputArea />);
    fireEvent.click(screen.getByRole('button', { name: '选择已有文件' }));
    const wb = useWorkbenchStore.getState();
    expect(wb.isOpen).toBe(true);
    expect(wb.activeTab).toBe('files');
    expect(wb.filesSection).toBe('input');
    expect(wb.filesBrowserOpen).toBe(false);
  });
});
