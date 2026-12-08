import { beforeEach, afterEach, describe, expect, it } from 'vitest';
import type { FileReference } from '@/generated/protocol';
import { useChatStore } from './useChatStore';
import { emptySession } from './chatReducer';
import { referenceKey, useReferenceStore } from './useReferenceStore';

const reference: FileReference = { kind: 'data', id: 'file-1', sha256: 'a'.repeat(64) };
function waiting(key: string) {
  const previous = useChatStore.getState().sessions.s;
  useChatStore.setState({ sessions: { ...useChatStore.getState().sessions, s: { ...previous, outbox: { ...previous.outbox,
    [key]: { command: { type: 'prompt', session_id: 's', request_key: key, prompt: '', file_refs: [reference] },
      draft: '', displayText: '资料：source.csv', delivery: 'unknown', echoed: false },
  } } } });
}
function receipt(key: string, status: 'accepted' | 'rejected') {
  const state = useChatStore.getState(), view = state.sessions.s;
  useChatStore.setState({ sessions: { ...state.sessions, s: { ...view, receipts: { ...view.receipts, [key]: status } } } });
}
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession(), b: emptySession() } });
  useReferenceStore.getState().reset();
});
afterEach(() => useChatStore.getState().bindUser(null));

describe('explicit file reference snapshots', () => {
  it('copies source identity and leaves the existing draft and selected skill unchanged', () => {
    useChatStore.getState().setDraft('original draft'); useChatStore.getState().setActiveSkill('helper');
    const original = { ...reference };
    expect(useReferenceStore.getState().add('s', original, 'source.csv', 50)).toBe(true);
    original.sha256 = 'b'.repeat(64);
    expect(useReferenceStore.getState().sessions.s[referenceKey(reference)].reference.sha256).toBe(reference.sha256);
    expect(useChatStore.getState().sessions.s.draft).toBe('original draft');
    expect(useChatStore.getState().sessions.s.activeSkill).toBe('helper');
  });
  it('clears a sent selection revision when delivery is rejected or unknown and supports clearSession', () => {
    useReferenceStore.getState().add('s', reference, 'source.csv', 50);
    waiting('file-request-key');
    useReferenceStore.getState().markSent('s', 'file-request-key', { ...useReferenceStore.getState().sessions.s });
    expect(Object.keys(useReferenceStore.getState().sessions.s)).toHaveLength(1);
    receipt('file-request-key', 'rejected');
    expect(useReferenceStore.getState().sessions.s).toEqual({});

    useReferenceStore.getState().add('s', reference, 'source.csv', 50);
    useReferenceStore.getState().clearSession('s');
    expect(useReferenceStore.getState().sessions.s).toBeUndefined();
  });
  it('clears only the exact accepted selection revision', () => {
    useReferenceStore.getState().add('s', reference, 'source.csv', 50); waiting('file-request-key');
    useReferenceStore.getState().markSent('s', 'file-request-key', { ...useReferenceStore.getState().sessions.s });
    receipt('file-request-key', 'accepted');
    expect(useReferenceStore.getState().sessions.s).toEqual({});
  });
  it('keeps a newly reselected file when an older request is accepted', () => {
    useReferenceStore.getState().add('s', reference, 'source.csv', 50); waiting('file-request-key');
    useReferenceStore.getState().markSent('s', 'file-request-key', { ...useReferenceStore.getState().sessions.s });
    useReferenceStore.getState().add('s', reference, 'source.csv', 50);
    receipt('file-request-key', 'accepted');
    expect(Object.keys(useReferenceStore.getState().sessions.s)).toHaveLength(1);
  });
  it('rejects a late old-session picker callback and keeps references scoped to their session', () => {
    useReferenceStore.getState().add('s', reference, 'source.csv', 50);
    useChatStore.setState({ activeSessionId: 'b', navigationVersion: 100 });
    expect(useReferenceStore.getState().add('s', reference, 'old.csv', 50)).toBe(false);
    expect(useReferenceStore.getState().sessions.b).toBeUndefined();
    expect(useReferenceStore.getState().sessions.s[referenceKey(reference)].filename).toBe('source.csv');
  });
  it('separates data and artifact identities and enforces ten distinct files', () => {
    for (let index = 0; index < 10; index++) expect(useReferenceStore.getState().add('s', { ...reference, id: `file-${index}` }, `file-${index}`, 1)).toBe(true);
    expect(useReferenceStore.getState().add('s', { ...reference, kind: 'artifact' }, 'another source', 1)).toBe(false);
    expect(useReferenceStore.getState().error).toContain('10');
    expect(referenceKey(reference)).not.toBe(referenceKey({ ...reference, kind: 'artifact' }));
  });
  it('drops all selected metadata and pending receipts on identity change', () => {
    useReferenceStore.getState().add('s', reference, 'PRIVATE.csv', 50); waiting('file-request-key');
    useReferenceStore.getState().markSent('s', 'file-request-key', { ...useReferenceStore.getState().sessions.s });
    useChatStore.getState().bindUser(2);
    expect(useReferenceStore.getState().sessions).toEqual({});
  });
});
