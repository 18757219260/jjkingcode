import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import type { JsonValue } from '@/generated/protocol';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { AgriTab } from './AgriTab';

const query = vi.hoisted(() => ({ records: [] as Array<Record<string, unknown>> }));
vi.mock('@/lib/useOwnedQuery', () => ({ useOwnedQuery: (url: string | null) => ({
  data: url === '/api/agri/context' ? { plots: [], seasons: [] }
    : url?.startsWith('/api/agri/records?') ? { records: query.records } : undefined,
  error: null, loading: false, refresh: vi.fn(),
}) }));

beforeEach(() => {
  query.records = [];
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});
afterEach(() => { useChatStore.getState().bindUser(null); });

function record(id: string, events: Array<Record<string, JsonValue>>, meta: Record<string, JsonValue>) {
  return { id, created_at: '2026-05-16', context: { plot_name: '东田', season_label: '2026' }, events, field_meta: meta };
}
function quantityPath(id: string) { return `events[${JSON.stringify(id)}].quantity`; }
function event(id: string, name: string) { return { event_id: id, category: 'fertilization', fertilizer_name: name }; }


describe('agri event field states', () => {
  it('renders state labels for escaped stable event identifiers', () => {
    const id = '田间.1 "记录"\\[]';
    query.records = [record('r1', [event(id, '尿素')], { [quantityPath(id)]: { state: 'unknown' } })];
    render(<AgriTab />);
    const row = screen.getByText('尿素').closest('tr')!;
    expect(within(row).getByText(/含未知项/)).toBeTruthy();
  });

  it('keeps field states with their event when display order changes', () => {
    query.records = [record('r1', [event('second', '复合肥'), event('first', '尿素')], {
      [quantityPath('first')]: { state: 'unknown' },
    })];
    render(<AgriTab />);
    expect(within(screen.getByText('尿素').closest('tr')!).getByText(/含未知项/)).toBeTruthy();
    expect(within(screen.getByText('复合肥').closest('tr')!).queryByText(/含未知项/)).toBeNull();
  });

  it('updates event labels from a later metadata-only record', () => {
    query.records = [
      record('r2', [], { [quantityPath('first')]: { state: 'unknown' } }),
      record('r1', [event('first', '尿素')], {}),
    ];
    render(<AgriTab />);
    expect(screen.getAllByText('尿素')).toHaveLength(1);
    expect(within(screen.getByText('尿素').closest('tr')!).getByText(/含未知项/)).toBeTruthy();
  });
});
