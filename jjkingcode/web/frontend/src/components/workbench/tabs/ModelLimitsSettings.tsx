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
    <div className="space-y-3 text-xs">
      <form
        className="flex items-end gap-2"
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
        <label className="grid flex-1 gap-1.5 text-xs font-medium text-foreground">
          单次任务请求上限
          <Input
            type="number"
            min="1"
            max="500"
            step="1"
            value={requests}
            onChange={(e) => setRequests(e.target.value)}
            className="h-9 text-xs"
          />
        </label>
        <Button type="submit" size="sm" variant="outline" disabled={busy} className="h-9">
          保存请求上限
        </Button>
      </form>
      <details className="group border-t pt-2.5">
        <summary className="cursor-pointer font-medium text-muted-foreground hover:text-foreground select-none">
          上下文与输出长度限制
        </summary>
        <form
          className="mt-2 space-y-2"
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
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="grid gap-1">
              上下文上限
              <Input
                type="number"
                min="1"
                step="1"
                value={context}
                onChange={(e) => setContext(e.target.value)}
                className="h-8 text-xs"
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
                className="h-8 text-xs"
              />
            </label>
          </div>
          <Button type="submit" size="sm" variant="outline" disabled={busy}>
            保存模型限制
          </Button>
        </form>
      </details>
      <ErrorNotice message={error} />
    </div>
  );
}
