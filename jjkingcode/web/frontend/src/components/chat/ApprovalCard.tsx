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
    catch (cause) { setError(cause instanceof Error ? cause.message : '审批未确认，请同步状态。'); }
  };
  return <section className="approval-card my-3 space-y-3 rounded-xl border border-primary/50 bg-accent/25 p-4" role="region" aria-label="需要你的确认" data-request-id={permission.request_id}>
    <h3 className="flex items-center gap-2 text-sm font-semibold"><ShieldAlert className="size-4 text-primary" />需要你的确认</h3>
    <p className="text-xs text-muted-foreground">回应仅作用于此请求；拒绝或超时不会执行。不会因为自动批准模式而跳过农事正式提交确认。</p>
    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-lg border bg-card p-3 font-sans text-sm leading-relaxed">{permission.description}</pre>
    <ErrorNotice message={error} />
    <div className="flex flex-wrap items-center gap-2"><Button className="allow min-h-10" disabled={!ready || submitted} onClick={() => { void respond(true); }}>确认</Button><Button variant="outline" className="deny min-h-10" disabled={!ready || submitted} onClick={() => { void respond(false); }}>拒绝</Button>
      {submitted && <span role="status" className="text-xs text-muted-foreground">回应已发送，等待服务端确认…</span>}</div>
  </section>;
}
