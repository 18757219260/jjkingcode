import { useState } from 'react';
import {
  Plus, FolderPlus, MoreHorizontal, Search, LogOut, Settings, Sparkles, Activity, Files,
  Package, Sprout, MapPin, PanelLeft, ChevronDown, ChevronRight, Folder, X,
  Moon, Sun, RefreshCw
} from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { useSessionStore } from '@/store/useSessionStore';
import { useChatStore } from '@/store/useChatStore';
import { useAuthStore } from '@/store/useAuthStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import type { Capabilities, WorkbenchTab } from '@/types/workbench';
import { apiRequest } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Checkbox } from '@/components/ui/checkbox';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogCancel, AlertDialogAction } from '@/components/ui/alert-dialog';
import { ErrorNotice, downloadBlob, statusNames } from '@/components/Feedback';

type Edit = { kind: 'new-folder' } | { kind: 'folder'; id: number } | { kind: 'session'; id: string };
type Removal = { kind: 'sessions'; ids: string[] } | { kind: 'folder'; id: number };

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

export function Sidebar({ onCloseMobile }: { onCloseMobile?: () => void }) {
  const meta = useSessionStore();
  const active = useChatStore((state) => state.activeSessionId);
  const user = useAuthStore((state) => state.user);
  const uid = useChatStore((state) => state.userId);
  const workbench = useWorkbenchStore();
  const caps = useOwnedQuery<Capabilities>('/api/platform/capabilities' + (active ? `?session_id=${encodeURIComponent(active)}` : ''));
  const { connected, ready, runStatus, pendingPermission } = useChatStore(
    useShallow((state) => {
      const view = active ? state.sessions[active] : undefined;
      return {
        connected: view?.connected ?? false,
        ready: view?.ready ?? false,
        runStatus: view?.state?.run_status ?? (view?.ready ? 'idle' : 'connecting'),
        pendingPermission: view?.pendingPermission ?? null,
      };
    })
  );
  const synchronise = useChatStore((state) => state.synchronise);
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
    ['skills', Sparkles, '技能中心'],
    ['runs', Activity, '任务中心'],
    ['files', Files, '文件工作区'],
    ['artifacts', Package, '结果工件'],
    ['map', MapPin, '地图工作区'],
    ['agri', Sprout, '记农事'],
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
    return (
      <div
        key={item.id}
        data-session-id={item.id}
        aria-current={active === item.id ? 'page' : undefined}
        className={`group relative flex items-center justify-between rounded-lg px-2.5 py-2 text-xs transition-colors cursor-pointer select-none ${
          selectionMode && isSelected
            ? 'bg-primary/10 text-primary font-medium'
            : (active === item.id || isMenuOpen)
            ? 'bg-secondary font-medium'
            : 'hover:bg-muted/60'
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
        <div className="flex shrink-0 items-center gap-1">
          <span className={`text-[10px] text-muted-foreground ${isMenuOpen ? 'hidden' : 'group-hover:hidden'}`}>
            {formatRelativeTime(item.last_active || item.created_at)}
          </span>
          {!selectionMode && (
            <div className={`items-center ${isMenuOpen ? 'flex' : 'hidden group-hover:flex'}`} onClick={(e) => e.stopPropagation()}>
              <DropdownMenu open={isMenuOpen} onOpenChange={(open) => setOpenMenuSessionId(open ? item.id : null)}>
                <DropdownMenuTrigger asChild>
                  <Button
                    size="icon-xs"
                    variant={isMenuOpen ? 'secondary' : 'ghost'}
                    className="h-5 w-5"
                    aria-label={`${item.title}对话操作`}
                  >
                    <MoreHorizontal className="size-3" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" side="bottom" sideOffset={4}>
                  <DropdownMenuItem onSelect={() => { setName(item.title); setEdit({ kind: 'session', id: item.id }); }}>
                    重命名对话
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => { setMove(item.id); setFolder(item.folder_id === null ? 'none' : String(item.folder_id)); }}>
                    移动到文件夹
                  </DropdownMenuItem>
                  <DropdownMenuItem asChild>
                    <a href={`/api/sessions/${encodeURIComponent(item.id)}/export`} download>
                      导出 Markdown
                    </a>
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => setRemoval({ kind: 'sessions', ids: [item.id] })}>
                    删除对话
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
        </div>
      </div>
    );
  };

  return <aside id="sidebar" className="flex h-full min-w-0 flex-col bg-card" aria-label="对话与工作区导航">
    <div className="flex h-12 shrink-0 items-center justify-between border-b px-3">
      <div className="flex items-center gap-2 min-w-0">
        <img src="/static/favicon.png" alt="jjkingcode" className="size-6 shrink-0 object-contain" />
        <span className="text-base font-semibold tracking-tight truncate">jjkingcode</span>
      </div>
      <Button
        size="icon"
        variant="ghost"
        className="h-8 w-8 shrink-0"
        aria-label="收起侧栏"
        title="收起会话侧栏"
        onClick={() => workbench.setSidebarOpen(false)}
      >
        <PanelLeft className="size-4" />
      </Button>
    </div>
    <div className="space-y-3 border-b p-3">
      <div className="flex items-center gap-2"><Button className="new-btn flex-1" disabled={pending} onClick={() => { void act(async () => { await meta.createSession(); onCloseMobile?.(); workbench.setMobileView('chat'); }); }}><Plus />新对话</Button>
        <Button size="icon" variant="outline" aria-label="新建文件夹" onClick={() => { setName(''); setEdit({ kind: 'new-folder' }); }}><FolderPlus /></Button></div>
      <form
        role="search"
        onSubmit={(event) => event.preventDefault()}
        className="relative flex items-center"
        autoComplete="off"
      >
        <Search className="pointer-events-none absolute left-2.5 size-4 text-muted-foreground" />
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
          aria-label="搜索历史对话"
          placeholder="搜索历史对话"
          className="pl-8 pr-8"
          value={meta.searchQuery}
          onChange={(event) => meta.setSearchQuery(event.target.value)}
        />
        {meta.searchQuery && (
          <button
            type="button"
            aria-label="清空搜索条件"
            title="清空搜索"
            onClick={() => meta.setSearchQuery('')}
            className="absolute right-2.5 p-0.5 text-muted-foreground hover:text-foreground cursor-pointer rounded transition-colors"
          >
            <X className="size-3.5" />
          </button>
        )}
      </form>
    </div>
    <nav className="grid shrink-0 grid-cols-2 gap-1 border-b p-2" aria-label="研究工作区">
      {navigation.map(([tab, Icon, label]) => (
        <Button
          key={tab}
          variant="ghost"
          className="justify-start px-2 text-xs"
          data-platform-open={tab}
          data-agri-open={tab === 'agri' ? 'records' : undefined}
          onClick={() => {
            onCloseMobile?.();
            workbench.setActiveTab(tab);
          }}
        >
          <Icon className="size-3.5" />
          {label}
        </Button>
      ))}
    </nav>
    <div className="flex items-center justify-between border-b px-3 py-2 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-foreground">
        <span>全部会话</span>
        <span className="text-[11px] text-muted-foreground">({meta.sessions.length})</span>
      </div>
      <Button
        size="sm"
        variant={selectionMode ? 'secondary' : 'ghost'}
        className="h-7 px-2 text-xs"
        onClick={() => {
          setSelectionMode(!selectionMode);
          setSelected([]);
        }}
      >
        {selectionMode ? '结束选择' : '选择对话'}
      </Button>
    </div>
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
              ? '正在读取…'
              : query
              ? `未找到包含“${meta.searchQuery}”的会话`
              : '暂无匹配会话'}
          </p>
          {query && (
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              onClick={() => meta.setSearchQuery('')}
            >
              清除搜索条件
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
                        className="group flex items-center justify-between rounded-md px-2 py-1.5 text-xs text-muted-foreground hover:bg-muted/60 transition-colors select-none cursor-pointer"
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
                        <div className="flex min-w-0 items-center gap-1.5">
                          {expanded ? (
                            <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
                          ) : (
                            <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
                          )}
                          <Folder className="size-3.5 shrink-0 text-amber-500 fill-amber-500/20" />
                          <span className="truncate max-w-[130px] font-medium text-foreground">{f.name}</span>
                          <span className="text-[10px] text-muted-foreground">({folderSessions.length})</span>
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
                                const newId = await meta.createSession();
                                await meta.moveSession(newId, f.id);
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
                                aria-label={`${f.name}文件夹操作`}
                              >
                                <MoreHorizontal className="size-3" />
                              </Button>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end" side="bottom" sideOffset={4}>
                              <DropdownMenuItem onSelect={() => { setName(f.name); setEdit({ kind: 'folder', id: f.id }); }}>
                                重命名文件夹
                              </DropdownMenuItem>
                              <DropdownMenuItem onSelect={() => setRemoval({ kind: 'folder', id: f.id })}>
                                删除文件夹
                              </DropdownMenuItem>
                            </DropdownMenuContent>
                          </DropdownMenu>
                        </div>
                      </div>
                {expanded && (
                  <div className="ml-3 pl-2 border-l border-border/40 space-y-0.5 my-0.5">
                    {folderSessions.length === 0 ? (
                      <div className="px-2 py-1 text-[11px] text-muted-foreground/60 italic">空文件夹（可拖入会话）</div>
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
    {selectionMode && <div className="flex flex-wrap items-center gap-2 border-t p-2 text-xs">
      <Button size="sm" variant="outline" disabled={!visible.length} onClick={toggleSelectAll}>{allSelected ? '全不选' : '全选'}</Button>
      <span>已选 {selected.length}</span>
      <Button size="sm" variant="outline" disabled={!selected.length || pending} onClick={() => { void act(exportSelected); }}>批量导出</Button>
      <Button size="sm" variant="destructive" disabled={!selected.length || pending} onClick={() => setRemoval({ kind: 'sessions', ids: selected })}>批量删除</Button>
    </div>}
    <footer className="flex shrink-0 items-center justify-between gap-1.5 border-t px-2.5 py-2 text-xs text-muted-foreground">
      <div className="flex items-center gap-1.5 min-w-0">
        <span className="truncate max-w-[70px] text-xs font-medium text-foreground/80" title={user?.username ?? `用户 ${uid}`}>
          {user?.username ?? `用户 ${uid}`}
        </span>
        <Badge variant="outline" className="gap-1 px-1.5 py-0 text-[10px] font-normal shrink-0">
          <span className={`size-1.5 rounded-full ${connected && ready ? 'bg-emerald-600' : 'bg-amber-600'}`} />
          {active ? (connected && ready ? statusNames[runStatus] ?? runStatus : '同步中') : '就绪'}
        </Badge>
        {pendingPermission && (
          <Button size="xs" variant="destructive" className="h-5 px-1 text-[10px]" onClick={() => { onCloseMobile?.(); workbench.setMobileView('chat'); }}>
            待确认
          </Button>
        )}
      </div>
      <div className="flex items-center gap-0.5 shrink-0">
        {active && (
          <Button variant="ghost" size="icon-xs" className="h-7 w-7" aria-label="同步会话状态" title="同步会话状态" onClick={() => { void synchronise(); }}>
            <RefreshCw className="size-3.5" />
          </Button>
        )}
        <Button variant="ghost" size="icon-xs" className="h-7 w-7" aria-label={dark ? '切换浅色主题' : '切换深色主题'} title={dark ? '切换浅色主题' : '切换深色主题'} onClick={() => {
          const next = !dark; setDark(next); document.documentElement.classList.toggle('dark', next);
          try { localStorage.setItem('cc.theme', next ? 'dark' : 'light'); } catch { }
        }}>
          {dark ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />}
        </Button>
        <Button variant="ghost" size="icon-xs" className="h-7 w-7" aria-label="连接设置" title="连接设置" onClick={() => workbench.setSettingsOpen(true)}>
          <Settings className="size-3.5" />
        </Button>
        <Button variant="ghost" size="icon-xs" className="h-7 w-7" aria-label="退出登录" title="退出登录" onClick={() => { void act(() => useAuthStore.getState().logout()); }}>
          <LogOut className="size-3.5" />
        </Button>
      </div>
    </footer>
    <Dialog open={edit !== null} onOpenChange={(open) => { if (!open) setEdit(null); }}><DialogContent><DialogHeader><DialogTitle>{edit?.kind === 'new-folder' ? '新建文件夹' : '重命名'}</DialogTitle></DialogHeader>
      <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void act(async () => {
        if (!edit || !name.trim()) return;
        if (edit.kind === 'new-folder') await meta.createFolder(name.trim());
        else if (edit.kind === 'folder') await meta.renameFolder(edit.id, name.trim());
        else await meta.renameSession(edit.id, name.trim());
        setEdit(null);
      }); }}><Input aria-label="名称" value={name} maxLength={edit?.kind === 'session' ? 200 : 120} onChange={(event) => setName(event.target.value)} autoFocus /><DialogFooter><Button type="submit" disabled={pending || !name.trim()}>保存名称</Button></DialogFooter></form>
    </DialogContent></Dialog>
    <Dialog open={move !== null} onOpenChange={(open) => { if (!open) setMove(null); }}><DialogContent><DialogHeader><DialogTitle>移动会话</DialogTitle></DialogHeader>
      <Select value={folder} onValueChange={setFolder}><SelectTrigger aria-label="目标文件夹"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="none">未分组</SelectItem>{meta.folders.map((item) => <SelectItem key={item.id} value={String(item.id)}>{item.name}</SelectItem>)}</SelectContent></Select>
      <DialogFooter><Button disabled={pending} onClick={() => { void act(async () => { if (move) await meta.moveSession(move, folder === 'none' ? null : Number(folder)); setMove(null); }); }}>移动</Button></DialogFooter>
    </DialogContent></Dialog>
    <AlertDialog open={removal !== null} onOpenChange={(open) => { if (!open) setRemoval(null); }}><AlertDialogContent><AlertDialogHeader><AlertDialogTitle>确认删除？</AlertDialogTitle><AlertDialogDescription>{removal?.kind === 'folder' ? '删除分类不会删除其中的会话。' : '将删除所选对话历史及关联任务索引；忙碌会话会被服务端拒绝。已正式保存的农事记录不因此删除。'}</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel>取消</AlertDialogCancel><AlertDialogAction onClick={() => { const target = removal; setRemoval(null); if (target) void act(async () => { if (target.kind === 'folder') await meta.deleteFolder(target.id); else { await meta.batchDelete(target.ids); setSelected([]); } }); }}>确认删除</AlertDialogAction></AlertDialogFooter></AlertDialogContent></AlertDialog>
  </aside>;
}
