import { useLayoutEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { apiRequest } from '@/lib/api';
import { SPEECH_MAX_TEXT_CHARS, readySpeechBackend, RecordingUnavailable } from '@/lib/speechProtocol';
import type { SpeechBackend } from '@/lib/speechProtocol';
import { useMediaStore, EMPTY_MEDIA, referenceReady } from '@/store/useMediaStore';
import { openImageLightbox } from '@/store/useImageLightboxStore';
import type { AttachmentInfo, TextSnapshot } from '@/store/useMediaStore';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Badge } from '@/components/ui/badge';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogCancel, AlertDialogAction } from '@/components/ui/alert-dialog';
import { ErrorNotice, display } from '@/components/Feedback';

const statusNames: Record<string, string> = {
  text_extracted: '已提取文字', uploaded_pending: '已上传', transcript_reviewed: '已保存',
  transcribed_unreviewed: '已转写，待确认', vision_unreviewed: '已识图，待确认',
  processing: '处理中', processing_failed: '处理失败', not_ready: '暂不可用',
  needs_ocr: '无可提取文字', recognition_partial: '部分识别，待确认',
};

function AttachmentCard({ info, sid }: { info: AttachmentInfo; sid: string }) {
  const editor = useMediaStore((state) => state.sessions[sid]?.editors[info.id]);
  const selected = useMediaStore((state) => info.id in (state.sessions[sid]?.selected ?? {}));
  const field = useRef<HTMLTextAreaElement>(null);
  const [consent, setConsent] = useState<'transcribe' | 'extract' | null>(null);
  const [visionTarget, setVisionTarget] = useState<string | null>(null);
  const [recordingTarget, setRecordingTarget] = useState<SpeechBackend | null>(null);
  const [localRecording, setLocalRecording] = useState<SpeechBackend>();
  const [checkingSpeech, setCheckingSpeech] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const audio = info.content_type.startsWith('audio/') || info.content_type.startsWith('video/');
  const image = info.content_type.startsWith('image/');
  const document = info.content_type === 'application/pdf' || /\.(pdf|xlsx|xls|docx|pptx)$/i.test(info.filename);
  const busy = editor?.processing || editor?.saving;
  const before = (): TextSnapshot => ({ value: field.current?.value ?? editor?.draft ?? info.text ?? '',
    start: field.current?.selectionStart ?? 0, end: field.current?.selectionEnd ?? 0,
    direction: field.current?.selectionDirection ?? 'none', scrollTop: field.current?.scrollTop ?? 0 });
  useLayoutEffect(() => {
    const snapshot = editor?.restore;
    if (!snapshot || !field.current) return;
    field.current.setSelectionRange(snapshot.start, snapshot.end, snapshot.direction);
    field.current.scrollTop = snapshot.scrollTop;
    useMediaStore.getState().acknowledgeSelection(sid, info.id);
  }, [editor?.restore, info.id, sid]);
  const process = (action: 'transcribe' | 'extract', cloud: boolean, target?: string) => {
    setError(null);
    void useMediaStore.getState().process(sid, info.id, action, cloud, before(), target);
  };
  const requestTranscription = async () => {
    const { identityVersion, navigationVersion } = useChatStore.getState();
    const stillCurrent = () => {
      const chat = useChatStore.getState();
      return chat.identityVersion === identityVersion && chat.navigationVersion === navigationVersion && chat.activeSessionId === sid;
    };
    setCheckingSpeech(true);
    setError(null);
    setLocalRecording(undefined);
    try {
      const target = await readySpeechBackend(sid, 'recording');
      if (!stillCurrent()) return;
      if (target.cloud) {
        setRecordingTarget(target);
        setConsent('transcribe');
      } else process('transcribe', false, target.id);
    } catch (cause) {
      if (stillCurrent()) {
        const msg = cause instanceof Error ? cause.message : '无法读取语音设置。';
        setLocalRecording(cause instanceof RecordingUnavailable ? cause.local : undefined);
        setError(msg);
      }
    } finally { setCheckingSpeech(false); }
  };
  const confirmVision = async () => {
    const { identityVersion, navigationVersion } = useChatStore.getState();
    const stillCurrent = () => {
      const chat = useChatStore.getState();
      return chat.identityVersion === identityVersion && chat.navigationVersion === navigationVersion && chat.activeSessionId === sid;
    };
    try {
      const { target } = await apiRequest<{ target: string | null }>(`/api/attachments/${encodeURIComponent(info.id)}/image-options`);
      if (!stillCurrent()) return;
      if (!target) {
        setError('未配置备用识图模型，可改用本地识字。');
        return;
      }
      setVisionTarget(target);
      setConsent('extract');
    } catch (cause) {
      if (stillCurrent()) setError(cause instanceof Error ? cause.message : '无法读取识图设置。');
    }
  };
  return <article className="media-attachment space-y-2 rounded-lg border bg-card p-3 text-xs" data-attachment-id={info.id}>
    <div className="flex flex-wrap items-center justify-between gap-2"><strong className="break-all">{info.filename}</strong><Badge variant="outline">{statusNames[info.status] ?? info.status}</Badge></div>
    <p className="text-muted-foreground">{(info.size / 1024).toFixed(1)} KB</p>
    {audio && <audio controls preload="none" src={`/api/attachments/${encodeURIComponent(info.id)}`} className="h-9 w-full" />}
    {image && <details><summary className="cursor-pointer">查看图片</summary><img src={`/api/attachments/${encodeURIComponent(info.id)}`} alt={info.filename} title="点击放大预览" loading="lazy" className="mt-2 max-h-48 max-w-full cursor-zoom-in rounded transition-opacity hover:opacity-90" onClick={() => openImageLightbox({ src: `/api/attachments/${encodeURIComponent(info.id)}`, alt: info.filename })} /></details>}
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" asChild><a href={`/api/attachments/${encodeURIComponent(info.id)}`} target="_blank" rel="noopener noreferrer">打开原文件</a></Button>
      {audio && <Button size="sm" variant="outline" disabled={busy || checkingSpeech} onClick={() => { void requestTranscription(); }}>录音转写</Button>}
      {audio && localRecording && <Button size="sm" variant="secondary" disabled={busy || checkingSpeech} onClick={() => { setLocalRecording(undefined); process('transcribe', false, localRecording.id); }}>本地转写</Button>}
      {(image || document) && <Button size="sm" variant="outline" disabled={busy} onClick={() => process('extract', false)}>{image ? '本地识字' : '提取文字'}</Button>}
      {image && <Button size="sm" variant="outline" disabled={busy} onClick={() => { void confirmVision(); }}>云端识图</Button>}
      <Button size="sm" variant="ghost" onClick={() => useMediaStore.getState().openEditor(sid, info.id)}>{editor?.open ? '收起' : '编辑文字'}</Button>
      <Button size="icon-sm" variant="ghost" aria-label="刷新状态" onClick={() => { void useMediaStore.getState().refresh(sid, info.id).catch((cause) => setError(cause instanceof Error ? cause.message : '读取失败。')); }}><RefreshCw /></Button>
    </div>
    {Boolean(info.metadata.error) && <ErrorNotice message={display(info.metadata.error)} />}
    <ErrorNotice message={error} />
    {info.text && <details><summary className="cursor-pointer">已提取文字</summary><pre className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap rounded bg-muted p-2">{info.text.slice(0, SPEECH_MAX_TEXT_CHARS)}</pre>{info.text.length > SPEECH_MAX_TEXT_CHARS && <p>仅显示前 32,000 字。</p>}</details>}
    {editor?.open && <div className="space-y-2"><Textarea ref={field} data-transcript-editor aria-label={`${info.filename} 文本内容`} value={editor.draft} rows={5} className="max-h-52 text-sm" onChange={(event) => useMediaStore.getState().setDraft(sid, info.id, event.target.value)} />
      <div className="flex flex-wrap gap-2"><Button size="sm" disabled={busy || !editor.draft.trim()} onClick={() => { void useMediaStore.getState().save(sid, info.id); }}>{editor.saving ? '保存中…' : '保存'}</Button>
        {editor.undo && <Button size="sm" variant="outline" disabled={busy} onClick={() => useMediaStore.getState().undoRecognition(sid, info.id)}>撤销填入</Button>}
        {editor.replacement !== null && <Button size="sm" variant="outline" disabled={busy} onClick={() => useMediaStore.getState().useRecognition(sid, info.id, before())}>填入识别结果</Button>}
      </div>
      <p role="status" className="text-muted-foreground">{editor.processing ? '识别中…' : editor.draft !== editor.saved ? '有未保存修改' : info.status === 'transcript_reviewed' ? '已保存' : '请确认内容后保存'}</p>
    </div>}
    <Button size="sm" variant={selected ? 'secondary' : 'outline'} aria-pressed={selected} disabled={busy || (!selected && (!referenceReady(info) || (editor && editor.draft !== editor.saved)))} data-use-source onClick={() => useMediaStore.getState().toggleReference(sid, info.id)}>{selected ? '取消引用' : '引用到对话'}</Button>
    <AlertDialog open={consent !== null} onOpenChange={(open) => { if (!open) setConsent(null); }}>
      <AlertDialogContent>
        <AlertDialogHeader><AlertDialogTitle>发送到云端识别？</AlertDialogTitle>
          <AlertDialogDescription>{consent === 'transcribe'
            ? `将音频发送到 ${recordingTarget?.label} 转写，可能产生费用。`
            : `将图片发送到 ${visionTarget} 识别，可能产生费用。`}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter><AlertDialogCancel>取消</AlertDialogCancel>
          <AlertDialogAction onClick={() => {
            if (consent === 'transcribe' && recordingTarget) process('transcribe', true, recordingTarget.id);
            else if (consent === 'extract' && visionTarget) process('extract', true, visionTarget);
            setConsent(null);
          }}>同意并识别</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </article>;
}

export function MediaPanel() {
  const { activeSessionId: sid } = useActiveChat();
  const media = useMediaStore((state) => sid ? state.sessions[sid] ?? EMPTY_MEDIA : EMPTY_MEDIA);
  const pendingAttachments = media.attachments.filter(
    (info) => !(info.id in media.selected) || Boolean(media.editors[info.id]?.open),
  );
  return <section className="space-y-2" aria-label="附件校对">
    <ErrorNotice message={media.error} />
    <div className="max-h-[26dvh] space-y-2 overflow-auto lg:max-h-[38dvh]">
      {sid && pendingAttachments.map((info) => <AttachmentCard key={info.id} info={info} sid={sid} />)}
    </div>
  </section>;
}
