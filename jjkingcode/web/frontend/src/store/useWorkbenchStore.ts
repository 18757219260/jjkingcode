import { create } from 'zustand';
import type { FilesSection, MobileView, RunsViewMode, WorkbenchTab } from '@/types/workbench';
import type { PreviewTab, PreviewViewState } from '@/types/preview';
import { previewKey } from '@/types/preview';
import { useChatStore } from './useChatStore';

export const MAX_PREVIEW_TABS = 10;
export type SettingsTabKey = 'basic' | 'advanced' | 'mcp' | 'plugins' | 'memory';
export type RunsSubTab = 'timeline' | 'plan';
export interface BtwState {
  open: boolean;
  question: string;
  answer: string;
  model: string;
  loading: boolean;
  error: string | null;
}
interface WorkbenchState {
  isOpen: boolean;
  sidebarOpen: boolean;
  activeTab: WorkbenchTab;
  filesSection: FilesSection;
  runsViewMode: RunsViewMode;
  runsSubTab: RunsSubTab;
  mobileView: MobileView;
  settingsOpen: boolean;
  settingsTab: SettingsTabKey;
  contextDialogOpen: boolean;
  clearDialogOpen: boolean;
  goalDialogOpen: boolean;
  goalVersion: number;
  tasksVersion: number;
  btw: BtwState;
  filesBrowserOpen: boolean;
  filesBrowserSpace: 'session' | 'uploads';
  selectedRunId: string | null;
  selectedArtifactId: string | null;
  previewTabs: PreviewTab[];
  activePreviewKey: string | null;
  previewError: string | null;
  previewFullscreen: boolean;
  previewEpoch: number;
  scope: 'session' | 'all';
  agriDataVersion: number;
  agriFocusPlotId: string | null;
  projectFocusPath: string | null;
  projectDirByProject: Record<string, string>;
  projectSelectedByProject: Record<string, string | null>;
  filesInputSource: 'session' | 'uploads';
  sessionBrowserPaths: Record<string, string>;
  setIsOpen: (open: boolean) => void;
  setSidebarOpen: (open: boolean) => void;
  setActiveTab: (tab: WorkbenchTab) => void;
  toggleTab: (tab: WorkbenchTab) => void;
  setFilesSection: (section: FilesSection) => void;
  setRunsViewMode: (mode: RunsViewMode) => void;
  setRunsSubTab: (sub: RunsSubTab) => void;
  openRunsSubTab: (sub: RunsSubTab) => void;
  setMobileView: (view: MobileView) => void;
  setSettingsOpen: (open: boolean) => void;
  setSettingsTab: (tab: SettingsTabKey) => void;
  openSettings: (tab?: SettingsTabKey) => void;
  setContextDialogOpen: (open: boolean) => void;
  setClearDialogOpen: (open: boolean) => void;
  setGoalDialogOpen: (open: boolean) => void;
  bumpGoalVersion: () => void;
  bumpTasksVersion: () => void;
  setBtwState: (patch: Partial<BtwState>) => void;
  closeBtw: () => void;
  openFileWorkbench: (section?: FilesSection) => void;
  openProjectFile: (path: string) => void;
  clearProjectFocusPath: () => void;
  setProjectDir: (projectId: string, dirPath: string) => void;
  setProjectSelected: (projectId: string, path: string | null) => void;
  setFilesInputSource: (source: 'session' | 'uploads') => void;
  setSessionBrowserPath: (key: string, path: string) => void;
  openFilesBrowser: (space?: 'session' | 'uploads') => void;
  setFilesBrowserOpen: (open: boolean) => void;
  selectRun: (id: string | null) => void;
  openFiles: (runId: string) => void;
  openArtifact: (id: string) => void;
  openPreview: (source: PreviewTab['source'], id: string, sha256?: string, label?: string) => boolean;
  activatePreview: (key: string) => void;
  closePreview: (key: string) => void;
  resolvePreview: (key: string, sha256: string, label: string, epoch: number) => boolean;
  updatePreviewView: (key: string, view: Partial<PreviewViewState>, epoch: number) => void;
  setPreviewFullscreen: (open: boolean) => void;
  backToArtifacts: () => void;
  setScope: (scope: 'session' | 'all') => void;
  bumpAgriDataVersion: () => void;
  openAgriPlot: (plotId: string) => void;
  clearAgriFocusPlot: () => void;
  reset: () => void;
}

let epoch = 0;
const emptyPreviews = () => ({ previewTabs: [] as PreviewTab[], activePreviewKey: null,
  selectedArtifactId: null, previewError: null, previewFullscreen: false, previewEpoch: ++epoch });
const emptyBtw = (): BtwState => ({
  open: false, question: '', answer: '', model: '', loading: false, error: null,
});
const initial = { isOpen: true, sidebarOpen: true, activeTab: 'files' as WorkbenchTab,
  filesSection: 'project' as FilesSection, runsViewMode: 'list' as RunsViewMode,
  runsSubTab: 'timeline' as RunsSubTab,
  mobileView: 'chat' as MobileView,
  settingsOpen: false, settingsTab: 'basic' as SettingsTabKey,
  contextDialogOpen: false, clearDialogOpen: false, goalDialogOpen: false,
  goalVersion: 0, tasksVersion: 0, btw: emptyBtw(),
  filesBrowserOpen: false, filesBrowserSpace: 'session' as const,
  selectedRunId: null, scope: 'session' as const,
  agriDataVersion: 0, agriFocusPlotId: null as string | null, projectFocusPath: null as string | null,
  projectDirByProject: {} as Record<string, string>,
  projectSelectedByProject: {} as Record<string, string | null>,
  filesInputSource: 'session' as 'session' | 'uploads',
  sessionBrowserPaths: {} as Record<string, string> };

export const useWorkbenchStore = create<WorkbenchState>((set, get) => ({
  ...initial, ...emptyPreviews(),
  setIsOpen: (isOpen) => set({ isOpen, ...(!isOpen ? { previewFullscreen: false } : {}) }),
  setSidebarOpen: (sidebarOpen) => set({ sidebarOpen }),
  setActiveTab: (activeTab) => set({ activeTab, isOpen: true, mobileView: 'workbench', previewFullscreen: false }),
  toggleTab(tab) { get().setActiveTab(tab); },
  setFilesSection: (filesSection) => set({ filesSection, activePreviewKey: null, selectedArtifactId: null, previewFullscreen: false }),
  setRunsViewMode: (runsViewMode) => set({ runsViewMode }),
  setRunsSubTab: (runsSubTab) => set({ runsSubTab }),
  openRunsSubTab: (runsSubTab) => set({
    activeTab: 'runs', runsSubTab, isOpen: true, mobileView: 'workbench', previewFullscreen: false,
  }),
  setMobileView: (mobileView) => set({ mobileView, previewFullscreen: false }),
  setSettingsOpen: (settingsOpen) => set({ settingsOpen }),
  setSettingsTab: (settingsTab) => set({ settingsTab }),
  openSettings: (tab = 'basic') => set({ settingsOpen: true, settingsTab: tab }),
  setContextDialogOpen: (contextDialogOpen) => set({ contextDialogOpen }),
  setClearDialogOpen: (clearDialogOpen) => set({ clearDialogOpen }),
  setGoalDialogOpen: (goalDialogOpen) => set({ goalDialogOpen }),
  bumpGoalVersion: () => set((state) => ({ goalVersion: state.goalVersion + 1 })),
  bumpTasksVersion: () => set((state) => ({ tasksVersion: state.tasksVersion + 1 })),
  setBtwState: (patch) => set((state) => ({ btw: { ...state.btw, ...patch } })),
  closeBtw: () => set({ btw: emptyBtw() }),
  openFileWorkbench: (filesSection) => set((state) => ({
    isOpen: true,
    activeTab: 'files',
    filesSection: filesSection ?? state.filesSection,
    selectedRunId: null,
    activePreviewKey: null,
    selectedArtifactId: null,
    previewFullscreen: false,
    mobileView: 'workbench',
  })),
  openProjectFile: (projectFocusPath) => set({
    isOpen: true,
    activeTab: 'files',
    filesSection: 'project',
    projectFocusPath,
    selectedRunId: null,
    activePreviewKey: null,
    selectedArtifactId: null,
    previewFullscreen: false,
    mobileView: 'workbench',
  }),
  clearProjectFocusPath: () => set({ projectFocusPath: null }),
  setProjectDir: (projectId, dirPath) => set((state) => ({
    projectDirByProject: { ...state.projectDirByProject, [projectId]: dirPath },
  })),
  setProjectSelected: (projectId, path) => set((state) => ({
    projectSelectedByProject: { ...state.projectSelectedByProject, [projectId]: path },
  })),
  setFilesInputSource: (filesInputSource) => set({ filesInputSource }),
  setSessionBrowserPath: (key, path) => set((state) => ({
    sessionBrowserPaths: { ...state.sessionBrowserPaths, [key]: path },
  })),
  openFilesBrowser: (filesBrowserSpace = 'session') => set({ filesBrowserOpen: true, filesBrowserSpace }),
  setFilesBrowserOpen: (filesBrowserOpen) => set({ filesBrowserOpen }),
  selectRun: (selectedRunId) => set({ selectedRunId }),
  openFiles: (selectedRunId) => set({
    selectedRunId, activeTab: 'files', filesSection: 'output',
    activePreviewKey: null, selectedArtifactId: null,
    isOpen: true, mobileView: 'workbench', previewFullscreen: false,
  }),
  openArtifact: (id) => { get().openPreview('artifact', id); },
  openPreview(source, id, sha256, label) {
    const state = get(), key = previewKey(source, id), existing = state.previewTabs.find((item) => item.key === key);
    if (existing?.sha256 && sha256 && existing.sha256 !== sha256) {
      set({ previewError: '文件版本不一致，请重新打开。' }); return false;
    }
    if (!existing && state.previewTabs.length >= MAX_PREVIEW_TABS) {
      set({ previewError: '最多打开 10 个预览标签，请先关闭一个。', activeTab: 'files', isOpen: true, mobileView: 'workbench' }); return false;
    }
    const target = existing ? { ...existing, sha256: existing.sha256 ?? sha256 ?? null, label: label ?? existing.label }
      : { key, source, id, sha256: sha256 ?? null, label: label ?? id.slice(0, 8), view: {} };
    set({ previewTabs: existing ? state.previewTabs.map((item) => item.key === key ? target : item) : [...state.previewTabs, target],
      activePreviewKey: key, selectedArtifactId: source === 'artifact' ? id : null, previewError: null,
      activeTab: 'files', filesSection: 'output', isOpen: true, mobileView: 'workbench' });
    return true;
  },
  activatePreview(key) {
    const target = get().previewTabs.find((item) => item.key === key);
    if (target) set({ activePreviewKey: key, selectedArtifactId: target.source === 'artifact' ? target.id : null, previewError: null });
  },
  closePreview(key) {
    const state = get(), index = state.previewTabs.findIndex((item) => item.key === key);
    if (index < 0) return;
    const tabs = state.previewTabs.filter((item) => item.key !== key);
    const active = state.activePreviewKey === key ? tabs[Math.min(index, tabs.length - 1)] : tabs.find((item) => item.key === state.activePreviewKey);
    set({ previewTabs: tabs, activePreviewKey: active?.key ?? null,
      selectedArtifactId: active?.source === 'artifact' ? active.id : null, previewError: null,
      ...(!active ? { previewFullscreen: false } : {}) });
  },
  resolvePreview(key, sha256, label, expectedEpoch) {
    const state = get(), tab = state.previewTabs.find((item) => item.key === key);
    if (!tab || state.previewEpoch !== expectedEpoch) return false;
    if (tab.sha256 && tab.sha256 !== sha256) {
      set({ previewError: '文件版本已变化，无法预览。' }); return false;
    }
    if (tab.sha256 !== sha256 || tab.label !== label) set({ previewTabs: state.previewTabs.map((item) => item.key === key ? { ...item, sha256, label } : item) });
    return true;
  },
  updatePreviewView(key, view, expectedEpoch) {
    if (get().previewEpoch !== expectedEpoch) return;
    set({ previewTabs: get().previewTabs.map((item) => item.key === key ? { ...item, view: { ...item.view, ...view } } : item) });
  },
  setPreviewFullscreen: (previewFullscreen) => set({ previewFullscreen }),
  backToArtifacts: () => set({ activePreviewKey: null, selectedArtifactId: null, previewFullscreen: false }),
  setScope: (scope) => { if (scope !== get().scope) set({ scope, selectedRunId: null, ...emptyPreviews() }); },
  bumpAgriDataVersion: () => set((state) => ({ agriDataVersion: state.agriDataVersion + 1 })),
  openAgriPlot: (plotId) => set({
    activeTab: 'agri', agriFocusPlotId: plotId,
    isOpen: true, mobileView: 'workbench', previewFullscreen: false,
  }),
  clearAgriFocusPlot: () => set({ agriFocusPlotId: null }),
  reset: () => set({ ...initial, ...emptyPreviews() }),
}));

const unsubscribe = useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) useWorkbenchStore.getState().reset();
  else if (state.activeSessionId !== previous.activeSessionId) {
    useWorkbenchStore.setState({
      selectedRunId: null, projectFocusPath: null, runsSubTab: 'timeline', btw: emptyBtw(), ...emptyPreviews(),
    });
  }
});
if (import.meta.hot) import.meta.hot.dispose(unsubscribe);
