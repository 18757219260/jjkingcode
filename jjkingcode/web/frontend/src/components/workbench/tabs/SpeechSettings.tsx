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
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice } from '@/components/Feedback';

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
  const [selectedModel, setSelectedModel] = useState('');
  const [credSaving, setCredSaving] = useState(false);
  const [credError, setCredError] = useState<string | null>(null);
  const [customText, setCustomText] = useState('');

  const backends = query.data?.backends ?? query.data?.live?.backends ?? [];
  const selectedId = query.data?.selected ?? query.data?.live?.selected ?? '';
  const active = backends.find((item) => item.id === selectedId) ?? null;
  const hotwords = query.data?.hotwords;
  const localFileEngine = query.data?.local_file_engine;
  const localFileLabel = localFileEngine === 'sensevoice'
    ? 'SenseVoiceSmall int8'
    : localFileEngine === 'xasr'
      ? 'X-ASR'
      : '未就绪';

  const modelOptions = active?.model_options?.length
    ? Array.from(new Set([...(active.active_model ? [active.active_model] : []), ...active.model_options]))
    : [];
  const currentSavedModel = active?.active_model || active?.model_options?.[0] || '';

  useEffect(() => {
    setCredInputs({});
    setCredError(null);
  }, [selectedId, sid]);

  useEffect(() => {
    setSelectedModel(active?.active_model || active?.model_options?.[0] || '');
  }, [active?.id, active?.active_model, sid]);

  useEffect(() => {
    if (hotwords) {
      setCustomText(hotwords.custom_terms.join('\n'));
    }
  }, [hotwords?.custom_terms.join('\n')]);

  const modelChanged = Boolean(active?.model_field && selectedModel && selectedModel !== currentSavedModel);
  const hasTypedCred = Object.values(credInputs).some((v) => v.trim().length > 0);

  const handleSaveCredentials = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!active || credSaving) return;
    const payload: Record<string, string> = {};
    for (const [k, v] of Object.entries(credInputs)) {
      if (v.trim()) payload[k] = v.trim();
    }
    if (active.model_field && selectedModel && (modelChanged || Object.keys(payload).length > 0)) {
      if (modelChanged) {
        payload[active.model_field] = selectedModel;
      }
    }
    if (!Object.keys(payload).length) return;
    setCredSaving(true);
    setCredError(null);
    try {
      await saveSpeechCredentials(
        sid,
        active.id,
        payload,
        true,
        true,
        active.target_fingerprint,
      );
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

  const fields = active?.credential_fields ?? [];
  const requiredFields = fields.filter((f) => f.required);
  const primaryFields = requiredFields.length > 0 ? requiredFields : fields.slice(0, 1);

  return (
    <div className="space-y-3">
      <ErrorNotice message={query.error ?? credError} onRetry={query.refresh} />

      <div className={`grid gap-3 ${active?.cloud && modelOptions.length > 0 ? 'sm:grid-cols-2' : ''}`}>
        <div className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
          <span>供应商</span>
          <Select
            disabled={!query.data || saving}
            value={selectedId || 'none'}
            onValueChange={(value) => {
              void update(SPEECH_SETTING, value);
            }}
          >
            <SelectTrigger aria-label="语音引擎" className="h-9 w-full min-w-0 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {backends.map((item) => (
                <SelectItem key={item.id} value={item.id}>
                  {item.cloud
                    ? `${item.label}${item.configured ? ' · 已配置' : ''}`
                    : `${item.label}${item.ready ? '' : '（未就绪）'}`}
                </SelectItem>
              ))}
              <SelectItem value="none">不启用</SelectItem>
            </SelectContent>
          </Select>
        </div>

        {active?.cloud && modelOptions.length > 0 && (
          <div className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
            <span>模型</span>
            <Select
              disabled={!query.data || saving || credSaving}
              value={selectedModel || modelOptions[0]}
              onValueChange={(value) => setSelectedModel(value)}
            >
              <SelectTrigger aria-label="语音模型" className="h-9 w-full min-w-0 font-mono text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {modelOptions.map((modelId) => (
                  <SelectItem key={modelId} value={modelId} className="font-mono text-xs">
                    {modelId}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
      </div>

      {active && !active.cloud && (
        <div className="text-xs text-muted-foreground">
          录音文件：{localFileLabel} · 实时：X-ASR
        </div>
      )}

      {active?.cloud && active.reuse_llm_provider && (active.llm_key_available || active.reuse_llm_enabled) && (
        <label className="flex items-center gap-2 text-xs cursor-pointer">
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
      )}

      {active?.cloud && primaryFields.length > 0 && (
        <form className="space-y-3" onSubmit={(e) => void handleSaveCredentials(e)}>
          <div className={`grid gap-3 ${primaryFields.length > 1 ? 'sm:grid-cols-2' : ''}`}>
            {primaryFields.map((field) => (
              <label key={field.name} className="grid min-w-0 gap-1.5 text-xs font-medium text-foreground">
                <span>
                  {field.label.replace(/（与 OAuth 二选一）/g, '')}
                  {field.configured ? '（已配置，留空保持不变）' : field.required ? ' *' : ''}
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
                  className="h-9 text-xs font-mono"
                />
              </label>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2 pt-0.5">
            <Button
              type="submit"
              size="sm"
              className="h-8 text-xs"
              disabled={credSaving || (!hasTypedCred && !(active.configured && modelChanged))}
            >
              保存并启用
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-8 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
              disabled={credSaving}
              onClick={() => void handleClearCredentials()}
            >
              清除密钥
            </Button>
          </div>
        </form>
      )}

      {active?.reason && <p className="text-xs text-muted-foreground">{active.reason}</p>}
      {hotwords && active?.cloud && active.hotword_mode !== 'none' && (
        <details className="rounded-lg border px-3 py-2 text-xs">
          <summary className="flex cursor-pointer items-center justify-between font-medium select-none">
            <span>自定义热词</span>
            <span className="font-normal text-muted-foreground">
              {parsedCustomTerms.length > 0 ? `${parsedCustomTerms.length} 词` : '可选'}
            </span>
          </summary>
          <div className="mt-2 space-y-2">
            <Textarea
              aria-label="个人热词词表"
              rows={3}
              value={customText}
              onChange={(e) => setCustomText(e.target.value)}
              placeholder="例如：南粳46&#10;尿素&#10;分蘖期"
              className="font-mono text-xs"
            />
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
          </div>
        </details>
      )}
    </div>
  );
}
