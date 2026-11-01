import { useState } from 'react';
import { RefreshCw, Sprout } from 'lucide-react';
import type { JsonValue } from '@/generated/protocol';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { Button } from '@/components/ui/button';
import { Select, SelectTrigger, SelectContent, SelectItem, SelectValue } from '@/components/ui/select';
import { EmptyState, ErrorNotice, Loading, display } from '@/components/Feedback';

interface Context {
  plots: Array<{ id: string; name: string; area_mu: number | null }>;
  seasons: Array<{ id: string; plot_id: string; label: string; crop_type: string; version: number }>;
}
interface RecordItem {
  id: string; created_at: string; context?: Record<string, JsonValue>;
  events?: Array<Record<string, JsonValue>>; field_meta?: Record<string, JsonValue>;
}
const cropNames: Record<string, string> = { rice: '水稻', wheat: '小麦', winter_wheat: '冬小麦', spring_wheat: '春小麦' };
const eventNames: Record<string, string> = { fertilization: '施肥', irrigation: '灌排', protection: '植保', observation: '巡田', tillage: '整地', phenology: '生育期', harvest: '收获', cost: '费用', sale: '销售' };
const stateNames: Record<string, string> = { unknown: '含未知项', unrecorded: '含未记录项', not_implemented: '含未实施项' };
function object(value: JsonValue | undefined): Record<string, JsonValue> {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, JsonValue> : {};
}
function measurementText(value: JsonValue | undefined): string {
  const amount = object(value);
  if (!Object.keys(amount).length) return display(value ?? '未记录');
  const text = typeof amount.raw === 'string' ? amount.raw : `${display(amount.value)} ${display(amount.unit ?? '单位未知')}`;
  const basis = amount.basis === 'per_mu' ? '每亩' : amount.basis === 'total' ? '总量' : '数量基准未知';
  return `${text}（${basis}）`;
}

function eventStates(meta: Record<string, JsonValue>): Map<string, string[]> {
  const states = new Map<string, Set<string>>();
  Object.entries(meta).forEach(([path, value]) => {
    const match = /^events\[("(?:[^"\\]|\\.)*")\](?:\.|$)/.exec(path);
    if (!match) return;
    let id: string;
    try { id = JSON.parse(match[1]); } catch { return; }
    const labels = states.get(id) ?? new Set<string>();
    const label = stateNames[String(object(value).state)];
    if (label) labels.add(label);
    states.set(id, labels);
  });
  return new Map([...states].map(([id, labels]) => [id, [...labels]]));
}

export function AgriTab() {
  const chat = useActiveChat();
  const [plot, setPlot] = useState('all');
  const [season, setSeason] = useState('all');
  const [detail, setDetail] = useState<string | null>(null);
  const context = useOwnedQuery<Context>('/api/agri/context', { watch: chat.resourceVersion });
  const params = new URLSearchParams();
  if (plot !== 'all') params.set('plot_id', plot);
  if (season !== 'all') params.set('season_id', season);
  const records = useOwnedQuery<{ records: RecordItem[] }>(`/api/agri/records?${params}`, { watch: chat.resourceVersion });
  const recordDetail = useOwnedQuery<Record<string, JsonValue>>(detail ? `/api/agri/records/${encodeURIComponent(detail)}` : null);
  const events = new Map<string, { value: Record<string, JsonValue>; context: Record<string, JsonValue>; states: string[] }>();
  [...(records.data?.records ?? [])].reverse().forEach((record) => {
    const states = eventStates(record.field_meta ?? {});
    (record.events ?? []).forEach((event) => {
      if (typeof event.event_id !== 'string' || !event.event_id.trim()) return;
      const id = event.event_id;
      events.set(id, { value: event, context: record.context ?? {}, states: states.get(id) ?? events.get(id)?.states ?? [] });
    });
    states.forEach((labels, id) => {
      const entry = events.get(id);
      if (entry) entry.states = labels;
    });
  });
  return <section className="space-y-4 p-4" aria-label="农事数据工作区">
    <div className="flex items-center justify-between"><h2 className="font-semibold">农事记录与时间轴</h2><Button size="icon" variant="ghost" aria-label="刷新农事数据" onClick={() => { context.refresh(); records.refresh(); }}><RefreshCw /></Button></div>
    <p className="text-xs leading-relaxed text-muted-foreground">这里展示已确认保存的记录，包括尚未明确地块或作季的待归属记录。上传、转写、校对、发布工件都不能代替确认保存；补充或纠错请在聊天中说明。</p>
    <Button variant="outline" onClick={async () => { const sid = await chat.ensureSession(); if (useChatStore.getState().activeSessionId === sid) { chat.setGuide(true); useWorkbenchStore.getState().setMobileView('chat'); requestAnimationFrame(() => document.getElementById('prompt-input')?.focus()); } }}><Sprout />去聊天记农事</Button>
    <ErrorNotice message={records.error ?? context.error ?? recordDetail.error} onRetry={records.refresh} />
    <div className="grid gap-2 sm:grid-cols-2"><Select value={plot} onValueChange={(value) => { setPlot(value); setSeason('all'); }}><SelectTrigger aria-label="筛选地块"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">全部地块</SelectItem>{context.data?.plots.map((item) => <SelectItem key={item.id} value={item.id}>{item.name}</SelectItem>)}</SelectContent></Select>
      <Select value={season} onValueChange={setSeason}><SelectTrigger aria-label="筛选作季"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">全部作季</SelectItem>{context.data?.seasons.filter((item) => plot === 'all' || item.plot_id === plot).map((item) => <SelectItem key={item.id} value={item.id}>{item.label}</SelectItem>)}</SelectContent></Select></div>
    {records.loading && !records.data && <Loading />}
    {records.data?.records.length === 0 && <EmptyState>尚无正式记录。请在聊天中描述农事，核对 Skill 预览并确认后再查看。</EmptyState>}
    <details className="rounded-lg border p-3"><summary className="cursor-pointer text-sm font-medium">地块与作季</summary><div className="mt-2 space-y-2 text-xs">{context.data?.plots.map((item) => <p key={item.id}>{item.name} · 面积 {item.area_mu ?? '未记录'} 亩</p>)}{context.data?.seasons.map((item) => <p key={item.id}>{item.label} · {cropNames[item.crop_type] ?? item.crop_type} · 版本 {item.version}</p>)}</div></details>
    {!!events.size && <div className="overflow-x-auto rounded-lg border"><table className="w-full text-xs"><caption className="p-2 text-left font-semibold">按实际操作日期，未知日期单列</caption><thead><tr className="bg-muted"><th className="p-2 text-left">日期／地块</th><th className="p-2 text-left">操作与内容</th><th className="p-2 text-left">用量／金额（保留原单位）</th></tr></thead><tbody>{[...events.entries()].sort(([, left], [, right]) => String(left.value.date ?? '9999').localeCompare(String(right.value.date ?? '9999'))).map(([id, entry]) => {
      const event = entry.value;
      const quantity = event.quantity ?? event.water_quantity ?? event.dosage ?? event.amount ?? event.reported_revenue ?? event.unit_price;
      return <tr key={id} className="border-t"><td className="p-2 align-top">{display(event.date ?? event.date_raw ?? '日期未知')}<span className="mt-1 block text-muted-foreground">{display(entry.context.plot_name ?? '待归属地块')}／{display(entry.context.season_label ?? '待归属作季')}</span></td><td className="p-2 align-top">{eventNames[String(event.category)] ?? display(event.category)}<span className="block">{display(event.fertilizer_name ?? event.pesticide_name ?? event.operation ?? event.observation ?? event.stage ?? event.cost_category ?? event.notes)}</span>{entry.states.join(' · ')}</td><td className="p-2 align-top">{measurementText(quantity)}</td></tr>;
    })}</tbody></table></div>}
    {records.data?.records.map((record) => <article key={record.id} className="space-y-2 rounded-lg border bg-card p-3"><h3 className="text-sm font-semibold">{display(record.context?.plot_name ?? '农事档案')} · {display(record.context?.season_label)}</h3><p className="break-all text-xs text-muted-foreground">{record.created_at} · {record.id}</p><div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" onClick={() => setDetail(detail === record.id ? null : record.id)}>查看详情</Button><Button asChild size="sm" variant="outline"><a href={`/api/agri/records/${encodeURIComponent(record.id)}/export`} download>导出标准 JSON</a></Button></div>{detail === record.id && <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-xs">{recordDetail.data ? JSON.stringify(recordDetail.data, null, 2) : '正在读取…'}</pre>}</article>)}
  </section>;
}
