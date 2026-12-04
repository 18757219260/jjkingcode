import { useState } from 'react';
import { Brain, ChevronDown } from 'lucide-react';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Button } from '@/components/ui/button';

export function ThinkingBlock({ thinking, isStreaming }: { thinking: string; isStreaming?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!thinking) return null;
  return <Collapsible open={open} onOpenChange={setOpen} className="my-2 rounded-r-md border-l-2 border-dashed border-foreground/25 bg-muted/25">
    <CollapsibleTrigger asChild><Button variant="ghost" className="h-9 w-full justify-start rounded-l-none text-[14px] text-muted-foreground hover:text-foreground"><Brain className={isStreaming ? 'animate-pulse text-seal' : ''} />思考过程<ChevronDown className={`ml-auto transition-transform ${open ? 'rotate-180' : ''}`} /></Button></CollapsibleTrigger>
    <CollapsibleContent><p className="whitespace-pre-wrap border-t border-border/50 px-3.5 py-2.5 text-sm leading-relaxed text-muted-foreground">{thinking}</p></CollapsibleContent>
  </Collapsible>;
}
