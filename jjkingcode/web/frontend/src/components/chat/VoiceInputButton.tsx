import type { RefObject } from 'react';
import { Mic, RefreshCw, Square } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';
import { useMediaStore } from '@/store/useMediaStore';
import type { TextSnapshot } from '@/store/useMediaStore';
import { Button } from '@/components/ui/button';

export function VoiceInputButton({ field }: { field: RefObject<HTMLTextAreaElement | null> }) {
  const chat = useActiveChat();
  const voice = useVoiceInputStore();
  const recording = useMediaStore((state) => chat.activeSessionId ? state.sessions[chat.activeSessionId]?.recording ?? false : false);
  const active = ['preparing', 'connecting', 'listening', 'stopping'].includes(voice.phase);

  const before = (): TextSnapshot => ({
    value: field.current?.value ?? chat.draft,
    start: field.current?.selectionStart ?? chat.draft.length,
    end: field.current?.selectionEnd ?? chat.draft.length,
    direction: field.current?.selectionDirection ?? 'none',
    scrollTop: field.current?.scrollTop ?? 0,
  });

  const startVoice = () => {
    const identity = useChatStore.getState().identityVersion;
    void chat.ensureSession().then(async (sid) => {
      const state = useChatStore.getState();
      if (state.identityVersion !== identity || state.activeSessionId !== sid) return;
      await useVoiceInputStore.getState().start(sid, before());
    }).catch(() => {
      useVoiceInputStore.setState({ phase: 'error', error: '无法开始实时语音，请核对会话后重试。' });
    });
  };

  return (
    <Button
      id="voice-input-btn"
      type="button"
      size="icon-lg"
      className="h-12 w-12 shrink-0"
      variant={voice.phase === 'listening' ? 'destructive' : active ? 'secondary' : 'outline'}
      aria-pressed={active}
      aria-label={voice.phase === 'listening' ? '停止实时语音' : '实时语音输入'}
      title={voice.phase === 'listening' ? '停止实时语音' : voice.phase === 'stopping' ? '正在结束识别…' : active ? '取消语音连接' : '实时语音输入'}
      disabled={recording || voice.phase === 'stopping'}
      onClick={() => {
        if (voice.phase === 'listening') void voice.stop().catch(() => {});
        else if (active) voice.cancel();
        else startVoice();
      }}
    >
      {voice.phase === 'listening' ? <Square className="size-5 fill-current" /> : voice.phase === 'stopping' ? <RefreshCw className="size-5 animate-spin" /> : <Mic className="size-5" />}
    </Button>
  );
}
