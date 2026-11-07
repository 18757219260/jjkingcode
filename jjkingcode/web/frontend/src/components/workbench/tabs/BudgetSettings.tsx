import { useEffect, useState } from 'react';
import { useConfigStore, type SafeConfig } from '@/store/useConfigStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ErrorNotice } from '@/components/Feedback';

function number(value: string, integer = false): number | null {
  if (!value.trim()) return null;
  const result = Number(value);
  if (!Number.isFinite(result) || result < 0 || (integer && !Number.isInteger(result))) {
    throw new Error('请输入有限非负数；Token、次数和模型限制须为整数。');
  }
  return result;
}

export function BudgetSettings({ sid, config }: { sid: string; config: SafeConfig }) {
  const [requests, setRequests] = useState('50');
  const [tokens, setTokens] = useState('');
  const [cost, setCost] = useState('');
  const [inputPrice, setInputPrice] = useState('');
  const [outputPrice, setOutputPrice] = useState('');
  const [context, setContext] = useState('');
  const [output, setOutput] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const model = config.model ?? '';
  useEffect(() => {
    setRequests(String(config.max_model_requests_per_run ?? 50));
    setTokens(String(config.session_token_budget ?? ''));
    setCost(String(config.session_cost_budget ?? ''));
    setInputPrice(String(config.model_pricing?.[model]?.input ?? ''));
    setOutputPrice(String(config.model_pricing?.[model]?.output ?? ''));
    setContext(String(config.model_limits?.[model]?.context_window ?? ''));
    setOutput(String(config.model_limits?.[model]?.max_output_tokens ?? ''));
  }, [config, model]);
  const save = async (work: () => Promise<void>) => {
    setBusy(true); setError(null);
    try { await work(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '预算配置保存失败。'); }
    finally { setBusy(false); }
  };
  const update = useConfigStore.getState().updateConfig;
  const usage = config.budget;
  return <section className="space-y-3 rounded-xl border bg-card p-4 text-xs">
    <h4 className="text-sm font-semibold">模型运行预算</h4>
    <p className="text-muted-foreground">仅保护 LLM 请求。次数包括重试、Skill、压缩和辅助模型；Token／美元为空或0表示不限。美元为应用侧估算，不是供应商账单硬上限，不含语音、地图或其他工具费用。</p>
    {usage?.available === false ? <ErrorNotice message={usage.error} /> : usage && <div className="space-y-1">
      <p>会话已计入 {usage.session_tokens.toLocaleString()} Token（含预留 {usage.reserved_tokens.toLocaleString()}）。</p>
      <p>估算费用：{usage.session_cost === null ? '未知' : `$${usage.session_cost.toFixed(6)}`}；进行中／待核实请求 {usage.unresolved_requests} 个；本任务尝试 {usage.run_requests}/{usage.max_requests} 次。</p>
      <p>清空历史或重启不会清零；断流或缺少 usage 时保留预留，不自动重播。</p>
    </div>}
    <form className="space-y-3" onSubmit={(e) => {
      e.preventDefault();
      void save(async () => {
        const cap = number(requests, true);
        const tokenLimit = number(tokens, true), costLimit = number(cost);
        if (cap === null || cap < 1 || cap > 500) throw new Error('每任务请求上限须为1–500。');
        await update(sid, 'max_model_requests_per_run', cap);
        await update(sid, 'session_token_budget', tokenLimit);
        await update(sid, 'session_cost_budget', costLimit);
      });
    }}>
      <label className="grid gap-1">每任务模型请求上限<Input type="number" min="1" max="500" step="1" value={requests} onChange={(e) => setRequests(e.target.value)} /></label>
      <label className="grid gap-1">会话 Token 限额<Input type="number" min="0" step="1" value={tokens} onChange={(e) => setTokens(e.target.value)} /></label>
      <label className="grid gap-1">会话美元估算限额<Input type="number" min="0" step="any" value={cost} onChange={(e) => setCost(e.target.value)} /></label>
      <Button type="submit" size="sm" disabled={busy}>保存运行预算</Button>
      <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void useConfigStore.getState().fetchConfig(sid)}>刷新用量</Button>
    </form>
    <details>
      <summary className="cursor-pointer font-medium">当前完整模型的估算单价与显式限制</summary>
      <p className="my-2 break-all">{model || '尚未选择模型'}。仅绑定此完整 ID；目录未提供的能力保持未知，以下为用户声明，非供应商验证。</p>
      <form className="space-y-2" onSubmit={(e) => {
        e.preventDefault();
        void save(async () => {
          if (!model) throw new Error('请先选择模型。');
          const inp = number(inputPrice), out = number(outputPrice);
          const ctx = number(context, true), maximum = number(output, true);
          if ((inp === null) !== (out === null) || (ctx === null) !== (maximum === null)) throw new Error('单价或模型限制需要成对填写，或成对清空。');
          if (ctx !== null && (ctx < 1 || maximum! < 1 || maximum! > ctx)) throw new Error('模型输出上限须为正数，且不能大于上下文限制。');
          const prices = { ...config.model_pricing }, limits = { ...config.model_limits };
          if (inp === null) delete prices[model]; else prices[model] = { input: inp, output: out! };
          if (ctx === null) delete limits[model]; else limits[model] = { context_window: ctx, max_output_tokens: maximum! };
          await update(sid, 'model_pricing', prices);
          await update(sid, 'model_limits', limits);
        });
      }}>
        <label className="grid gap-1">输入单价（USD／百万 Token）<Input type="number" min="0" step="any" value={inputPrice} onChange={(e) => setInputPrice(e.target.value)} placeholder="未知；不按0计算" /></label>
        <label className="grid gap-1">输出单价（USD／百万 Token）<Input type="number" min="0" step="any" value={outputPrice} onChange={(e) => setOutputPrice(e.target.value)} placeholder="未知；不按0计算" /></label>
        <label className="grid gap-1">模型上下文限制<Input type="number" min="1" step="1" value={context} onChange={(e) => setContext(e.target.value)} /></label>
        <label className="grid gap-1">模型最大输出 Token<Input type="number" min="1" step="1" value={output} onChange={(e) => setOutput(e.target.value)} /></label>
        <Button type="submit" size="sm" disabled={busy}>保存当前模型估算与限制</Button>
      </form>
    </details>
    <ErrorNotice message={error} />
  </section>;
}
