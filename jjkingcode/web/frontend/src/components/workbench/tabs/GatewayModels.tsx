import { useRef, useState, useEffect } from 'react';
import { useConfigStore } from '@/store/useConfigStore';
import { useChatStore } from '@/store/useChatStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ErrorNotice } from '@/components/Feedback';

export function GatewayModels({ sid, provider, onSelect }: {
  sid: string; provider: 'requesty' | 'runcrate'; onSelect: (model: string) => void;
}) {
  const catalogue = useConfigStore((s) => s.catalogues[`${sid}:${provider}`]);
  const uid = useChatStore((s) => s.userId);
  const generation = useRef(0);
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => () => { generation.current += 1; }, [sid, provider, uid]);
  const refresh = async () => {
    const current = generation.current;
    setBusy(true); setError(null);
    try { await useConfigStore.getState().refreshGateway(sid, provider); }
    catch (cause) {
      if (current === generation.current) setError(cause instanceof Error ? cause.message : '目录刷新失败。');
    } finally { if (current === generation.current) setBusy(false); }
  };
  const matches = catalogue?.models.filter((m) => m.id.toLowerCase().includes(query.toLowerCase())) ?? [];
  return <div className="space-y-2 rounded-md border p-3 text-xs">
    <p className="text-muted-foreground">固定 HTTPS 网关；点击刷新才发送已保存的凭据查询目录。目录可达不代表推理成功；缺失能力显示未知，价格需另行确认。</p>
    <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void refresh()}>
      {busy ? '正在刷新…' : '刷新网关模型与能力'}
    </Button>
    <ErrorNotice message={error} />
    {catalogue && <>
      <Input aria-label="筛选网关模型" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="筛选完整模型 ID" />
      <p>目录 {catalogue.models.length} 个模型{catalogue.cached ? '（缓存，最多5分钟）' : ''}；匹配 {matches.length} 个，最多显示200个。</p>
      <div className="max-h-52 space-y-1 overflow-auto">
        {matches.slice(0, 200).map((m) => <Button key={m.id} type="button" size="sm" variant="ghost"
          className="h-auto w-full justify-start whitespace-normal break-all text-left text-xs"
          onClick={() => onSelect(`${provider}/${m.id}`)}>
          {m.id} · 上下文 {m.context_window ?? '未知'} · 输出 {m.max_output_tokens ?? '未知'}
          {m.image_input === true ? (m.with_tools === true ? ' · 识图+工具' : ' · 仅识图') : m.image_input === false ? ' · 纯文本' : ''}
        </Button>)}
      </div>
    </>}
  </div>;
}
