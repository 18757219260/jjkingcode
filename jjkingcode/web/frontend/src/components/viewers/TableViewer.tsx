import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '@/components/ui/button';
import { display } from '@/components/Feedback';

export function TableViewer({ columns, rows, pageSize = 100, initialPage = 0, onPageChange, renderCell }: {
  columns: string[]; rows: unknown[][]; pageSize?: number; initialPage?: number; onPageChange?: (page: number) => void;
  renderCell?: (value: unknown, row: number, column: number) => ReactNode;
}) {
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const [page, setPage] = useState(() => Math.max(0, Math.min(initialPage, pages - 1)));
  const change = useRef(onPageChange); change.current = onPageChange;
  useEffect(() => { change.current?.(page); }, [page]);
  useEffect(() => setPage((value) => Math.min(value, pages - 1)), [pages]);
  return <section className="space-y-2"><div className="overflow-x-auto rounded-lg border"><table className="w-full border-collapse text-left text-xs">
    <thead className="bg-muted/60"><tr>{columns.map((name, index) => <th key={index} scope="col" className="whitespace-nowrap border-b px-3 py-2 font-medium">{name}</th>)}</tr></thead>
    <tbody>{rows.slice(page * pageSize, (page + 1) * pageSize).map((row, index) => <tr key={page * pageSize + index} className="border-b last:border-0">{row.map((value, column) => <td key={column} className="max-w-xs break-words px-3 py-2 align-top tabular-nums">{renderCell ? renderCell(value, page * pageSize + index + 1, column) : display(value)}</td>)}</tr>)}</tbody>
  </table></div><div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"><span>{rows.length ? `${page * pageSize + 1}–${Math.min(rows.length, (page + 1) * pageSize)} / ${rows.length} 行` : '暂无数据'}</span><div className="flex gap-2"><Button variant="outline" size="sm" disabled={!page} onClick={() => setPage(page - 1)}>上一页</Button><Button variant="outline" size="sm" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>下一页</Button></div></div></section>;
}
