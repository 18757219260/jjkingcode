import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ChatInputArea } from './ChatInputArea';
import { clearSlashCommandCache } from './SlashCommandMenu';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';

const mockApiRequest = vi.fn();

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    apiRequest: (...args: unknown[]) => mockApiRequest(...args),
  };
});

beforeEach(() => {
  clearSlashCommandCache();
  mockApiRequest.mockReset();
  mockApiRequest.mockImplementation(async (url: string) => {
    if (url.startsWith('/api/platform/commands')) {
      return {
        commands: [
          { name: 'compact', description: '压缩当前会话上下文', subcommands: [] },
          { name: 'help', description: '显示可用命令', subcommands: [] },
          { name: 'permissions', description: '管理当前会话工具权限', subcommands: ['accept-edits', 'plan'] },
        ],
      };
    }
    if (url.startsWith('/api/skills')) {
      return {
        skills: [
          {
            name: 'agri-structed',
            description: '结构化水稻小麦农事记录',
            source: 'builtin',
            context: 'inline',
            tools: ['Read'],
            argument_hint: '',
            user_invocable: true,
            available: true,
            unavailable_tools: [],
            readiness: 'declared_tools_only',
          },
        ],
      };
    }
    return {};
  });

  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's1', sessions: { s1: emptySession() } });
});

afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
});

describe('SlashCommandMenu', () => {
  it('opens on / and lists commands and skills', async () => {
    render(<ChatInputArea />);
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/' } });

    const menu = await screen.findByRole('listbox', { name: '命令与技能补全' });
    expect(within(menu).getByText('/compact')).toBeTruthy();
    expect(within(menu).getByText('/permissions')).toBeTruthy();
    expect(within(menu).getByText('/agri-structed')).toBeTruthy();
  });

  it('filters entries, supports keyboard navigation and Enter selection', async () => {
    render(<ChatInputArea />);
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/' } });

    await screen.findByText('/compact');
    fireEvent.change(input, { target: { value: '/co' } });
    expect(screen.getByText('/compact')).toBeTruthy();
    expect(screen.queryByText('/help')).toBeNull();

    fireEvent.keyDown(input, { key: 'Enter' });
    expect(useChatStore.getState().sessions.s1.draft).toBe('/compact');
    await waitFor(() => {
      expect(screen.queryByRole('listbox', { name: '命令与技能补全' })).toBeNull();
    });
  });

  it('transitions to subcommand options and dismisses on Escape', async () => {
    render(<ChatInputArea />);
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/per' } });

    await screen.findByText('/permissions');
    fireEvent.keyDown(input, { key: 'Tab' });
    expect(useChatStore.getState().sessions.s1.draft).toBe('/permissions ');

    expect(await screen.findByText('/permissions accept-edits')).toBeTruthy();
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(useChatStore.getState().sessions.s1.draft).toBe('/permissions plan ');

    fireEvent.change(input, { target: { value: '/' } });
    await screen.findByRole('listbox', { name: '命令与技能补全' });
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByRole('listbox', { name: '命令与技能补全' })).toBeNull();
  });
});
