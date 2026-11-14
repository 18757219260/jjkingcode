import { memo, useState } from 'react';
import { ChevronDown, LoaderCircle, Wrench, FileOutput, TerminalSquare } from 'lucide-react';
import type { ToolCallItem } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { ArtifactResultList, publicationBatch } from './ArtifactResultList';

function publication(tool: ToolCallItem): { id: string; filename: string } | null {
  if (tool.name !== 'PublishArtifact' || tool.status !== 'done') return null;
  try {
    const value: unknown = JSON.parse(tool.result);
    if (!value || typeof value !== 'object') return null;
    const item = value as Record<string, unknown>;
    if (item.status !== 'published' || typeof item.id !== 'string' || !/^[A-Za-z0-9_-]+$/.test(item.id)) return null;
    return { id: item.id, filename: typeof item.filename === 'string' ? item.filename : '已发布结果' };
  } catch { return null; }
}

export const ToolCallCard = memo(function ToolCallCard({ tool }: { tool: ToolCallItem }) {
  const [open, setOpen] = useState(false);
  const batch = publicationBatch(tool);
  const artifact = batch ? null : publication(tool);
  const skill = tool.name === 'Skill' && typeof tool.inputs.name === 'string' ? tool.inputs.name : null;
  const labels = { running: '执行中', done: '已返回', denied: '已拒绝', stopped: '已停止', error: '执行失败' };
  return <Collapsible open={open} onOpenChange={setOpen} className="tool-card my-2 overflow-hidden rounded-lg border bg-card text-xs" data-tool-call-id={tool.tool_call_id}>
    <div className="flex flex-wrap items-center gap-1 p-1.5">
      <CollapsibleTrigger asChild><Button variant="ghost" size="sm" className="min-w-0 flex-1 justify-start"><span className="flex min-w-0 items-center gap-2">{tool.status === 'running' ? <LoaderCircle className="animate-spin" /> : <Wrench />}<span className="truncate font-semibold">{tool.name}{skill ? ` · ${skill}` : ''}</span></span><Badge variant={tool.status === 'denied' || tool.status === 'error' ? 'destructive' : 'secondary'} className="ml-auto text-[10px]">{batch?.result.status === 'partial' ? '部分完成' : labels[tool.status]}</Badge><ChevronDown className={open ? 'rotate-180' : ''} /></Button></CollapsibleTrigger>
      {artifact && <Button size="sm" variant="outline" onClick={() => useWorkbenchStore.getState().openArtifact(artifact.id)}><FileOutput />打开结果：{artifact.filename}</Button>}
      {tool.name === 'Bash' && tool.run_id && <Button size="sm" variant="outline" onClick={() => useWorkbenchStore.getState().openFiles(tool.run_id!)}><TerminalSquare />运行输出</Button>}
    </div>
    {batch && <ArtifactResultList publication={batch} />}
    <CollapsibleContent className="space-y-2 border-t bg-muted/20 p-3">
      <p className="font-medium text-muted-foreground">输入参数</p><pre className="max-h-52 overflow-auto whitespace-pre-wrap break-all rounded-md border bg-background p-2 font-mono text-xs">{JSON.stringify(tool.inputs, null, 2)}</pre>
      <p className="font-medium text-muted-foreground">工具返回（不等同于业务保存成功）</p><pre className="max-h-72 overflow-auto whitespace-pre-wrap break-all rounded-md border bg-background p-2 font-mono text-xs">{tool.result || (tool.status === 'running' ? '等待返回…' : '无文本返回')}</pre>
    </CollapsibleContent>
  </Collapsible>;
});
