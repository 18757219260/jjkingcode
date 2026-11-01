import { useState } from 'react';
import { LockKeyhole } from 'lucide-react';
import { useAuthStore } from '@/store/useAuthStore';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ErrorNotice } from '@/components/Feedback';

export function LoginModal() {
  const { hasUsers, login, register, error: connectionError, checkAuth } = useAuthStore();
  const [isRegister, setIsRegister] = useState(!hasUsers);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  return <main id="login-overlay" className="flex h-dvh items-center justify-center bg-muted/40 p-5">
    <section className="w-full max-w-sm space-y-5 rounded-xl border bg-card p-6 shadow-sm" aria-labelledby="login-title">
      <div className="space-y-2"><LockKeyhole className="size-8 text-primary" />
        <h1 id="login-title" className="text-xl font-semibold">农业科研 Agent 工作台</h1>
        <p className="text-sm text-muted-foreground">{isRegister ? (hasUsers ? '创建课题组账户' : '创建首个管理员账户') : '登录后继续你的会话与任务'}</p>
      </div>
      <ErrorNotice message={connectionError} onRetry={() => { void checkAuth(); }} />
      <ErrorNotice message={error} />
      <form className="space-y-4" onSubmit={async (event) => {
        event.preventDefault();
        setSubmitting(true); setError(null);
        try { await (isRegister ? register : login)(username.trim(), password); setPassword(''); }
        catch (cause) { setError(cause instanceof Error ? cause.message : '认证失败。'); }
        finally { setSubmitting(false); }
      }}>
        <label className="grid gap-2 text-sm">用户名<Input id="login-username" autoComplete="username" minLength={2} maxLength={64}
          value={username} onChange={(event) => setUsername(event.target.value)} required autoFocus /></label>
        <label className="grid gap-2 text-sm">密码<Input id="login-pwd" type="password" minLength={6}
          autoComplete={isRegister ? 'new-password' : 'current-password'} value={password}
          onChange={(event) => setPassword(event.target.value)} required /></label>
        <Button id="auth-submit-btn" type="submit" className="h-11 w-full" disabled={submitting}>
          {submitting ? '处理中…' : isRegister ? '创建账户' : '登录'}
        </Button>
      </form>
      <Button variant="link" className="h-10 px-0" onClick={() => { setIsRegister(!isRegister); setError(null); }}>
        {isRegister ? '已有账户？去登录' : '首次使用？创建账户'}
      </Button>
      <p className="text-xs leading-relaxed text-muted-foreground">仅面向本人／可信课题组。本机工具执行不是操作系统沙箱。</p>
    </section>
  </main>;
}
