import { useEffect, useState } from 'react';
import type { JsonValue } from '@/generated/protocol';
import {
  SPEECH_SETTING,
  deleteSpeechCredentials,
  saveSpeechCredentials,
  speechCapabilitiesPath,
} from '@/lib/speechProtocol';
import type { SpeechCapabilities } from '@/lib/speechProtocol';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice } from '@/components/Feedback';

const hotwordLabels: Record<string, string> = {
  prompt: '提示词引导',
  vocabulary: '原生热词表',
  keywords: '关键词列表',
  none: '不支持热词',
};

export function SpeechSettings({
  sid,
  watch,
  saving,
  update,
}: {
  sid: string;
  watch: string;
  saving: boolean;
  update: (key: string, value: JsonValue) => Promise<void>;
}) {
  const query = useOwnedQuery<SpeechCapabilities>(speechCapabilitiesPath(sid), { watch });
  const [credInputs, setCredInputs] = useState<Record<string, string>>({});
  const [credSaving, setCredSaving] = useState(false);
  const [credError, setCredError] = useState<string | null>(null);
  const [confirmTarget, setConfirmTarget] = useState(false);
  const [targetNotice, setTargetNotice] = useState<string | null>(null);
  const [customText, setCustomText] = useState('');

  const backends = query.data?.backends ?? query.data?.live?.backends ?? [];
  const selectedId = query.data?.selected ?? query.data?.live?.selected ?? '';
  const active = backends.find((item) => item.id === selectedId) ?? null;
  const hotwords = query.data?.hotwords;
  const hasTargetChange = Boolean(
    active?.credential_fields?.some((field) => !field.secret && Boolean((credInputs[field.name] ?? '').trim()))
  );
  const canConfirmTarget = confirmTarget && !hasTargetChange;

  useEffect(() => {
    setCredInputs({});
    setCredError(null);
    setConfirmTarget(false);
    setTargetNotice(null);
  }, [selectedId, sid]);

  useEffect(() => {
    if (hotwords) {
      setCustomText(hotwords.custom_terms.join('\n'));
    }
  }, [hotwords?.custom_terms.join('\n')]);

  const handleSaveCredentials = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!active || credSaving) return;
    const payload: Record<string, string> = {};
    for (const [k, v] of Object.entries(credInputs)) {
      if (v.trim()) payload[k] = v.trim();
    }
    if (!Object.keys(payload).length) return;
    setCredSaving(true);
    setCredError(null);
    setTargetNotice(null);
    try {
      const updated = await saveSpeechCredentials(
        sid,
        active.id,
        payload,
        true,
        canConfirmTarget,
        canConfirmTarget ? active.target_fingerprint : undefined,
      );
      const updatedActive = updated.backends?.find((item) => item.id === active.id);
      if (canConfirmTarget && updatedActive?.cloud && updatedActive.cloud_consent_granted !== true) {
        setTargetNotice('凭据已保存，但服务目标已变更，请重新确认下方授权。');
      }
      setConfirmTarget(false);
      setCredInputs({});
      query.refresh();
    } catch (cause) {
      setCredError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setCredSaving(false);
    }
  };

  const handleClearCredentials = async () => {
    if (!active || credSaving) return;
    setCredSaving(true);
    setCredError(null);
    setTargetNotice(null);
    try {
      await deleteSpeechCredentials(sid, active.id);
      setCredInputs({});
      query.refresh();
    } catch (cause) {
      setCredError(cause instanceof Error ? cause.message : '清除失败。');
    } finally {
      setCredSaving(false);
    }
  };

  const handleImportFile = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    const text = await file.text();
    const merged = Array.from(
      new Set(
        [...customText.split(/\r?\n/), ...text.split(/\r?\n/)]
          .map((line) => line.trim())
          .filter((line) => line && !line.startsWith('#'))
      )
    );
    setCustomText(merged.join('\n'));
  };

  const parsedCustomTerms = Array.from(
    new Set(
      customText
        .split(/\r?\n/)
        .map((line) => line.replace(/[<>]/g, '').trim())
        .filter((line) => line && !line.startsWith('#'))
    )
  ).slice(0, 200);

  return (
    <div className="space-y-3">
      <ErrorNotice message={query.error ?? credError} onRetry={query.refresh} />

      <label className="grid gap-1 text-xs font-medium">
        语音引擎
        <select
          aria-label="语音引擎"
          className="h-9 rounded-md border bg-background px-2"
          disabled={!query.data || saving}
          value={selectedId || 'none'}
          onChange={(event) => {
            void update(SPEECH_SETTING, event.target.value);
          }}
        >
          {backends.map((item) => (
            <option key={item.id} value={item.id}>
              {item.label} · {item.cloud ? '云端' : '本地'}
              {item.cloud && item.verified === false ? '（未验证）' : ''}
              {item.ready ? '' : '（未就绪）'}
            </option>
          ))}
          <option value="none">不启用</option>
        </select>
      </label>

      {active && (
        <div className="rounded-lg border bg-muted/20 p-2.5 text-xs space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{active.label}</span>
            <span>· 实时：{active.supports_live !== false ? '支持' : '不支持'}</span>
            <span>· 录音文件：{active.supports_file ? '支持' : '不支持（可本地转写）'}</span>
            <span>· 热词：{hotwordLabels[active.hotword_mode ?? 'none'] ?? '未知'}</span>
            {active.cloud && active.verified === false && (
              <span className="rounded bg-amber-500/10 px-1.5 py-0.5 text-[11px] text-amber-700 dark:text-amber-400">
                实验性
              </span>
            )}
            {active.cloud && (
              <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                {active.cloud_consent_granted ? '已授权' : '未授权'}
              </span>
            )}
            {active.reused_llm_key && (
              <span className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-[11px] text-emerald-600 dark:text-emerald-400">
                已复用聊天密钥
              </span>
            )}
          </div>
          {active.cloud && active.target_endpoint && (
            <div className="text-xs text-muted-foreground break-all">
              服务地址：{active.target_endpoint}
            </div>
          )}
        </div>
      )}

      {active?.cloud && active.reuse_llm_provider && (
        <div className="rounded-lg border p-2.5 text-xs space-y-1">
          <label className="flex items-center gap-2 cursor-pointer">
            <Checkbox
              aria-label={`复用 ${active.reuse_llm_provider} 聊天密钥`}
              checked={active.reuse_llm_enabled === true}
              disabled={saving}
              onCheckedChange={(val) => {
                const prev = backends.filter((b) => b.reuse_llm_enabled).map((b) => b.id);
                const next = val === true
                  ? Array.from(new Set([...prev, active.id]))
                  : prev.filter((id) => id !== active.id);
                void update('speech_reuse_llm_keys', next);
              }}
            />
            <span>使用已保存的 {active.reuse_llm_provider} 对话密钥</span>
          </label>
          {!active.llm_key_available && (
            <p className="text-xs text-muted-foreground">
              尚未设置 {active.reuse_llm_provider} 对话密钥；请先在模型设置中保存，或在下方单独填写。
            </p>
          )}
        </div>
      )}

      {active?.cloud && active.credential_fields && active.credential_fields.length > 0 && (
        <form className="space-y-2 rounded-lg border p-3" onSubmit={(e) => void handleSaveCredentials(e)}>
          <div className="text-xs font-medium">{active.label} 密钥与参数</div>
          <div className="grid gap-2 sm:grid-cols-2">
            {active.credential_fields.map((field) => (
              <label key={field.name} className="grid gap-1 text-xs font-medium">
                <span>
                  {field.label}
                  {field.configured ? '（已配置）' : field.required ? ' *' : ''}
                </span>
                <Input
                  type={field.secret ? 'password' : 'text'}
                  autoComplete="new-password"
                  data-1p-ignore="true"
                  data-lpignore="true"
                  data-form-type="other"
                  placeholder={field.placeholder || field.default || ''}
                  value={credInputs[field.name] ?? ''}
                  onChange={(e) => setCredInputs((prev) => ({ ...prev, [field.name]: e.target.value }))}
                  className="h-8 text-xs font-mono"
                />
              </label>
            ))}
          </div>
          <label className="flex items-start gap-2 pt-1 text-xs cursor-pointer">
            <Checkbox
              aria-label="保存并授权向该云端服务发送语音"
              checked={canConfirmTarget}
              disabled={credSaving || hasTargetChange}
              onCheckedChange={(val) => setConfirmTarget(val === true)}
            />
            <span>
              允许向 {active.label} 发送语音进行识别（更换后需重新确认）
            </span>
          </label>
          {hasTargetChange && (
            <p className="text-xs text-amber-700 dark:text-amber-400">
              修改参数后，请先保存再勾选授权。
            </p>
          )}
          {targetNotice && (
            <p className="text-xs text-amber-700 dark:text-amber-400">{targetNotice}</p>
          )}
          <div className="flex flex-wrap gap-2 pt-1">
            <Button type="submit" size="sm" disabled={credSaving || !Object.values(credInputs).some((v) => v.trim())}>
              保存并启用
            </Button>
            <Button type="button" size="sm" variant="outline" disabled={credSaving} onClick={() => void handleClearCredentials()}>
              清除密钥
            </Button>
          </div>
        </form>
      )}

      {active?.cloud && active.configured && active.target_fingerprint && (
        <label className="flex items-center gap-2 rounded-lg border px-2.5 py-2 text-xs cursor-pointer">
          <Checkbox
            aria-label="允许向该服务发送音频"
            checked={active.cloud_consent_granted === true}
            disabled={saving}
            onCheckedChange={(val) => {
              void update(
                'speech_cloud_consent_target',
                val === true ? (active.target_fingerprint ?? '') : '',
              );
            }}
          />
          <span>已允许向该服务发送音频（录音时不再弹窗询问）</span>
        </label>
      )}

      {active?.reason && <p className="text-xs text-muted-foreground">{active.reason}</p>}
      {hotwords && active?.cloud && active.hotword_mode !== 'none' && (
        <div className="space-y-2.5 rounded-lg border p-3 text-xs">
          <div className="flex items-center justify-between">
            <span className="font-medium">专业热词增强</span>
            <span className="text-xs text-muted-foreground">已启用 {hotwords.effective_count} 词</span>
          </div>
          <div className="flex flex-wrap gap-3">
            {hotwords.packs.map((pack) => {
              const checked = hotwords.selected_packs.includes(pack.id);
              return (
                <label key={pack.id} className="flex items-center gap-1.5 cursor-pointer">
                  <Checkbox
                    checked={checked}
                    disabled={saving}
                    onCheckedChange={(val) => {
                      const next = val === true
                        ? Array.from(new Set([...hotwords.selected_packs, pack.id]))
                        : hotwords.selected_packs.filter((id) => id !== pack.id);
                      void update('speech_keyterm_packs', next);
                    }}
                  />
                  <span>
                    {pack.label}（{pack.count}）
                  </span>
                </label>
              );
            })}
          </div>
          <label className="grid gap-1 text-xs font-medium">
            自定义词表（每行一个，最多 200 词）
            <Textarea
              aria-label="个人热词词表"
              rows={3}
              value={customText}
              onChange={(e) => setCustomText(e.target.value)}
              placeholder="例如：尿素&#10;分蘖期&#10;叶面积指数"
              className="font-mono text-xs"
            />
          </label>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={saving}
                onClick={() => void update('speech_custom_keyterms', parsedCustomTerms)}
              >
                保存词表（{parsedCustomTerms.length}）
              </Button>
              <label className="inline-flex cursor-pointer items-center rounded-md border px-2.5 py-1 text-xs hover:bg-muted">
                导入 .txt
                <input
                  type="file"
                  accept=".txt,text/plain"
                  className="sr-only"
                  onChange={(e) => void handleImportFile(e)}
                />
              </label>
            </div>
            <label className="flex items-center gap-1.5 cursor-pointer text-xs">
              <Checkbox
                checked={hotwords.send_custom_to_cloud}
                disabled={saving}
                onCheckedChange={(val) => {
                  void update('speech_send_custom_keyterms_to_cloud', val === true);
                }}
              />
              <span>允许发送自定义热词</span>
            </label>
          </div>
          <p className="text-xs text-muted-foreground">热词用于提示识别结果，不保证全部命中。</p>
        </div>
      )}

      <p className="text-xs text-muted-foreground">
        默认使用本地识别；使用云端服务需先授权。
      </p>
    </div>
  );
}
