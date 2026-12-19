import { useEffect, useRef, useState } from 'react';
import { Send, Square, Sparkles, X, FolderOpen, Paperclip } from 'lucide-react';
import { useActiveChat, useChatStore } from '@/store/useChatStore';
import { useMediaStore, EMPTY_MEDIA, referenceReady } from '@/store/useMediaStore';
import { useVoiceInputStore } from '@/store/useVoiceInputStore';
import { useUploadStore, uploadIsActive } from '@/store/useUploadStore';
import { useReferenceStore, EMPTY_FILE_SELECTION } from '@/store/useReferenceStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { useConfigStore } from '@/store/useConfigStore';
import { useMapStore } from '@/store/useMapStore';
import { apiRequest } from '@/lib/api';
import { mapSummary } from '@/lib/maps';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { ErrorNotice } from '@/components/Feedback';
import { UploadControls, UploadQueue } from './UploadPanel';
import { FileReferences } from './FileReferences';
import { ComposerMediaAttachments } from './ComposerMediaAttachments';
import { VoiceInputControls } from './VoiceInputControls';
import { VoiceInputButton } from './VoiceInputButton';
import { MapReference } from './MapReference';
import { SlashCommandMenu, useSlashCommandCatalog } from './SlashCommandMenu';
import type { SlashItem } from './SlashCommandMenu';
import { ModelThinkingPicker } from './ModelThinkingPicker';
import { PermissionModePicker } from './PermissionModePicker';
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
  const rollbackFocusNonce = useChatStore((state) => state.rollbackFocusNonce);
  const [error, setError] = useState<string | null>(null);
  const [preparing, setPreparing] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const dragCounter = useRef(0);
  const { items: slashItems, loading: slashLoading } = useSlashCommandCatalog(chat.draft, chat.activeSessionId);
  const [activeSlashIndex, setActiveSlashIndex] = useState(0);
  const [dismissedSlashDraft, setDismissedSlashDraft] = useState<string | null>(null);
  const slashMenuOpen = chat.draft.startsWith('/') && dismissedSlashDraft !== chat.draft && (slashItems.length > 0 || slashLoading);

  useEffect(() => {
    setActiveSlashIndex(0);
    if (dismissedSlashDraft !== null && dismissedSlashDraft !== chat.draft) {
      setDismissedSlashDraft(null);
    }
  }, [chat.draft, dismissedSlashDraft]);

  const selectSlashItem = (item: SlashItem, via: 'enter' | 'tab' = 'enter') => {
    setActiveSlashIndex(0);
    if (via === 'enter' && item.submitText) {
      chat.setDraft(item.submitText);
      setDismissedSlashDraft(item.submitText);
      const isBtw = /^\/btw\s+\S/i.test(item.submitText.trim());
      if (!chat.busy || isBtw) void submit(item.submitText);
      requestAnimationFrame(() => field.current?.focus());
      return;
    }
    chat.setDraft(item.insertText);
    if (item.keepOpen) {
      setDismissedSlashDraft(null);
    } else {
      setDismissedSlashDraft(item.insertText);
    }
    requestAnimationFrame(() => field.current?.focus());
  };

  useEffect(() => {
    if (!chat.draft && field.current) {
      field.current.style.height = '';
    }
  }, [chat.draft]);

  useEffect(() => {
    if (rollbackFocusNonce <= 0) return;
    const focusInput = () => {
      const el = field.current;
      if (!el) return;
      el.focus();
      el.style.height = 'auto';
      el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
      const len = el.value.length;
      el.setSelectionRange(len, len);
    };
    if (typeof requestAnimationFrame !== 'function') {
      focusInput();
      return;
    }
    const frame = requestAnimationFrame(focusInput);
    return () => cancelAnimationFrame(frame);
  }, [rollbackFocusNonce]);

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
        setError(cause instanceof Error ? cause.message : '无法添加文件，请重试。');
      }
    }
  };
  const triggerBrowserDownload = (url: string, filename: string) => {
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
  };

  const handleWebSlashShortcut = async (rawLine: string): Promise<boolean> => {
    const trimmed = rawLine.trim();
    if (!trimmed.startsWith('/')) return false;
    const match = /^\/([a-z0-9_-]+)(?:\s+(.*))?$/i.exec(trimmed);
    if (!match) return false;
    const cmd = match[1].toLowerCase();
    const arg = (match[2] ?? '').trim();
    const wb = useWorkbenchStore.getState();

    // /btw <question> works concurrently even while the main agent run is busy!
    if (cmd === 'btw') {
      if (!arg) {
        setError('用法：/btw <快速插问内容>');
        return true;
      }
      chat.setDraft('');
      const sid = chat.activeSessionId ?? (await chat.ensureSession());
      wb.setBtwState({ open: true, question: arg, answer: '', model: '', loading: true, error: null });
      try {
        const res = await apiRequest<{ answer: string; model: string }>(`/api/sessions/${encodeURIComponent(sid)}/btw`, {
          method: 'POST',
          body: JSON.stringify({ question: arg }),
        });
        useWorkbenchStore.getState().setBtwState({
          open: true,
          question: arg,
          answer: res.answer ?? '',
          model: res.model ?? '',
          loading: false,
          error: null,
        });
      } catch (cause) {
        useWorkbenchStore.getState().setBtwState({
          open: true,
          question: arg,
          answer: '',
          loading: false,
          error: cause instanceof Error ? cause.message : '侧问失败，请重试。',
        });
      }
      return true;
    }

    // Bare UI-opening commands launch their dedicated Web panels/dialogs directly.
    if (!arg) {
      if (cmd === 'mcp') { chat.setDraft(''); wb.openSettings('mcp'); return true; }
      if (cmd === 'plugin') { chat.setDraft(''); wb.openSettings('plugins'); return true; }
      if (cmd === 'memory') { chat.setDraft(''); wb.openSettings('memory'); return true; }
      if (cmd === 'config') { chat.setDraft(''); wb.openSettings('basic'); return true; }
      if (cmd === 'tasks' || cmd === 'task') { chat.setDraft(''); wb.openRunsSubTab('plan'); return true; }
      if (cmd === 'skills') { chat.setDraft(''); wb.setActiveTab('skills'); return true; }
      if (cmd === 'context') { chat.setDraft(''); wb.setContextDialogOpen(true); return true; }
      if (cmd === 'clear' || cmd === 'reset') { chat.setDraft(''); wb.setClearDialogOpen(true); return true; }
      if (cmd === 'goal') { chat.setDraft(''); wb.setGoalDialogOpen(true); return true; }
      if (cmd === 'plan') {
        chat.setDraft('');
        const sid = chat.activeSessionId ?? (await chat.ensureSession());
        try {
          await apiRequest(`/api/sessions/${encodeURIComponent(sid)}/plan/enter`, {
            method: 'POST',
            body: JSON.stringify({ task_description: '', start_turn: false }),
          });
          await useConfigStore.getState().fetchConfig(sid);
        } catch (cause) {
          setError(cause instanceof Error ? cause.message : '无法进入规划模式。');
        }
        wb.openRunsSubTab('plan');
        return true;
      }
    }

    if (cmd === 'export' && (!arg || arg.toLowerCase() === 'md' || arg.toLowerCase() === 'zip')) {
      chat.setDraft('');
      const sid = chat.activeSessionId ?? (await chat.ensureSession());
      const isZip = arg.toLowerCase() === 'zip';
      triggerBrowserDownload(
        `/api/sessions/${encodeURIComponent(sid)}/export${isZip ? '?format=zip' : ''}`,
        isZip ? `chat-${sid}.zip` : `chat-${sid}.md`,
      );
      return true;
    }

    return false;
  };

  const submit = async (overrideRaw?: string) => {
    const rawCandidate = overrideRaw ?? chat.draft;
    const trimmedCandidate = rawCandidate.trim();
    const isConcurrentBtw = /^\/btw(?:\s|$)/i.test(trimmedCandidate);
    if ((chat.busy && !isConcurrentBtw) || chat.submitting || preparing || media.uploading > 0 || queuedMedia || mapWaiting) return;
    if (trimmedCandidate.startsWith('/') && (await handleWebSlashShortcut(rawCandidate))) return;
    if (chat.busy) return;
    const identity = useChatStore.getState().identityVersion;
    const navigation = useChatStore.getState().navigationVersion;
    setPreparing(true); setError(null);
    let dispatched = false;
    let dispatchedSid: string | null = null;
    try {
      await useVoiceInputStore.getState().stop();
      const current = useChatStore.getState();
      if (identity !== current.identityVersion || navigation !== current.navigationVersion) return;
      if (useUploadStore.getState().items.some((value) => value.sid === current.activeSessionId && value.kind === 'media' && uploadIsActive(value))) return;
      const raw = overrideRaw ?? (current.activeSessionId ? current.sessions[current.activeSessionId]?.draft ?? '' : current.homeDraft);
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
      if (references.some((info) => !info || !referenceReady(info))) throw new Error('附件内容已更新，请重新确认后再引用。');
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
      dispatched = true;
      dispatchedSid = sid;
      useMediaStore.getState().clearSession(sid);
      useReferenceStore.getState().clearSession(sid);
      if (mapReferences.length) useMapStore.getState().removeReference(sid);
      if (primaryMapRef) await chat.sendPrompt(raw, ids, display, allFileRefs, primaryMapRef);
      else if (allFileRefs.length) await chat.sendPrompt(raw, ids, display, allFileRefs);
      else await chat.sendPrompt(raw, ids, display);
      if (/^\/goal\s+/i.test(raw.trim())) {
        useWorkbenchStore.getState().bumpGoalVersion();
      } else if (/^\/tasks?\s+/i.test(raw.trim())) {
        useWorkbenchStore.getState().bumpTasksVersion();
      } else if (/^\/plan\s+/i.test(raw.trim())) {
        useWorkbenchStore.getState().openRunsSubTab('plan');
      }
    } catch (cause) {
      const current = useChatStore.getState();
      if (identity === current.identityVersion && navigation === current.navigationVersion) {
        setError(cause instanceof Error ? cause.message : '发送失败，草稿已保留。');
      }
    } finally {
      if (dispatched && dispatchedSid && identity === useChatStore.getState().identityVersion) {
        useMediaStore.getState().clearSession(dispatchedSid);
        useReferenceStore.getState().clearSession(dispatchedSid);
        useMapStore.getState().removeReference(dispatchedSid);
      }
      setPreparing(false);
    }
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
        setError(cause instanceof Error ? cause.message : '无法添加文件，请重试。');
      }
    }
  };
  return (
    <div
      id="input-area"
      className="@container relative shrink-0 pb-[max(.75rem,env(safe-area-inset-bottom))] pt-2"
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {isDragging && (
        <div className="pointer-events-none absolute inset-0 z-50 flex flex-col items-center justify-center rounded-t-xl border-2 border-dashed border-primary bg-background/90 backdrop-blur-xs text-xs font-medium text-primary shadow-lg animate-in fade-in duration-150">
          <Paperclip className="mb-1 h-6 w-6 stroke-1.5" />
          <span>松开鼠标上传文件</span>
        </div>
      )}
      <div className="mx-auto max-w-3xl space-y-2 px-2.5 @md:px-5">
      <div className="max-h-[55dvh] space-y-2 overflow-y-auto empty:hidden" aria-label="附件与上传">
        {(media.uploading > 0 || Object.keys(media.selected).length > 0) && (
          <span id="media-status" role="status" className="block text-xs text-muted-foreground">
            {media.uploading ? '上传中…' : `已选 ${Object.keys(media.selected).length} 个附件`}
          </span>
        )}

        {/* Unified Reference Badges & Thumbnails Row (Map, Files, Images in ONE row) */}
        <div className="flex flex-wrap items-center gap-2 empty:hidden" aria-label="已选附件与引用">
          <MapReference sid={chat.activeSessionId} />
          <FileReferences sid={chat.activeSessionId} />
          <ComposerMediaAttachments sid={chat.activeSessionId} />
          <UploadQueue sid={chat.activeSessionId} compact={true} />
        </div>

        <VoiceInputControls field={field} />
        {chat.activeSkill && <div id="active-skill" className="flex flex-wrap items-center gap-2 text-xs text-primary"><Sparkles className="size-3.5" /><span>使用技能：{chat.activeSkill}</span><Button size="sm" variant="ghost" onClick={() => chat.setActiveSkill(null)}>恢复自动</Button></div>}
        {chat.guideVisible && <section id="agri-record-guide" role="status" className="rounded-lg border bg-accent/40 p-3 text-xs leading-relaxed">
          <p>直接写下地块、日期、农事操作和用量，确认后即可保存。</p>
          <Button id="agri-record-guide-close" size="sm" variant="ghost" className="mt-1" onClick={() => { chat.setGuide(false); field.current?.focus(); }}><X />收起</Button>
        </section>}
      </div>
      <ErrorNotice message={error ?? media.error} />
      <div className="@container relative rounded-2xl border border-border/90 bg-card px-2.5 @sm:px-3.5 pt-2.5 @sm:pt-3 pb-2 @sm:pb-2.5 shadow-[0_2px_12px_-4px_rgba(25,24,21,0.08),0_1px_2px_rgba(25,24,21,0.04)] transition-[border-color,box-shadow] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] focus-within:border-foreground/30 focus-within:shadow-[0_10px_28px_-12px_rgba(25,24,21,0.16),0_1px_3px_rgba(25,24,21,0.06)] dark:shadow-[0_4px_20px_-8px_rgba(0,0,0,0.45)]">
        <SlashCommandMenu
          open={slashMenuOpen}
          loading={slashLoading}
          items={slashItems}
          activeIndex={Math.min(activeSlashIndex, Math.max(0, slashItems.length - 1))}
          onHoverIndex={setActiveSlashIndex}
          onSelect={selectSlashItem}
        />
        <Textarea id="prompt-input" ref={field} rows={1} value={chat.draft} aria-label="输入消息"
          placeholder="输入消息，使用 / 调用命令" className="max-h-40 min-h-10 w-full resize-none border-0 bg-transparent px-1.5 py-1.5 text-[15px] leading-relaxed shadow-none focus-visible:ring-0 md:text-[15px] dark:bg-transparent"
          onPaste={handlePaste}
          onChange={(event) => {
            useVoiceInputStore.getState().manualEdit();
            chat.setDraft(event.target.value);
            event.target.style.height = 'auto'; event.target.style.height = `${Math.min(event.target.scrollHeight, 160)}px`;
          }} onKeyDown={(event) => {
            if (!event.nativeEvent.isComposing && event.keyCode !== 229) {
              if (slashMenuOpen && slashItems.length > 0) {
                if (event.key === 'ArrowDown') {
                  event.preventDefault();
                  setActiveSlashIndex((idx) => (idx + 1) % slashItems.length);
                  return;
                }
                if (event.key === 'ArrowUp') {
                  event.preventDefault();
                  setActiveSlashIndex((idx) => (idx - 1 + slashItems.length) % slashItems.length);
                  return;
                }
                if (event.key === 'Escape') {
                  event.preventDefault();
                  setDismissedSlashDraft(chat.draft);
                  return;
                }
                if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey)) {
                  event.preventDefault();
                  const chosen = slashItems[Math.min(activeSlashIndex, slashItems.length - 1)];
                  if (chosen) selectSlashItem(chosen, event.key === 'Tab' ? 'tab' : 'enter');
                  return;
                }
              }
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                const isBtw = /^\/btw(?:\s|$)/i.test(chat.draft.trim());
                if (!chat.busy || isBtw) void submit();
              }
            }
          }} />
        <div className="mt-2 flex items-center justify-between gap-1 border-t border-border/55 pt-2">
          <div className="flex shrink-0 items-center gap-0.5 @sm:gap-1">
            <UploadControls onError={setError} />
            <Button
              size="icon-sm"
              variant="ghost"
              type="button"
              aria-label="选择已有文件"
              title="选择已有文件"
              className="size-7 @sm:size-8 shrink-0 rounded-full text-muted-foreground hover:bg-muted/70 hover:text-foreground"
              onClick={() => {
                const wb = useWorkbenchStore.getState();
                if (chat.activeSessionId) {
                  wb.openFileWorkbench('input');
                  return;
                }
                void chat.ensureSession()
                  .then(() => useWorkbenchStore.getState().openFileWorkbench('input'))
                  .catch(() => useWorkbenchStore.getState().openFileWorkbench('project'));
              }}
            >
              <FolderOpen className="size-4" />
            </Button>
            <PermissionModePicker />
          </div>
          <div className="ml-auto flex min-w-0 max-w-full items-center gap-0.5 @sm:gap-1.5">
            <ModelThinkingPicker />
            <VoiceInputButton field={field} />
            {chat.busy ? (
              <Button id="send-btn" size="icon-sm" className="size-7 @sm:size-8 shrink-0 rounded-full" variant="destructive" disabled={chat.stopSubmitting || chat.runStatus === 'stopping'} aria-label="停止" onClick={() => {
                setError(null); void chat.stopRun().catch((cause) => setError(cause instanceof Error ? cause.message : '停止失败，请重试。'));
              }}><Square className="size-3.5 fill-current" /></Button>
            ) : (
              <Button id="send-btn" size="icon-sm" className="ink-primary-btn size-7 @sm:size-8 shrink-0 rounded-full disabled:bg-secondary disabled:text-muted-foreground disabled:shadow-none disabled:opacity-100" disabled={chat.submitting || preparing || media.uploading > 0 || queuedMedia || mapWaiting || voicePhase === 'stopping' || (!chat.draft.trim() && !Object.keys(media.selected).length && !Object.keys(selectedFiles).length && !selectedMap && !chat.activeSkill && voicePhase !== 'listening')} aria-label="发送" onClick={() => { void submit(); }}><Send className="size-3.5" /></Button>
            )}
          </div>
        </div>
      </div>
    </div>
  </div>
  );
}
