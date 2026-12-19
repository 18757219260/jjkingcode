import { useEffect, useState } from 'react';
import { Plus, RefreshCw, Trash2 } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { clearSlashCommandCache } from '@/components/chat/SlashCommandMenu';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ErrorNotice, Loading } from '@/components/Feedback';

interface PluginItem {
  name: string;
  scope: string;
  source: string;
  is_git?: boolean;
  enabled: boolean;
  version: string;
  description: string;
  tools: string[];
  skills: string[];
}

export function PluginSettingsPanel() {
  const [plugins, setPlugins] = useState<PluginItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [installing, setInstalling] = useState(false);
  const [identifier, setIdentifier] = useState('');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<{ plugins: PluginItem[] }>('/api/platform/plugins');
      setPlugins(data.plugins ?? []);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法加载插件列表。');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const act = async (op: () => Promise<{ message?: string }>) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await op();
      clearSlashCommandCache();
      if (res?.message) setNotice(res.message);
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '插件操作失败。');
    } finally {
      setBusy(false);
    }
  };

  const handleInstall = async (event: React.FormEvent) => {
    event.preventDefault();
    const target = identifier.trim();
    if (!target) return;
    await act(async () => {
      const res = await apiRequest<{ message: string }>('/api/platform/plugins/install', {
        method: 'POST',
        body: JSON.stringify({ identifier: target }),
      });
      setIdentifier('');
      setInstalling(false);
      return res;
    });
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/80 pb-3.5">
        <h3 className="font-serif text-lg font-bold tracking-tight text-foreground">插件</h3>
        <div className="flex items-center gap-2">
          {plugins.some((p) => p.enabled) && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              className="h-8 text-xs shadow-none cursor-pointer"
              onClick={() => void act(() => apiRequest('/api/platform/plugins/disable-all', { method: 'POST', body: '{}' }))}
            >
              全部停用
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            disabled={busy}
            className="h-8 gap-1 text-xs cursor-pointer"
            onClick={() => { setInstalling((v) => !v); setError(null); }}
          >
            <Plus className="size-3.5" />
            安装
          </Button>
        </div>
      </div>

      <ErrorNotice message={error} />
      {notice && <p className="text-xs font-medium text-agri">{notice}</p>}

      {installing && (
        <form onSubmit={(e) => void handleInstall(e)} className="flex flex-wrap items-center gap-2 rounded-xl bg-muted/35 p-3.5">
          <Input
            value={identifier}
            onChange={(e) => setIdentifier(e.target.value)}
            maxLength={512}
            aria-label="插件来源"
            placeholder="owner/repo、Git 地址 或 本地插件目录"
            className="h-9 min-w-[200px] flex-1 bg-card font-mono text-xs"
          />
          <Button type="submit" size="sm" disabled={busy || !identifier.trim()} className="h-9 px-3.5 text-xs cursor-pointer">
            确认安装
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setInstalling(false)} className="h-9 text-xs cursor-pointer">
            取消
          </Button>
        </form>
      )}

      {loading ? (
        <Loading text="正在读取插件…" />
      ) : plugins.length === 0 ? (
        <p className="py-10 text-center text-xs text-muted-foreground">
          暂未安装插件，点击右上角「安装」填入 Git 地址或本地插件目录。
        </p>
      ) : (
        <ul className="divide-y divide-border/70">
          {plugins.map((p) => (
            <li key={`${p.scope}:${p.name}`} className="group py-3.5 first:pt-1">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    <span
                      className={`inline-block size-2 shrink-0 rounded-full ${
                        p.enabled ? 'bg-agri' : 'bg-muted-foreground/35'
                      }`}
                    />
                    <span className="font-mono text-sm font-semibold text-foreground">{p.name}</span>
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {[p.version ? `v${p.version}` : '', p.enabled ? '已启用' : '已停用'].filter(Boolean).join(' · ')}
                    </span>
                  </div>
                  {p.description && <p className="text-[13px] leading-relaxed text-muted-foreground">{p.description}</p>}
                  {((p.tools ?? []).length > 0 || (p.skills ?? []).length > 0) && (
                    <p className="text-xs text-muted-foreground/85">
                      {[
                        (p.tools ?? []).length > 0 ? `工具：${p.tools.join('、')}` : '',
                        (p.skills ?? []).length > 0 ? `技能：${p.skills.join('、')}` : '',
                      ].filter(Boolean).join(' · ')}
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
                    onClick={() =>
                      void act(() =>
                        apiRequest(`/api/platform/plugins/${encodeURIComponent(p.name)}/${p.enabled ? 'disable' : 'enable'}`, {
                          method: 'POST',
                          body: '{}',
                        }),
                      )
                    }
                  >
                    {p.enabled ? '停用' : '启用'}
                  </Button>
                  {p.is_git && (
                    <Button
                      type="button"
                      size="icon-sm"
                      variant="ghost"
                      title="拉取更新"
                      aria-label={`更新插件 ${p.name}`}
                      disabled={busy}
                      className="size-7 cursor-pointer"
                      onClick={() =>
                        void act(() =>
                          apiRequest(`/api/platform/plugins/${encodeURIComponent(p.name)}/update`, {
                            method: 'POST',
                            body: '{}',
                          }),
                        )
                      }
                    >
                      <RefreshCw className="size-3.5" />
                    </Button>
                  )}
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    title="卸载插件"
                    aria-label={`卸载插件 ${p.name}`}
                    disabled={busy}
                    className="size-7 hover:text-destructive cursor-pointer"
                    onClick={() =>
                      void act(() =>
                        apiRequest(`/api/platform/plugins/${encodeURIComponent(p.name)}`, { method: 'DELETE' }),
                      )
                    }
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
