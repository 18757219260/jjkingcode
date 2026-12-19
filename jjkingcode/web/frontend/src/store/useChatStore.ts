import { create } from 'zustand';
import { useShallow } from 'zustand/react/shallow';
import type { ClientCommand, ClientPromptCmd, FileReference, MapContextRef, ServerEvent, InteractionView, InteractionResponse } from '@/generated/protocol';
import { ApiError, apiRequest, getCsrfToken } from '@/lib/api';
import { parseServerEvent } from '@/lib/protocol';
import type { RollbackOptions, RollbackPreview, RollbackResult } from '@/lib/rollback';
import { applyUserInteraction, emptySession, isBusy, receiveEvent } from './chatReducer';
import type { InputDraft, SessionView } from './chatReducer';
import { useProjectStore } from './useProjectStore';

export type { ChatMessage, ToolCallItem, PendingPermission } from './chatReducer';

type State = {
  identityVersion: number;
  navigationVersion: number;
  activeSessionId: string | null;
  sessions: Record<string, SessionView>;
  homeDraft: string;
  sessionVersion: number;
  rollbackFocusNonce: number;
  reset: () => void;
  connectSession: (sid: string) => void;
  evictSession: (sid: string) => void;
  clearSessions: () => void;
  ensureSession: () => Promise<string>;
  disconnect: () => void;
  synchronise: () => Promise<void>;
  sendPrompt: (prompt: string, attachmentIds?: string[], displayText?: string, fileRefs?: FileReference[], mapContext?: MapContextRef) => Promise<string>;
  retryPrompt: (key: string) => Promise<void>;
  respondPermission: (requestId: string, granted: boolean) => Promise<void>;
  stopRun: (expectedRunId?: string | null) => Promise<void>;
  setActiveSkill: (skill: string | null) => void;
  setDraft: (text: string) => void;
  setGuide: (visible: boolean) => void;
  dismissNotice: (index: number) => void;
  dismissInteraction: (id: string) => void;
  setInteractionValue: (id: string, name: string, value: InputDraft[string]) => void;
  respondInteraction: (id: string, action: 'submit' | 'cancel', values?: InteractionResponse['values']) => Promise<void>;
  checkInteraction: (id: string) => Promise<void>;
  discardPending: (key: string) => void;
  previewRollback: (messageId: number) => Promise<RollbackPreview>;
  rollbackToMessage: (messageId: number, options: RollbackOptions) => Promise<RollbackResult>;
};

const EMPTY = emptySession();
let socket: WebSocket | null = null;
let generation = 0;
let reconnect: ReturnType<typeof setTimeout> | undefined;
let httpPoll: ReturnType<typeof setTimeout> | undefined;
let pollingGeneration: number | null = null;
let liveSnapshotVersion = 0;
let attempts = 0;
let creating: Promise<string> | null = null;
const requests = new Set<AbortController>();
const acknowledgements = new Map<string, ReturnType<typeof setTimeout>>();

function patch(sid: string, update: (view: SessionView) => SessionView) {
  useChatStore.setState((state) => {
    const currentView = state.sessions[sid] ?? emptySession();
    const updatedView = update(currentView);
    if (updatedView === currentView && state.sessions[sid]) return state;
    return { sessions: { ...state.sessions, [sid]: updatedView } };
  });
}

function current(sid: string, ticket: number): boolean {
  const state = useChatStore.getState();
  return ticket === generation && state.activeSessionId === sid;
}

function stopHttpPolling() {
  clearTimeout(httpPoll);
  httpPoll = undefined;
}

function detach() {
  generation++;
  clearTimeout(reconnect);
  reconnect = undefined;
  stopHttpPolling();
  pollingGeneration = null;
  creating = null;
  for (const timer of acknowledgements.values()) clearTimeout(timer);
  acknowledgements.clear();
  for (const controller of requests) controller.abort();
  requests.clear();
  const previous = socket;
  socket = null;
  previous?.close();
}

function markDisconnected(sid: string) {
  patch(sid, (view) => ({
    ...view, connected: false, ready: false,
    interactionReplies: Object.fromEntries(Object.entries(view.interactionReplies).map(([id, reply]) => [id, {
      ...reply, delivery: reply.delivery === 'submitting' ? 'unknown' as const : reply.delivery,
    }])),
    outbox: Object.fromEntries(Object.entries(view.outbox).map(([key, item]) => [key, {
      ...item, delivery: item.delivery === 'sending' ? 'unknown' as const : item.delivery,
    }])),
  }));
}

function consume(sid: string, event: ServerEvent, ticket: number) {
  if (!current(sid, ticket)) return;
  if (event.session_id !== sid) throw new Error('收到其他对话的消息。');
  patch(sid, (view) => receiveEvent(view, event));
  if (event.type === 'command_result') {
    // /model, /thinking, /permissions and /config change session settings shown by the pickers.
    void import('./useConfigStore')
      .then(({ useConfigStore }) => useConfigStore.getState().fetchConfig(sid))
      .catch(() => {});
  }
  for (const [key, timer] of acknowledgements) {
    if (!useChatStore.getState().sessions[sid]?.outbox[key]) {
      clearTimeout(timer);
      acknowledgements.delete(key);
    }
  }
}

function fail(sid: string, ticket: number, message: string) {
  if (current(sid, ticket)) patch(sid, (view) => ({
    ...view, error: message, notices: [...view.notices, message].slice(-20),
  }));
}

async function snapshot(sid: string, ticket: number) {
  const liveVersion = liveSnapshotVersion;
  const controller = new AbortController();
  requests.add(controller);
  try {
    const query = new URLSearchParams();
    for (const key of Object.keys(useChatStore.getState().sessions[sid]?.outbox ?? {})) query.append('pending_request_keys', key);
    const result = await apiRequest<unknown>(`/api/sessions/${encodeURIComponent(sid)}/snapshot?${query}`,
                                             { signal: controller.signal });
    const event = parseServerEvent(result);
    if (event.type !== 'ui_snapshot') throw new Error('服务器未返回对话内容。');
    // A recovered live subscription supersedes an older in-flight HTTP projection.
    if (liveVersion !== liveSnapshotVersion && socket?.readyState === WebSocket.OPEN
        && useChatStore.getState().sessions[sid]?.ready) return;
    consume(sid, event, ticket);
  } finally {
    requests.delete(controller);
  }
}

function scheduleHttpPolling(sid: string, ticket: number) {
  const healthy = () => socket?.readyState === WebSocket.OPEN && useChatStore.getState().sessions[sid]?.ready;
  if (!current(sid, ticket) || healthy() || httpPoll !== undefined || pollingGeneration === ticket) return;
  httpPoll = setTimeout(async () => {
    httpPoll = undefined;
    if (!current(sid, ticket) || healthy()) return;
    pollingGeneration = ticket;
    try {
      await snapshot(sid, ticket);
    } catch (error) {
      if (!current(sid, ticket)) return;
      fail(sid, ticket, error instanceof Error ? error.message : '同步失败，请稍后重试。');
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        detach();
        return;
      }
    } finally {
      if (pollingGeneration === ticket) {
        pollingGeneration = null;
        scheduleHttpPolling(sid, ticket);
      }
    }
  }, 2000);
}

function dial(sid: string, ticket: number) {
  if (!current(sid, ticket)) return;
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const connection = new WebSocket(`${protocol}//${location.host}/ws`);
  socket = connection;
  const ownsConnection = () => current(sid, ticket) && socket === connection;
  connection.onopen = () => {
    if (!ownsConnection()) return connection.close();
    patch(sid, (view) => ({ ...view, connected: true }));
    const view = useChatStore.getState().sessions[sid];
    connection.send(JSON.stringify({
      type: 'subscribe', session_id: sid, csrf_token: getCsrfToken() ?? '',
      event_stream: view.eventStream, event_cursor: view.eventCursor,
      pending_request_keys: Object.keys(view.outbox),
    }));
  };
  connection.onmessage = (message) => {
    if (!ownsConnection()) return;
    try {
      const event = parseServerEvent(JSON.parse(message.data));
      consume(sid, event, ticket);
      if (event.type === 'ui_snapshot') {
        liveSnapshotVersion++;
        attempts = 0;
        stopHttpPolling();
      }
    } catch {
      patch(sid, (view) => ({ ...view, ready: false, eventStream: null, eventCursor: 0 }));
      fail(sid, ticket, '连接同步中，后台任务不会中断。');
      connection.close(4000, 'Resync required');
    }
  };
  connection.onerror = () => connection.close();
  connection.onclose = (event) => {
    if (!ownsConnection()) return;
    socket = null;
    markDisconnected(sid);
    if ([1008, 4401, 4403, 4404].includes(event.code)) {
      fail(sid, ticket, event.code === 4404 ? '该对话已不存在，请选择其他对话。' : '连接已失效，请刷新页面。');
      detach();
      return;
    }
    scheduleHttpPolling(sid, ticket);
    const delay = Math.min(1000 * 2 ** attempts++, 10000) + Math.random() * 200;
    reconnect = setTimeout(() => dial(sid, ticket), delay);
  };
  scheduleHttpPolling(sid, ticket);
}

function acceptedHttp(sid: string, key: string, ticket: number) {
  if (!current(sid, ticket)) return;
  patch(sid, (view) => {
    const pending = view.outbox[key];
    if (!pending) return view;
    const outbox = { ...view.outbox };
    delete outbox[key];
    const nextReceipts: Record<string, 'accepted' | 'rejected'> = { ...view.receipts, [key]: 'accepted' };
    const receiptKeys = Object.keys(nextReceipts);
    if (receiptKeys.length > 128) {
      for (const oldKey of receiptKeys.slice(0, receiptKeys.length - 128)) delete nextReceipts[oldKey];
    }
    return {
      ...view, outbox, guideVisible: false,
      receipts: nextReceipts,
      activeSkill: view.activeSkill === pending.command.skill_name ? null : view.activeSkill,
    };
  });
}

async function sendHttp(command: ClientPromptCmd, ticket: number) {
  const sid = command.session_id;
  const controller = new AbortController();
  requests.add(controller);
  try {
    const slash = (command.prompt ?? '').startsWith('/') && !command.skill_name;
    if (!slash) {
      const result = await apiRequest<{ session_id: string; run_id: string | null }>('/api/prompt', {
        method: 'POST', body: JSON.stringify(commandBody(command)), signal: controller.signal,
      });
      if (result.session_id !== sid) throw new Error('返回结果与当前对话不匹配。');
      acceptedHttp(sid, command.request_key, ticket);
      if (current(sid, ticket)) await snapshot(sid, ticket);
      return;
    }
    const response = await fetch('/api/prompt', {
      method: 'POST', credentials: 'same-origin', signal: controller.signal,
      headers: { 'Content-Type': 'application/json', 'Accept': 'text/event-stream',
                 'X-CSRF-Token': getCsrfToken() ?? '' },
      body: JSON.stringify(commandBody(command)),
    });
    if (!response.ok || !response.body) throw new ApiError('命令发送失败。', response.status);
    acceptedHttp(sid, command.request_key, ticket);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const part = await reader.read();
      buffer += decoder.decode(part.value, { stream: !part.done });
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';
      for (const line of lines) {
        if (!line.startsWith('data: ')) continue;
        const value: unknown = JSON.parse(line.slice(6));
        if (typeof value === 'object' && value !== null && 'type' in value && value.type === 'done') continue;
        consume(sid, parseServerEvent(value), ticket);
      }
      if (part.done) {
        if (buffer.trim()) {
          for (const trailing of buffer.split('\n')) {
            if (!trailing.startsWith('data: ')) continue;
            const value: unknown = JSON.parse(trailing.slice(6));
            if (typeof value === 'object' && value !== null && 'type' in value && value.type === 'done') continue;
            consume(sid, parseServerEvent(value), ticket);
          }
        }
        break;
      }
    }
  } finally {
    requests.delete(controller);
  }
}

function commandBody(command: ClientPromptCmd) {
  const { type: _, ...body } = command;
  return body;
}

async function dispatch(command: ClientPromptCmd, ticket: number) {
  const sid = command.session_id;
  if (!current(sid, ticket)) return;
  try {
    if (socket?.readyState === WebSocket.OPEN && useChatStore.getState().sessions[sid].ready) {
      socket.send(JSON.stringify(command));
      const timer = setTimeout(() => {
        if (current(sid, ticket) && useChatStore.getState().sessions[sid]?.outbox[command.request_key]?.delivery === 'sending') {
          socket?.close(4000, 'Delivery acknowledgement missing');
        }
      }, 15000);
      acknowledgements.set(command.request_key, timer);
    } else {
      await sendHttp(command, ticket);
    }
  } catch (error) {
    if (!current(sid, ticket)) return;
    const rejected = error instanceof ApiError && error.status >= 400 && error.status < 500;
    patch(sid, (view) => {
      const pending = view.outbox[command.request_key];
      if (!pending) return view;
      return {
        ...view, draft: view.draft || pending.draft,
        outbox: { ...view.outbox, [command.request_key]: {
          ...pending, delivery: rejected ? 'rejected' : 'unknown',
        } },
      };
    });
    fail(sid, ticket, error instanceof Error ? error.message : '发送结果未确认，请重试。');
  }
}

async function readInteraction(sid: string, id: string, ticket: number): Promise<InteractionView | null> {
  const controller = new AbortController();
  requests.add(controller);
  try {
    const interaction = await apiRequest<InteractionView>(`/api/interactions/${encodeURIComponent(id)}`,
      { signal: controller.signal });
    if (!current(sid, ticket)) return null;
    if (interaction.interaction_id !== id || interaction.session_id !== sid) throw new Error('表单状态不一致，请刷新页面。');
    patch(sid, (view) => applyUserInteraction(view, interaction));
    return interaction;
  } finally { requests.delete(controller); }
}

export const useChatStore = create<State>()((set, get) => ({
  identityVersion: 0, navigationVersion: 0, activeSessionId: null, sessions: {}, homeDraft: '', sessionVersion: 0, rollbackFocusNonce: 0,
  reset() {
    detach();
    attempts = 0;
    set({ identityVersion: get().identityVersion + 1, navigationVersion: generation,
      activeSessionId: null, sessions: {}, homeDraft: '', sessionVersion: 0, rollbackFocusNonce: 0 });
  },
  connectSession(sid) {
    if (get().activeSessionId === sid && socket && socket.readyState <= WebSocket.OPEN) return;
    const old = get().activeSessionId;
    if (old) { markDisconnected(old); patch(old, (view) => ({ ...view, guideVisible: false })); }
    detach();
    attempts = 0;
    set({ activeSessionId: sid, navigationVersion: generation });
    patch(sid, (view) => ({ ...view, ready: false, connected: false, error: null }));
    dial(sid, generation);
  },
  async ensureSession() {
    if (get().activeSessionId) return get().activeSessionId!;
    if (creating) return creating;
    const ticket = generation;
    const projectId = useProjectStore.getState().activeProjectId;
    const controller = new AbortController();
    requests.add(controller);
    const stillCurrent = () => generation === ticket
      && useProjectStore.getState().activeProjectId === projectId;
    const pending = (async () => {
      let result: { session_id: string };
      try {
        result = await apiRequest<{ session_id: string }>('/api/prompt', {
          method: 'POST', body: JSON.stringify({ prompt: '', session_id: '', ...(projectId ? { project_id: projectId } : {}) }),
          signal: controller.signal,
        });
      } catch (error) {
        if (!stillCurrent()) throw new Error('已切换项目或对话，消息未发送。');
        throw error;
      } finally {
        requests.delete(controller);
      }
      if (!stillCurrent() || get().activeSessionId) {
        throw new Error('已切换项目或对话，消息未发送。');
      }
      const draft = get().homeDraft;
      get().connectSession(result.session_id);
      patch(result.session_id, (view) => ({ ...view, draft }));
      set({ homeDraft: '', sessionVersion: get().sessionVersion + 1 });
      return result.session_id;
    })();
    creating = pending;
    try { return await pending; }
    finally { if (creating === pending) creating = null; }
  },
  disconnect() {
    const sid = get().activeSessionId;
    if (sid) { markDisconnected(sid); patch(sid, (view) => ({ ...view, guideVisible: false })); }
    detach();
    set({ activeSessionId: null, navigationVersion: generation });
  },
  evictSession(sid) {
    if (get().activeSessionId === sid) get().disconnect();
    set((state) => {
      if (!(sid in state.sessions)) return state;
      const sessions = { ...state.sessions };
      delete sessions[sid];
      return { sessions };
    });
  },
  clearSessions() {
    detach();
    set({ activeSessionId: null, navigationVersion: generation, sessions: {} });
  },
  async synchronise() {
    const sid = get().activeSessionId;
    const ticket = generation;
    if (sid) {
      try { await snapshot(sid, ticket); }
      catch (error) { fail(sid, ticket, error instanceof Error ? error.message : '同步失败，请重试。'); }
    }
  },
  async sendPrompt(prompt, attachmentIds = [], displayText, fileRefs = [], mapContext) {
    if (!prompt.trim() && !attachmentIds.length && !fileRefs.length && !mapContext && !get().sessions[get().activeSessionId ?? '']?.activeSkill) {
      throw new Error('请输入内容、选择文件或技能。');
    }
    const before = get().activeSessionId;
    const ticketBefore = generation;
    const selected = before ? get().sessions[before]?.activeSkill ?? null : null;
    const sid = await get().ensureSession();
    if (sid !== get().activeSessionId || (before && generation !== ticketBefore)) return '';
    const ticket = generation;
    const view = get().sessions[sid];
    const refSignature = (refs: FileReference[] = []) => refs.map((ref) => [ref.kind, ref.id, ref.sha256]);
    const mapSignature = (reference?: MapContextRef | null) => reference ? [reference.packet_id, reference.sha256] : null;
    const fingerprint = JSON.stringify([prompt, attachmentIds, selected, refSignature(fileRefs), mapSignature(mapContext)]);
    const existing = Object.entries(view.outbox).find(([, item]) =>
      JSON.stringify([item.command.prompt ?? '', item.command.attachment_ids ?? [], item.command.skill_name ?? null, refSignature(item.command.file_refs), mapSignature(item.command.map_context)]) === fingerprint
      && item.delivery !== 'rejected');
    if (existing) {
      await get().retryPrompt(existing[0]);
      return existing[0];
    }
    if (isBusy(view)) throw new Error('当前有任务正在运行，请等待完成或先停止。');
    if (Object.keys(view.outbox).length >= 128) throw new Error('待发送消息过多，请先处理或清理提示。');
    const key = crypto.randomUUID();
    const command: ClientPromptCmd = {
      type: 'prompt', session_id: sid, request_key: key, prompt,
      attachment_ids: [...attachmentIds], skill_name: selected,
      ...(fileRefs.length ? { file_refs: fileRefs.map((ref) => ({ kind: ref.kind, id: ref.id, sha256: ref.sha256 })) } : {}),
      ...(mapContext ? { map_context: { packet_id: mapContext.packet_id, sha256: mapContext.sha256 } } : {}),
    };
    patch(sid, (previous) => ({
      ...previous, draft: previous.draft === prompt ? '' : previous.draft,
      outbox: { ...previous.outbox, [key]: {
        command, draft: prompt, displayText: displayText ?? (prompt.trim() ||
          (mapContext ? fileRefs.length || attachmentIds.length ? '请处理所选输入。' : '请处理所选地图范围。'
            : fileRefs.length ? attachmentIds.length ? '请处理所选附件和资料文件。' : '请处理所选资料文件。'
            : attachmentIds.length ? '请整理所选附件内容。' : `请使用 ${selected}。`)),
        delivery: 'sending', echoed: false,
      } },
    }));
    if (!view.ready) {
      try { await snapshot(sid, ticket); }
      catch (error) {
        if (!current(sid, ticket)) return key;
        fail(sid, ticket, error instanceof Error ? error.message : '无法恢复对话状态，请重试。');
        patch(sid, (previous) => {
          const pending = previous.outbox[key];
          if (!pending) return previous;
          return { ...previous, draft: previous.draft || prompt,
            outbox: { ...previous.outbox, [key]: { ...pending, delivery: 'rejected' } } };
        });
        return key;
      }
    }
    if (!current(sid, ticket) || !get().sessions[sid]?.outbox[key]) return key;
    await dispatch(command, ticket);
    return key;
  },
  async retryPrompt(key) {
    const sid = get().activeSessionId;
    if (!sid) return;
    const ticket = generation;
    const pending = get().sessions[sid]?.outbox[key];
    if (!pending) return;
    await snapshot(sid, ticket);
    if (!current(sid, ticket) || !get().sessions[sid].outbox[key]) return;
    if (isBusy(get().sessions[sid])) throw new Error('当前仍有任务在运行，请稍后再试。');
    if ((pending.command.prompt ?? '').startsWith('/') && !pending.command.skill_name && pending.delivery === 'unknown') {
      throw new Error('命令发送结果未确认，请先查看历史后再决定是否重发。');
    }
    patch(sid, (view) => ({ ...view, outbox: { ...view.outbox, [key]: { ...pending, delivery: 'sending' } } }));
    await dispatch(pending.command, ticket);
  },
  async respondPermission(requestId, granted) {
    const sid = get().activeSessionId;
    if (!sid) return;
    const ticket = generation;
    const pending = get().sessions[sid]?.pendingPermission;
    if (!pending || pending.request_id !== requestId) throw new Error('确认请求已过期。');
    patch(sid, (view) => ({ ...view, approvalSubmitting: requestId }));
    const command: ClientCommand = { type: 'approve', session_id: sid, run_id: pending.run_id, request_id: requestId, granted };
    try {
      if (socket?.readyState === WebSocket.OPEN && get().sessions[sid].ready) socket.send(JSON.stringify(command));
      else {
        await apiRequest('/api/approve', { method: 'POST', body: JSON.stringify({
          session_id: sid, run_id: pending.run_id, request_id: requestId, granted,
        }) });
        await snapshot(sid, ticket);
      }
    } catch (error) {
      if (current(sid, ticket)) {
        patch(sid, (view) => ({ ...view, approvalSubmitting: null }));
        fail(sid, ticket, error instanceof Error ? error.message : '操作未确认，请刷新页面。');
      }
    }
  },
  async stopRun(expectedRunId) {
    const sid = get().activeSessionId;
    if (!sid) return;
    const view = get().sessions[sid];
    const runId = expectedRunId === undefined ? view.state?.run_id ?? null : expectedRunId;
    if (!isBusy(view) || runId !== (view.state?.run_id ?? null)) throw new Error('该任务已结束。');
    const ticket = generation;
    patch(sid, (previous) => ({ ...previous, stopSubmitting: true }));
    try {
      if (socket?.readyState === WebSocket.OPEN && view.ready) {
        socket.send(JSON.stringify({ type: 'stop', session_id: sid, run_id: runId }));
      } else {
        await apiRequest('/api/stop', { method: 'POST', body: JSON.stringify({ session_id: sid, run_id: runId }) });
        await snapshot(sid, ticket);
      }
    } catch (error) {
      if (current(sid, ticket)) {
        patch(sid, (previous) => ({ ...previous, stopSubmitting: false }));
        fail(sid, ticket, error instanceof Error ? error.message : '停止未确认，请检查状态。');
      }
    }
  },
  setActiveSkill(skill) {
    const sid = get().activeSessionId;
    if (sid) patch(sid, (view) => ({ ...view, activeSkill: skill }));
  },
  setDraft(text) {
    const sid = get().activeSessionId;
    if (sid) patch(sid, (view) => ({ ...view, draft: text }));
    else set({ homeDraft: text });
  },
  setGuide(visible) {
    const sid = get().activeSessionId;
    if (sid) patch(sid, (view) => ({ ...view, guideVisible: visible }));
  },
  dismissNotice(index) {
    const sid = get().activeSessionId;
    if (sid) patch(sid, (view) => ({
      ...view,
      error: null,
      notices: view.notices.filter((_, i) => i !== index),
    }));
  },
  discardPending(key) {
    const sid = get().activeSessionId;
    if (sid) patch(sid, (view) => {
      const outbox = { ...view.outbox };
      delete outbox[key];
      return { ...view, outbox };
    });
  },
  setInteractionValue(id, name, value) {
    const sid = get().activeSessionId;
    if (!sid) return;
    patch(sid, (view) => {
      const interaction = view.userInteractions.find((item) => item.interaction_id === id);
      const reply = view.interactionReplies[id];
      if (interaction?.status !== 'pending' || !interaction.form?.fields.some((field) => field.name === name)
          || reply?.delivery === 'submitting' || reply?.delivery === 'unknown') return view;
      return { ...view, interactionReplies: { ...view.interactionReplies, [id]: {
        values: { ...reply?.values, [name]: value }, delivery: 'draft',
      } } };
    });
  },
  async checkInteraction(id) {
    const sid = get().activeSessionId;
    if (sid) await readInteraction(sid, id, generation);
  },
  async respondInteraction(id, action, values = {}) {
    const sid = get().activeSessionId;
    if (!sid) return;
    const ticket = generation;
    let view = get().sessions[sid];
    const previous = view.interactionReplies[id];
    if (previous?.delivery === 'submitting') return;
    if (previous?.attempt) {
      const verified = await readInteraction(sid, id, ticket);
      if (!verified || verified.status !== 'pending') return;
      view = get().sessions[sid];
      if (view.interactionReplies[id]?.delivery === 'submitting') return;
    }
    const interaction = view.userInteractions.find((item) => item.interaction_id === id);
    if (interaction?.status !== 'pending' || interaction.expires_at * 1000 <= Date.now()) throw new Error('表单已过期，请刷新页面。');
    if (isBusy(view)) throw new Error('当前有任务正在运行，填写内容已保留。');
    const body: InteractionResponse = previous?.delivery === 'unknown' && previous.attempt ? previous.attempt : {
      action, values: action === 'cancel' ? {} : structuredClone(values), version: 1,
      schema_sha256: interaction.schema_sha256, request_key: crypto.randomUUID(),
    };
    const draft: InputDraft = previous?.values ?? {};
    patch(sid, (currentView) => ({ ...currentView, interactionReplies: {
      ...currentView.interactionReplies, [id]: { values: draft, attempt: body, delivery: 'submitting' },
    } }));
    const controller = new AbortController();
    requests.add(controller);
    try {
      await apiRequest(`/api/interactions/${encodeURIComponent(id)}/responses`, {
        method: 'POST', body: JSON.stringify(body), signal: controller.signal,
      });
      if (!current(sid, ticket)) return;
      const verified = await readInteraction(sid, id, ticket);
      if (verified?.status === 'pending') throw new Error('提交未确认，请重试。');
    } catch (error) {
      if (!current(sid, ticket)) return;
      const rejected = error instanceof ApiError && error.status >= 400 && error.status < 500;
      patch(sid, (currentView) => {
        const reply = currentView.interactionReplies[id];
        if (!reply || reply.attempt?.request_key !== body.request_key) return currentView;
        return { ...currentView, interactionReplies: { ...currentView.interactionReplies, [id]: {
          ...reply, delivery: rejected ? 'rejected' : 'unknown',
          error: error instanceof Error ? error.message : '提交状态未知，请先检查。',
        } } };
      });
      if (rejected) {
        try { await readInteraction(sid, id, ticket); } catch { /* Keep the draft and original attempt. */ }
      }
    } finally { requests.delete(controller); }
  },
  dismissInteraction(id) {
    const sid = get().activeSessionId;
    if (sid) patch(sid, (view) => ({ ...view,
      interactions: view.interactions.map((item) => item.id === id ? { ...item, submitted: true } : item),
    }));
  },
  async previewRollback(messageId) {
    const sid = get().activeSessionId;
    if (!sid) throw new Error('当前没有活动对话。');
    const query = new URLSearchParams({ message_id: String(messageId) });
    return apiRequest<RollbackPreview>(`/api/sessions/${encodeURIComponent(sid)}/rollback/preview?${query}`);
  },
  async rollbackToMessage(messageId, options) {
    const sid = get().activeSessionId;
    if (!sid) throw new Error('当前没有活动对话。');
    const ticket = generation;
    const result = await apiRequest<RollbackResult>(`/api/sessions/${encodeURIComponent(sid)}/rollback`, {
      method: 'POST',
      body: JSON.stringify({
        message_id: messageId,
        revert_files: options.revert_files,
        revert_agri: options.revert_agri,
        force_file_conflicts: Boolean(options.force_file_conflicts),
      }),
    });
    if (current(sid, ticket)) {
      const wsOpen = socket?.readyState === WebSocket.OPEN && get().sessions[sid]?.ready;
      if (!wsOpen) {
        await snapshot(sid, ticket);
      }
    }
    if (current(sid, ticket)) {
      const skippedNotes: string[] = [];
      if (result.skipped_files.length) {
        skippedNotes.push(`以下文件未覆盖：${result.skipped_files.map((item) => item.path).join('、')}`);
      }
      if (result.skipped_agri.length) {
        skippedNotes.push(`部分农事记录因后续已有变更未撤销（${result.skipped_agri.length} 条）`);
      }
      patch(sid, (view) => ({
        ...view,
        draft: result.restored_prompt,
        error: null,
        usage: null,
        resourceVersion: view.resourceVersion + 1,
        draftVersion: view.draftVersion + 1,
        notices: skippedNotes.length ? [...view.notices, ...skippedNotes].slice(-20) : view.notices,
      }));
      set((state) => ({ rollbackFocusNonce: state.rollbackFocusNonce + 1 }));
    }
    return result;
  },
}));

export function useActiveChat() {
  const sid = useChatStore((state) => state.activeSessionId);
  const view = useChatStore((state) => sid ? state.sessions[sid] ?? EMPTY : EMPTY);
  const homeDraft = useChatStore((state) => state.homeDraft);
  const actions = useChatStore(useShallow((state) => ({
    sendPrompt: state.sendPrompt, respondPermission: state.respondPermission,
    stopRun: state.stopRun, setActiveSkill: state.setActiveSkill, setDraft: state.setDraft,
    setGuide: state.setGuide, ensureSession: state.ensureSession, retryPrompt: state.retryPrompt,
    dismissNotice: state.dismissNotice, dismissInteraction: state.dismissInteraction, synchronise: state.synchronise,
    discardPending: state.discardPending, setInteractionValue: state.setInteractionValue,
    respondInteraction: state.respondInteraction, checkInteraction: state.checkInteraction,
    previewRollback: state.previewRollback, rollbackToMessage: state.rollbackToMessage,
  })));
  return { ...view, ...actions, activeSessionId: sid, draft: sid ? view.draft : homeDraft,
    busy: isBusy(view), runStatus: view.state?.run_status ?? (view.ready ? 'idle' : 'connecting'),
    submitting: Object.values(view.outbox).some((item) => item.delivery === 'sending') };
}
