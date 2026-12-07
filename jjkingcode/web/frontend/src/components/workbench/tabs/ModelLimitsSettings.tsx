import { useEffect, useState } from 'react';
import { useConfigStore, type SafeConfig } from '@/store/useConfigStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ErrorNotice } from '@/components/Feedback';

function integer(value: string): number | null {
  if (!value.trim()) return null;
  const result = Number(value);
  if (!Number.isFinite(result) || !Number.isInteger(result) || result < 0) {
    throw new Error('请输入非负整数。');
  }
  return result;
}

export function ModelLimitsSettings({ sid, config }: { sid: string; config: SafeConfig }) {
  const [requests, setRequests] = useState('50');
  const [context, setContext] = useState('');
  const [output, setOutput] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const model = config.model ?? '';

  useEffect(() => {
    setRequests(String(config.max_model_requests_per_run ?? 50));
    setContext(String(config.model_limits?.[model]?.context_window ?? ''));
    setOutput(String(config.model_limits?.[model]?.max_output_tokens ?? ''));
  }, [config, model]);

  const save = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setBusy(false);
    }
  };

  const update = useConfigStore.getState().updateConfig;

  return (
    <section className="space-y-3 rounded-xl border border-border/80 bg-background/55 p-4 text-xs">
      <h4 className="text-sm font-semibold">模型请求限制</h4>
      <p className="text-muted-foreground">
        限制单次任务最多调用模型的次数（避免反复尝试），并可调整当前模型的上下文与输出长度。
      </p>
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          void save(async () => {
            const cap = integer(requests);
            if (cap === null || cap < 1 || cap > 500) {
              throw new Error('请输入 1–500 之间的整数。');
            }
            await update(sid, 'max_model_requests_per_run', cap);
          });
        }}
      >
        <label className="grid gap-1">
          单次任务请求上限
          <Input
            type="number"
            min="1"
            max="500"
            step="1"
            value={requests}
            onChange={(e) => setRequests(e.target.value)}
          />
        </label>
        <Button type="submit" size="sm" disabled={busy}>
          保存请求上限
        </Button>
      </form>
      <details>
        <summary className="cursor-pointer font-medium">上下文与输出长度限制</summary>
        <p className="my-2 break-all text-muted-foreground">
          为当前模型（{model || '未选择'}）设置上下文与输出长度上限。
        </p>
        <form
          className="space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            void save(async () => {
              if (!model) throw new Error('请先选择模型。');
              const ctx = integer(context);
              const maximum = integer(output);
              if ((ctx === null) !== (maximum === null)) {
                throw new Error('上下文和输出上限需同时填写或同时留空。');
              }
              if (ctx !== null && (ctx < 1 || maximum! < 1 || maximum! > ctx)) {
                throw new Error('输出上限须为正整数，且不能超过上下文上限。');
              }
              const limits = { ...config.model_limits };
              if (ctx === null) {
                delete limits[model];
              } else {
                limits[model] = { context_window: ctx, max_output_tokens: maximum! };
              }
              await update(sid, 'model_limits', limits);
            });
          }}
        >
          <label className="grid gap-1">
            上下文上限
            <Input
              type="number"
              min="1"
              step="1"
              value={context}
              onChange={(e) => setContext(e.target.value)}
            />
          </label>
          <label className="grid gap-1">
            最大输出长度
            <Input
              type="number"
              min="1"
              step="1"
              value={output}
              onChange={(e) => setOutput(e.target.value)}
            />
          </label>
          <Button type="submit" size="sm" disabled={busy}>
            保存模型限制
          </Button>
        </form>
      </details>
      <ErrorNotice message={error} />
    </section>
  );
}
