import { useState } from 'react';
import { Brain, ChevronDown } from 'lucide-react';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Button } from '@/components/ui/button';

export function ThinkingBlock({ thinking, isStreaming }: { thinking: string; isStreaming?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!thinking) return null;
  return <Collapsible open={open} onOpenChange={setOpen} className="my-2 rounded-lg border bg-muted/30">
    <CollapsibleTrigger asChild><Button variant="ghost" className="h-9 w-full justify-start text-xs text-muted-foreground"><Brain className={isStreaming ? 'animate-pulse' : ''} />公开过程摘要<ChevronDown className={`ml-auto transition-transform ${open ? 'rotate-180' : ''}`} /></Button></CollapsibleTrigger>
    <CollapsibleContent><p className="whitespace-pre-wrap border-t p-3 text-xs leading-relaxed text-muted-foreground">{thinking}</p></CollapsibleContent>
  </Collapsible>;
}
