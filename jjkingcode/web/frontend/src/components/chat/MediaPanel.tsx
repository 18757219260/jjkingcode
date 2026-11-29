import { useLayoutEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { apiRequest } from '@/lib/api';
import { readySpeechBackend, RecordingUnavailable } from '@/lib/speechProtocol';
import type { SpeechBackend } from '@/lib/speechProtocol';
import { useMediaStore, EMPTY_MEDIA, referenceReady } from '@/store/useMediaStore';
import type { AttachmentInfo, TextSnapshot } from '@/store/useMediaStore';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Badge } from '@/components/ui/badge';
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter, AlertDialogCancel, AlertDialogAction } from '@/components/ui/alert-dialog';
import { ErrorNotice, display } from '@/components/Feedback';

const statusNames: Record<string, string> = {
  text_extracted: '文本已提取', uploaded_pending: '已上传，等待处理', transcript_reviewed: '校对文本已保存',
  transcribed_unreviewed: '转写完成，待人工校对', vision_unreviewed: '图片文字已识别，待校对',
  processing: '正在处理', processing_failed: '处理失败，原附件保留', not_ready: '处理能力未就绪',
  needs_ocr: '无可提取文字，请手工整理；未自动执行OCR', recognition_partial: '仅获得部分文字，请核对',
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
  const document = info.content_type === 'application/pdf' || info.filename.toLowerCase().endsWith('.xlsx');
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
        const msg = cause instanceof Error ? cause.message : '读取录音转写设置失败。';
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
        setError('备用识图模型未配置或图片输入能力未确认；可以使用本地 OCR。');
        return;
      }
      setVisionTarget(target);
      setConsent('extract');
    } catch (cause) {
      if (stillCurrent()) setError(cause instanceof Error ? cause.message : '读取备用识图设置失败。');
    }
  };
  return <article className="media-attachment space-y-2 rounded-lg border bg-card p-3 text-xs" data-attachment-id={info.id}>
    <div className="flex flex-wrap items-center justify-between gap-2"><strong className="break-all">{info.filename}</strong><Badge variant="outline">{statusNames[info.status] ?? info.status}</Badge></div>
    <p className="text-muted-foreground">{(info.size / 1024).toFixed(1)} KiB · 尚未正式保存为农事记录</p>
    {audio && <audio controls preload="none" src={`/api/attachments/${encodeURIComponent(info.id)}`} className="h-9 w-full" />}
    {image && <details><summary className="cursor-pointer">查看图片</summary><img src={`/api/attachments/${encodeURIComponent(info.id)}`} alt={info.filename} loading="lazy" className="mt-2 max-h-48 max-w-full rounded" /></details>}
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" asChild><a href={`/api/attachments/${encodeURIComponent(info.id)}`} target="_blank" rel="noopener noreferrer">打开原附件</a></Button>
      {audio && <Button size="sm" variant="outline" disabled={busy || checkingSpeech} onClick={() => { void requestTranscription(); }}>录音转写</Button>}
      {audio && localRecording && <Button size="sm" variant="secondary" disabled={busy || checkingSpeech} onClick={() => { setLocalRecording(undefined); process('transcribe', false, localRecording.id); }}>用本地转写</Button>}
      {(image || document) && <Button size="sm" variant="outline" disabled={busy} onClick={() => process('extract', false)}>{image ? '本地 OCR（仅文字）' : '本地提取文字'}</Button>}
      {image && <Button size="sm" variant="outline" disabled={busy} onClick={() => { void confirmVision(); }}>备用模型识图</Button>}
      <Button size="sm" variant="ghost" onClick={() => useMediaStore.getState().openEditor(sid, info.id)}>{editor?.open ? '收起校对' : audio ? '手工记录或校对转写' : '手工整理或校对文字'}</Button>
      <Button size="icon-sm" variant="ghost" aria-label="刷新附件状态" onClick={() => { void useMediaStore.getState().refresh(sid, info.id).catch((cause) => setError(cause instanceof Error ? cause.message : '读取失败。')); }}><RefreshCw /></Button>
    </div>
    <p className="text-muted-foreground">{audio ? '转写使用会话中选定的语音后端；本地不外发，云端会显示目标并要求确认。视频只转写音轨。' : image ? '图片可随聊天交给支持看图的当前模型；本地 OCR 只提取文字，备用模型需单独确认外发。' : '文本／文档在本地处理，不自动外发；扫描PDF没有文字时须手工整理。'}</p>
    {Boolean(info.metadata.error) && <ErrorNotice message={display(info.metadata.error)} />}
    <ErrorNotice message={error} />
    {info.text && <details><summary className="cursor-pointer">查看服务端保存的文字</summary><pre className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap rounded bg-muted p-2">{info.text.slice(0, 32768)}</pre>{info.text.length > 32768 && <p>这里只预览前32K字符；请整理成引用上限内的文字，原附件不受影响。</p>}</details>}
    {editor?.open && <div className="space-y-2"><Textarea ref={field} data-transcript-editor aria-label={`${info.filename}校对文本`} value={editor.draft} rows={5} className="max-h-52 text-sm" onChange={(event) => useMediaStore.getState().setDraft(sid, info.id, event.target.value)} />
      <div className="flex flex-wrap gap-2"><Button size="sm" disabled={busy || !editor.draft.trim()} onClick={() => { void useMediaStore.getState().save(sid, info.id); }}>{editor.saving ? '正在保存点击时的文本…' : '保存校对文本'}</Button>
        {editor.undo && <Button size="sm" variant="outline" disabled={busy} onClick={() => useMediaStore.getState().undoRecognition(sid, info.id)}>撤销本次识别填入</Button>}
        {editor.replacement !== null && <Button size="sm" variant="outline" disabled={busy} onClick={() => useMediaStore.getState().useRecognition(sid, info.id, before())}>使用本次识别文本</Button>}
      </div>
      <p role="status" className="text-muted-foreground">{editor.processing ? '识别期间可以继续编辑，不会覆盖你的新输入。' : editor.draft !== editor.saved ? '当前有未保存的本地编辑，尚未作为模型引用。' : info.status === 'transcript_reviewed' ? '校对文本已保存。' : '请核对数字、日期、单位后保存。'} 撤销只恢复本地填入，不撤销服务端识别或正式记录。</p>
    </div>}
    <Button size="sm" variant={selected ? 'secondary' : 'outline'} aria-pressed={selected} disabled={busy || (!selected && (!referenceReady(info) || (editor && editor.draft !== editor.saved)))} data-use-source onClick={() => useMediaStore.getState().toggleReference(sid, info.id)}>{selected ? '取消引用' : '引用到聊天'}</Button>
    <AlertDialog open={consent !== null} onOpenChange={(open) => { if (!open) setConsent(null); }}>
      <AlertDialogContent>
        <AlertDialogHeader><AlertDialogTitle>明确同意外发附件？</AlertDialogTitle>
          <AlertDialogDescription>{consent === 'transcribe'
            ? `将录音（视频只发送音轨）发送到 ${recordingTarget?.label}。`
            : `将此图片发送到你配置的备用模型：${visionTarget}。`}
            可能产生费用。取消不会请求云服务；返回文字仍需人工校对。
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
  return <section className="space-y-2" aria-label="媒体附件校对">
    <ErrorNotice message={media.error} />
    <div className="max-h-[26dvh] space-y-2 overflow-auto lg:max-h-[38dvh]">
      {sid && media.attachments.map((info) => <AttachmentCard key={info.id} info={info} sid={sid} />)}
    </div>
  </section>;
}
