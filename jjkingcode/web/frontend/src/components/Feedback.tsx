import type { ReactNode } from 'react';
import { AlertCircle, LoaderCircle, X } from 'lucide-react';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';

export function ErrorNotice({ message, onRetry, onClose }: { message?: string | null; onRetry?: () => void; onClose?: () => void }) {
  if (!message) return null;
  return <Alert variant="destructive" role="alert"><AlertCircle />
    <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
      <span>{message}</span>
      <div className="flex items-center gap-1">
        {onRetry && <Button size="sm" variant="outline" onClick={onRetry}>重试</Button>}
        {onClose && <Button size="icon-xs" variant="ghost" aria-label="关闭提示" onClick={onClose}><X className="size-3.5" /></Button>}
      </div>
    </AlertDescription></Alert>;
}
export function Loading({ text = '正在读取…' }: { text?: string }) {
  return <div role="status" className="flex items-center gap-2 p-4 text-sm text-muted-foreground"><LoaderCircle className="size-4 animate-spin" />{text}</div>;
}
export function EmptyState({ children }: { children: ReactNode }) {
  return <div className="rounded-lg border border-dashed p-6 text-center text-sm leading-relaxed text-muted-foreground">{children}</div>;
}
export function display(value: unknown): string {
  return value === null || value === undefined ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value);
}
export const statusNames: Record<string, string> = {
  queued: '排队中', running: '运行中', waiting_approval: '待确认', stopping: '正在停止',
  completed: '已完成', failed: '失败', cancelled: '已取消', interrupted: '已中断', idle: '就绪', connecting: '正在连接',
};
export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
