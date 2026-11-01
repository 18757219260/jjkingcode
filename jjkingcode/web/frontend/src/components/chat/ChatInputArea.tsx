import { useEffect, useRef, useState } from 'react';
import { Send, Square, Sparkles, X, FolderOpen, Paperclip } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useMediaStore, EMPTY_MEDIA, referenceReady } from '@/store/useMediaStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';
import { useUploadStore, uploadIsActive } from '@/store/useUploadStore';
import { useReferenceStore, EMPTY_FILE_SELECTION } from '@/store/useReferenceStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useMapStore } from '@/store/useMapStore';
import { mapSummary } from '@/lib/maps';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice } from '@/components/Feedback';
import { UploadControls, UploadQueue } from './UploadPanel';
import { FileReferences } from './FileReferences';
import { ComposerMediaAttachments } from './ComposerMediaAttachments';
import { MediaPanel } from './MediaPanel';
import { VoiceInputControls } from './VoiceInputControls';
import { VoiceInputButton } from './VoiceInputButton';
import { MapReference } from './MapReference';
import { displayUserPrompt } from '@/lib/message';

export function ChatInputArea() {
  const chat = useActiveChat();
  const voicePhase = useVoiceInputStore((state) => state.phase);
  const voiceActive = ['preparing', 'connecting', 'listening', 'stopping'].includes(voicePhase);
  const queuedMedia = useUploadStore((state) => state.items.some((value) => value.sid === chat.activeSessionId && value.kind === 'media' && uploadIsActive(value)));
  const media = useMediaStore((state) => chat.activeSessionId ? state.sessions[chat.activeSessionId] ?? EMPTY_MEDIA : EMPTY_MEDIA);
  const selectedFiles = useReferenceStore((state) => chat.activeSessionId ? state.sessions[chat.activeSessionId] ?? EMPTY_FILE_SELECTION : EMPTY_FILE_SELECTION);
  const selectedMap = useMapStore((state) => chat.activeSessionId ? state.sessions[chat.activeSessionId]?.reference : null);
  const mapWaiting = useMapStore((state) => !!(chat.activeSessionId && state.sessions[chat.activeSessionId]?.pending));
  const field = useRef<HTMLTextAreaElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [preparing, setPreparing] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const dragCounter = useRef(0);

  useEffect(() => {
    const handleGlobalDragOver = (e: DragEvent) => {
      if (e.dataTransfer?.types?.includes('Files')) {
        e.preventDefault();
      }
    };
    const handleGlobalDrop = (e: DragEvent) => {
      if (e.dataTransfer?.types?.includes('Files')) {
        e.preventDefault();
      }
    };
    window.addEventListener('dragover', handleGlobalDragOver);
    window.addEventListener('drop', handleGlobalDrop);
    return () => {
      window.removeEventListener('dragover', handleGlobalDragOver);
      window.removeEventListener('drop', handleGlobalDrop);
    };
  }, []);

  const handleDragEnter = (e: React.DragEvent) => {
    if (e.dataTransfer?.types?.includes('Files')) {
      e.preventDefault();
      dragCounter.current++;
      setIsDragging(true);
    }
  };

  const handleDragOver = (e: React.DragEvent) => {
    if (e.dataTransfer?.types?.includes('Files')) {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    }
  };

  const handleDragLeave = (e: React.DragEvent) => {
    if (e.dataTransfer?.types?.includes('Files')) {
      e.preventDefault();
      dragCounter.current = Math.max(0, dragCounter.current - 1);
      if (dragCounter.current === 0) {
        setIsDragging(false);
      }
    }
  };

  const handleDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    dragCounter.current = 0;
    setIsDragging(false);
    const files = Array.from(e.dataTransfer.files ?? []);
    if (files.length > 0) {
      try {
        const sid = await chat.ensureSession();
        useUploadStore.getState().enqueue(files, sid, 'auto');
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : '无法加入上传队列。');
      }
    }
  };
  const submit = async () => {
    if (chat.busy || chat.submitting || preparing || media.uploading > 0 || queuedMedia || mapWaiting) return;
    const identity = useChatStore.getState().identityVersion;
    const navigation = useChatStore.getState().navigationVersion;
    setPreparing(true); setError(null);
    try {
      await useVoiceInputStore.getState().stop();
      const current = useChatStore.getState();
      if (identity !== current.identityVersion || navigation !== current.navigationVersion) return;
      if (useUploadStore.getState().items.some((value) => value.sid === current.activeSessionId && value.kind === 'media' && uploadIsActive(value))) return;
      const raw = current.activeSessionId ? current.sessions[current.activeSessionId]?.draft ?? '' : current.homeDraft;
      const pendingMedia = current.activeSessionId ? useMediaStore.getState().sessions[current.activeSessionId] ?? EMPTY_MEDIA : EMPTY_MEDIA;
      const pendingFiles = current.activeSessionId ? useReferenceStore.getState().sessions[current.activeSessionId] ?? EMPTY_FILE_SELECTION : EMPTY_FILE_SELECTION;
      const pendingMap = current.activeSessionId ? useMapStore.getState().sessions[current.activeSessionId] : undefined;
      if (pendingMap?.pending) return;
      if (!raw.trim() && !Object.keys(pendingMedia.selected).length && !Object.keys(pendingFiles).length && !pendingMap?.reference && !chat.activeSkill) return;
      const sid = await chat.ensureSession();
      if (identity !== useChatStore.getState().identityVersion || sid !== useChatStore.getState().activeSessionId) return;
      const state = useMediaStore.getState().sessions[sid] ?? EMPTY_MEDIA;
      const selection = { ...state.selected };
      const ids = Object.keys(selection);
      const references = ids.map((id) => state.attachments.find((info) => info.id === id));
      if (references.some((info) => !info || !referenceReady(info))) throw new Error('引用附件的文字状态已变化，请重新核对并引用。');
      const skill = useChatStore.getState().sessions[sid]?.activeSkill ?? null;
      const files = { ...(useReferenceStore.getState().sessions[sid] ?? EMPTY_FILE_SELECTION) };
      const entries = Object.values(files), fileRefs = entries.map((value) => ({ ...value.reference }));
      const mapState = useMapStore.getState().sessions[sid];
      if (mapState?.pending) return;
      const mapReferences = mapState?.references?.length
        ? mapState.references
        : (mapState?.reference ? [mapState.reference] : []);
      const primaryMapRef = mapReferences[0]?.packet.reference ? { ...mapReferences[0].packet.reference } : undefined;
      const extraMapFiles = mapReferences.slice(1).map((r) => ({ ...r.packet.aoi_file }));
      const allFileRefs = [...fileRefs, ...extraMapFiles];
      const mapSummaries = mapReferences.map((ref) => mapSummary(ref.packet)).join('、');
      const display = displayUserPrompt(raw, references.map((info) => info!.filename), skill, entries.map((value) => value.filename), mapSummaries || undefined);
      const key = primaryMapRef ? await chat.sendPrompt(raw, ids, display, allFileRefs, primaryMapRef)
        : allFileRefs.length ? await chat.sendPrompt(raw, ids, display, allFileRefs) : await chat.sendPrompt(raw, ids, display);
      if (identity === useChatStore.getState().identityVersion && key) {
        useMediaStore.getState().markSent(sid, key, selection);
        useReferenceStore.getState().markSent(sid, key, files);
        if (mapReferences.length) useMapStore.getState().markSent(sid, key, mapReferences);
      }
    } catch (cause) {
      const current = useChatStore.getState();
      if (identity === current.identityVersion && navigation === current.navigationVersion) {
        setError(cause instanceof Error ? cause.message : '发送失败，草稿已保留。');
      }
    } finally { setPreparing(false); }
  };
  const handlePaste = async (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const clipboardData = event.clipboardData;
    if (!clipboardData) return;
    const items = Array.from(clipboardData.items);
    const files: File[] = [];
    for (const item of items) {
      if (item.kind === 'file') {
        const file = item.getAsFile();
        if (file) {
          let filename = file.name;
          if (!filename || filename === 'image.png') {
            const ext = file.type.split('/')[1]?.replace('jpeg', 'jpg') || 'png';
            filename = `pasted-file-${Date.now()}.${ext}`;
          }
          files.push(new File([file], filename, { type: file.type }));
        }
      }
    }
    if (files.length > 0) {
      event.preventDefault();
      try {
        const sid = await chat.ensureSession();
        useUploadStore.getState().enqueue(files, sid, 'auto');
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : '无法加入上传队列。');
      }
    }
  };
  return (
    <div
      id="input-area"
      className="relative shrink-0 border-t bg-card px-3 pb-[max(.75rem,env(safe-area-inset-bottom))] pt-3 lg:px-5"
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {isDragging && (
        <div className="pointer-events-none absolute inset-0 z-50 flex flex-col items-center justify-center rounded-t-xl border-2 border-dashed border-primary bg-background/90 backdrop-blur-xs text-xs font-medium text-primary shadow-lg animate-in fade-in duration-150">
          <Paperclip className="mb-1 h-6 w-6 stroke-1.5" />
          <span>松开鼠标添加文件至对话</span>
        </div>
      )}
      <div className="mx-auto max-w-3xl space-y-2">
      <div className="max-h-[55dvh] space-y-2 overflow-y-auto" aria-label="附件与输入辅助">
        {/* Upload and File Browser Action Strip */}
        <div className="flex flex-wrap items-center gap-2">
          <UploadControls />
          <Button
            size="sm"
            variant="outline"
            type="button"
            onClick={() => useWorkbenchStore.getState().openFilesBrowser('uploads')}
          >
            <FolderOpen />浏览已有文件
          </Button>
          <span id="media-status" role="status" className="text-xs text-muted-foreground">
            {media.uploading ? '正在上传到本应用…' : Object.keys(media.selected).length ? `下一条消息引用 ${Object.keys(media.selected).length} 个附件` : ''}
          </span>
        </div>

        {/* Unified Reference Badges & Thumbnails Row (Map, Files, Images in ONE row) */}
        <div className="flex flex-wrap items-center gap-2" aria-label="本轮引用与附件">
          <MapReference sid={chat.activeSessionId} />
          <FileReferences sid={chat.activeSessionId} />
          <ComposerMediaAttachments sid={chat.activeSessionId} />
          <UploadQueue sid={chat.activeSessionId} compact={true} />
        </div>

        {!!media.attachments.length && <details className="space-y-2 rounded-lg border p-3 text-xs">
          <summary className="cursor-pointer font-medium">附件校对与引用（{media.attachments.length}）</summary>
          <MediaPanel />
        </details>}
        <VoiceInputControls field={field} />
      {chat.activeSkill && <div id="active-skill" className="flex flex-wrap items-center gap-2 text-xs text-primary"><Sparkles className="size-3.5" /><span>本次指定：{chat.activeSkill}</span><Button size="sm" variant="ghost" onClick={() => chat.setActiveSkill(null)}>恢复自动调度</Button></div>}
      {chat.guideVisible && <section id="agri-record-guide" role="status" className="rounded-lg border bg-accent/40 p-3 text-xs leading-relaxed">
        <p>直接描述地块、日期、实际农事操作与用量即可；缺少的信息会继续追问。核对预览并明确确认后，才会保存正式记录。</p>
        {chat.activeSkill && <p className="mt-1">已手选 {chat.activeSkill}；如需自动选择农事 Skill，可点击“恢复自动调度”。</p>}
        <Button id="agri-record-guide-close" size="sm" variant="ghost" className="mt-1" onClick={() => { chat.setGuide(false); field.current?.focus(); }}><X />收起指引</Button>
      </section>}
      </div>
      <ErrorNotice message={error} />
      <div className="flex items-end gap-2">
        <Textarea id="prompt-input" ref={field} rows={1} value={chat.draft} aria-label="输入任务、农事记录或咨询"
          placeholder="描述任务或引用文件，也可从技能中心选择本次使用的 Skill" className="max-h-40 min-h-12 resize-none text-sm"
          onPaste={handlePaste}
          onChange={(event) => {
            useVoiceInputStore.getState().manualEdit();
            chat.setDraft(event.target.value);
            event.target.style.height = 'auto'; event.target.style.height = `${Math.min(event.target.scrollHeight, 160)}px`;
          }} onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
              event.preventDefault(); if (!chat.busy) void submit();
            }
          }} />
        <VoiceInputButton field={field} />
        {chat.busy ? <Button id="send-btn" size="icon-lg" className="h-12 w-12" variant="destructive" disabled={chat.stopSubmitting || chat.runStatus === 'stopping'} aria-label="停止当前任务" onClick={() => {
          setError(null); void chat.stopRun().catch((cause) => setError(cause instanceof Error ? cause.message : '停止请求未确认。'));
        }}><Square className="fill-current" /></Button> : <Button id="send-btn" className="h-12 min-w-14" disabled={chat.submitting || preparing || media.uploading > 0 || queuedMedia || mapWaiting || voicePhase === 'stopping' || (!chat.draft.trim() && !Object.keys(media.selected).length && !Object.keys(selectedFiles).length && !selectedMap && !chat.activeSkill && voicePhase !== 'listening')} aria-label="发送" onClick={() => { void submit(); }}><Send /><span className="hidden sm:inline">{preparing || chat.submitting ? '发送中' : '发送'}</span></Button>}
      </div>
      <p className="text-[11px] leading-relaxed text-muted-foreground">文件、识别和校对不等于正式农事保存。后台任务可在切换会话后继续，重新执行不是断点续跑。</p>
    </div>
  </div>
  );
}
