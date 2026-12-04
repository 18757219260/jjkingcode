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

  const status = voice.phase === 'preparing' ? '打开麦克风中…'
    : voice.phase === 'connecting' ? (voice.buffering ? '请说话，语音识别启动中…' : '连接语音服务中…')
      : voice.phase === 'stopping' ? '结束识别中…' : null;
  const show = !!status || voice.canUndo || !!errorMessage || voice.replacement !== null;
  if (!show) return null;

  return <div className="space-y-2">
    {status && <p role="status" className="text-xs text-muted-foreground">{status}</p>}
    {voice.canUndo && <div className="flex flex-wrap items-center gap-2 text-xs">
      <Button type="button" size="sm" variant="ghost" onClick={voice.undo}><Undo2 />撤销语音填入</Button>
    </div>}
    <ErrorNotice message={errorMessage} onClose={() => useVoiceInputStore.setState({ error: null })} />
    {voice.replacement !== null && <section className="space-y-2 rounded-lg border p-2 text-xs">
      <p>你已手动修改内容，下方为完整识别文本，可按需插入：</p>
      <pre className="max-h-28 overflow-auto whitespace-pre-wrap">{voice.replacement || '等待识别结果…'}</pre>
      <Button type="button" size="sm" variant="outline" disabled={!voice.replacement} onClick={() => voice.insertRecognition(before())}>插入到光标处</Button>
    </section>}
  </div>;
}
