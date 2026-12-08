import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from './useChatStore';
import { emptySession } from './chatReducer';
import { useMediaStore, referenceReady } from './useMediaStore';
import type { AttachmentInfo, TextSnapshot } from './useMediaStore';

const info: AttachmentInfo = { id: 'attachment-1', session_id: 's', filename: 'fixture.wav', content_type: 'audio/wav', size: 20,
  status: 'uploaded_pending', text: 'server text', metadata: {} };
function seed(attachment = info) {
  useMediaStore.setState({ sessions: { s: { attachments: [attachment], selected: {}, editors: {}, uploading: 0, recording: false, error: null } } });
  useMediaStore.getState().openEditor('s', attachment.id);
}
function json(value: unknown): Response { return { ok: true, status: 200,
  headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => value } as Response; }
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { resolve, promise }; }
const before: TextSnapshot = { value: 'local draft', start: 2, end: 5, direction: 'backward', scrollTop: 17 };
beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useMediaStore.getState().reset();
});
afterEach(() => useChatStore.getState().bindUser(null));

describe('reviewed attachment text', () => {
  it('treats an uploaded audio with null text as pending, not a rendering exception', () => {
    const pending = { ...info, text: null };
    expect(referenceReady(pending)).toBe(false);
    seed(pending);
    expect(useMediaStore.getState().sessions.s.editors[info.id].draft).toBe('');
    useMediaStore.getState().toggleReference('s', info.id);
    expect(useMediaStore.getState().sessions.s.selected).toEqual({});
  });
  it('preserves edits typed during recognition and supports explicit fill/undo without a server write', async () => {
    seed();
    useMediaStore.getState().setDraft('s', info.id, before.value);
    const reply = deferred<Response>();
    vi.mocked(fetch).mockReturnValueOnce(reply.promise);
    const processing = useMediaStore.getState().process('s', info.id, 'transcribe', true, before);
    useMediaStore.getState().setDraft('s', info.id, 'manual text while waiting');
    reply.resolve(json({ attachment: { ...info, status: 'transcribed_unreviewed', text: 'recognized text', metadata: { review_required: true } } }));
    await processing;
    const editor = () => useMediaStore.getState().sessions.s.editors[info.id];
    expect(editor().draft).toBe('manual text while waiting');
    expect(editor().replacement).toBe('recognized text');
    const actualBefore = { ...before, value: 'manual text while waiting' };
    useMediaStore.getState().useRecognition('s', info.id, actualBefore);
    expect(editor().draft).toBe('recognized text');
    useMediaStore.getState().undoRecognition('s', info.id);
    expect(editor().draft).toBe(actualBefore.value);
    expect(editor().restore).toEqual(actualBefore);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it('does not present text typed during save as already saved', async () => {
    seed(); useMediaStore.getState().setDraft('s', info.id, 'clicked review');
    const reply = deferred<Response>(); vi.mocked(fetch).mockReturnValueOnce(reply.promise);
    const saving = useMediaStore.getState().save('s', info.id);
    useMediaStore.getState().setDraft('s', info.id, 'new unsaved edits');
    reply.resolve(json({ attachment: { ...info, text: 'clicked review', status: 'transcript_reviewed', metadata: { reviewed: true } } }));
    await saving;
    const editor = useMediaStore.getState().sessions.s.editors[info.id];
    expect(editor.saved).toBe('clicked review'); expect(editor.draft).toBe('new unsaved edits');
    expect(useMediaStore.getState().sessions.s.selected).toEqual({});
    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body)).text).toBe('clicked review');
  });
  it('clears sent attachment selections on unknown or rejected delivery hints', () => {
    seed({ ...info, status: 'text_extracted' });
    useMediaStore.getState().toggleReference('s', info.id);
    const selection = { ...useMediaStore.getState().sessions.s.selected };
    const view = emptySession();
    view.outbox.key123456 = { command: { type: 'prompt', session_id: 's', prompt: '', request_key: 'key123456', attachment_ids: [info.id], skill_name: null }, draft: '', displayText: '', delivery: 'unknown', echoed: false };
    useChatStore.setState({ sessions: { s: view } });
    useMediaStore.getState().markSent('s', 'key123456', selection);
    expect(info.id in useMediaStore.getState().sessions.s.selected).toBe(true);
    useChatStore.getState().discardPending('key123456');
    expect(useMediaStore.getState().sessions.s.selected).toEqual({});
    expect(useMediaStore.getState().sessions.s.attachments).toEqual([]);
  });
  it('releases microphone tracks when MediaRecorder construction fails', async () => {
    const stop = vi.fn();
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true,
      value: { getUserMedia: vi.fn(async () => ({ getTracks: () => [{ stop }] })) } });
    class UnsupportedRecorder {
      static isTypeSupported() { return true; }
      constructor() { throw new Error('recorder unavailable'); }
    }
    vi.stubGlobal('MediaRecorder', UnsupportedRecorder);
    await expect(useMediaStore.getState().startRecording('s')).rejects.toThrow('unavailable');
    expect(stop).toHaveBeenCalledTimes(1);
  });
  it('invalidates recognition undo and replacement on later edits and save', async () => {
    seed();
    vi.mocked(fetch).mockResolvedValueOnce(json({ attachment: { ...info, text: 'recognized', status: 'transcribed_unreviewed' } }));
    await useMediaStore.getState().process('s', info.id, 'transcribe', true, before);
    expect(useMediaStore.getState().sessions.s.editors[info.id].undo).toEqual(before);
    useMediaStore.getState().setDraft('s', info.id, 'later manual edit');
    useMediaStore.getState().undoRecognition('s', info.id);
    expect(useMediaStore.getState().sessions.s.editors[info.id].draft).toBe('later manual edit');
    expect(useMediaStore.getState().sessions.s.editors[info.id].undo).toBeNull();
    vi.mocked(fetch).mockResolvedValueOnce(json({ attachment: { ...info, text: 'later manual edit', status: 'transcript_reviewed' } }));
    await useMediaStore.getState().save('s', info.id);
    expect(useMediaStore.getState().sessions.s.selected).toHaveProperty(info.id);
    expect(useMediaStore.getState().sessions.s.editors[info.id].undo).toBeNull();
  });
  it('deduplicates recognition and keeps an old session response out of the new conversation', async () => {
    seed();
    const reply = deferred<Response>(); vi.mocked(fetch).mockReturnValueOnce(reply.promise);
    const pending = useMediaStore.getState().process('s', info.id, 'transcribe', true, before);
    await useMediaStore.getState().process('s', info.id, 'transcribe', true, before);
    expect(fetch).toHaveBeenCalledTimes(1);
    useChatStore.setState({ activeSessionId: 'other', navigationVersion: 10 });
    reply.resolve(json({ attachment: { ...info, text: 'owned old session result', status: 'transcribed_unreviewed' } }));
    await pending;
    expect(useMediaStore.getState().sessions.other).toBeUndefined();
    expect(useChatStore.getState().activeSessionId).toBe('other');
    expect(useMediaStore.getState().sessions.s.attachments[0].session_id).toBe('s');
  });
  it('discards late recognition completely after logout or an identity change', async () => {
    seed();
    const reply = deferred<Response>(); vi.mocked(fetch).mockReturnValueOnce(reply.promise);
    const pending = useMediaStore.getState().process('s', info.id, 'transcribe', true, before);
    useChatStore.getState().bindUser(2);
    reply.resolve(json({ attachment: { ...info, text: 'PRIVATE OLD USER RESULT', status: 'transcribed_unreviewed' } }));
    await pending;
    expect(useMediaStore.getState().sessions).toEqual({});
  });
  it('clears sent attachments, selections, and editors on both accepted and rejected receipts and via clearSession', () => {
    const img: AttachmentInfo = {
      id: 'img-1', session_id: 's', filename: 'photo.png', content_type: 'image/png',
      size: 120, status: 'uploaded_pending', text: null, metadata: {},
    };
    const identity = useChatStore.getState().identityVersion;
    useMediaStore.getState().acceptUploaded('s', img, identity);
    useMediaStore.getState().openEditor('s', img.id);
    const selection = { ...useMediaStore.getState().sessions.s.selected };
    expect(img.id in selection).toBe(true);

    // Rejected receipt also removes sent attachment from selected, attachments, and editors.
    useChatStore.setState((state) => ({
      sessions: {
        ...state.sessions,
        s: { ...state.sessions.s, receipts: { ...state.sessions.s.receipts, 'req-rejected': 'rejected' } },
      },
    }));
    useMediaStore.getState().markSent('s', 'req-rejected', selection);
    expect(useMediaStore.getState().sessions.s.selected).toEqual({});
    expect(useMediaStore.getState().sessions.s.attachments).toEqual([]);
    expect(useMediaStore.getState().sessions.s.editors).toEqual({});

    // Re-upload and test accepted receipt + clearSession.
    useMediaStore.getState().acceptUploaded('s', img, identity);
    useMediaStore.getState().openEditor('s', img.id);
    const selection2 = { ...useMediaStore.getState().sessions.s.selected };
    useChatStore.setState((state) => ({
      sessions: {
        ...state.sessions,
        s: { ...state.sessions.s, receipts: { ...state.sessions.s.receipts, 'req-accepted': 'accepted' } },
      },
    }));
    useMediaStore.getState().markSent('s', 'req-accepted', selection2);
    expect(useMediaStore.getState().sessions.s.selected).toEqual({});
    expect(useMediaStore.getState().sessions.s.attachments).toEqual([]);
    expect(useMediaStore.getState().sessions.s.editors).toEqual({});

    useMediaStore.getState().acceptUploaded('s', img, identity);
    useMediaStore.getState().clearSession('s');
    expect(useMediaStore.getState().sessions.s.selected).toEqual({});
    expect(useMediaStore.getState().sessions.s.attachments).toEqual([]);
    expect(useMediaStore.getState().sessions.s.editors).toEqual({});
  });
});
