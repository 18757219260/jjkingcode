import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiRequest } from '@/lib/api';
import { useChatStore } from './useChatStore';
import { useProjectStore } from './useProjectStore';
import { useSessionStore } from './useSessionStore';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/lib/api')>(),
  apiRequest: vi.fn(),
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

const request = vi.mocked(apiRequest);

beforeEach(() => {
  request.mockReset();
  useProjectStore.getState().selectProject('project-a');
  useChatStore.getState().bindUser(1);
});

afterEach(() => {
  useChatStore.getState().bindUser(null);
  useProjectStore.getState().reset();
  localStorage.removeItem('jjkingcode.activeProjectId');
});

describe('project-scoped chat requests', () => {
  it('cancels home session creation on project change without reusing it for the next project', async () => {
    const first = deferred<{ session_id: string }>();
    const second = deferred<{ session_id: string }>();
    request.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);

    const firstPrompt = useChatStore.getState().sendPrompt('draft A');
    useProjectStore.getState().selectProject('project-b');
    const secondPrompt = useChatStore.getState().sendPrompt('draft B');
    expect(request.mock.calls[0][1]?.signal?.aborted).toBe(true);
    expect(JSON.parse(String(request.mock.calls[1][1]?.body)).project_id).toBe('project-b');

    useProjectStore.getState().selectProject('project-a');
    first.resolve({ session_id: 'old-session-a' });
    second.resolve({ session_id: 'old-session-b' });
    await expect(firstPrompt).rejects.toThrow('消息未发送');
    await expect(secondPrompt).rejects.toThrow('消息未发送');
    expect(useChatStore.getState().activeSessionId).toBeNull();
    expect(request).toHaveBeenCalledTimes(2);
  });

  it('does not connect or move a session after switching away and back', async () => {
    const creation = deferred<{ session: { id: string } }>();
    request.mockReturnValueOnce(creation.promise);
    const pending = useSessionStore.getState().createSession(undefined, 9);
    useProjectStore.getState().selectProject('project-b');
    useProjectStore.getState().selectProject('project-a');
    creation.resolve({ session: { id: 'old-session' } });
    await expect(pending).resolves.toBeNull();
    expect(useChatStore.getState().activeSessionId).toBeNull();
    expect(request).toHaveBeenCalledTimes(1);
  });

  it('does not refresh the previous project when folder creation completes late', async () => {
    const creation = deferred<object>();
    request.mockReturnValueOnce(creation.promise);
    const pending = useSessionStore.getState().createFolder('A folder');
    useProjectStore.getState().selectProject('project-b');
    creation.resolve({});
    await pending;
    expect(request).toHaveBeenCalledTimes(1);
  });

  it('keeps the active session when the server declines to delete it', async () => {
    useChatStore.setState({ activeSessionId: 'running-session' });
    request.mockResolvedValueOnce({ ok: false });
    await expect(useSessionStore.getState().deleteSession('running-session')).rejects.toThrow('无法删除该对话');
    expect(useChatStore.getState().activeSessionId).toBe('running-session');
    expect(request).toHaveBeenCalledTimes(1);
  });
});
