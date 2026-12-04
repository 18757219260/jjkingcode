import { useEffect, useId, useState } from 'react';
import type { InteractionResponse, InteractionView } from '@/generated/protocol';
import type { InputDraft, InteractionReply } from '@/store/chatReducer';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice } from '@/components/Feedback';

type Props = {
  interaction: InteractionView;
  reply?: InteractionReply;
  busy: boolean;
  onChange: (name: string, value: InputDraft[string]) => void;
  onRespond: (action: 'submit' | 'cancel', values?: InteractionResponse['values']) => Promise<void>;
  onCheck: () => Promise<void>;
};

const labels = { submitted: '已提交', cancelled: '已取消', expired: '已过期', superseded: '已失效' };

function formatSubmittedEntries(interaction: InteractionView): Array<{ label: string; display: string }> {
  const values = interaction.values;
  if (!values || typeof values !== 'object') return [];
  const formatVal = (raw: unknown, options?: Array<{ label: string; value: string }>) => {
    if (typeof raw === 'boolean') return raw ? '是' : '否';
    if (Array.isArray(raw)) {
      return raw.length ? raw.map((v) => options?.find((o) => o.value === v)?.label ?? String(v)).join('、') : '无';
    }
    return options?.find((o) => o.value === String(raw))?.label ?? String(raw);
  };
  if (interaction.form?.fields?.length) {
    return interaction.form.fields
      .filter((field) => Object.hasOwn(values, field.name))
      .map((field) => ({ label: field.label, display: formatVal(values[field.name], field.options) }));
  }
  return Object.entries(values).map(([k, v]) => ({ label: k, display: formatVal(v) }));
}

function fieldValue(field: NonNullable<InteractionView['form']>['fields'][number], draft: InputDraft) {
  if (Object.hasOwn(draft, field.name)) return draft[field.name];
  if (field.type === 'multiselect') return Array.isArray(field.default) && field.default.every((value) => typeof value === 'string') ? field.default : [];
  if (typeof field.default === 'string' || typeof field.default === 'number' || typeof field.default === 'boolean') return field.default;
  return field.type === 'checkbox' ? false : '';
}

function typedValues(form: NonNullable<InteractionView['form']>, draft: InputDraft): InteractionResponse['values'] {
  const values: InteractionResponse['values'] = {};
  for (const field of form.fields) {
    const raw = fieldValue(field, draft);
    if (field.type === 'multiselect') {
      const minimum = Math.max(field.min_selected ?? 0, field.required ? 1 : 0);
      const maximum = field.max_selected ?? field.options.length;
      if (!Array.isArray(raw) || raw.some((value) => typeof value !== 'string' || !field.options.some((option) => option.value === value))
          || new Set(raw).size !== raw.length || raw.length < minimum || raw.length > maximum) {
        throw new Error(`${field.label}：请选择 ${minimum}–${maximum} 项。`);
      }
      values[field.name] = [...raw];
      continue;
    }
    if (field.type === 'checkbox') { values[field.name] = raw === true; continue; }
    const text = String(raw);
    if (!text && !field.required) continue;
    if (field.required && !text.trim()) throw new Error(`${field.label}：不能为空。`);
    if (field.type === 'number') {
      const number = Number(text);
      if (!text.trim() || !Number.isFinite(number) || (field.integer && !Number.isInteger(number))
          || (field.minimum !== null && number < field.minimum) || (field.maximum !== null && number > field.maximum)) {
        throw new Error(`${field.label}：请输入有效${field.integer ? '整数' : '数字'}。`);
      }
      values[field.name] = number;
    } else {
      if (field.type === 'date' && (!/^\d{4}-\d{2}-\d{2}$/.test(text) || !Number.isFinite(Date.parse(text))
          || new Date(text).toISOString().slice(0, 10) !== text)) throw new Error(`${field.label}：日期格式不对。`);
      if ((field.type === 'radio' || field.type === 'select') && !field.allow_custom && !field.options.some((option) => option.value === text)) {
        throw new Error(`${field.label}：请选择一项。`);
      }
      if ((field.min_length !== null && text.length < field.min_length) || (field.max_length !== null && text.length > field.max_length)) {
        throw new Error(`${field.label}：字数超出范围。`);
      }
      values[field.name] = text;
    }
  }
  for (const rule of form.rules) {
    const start = values[rule.start], end = values[rule.end];
    if (typeof start === 'string' && typeof end === 'string'
        && (start > end || (rule.max_days !== null && (Date.parse(end) - Date.parse(start)) / 86400000 > rule.max_days))) {
      throw new Error('开始与结束日期不合要求。');
    }
  }
  return values;
}

export function InteractionCard({ interaction, reply, busy, onChange, onRespond, onCheck }: Props) {
  const prefix = useId();
  const [error, setError] = useState<string | null>(null);
  const [expired, setExpired] = useState(interaction.expires_at * 1000 <= Date.now());
  useEffect(() => {
    const remaining = interaction.expires_at * 1000 - Date.now();
    setExpired(remaining <= 0);
    const timer = setTimeout(() => setExpired(true), Math.min(Math.max(remaining, 0), 2147483647));
    return () => clearTimeout(timer);
  }, [interaction.expires_at]);
  const work = async (callback: () => Promise<void>) => {
    setError(null);
    try { await callback(); } catch (cause) { setError(cause instanceof Error ? cause.message : '操作未完成。'); }
  };
  const pending = interaction.status === 'pending';
  const unknown = reply?.delivery === 'unknown';
  const disabled = busy || expired || reply?.delivery === 'submitting' || unknown;
  const draft = reply?.values ?? {};
  const form = interaction.form;
  const submittedEntries = interaction.status === 'submitted' ? formatSubmittedEntries(interaction) : [];
  return <section className="space-y-3 rounded-lg border bg-card p-3" data-user-interaction={interaction.interaction_id}>
    <h3 className="text-sm font-semibold">{interaction.title}</h3>
    <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{interaction.question}</p>
    {interaction.status !== 'pending' ? <div className="space-y-2">
      <p role="status" className="text-sm">{labels[interaction.status]}</p>
      {submittedEntries.length > 0 && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 rounded-md border bg-muted/30 p-2.5 text-xs">
          {submittedEntries.map((entry) => <div key={entry.label} className="contents">
            <dt className="text-muted-foreground">{entry.label}</dt>
            <dd className="break-words font-medium">{entry.display}</dd>
          </div>)}
        </dl>
      )}
    </div> : expired ? <p role="status" className="text-sm">表单已过期，请重新发起。</p> : form ? <form className="space-y-3" onSubmit={(event) => {
      event.preventDefault();
      if (!disabled) void work(async () => onRespond('submit', typedValues(form, draft)));
    }}>
      {form.description && <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{form.description}</p>}
      <fieldset disabled={disabled} className="min-w-0 space-y-3">
        {form.fields.map((field) => {
          const id = `${prefix}-${field.name}`;
          const value = fieldValue(field, draft);
          const text = String(value);
          const common = { id, 'aria-label': field.label, required: field.required };
          if (field.type === 'multiselect') {
            const selected = Array.isArray(value) ? value : [];
            const minimum = Math.max(field.min_selected ?? 0, field.required ? 1 : 0);
            const maximum = field.max_selected ?? field.options.length;
            return <fieldset key={field.name} className="min-w-0 space-y-2" aria-label={field.label}>
              <legend className="text-sm">{field.label}{field.required && <span aria-hidden="true"> *</span>}</legend>
              {field.options.map((option, index) => <label key={option.value} htmlFor={`${id}-${index}`} className="flex min-w-0 items-start gap-2 text-sm">
                <input id={`${id}-${index}`} type="checkbox" className="mt-1 shrink-0" checked={selected.includes(option.value)}
                  disabled={!selected.includes(option.value) && selected.length >= maximum}
                  onChange={(event) => onChange(field.name, event.target.checked ? [...selected, option.value] : selected.filter((item) => item !== option.value))} />
                <span className="min-w-0 break-all">{option.label}</span>
              </label>)}
              <p className="text-xs text-muted-foreground" role="status">已选择 {selected.length} 项，范围 {minimum}–{maximum} 项。</p>
            </fieldset>;
          }
          if (field.type === 'checkbox') return <label key={field.name} className="flex items-center gap-2 text-sm" htmlFor={id}>
            <input id={id} type="checkbox" checked={value === true} onChange={(event) => onChange(field.name, event.target.checked)} />{field.label}
          </label>;
          return <div key={field.name} className="grid min-w-0 gap-2 text-sm">
            <label htmlFor={id}>{field.label}{field.required && <span aria-hidden="true"> *</span>}</label>
            {field.type === 'textarea' ? <Textarea {...common} value={text} minLength={field.min_length ?? undefined} maxLength={field.max_length ?? undefined} onChange={(event) => onChange(field.name, event.target.value)} />
              : (field.type === 'select' || field.type === 'radio') && !field.allow_custom ? field.type === 'select' ? <select {...common} className="h-10 w-full min-w-0 rounded-md border bg-background px-3" value={text} onChange={(event) => onChange(field.name, event.target.value)}>
                <option value="">请选择</option>{field.options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select> : <div role="radiogroup" aria-label={field.label} className="grid gap-2">{field.options.map((option) => <label key={option.value} className="flex items-center gap-2">
                <input type="radio" name={id} value={option.value} checked={text === option.value} required={field.required} onChange={() => onChange(field.name, option.value)} />{option.label}
              </label>)}</div>
                : <><Input {...common} type={field.type === 'number' ? 'number' : field.type === 'date' ? 'date' : 'text'}
                  value={text} min={field.minimum ?? undefined} max={field.maximum ?? undefined} step={field.type === 'number' ? field.integer ? 1 : 'any' : undefined}
                  minLength={field.min_length ?? undefined} maxLength={field.max_length ?? undefined}
                  list={field.allow_custom ? `${id}-options` : undefined} onChange={(event) => onChange(field.name, event.target.value)} />
                  {field.allow_custom && <datalist id={`${id}-options`}>{field.options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}</datalist>}</>}
          </div>;
        })}
      </fieldset>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={disabled}>{reply?.delivery === 'submitting' ? '提交中…' : form.submit_label ?? '提交'}</Button>
        <Button type="button" variant="outline" disabled={disabled} onClick={() => { void work(() => onRespond('cancel')); }}>取消</Button>
      </div>
      {unknown && <div className="space-y-2 text-sm"><p>提交未确认，内容已保留，请重试。</p><div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" onClick={() => { void work(onCheck); }}>检查状态</Button>
        <Button type="button" variant="outline" disabled={busy} onClick={() => { void work(() => onRespond(reply.attempt?.action ?? 'submit')); }}>重试</Button>
      </div></div>}
    </form> : <p className="text-sm">表单已失效，请刷新页面。</p>}
    <ErrorNotice message={error ?? (pending ? reply?.error ?? null : null)} />
  </section>;
}
