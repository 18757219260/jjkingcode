import { Button } from '@/components/ui/button';
import { display, statusNames } from '@/components/Feedback';
import type { RunDetail, RunEvent } from '@/types/workbench';

function summary(event: RunEvent): string {
  const data = event.data;
  switch (event.type) {
    case 'tool_start': return `开始 ${display(data.name)}`;
    case 'tool_end': return data.permitted === false ? `未执行 ${display(data.name)}` : `返回 ${display(data.name)} 的结果`;
    case 'tool_stopped': return `已请求停止 ${display(data.name)}`;
    case 'permission_request': return '等待确认';
    case 'permission_response': return data.granted ? '已允许' : '已拒绝';
    case 'artifact_ready': return `已发布 ${display(data.filename)}`;
    case 'process_exit': return data.termination_confirmed === false ? '停止状态未确认' : `运行结束 · 退出码 ${data.exit_code ?? '未知'}`;
    case 'run_status': return `${statusNames[String(data.state) as RunDetail['status']] ?? display(data.state)}${data.message ? ` · ${display(data.message)}` : ''}`;
    case 'run_warning': return display(data.message);
    default: return event.type;
  }
}

export function RunSteps({ run, onOpenArtifact }: { run: RunDetail; onOpenArtifact: (id: string) => void }) {
  const artifacts = new Set(run.artifacts.map((artifact) => artifact.id));
  return <section className="space-y-3" aria-label="执行步骤">
    {run.input_manifest?.some((item) => item.kind === 'file') && <details className="rounded-lg border p-3 text-xs">
      <summary className="cursor-pointer font-medium">输入文件列表</summary>
      <ul className="mt-2 space-y-1">{run.input_manifest.filter((item) => item.kind === 'file').map((item) =>
        <li key={item.path} className="break-all">{item.path} <code title={item.sha256}>{item.sha256.slice(0, 12)}</code></li>)}</ul>
    </details>}
    {!run.events.length && <p className="text-xs text-muted-foreground">暂无步骤记录。</p>}
    <ol className="space-y-1.5">{run.events.map((event) => {
      const id = event.data.artifact_id;
      return <li key={event.sequence} className="flex flex-wrap items-center gap-2 rounded border px-3 py-1.5 text-xs">
        <span className="text-muted-foreground">#{event.sequence}</span><span className="min-w-0 flex-1 break-words">{summary(event)}</span>
        {typeof id === 'string' && artifacts.has(id) && <Button size="sm" variant="ghost" onClick={() => onOpenArtifact(id)}>查看结果</Button>}
      </li>;
    })}</ol>
    {run.events_truncated && <p className="text-xs text-muted-foreground">更早的步骤记录未保留。</p>}
    {!!run.events.length && <details className="rounded-lg border p-3 text-xs">
      <summary className="cursor-pointer text-muted-foreground">详细信息</summary>
      <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(run.events, null, 2)}</pre>
    </details>}
  </section>;
}
