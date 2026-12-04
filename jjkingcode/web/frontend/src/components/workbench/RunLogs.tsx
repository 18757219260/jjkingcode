import { useEffect, useRef, useState } from 'react';
import { apiRequest } from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';
import { terminalStatuses } from '@/store/chatReducer';
import type { RunItem } from '@/types/workbench';
import { Button } from '@/components/ui/button';
import { ErrorNotice, downloadBlob } from '@/components/Feedback';

interface LogPage {
  entries: Array<{ tool_call_id: string; stream: 'stdout' | 'stderr'; text: string }>;
  cursor: number; truncated: boolean; more: boolean;
}
const render = (page: LogPage) => page.entries.map((entry) => `[${entry.stream}] ${entry.text}`).join('');

export function RunLogs({ run }: { run: RunItem }) {
  const identity = useChatStore((state) => state.identityVersion);
  const scope = `${identity}:${run.id}`;
  const status = useRef(run.status);
  status.current = run.status;
  const [output, setOutput] = useState({ scope: '', text: '', truncated: false });
  const [error, setError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let cursor = 0;
    let initialized = false;
    setOutput({ scope, text: '', truncated: false }); setError(null);
    const load = async () => {
      try {
        const page = await apiRequest<LogPage>(`/api/runs/${encodeURIComponent(run.id)}/logs?cursor=${cursor}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (page.more && page.cursor <= cursor) throw new Error('日志加载异常，已停止。');
        cursor = page.cursor;
        if (!initialized || page.entries.length > 0 || page.truncated) {
          initialized = true;
          const chunk = render(page);
          setOutput((previous) => {
            if (previous.scope === scope && !chunk && (page.truncated === previous.truncated || !page.truncated)) {
              return previous;
            }
            return {
              scope,
              text: ((previous.scope === scope ? previous.text : '') + chunk).slice(-128 * 1024),
              truncated: page.truncated || (previous.scope === scope && previous.truncated),
            };
          });
        }
        if (page.more || !terminalStatuses.has(status.current)) timer = setTimeout(load, page.more ? 0 : 1000);
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '日志加载失败。');
      }
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [run.id, identity, scope]);
  const download = async () => {
    const owner = useChatStore.getState().identityVersion;
    setDownloading(true); setError(null);
    try {
      let cursor = 0, text = '';
      while (true) {
        const page = await apiRequest<LogPage>(`/api/runs/${encodeURIComponent(run.id)}/logs?cursor=${cursor}`);
        if (owner !== useChatStore.getState().identityVersion) return;
        text += render(page);
        if (!page.more) break;
        if (page.cursor <= cursor) throw new Error('日志下载异常，请重试。');
        cursor = page.cursor;
      }
      downloadBlob(new Blob([text], { type: 'text/plain;charset=utf-8' }), `run-${run.id}.log.txt`);
    } catch (cause) { setError(cause instanceof Error ? cause.message : '日志下载失败。'); }
    finally { setDownloading(false); }
  };
  return <section className="space-y-3" aria-label="运行输出"><div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-semibold">运行输出</h3><Button size="sm" variant="outline" disabled={downloading} onClick={() => { void download(); }}>下载日志</Button></div>
    <ErrorNotice message={error} />
    <pre data-run-console className="max-h-96 min-h-24 overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 font-mono text-xs">{output.scope === scope ? output.text || '暂无输出。' : '加载中…'}</pre>
    {output.scope === scope && output.truncated && <p className="text-xs text-muted-foreground">仅显示最近部分内容，可下载查看完整日志。</p>}
  </section>;
}
