import { useCallback, useEffect, useRef, useState } from 'react';
import { apiRequest } from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';

/** A response can update only the identity, conversation and path that requested it. */
export function useOwnedQuery<T>(path: string | null, options: { pollMs?: number; watch?: number | string; parse?: (value: unknown) => T } = {}) {
  const uid = useChatStore((state) => state.userId);
  const sid = useChatStore((state) => state.activeSessionId);
  const identity = useChatStore((state) => state.identityVersion);
  const navigation = useChatStore((state) => state.navigationVersion);
  const scope = `${identity}:${navigation}:${uid ?? ''}:${sid ?? ''}:${path ?? ''}`;
  const [result, setResult] = useState<{ scope: string; data?: T; error?: string; loading: boolean }>({ scope: '', loading: false });
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const epoch = useRef(0);
  const accept = useCallback((data: T) => {
    epoch.current++;
    setResult({ scope, data, loading: false });
    setRevision((value) => value + 1);
  }, [scope]);

  const optionsRef = useRef(options);
  optionsRef.current = options;

  useEffect(() => {
    const ticket = ++epoch.current;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    if (!path || uid === null) {
      setResult({ scope, loading: false });
      return;
    }
    const load = async () => {
      setResult((previous) => ({ scope, data: previous.scope === scope ? previous.data : undefined, loading: true }));
      try {
        const raw = await apiRequest<unknown>(path, { signal: controller.signal });
        const parse = optionsRef.current.parse;
        const data = parse ? parse(raw) : raw as T;
        if (!controller.signal.aborted && ticket === epoch.current) setResult({ scope, data, loading: false });
      } catch (error) {
        if (!controller.signal.aborted && ticket === epoch.current) {
          setResult((previous) => ({ ...previous, scope, loading: false,
            error: error instanceof Error ? error.message : '读取失败。' }));
        }
      } finally {
        if (!controller.signal.aborted && optionsRef.current.pollMs) timer = setTimeout(load, optionsRef.current.pollMs);
      }
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [path, uid, sid, scope, revision, options.watch, options.pollMs]);
  return result.scope === scope
    ? { ...result, refresh, accept }
    : { scope, data: undefined, error: undefined, loading: !!path && uid !== null, refresh, accept };
}
