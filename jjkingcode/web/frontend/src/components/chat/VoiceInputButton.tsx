import { useState } from 'react';
import type { RefObject } from 'react';
import { Mic, RefreshCw, Square } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';
import { useMediaStore } from '@/store/useMediaStore';
import type { TextSnapshot } from '@/store/useMediaStore';
import { readySpeechBackend } from '@/lib/speechProtocol';
import { Button } from '@/components/ui/button';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog';

type Consent = {
  sid: string;
  identity: number;
  navigation: number;
  backend: string;
  label: string;
  endpoint?: string;
  fingerprint?: string;
};

export function VoiceInputButton({ field }: { field: RefObject<HTMLTextAreaElement | null> }) {
  const chat = useActiveChat();
  const voice = useVoiceInputStore();
  const [consent, setConsent] = useState<Consent | null>(null);
  const [checking, setChecking] = useState(false);
  const recording = useMediaStore((state) => chat.activeSessionId ? state.sessions[chat.activeSessionId]?.recording ?? false : false);
  const active = ['preparing', 'connecting', 'listening', 'stopping'].includes(voice.phase);
  const matches = (value: Pick<Consent, 'sid' | 'identity' | 'navigation'>) => {
    const state = useChatStore.getState();
    return state.identityVersion === value.identity && state.navigationVersion === value.navigation && state.activeSessionId === value.sid;
  };
  const shown = consent && matches(consent) ? consent : null;

  const before = (): TextSnapshot => ({
    value: field.current?.value ?? chat.draft,
    start: field.current?.selectionStart ?? chat.draft.length,
    end: field.current?.selectionEnd ?? chat.draft.length,
    direction: field.current?.selectionDirection ?? 'none', scrollTop: field.current?.scrollTop ?? 0,
  });
  const report = (cause: unknown) => useVoiceInputStore.setState({ phase: 'error',
    error: cause instanceof Error ? cause.message : '无法开启语音输入。' });
  const checkVoice = async () => {
    setChecking(true);
    const identity = useChatStore.getState().identityVersion;
    let context: Pick<Consent, 'sid' | 'identity' | 'navigation'> | undefined;
    try {
      const sid = await chat.ensureSession();
      const state = useChatStore.getState();
      if (state.identityVersion !== identity || state.activeSessionId !== sid) return;
      context = { sid, identity, navigation: state.navigationVersion };
      const target = await readySpeechBackend(sid, 'live');
      if (!matches(context)) return;
      if (target.cloud) {
        if (!target.target_fingerprint) throw new Error('云端语音未配置好，请检查语音设置。');
        if (target.cloud_consent_granted === true) {
          await useVoiceInputStore.getState().start(context.sid, before(), target.id, target.target_fingerprint);
        } else {
          setConsent({ ...context, backend: target.id, label: target.label,
            endpoint: target.target_endpoint, fingerprint: target.target_fingerprint });
        }
      } else {
        await useVoiceInputStore.getState().start(context.sid, before(), target.id);
      }
    } catch (cause) {
      if (context ? matches(context) : useChatStore.getState().identityVersion === identity) report(cause);
    } finally { setChecking(false); }
  };

  const listening = voice.phase === 'listening';
  const stopping = voice.phase === 'stopping';
  const canStop = listening || voice.buffering;
  const label = listening ? '停止语音' : voice.buffering ? '停止收音'
    : stopping ? '结束中…' : checking ? '准备中…' : active ? '取消语音' : '语音输入';

  return <>
    <Button
      id="voice-input-btn" type="button" size="icon-sm"
      className={`size-7 @sm:size-8 shrink-0 rounded-full ${!listening && !active ? 'text-muted-foreground hover:bg-muted/70 hover:text-foreground' : ''}`}
      variant={listening ? 'destructive' : active ? 'secondary' : 'ghost'} aria-pressed={active}
      aria-label={label} title={label}
      disabled={recording || checking || stopping}
      onClick={() => {
        if (canStop) void voice.stop().catch(() => {});
        else if (active) voice.cancel();
        else void checkVoice();
      }}>
      {canStop ? <Square className="size-3.5 fill-current" /> : checking || active ? <RefreshCw className="size-4 animate-spin" /> : <Mic className="size-4" />}
    </Button>
    <AlertDialog open={shown !== null} onOpenChange={(open) => { if (!open) setConsent(null); }}>
      <AlertDialogContent>
        <AlertDialogHeader><AlertDialogTitle>开启语音输入？</AlertDialogTitle>
          <AlertDialogDescription>
            麦克风音频将发送到 {shown?.label}
            {shown?.endpoint ? `（${shown.endpoint}）` : ''}
            ，可能产生费用。
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter><AlertDialogCancel>取消</AlertDialogCancel>
          <AlertDialogAction onClick={() => {
            setConsent(null);
            if (!shown?.fingerprint || !matches(shown)) return;
            const fingerprint = shown.fingerprint;
            setChecking(true);
            void (async () => {
              try {
                await useConfigStore.getState().updateConfig(shown.sid, 'speech_cloud_consent_target', fingerprint);
                if (matches(shown)) await useVoiceInputStore.getState().start(shown.sid, before(), shown.backend, fingerprint);
              } catch (cause) {
                if (matches(shown)) report(cause);
              } finally {
                setChecking(false);
              }
            })();
          }}>同意并开启</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </>;
}
