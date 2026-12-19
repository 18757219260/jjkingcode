import { useEffect, useState } from 'react';
import {
  Plus, FolderPlus, FolderOpen, FolderCode, FolderInput, Download, MoreHorizontal, Search, Settings, Sparkles, Clock, Files,
  Sprout, MapPin, PanelLeft, ChevronDown, ChevronRight, ChevronsUpDown, Check, Folder, ListChecks, X,
  Moon, Sun, RefreshCw, ArrowLeft, Pencil, Trash2, Loader2
} from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { useSessionStore } from '@/store/useSessionStore';
import { useProjectStore } from '@/store/useProjectStore';
import { useChatStore } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { providerNeedsApiKey, resolveProviderHealth } from '@/lib/providerHealth';
import { isBusy } from '@/store/chatReducer';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { DirectoryBrowseResult } from '@/types/project';
import type { Capabilities, WorkbenchTab } from '@/types/workbench';
import { apiRequest } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Checkbox } from '@/components/ui/checkbox';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription } from '@/components/ui/dialog';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogCancel, AlertDialogAction } from '@/components/ui/alert-dialog';
import { ErrorNotice, downloadBlob } from '@/components/Feedback';

type Edit = { kind: 'new-folder' } | { kind: 'folder'; id: number } | { kind: 'session'; id: string } | { kind: 'project'; id: string };
type Removal = { kind: 'sessions'; ids: string[] } | { kind: 'folder'; id: number } | { kind: 'project'; id: string };

function formatRelativeTime(timestamp?: number | null): string {
  if (!timestamp) return '';
  const ms = timestamp < 1e11 ? timestamp * 1000 : timestamp;
  const diffSec = Math.floor((Date.now() - ms) / 1000);
  if (diffSec < 60) return '刚刚';
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m`;
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return `${diffHour}h`;
  const diffDay = Math.floor(diffHour / 24);
  if (diffDay < 30) return `${diffDay}d`;
  return `${Math.floor(diffDay / 30)}mo`;
}

function RunningDotsSpinner() {
  return (
    <svg
      viewBox="0 0 16 16"
      role="status"
      aria-label="运行中"
      className="size-3.5 shrink-0 animate-spin [animation-duration:1.3s] text-foreground/75"
    >
      <circle cx="5" cy="5" r="2" fill="currentColor" fillOpacity="1" />
      <circle cx="11" cy="5" r="2" fill="currentColor" fillOpacity="0.25" />
      <circle cx="11" cy="11" r="2" fill="currentColor" fillOpacity="0.55" />
      <circle cx="5" cy="11" r="2" fill="currentColor" fillOpacity="0.8" />
    </svg>
  );
}

export function Sidebar({ onCloseMobile }: { onCloseMobile?: () => void }) {
  const meta = useSessionStore();
  const projectStore = useProjectStore();
  const activeProject = projectStore.projects.find((p) => p.id === projectStore.activeProjectId) ?? null;
  const active = useChatStore((state) => state.activeSessionId);
  const workbench = useWorkbenchStore();
  const caps = useOwnedQuery<Capabilities>('/api/platform/capabilities' + (active ? `?session_id=${encodeURIComponent(active)}` : ''));
  const { pendingPermission } = useChatStore(
    useShallow((state) => {
      const view = active ? state.sessions[active] : undefined;
      return {
        pendingPermission: view?.pendingPermission ?? null,
      };
    })
  );
  const config = useConfigStore((state) => (active ? state.bySession[active] : undefined));
  const providerChecks = useConfigStore((state) => state.providerChecks);
  const checkingProviders = useConfigStore((state) => state.checkingProviders);
  const checkProvider = useConfigStore((state) => state.checkProvider);
  const savedModel = (config?.model ?? '').trim();
  const savedProvider = savedModel.includes('/') ? savedModel.split('/', 1)[0] : '';
  const providerConfigured = Boolean(savedProvider && config?.api_keys_configured?.[savedProvider] === true);
  const customReady = savedProvider !== 'custom' || Boolean(config?.custom_base_url?.trim());
  const providerCanCheck = Boolean(
    active && config && savedProvider && (providerConfigured || !providerNeedsApiKey(savedProvider)) && customReady,
  );
  const providerHealth = resolveProviderHealth({
    provider: savedProvider,
    model: savedModel,
    configured: providerConfigured,
    customBaseUrl: config?.custom_base_url,
    checking: Boolean(savedProvider && checkingProviders[savedProvider]),
    result: savedProvider ? providerChecks[savedProvider] : null,
  });
  useEffect(() => {
    if (!active || !config || !providerCanCheck || !savedProvider) return;
    if (providerChecks[savedProvider] || checkingProviders[savedProvider]) return;
    void checkProvider(active, savedProvider);
  }, [active, config, providerCanCheck, savedProvider, providerChecks, checkingProviders, checkProvider]);
  const synchronise = useChatStore((state) => state.synchronise);
  const runningState = useChatStore(
    useShallow((state) => {
      const busyIds: string[] = [];
      const readyIdleIds: string[] = [];
      for (const [sid, view] of Object.entries(state.sessions)) {
        if (isBusy(view)) busyIds.push(sid);
        else if (view.ready) readyIdleIds.push(sid);
      }
      const activeView = active ? state.sessions[active] : undefined;
      const hasLiveProjectOthers = Boolean(activeView?.ready && activeView.state?.project_other_active_sessions !== undefined);
      const otherIds = (activeView?.state?.project_other_active_sessions ?? []).map((item) => item.session_id);
      return {
        busyKey: busyIds.sort().join('\0'),
        readyIdleKey: readyIdleIds.sort().join('\0'),
        hasLiveProjectOthers,
        otherKey: otherIds.sort().join('\0'),
      };
    })
  );
  const busySet = new Set(runningState.busyKey ? runningState.busyKey.split('\0') : []);
  const readyIdleSet = new Set(runningState.readyIdleKey ? runningState.readyIdleKey.split('\0') : []);
  const otherSet = new Set(runningState.otherKey ? runningState.otherKey.split('\0') : []);
  const isSessionRunning = (item: (typeof meta.sessions)[number]) => {
    if (busySet.has(item.id)) return true;
    if (readyIdleSet.has(item.id)) return false;
    if (otherSet.has(item.id)) return true;
    if (runningState.hasLiveProjectOthers) return false;
    return Boolean(item.busy);
  };
  const [dark, setDark] = useState(() => document.documentElement.classList.contains('dark'));
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [name, setName] = useState('');
  const [removal, setRemoval] = useState<Removal | null>(null);
  const [move, setMove] = useState<string | null>(null);
  const [folder, setFolder] = useState('none');
  const [selectionMode, setSelectionMode] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [expandedFolders, setExpandedFolders] = useState<Record<number, boolean>>({});
  const [openMenuSessionId, setOpenMenuSessionId] = useState<string | null>(null);
  const [openMenuFolderId, setOpenMenuFolderId] = useState<number | null>(null);
  const [projectMenuOpen, setProjectMenuOpen] = useState(false);
  const [projectPickerOpen, setProjectPickerOpen] = useState(false);
  const [projectPathInput, setProjectPathInput] = useState('');
  const [projectNameInput, setProjectNameInput] = useState('');
  const [createIfMissing, setCreateIfMissing] = useState(false);
  const [browseResult, setBrowseResult] = useState<DirectoryBrowseResult | null>(null);
  const [browseError, setBrowseError] = useState<string | null>(null);
  const [browseLoading, setBrowseLoading] = useState(false);

  const loadBrowse = async (targetPath?: string) => {
    setBrowseLoading(true);
    setBrowseError(null);
    try {
      const res = await projectStore.browseDirectory(targetPath);
      setBrowseResult(res);
      setProjectPathInput(res.path);
    } catch (cause) {
      setBrowseError(cause instanceof Error ? cause.message : '无法打开目录。');
    } finally {
      setBrowseLoading(false);
    }
  };

  useEffect(() => {
    if (projectPickerOpen) {
      setProjectNameInput('');
      setCreateIfMissing(false);
      void loadBrowse(activeProject?.root_path);
    }
  }, [projectPickerOpen]);

  const isExpanded = (id: number) => expandedFolders[id] ?? true;
  const toggleFolder = (id: number) => setExpandedFolders((prev) => ({ ...prev, [id]: !isExpanded(id) }));

  const act = async (operation: () => Promise<unknown>) => {
    const identity = useChatStore.getState().identityVersion;
    setError(null); setPending(true);
    try { await operation(); }
    catch (cause) { if (identity === useChatStore.getState().identityVersion) setError(cause instanceof Error ? cause.message : '操作失败。'); }
    finally { if (identity === useChatStore.getState().identityVersion) setPending(false); }
  };
  const choose = (id: string) => { meta.setActiveSessionId(id); onCloseMobile?.(); workbench.setMobileView('chat'); };
  const exportSelected = async () => {
    const identity = useChatStore.getState().identityVersion;
    const markdown = await apiRequest<string>('/api/sessions/batch_export', { method: 'POST', body: JSON.stringify({ ids: selected }) });
    if (identity === useChatStore.getState().identityVersion) downloadBlob(new Blob([markdown], { type: 'text/markdown;charset=utf-8' }), `chats-${selected.length}.md`);
  };
  const drop = (event: React.DragEvent, target: number | null) => {
    event.preventDefault();
    event.stopPropagation();
    const id = event.dataTransfer.getData('text/x-jjkingcode-session');
    if (id && meta.sessions.some((item) => item.id === id)) void act(() => meta.moveSession(id, target));
  };
  const navigation = [
    ['files', Files, '文件'],
    ['runs', Clock, '时间线'],
    ['map', MapPin, '地图'],
    ['agri', Sprout, '农事'],
    ['skills', Sparkles, '技能'],
  ] as const;
  const query = meta.searchQuery.trim().toLowerCase();
  const visible = query ? meta.sessions.filter((item) => item.title.toLowerCase().includes(query)) : meta.sessions;
  const allSelected = visible.length > 0 && visible.every((item) => selected.includes(item.id));
  const toggleSelectAll = () => {
    if (allSelected) {
      setSelected([]);
    } else {
      setSelected(visible.map((item) => item.id));
    }
  };

  const renderSessionRow = (item: (typeof meta.sessions)[number], inFolder = false) => {
    const isSelected = selected.includes(item.id);
    const isMenuOpen = openMenuSessionId === item.id;
    const isRunning = isSessionRunning(item);
    return (
      <div
        key={item.id}
        data-session-id={item.id}
        data-session-running={isRunning ? 'true' : undefined}
        aria-current={active === item.id ? 'page' : undefined}
        className={`group relative flex items-center justify-between rounded-lg px-2.5 py-2 text-sm leading-snug transition-colors duration-150 cursor-pointer select-none ${
          selectionMode && isSelected
            ? 'bg-primary/12 text-foreground font-medium'
            : (active === item.id || isMenuOpen)
            ? 'bg-card font-medium text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.05)] ring-1 ring-border/70 dark:shadow-none'
            : 'text-foreground/80 hover:bg-card/60 hover:text-foreground'
        }`}
        onClick={() => {
          if (selectionMode) {
            setSelected((prev) =>
              prev.includes(item.id) ? prev.filter((id) => id !== item.id) : [...prev, item.id]
            );
          } else {
            choose(item.id);
          }
        }}
        draggable={!selectionMode}
        onDragStart={(event) => event.dataTransfer.setData('text/x-jjkingcode-session', item.id)}
      >
        <div className="flex min-w-0 flex-1 items-center gap-2">
          {selectionMode && (
            <Checkbox
              aria-label={`选择${item.title}`}
              checked={isSelected}
              className="pointer-events-none shrink-0"
            />
          )}
          <span className="truncate" title={item.title}>
            {item.title === 'New chat' ? `未命名对话（${item.id.slice(0, 6)}）` : item.title}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1" title={isRunning ? '正在运行' : undefined}>
          <span className={`flex items-center text-xs tabular-nums text-muted-foreground/80 ${!selectionMode && isMenuOpen ? 'hidden' : !selectionMode ? 'group-hover:hidden' : ''}`}>
            {isRunning ? <RunningDotsSpinner /> : formatRelativeTime(item.last_active || item.created_at)}
          </span>
          {!selectionMode && (
            <div className={`items-center ${isMenuOpen ? 'flex' : 'hidden group-hover:flex'}`} onClick={(e) => e.stopPropagation()}>
              <DropdownMenu open={isMenuOpen} onOpenChange={(open) => setOpenMenuSessionId(open ? item.id : null)}>
                <DropdownMenuTrigger asChild>
                  <Button
                    size="icon-xs"
                    variant={isMenuOpen ? 'secondary' : 'ghost'}
                    className="h-5 w-5"
                    aria-label={`${item.title} 操作`}
                  >
                    <MoreHorizontal className="size-3" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" side="bottom" sideOffset={4} className="w-40">
                  <DropdownMenuItem onSelect={() => { setName(item.title); setEdit({ kind: 'session', id: item.id }); }}>
                    <Pencil />
                    重命名
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => { setMove(item.id); setFolder(item.folder_id === null ? 'none' : String(item.folder_id)); }}>
                    <FolderInput />
                    移到分组
                  </DropdownMenuItem>
                  <DropdownMenuItem asChild>
                    <a href={`/api/sessions/${encodeURIComponent(item.id)}/export`} download>
                      <Download />
                      导出 Markdown
                    </a>
                  </DropdownMenuItem>
                  <DropdownMenuItem asChild>
                    <a href={`/api/sessions/${encodeURIComponent(item.id)}/export?format=zip`} download>
                      <Download />
                      导出 ZIP 归档
                    </a>
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem variant="destructive" onSelect={() => setRemoval({ kind: 'sessions', ids: [item.id] })}>
                    <Trash2 />
                    删除
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
        </div>
      </div>
    );
  };

  return <aside id="sidebar" className="sidebar-panel flex h-full min-w-0 flex-col" aria-label="侧栏导航">
    <div className="flex h-14 shrink-0 items-center justify-between border-b border-border/80 px-3.5">
      <div className="flex items-center gap-2.5 min-w-0">
        <span className="moon size-9 shrink-0"><img src="/static/favicon.png" alt="jjkingcode" className="size-8 object-contain" /></span>
        <div className="min-w-0">
          <div className="font-serif text-[18px] leading-[1.25] font-bold tracking-[-0.02em] text-foreground truncate">jjkingcode</div>
          <div className="text-xs leading-tight font-medium text-muted-foreground truncate">智农 AGENT</div>
        </div>
      </div>
      <Button
        size="icon"
        variant="ghost"
        className="h-8 w-8 shrink-0 text-muted-foreground hover:text-foreground"
        aria-label="收起侧栏"
        title="收起侧栏"
        onClick={() => workbench.setSidebarOpen(false)}
      >
        <PanelLeft className="size-4" />
      </Button>
    </div>
    <div className="shrink-0 border-b border-border/70 px-3 py-2.5">
      <DropdownMenu open={projectMenuOpen} onOpenChange={setProjectMenuOpen}>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="sm"
            aria-label="切换当前项目"
            className="h-auto w-full justify-between rounded-lg border border-border/75 bg-card/85 px-2.5 py-2 text-left transition-[background-color,border-color] duration-150 hover:border-border hover:bg-card"
          >
            <div className="flex min-w-0 items-center gap-2.5">
              <FolderCode className="size-4 shrink-0 text-seal" />
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold leading-tight text-foreground">
                  {activeProject?.name ?? '选择项目目录'}
                </div>
                <div className="mt-0.5 truncate font-mono text-xs text-muted-foreground" title={activeProject?.root_path ?? ''}>
                  {activeProject?.root_path ?? '点击选择本地工作目录'}
                </div>
              </div>
            </div>
            <ChevronsUpDown className="size-3.5 shrink-0 text-muted-foreground/75" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-72">
          <div className="px-2 py-1 text-[11px] font-medium text-muted-foreground">项目目录</div>
          {projectStore.projects.map((proj) => {
            const isActiveProj = proj.id === projectStore.activeProjectId;
            return (
              <div
                key={proj.id}
                className="group/proj flex items-center gap-1 rounded-md px-1 transition-colors hover:bg-secondary/80"
              >
                <DropdownMenuItem
                  onSelect={() => projectStore.selectProject(proj.id)}
                  className="min-w-0 flex-1 bg-transparent! focus:bg-transparent! px-1.5 py-1.5"
                >
                  <Check className={`size-3.5 shrink-0 ${isActiveProj ? 'text-seal opacity-100' : 'opacity-0'}`} />
                  <div className="min-w-0 flex-1">
                    <div className={`truncate text-[13px] ${isActiveProj ? 'font-semibold text-foreground' : 'text-foreground/90'}`}>
                      {proj.name}
                    </div>
                    <div className="truncate text-[11px] font-mono text-muted-foreground/85">{proj.root_path}</div>
                  </div>
                  {proj.active_run_count > 0 && (
                    <Badge variant="secondary" className="shrink-0 text-[10px]">{proj.active_run_count} 运行中</Badge>
                  )}
                </DropdownMenuItem>
                <div className="flex shrink-0 items-center gap-0.5 pr-0.5 opacity-70 transition-opacity group-hover/proj:opacity-100 focus-within:opacity-100">
                  <button
                    type="button"
                    aria-label={`重命名项目 ${proj.name}`}
                    title="重命名项目"
                    className="inline-flex size-6 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-background/80 hover:text-foreground"
                    onClick={(e) => {
                      e.stopPropagation();
                      setProjectMenuOpen(false);
                      setName(proj.name);
                      setEdit({ kind: 'project', id: proj.id });
                    }}
                  >
                    <Pencil className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label={`移除项目 ${proj.name}`}
                    title="移除项目"
                    className="inline-flex size-6 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
                    onClick={(e) => {
                      e.stopPropagation();
                      setProjectMenuOpen(false);
                      setRemoval({ kind: 'project', id: proj.id });
                    }}
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => setProjectPickerOpen(true)}>
            <FolderOpen className="size-3.5 text-seal" />
            打开目录…
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
    <nav className="grid shrink-0 grid-cols-2 gap-1 border-b border-border/70 p-2.5" aria-label="研究工作区">
      {navigation.map(([tab, Icon, label]) => {
        const isCurrent = workbench.isOpen && workbench.activeTab === tab;
        const spanFull = tab === 'skills';
        return (
          <Button
            key={tab}
            variant="ghost"
            className={`h-8.5 justify-start gap-2 rounded-lg px-2.5 text-sm ${spanFull ? 'col-span-2' : ''} ${
              isCurrent
                ? 'bg-card font-semibold text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.06)] ring-1 ring-border/75 hover:bg-card dark:shadow-none'
                : 'text-foreground/75 hover:bg-card/65 hover:text-foreground'
            }`}
            data-platform-open={tab}
            data-agri-open={tab === 'agri' ? 'records' : undefined}
            onClick={() => {
              onCloseMobile?.();
              workbench.setActiveTab(tab);
            }}
          >
            <Icon className={`size-4 shrink-0 ${isCurrent ? 'text-seal' : 'text-muted-foreground'}`} />
            <span className="truncate">{label}</span>
          </Button>
        );
      })}
    </nav>
    <div className="shrink-0 space-y-2 px-3 pt-3 pb-1.5">
      <Button
        className="new-btn ink-primary-btn h-9 w-full rounded-lg text-sm font-medium tracking-wide"
        disabled={pending}
        onClick={() => { void act(async () => { if (await meta.createSession() === null) return; onCloseMobile?.(); workbench.setMobileView('chat'); }); }}
      >
        <Plus className="size-4" />新对话
      </Button>
      <form
        role="search"
        onSubmit={(event) => event.preventDefault()}
        className="relative flex items-center"
        autoComplete="off"
      >
        <Search className="pointer-events-none absolute left-2.5 size-3.5 text-muted-foreground" />
        <Input
          id="sess-search-input"
          type="search"
          name="session_filter_query"
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="off"
          spellCheck={false}
          data-form-type="other"
          data-lpignore="true"
          data-1p-ignore="true"
          aria-label="搜索对话"
          placeholder="搜索对话"
          className="h-8.5 rounded-lg border-border/80 bg-card/85 pl-8 pr-8 text-xs shadow-none focus-visible:border-foreground/35 focus-visible:bg-card"
          value={meta.searchQuery}
          onChange={(event) => meta.setSearchQuery(event.target.value)}
        />
        {meta.searchQuery && (
          <button
            type="button"
            aria-label="清空搜索"
            title="清空搜索"
            onClick={() => meta.setSearchQuery('')}
            className="absolute right-2.5 p-0.5 text-muted-foreground hover:text-foreground cursor-pointer rounded transition-colors"
          >
            <X className="size-3.5" />
          </button>
        )}
      </form>
    </div>
    <div className="flex shrink-0 items-center justify-between gap-1 px-3.5 pt-2.5 pb-1">
      <div className="flex items-baseline gap-1.5 text-foreground">
        <span className="font-serif text-sm font-semibold tracking-tight text-foreground">全部对话</span>
        <span className="text-xs tabular-nums text-muted-foreground">({meta.sessions.length})</span>
      </div>
      <div className="flex shrink-0 items-center gap-0.5">
        {!selectionMode ? (
          <>
            <Button
              size="icon-sm"
              variant="ghost"
              className="h-7 w-7 text-muted-foreground hover:text-foreground"
              aria-label="新建分组"
              title="新建对话分组"
              onClick={() => { setName(''); setEdit({ kind: 'new-folder' }); }}
            >
              <FolderPlus className="size-4" />
            </Button>
            <Button
              size="icon-sm"
              variant="ghost"
              className="h-7 w-7 text-muted-foreground hover:text-foreground"
              aria-label="批量管理"
              title="批量管理对话"
              onClick={() => { setSelectionMode(true); setSelected([]); }}
            >
              <ListChecks className="size-4" />
            </Button>
          </>
        ) : (
          <Button
            size="xs"
            variant="secondary"
            className="h-6 px-2 text-xs"
            onClick={() => { setSelectionMode(false); setSelected([]); }}
          >
            完成
          </Button>
        )}
      </div>
    </div>
    {selectionMode && (
      <div className="mx-2.5 mb-1 flex shrink-0 flex-wrap items-center justify-between gap-1.5 rounded-lg border border-border/60 bg-secondary/60 px-2.5 py-1.5 text-xs">
        <div className="flex items-center gap-1.5">
          <Button size="xs" variant="outline" disabled={!visible.length} onClick={toggleSelectAll}>
            {allSelected ? '全不选' : '全选'}
          </Button>
          <span className="text-muted-foreground">已选 {selected.length}</span>
        </div>
        <div className="flex items-center gap-1">
          <Button size="xs" variant="outline" disabled={!selected.length || pending} onClick={() => { void act(exportSelected); }}>
            导出
          </Button>
          <Button size="xs" variant="destructive" disabled={!selected.length || pending} onClick={() => setRemoval({ kind: 'sessions', ids: selected })}>
            删除
          </Button>
        </div>
      </div>
    )}
    {(meta.error || error) && <div className="p-2"><ErrorNotice message={error ?? meta.error} /></div>}
    <div
      id="session-list"
      className="min-h-0 flex-1 space-y-1 overflow-auto p-2"
      onDragOver={(event) => {
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
      }}
      onDrop={(event) => drop(event, null)}
    >
      {!visible.length && (
        <div className="p-4 text-center text-xs text-muted-foreground space-y-2">
          <p>
            {meta.loading
              ? '加载中…'
              : query
              ? `未找到“${meta.searchQuery}”相关对话`
              : '暂无对话'}
          </p>
          {query && (
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              onClick={() => meta.setSearchQuery('')}
            >
              清除搜索
            </Button>
          )}
        </div>
      )}
      {query ? (
        visible.map((session) => renderSessionRow(session))
      ) : (
        <>
          {meta.folders.map((f) => {
            const folderSessions = meta.sessions.filter((s) => s.folder_id === f.id);
            const expanded = isExpanded(f.id);
            const isFolderMenuOpen = openMenuFolderId === f.id;
            return (
                    <div key={f.id} className="space-y-0.5">
                      <div
                        className="group flex items-center justify-between rounded-md px-2.5 py-2 text-[14px] text-muted-foreground hover:bg-muted/70 transition-colors select-none cursor-pointer"
                        onClick={() => toggleFolder(f.id)}
                        onDragOver={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          e.dataTransfer.dropEffect = 'move';
                        }}
                        onDrop={(e) => {
                          e.stopPropagation();
                          drop(e, f.id);
                        }}
                      >
                        <div className="flex min-w-0 items-center gap-2">
                          {expanded ? (
                            <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
                          ) : (
                            <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
                          )}
                          <Folder className="size-4 shrink-0 text-muted-foreground fill-muted-foreground/20" />
                          <span className="truncate max-w-[140px] font-medium text-foreground">{f.name}</span>
                          <span className="text-xs text-muted-foreground">({folderSessions.length})</span>
                        </div>
                        <div
                          className={`flex items-center gap-0.5 transition-opacity ${
                            isFolderMenuOpen ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
                          }`}
                          onClick={(e) => e.stopPropagation()}
                        >
                          <Button
                            size="icon-xs"
                            variant="ghost"
                            title={`在“${f.name}”新建对话`}
                            aria-label={`在${f.name}新建对话`}
                            className="h-5 w-5"
                            onClick={async () => {
                              await act(async () => {
                                if (await meta.createSession(undefined, f.id) === null) return;
                                onCloseMobile?.();
                                workbench.setMobileView('chat');
                              });
                            }}
                          >
                            <Plus className="size-3" />
                          </Button>
                          <DropdownMenu open={isFolderMenuOpen} onOpenChange={(open) => setOpenMenuFolderId(open ? f.id : null)}>
                            <DropdownMenuTrigger asChild>
                              <Button
                                size="icon-xs"
                                variant={isFolderMenuOpen ? 'secondary' : 'ghost'}
                                className="h-5 w-5"
                                aria-label={`${f.name} 操作`}
                              >
                                <MoreHorizontal className="size-3" />
                              </Button>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end" side="bottom" sideOffset={4} className="w-40">
                              <DropdownMenuItem onSelect={() => { setName(f.name); setEdit({ kind: 'folder', id: f.id }); }}>
                                <Pencil />
                                重命名
                              </DropdownMenuItem>
                              <DropdownMenuSeparator />
                              <DropdownMenuItem variant="destructive" onSelect={() => setRemoval({ kind: 'folder', id: f.id })}>
                                <Trash2 />
                                删除分组
                              </DropdownMenuItem>
                            </DropdownMenuContent>
                          </DropdownMenu>
                        </div>
                      </div>
                {expanded && (
                  <div className="ml-3 pl-2 border-l border-border/40 space-y-0.5 my-0.5">
                    {folderSessions.length === 0 ? (
                      <div className="px-2 py-1 text-xs text-muted-foreground/60 italic">空分组（可拖入对话）</div>
                    ) : (
                      folderSessions.map((session) => renderSessionRow(session, true))
                    )}
                  </div>
                )}
              </div>
            );
          })}
          {meta.sessions.filter((s) => s.folder_id === null).map((session) => renderSessionRow(session, false))}
        </>
      )}
    </div>
    <footer className="flex shrink-0 items-center justify-between gap-1.5 border-t border-border/70 px-3.5 py-2 text-xs text-muted-foreground">
      <div className="flex items-center gap-2 min-w-0">
        <button
          type="button"
          aria-label="当前模型供应商状态"
          title={active ? (config ? providerHealth.tooltip : '正在读取当前模型配置…') : '未选择对话，点击打开设置'}
          onClick={() => {
            if (!active || !config || providerHealth.openSettingsOnClick || !savedProvider) {
              workbench.openSettings('basic');
              return;
            }
            void checkProvider(active, savedProvider, { force: true });
          }}
          className="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-md px-1.5 py-0.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground cursor-pointer"
        >
          {active && config && checkingProviders[savedProvider] ? (
            <Loader2 className="size-3 shrink-0 animate-spin text-ochre" />
          ) : (
            <span
              className={`size-2 shrink-0 rounded-full ${
                active ? (config ? providerHealth.dotClass : 'bg-muted-foreground/45') : 'bg-muted-foreground/45'
              }`}
            />
          )}
          <span className="truncate">
            {active ? (config ? providerHealth.sidebarLabel : '读取配置…') : '就绪'}
          </span>
        </button>
        {pendingPermission && (
          <Button size="xs" variant="destructive" className="h-6 px-2 text-xs" onClick={() => { onCloseMobile?.(); workbench.setMobileView('chat'); }}>
            待确认
          </Button>
        )}
      </div>
      <div className="flex items-center gap-0.5 shrink-0">
        {active && (
          <Button
            variant="ghost"
            size="icon-sm"
            className="h-7 w-7"
            aria-label="刷新状态"
            title="刷新会话与供应商连通状态"
            onClick={() => {
              void synchronise();
              if (savedProvider && providerCanCheck) {
                void checkProvider(active, savedProvider, { force: true });
              }
            }}
          >
            <RefreshCw className="size-3.5" />
          </Button>
        )}
        <Button variant="ghost" size="icon-sm" className="h-7 w-7" aria-label={dark ? '切换浅色主题' : '切换深色主题'} title={dark ? '切换浅色主题' : '切换深色主题'} onClick={() => {
          const next = !dark; setDark(next); document.documentElement.classList.toggle('dark', next);
          try { localStorage.setItem('cc.theme', next ? 'dark' : 'light'); } catch { }
        }}>
          {dark ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />}
        </Button>
        <Button variant="ghost" size="icon-sm" className="h-7 w-7" aria-label="设置" title="设置" onClick={() => workbench.openSettings('basic')}>
          <Settings className="size-3.5" />
        </Button>
      </div>
    </footer>
    <Dialog open={projectPickerOpen} onOpenChange={setProjectPickerOpen}>
      <DialogContent className="max-w-lg overflow-hidden">
        <DialogHeader>
          <DialogTitle>打开项目目录</DialogTitle>
          <DialogDescription>选择或输入本地文件夹，对话可直接读写其中的文件。</DialogDescription>
        </DialogHeader>
        <form className="min-w-0 space-y-3" onSubmit={(event) => {
          event.preventDefault();
          if (!projectPathInput.trim()) return;
          void act(async () => {
            await projectStore.addProject(projectPathInput, projectNameInput, createIfMissing);
            setProjectPickerOpen(false);
          });
        }}>
          <div className="space-y-1.5">
            <label className="text-xs font-medium">目录路径</label>
            <Input
              aria-label="项目目录路径"
              value={projectPathInput}
              onChange={(e) => setProjectPathInput(e.target.value)}
              placeholder="/path/to/project"
              className="w-full font-mono text-xs"
            />
          </div>
          {browseError && <ErrorNotice message={browseError} />}
          {browseResult && (
            <div className="min-w-0 space-y-1.5 rounded-lg border border-border/80 bg-card/60 p-2.5">
              <div className="flex min-w-0 items-center justify-between gap-2 text-xs">
                <span className="min-w-0 flex-1 truncate font-mono text-muted-foreground" title={browseResult.path}>
                  {browseResult.path}
                </span>
                {browseLoading && <span className="shrink-0 text-[11px] text-muted-foreground">读取中…</span>}
                {browseResult.parent && (
                  <Button type="button" size="xs" variant="ghost" className="shrink-0" onClick={() => void loadBrowse(browseResult.parent!)}>
                    <ArrowLeft className="mr-1 size-3" />
                    上一级
                  </Button>
                )}
              </div>
              <div className="max-h-44 space-y-0.5 overflow-auto">
                {browseResult.entries.map((entry) => (
                  <button
                    key={entry.path}
                    type="button"
                    className="flex min-w-0 w-full items-center gap-2 rounded px-2 py-1 text-left text-xs hover:bg-muted/70"
                    onClick={() => void loadBrowse(entry.path)}
                  >
                    <Folder className="size-3.5 shrink-0 text-amber-600" />
                    <span className="truncate">{entry.name}</span>
                  </button>
                ))}
                {browseResult.entries.length === 0 && (
                  <div className="py-2 text-center text-xs text-muted-foreground">暂无子目录</div>
                )}
              </div>
            </div>
          )}
          <div className="space-y-1.5">
            <label className="text-xs font-medium">显示名称（选填）</label>
            <Input
              aria-label="项目显示名称"
              value={projectNameInput}
              onChange={(e) => setProjectNameInput(e.target.value)}
              placeholder="默认使用文件夹名"
              maxLength={120}
            />
          </div>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <Checkbox checked={createIfMissing} onCheckedChange={(v) => setCreateIfMissing(v === true)} />
            <span>目录不存在时自动创建</span>
          </label>
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => setProjectPickerOpen(false)}>取消</Button>
            <Button type="submit" disabled={pending || !projectPathInput.trim()}>打开项目</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
    <Dialog open={edit !== null} onOpenChange={(open) => { if (!open) setEdit(null); }}><DialogContent><DialogHeader><DialogTitle>{edit?.kind === 'new-folder' ? '新建对话分组' : '重命名'}</DialogTitle></DialogHeader>
      <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void act(async () => {
        if (!edit || !name.trim()) return;
        if (edit.kind === 'new-folder') await meta.createFolder(name.trim());
        else if (edit.kind === 'folder') await meta.renameFolder(edit.id, name.trim());
        else if (edit.kind === 'project') await projectStore.renameProject(edit.id, name.trim());
        else await meta.renameSession(edit.id, name.trim());
        setEdit(null);
      }); }}><Input aria-label="名称" value={name} maxLength={edit?.kind === 'session' ? 200 : 120} onChange={(event) => setName(event.target.value)} autoFocus /><DialogFooter><Button type="submit" disabled={pending || !name.trim()}>保存</Button></DialogFooter></form>
    </DialogContent></Dialog>
    <Dialog open={move !== null} onOpenChange={(open) => { if (!open) setMove(null); }}><DialogContent><DialogHeader><DialogTitle>移动对话</DialogTitle></DialogHeader>
      <Select value={folder} onValueChange={setFolder}><SelectTrigger aria-label="目标分组"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="none">未分组</SelectItem>{meta.folders.map((item) => <SelectItem key={item.id} value={String(item.id)}>{item.name}</SelectItem>)}</SelectContent></Select>
      <DialogFooter><Button disabled={pending} onClick={() => { void act(async () => { if (move) await meta.moveSession(move, folder === 'none' ? null : Number(folder)); setMove(null); }); }}>移动</Button></DialogFooter>
    </DialogContent></Dialog>
    <AlertDialog open={removal !== null} onOpenChange={(open) => { if (!open) setRemoval(null); }}><AlertDialogContent><AlertDialogHeader><AlertDialogTitle>{removal?.kind === 'project' ? '移除项目？' : '确认删除？'}</AlertDialogTitle><AlertDialogDescription>{removal?.kind === 'project' ? '仅从列表移除，不会删除磁盘上的文件，随时可重新打开。' : removal?.kind === 'folder' ? '删除分组不会删除其中的对话。' : '将删除所选对话与过程记录；正在运行中的对话无法删除。已保存的农事记录不受影响。'}</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel>取消</AlertDialogCancel><AlertDialogAction onClick={() => { const target = removal; setRemoval(null); if (target) void act(async () => { if (target.kind === 'folder') await meta.deleteFolder(target.id); else if (target.kind === 'project') await projectStore.removeProject(target.id); else { await meta.batchDelete(target.ids); setSelected([]); } }); }}>{removal?.kind === 'project' ? '移除' : '删除'}</AlertDialogAction></AlertDialogFooter></AlertDialogContent></AlertDialog>
  </aside>;
}
