import { useEffect, useLayoutEffect } from 'react';
import type { RefObject } from 'react';
import { Undo2 } from 'lucide-react';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';
import type { TextSnapshot } from '@/store/useMediaStore';
import { Button } from '@/components/ui/button';
import { ErrorNotice } from '@/components/Feedback';

export function VoiceInputControls({ field }: { field: RefObject<HTMLTextAreaElement | null> }) {
  const voice = useVoiceInputStore();

  const before = (): TextSnapshot => ({
    value: field.current?.value ?? '',
    start: field.current?.selectionStart ?? 0,
    end: field.current?.selectionEnd ?? 0,
    direction: field.current?.selectionDirection ?? 'none',
    scrollTop: field.current?.scrollTop ?? 0,
  });

  useEffect(() => () => useVoiceInputStore.getState().cancel(), []);

  useLayoutEffect(() => {
    if (!voice.restore || !field.current || field.current.value !== voice.restore.value) return;
    field.current.setSelectionRange(voice.restore.start, voice.restore.end, voice.restore.direction);
    field.current.scrollTop = voice.restore.scrollTop;
    voice.acknowledgeSelection();
  }, [field, voice.restore, voice.acknowledgeSelection]);

  const errorMessage = voice.error
    ? (voice.error.includes('识别失败') ? voice.error : `识别失败：${voice.error}`)
    : null;

  const status = voice.phase === 'preparing' ? '正在打开麦克风…'
    : voice.phase === 'connecting' ? (voice.buffering ? '已开始收音，可以说话。识别引擎启动中…' : '正在连接语音服务…')
      : voice.phase === 'stopping' ? '正在结束识别…' : null;
  const show = !!status || voice.canUndo || !!errorMessage || voice.replacement !== null;
  if (!show) return null;

  return <div className="space-y-2">
    {status && <p role="status" className="text-xs text-muted-foreground">{status}</p>}
    {voice.canUndo && <div className="flex flex-wrap items-center gap-2 text-xs">
      <Button type="button" size="sm" variant="ghost" onClick={voice.undo}><Undo2 />撤销本次语音填入</Button>
    </div>}
    <ErrorNotice message={errorMessage} onClose={() => useVoiceInputStore.setState({ error: null })} />
    {voice.replacement !== null && <section className="space-y-2 rounded-lg border p-2 text-xs">
      <p>已保留你的手动编辑。以下为本次完整识别文本，未继续覆盖草稿；插入前请注意避免重复。</p>
      <pre className="max-h-28 overflow-auto whitespace-pre-wrap">{voice.replacement || '等待识别结果…'}</pre>
      <Button type="button" size="sm" variant="outline" disabled={!voice.replacement} onClick={() => voice.insertRecognition(before())}>在光标处插入本次识别</Button>
    </section>}
  </div>;
}
