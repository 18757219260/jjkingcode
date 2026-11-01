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
    setOutput({ scope, text: '', truncated: false }); setError(null);
    const load = async () => {
      try {
        const page = await apiRequest<LogPage>(`/api/runs/${encodeURIComponent(run.id)}/logs?cursor=${cursor}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (page.more && page.cursor <= cursor) throw new Error('日志游标没有前进，已停止重复请求。');
        cursor = page.cursor;
        setOutput((previous) => ({ scope,
          text: ((previous.scope === scope ? previous.text : '') + render(page)).slice(-128 * 1024),
          truncated: page.truncated || (previous.scope === scope && previous.truncated),
        }));
        if (page.more || !terminalStatuses.has(status.current)) timer = setTimeout(load, page.more ? 0 : 1000);
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '日志读取失败。');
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
        if (page.cursor <= cursor) throw new Error('日志游标无效，未重复下载。');
        cursor = page.cursor;
      }
      downloadBlob(new Blob([text], { type: 'text/plain;charset=utf-8' }), `run-${run.id}.log.txt`);
    } catch (cause) { setError(cause instanceof Error ? cause.message : '日志下载失败。'); }
    finally { setDownloading(false); }
  };
  return <section className="space-y-3" aria-label="运行输出"><div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-semibold">运行输出（stdout／stderr）</h3><Button size="sm" variant="outline" disabled={downloading} onClick={() => { void download(); }}>下载已保留日志</Button></div>
    <p className="text-xs leading-relaxed text-muted-foreground">这里只显示最近128K字符；服务端日志上限8 MiB。控制台为纯文本，已知密钥会脱敏，但不保证识别任意秘密。</p>
    <ErrorNotice message={error} />
    <pre data-run-console className="max-h-96 min-h-24 overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 font-mono text-xs">{output.scope === scope ? output.text || '暂未产生输出。' : '正在读取…'}</pre>
    {output.scope === scope && output.truncated && <p className="text-xs text-destructive">服务端日志已达限额或存在截断；不可视为完整进程输出。</p>}
  </section>;
}
