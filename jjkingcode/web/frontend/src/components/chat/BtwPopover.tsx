import { useState } from 'react';
import { Check, Copy, Loader2, MessageCircleQuestion, X } from 'lucide-react';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { MarkdownContent } from './MarkdownContent';

export function BtwPopover() {
  const btw = useWorkbenchStore((s) => s.btw);
  const closeBtw = useWorkbenchStore((s) => s.closeBtw);
  const [copied, setCopied] = useState(false);

  if (!btw.open) return null;

  const copyAnswer = async () => {
    if (!btw.answer) return;
    try {
      await navigator.clipboard.writeText(btw.answer);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-label="轻量侧问回复"
      className="mx-auto mb-2 w-full max-w-3xl px-2.5 sm:px-5"
    >
      <div className="rounded-xl border border-seal/35 bg-card/98 p-3.5 shadow-[0_8px_24px_-12px_rgba(25,24,21,0.22)]">
        <div className="flex items-start justify-between gap-2 border-b border-border/60 pb-2">
          <div className="flex min-w-0 items-center gap-2 text-xs">
            <MessageCircleQuestion className="size-4 shrink-0 text-seal" />
            <span className="shrink-0 font-semibold text-foreground">侧问 /btw</span>
            <span className="truncate text-muted-foreground" title={btw.question}>
              {btw.question}
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {btw.answer && (
              <Button
                type="button"
                size="icon-xs"
                variant="ghost"
                aria-label="复制侧问回答"
                onClick={() => void copyAnswer()}
              >
                {copied ? <Check className="size-3.5 text-agri" /> : <Copy className="size-3.5" />}
              </Button>
            )}
            <Button
              type="button"
              size="icon-xs"
              variant="ghost"
              aria-label="关闭侧问"
              onClick={closeBtw}
            >
              <X className="size-3.5" />
            </Button>
          </div>
        </div>
        <div className="mt-2.5 max-h-60 overflow-y-auto text-sm">
          {btw.loading ? (
            <div className="flex items-center gap-2 py-2 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin text-seal" />
              <span>正在基于当前对话快照快速回答（不写入主历史）…</span>
            </div>
          ) : btw.error ? (
            <p className="text-xs text-destructive">{btw.error}</p>
          ) : (
            <MarkdownContent content={btw.answer || '（无回复内容）'} />
          )}
        </div>
        <div className="mt-2 flex items-center justify-between border-t border-border/50 pt-1.5 text-[11px] text-muted-foreground">
          <span>临时问答，不计入主对话上下文</span>
          {btw.model && <span className="font-mono">{btw.model}</span>}
        </div>
      </div>
    </div>
  );
}
