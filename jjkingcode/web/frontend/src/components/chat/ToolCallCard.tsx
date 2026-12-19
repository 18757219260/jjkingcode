import { memo, useState } from 'react';
import { ChevronDown, LoaderCircle, Wrench, FileOutput } from 'lucide-react';
import type { ToolCallItem } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Button } from '@/components/ui/button';
import { ArtifactResultList, publicationBatch } from './ArtifactResultList';
import { SubagentCallCard } from './SubagentCallCard';

function publication(tool: ToolCallItem): { id: string; filename: string } | null {
  if (tool.name !== 'PublishArtifact' || tool.status !== 'done') return null;
  try {
    const value: unknown = JSON.parse(tool.result);
    if (!value || typeof value !== 'object') return null;
    const item = value as Record<string, unknown>;
    if (item.status !== 'published' || typeof item.id !== 'string' || !/^[A-Za-z0-9_-]+$/.test(item.id)) return null;
    return { id: item.id, filename: typeof item.filename === 'string' ? item.filename : '结果文件' };
  } catch { return null; }
}

export const ToolCallCard = memo(function ToolCallCard({ tool }: { tool: ToolCallItem }) {
  if (tool.name === 'Agent') return <SubagentCallCard tool={tool} />;
  return <GenericToolCallCard tool={tool} />;
});

const GenericToolCallCard = memo(function GenericToolCallCard({ tool }: { tool: ToolCallItem }) {
  const [open, setOpen] = useState(false);
  const batch = publicationBatch(tool);
  const artifact = batch ? null : publication(tool);
  const skill = tool.name === 'Skill' && typeof tool.inputs.name === 'string' ? tool.inputs.name : null;
  const labels = { running: '运行中', done: '已完成', denied: '已拒绝', stopped: '已停止', error: '失败' };
  const borderAccent = tool.status === 'running'
    ? 'border-l-seal'
    : tool.status === 'error' || tool.status === 'denied'
    ? 'border-l-destructive'
    : 'border-l-agri/70 hover:border-l-agri';
  const statusTone = tool.status === 'running'
    ? 'text-seal'
    : tool.status === 'denied' || tool.status === 'error'
    ? 'text-destructive'
    : 'text-muted-foreground';
  const dotTone = tool.status === 'running'
    ? 'bg-seal animate-pulse'
    : tool.status === 'denied' || tool.status === 'error'
    ? 'bg-destructive'
    : 'bg-agri';
  return <Collapsible open={open} onOpenChange={setOpen} className={`tool-card overflow-hidden rounded-lg border border-border/80 border-l-2 ${borderAccent} bg-card text-sm shadow-[0_1px_2px_rgba(25,24,21,0.03)] transition-colors duration-150`} data-tool-call-id={tool.tool_call_id}>
    <div className="flex flex-wrap items-center gap-1.5 px-1.5 py-1">
      <CollapsibleTrigger asChild><Button variant="ghost" size="sm" className="min-w-0 flex-1 justify-start rounded-md px-2 text-sm hover:bg-muted/60"><span className="flex min-w-0 items-center gap-2">{tool.status === 'running' ? <LoaderCircle className="size-4 animate-spin text-seal" /> : <Wrench className="size-3.5 text-muted-foreground" />}<span className="truncate font-mono text-sm font-medium text-foreground">{tool.name}{skill ? ` · ${skill}` : ''}</span></span><span className={`ml-auto inline-flex shrink-0 items-center gap-1.5 text-xs font-medium ${statusTone}`}><span className={`size-1.5 rounded-full ${dotTone}`} aria-hidden="true" />{batch?.result.status === 'partial' ? '部分完成' : labels[tool.status]}</span><ChevronDown className={`size-4 text-muted-foreground transition-transform duration-150 ${open ? 'rotate-180' : ''}`} /></Button></CollapsibleTrigger>
      {artifact && <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => useWorkbenchStore.getState().openArtifact(artifact.id)}><FileOutput className="size-3.5" />查看：{artifact.filename}</Button>}
    </div>
    {batch && <ArtifactResultList publication={batch} />}
    <CollapsibleContent className="space-y-2.5 border-t border-border/70 bg-background/60 p-3.5 text-xs">
      <p className="font-medium text-muted-foreground">输入</p><pre className="max-h-52 overflow-auto whitespace-pre-wrap break-all rounded-md border border-border/70 bg-card p-2.5 font-mono text-[13px] leading-relaxed">{JSON.stringify(tool.inputs, null, 2)}</pre>
      <p className="font-medium text-muted-foreground">结果</p><pre className="max-h-72 overflow-auto whitespace-pre-wrap break-all rounded-md border border-border/70 bg-card p-2.5 font-mono text-[13px] leading-relaxed">{tool.result || (tool.status === 'running' ? '运行中…' : '无输出')}</pre>
    </CollapsibleContent>
  </Collapsible>;
});
