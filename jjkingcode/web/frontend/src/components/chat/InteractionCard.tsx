import { useEffect, useId, useState, type ReactNode } from 'react';
import { AlertCircle, Check, MessageSquare, RefreshCw, Send, X } from 'lucide-react';
import type { InteractionResponse, InteractionView } from '@/generated/protocol';
import type { InputDraft, InteractionReply } from '@/store/chatReducer';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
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

type Field = NonNullable<InteractionView['form']>['fields'][number];

const tile = 'group/tile flex min-h-10 cursor-pointer items-start gap-2.5 rounded-lg border border-border/85 bg-background/65 px-3 py-2 text-sm transition-[border-color,background-color,box-shadow] duration-150 hover:border-foreground/30 hover:bg-secondary/45 has-[:checked]:border-seal/70 has-[:checked]:bg-seal/[0.045] has-[:checked]:shadow-[inset_0_0_0_1px_color-mix(in_oklab,var(--seal)_18%,transparent)] has-[:focus-visible]:ring-[3px] has-[:focus-visible]:ring-seal/14 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-50';

function fieldHint(field: Field, text: string): string | null {
  if (field.type === 'number' && (field.minimum !== null || field.maximum !== null)) {
    return `${field.integer ? '整数' : '数值'} · ${
      field.minimum !== null && field.maximum !== null
        ? `${field.minimum}–${field.maximum}`
        : field.minimum !== null
          ? `≥ ${field.minimum}`
          : `≤ ${field.maximum}`
    }`;
  }
  if ((field.type === 'text' || field.type === 'textarea') && field.max_length !== null) {
    return `${text.length}/${field.max_length}`;
  }
  return null;
}

function StatusBanner({ tone, children }: { tone: 'muted' | 'warn'; children: string }) {
  const Icon = tone === 'warn' ? AlertCircle : X;
  return (
    <div
      role="status"
      className="mx-4 mb-4 flex items-center gap-2 rounded-lg border border-border/70 bg-muted/55 px-3 py-2 text-sm text-muted-foreground"
    >
      <Icon className="size-4 shrink-0" aria-hidden="true" />
      <span>{children}</span>
    </div>
  );
}

function OptionText({ label, description, labelClassName }: {
  label: string;
  description?: string;
  labelClassName?: string;
}) {
  const desc = description?.trim();
  return (
    <span className="min-w-0 flex-1 space-y-0.5">
      <span className={`block break-words leading-snug ${labelClassName ?? ''}`}>{label}</span>
      {desc && (
        <span className="block break-words text-xs leading-relaxed text-muted-foreground">
          {desc}
        </span>
      )}
    </span>
  );
}

function formatSubmittedEntries(interaction: InteractionView): Array<{ label: string; display: string }> {
  const values = interaction.values;
  if (!values || typeof values !== 'object') return [];
  const formatVal = (raw: unknown, options?: Array<{ label: string; value: string }>) => {
    if (typeof raw === 'boolean') return raw ? '是' : '否';
    if (Array.isArray(raw)) {
      if (!raw.length) return '无';
      const byValue = options?.length ? new Map(options.map((o) => [o.value, o.label])) : null;
      return raw.map((v) => byValue?.get(String(v)) ?? String(v)).join('、');
    }
    const key = String(raw);
    return options?.find((o) => o.value === key)?.label ?? key;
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
      const validValues = new Set(field.options.map((option) => option.value));
      if (!Array.isArray(raw) || raw.some((value) => typeof value !== 'string' || !validValues.has(value))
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
  const active = pending && !expired && !!form;
  const notice = error ?? (pending ? reply?.error ?? null : null);
  const tone = interaction.status === 'submitted' ? 'agri' : active ? undefined : 'muted';
  const deadline = new Date(interaction.expires_at * 1000);
  const remainingMs = deadline.getTime() - Date.now();
  const showDeadline = Number.isFinite(remainingMs) && remainingMs > 0 && remainingMs < 30 * 86400000;
  const deadlineText = remainingMs < 86400000
    ? deadline.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    : deadline.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' });
  const HeaderIcon = interaction.status === 'submitted' ? Check : MessageSquare;
  const trimmedTitle = interaction.title.trim();
  const trimmedQuestion = interaction.question.trim();
  const showQuestion = Boolean(trimmedQuestion && trimmedQuestion !== trimmedTitle);
  const formDescription = form?.description?.trim() ?? '';
  const showFormDescription = Boolean(
    formDescription && formDescription !== trimmedQuestion && formDescription !== trimmedTitle,
  );
  const isSingleInline = Boolean(form && form.fields.length === 1 && form.fields[0].name === 'answer');

  return (
    <section
      className="ink-card my-1"
      data-tone={tone}
      data-user-interaction={interaction.interaction_id}
    >
      <header className="flex gap-3 px-4 pt-4 pb-3">
        <span
          className={`mt-0.5 grid size-8 shrink-0 place-items-center rounded-full ${
            interaction.status === 'submitted'
              ? 'bg-agri/12 text-agri'
              : active
                ? 'bg-seal/10 text-seal'
                : 'bg-muted text-muted-foreground'
          }`}
          aria-hidden="true"
        >
          <HeaderIcon className="size-4" />
        </span>
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-serif text-[15.5px] font-bold tracking-tight text-foreground">
              {interaction.title}
            </h3>
            {active ? (
              <span className="rounded-full border border-seal/25 bg-seal/[0.07] px-2 py-px text-[11px] font-medium leading-4 text-seal">
                待你填写
              </span>
            ) : (
              <span
                role="status"
                className={`rounded-full border px-2 py-px text-[11px] font-medium leading-4 ${
                  interaction.status === 'submitted'
                    ? 'border-agri/30 bg-agri/10 text-agri'
                    : 'border-border bg-muted text-muted-foreground'
                }`}
              >
                {interaction.status !== 'pending' ? labels[interaction.status] : expired ? '已过期' : '已失效'}
              </span>
            )}
          </div>
          {showQuestion && (
            <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">
              {interaction.question}
            </p>
          )}
        </div>
      </header>

      {interaction.status !== 'pending' ? (
        submittedEntries.length > 0 && (
          <div className="px-4 pb-4">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 rounded-lg border border-border/75 bg-background/70 px-3.5 py-2.5 text-xs">
              {submittedEntries.map((entry) => (
                <div key={entry.label} className="contents">
                  <dt className="text-muted-foreground">{entry.label}</dt>
                  <dd className="break-words font-medium text-foreground">{entry.display}</dd>
                </div>
              ))}
            </dl>
          </div>
        )
      ) : expired ? (
        <StatusBanner tone="warn">表单已过期，请重新发起。</StatusBanner>
      ) : form ? (
        <form
          className="border-t border-dashed border-border/80"
          onSubmit={(event) => {
            event.preventDefault();
            if (!disabled) void work(async () => onRespond('submit', typedValues(form, draft)));
          }}
        >
          <div className="space-y-4 px-4 py-4">
            {showFormDescription && (
              <p className="whitespace-pre-wrap break-words rounded-lg bg-secondary/45 px-3 py-2 text-xs leading-relaxed text-muted-foreground">
                {form.description}
              </p>
            )}
            <fieldset disabled={disabled} className="min-w-0 space-y-4">
              {form.fields.map((field) => {
                const id = `${prefix}-${field.name}`;
                const value = fieldValue(field, draft);
                const text = String(value);
                const common = { id, 'aria-label': field.label, required: field.required };
                const hint = fieldHint(field, text);

                if (field.type === 'multiselect') {
                  const selected = Array.isArray(value) ? value : [];
                  const selectedSet = new Set(selected);
                  const minimum = Math.max(field.min_selected ?? 0, field.required ? 1 : 0);
                  const maximum = field.max_selected ?? field.options.length;
                  const validCount = selected.length >= minimum && selected.length <= maximum;
                  const hasMultiDesc = field.options.some((option) => Boolean(option.description?.trim()));
                  const compact = !hasMultiDesc && field.options.every((option) => option.label.length <= 16);
                  return (
                    <fieldset key={field.name} className="min-w-0 space-y-2.5" aria-label={field.label}>
                      <div className="flex flex-wrap items-baseline justify-between gap-2">
                        <legend className="text-sm font-medium text-foreground">
                          {field.label}
                        </legend>
                        <span className="flex shrink-0 items-center gap-1.5 text-[11px]">
                          <span
                            role="status"
                            className={`rounded-full px-2 py-px font-medium tabular-nums ${
                              validCount
                                ? 'bg-agri/10 text-agri'
                                : 'bg-muted text-muted-foreground'
                            }`}
                          >
                            已选择 {selected.length} 项，范围 {minimum}–{maximum} 项。
                          </span>
                          {field.required && (
                            <span aria-hidden="true" className="rounded bg-seal/10 px-1.5 py-px font-medium text-seal">
                              必填
                            </span>
                          )}
                        </span>
                      </div>
                      <div className={`grid gap-2 ${compact && field.options.length > 1 ? 'sm:grid-cols-2' : ''}`}>
                        {field.options.map((option, index) => {
                          const checked = selectedSet.has(option.value);
                          return (
                            <label key={option.value} htmlFor={`${id}-${index}`} className={tile}>
                              <input
                                id={`${id}-${index}`}
                                type="checkbox"
                                className="mt-0.5 shrink-0"
                                checked={checked}
                                disabled={!checked && selected.length >= maximum}
                                onChange={(event) =>
                                  onChange(
                                    field.name,
                                    event.target.checked
                                      ? [...selected, option.value]
                                      : selected.filter((item) => item !== option.value),
                                  )
                                }
                              />
                              <OptionText label={option.label} description={option.description} />
                            </label>
                          );
                        })}
                      </div>
                    </fieldset>
                  );
                }

                if (field.type === 'checkbox') {
                  return (
                    <label key={field.name} className={`${tile} items-center`} htmlFor={id}>
                      <input
                        id={id}
                        type="checkbox"
                        checked={value === true}
                        onChange={(event) => onChange(field.name, event.target.checked)}
                      />
                      <span className="min-w-0 flex-1 break-words font-medium">{field.label}</span>
                    </label>
                  );
                }

                const choices = field.options.filter((option) => option.value !== '');
                const hasDescriptions = choices.some((option) => Boolean(option.description?.trim()));
                const compact = !hasDescriptions && choices.every((option) => option.label.length <= 14);
                const hideHeading = isSingleInline || (form.fields.length === 1 && field.label.trim() === trimmedQuestion);
                const heading = hideHeading ? null : (
                  <div className="flex items-baseline justify-between gap-3">
                    {field.type === 'radio' && !field.allow_custom ? (
                      <span className="text-sm font-medium text-foreground">{field.label}</span>
                    ) : (
                      <label htmlFor={id} className="text-sm font-medium text-foreground">
                        {field.label}
                      </label>
                    )}
                    <span className="flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground">
                      {hint && <span className="tabular-nums">{hint}</span>}
                      {field.required && (
                        <span aria-hidden="true" className="rounded bg-seal/10 px-1.5 py-px font-medium text-seal">
                          必填
                        </span>
                      )}
                    </span>
                  </div>
                );

                let control: ReactNode;
                if (field.type === 'textarea') {
                  control = (
                    <Textarea
                      {...common}
                      className="bg-background/70"
                      rows={3}
                      value={text}
                      minLength={field.min_length ?? undefined}
                      maxLength={field.max_length ?? undefined}
                      onChange={(event) => onChange(field.name, event.target.value)}
                    />
                  );
                } else if (field.type === 'select' && !field.allow_custom) {
                  const selectedOption = choices.find((option) => option.value === text);
                  control = (
                    <>
                      <Select
                        value={selectedOption ? text : ''}
                        disabled={disabled}
                        required={field.required}
                        name={field.name}
                        onValueChange={(next) => onChange(field.name, next)}
                      >
                        <SelectTrigger id={id} aria-label={field.label} className="h-10 w-full min-w-0 bg-background/70">
                          <SelectValue placeholder="请选择…" />
                        </SelectTrigger>
                        <SelectContent position="popper" sideOffset={6}>
                          {choices.map((option) => (
                            <SelectItem
                              key={option.value}
                              value={option.value}
                              title={option.description?.trim() || undefined}
                            >
                              {option.label}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      {selectedOption?.description?.trim() && (
                        <p className="text-xs leading-relaxed text-muted-foreground">
                          {selectedOption.description}
                        </p>
                      )}
                    </>
                  );
                } else if (field.type === 'radio' && !field.allow_custom) {
                  control = (
                    <div
                      role="radiogroup"
                      aria-label={field.label}
                      className={`grid gap-2 ${compact && choices.length > 1 ? 'sm:grid-cols-2' : ''}`}
                    >
                      {choices.map((option) => (
                        <label key={option.value} className={`${tile} ${hasDescriptions ? 'items-start' : 'items-center'}`}>
                          <input
                            type="radio"
                            name={id}
                            value={option.value}
                            className={hasDescriptions ? 'mt-0.5 shrink-0' : 'shrink-0'}
                            checked={text === option.value}
                            required={field.required}
                            onChange={() => onChange(field.name, option.value)}
                          />
                          <OptionText
                            label={option.label}
                            description={option.description}
                            labelClassName={hasDescriptions ? 'font-medium text-foreground' : undefined}
                          />
                        </label>
                      ))}
                    </div>
                  );
                } else {
                  const optionCards = field.allow_custom && choices.length > 0 && hasDescriptions ? (
                    <div className="grid gap-2" aria-label={`${field.label}建议`}>
                      {choices.map((option) => {
                        const chosen = text === option.value;
                        return (
                          <button
                            key={option.value}
                            type="button"
                            aria-pressed={chosen}
                            onClick={() => onChange(field.name, option.value)}
                            className={`flex w-full items-start justify-between gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors duration-150 cursor-pointer disabled:cursor-not-allowed disabled:opacity-55 ${
                              chosen
                                ? 'border-seal/70 bg-seal/[0.06] text-foreground'
                                : 'border-border/80 bg-background/70 text-foreground hover:border-foreground/30 hover:bg-secondary/45'
                            }`}
                          >
                            <OptionText
                              label={option.label}
                              description={option.description}
                              labelClassName={`text-sm font-medium ${chosen ? 'text-seal' : 'text-foreground'}`}
                            />
                            <span
                              aria-hidden="true"
                              className={`mt-0.5 grid size-4 shrink-0 place-items-center rounded-full border ${
                                chosen ? 'border-seal bg-seal text-primary-foreground' : 'border-border'
                              }`}
                            >
                              {chosen && <Check className="size-3" />}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ) : null;
                  control = (
                    <>
                      {optionCards}
                      <Input
                        {...common}
                        className="h-10 bg-background/70"
                        type={field.type === 'number' ? 'number' : field.type === 'date' ? 'date' : 'text'}
                        value={text}
                        min={field.minimum ?? undefined}
                        max={field.maximum ?? undefined}
                        step={field.type === 'number' ? (field.integer ? 1 : 'any') : undefined}
                        minLength={field.min_length ?? undefined}
                        maxLength={field.max_length ?? undefined}
                        placeholder={
                          field.allow_custom && choices.length
                            ? (hasDescriptions ? '或直接输入其他回答…' : '可直接输入，或点选下方建议')
                            : undefined
                        }
                        onChange={(event) => onChange(field.name, event.target.value)}
                      />
                      {field.allow_custom && choices.length > 0 && !hasDescriptions && (
                        <div className="flex flex-wrap gap-1.5 pt-0.5" aria-label={`${field.label}建议`}>
                          {choices.map((option) => {
                            const chosen = text === option.value;
                            return (
                              <button
                                key={option.value}
                                type="button"
                                aria-pressed={chosen}
                                onClick={() => onChange(field.name, option.value)}
                                className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs transition-colors duration-150 cursor-pointer disabled:cursor-not-allowed disabled:opacity-55 ${
                                  chosen
                                    ? 'border-seal/70 bg-seal/10 font-medium text-seal'
                                    : 'border-border bg-background/70 text-muted-foreground hover:border-foreground/35 hover:bg-secondary/60 hover:text-foreground'
                                }`}
                              >
                                {chosen && <Check className="size-3 shrink-0" aria-hidden="true" />}
                                <span>{option.label}</span>
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </>
                  );
                }

                return (
                  <div key={field.name} className="grid min-w-0 gap-2">
                    {heading}
                    {control}
                  </div>
                );
              })}
            </fieldset>

            {unknown && (
              <div className="space-y-2.5 rounded-lg border border-dashed border-ochre/45 bg-ochre/[0.06] p-3 text-sm">
                <p className="flex items-start gap-2 text-foreground">
                  <AlertCircle className="mt-0.5 size-4 shrink-0 text-ochre" aria-hidden="true" />
                  <span>提交未确认，内容已保留，请重试。</span>
                </p>
                <div className="flex flex-wrap gap-2 pl-6">
                  <Button type="button" size="sm" variant="outline" onClick={() => { void work(onCheck); }}>
                    检查状态
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() => { void work(() => onRespond(reply.attempt?.action ?? 'submit')); }}
                  >
                    <RefreshCw className="size-3.5" />
                    重试
                  </Button>
                </div>
              </div>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border/75 bg-muted/35 px-4 py-3">
            <span className="text-[11px] text-muted-foreground tabular-nums">
              {showDeadline ? `有效至 ${deadlineText}` : ''}
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant="ghost"
                className="text-muted-foreground hover:text-foreground"
                disabled={disabled}
                onClick={() => { void work(() => onRespond('cancel')); }}
              >
                取消
              </Button>
              <Button type="submit" className="ink-primary-btn min-w-24 px-5" disabled={disabled}>
                {reply?.delivery === 'submitting' ? (
                  '提交中…'
                ) : (
                  <>
                    <Send className="size-3.5" aria-hidden="true" />
                    {form.submit_label ?? '提交'}
                  </>
                )}
              </Button>
            </div>
          </div>
        </form>
      ) : (
        <StatusBanner tone="warn">表单已失效，请刷新页面。</StatusBanner>
      )}

      {notice && (
        <div className="px-4 pb-4">
          <ErrorNotice message={notice} />
        </div>
      )}
    </section>
  );
}
