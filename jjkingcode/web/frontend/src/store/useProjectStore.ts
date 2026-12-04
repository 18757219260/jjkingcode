import { create } from 'zustand';
import { apiRequest } from '@/lib/api';
import type { DirectoryBrowseResult, Project } from '@/types/project';

const STORAGE_KEY = 'jjkingcode.activeProjectId';

function readStoredProjectId(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStoredProjectId(id: string | null): void {
  try {
    if (id) localStorage.setItem(STORAGE_KEY, id);
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* Optional UI preference only */
  }
}

interface ProjectState {
  projects: Project[];
  activeProjectId: string | null;
  loading: boolean;
  error: string | null;
  fetchProjects: (preferredId?: string | null) => Promise<void>;
  selectProject: (id: string) => void;
  addProject: (path: string, name?: string, createIfMissing?: boolean) => Promise<Project>;
  renameProject: (id: string, name: string) => Promise<void>;
  removeProject: (id: string) => Promise<void>;
  browseDirectory: (path?: string, includeHidden?: boolean) => Promise<DirectoryBrowseResult>;
  reset: () => void;
}

export const useProjectStore = create<ProjectState>((set, get) => ({
  projects: [],
  activeProjectId: readStoredProjectId(),
  loading: false,
  error: null,

  reset() {
    set({ projects: [], activeProjectId: null, loading: false, error: null });
  },

  async fetchProjects(preferredId) {
    set({ loading: true, error: null });
    try {
      const response = await apiRequest<{ projects: Project[]; default_project_id: string | null }>('/api/projects');
      const list = response.projects;
      const current = readStoredProjectId() ?? get().activeProjectId ?? preferredId;
      const matched = current && list.some((p) => p.id === current) ? current : (response.default_project_id ?? list[0]?.id ?? null);
      writeStoredProjectId(matched);
      set({ projects: list, activeProjectId: matched, loading: false });
    } catch (error) {
      set({
        loading: false,
        error: error instanceof Error ? error.message : '无法加载项目列表。',
      });
    }
  },

  selectProject(id) {
    if (get().activeProjectId === id) return;
    writeStoredProjectId(id);
    set({ activeProjectId: id });
  },

  async addProject(path, name, createIfMissing = false) {
    const response = await apiRequest<{ project: Project }>('/api/projects', {
      method: 'POST',
      body: JSON.stringify({
        path: path.trim(),
        ...(name?.trim() ? { name: name.trim() } : {}),
        create_if_missing: createIfMissing,
      }),
    });
    const project = response.project;
    writeStoredProjectId(project.id);
    set((state) => ({
      projects: [project, ...state.projects.filter((p) => p.id !== project.id)],
      activeProjectId: project.id,
      error: null,
    }));
    return project;
  },

  async renameProject(id, name) {
    await apiRequest(`/api/projects/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify({ name: name.trim() }),
    });
    set((state) => ({
      projects: state.projects.map((p) => (p.id === id ? { ...p, name: name.trim() } : p)),
    }));
  },

  async removeProject(id) {
    await apiRequest(`/api/projects/${encodeURIComponent(id)}`, { method: 'DELETE' });
    const wasActive = get().activeProjectId === id;
    await get().fetchProjects(wasActive ? null : get().activeProjectId);
  },

  async browseDirectory(path, includeHidden = false) {
    const query = new URLSearchParams();
    if (path) query.set('path', path);
    if (includeHidden) query.set('include_hidden', 'true');
    const qs = query.toString();
    return apiRequest<DirectoryBrowseResult>(`/api/projects/browse${qs ? `?${qs}` : ''}`);
  },
}));
