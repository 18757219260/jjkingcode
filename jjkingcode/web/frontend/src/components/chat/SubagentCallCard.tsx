import { memo, useState } from 'react';
import { Bot, Check, ChevronDown, CircleSlash, LoaderCircle, MessageSquareText, X } from 'lucide-react';
import type { SubagentStep } from '@/generated/protocol';
import type { ToolCallItem } from '@/store/useChatStore';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { MarkdownContent } from './MarkdownContent';

type Phase = 'pending' | 'running' | 'completed' | 'failed' | 'cancelled' | 'denied';

const PHASE_LABELS: Record<Phase, string> = {
  pending: '排队中', running: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消', denied: '已拒绝',
};

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function compactNumber(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(value);
}

/** The Agent tool prefixes its result with a "[Agent: …]" metadata line. */
export function agentResultBody(result: string): string {
  return result.replace(/^\[Agent: [^\n]*\]\n*/, '').trim();
}

function phaseOf(tool: ToolCallItem): Phase {
  const sub = tool.subagent;
  if (sub) return sub.status;
  if (tool.status === 'running') return 'running';
  if (tool.status === 'error') return 'failed';
  if (tool.status === 'denied') return 'denied';
  if (tool.status === 'stopped') return 'cancelled';
  return 'completed';
}

function StepIcon({ step }: { step: SubagentStep }) {
  if (step.status === 'running') return <LoaderCircle className="size-3.5 shrink-0 animate-spin text-seal" />;
  if (step.status === 'done') return <Check className="size-3.5 shrink-0 text-agri" />;
  if (step.status === 'stopped') return <CircleSlash className="size-3.5 shrink-0 text-muted-foreground" />;
  return <X className="size-3.5 shrink-0 text-destructive" />;
}

export const SubagentCallCard = memo(function SubagentCallCard({ tool }: { tool: ToolCallItem }) {
  const sub = tool.subagent ?? null;
  const phase = phaseOf(tool);
  const active = phase === 'running' || phase === 'pending';
  const [open, setOpen] = useState(active);
  const [showResult, setShowResult] = useState(false);

  const name = sub?.name || text(tool.inputs.name) || '子代理';
  const agentType = sub?.agent_type || text(tool.inputs.subagent_type) || 'general-purpose';
  const prompt = text(tool.inputs.prompt);
  const steps = sub?.steps ?? [];
  const current = [...steps].reverse().find((step) => step.status === 'running');
  const totalSteps = steps.length + (sub?.hidden_steps ?? 0);
  const tokens = (sub?.input_tokens ?? 0) + (sub?.output_tokens ?? 0);
  const body = tool.status === 'running' ? '' : agentResultBody(tool.result);
  const failed = phase === 'failed' || phase === 'denied';

  const borderAccent = active ? 'border-l-seal' : failed ? 'border-l-destructive' : 'border-l-agri/70';
  const tone = active ? 'text-seal' : failed ? 'text-destructive' : 'text-muted-foreground';
  const dot = active ? 'bg-seal animate-pulse' : failed ? 'bg-destructive' : 'bg-agri';
  const headline = current
    ? `${current.name}${current.summary ? ` · ${current.summary}` : ''}`
    : active ? (sub?.text ? '正在撰写回复…' : '正在启动…') : prompt;

  return (
    <Collapsible open={open} onOpenChange={setOpen}
      className={`tool-card subagent-card overflow-hidden rounded-lg border border-border/80 border-l-2 ${borderAccent} bg-card text-sm shadow-[0_1px_2px_rgba(25,24,21,0.03)]`}
      data-tool-call-id={tool.tool_call_id} data-subagent-status={phase}>
      <CollapsibleTrigger asChild>
        <button type="button" className="flex w-full min-w-0 items-start gap-2.5 px-3 py-2 text-left hover:bg-muted/40">
          {active
            ? <LoaderCircle className="mt-0.5 size-4 shrink-0 animate-spin text-seal" />
            : <Bot className="mt-0.5 size-4 shrink-0 text-muted-foreground" />}
          <span className="min-w-0 flex-1">
            <span className="flex min-w-0 items-center gap-1.5">
              <span className="truncate font-medium text-foreground">子代理 · {name}</span>
              <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">{agentType}</span>
            </span>
            <span className="mt-0.5 block truncate font-mono text-xs text-muted-foreground" title={headline}>{headline}</span>
          </span>
          <span className={`inline-flex shrink-0 items-center gap-1.5 pt-0.5 text-xs font-medium ${tone}`}>
            <span className={`size-1.5 rounded-full ${dot}`} aria-hidden="true" />
            {PHASE_LABELS[phase]}
            {totalSteps > 0 && <span className="font-normal text-muted-foreground">· {totalSteps} 步</span>}
            {tokens > 0 && <span className="font-normal text-muted-foreground">· {compactNumber(tokens)} tok</span>}
          </span>
          <ChevronDown className={`mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform duration-150 ${open ? 'rotate-180' : ''}`} />
        </button>
      </CollapsibleTrigger>
      <CollapsibleContent className="space-y-2.5 border-t border-border/70 bg-background/60 px-3.5 py-3 text-xs">
        {prompt && (
          <div>
            <p className="mb-1 font-medium text-muted-foreground">任务</p>
            <p className="line-clamp-4 whitespace-pre-wrap break-words text-foreground/90">{prompt}</p>
          </div>
        )}
        <div>
          <p className="mb-1 font-medium text-muted-foreground">执行过程</p>
          {steps.length === 0 ? (
            <p className="text-muted-foreground">
              {sub ? (active ? '尚未调用工具。' : '未调用工具。') : (active ? '等待子代理上报进度…' : '此记录没有保存执行过程。')}
            </p>
          ) : (
            <ol className="space-y-1" aria-label="子代理执行过程">
              {(sub?.hidden_steps ?? 0) > 0 && (
                <li className="pl-5 text-muted-foreground">…前面还有 {sub!.hidden_steps} 步</li>
              )}
              {steps.map((step) => (
                <li key={step.id} className="flex min-w-0 items-center gap-1.5">
                  <StepIcon step={step} />
                  <span className="shrink-0 font-mono font-medium text-foreground">{step.name}</span>
                  {step.summary && <span className="min-w-0 truncate font-mono text-muted-foreground" title={step.summary}>{step.summary}</span>}
                </li>
              ))}
            </ol>
          )}
        </div>
        {active && sub?.text && (
          <div className="flex gap-1.5 rounded-md border border-dashed border-border/80 bg-card/60 p-2 text-muted-foreground">
            <MessageSquareText className="mt-0.5 size-3.5 shrink-0" />
            <p className="line-clamp-3 whitespace-pre-wrap break-words">{sub.text}</p>
          </div>
        )}
        {body && (
          <div>
            <button type="button" className="mb-1 font-medium text-muted-foreground hover:text-foreground" onClick={() => setShowResult((value) => !value)}>
              {showResult ? '收起结果 ▴' : '查看返回给主代理的结果 ▾'}
            </button>
            {showResult && (
              <div className="max-h-96 overflow-auto rounded-md border border-border/70 bg-card p-2.5 text-[13px]">
                <MarkdownContent content={body} />
              </div>
            )}
          </div>
        )}
      </CollapsibleContent>
    </Collapsible>
  );
});
