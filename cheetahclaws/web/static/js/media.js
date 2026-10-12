/* Session-bound file and explicitly user-authorized microphone entry. */
(() => {
  const MAX_BYTES = 8 * 1024 * 1024;
  const MAX_RECORDING_BYTES = 7 * 1024 * 1024;
  const ACCEPTED = new Map([
    ['.txt', ['text/plain']], ['.csv', ['text/csv', 'application/vnd.ms-excel']],
    ['.json', ['application/json']], ['.pdf', ['application/pdf']],
    ['.xlsx', ['application/vnd.openxmlformats-officedocument.spreadsheetml.sheet']],
    ['.png', ['image/png']], ['.jpg', ['image/jpeg']], ['.jpeg', ['image/jpeg']],
    ['.webm', ['audio/webm']], ['.ogg', ['audio/ogg', 'audio/opus']],
    ['.wav', ['audio/wav', 'audio/x-wav']], ['.mp3', ['audio/mpeg']],
    ['.m4a', ['audio/mp4', 'audio/x-m4a']], ['.mp4', ['audio/mp4', 'video/mp4']],
  ]);

  function element(tag, text, cls) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }

  function base64(bytes) {
    let binary = '';
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
    }
    return btoa(binary);
  }

  function extension(name) {
    const idx = name.lastIndexOf('.');
    return idx >= 0 ? name.slice(idx).toLowerCase() : '';
  }

  Object.assign(ChatApp.prototype, {
    _mediaStatus(message, isError = false) {
      const target = document.getElementById('media-status');
      if (!target) return;
      target.textContent = message;
      target.setAttribute('role', isError ? 'alert' : 'status');
    },

    async _mediaEnsureSession() {
      if (this._agriEnsureSession) return this._agriEnsureSession();
      throw new Error('农事会话暂不可用。');
    },

    _mediaAddCard(attachment, fileName, contentType, sessionId = this.sessionId) {
      if (!sessionId || sessionId !== this.sessionId) return null;
      const messages = document.getElementById('messages');
      const card = element('article', undefined, 'msg assistant agri-card media-attachment');
      card.dataset.attachmentId = attachment.id || '';
      card.dataset.sessionId = sessionId;
      card.appendChild(element('strong', fileName || attachment.filename || '附件'));
      const status = element('p', this._mediaStatusText(attachment.status), 'agri-muted');
      status.dataset.attachmentStatus = 'true';
      card.appendChild(status);
      if ((contentType || attachment.content_type || '').startsWith('audio/')) {
        const audio = document.createElement('audio');
        audio.controls = true;
        audio.preload = 'metadata';
        audio.src = `/api/agri/attachments/${encodeURIComponent(attachment.id)}`;
        audio.style.width = '100%';
        card.appendChild(audio);
        const transcribe = element('button', '云端语音转写');
        transcribe.type = 'button';
        transcribe.dataset.mediaAction = 'transcribe';
        transcribe.addEventListener('click', () => this._mediaTranscribe(attachment, card));
        card.appendChild(transcribe);
        const edit = element('button', '手工记录或校对转写');
        edit.type = 'button';
        edit.addEventListener('click', () => this._mediaEditor(attachment, card));
        card.appendChild(edit);
      } else if ((contentType || attachment.content_type || '').startsWith('image/')) {
        const image = document.createElement('img');
        image.src = `/api/agri/attachments/${encodeURIComponent(attachment.id)}`;
        image.alt = fileName || '农事附件图片';
        image.style.maxWidth = '100%';
        image.loading = 'lazy';
        card.appendChild(image);
      } else {
        const link = document.createElement('a');
        link.href = `/api/agri/attachments/${encodeURIComponent(attachment.id)}`;
        link.textContent = '打开或下载附件';
        link.rel = 'noopener';
        link.target = '_blank';
        card.appendChild(link);
      }
      const mediaType = contentType || attachment.content_type || '';
      const documentType = mediaType === 'application/pdf' || extension(fileName || attachment.filename || '') === '.xlsx';
      if (mediaType.startsWith('image/') || documentType) {
        const extract = element('button', mediaType.startsWith('image/') ? '云端图片识别' : '本地提取文字');
        extract.type = 'button';
        extract.dataset.mediaAction = 'extract';
        extract.addEventListener('click', () => this._mediaProcess(attachment, card, 'extract'));
        card.appendChild(extract);
        const edit = element('button', '手工整理或校对文字');
        edit.type = 'button';
        edit.addEventListener('click', () => this._mediaEditor(attachment, card));
        card.appendChild(edit);
      }
      if (attachment.metadata && attachment.metadata.error) {
        card.appendChild(element('p', attachment.metadata.error, 'agri-muted'));
      }
      if (attachment.text) {
        const detail = document.createElement('details');
        detail.appendChild(element('summary', '查看可提取文本'));
        detail.appendChild(element('pre', attachment.text, 'agri-card'));
        card.appendChild(detail);
        card.appendChild(element('p', attachment.metadata?.review_required && attachment.status !== 'transcript_reviewed'
          ? '云端识别文字须先校对并保存，再建立农事草稿。'
          : '文字已准备，尚未建立草稿；请点击下方按钮继续。', 'agri-muted'));
      } else if (mediaType.startsWith('audio/')) {
        card.appendChild(element('p', '音频仅保存到本应用；点击云端转写并同意外发后才发送到阿里云Qwen，转写结果需校对。', 'agri-muted'));
      } else if (documentType) {
        card.appendChild(element('p', 'PDF/XLSX在本地提取，不上传云端；扫描PDF或无法读取的文件可手工整理。', 'agri-muted'));
      } else if (mediaType.startsWith('image/')) {
        card.appendChild(element('p', '图片仅保存到本应用；点击云端识别并同意外发后才发送到智谱，识别结果需人工校对。', 'agri-muted'));
      } else {
        card.appendChild(element('p', '附件已上传；是否已提取请以上方状态为准，不会仅凭上传就视为理解。', 'agri-muted'));
      }
      const use = element('button', '作为农事来源');
      use.type = 'button';
      use.addEventListener('click', () => {
        if (sessionId !== this.sessionId) return;
        const current = (this._mediaAttachmentsBySession && this._mediaAttachmentsBySession.get(sessionId) || [])
          .find((item) => item.id === attachment.id) || attachment;
        this._mediaRememberTranscript(sessionId, current);
        if (this.openAgriView) this.openAgriView('record');
      });
      card.appendChild(use);
      messages.appendChild(card);
      messages.scrollTop = messages.scrollHeight;
      return card;
    },

    _mediaStatusText(status) {
      const labels = {
        pending: '等待处理', uploaded_pending: '已上传，等待处理', uploaded: '已上传，尚待提取',
        text_extracted: '文本已提取，尚未进入草稿', extracted: '已提取文本',
        transcript_reviewed: '校对文本已保存', transcribed: '已有转写，等待你校对',
        transcribed_unreviewed: '转写完成，等待校对', vision_unreviewed: '图片识别完成，等待校对',
        processing: '正在处理', processing_failed: '处理失败，原附件已保留',
        recognition_partial: '只获得部分文字，请核对原附件', needs_ocr: '未提取到文字，请手工整理或使用OCR',
        empty_document: '文档没有可提取文字',
        not_ready: '处理能力尚未接入；内容未提取', error: '处理失败',
      };
      return labels[status] || `附件状态：${status || '待确认'}`;
    },

    async _mediaUpload(file, expectedSessionId = null) {
      if (!file || file.size <= 0) throw new Error('文件为空。');
      if (file.size > MAX_BYTES) throw new Error('单个附件不能超过 8 MB。');
      const suffix = extension(file.name);
      const types = ACCEPTED.get(suffix);
      const mime = (file.type || (types && types[0]) || '').split(';', 1)[0].toLowerCase();
      if (!types || !types.includes(mime)) throw new Error('文件类型与扩展名不匹配，暂不支持上传。');
      const sessionId = expectedSessionId || await this._mediaEnsureSession();
      if (sessionId !== this.sessionId) throw new Error('会话已切换，附件未发送。');
      const controller = new AbortController();
      if (!this._mediaRequestsBySession) this._mediaRequestsBySession = new Map();
      const requests = this._mediaRequestsBySession.get(sessionId) || new Set();
      requests.add(controller);
      this._mediaRequestsBySession.set(sessionId, requests);
      this._mediaStatus('正在安全上传…');
      try {
        const bytes = new Uint8Array(await file.arrayBuffer());
        if (controller.signal.aborted || sessionId !== this.sessionId) return null;
        const payload = await this._agriRequest('/attachments', {
          method: 'POST', signal: controller.signal, body: JSON.stringify({
            session_id: sessionId, filename: file.name,
            content_type: mime, data_base64: base64(bytes),
          }),
        });
        const attachment = payload.attachment || {};
        if (!this._mediaAttachmentsBySession) this._mediaAttachmentsBySession = new Map();
        const known = this._mediaAttachmentsBySession.get(sessionId) || [];
        known.push({...attachment, filename: attachment.filename || file.name,
          content_type: attachment.content_type || mime});
        this._mediaAttachmentsBySession.set(sessionId, known);
        if (sessionId === this.sessionId && !controller.signal.aborted) {
          this._mediaAddCard(attachment, file.name, mime, sessionId);
          this._mediaStatus('附件已上传，可继续整理农事草稿。');
        }
        return attachment;
      } finally {
        requests.delete(controller);
      }
    },

    _mediaUpdateAttachment(sessionId, attachment) {
      if (sessionId !== this.sessionId || !attachment.id) return;
      if (!this._mediaAttachmentsBySession) this._mediaAttachmentsBySession = new Map();
      const items = this._mediaAttachmentsBySession.get(sessionId) || [];
      const index = items.findIndex((item) => item.id === attachment.id);
      if (index < 0) items.push(attachment);
      else items[index] = {...items[index], ...attachment};
      this._mediaAttachmentsBySession.set(sessionId, items);
      const pending = this._agriPendingAttachmentsBySession?.get(sessionId) || [];
      const selected = pending.findIndex((item) => item.id === attachment.id);
      if (selected >= 0) pending[selected] = {...pending[selected], ...attachment};
    },

    _mediaRememberTranscript(sessionId, attachment) {
      if (sessionId !== this.sessionId || !attachment.id) return;
      if (!this._agriPendingAttachmentsBySession) this._agriPendingAttachmentsBySession = new Map();
      const pending = this._agriPendingAttachmentsBySession.get(sessionId) || [];
      const index = pending.findIndex((item) => item.id === attachment.id);
      if (index < 0) pending.push(attachment);
      else pending[index] = {...pending[index], ...attachment};
      this._agriPendingAttachmentsBySession.set(sessionId, pending);
      this._agriPendingAttachments = pending;
      this._agriSourceBuffer = attachment.text || this._agriSourceBuffer || '';
    },

    _mediaEditor(attachment, card, initialText = '') {
      if (card.querySelector('[data-transcript-editor]')) return;
      const sessionId = card.dataset.sessionId;
      const transcript = document.createElement('textarea');
      transcript.dataset.transcriptEditor = 'true';
      transcript.value = initialText || attachment.text || '';
      transcript.setAttribute('aria-label', '附件文字校对');
      transcript.placeholder = '可手工整理或校对；文字保存后才会作为农事来源。';
      const save = element('button', '保存校对文本');
      save.type = 'button';
      save.addEventListener('click', async () => {
        if (sessionId !== this.sessionId) return;
        if (!transcript.value.trim()) {
          this._mediaStatus('请先输入或校对录音内容。', true);
          return;
        }
        const controller = new AbortController();
        if (!this._mediaRequestsBySession) this._mediaRequestsBySession = new Map();
        const requests = this._mediaRequestsBySession.get(sessionId) || new Set();
        requests.add(controller);
        this._mediaRequestsBySession.set(sessionId, requests);
        save.disabled = true;
        try {
          const response = await this._agriRequest(`/attachments/${encodeURIComponent(attachment.id)}/transcript`, {
            method: 'POST', signal: controller.signal,
            body: JSON.stringify({text: transcript.value.trim()}),
          });
          if (controller.signal.aborted || sessionId !== this.sessionId || !card.isConnected) return;
          const saved = {...attachment, ...response.attachment,
            text: response.attachment?.text || transcript.value.trim()};
          this._mediaUpdateAttachment(sessionId, saved);
          this._mediaRememberTranscript(sessionId, saved);
          const status = card.querySelector('[data-attachment-status]');
          if (status) status.textContent = '文本已校对并保存为农事来源。';
          this._mediaStatus('校对文本已保存；仍需建立草稿并确认。');
        } catch (error) {
          if (error.name !== 'AbortError' && sessionId === this.sessionId) {
            this._mediaStatus(error.message || '校对文本保存失败。', true);
          }
        } finally {
          requests.delete(controller);
          if (sessionId === this.sessionId && card.isConnected) save.disabled = false;
        }
      });
      card.append(transcript, save);
      return transcript;
    },

    async _mediaTranscribe(attachment, card) {
      return this._mediaProcess(attachment, card, 'transcribe');
    },

    async _mediaProcess(attachment, card, action) {
      const sessionId = card.dataset.sessionId;
      if (sessionId !== this.sessionId || !card.isConnected) return;
      const button = card.querySelector(`[data-media-action="${action}"]`);
      if (button && button.disabled) return;
      const isAudio = action === 'transcribe';
      const isCloud = isAudio || (attachment.content_type || '').startsWith('image/');
      if (isCloud && !window.confirm(isAudio
          ? '此音频将发送到阿里云进行Qwen语音转写，可能产生云服务费用。识别后需校对，且不会自动保存正式农事记录。是否同意？'
          : '此图片将发送到智谱进行识别，可能产生云服务费用。识别后需校对，且不会自动保存正式农事记录。是否同意？')) {
        this._mediaStatus('已取消云端处理；原附件仍保留，可手工整理。');
        return;
      }
      if (button) button.disabled = true;
      const controller = new AbortController();
      if (!this._mediaRequestsBySession) this._mediaRequestsBySession = new Map();
      const requests = this._mediaRequestsBySession.get(sessionId) || new Set();
      requests.add(controller);
      this._mediaRequestsBySession.set(sessionId, requests);
      this._mediaStatus(isAudio ? '正在调用阿里云Qwen语音转写…'
        : isCloud ? '正在调用智谱图片识别…' : '正在本地提取文档文字，不发送到云端…');
      try {
        const payload = await this._agriRequest(`/attachments/${encodeURIComponent(attachment.id)}/${action}`, {
          method: 'POST', signal: controller.signal,
          body: JSON.stringify(isCloud ? {cloud_consent: true} : {}),
        });
        if (controller.signal.aborted || sessionId !== this.sessionId || !card.isConnected) return;
        const result = {...attachment, ...payload.attachment};
        this._mediaUpdateAttachment(sessionId, result);
        this._mediaEditor(result, card, result.text || '');
        const status = card.querySelector('[data-attachment-status]');
        if (status) status.textContent = this._mediaStatusText(result.status);
        this._mediaStatus(result.text
          ? isCloud ? '识别已完成，请校对并保存；尚未建立农事草稿。' : '本地提取完成，可核对文字后建立农事草稿。'
          : '未提取到文字，原附件已保留，可手工整理。');
      } catch (error) {
        if (error.name !== 'AbortError' && sessionId === this.sessionId && card.isConnected) {
          this._mediaStatus(error.message || '处理失败，原附件已保留，可手工整理。', true);
          this._mediaEditor(attachment, card, error.details?.partial_text || '');
        }
      } finally {
        requests.delete(controller);
        if (button && card.isConnected) button.disabled = false;
      }
    },

    async _mediaStartRecording() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
        this._mediaStatus('此浏览器不支持网页录音；仍可选择已有音频文件。', true);
        return;
      }
      try {
        const generation = this._mediaGeneration || 0;
        const sessionId = await this._mediaEnsureSession();
        if (sessionId !== this.sessionId || generation !== (this._mediaGeneration || 0)) return;
        // Microphone access is requested only in response to this button click.
        const stream = await navigator.mediaDevices.getUserMedia({audio: true});
        if (sessionId !== this.sessionId || generation !== (this._mediaGeneration || 0)) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        let recorder;
        try { recorder = new MediaRecorder(stream, {audioBitsPerSecond: 32000}); }
        catch (_) { recorder = new MediaRecorder(stream); }
        this._mediaStream = stream;
        this._mediaRecorder = recorder;
        this._mediaRecordingSession = sessionId;
        this._mediaChunks = [];
        this._mediaRecordingBytes = 0;
        this._mediaAutoStoppedForSize = false;
        recorder.addEventListener('dataavailable', (event) => {
          if (!event.data || !event.data.size) return;
          const nextSize = (this._mediaRecordingBytes || 0) + event.data.size;
          if (nextSize > MAX_RECORDING_BYTES) {
            this._mediaAutoStoppedForSize = true;
            this._mediaStatus('录音已达到 7 MB 安全上限，已自动停止并上传此前录到的内容。', true);
            if (recorder.state !== 'inactive') this._mediaStopRecording();
            return;
          }
          this._mediaRecordingBytes = nextSize;
          this._mediaChunks.push(event.data);
        });
        recorder.addEventListener('stop', async () => {
          stream.getTracks().forEach((track) => track.stop());
          if (this._mediaStream === stream) this._mediaStream = null;
          const discard = this._mediaDiscardRecorder === recorder;
          if (this._mediaDiscardRecorder === recorder) this._mediaDiscardRecorder = null;
          const chunks = this._mediaChunks || [];
          const stoppedForSize = this._mediaAutoStoppedForSize;
          this._mediaChunks = [];
          this._mediaRecordingBytes = 0;
          this._mediaAutoStoppedForSize = false;
          if (discard || sessionId !== this.sessionId || generation !== (this._mediaGeneration || 0)) return;
          const blob = new Blob(chunks, {type: recorder.mimeType || 'audio/webm'});
          if (!blob.size) {
            this._mediaStatus('没有录到音频内容。', true);
            return;
          }
          const ext = (recorder.mimeType || '').includes('ogg') ? '.ogg' : '.webm';
          const file = new File([blob], `农事录音-${Date.now()}${ext}`, {type: blob.type});
          if (stoppedForSize) this._mediaStatus('达到 7 MB 安全上限，已停止录音，正在上传此前录到的内容。');
          try { await this._mediaUpload(file, sessionId); }
          catch (error) {
            if (sessionId === this.sessionId) this._mediaStatus(error.message || '录音上传失败。', true);
          }
        }, {once: true});
        recorder.start(1000);
        this._mediaRecordStartedAt = Date.now();
        const button = document.getElementById('media-record-btn');
        button.textContent = '停止录音';
        button.setAttribute('aria-pressed', 'true');
        this._mediaStatus('正在录音；最长 15 分钟，达到 7 MB 安全上限时会提前停止；点击停止后才会上传。');
        this._mediaDurationTimer = setTimeout(() => this._mediaStopRecording(), 15 * 60 * 1000);
      } catch (error) {
        this._mediaStatus(error.name === 'NotAllowedError'
          ? '未获麦克风授权；可以改为选择音频文件。'
          : '无法启动录音；可以改为选择音频文件。', true);
      }
    },

    _mediaStopRecording(discard = false) {
      clearTimeout(this._mediaDurationTimer);
      const recorder = this._mediaRecorder;
      if (recorder && recorder.state !== 'inactive') {
        if (discard) this._mediaDiscardRecorder = recorder;
        const stream = this._mediaStream;
        recorder.stop();
        if (discard && stream) stream.getTracks().forEach((track) => track.stop());
        this._mediaRecorder = null;
        this._mediaRecordingSession = null;
        const button = document.getElementById('media-record-btn');
        if (button) {
          button.textContent = '开始录音';
          button.setAttribute('aria-pressed', 'false');
        }
        if (!discard) this._mediaStatus('录音已停止，正在准备上传…');
      }
    },

    _mediaAbortSession(sessionId) {
      const requests = this._mediaRequestsBySession && this._mediaRequestsBySession.get(sessionId);
      if (requests) {
        requests.forEach((controller) => controller.abort());
        requests.clear();
      }
      if (this._mediaRecorder && this._mediaRecordingSession === sessionId) {
        this._mediaStopRecording(true);
      }
      if (this._mediaStream && this._mediaRecordingSession === sessionId) {
        this._mediaStream.getTracks().forEach((track) => track.stop());
        this._mediaStream = null;
      }
    },

    _mediaCancelPending() {
      this._mediaGeneration = (this._mediaGeneration || 0) + 1;
      const sessionId = this.sessionId;
      if (sessionId) this._mediaAbortSession(sessionId);
      const chooser = document.getElementById('media-file-input');
      if (chooser) chooser.value = '';
    },

    _mediaSwitchSession(sessionId) {
      const previous = this._mediaCurrentSession;
      if (previous !== sessionId) this._mediaGeneration = (this._mediaGeneration || 0) + 1;
      if (previous && previous !== sessionId) this._mediaAbortSession(previous);
      this._mediaCurrentSession = sessionId;
      if (!this._agriPendingAttachmentsBySession) this._agriPendingAttachmentsBySession = new Map();
      this._agriPendingAttachments = this._agriPendingAttachmentsBySession.get(sessionId) || [];
      const messages = document.getElementById('messages');
      if (!messages) return;
      messages.querySelectorAll('.media-attachment').forEach((card) => card.remove());
      (this._mediaAttachmentsBySession?.get(sessionId) || []).forEach((item) =>
        this._mediaAddCard(item, item.filename, item.content_type, sessionId));
    },

    _mediaBind() {
      const chooser = document.getElementById('media-file-input');
      document.getElementById('media-file-btn')?.addEventListener('click', () => chooser?.click());
      chooser?.addEventListener('change', async () => {
        const file = chooser.files && chooser.files[0];
        const capturedSession = this.sessionId;
        chooser.value = '';
        if (!file) return;
        try { await this._mediaUpload(file, capturedSession || null); }
        catch (error) {
          if (!capturedSession || capturedSession === this.sessionId) {
            this._mediaStatus(error.message || '附件上传失败。', true);
          }
        }
      });
      document.getElementById('media-record-btn')?.addEventListener('click', () => {
        if (this._mediaRecorder && this._mediaRecorder.state !== 'inactive') this._mediaStopRecording();
        else this._mediaStartRecording();
      });
    },
  });

  document.addEventListener('DOMContentLoaded', () => {
    if (window.app) app._mediaBind();
  });
})();
