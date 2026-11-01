import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import * as api from '@/lib/api';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});

afterEach(() => {
  useChatStore.getState().bindUser(null);
  vi.restoreAllMocks();
});

describe('useOwnedQuery loop prevention', () => {
  it('does not infinitely re-render when passed an inline parse arrow function', async () => {
    let calls = 0;
    vi.spyOn(api, 'apiRequest').mockImplementation(async () => {
      calls++;
      return { data: 'test' };
    });
    let renders = 0;
    function Consumer() {
      renders++;
      const query = useOwnedQuery('/api/test', { parse: (val: any) => val.data });
      return <div>{query.data ?? 'loading'}</div>;
    }
    render(<Consumer />);
    await waitFor(() => expect(screen.getByText('test')).not.toBeNull());
    await new Promise((r) => setTimeout(r, 50));
    expect(calls).toBe(1);
    expect(renders).toBeLessThanOrEqual(3);
  });
  it('does not re-enter loading state during background polling when data is already present', async () => {
    let calls = 0;
    vi.spyOn(api, 'apiRequest').mockImplementation(async () => {
      calls++;
      return { count: calls };
    });
    const loadingStates: boolean[] = [];
    function PollingConsumer() {
      const query = useOwnedQuery<{ count: number }>('/api/count', { pollMs: 50 });
      loadingStates.push(query.loading);
      return <div>{query.data?.count ?? 'none'}</div>;
    }
    const { unmount } = render(<PollingConsumer />);
    await waitFor(() => expect(screen.getByText('1')).not.toBeNull());
    loadingStates.length = 0;
    await waitFor(() => expect(screen.getByText('2')).not.toBeNull());
    unmount();
    expect(loadingStates).not.toContain(true);
  });
});
