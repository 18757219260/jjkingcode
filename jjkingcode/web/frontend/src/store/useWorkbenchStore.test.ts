import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { useChatStore } from './useChatStore';
import { emptySession } from './chatReducer';
import { MAX_PREVIEW_TABS, useWorkbenchStore } from './useWorkbenchStore';

beforeEach(() => {
  useChatStore.getState().bindUser(null); useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession(), other: emptySession() } });
  useWorkbenchStore.getState().reset();
});
afterEach(() => useChatStore.getState().bindUser(null));
const store = () => useWorkbenchStore.getState();

describe('bounded owned preview tabs', () => {
  it('opens through the original artifact entry and reactivates without duplicates', () => {
    store().openArtifact('first'); store().openArtifact('second'); store().openArtifact('first');
    expect(store().activeTab).toBe('files');
    expect(store().filesSection).toBe('output');
    expect(store().previewTabs).toHaveLength(2);
    expect(store().selectedArtifactId).toBe('first');
    expect(store().activePreviewKey).toBe('artifact:first');
    store().openFiles('run-1');
    expect(store().activeTab).toBe('files');
    expect(store().filesSection).toBe('output');
    expect(store().selectedRunId).toBe('run-1');
    expect(store().activePreviewKey).toBeNull();
  });
  it('rejects the eleventh without evicting existing results', () => {
    for (let i = 0; i < MAX_PREVIEW_TABS; i++) expect(store().openPreview('artifact', String(i))).toBe(true);
    const previous = store().previewTabs;
    expect(store().openPreview('artifact', 'eleventh')).toBe(false);
    expect(store().previewTabs).toBe(previous);
    expect(store().previewError).toContain('10');
    expect(store().selectedArtifactId).toBe('9');
  });
  it('separates artifact and upload IDs, binds the version and refuses a different SHA', () => {
    store().openPreview('artifact', 'same', 'a'.repeat(64), 'result');
    store().openPreview('data', 'same', 'b'.repeat(64), 'upload');
    expect(store().previewTabs).toHaveLength(2);
    expect(store().openPreview('artifact', 'same', 'c'.repeat(64))).toBe(false);
    expect(store().previewTabs[0].sha256).toBe('a'.repeat(64));
  });
  it('retains display state when going back to the index or switching tabs', () => {
    store().openArtifact('first');
    store().updatePreviewView('artifact:first', { tablePage: 1, page: 3 }, store().previewEpoch);
    store().openArtifact('second'); store().backToArtifacts();
    expect(store().activePreviewKey).toBeNull();
    expect(store().previewTabs).toHaveLength(2);
    store().activatePreview('artifact:first');
    expect(store().previewTabs[0].view).toEqual({ tablePage: 1, page: 3 });
  });
  it('closes the active tab to its neighbour and drops the closed state', () => {
    store().openArtifact('first'); store().openArtifact('second'); store().openArtifact('third');
    store().activatePreview('artifact:second'); store().closePreview('artifact:second');
    expect(store().selectedArtifactId).toBe('third');
    store().closePreview('artifact:third'); expect(store().selectedArtifactId).toBe('first');
    store().setPreviewFullscreen(true); store().closePreview('artifact:first');
    expect(store().previewTabs).toEqual([]); expect(store().previewFullscreen).toBe(false);
  });
  it('rejects a stale async version or view callback after conversation changes', () => {
    store().openArtifact('first'); const epoch = store().previewEpoch;
    useChatStore.setState({ activeSessionId: 'other' }); store().openArtifact('first');
    expect(store().resolvePreview('artifact:first', 'a'.repeat(64), 'old', epoch)).toBe(false);
    store().updatePreviewView('artifact:first', { page: 5 }, epoch);
    expect(store().previewTabs[0].view).toEqual({}); expect(store().previewTabs[0].sha256).toBeNull();
  });
  it('clears tabs and fullscreen for identity and scope changes', () => {
    store().openArtifact('first'); store().setPreviewFullscreen(true); store().setScope('all');
    expect(store().previewTabs).toEqual([]); expect(store().previewFullscreen).toBe(false);
    store().openArtifact('second');
    useChatStore.setState({ identityVersion: useChatStore.getState().identityVersion + 1 });
    expect(store().previewTabs).toEqual([]);
  });
  it('does not let a version receipt rewrite an already bound revision', () => {
    store().openPreview('artifact', 'first', 'a'.repeat(64));
    expect(store().resolvePreview('artifact:first', 'b'.repeat(64), 'wrong', store().previewEpoch)).toBe(false);
    expect(store().previewTabs[0].sha256).toBe('a'.repeat(64));
  });
  it('opens the unified file workbench directly to a specific section', () => {
    store().openArtifact('first');
    store().openFiles('run-1');
    store().openFileWorkbench('input');
    expect(store().isOpen).toBe(true);
    expect(store().activeTab).toBe('files');
    expect(store().filesSection).toBe('input');
    expect(store().selectedRunId).toBeNull();
    expect(store().activePreviewKey).toBeNull();
    expect(store().mobileView).toBe('workbench');
  });
  it('opens a project file path in the project section', () => {
    store().openProjectFile('src/calc.py');
    expect(store().isOpen).toBe(true);
    expect(store().activeTab).toBe('files');
    expect(store().filesSection).toBe('project');
    expect(store().projectFocusPath).toBe('src/calc.py');
  });
});
