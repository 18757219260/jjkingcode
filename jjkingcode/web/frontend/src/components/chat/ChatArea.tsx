import { PanelLeft, PanelRight } from 'lucide-react';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { MessageList } from './MessageList';
import { ChatInputArea } from './ChatInputArea';

export function ChatArea() {
  const sidebarOpen = useWorkbenchStore((state) => state.sidebarOpen);
  const isOpen = useWorkbenchStore((state) => state.isOpen);
  const setSidebarOpen = useWorkbenchStore((state) => state.setSidebarOpen);
  const setIsOpen = useWorkbenchStore((state) => state.setIsOpen);

  return <section className="relative flex h-full min-h-0 min-w-0 flex-col bg-background" aria-label="Agent 对话">
    {!sidebarOpen && (
      <Button
        variant="ghost"
        size="icon"
        className="absolute left-3 top-3 z-10 h-8 w-8 rounded-lg bg-card/80 border shadow-xs backdrop-blur-sm hover:bg-card"
        aria-label="展开会话侧栏"
        title="展开会话侧栏"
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
    <ChatInputArea />
  </section>;
}
