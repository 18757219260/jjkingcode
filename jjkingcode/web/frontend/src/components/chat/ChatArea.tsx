import { PanelLeft, PanelRight } from 'lucide-react';
import { useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { MessageList } from './MessageList';
import { ChatInputArea } from './ChatInputArea';
import { AgriDraftCard } from './AgriDraftCard';

export function ChatArea() {
  const sidebarOpen = useWorkbenchStore((state) => state.sidebarOpen);
  const isOpen = useWorkbenchStore((state) => state.isOpen);
  const setSidebarOpen = useWorkbenchStore((state) => state.setSidebarOpen);
  const setIsOpen = useWorkbenchStore((state) => state.setIsOpen);

  const activeSessionId = useChatStore((state) => state.activeSessionId);
  const active = useChatStore((state) => activeSessionId ? state.sessions[activeSessionId] : undefined);
  const draftWatch = `${active?.connected}:${active?.ready}:${active?.resourceVersion}:${active?.state?.run_id}:${active?.state?.busy}`;

  return <section className="paper relative flex h-full min-h-0 min-w-0 flex-col" aria-label="对话区">
    {!sidebarOpen && (
      <Button
        variant="ghost"
        size="icon"
        className="absolute left-3 top-3 z-10 h-8 w-8 rounded-lg bg-card/80 border shadow-xs backdrop-blur-sm hover:bg-card"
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
        className="absolute right-3 top-3 z-10 h-8 gap-1.5 rounded-lg bg-card/80 border px-2.5 text-xs shadow-xs backdrop-blur-sm hover:bg-card"
        aria-label="展开工作台"
        title="展开工作台"
        onClick={() => setIsOpen(true)}
      >
        <PanelRight className="size-4" />
        <span className="hidden sm:inline">工作台</span>
      </Button>
    )}
    <MessageList />
    {activeSessionId && <AgriDraftCard key={activeSessionId} sessionId={activeSessionId} watch={draftWatch} busy={!!active?.state?.busy} />}
    <ChatInputArea />
  </section>;
}
