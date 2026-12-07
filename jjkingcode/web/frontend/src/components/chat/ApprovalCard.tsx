import { useState } from 'react';
import { ShieldAlert } from 'lucide-react';
import type { PendingPermission } from '@/store/useChatStore';
import { useActiveChat } from '@/store/useChatStore';
import { Button } from '@/components/ui/button';
import { ErrorNotice } from '@/components/Feedback';

export function ApprovalCard({ permission, onRespond }: {
  permission: PendingPermission;
  onRespond: (requestId: string, granted: boolean) => Promise<void>;
}) {
  const { ready, approvalSubmitting } = useActiveChat();
  const [error, setError] = useState<string | null>(null);
  const submitted = approvalSubmitting === permission.request_id;
  const respond = async (granted: boolean) => {
    setError(null);
    try { await onRespond(permission.request_id, granted); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '操作未确认，请重试。'); }
  };
  return <section className="approval-card my-3 space-y-3 rounded-xl border border-border border-l-3 border-l-seal bg-card p-4 shadow-[0_2px_10px_-4px_rgba(25,24,21,0.08)]" role="region" aria-label="需要你的确认" data-request-id={permission.request_id}>
    <h3 className="flex items-center gap-2 font-serif text-base font-bold tracking-tight"><ShieldAlert className="size-4 text-seal" />需要你的确认</h3>
    <p className="text-sm text-muted-foreground">仅本次生效，拒绝后不会执行。</p>
    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/80 bg-background/80 p-3.5 font-sans text-sm leading-relaxed">{permission.description}</pre>
    <ErrorNotice message={error} />
    <div className="flex flex-wrap items-center gap-2"><Button className="allow seal-btn min-h-9 px-5" disabled={!ready || submitted} onClick={() => { void respond(true); }}>确认</Button><Button variant="outline" className="deny min-h-9 px-5" disabled={!ready || submitted} onClick={() => { void respond(false); }}>拒绝</Button>
      {submitted && <span role="status" className="text-sm text-muted-foreground">处理中…</span>}</div>
  </section>;
}
