import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PermissionModePicker } from './PermissionModePicker';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useConfigStore } from '@/store/useConfigStore';

function json(value: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => value,
  } as Response;
}

const baseConfig = {
  model: 'deepseek/deepseek-reasoner',
  thinking: true,
  thinking_budget: 10000,
  permission_mode: 'auto' as const,
  api_keys_configured: { deepseek: true },
};

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useConfigStore.getState().reset();

  vi.mocked(fetch).mockImplementation(async (input, options) => {
    const path = new URL(String(input), location.origin).pathname;
    if (path.startsWith('/api/config') && options?.method === 'PATCH') {
      const body = JSON.parse(String(options.body));
      return json({ ...baseConfig, ...body.config });
    }
    if (path.startsWith('/api/config')) {
      return json(baseConfig);
    }
    return json({});
  });
});

afterEach(() => {
  cleanup();
  useChatStore.getState().bindUser(null);
  useConfigStore.getState().reset();
});

describe('PermissionModePicker', () => {
  it('defaults to 自动判断 when config is unset and switches modes via PATCH /api/config', async () => {
    render(<PermissionModePicker />);

    const trigger = screen.getByRole('button', { name: '切换权限模式' });
    expect(trigger.textContent).toContain('自动判断');

    // Open menu -> lists all 5 modes with distinct icons
    fireEvent.click(trigger);
    const dialog = screen.getByRole('dialog', { name: '权限模式' });
    const iconNames = Array.from(dialog.querySelectorAll('[data-icon]')).map((el) =>
      el.getAttribute('data-icon'),
    );
    expect(iconNames).toHaveLength(5);
    expect(new Set(iconNames).size).toBe(5);
    expect(within(dialog).getByRole('button', { name: /只读规划/ })).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: /手动确认/ })).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: /自动判断/ })).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: /自动写文件/ })).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: /完全放行/ })).toBeTruthy();
    expect(within(dialog).queryByText('accept-edits')).toBeNull();
    expect(within(dialog).queryByText(/只看文件、查信息和写计划/)).toBeNull();

    // Switch to accept-edits
    fireEvent.click(within(dialog).getByRole('button', { name: /自动写文件/ }));
    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, opt]) => opt?.method === 'PATCH');
      expect(patches.map(([, opt]) => JSON.parse(String(opt?.body)).config)).toContainEqual({
        permission_mode: 'accept-edits',
      });
    });
    expect(screen.queryByRole('dialog', { name: '权限模式' })).toBeNull();
    expect(trigger.textContent).toContain('自动写文件');

    // Re-open and switch to plan
    fireEvent.click(trigger);
    const dialog2 = screen.getByRole('dialog', { name: '权限模式' });
    fireEvent.click(within(dialog2).getByRole('button', { name: /只读规划/ }));
    await waitFor(() => {
      const patches = vi.mocked(fetch).mock.calls.filter(([, opt]) => opt?.method === 'PATCH');
      expect(patches.map(([, opt]) => JSON.parse(String(opt?.body)).config)).toContainEqual({
        permission_mode: 'plan',
      });
    });
    expect(trigger.textContent).toContain('只读规划');
  });

  it('closes popover on Escape and outside click', () => {
    useConfigStore.setState((state) => ({
      bySession: {
        ...state.bySession,
        s: { ...baseConfig, permission_mode: 'manual' as const },
      },
    }));

    render(<PermissionModePicker />);
    const trigger = screen.getByRole('button', { name: '切换权限模式' });
    expect(trigger.textContent).toContain('手动确认');

    fireEvent.click(trigger);
    expect(screen.getByRole('dialog', { name: '权限模式' })).toBeTruthy();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: '权限模式' })).toBeNull();

    fireEvent.click(trigger);
    expect(screen.getByRole('dialog', { name: '权限模式' })).toBeTruthy();

    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole('dialog', { name: '权限模式' })).toBeNull();
  });
});
