import { PanelLeft, PanelRight } from 'lucide-react';
import { useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { MessageList } from './MessageList';
import { ChatInputArea } from './ChatInputArea';
import { AgriDraftCard } from './AgriDraftCard';
import { GoalBanner } from './GoalBanner';
import { BtwPopover } from './BtwPopover';

export function ChatArea() {
  const sidebarOpen = useWorkbenchStore((state) => state.sidebarOpen);
  const isOpen = useWorkbenchStore((state) => state.isOpen);
  const setSidebarOpen = useWorkbenchStore((state) => state.setSidebarOpen);
  const setIsOpen = useWorkbenchStore((state) => state.setIsOpen);

  const activeSessionId = useChatStore((state) => state.activeSessionId);
  const draftWatch = useChatStore((state) => {
    const view = activeSessionId ? state.sessions[activeSessionId] : undefined;
    return `${view?.ready ? 1 : 0}:${view?.draftVersion ?? 0}`;
  });
  const goalWatch = useChatStore((state) => {
    const view = activeSessionId ? state.sessions[activeSessionId] : undefined;
    return `${view?.resourceVersion ?? 0}:${view?.state?.busy ? 1 : 0}`;
  });
  const busy = useChatStore((state) =>
    activeSessionId ? Boolean(state.sessions[activeSessionId]?.state?.busy) : false,
  );

  return <section className="paper relative flex h-full min-h-0 min-w-0 flex-col" aria-label="对话区">
    {!sidebarOpen && (
      <Button
        variant="ghost"
        size="icon"
        className="absolute left-3.5 top-3 z-10 h-8 w-8 rounded-lg border border-border/80 bg-card/90 text-muted-foreground shadow-[0_2px_8px_-3px_rgba(25,24,21,0.12)] backdrop-blur-sm hover:bg-card hover:text-foreground"
        aria-label="展开侧栏"
        title="展开侧栏"
        onClick={() => setSidebarOpen(true)}
      >
        <PanelLeft className="size-4" />
      </Button>
    )}
    {!isOpen && (
      <Button
        variant="ghost"
        size="sm"
        className="absolute right-3.5 top-3 z-10 h-8 gap-1.5 rounded-lg border border-border/80 bg-card/90 px-2.5 text-xs font-medium text-foreground/85 shadow-[0_2px_8px_-3px_rgba(25,24,21,0.12)] backdrop-blur-sm hover:bg-card hover:text-foreground"
        aria-label="展开工作台"
        title="展开工作台"
        onClick={() => setIsOpen(true)}
      >
        <PanelRight className="size-4 text-seal" />
        <span className="hidden sm:inline">工作台</span>
      </Button>
    )}
    {activeSessionId && <GoalBanner sessionId={activeSessionId} watch={goalWatch} />}
    <MessageList />
    {activeSessionId && <AgriDraftCard key={activeSessionId} sessionId={activeSessionId} watch={draftWatch} busy={busy} />}
    <BtwPopover />
    <ChatInputArea />
  </section>;
}
