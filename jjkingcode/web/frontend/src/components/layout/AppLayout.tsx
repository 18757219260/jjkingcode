import { Panel, PanelGroup, PanelResizeHandle } from 'react-resizable-panels';
import { MessageSquare, PanelRight, PanelLeft } from 'lucide-react';
import { Sidebar } from '@/components/sidebar/Sidebar';
import { ChatArea } from '@/components/chat/ChatArea';
import { Workbench } from '@/components/workbench/Workbench';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useChatStore } from '@/store/useChatStore';
import { useMediaQuery } from '@/lib/useMediaQuery';
import { Button } from '@/components/ui/button';
import { SettingsDialog } from '@/components/workbench/tabs/SettingsTab';
import { SessionFileBrowserDialog } from '@/components/workbench/SessionFileBrowser';
import { GlobalImageLightbox } from '@/components/ui/image-lightbox';
import { ClearSessionDialog, ContextUsageDialog } from '@/components/chat/ContextUsageDialog';
import { GoalDialog } from '@/components/chat/GoalBanner';

export function AppLayout() {
  const { isOpen, sidebarOpen, mobileView, setMobileView } = useWorkbenchStore();
  const sid = useChatStore((state) => state.activeSessionId);
  const identity = useChatStore((state) => state.identityVersion);
  const scope = `${identity}:${sid ?? 'welcome'}`;
  const desktop = useMediaQuery('(min-width: 1100px)');
  return <div className="flex h-dvh min-w-0 flex-col overflow-hidden bg-background">
    <main className="min-h-0 flex-1 overflow-hidden">
      {desktop ? <PanelGroup direction="horizontal" autoSaveId={`cc-layout-${sidebarOpen ? 'sidebar' : 'nosidebar'}-${isOpen ? 'three' : 'two'}`}>
        {sidebarOpen && <><Panel id="sessions" order={1} defaultSize={19} minSize={15} maxSize={28}><Sidebar /></Panel>
        <PanelResizeHandle aria-label="调整侧栏宽度" className="ink-handle" /></>}
        <Panel id="chat" order={2} defaultSize={sidebarOpen ? (isOpen ? 39 : 81) : (isOpen ? 56 : 100)} minSize={24}><ChatArea key={scope} /></Panel>
        {isOpen && <><PanelResizeHandle aria-label="调整工作台宽度" className="ink-handle" />
          <Panel id="workbench" order={3} defaultSize={sidebarOpen ? 42 : 44} minSize={28}><Workbench key={scope} /></Panel></>}
      </PanelGroup> : <div className="h-full min-w-0">
        {mobileView === 'sessions' && <Sidebar onCloseMobile={() => setMobileView('chat')} />}
        {mobileView === 'chat' && <ChatArea key={scope} />}
        {mobileView === 'workbench' && <Workbench key={scope} />}
      </div>}
    </main>
    {!desktop && <nav className="grid shrink-0 grid-cols-3 border-t border-border/80 bg-card/95 pb-[env(safe-area-inset-bottom)] backdrop-blur-sm" aria-label="工作台导航">
      {([['sessions', PanelLeft, '对话列表'], ['chat', MessageSquare, '对话'], ['workbench', PanelRight, '工作台']] as const).map(([view, Icon, label]) => {
        const active = mobileView === view;
        return (
          <Button
            key={view}
            variant="ghost"
            className={`relative h-13 flex-col gap-0.5 rounded-none text-xs font-medium ${
              active ? 'text-foreground' : 'text-muted-foreground hover:text-foreground'
            }`}
            onClick={() => setMobileView(view)}
            aria-current={active ? 'page' : undefined}
          >
            {active && <span className="absolute top-0 inset-x-6 h-[2px] rounded-b-full bg-seal" aria-hidden="true" />}
            <Icon className={`size-4 ${active ? 'text-seal' : ''}`} />
            <span>{label}</span>
          </Button>
        );
      })}
    </nav>}
    <SettingsDialog />
    <ContextUsageDialog />
    <ClearSessionDialog />
    <GoalDialog />
    <SessionFileBrowserDialog />
    <GlobalImageLightbox />
  </div>;
}
