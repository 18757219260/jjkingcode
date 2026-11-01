import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from './useChatStore';
import { useFileStore, draftDirty } from './useFileStore';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}
function json(value: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => value } as Response;
}
const hash = (character: string) => character.repeat(64);
const document = (text: string, sha = hash('a')) => ({ path: 'analysis.py', text, sha256: sha, size_bytes: text.length, editable: true, reason: '' });
beforeEach(() => { useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1); useFileStore.getState().reset(); });
afterEach(() => useChatStore.getState().bindUser(null));

describe('owned conditional file editor', () => {
  it('saves the clicked version while preserving typing performed during save', async () => {
    const reply = deferred<Response>();
    vi.mocked(fetch).mockReturnValueOnce(reply.promise);
    const key = useFileStore.getState().create('s', 'r', 'analysis.py');
    useFileStore.getState().setText(key, 'clicked version');
    const saving = useFileStore.getState().save(key);
    useFileStore.getState().setText(key, 'new local edits');
    reply.resolve(json({ saved: true, sha256: hash('a'), size_bytes: 15 }));
    await saving;
    const draft = useFileStore.getState().documents[key];
    expect(draft.baseText).toBe('clicked version');
    expect(draft.text).toBe('new local edits');
    expect(draftDirty(draft)).toBe(true);
    const request = JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body));
    expect(request).toEqual({ path: 'analysis.py', text: 'clicked version', sha256: null });
  });
  it('keeps local text and marks a version conflict instead of overwriting', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ error: 'version conflict' }, 409));
    const key = useFileStore.getState().create('s', 'r', 'analysis.py');
    useFileStore.getState().setText(key, 'must survive');
    await useFileStore.getState().save(key);
    expect(useFileStore.getState().documents[key].text).toBe('must survive');
    expect(useFileStore.getState().documents[key].conflict).toBe(true);
    expect(useFileStore.getState().documents[key].saving).toBe(false);
  });
  it('never drops one of twenty dirty drafts to make room for another', () => {
    for (let index = 0; index < 20; index++) useFileStore.getState().create('s', 'r', `file-${index}.py`);
    expect(() => useFileStore.getState().create('s', 'r', 'extra.py')).toThrow('20');
    expect(Object.keys(useFileStore.getState().documents)).toHaveLength(20);
  });
  it('does not overwrite text edited while a force-reread is pending', async () => {
    const reread = deferred<Response>();
    vi.mocked(fetch).mockResolvedValueOnce(json(document('saved'))).mockReturnValueOnce(reread.promise);
    const key = await useFileStore.getState().open('s', 'r', 'analysis.py');
    useFileStore.getState().setText(key, 'local');
    const pending = useFileStore.getState().open('s', 'r', 'analysis.py', true);
    useFileStore.getState().setText(key, 'new local');
    reread.resolve(json(document('remote update', hash('b'))));
    await pending;
    expect(useFileStore.getState().documents[key].text).toBe('new local');
    expect(useFileStore.getState().documents[key].baseSha).toBe(hash('a'));
  });
  it('cannot resurrect a previous user draft from a late save response', async () => {
    const reply = deferred<Response>();
    vi.mocked(fetch).mockReturnValueOnce(reply.promise);
    const key = useFileStore.getState().create('s', 'r', 'analysis.py');
    useFileStore.getState().setText(key, 'private user one');
    const pending = useFileStore.getState().save(key);
    useChatStore.getState().bindUser(2);
    reply.resolve(json({ saved: true, sha256: hash('a'), size_bytes: 16 }));
    await pending;
    expect(useFileStore.getState().documents).toEqual({});
  });
});
