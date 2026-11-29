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
  const [customText, setCustomText] = useState('');

  const backends = query.data?.backends ?? query.data?.live?.backends ?? [];
  const selectedId = query.data?.selected ?? query.data?.live?.selected ?? '';
  const active = backends.find((item) => item.id === selectedId) ?? null;
  const hotwords = query.data?.hotwords;

  useEffect(() => {
    setCredInputs({});
    setCredError(null);
    setConfirmTarget(false);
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
    try {
      await saveSpeechCredentials(sid, active.id, payload, true, confirmTarget,
        confirmTarget ? active.target_fingerprint : undefined);
      setConfirmTarget(false);
      setCredInputs({});
      query.refresh();
    } catch (cause) {
      setCredError(cause instanceof Error ? cause.message : '语音凭据保存失败。');
    } finally {
      setCredSaving(false);
    }
  };

  const handleClearCredentials = async () => {
    if (!active || credSaving) return;
    setCredSaving(true);
    setCredError(null);
    try {
      await deleteSpeechCredentials(sid, active.id);
      setCredInputs({});
      query.refresh();
    } catch (cause) {
      setCredError(cause instanceof Error ? cause.message : '清除语音凭据失败。');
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
        语音引擎（麦克风与录音统一入口）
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
              {item.cloud && item.verified === false ? '（未联调）' : ''}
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
            <span>· 录音文件：{active.supports_file ? '支持' : '不支持（可使用本地转写）'}</span>
            <span>· 热词：{hotwordLabels[active.hotword_mode ?? 'none'] ?? '未知'}</span>
            {active.cloud && active.verified === false && (
              <span className="rounded bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-700 dark:text-amber-400">
                仅协议接入·未联调
              </span>
            )}
            {active.cloud && (
              <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {active.cloud_consent_granted ? '已确认外发' : '未确认外发'}
              </span>
            )}
            {active.reused_llm_key && (
              <span className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-600 dark:text-emerald-400">
                已复用聊天密钥
              </span>
            )}
          </div>
          {active.cloud && active.target_endpoint && (
            <div className="text-[11px] text-muted-foreground break-all">
              外发目标：{active.target_endpoint}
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
            <span>复用已保存的 {active.reuse_llm_provider} 聊天密钥作为此语音引擎凭据</span>
          </label>
          {!active.llm_key_available && (
            <p className="text-[11px] text-muted-foreground">
              当前尚未配置 {active.reuse_llm_provider} 聊天密钥；勾选后需同时在模型连接中保存对应 Key 或单独填写下方凭据。
            </p>
          )}
        </div>
      )}

      {active?.cloud && active.credential_fields && active.credential_fields.length > 0 && (
        <form className="space-y-2 rounded-lg border p-3" onSubmit={(e) => void handleSaveCredentials(e)}>
          <div className="text-xs font-medium">{active.label} 凭据与模型参数</div>
          <div className="grid gap-2 sm:grid-cols-2">
            {active.credential_fields.map((field) => (
              <label key={field.name} className="grid gap-1 text-[11px] font-medium">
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
          <label className="flex items-start gap-2 pt-1 text-[11px] cursor-pointer">
            <Checkbox
              aria-label="保存时确认当前云端语音外发目标"
              checked={confirmTarget}
              disabled={credSaving}
              onCheckedChange={(val) => setConfirmTarget(val === true)}
            />
            <span>
              确认将麦克风音频外发至 {active.label}
              {active.target_endpoint ? `（${active.target_endpoint}）` : ''}
              （变更供应商、端点或模型后需重新确认）
            </span>
          </label>
          <div className="flex flex-wrap gap-2 pt-1">
            <Button type="submit" size="sm" disabled={credSaving || !Object.values(credInputs).some((v) => v.trim())}>
              保存并启用
            </Button>
            <Button type="button" size="sm" variant="outline" disabled={credSaving} onClick={() => void handleClearCredentials()}>
              清除引擎凭据
            </Button>
          </div>
        </form>
      )}

      {active?.cloud && active.configured && active.target_fingerprint && (
        <label className="flex items-center gap-2 rounded-lg border px-2.5 py-2 text-xs cursor-pointer">
          <Checkbox
            aria-label="已确认向当前目标外发音频"
            checked={active.cloud_consent_granted === true}
            disabled={saving}
            onCheckedChange={(val) => {
              void update(
                'speech_cloud_consent_target',
                val === true ? (active.target_fingerprint ?? '') : '',
              );
            }}
          />
          <span>已确认向当前目标外发音频（点击麦克风时不再重复弹窗）</span>
        </label>
      )}

      {active?.reason && <p className="text-xs text-muted-foreground">{active.reason}</p>}
      {hotwords && active?.cloud && active.hotword_mode !== 'none' && (
        <div className="space-y-2.5 rounded-lg border p-3 text-xs">
          <div className="flex items-center justify-between">
            <span className="font-medium">专业热词增强</span>
            <span className="text-[11px] text-muted-foreground">待传入：{hotwords.effective_count} 词</span>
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
          <label className="grid gap-1 text-[11px] font-medium">
            个人词表（一行一词，自动去重，上限 200 词）
            <Textarea
              aria-label="个人热词词表"
              rows={3}
              value={customText}
              onChange={(e) => setCustomText(e.target.value)}
              placeholder="例如：南粳46&#10;Sentinel-2&#10;WOFOST"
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
                保存个人词表（{parsedCustomTerms.length}）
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
            <label className="flex items-center gap-1.5 cursor-pointer text-[11px]">
              <Checkbox
                checked={hotwords.send_custom_to_cloud}
                disabled={saving}
                onCheckedChange={(val) => {
                  void update('speech_send_custom_keyterms_to_cloud', val === true);
                }}
              />
              <span>允许个人热词随云端语音发送</span>
            </label>
          </div>
          <p className="text-[11px] text-muted-foreground">热词是云端识别提示，不保证命中。</p>
        </div>
      )}

      <p className="text-xs text-muted-foreground">
        未配置云语音时默认使用本地语音；热词仅适用于支持的云端引擎。配置聊天密钥不会自动启用云端语音。首次启用云端目标或变更供应商/端点/模型后需确认一次。
      </p>
    </div>
  );
}
