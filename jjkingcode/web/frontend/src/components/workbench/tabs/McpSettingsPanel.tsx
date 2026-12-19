import { useEffect, useState } from 'react';
import { Loader2, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { ErrorNotice, Loading } from '@/components/Feedback';

interface McpToolItem {
  name: string;
  qualified_name: string;
  description: string;
}

interface McpServerItem {
  name: string;
  transport: 'stdio' | 'http' | 'sse';
  command: string;
  args: string[];
  url: string;
  state: string;
  error: string;
  tools: McpToolItem[];
  status_line: string;
}

const MCP_STATE_LABELS: Record<string, string> = {
  connected: '已连接',
  disconnected: '未连接',
  connecting: '连接中',
  error: '连接失败',
};

const JSON_PLACEHOLDER = `{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"]
    }
  }
}`;

export function McpSettingsPanel() {
  const [servers, setServers] = useState<McpServerItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [adding, setAdding] = useState(false);
  const [addMode, setAddMode] = useState<'form' | 'json'>('form');
  const [name, setName] = useState('');
  const [transport, setTransport] = useState<'stdio' | 'http' | 'sse'>('stdio');
  const [command, setCommand] = useState('');
  const [argsText, setArgsText] = useState('');
  const [url, setUrl] = useState('');
  const [rawJson, setRawJson] = useState('');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<{ servers: McpServerItem[] }>('/api/platform/mcp');
      setServers(data.servers ?? []);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法加载 MCP 服务列表。');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleReload = async (target?: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{ ok: boolean; results: Record<string, string> }>('/api/platform/mcp/reload', {
        method: 'POST',
        body: JSON.stringify(target ? { name: target } : {}),
      });
      const failed = Object.entries(res.results || {}).filter(([, err]) => Boolean(err));
      if (failed.length) {
        setError(failed.map(([k, v]) => `${k}：${v}`).join('；'));
      } else {
        setNotice(target ? `已重连 ${target}` : '已重连全部 MCP 服务');
      }
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '重载失败。');
    } finally {
      setBusy(false);
    }
  };

  const handleAddForm = async (event: React.FormEvent) => {
    event.preventDefault();
    const trimmedName = name.trim();
    if (!trimmedName) return;
    if (/[/\\\s]/.test(trimmedName)) {
      setError('服务名称不能包含空格或斜杠（/、\\）。');
      return;
    }
    if (transport === 'stdio' && !command.trim()) {
      setError('stdio 模式必须填写启动命令。');
      return;
    }
    if (transport !== 'stdio' && !/^https?:\/\//i.test(url.trim())) {
      setError('HTTP/SSE 模式必须填写 http:// 或 https:// 地址。');
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const parsedArgs = argsText.trim() ? argsText.trim().split(/\s+/) : [];
      const res = await apiRequest<{ ok: boolean; name: string; connect_error?: string }>('/api/platform/mcp', {
        method: 'POST',
        body: JSON.stringify({
          name: trimmedName,
          transport,
          command: transport === 'stdio' ? command.trim() : '',
          args: transport === 'stdio' ? parsedArgs : [],
          url: transport === 'stdio' ? '' : url.trim(),
          connect: true,
        }),
      });
      setName('');
      setCommand('');
      setArgsText('');
      setUrl('');
      setAdding(false);
      if (res.connect_error) {
        setError(`已保存 ${trimmedName}，但连接失败：${res.connect_error}`);
      } else {
        setNotice(`已添加并连接 ${trimmedName}`);
      }
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '添加失败。');
    } finally {
      setBusy(false);
    }
  };

  const handleImportJson = async (event: React.FormEvent) => {
    event.preventDefault();
    const text = rawJson.trim();
    if (!text) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{ ok: boolean; imported: string[]; results: Record<string, string> }>(
        '/api/platform/mcp/import',
        {
          method: 'POST',
          body: JSON.stringify({ raw_json: text, connect: true }),
        },
      );
      setRawJson('');
      setAdding(false);
      const failed = Object.entries(res.results || {}).filter(([, err]) => Boolean(err));
      if (failed.length) {
        setError(`已导入 ${res.imported.join('、')}，部分连接失败：${failed.map(([k, v]) => `${k}：${v}`).join('；')}`);
      } else {
        setNotice(`已导入并连接 ${res.imported.join('、')}`);
      }
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '导入失败。');
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = async (target: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest(`/api/platform/mcp/${encodeURIComponent(target)}`, { method: 'DELETE' });
      setNotice(`已移除 ${target}`);
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '移除失败。');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/80 pb-3.5">
        <h3 className="font-serif text-lg font-bold tracking-tight text-foreground">MCP 服务</h3>
        <div className="flex items-center gap-2">
          {servers.length > 0 && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              className="h-8 gap-1.5 text-xs shadow-none cursor-pointer"
              onClick={() => void handleReload()}
            >
              {busy ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
              全部重载
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            disabled={busy}
            className="h-8 gap-1 text-xs cursor-pointer"
            onClick={() => { setAdding((v) => !v); setError(null); }}
          >
            <Plus className="size-3.5" />
            添加
          </Button>
        </div>
      </div>

      <ErrorNotice message={error} />
      {notice && <p className="text-xs font-medium text-agri">{notice}</p>}

      {adding && (
        <div className="space-y-3 rounded-xl bg-muted/35 p-4">
          <div role="tablist" aria-label="添加方式" className="inline-flex rounded-lg bg-muted p-0.5 text-xs">
            {([
              { id: 'form', label: '表单' },
              { id: 'json', label: '粘贴 JSON' },
            ] as const).map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={addMode === tab.id}
                onClick={() => { setAddMode(tab.id); setError(null); }}
                className={`rounded-md px-3 py-1 transition-colors duration-150 cursor-pointer ${
                  addMode === tab.id
                    ? 'bg-card font-medium text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          {addMode === 'form' ? (
            <form onSubmit={(e) => void handleAddForm(e)} className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="grid gap-1 text-xs font-medium">
                  名称
                  <Input
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="例如 github"
                    className="h-9 bg-card font-mono text-xs"
                  />
                </label>
                <label className="grid gap-1 text-xs font-medium">
                  传输方式
                  <Select value={transport} onValueChange={(v) => setTransport(v as 'stdio' | 'http' | 'sse')}>
                    <SelectTrigger className="h-9 bg-card text-xs"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="stdio">stdio（本地进程）</SelectItem>
                      <SelectItem value="http">HTTP</SelectItem>
                      <SelectItem value="sse">SSE</SelectItem>
                    </SelectContent>
                  </Select>
                </label>
              </div>
              {transport === 'stdio' ? (
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="grid gap-1 text-xs font-medium">
                    启动命令
                    <Input
                      value={command}
                      onChange={(e) => setCommand(e.target.value)}
                      placeholder="例如 npx 或 python"
                      className="h-9 bg-card font-mono text-xs"
                    />
                  </label>
                  <label className="grid gap-1 text-xs font-medium">
                    参数（空格分隔）
                    <Input
                      value={argsText}
                      onChange={(e) => setArgsText(e.target.value)}
                      placeholder="例如 -y server-github"
                      className="h-9 bg-card font-mono text-xs"
                    />
                  </label>
                </div>
              ) : (
                <label className="grid gap-1 text-xs font-medium">
                  服务地址
                  <Input
                    type="url"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    placeholder="https://example.com/mcp"
                    className="h-9 bg-card font-mono text-xs"
                  />
                </label>
              )}
              <div className="flex items-center justify-end gap-1.5 pt-0.5">
                <Button type="button" size="sm" variant="ghost" onClick={() => setAdding(false)} className="h-8 text-xs cursor-pointer">
                  取消
                </Button>
                <Button
                  type="submit"
                  size="sm"
                  disabled={busy || !name.trim() || (transport === 'stdio' ? !command.trim() : !url.trim())}
                  className="h-8 px-3.5 text-xs cursor-pointer"
                >
                  {busy ? '连接中…' : '保存并连接'}
                </Button>
              </div>
            </form>
          ) : (
            <form onSubmit={(e) => void handleImportJson(e)} className="space-y-3">
              <Textarea
                value={rawJson}
                onChange={(e) => setRawJson(e.target.value)}
                rows={7}
                aria-label="MCP JSON 配置"
                placeholder={JSON_PLACEHOLDER}
                className="bg-card font-mono text-xs leading-relaxed"
              />
              <div className="flex items-center justify-end gap-1.5">
                <Button type="button" size="sm" variant="ghost" onClick={() => setAdding(false)} className="h-8 text-xs cursor-pointer">
                  取消
                </Button>
                <Button
                  type="submit"
                  size="sm"
                  disabled={busy || !rawJson.trim()}
                  className="h-8 px-3.5 text-xs cursor-pointer"
                >
                  {busy ? '导入中…' : '导入并连接'}
                </Button>
              </div>
            </form>
          )}
        </div>
      )}

      {loading ? (
        <Loading text="正在读取 MCP 服务…" />
      ) : servers.length === 0 ? (
        <p className="py-10 text-center text-xs text-muted-foreground">
          暂未配置 MCP 服务，点击右上角「添加」通过表单或粘贴 JSON 接入。
        </p>
      ) : (
        <ul className="divide-y divide-border/70">
          {servers.map((srv) => {
            const connected = srv.state === 'connected';
            const failed = srv.state === 'error' || Boolean(srv.error);
            const dotClass = connected
              ? 'bg-agri'
              : failed
              ? 'bg-destructive'
              : 'bg-muted-foreground/35';
            const toolCount = (srv.tools ?? []).length;
            const statusSummary = connected && toolCount > 0
              ? `已连接 · ${toolCount} 个工具`
              : (MCP_STATE_LABELS[srv.state] ?? srv.state);
            return (
              <li key={srv.name} className="group py-3.5 first:pt-1 space-y-1.5">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                      <span className={`inline-block size-2 shrink-0 rounded-full ${dotClass}`} />
                      <span className="font-mono text-sm font-semibold text-foreground">{srv.name}</span>
                      <span className="text-xs text-muted-foreground tabular-nums">
                        {statusSummary} · {srv.transport}
                      </span>
                    </div>
                    <p className="truncate font-mono text-xs text-muted-foreground">
                      {srv.transport === 'stdio' ? [srv.command, ...(srv.args ?? [])].filter(Boolean).join(' ') : srv.url}
                    </p>
                    {srv.error && <p className="text-xs text-destructive">{srv.error}</p>}
                  </div>
                  <div className="flex shrink-0 items-center gap-0.5 opacity-60 transition-opacity duration-150 group-hover:opacity-100 focus-within:opacity-100">
                    <Button
                      type="button"
                      size="icon-sm"
                      variant="ghost"
                      title="重连此服务"
                      aria-label={`重连 ${srv.name}`}
                      disabled={busy}
                      className="size-7 cursor-pointer"
                      onClick={() => void handleReload(srv.name)}
                    >
                      <RefreshCw className="size-3.5" />
                    </Button>
                    <Button
                      type="button"
                      size="icon-sm"
                      variant="ghost"
                      title="移除服务"
                      aria-label={`移除 ${srv.name}`}
                      disabled={busy}
                      className="size-7 hover:text-destructive cursor-pointer"
                      onClick={() => void handleRemove(srv.name)}
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                </div>
                {toolCount > 0 && (
                  <details className="text-xs pl-4">
                    <summary className="cursor-pointer text-muted-foreground hover:text-foreground select-none">
                      查看 {toolCount} 个工具
                    </summary>
                    <ul className="mt-1.5 space-y-1 border-l border-border/70 pl-3">
                      {srv.tools.map((t) => (
                        <li key={t.qualified_name} className="flex flex-col gap-0.5">
                          <code className="font-mono text-[11px] text-foreground">{t.qualified_name}</code>
                          {t.description && <span className="text-muted-foreground">{t.description}</span>}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
