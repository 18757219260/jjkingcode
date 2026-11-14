import { afterEach, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import type { ToolCallItem } from '@/store/useChatStore';
import { ToolCallCard } from './ToolCallCard';

const inputs = { title: '演示成果', items: [
  { file_path: 'selection.csv', title: '选择结果', group: '结果文件', actions: ['download'] },
  { file_path: 'map.viz', title: '演示地图', group: '地图', actions: ['preview', 'download'] },
] };
const result = { version: 1, status: 'published', artifacts: [
  { index: 0, id: 'artifact-a', actions: ['download'] },
  { index: 1, id: 'artifact-b', actions: ['preview', 'download'] },
], errors: [] };
function tool(changes: Partial<ToolCallItem> = {}): ToolCallItem {
  return { name: 'PublishArtifact', tool_call_id: 'publish-1', run_id: 'run-1',
    status: 'done', inputs, result: JSON.stringify(result), ...changes };
}
afterEach(cleanup);

it('renders display-only headings and real artifact actions from a batch receipt', () => {
  render(<ToolCallCard tool={tool()} />);
  expect(screen.getByRole('heading', { name: '演示成果' })).toBeTruthy();
  for (const name of ['结果文件', '地图']) {
    expect(screen.getByRole('heading', { name }).closest('a,button')).toBeNull();
  }
  expect(screen.getByRole('link', { name: '下载：选择结果' }).getAttribute('href')).toBe('/api/artifacts/artifact-a/download');
  expect(screen.queryByRole('button', { name: '预览：选择结果' })).toBeNull();
  expect(screen.getByRole('button', { name: '预览：演示地图' })).toBeTruthy();
  expect(screen.getByRole('link', { name: '下载：演示地图' }).getAttribute('href')).toBe('/api/artifacts/artifact-b/download');
});

it('keeps successful downloads visible while explaining a partial failure', () => {
  render(<ToolCallCard tool={tool({ status: 'error', result: JSON.stringify({
    ...result, status: 'partial', artifacts: [result.artifacts[0]], errors: [{ index: 1, code: 'artifact_unavailable' }],
  }) })} />);
  expect(screen.getByRole('link', { name: '下载：选择结果' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: '预览：演示地图' })).toBeNull();
  expect(screen.queryByRole('link', { name: '下载：演示地图' })).toBeNull();
  expect(screen.getByText(/artifact_unavailable/)).toBeTruthy();
});

it('keeps malformed or uncorrelated receipts out of result actions', () => {
  for (const artifacts of [
    [{ ...result.artifacts[0], id: 'https://example.invalid' }, result.artifacts[1]],
    [{ ...result.artifacts[0], index: 5 }, result.artifacts[1]],
    [result.artifacts[0], { ...result.artifacts[1], index: 0 }],
  ]) {
    render(<ToolCallCard tool={tool({ result: JSON.stringify({ ...result, artifacts }) })} />);
    expect(screen.queryAllByRole('link')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: /预览：/ })).toBeNull();
    cleanup();
  }
});
