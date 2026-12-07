import { useState } from 'react';
import { Brain, ChevronDown } from 'lucide-react';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Button } from '@/components/ui/button';

export function ThinkingBlock({ thinking, isStreaming }: { thinking: string; isStreaming?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!thinking) return null;
  return <Collapsible open={open} onOpenChange={setOpen} className="my-2 overflow-hidden rounded-r-lg border-l-2 border-border bg-secondary/45 transition-colors duration-150 hover:border-foreground/35">
    <CollapsibleTrigger asChild><Button variant="ghost" className="h-9 w-full justify-start rounded-l-none px-3 text-sm font-medium text-muted-foreground hover:bg-secondary/60 hover:text-foreground"><Brain className={isStreaming ? 'animate-pulse text-seal' : 'text-muted-foreground'} />思考过程<ChevronDown className={`ml-auto size-4 transition-transform duration-150 ${open ? 'rotate-180' : ''}`} /></Button></CollapsibleTrigger>
    <CollapsibleContent><p className="whitespace-pre-wrap border-t border-border/60 px-3.5 py-2.5 text-sm leading-relaxed text-muted-foreground">{thinking}</p></CollapsibleContent>
  </Collapsible>;
}
