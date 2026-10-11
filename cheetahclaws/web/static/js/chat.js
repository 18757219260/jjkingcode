/* ChatApp — core class, constructor, send/WS/streaming/event dispatch.
 *
 * Other /static/js modules extend ChatApp.prototype via Object.assign, so
 * this file must load FIRST (after marked.min.js). The global `app` instance
 * is created in init.js once all mixins have registered their methods.
 */

class ChatApp {
  constructor() {
    this.sessionId = null;
    this.ws = null;
    this.streaming = false;
    this._textBuf = '';
    this._curMsgEl = null;
    this._thinkEl = null;
    this._toolCards = {};
    this._toolCounter = 0;
    this._approvalEl = null;
    this._activityEl = null;
    this._pendingApproval = false;
    this._isBusy = false;
    this._changingSession = false;
    this._stopping = false;
    this._promptDispatched = false;
    this._authed = false;
    this._authMode = 'login';   // or 'register'
    this._sessions = [];        // last fetched list (for search filter)
    this._user = null;
  }

  // ── Send prompt ─────────────────────────────────────────────────

  async send() {
    if (this._changingSession) return;
    if (this._isBusy) {
      await this.stop();
      return;
    }
    if (this._stopping) return;
    const input = document.getElementById('prompt-input');
    const text = input.value.trim();
    if (!text) return;
    this._promptDispatched = false;
    this._setBusy(true);
    input.value = '';
    input.style.height = 'auto';

    try {
      if (!this.sessionId) {
        const r = await this._fetchAuth('/api/prompt', {
          method: 'POST',
          headers: {'Content-Type':'application/json'},
          body: JSON.stringify({prompt: '', session_id: ''})
        });
        const data = await r.json();
        if (!r.ok) {
          input.value = text;
          this._setBusy(false);
          this._addError(data.error || '服务返回错误，请稍后重试。');
          return;
        }
        this.sessionId = data.session_id;
        this._loadSettings();
        // If user is "in" a folder, drop the auto-created session there.
        const fid = this._getActiveFolderId && this._getActiveFolderId();
        if (fid) {
          try {
            await this._fetchAuth(
              `/api/sessions/${data.session_id}/folder`, {
                method: 'PATCH',
                headers: {'Content-Type':'application/json'},
                body: JSON.stringify({folder_id: fid}),
              });
          } catch(e) { /* non-fatal */ }
        }
        this._connectWS(this.sessionId);
        this.loadSessions();
      }

      if (this._stopping) {
        this._removeActivity();
        this._setBusy(false);
        return;
      }
      this._addUserBubble(text);
      this._showActivity('', '处理中', '正在连接…');
      this._scrollBottom();

      // Slash commands
      if (text.startsWith('/')) {
        const longRunning = ['/plan','/agent'];
        const isLong = longRunning.some(c => text === c || text.startsWith(c + ' '));
        if (isLong) {
          this._showActivity('', '处理中', text.split(' ')[0] + '…');
          this._promptDispatched = true;
          this._runSlashSSE(text);
        } else {
          this._showActivity('', '处理中', text.split(' ')[0] + '…');
          this._promptDispatched = true;
          const r = await this._fetchAuth('/api/prompt', {
            method: 'POST',
            headers: {'Content-Type':'application/json'},
            body: JSON.stringify({prompt: text, session_id: this.sessionId})
          });
          const data = await r.json();
          if (!r.ok) {
            this._removeActivity();
            this._setBusy(false);
            this._addError(data.error || '服务返回错误，请稍后重试。');
            return;
          }
          this._removeActivity();
          (data.events || []).forEach(evt => this._handleEvent(evt));
          if (!this.sessionId) this.sessionId = data.session_id;
          this._setBusy(false);
        }
        return;
      }

      // Regular prompts — prefer WS
      await this._ensureWS();
      if (this._stopping) {
        this._removeActivity();
        this._setBusy(false);
        return;
      }
      const wsOK = this.ws && this.ws.readyState === 1;
      if (wsOK) {
        this._showActivity('', '处理中', '正在发送到服务…');
        this._promptDispatched = true;
        this.ws.send(JSON.stringify({type: 'prompt', prompt: text}));
      } else {
        this._showActivity('', '处理中', '正在通过备用连接发送…');
        this._promptDispatched = true;
        const r = await this._fetchAuth('/api/prompt', {
          method: 'POST',
          headers: {'Content-Type':'application/json'},
          body: JSON.stringify({prompt: text, session_id: this.sessionId})
        });
        if (!r.ok) {
          const data = await r.json();
          this._setBusy(false);
          this._addError(data.error || '服务返回错误，请稍后重试。');
          return;
        }
        this._pollForResult();
      }
    } catch(e) {
      input.value = text;
      this._setBusy(false);
      this._addError('发送失败，请检查服务连接后重试。');
    }
  }

  _setBusy(busy) {
    this._isBusy = busy;
    if (!busy) {
      this._stopping = false;
      this._promptDispatched = false;
    }
    const button = document.getElementById('send-btn');
    if (!button) return;
    button.textContent = this._stopping ? '正在停止…'
      : (this._isBusy ? '停止' : '发送');
    button.disabled = !!window.CC_CHAT_UI_ERROR || this._stopping;
    button.setAttribute('aria-label', button.textContent);
  }

  async stop() {
    if (!this._isBusy || this._stopping) return;
    this._stopping = true;
    this._setBusy(true);
    if (!this.sessionId || !this._promptDispatched) {
      this._showActivity('', '正在停止', '尚未提交的消息将不会发送。');
      return;
    }
    this._showActivity('', '正在停止',
      '当前调用结束后停止；不会强行中断正在执行的操作。');
    if (this._pendingApproval) {
      this.approve(false);
      this._resolveApproval(false);
    }
    try {
      const r = await this._fetchAuth('/api/stop', {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({session_id: this.sessionId}),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || '停止请求失败');
      if (!data.stopping) {
        this._removeActivity();
        this._setBusy(false);
      }
    } catch (_) {
      this._stopping = false;
      this._setBusy(true);
      this._addError('停止请求未送达，请稍后重试。');
    }
  }

  _pollForResult() {
    if (this._polling) return;
    this._polling = true;
    this._pollCount = 0;
    this.setStatus('running');
    this._showActivity('', '处理中', '等待回复…');
    const poll = async () => {
      this._pollCount++;
      try {
        const r = await fetch(`/api/sessions/${this.sessionId}`, {credentials:'same-origin'});
        if (!r.ok) { this._polling = false; this._removeActivity(); return; }
        const data = await r.json();
        const secs = this._pollCount * 2;
        this._showActivity('', '处理中',
          data.busy ? `处理中（${secs} 秒）` : '正在整理回复…');
        if (!data.busy) {
          this._polling = false;
          this._removeActivity();
          this._setBusy(false);
          this.setStatus('idle');
          const msgs = data.messages || [];
          const last = msgs[msgs.length - 1];
          if (last && last.role === 'assistant') {
            this._addAssistantBubble(last.content);
            if (last.tool_calls) last.tool_calls.forEach(tc => {
              this._addToolCard(tc.name, tc.inputs, tc.status, tc.result);
            });
          }
          this.loadSessions();
          if (this.sessionId && (!this.ws || this.ws.readyState !== 1)) {
            this._connectWS(this.sessionId);
          }
          return;
        }
      } catch(e) { /* ignore */ }
      if (this._polling) setTimeout(poll, 2000);
    };
    setTimeout(poll, 2000);
  }

  // ── WebSocket ────────────────────────────────────────────────────

  _connectWS(sid) {
    this._disconnectWS();
    this._wsRetries = (this._wsRetries || 0);
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${proto}//${location.host}/api/events`;
    try {
      this.ws = new WebSocket(url);
    } catch(e) {
      console.warn('[chat] WebSocket constructor failed:', e);
      this.setStatus('no-ws');
      return;
    }
    this._wsSessionId = sid;

    this.ws.onopen = () => {
      this._wsRetries = 0;
      this.ws.send(JSON.stringify({session_id: sid}));
      this.setStatus('connected');
    };
    this.ws.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data);
        if (data.error) {
          console.warn('[chat] WS server error:', data.error);
          return;
        }
        this._handleEvent(data);
      } catch(err) { console.error('[chat] ws parse:', err); }
    };
    this.ws.onclose = (ev) => {
      if (ev.code === 1000) {
        this.setStatus('idle');
        return;
      }
      if (this._wsSessionId && this.sessionId === this._wsSessionId) {
        const delay = Math.min(1000 * Math.pow(2, this._wsRetries), 10000);
        this._wsRetries++;
        this.setStatus(this._wsRetries <= 2 ? 'connecting...' : 'reconnecting...');
        setTimeout(() => {
          if (this.sessionId === this._wsSessionId) {
            this._connectWS(this._wsSessionId);
          }
        }, delay);
      } else {
        this.setStatus('idle');
      }
    };
    this.ws.onerror = () => {};
  }

  _disconnectWS() {
    if (this.ws) { try { this.ws.close(); } catch(e){} this.ws = null; }
  }

  _runSlashSSE(cmd) {
    const body = JSON.stringify({prompt: cmd, session_id: this.sessionId || ''});
    fetch('/api/prompt', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'Accept': 'text/event-stream'},
      body,
    }).then(response => {
      if (!response.ok) {
        this._removeActivity();
        this._setBusy(false);
        this._addError('服务返回错误，请稍后重试。');
        return;
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      const processChunk = ({done, value}) => {
        if (done) {
          this._removeActivity();
          this._setBusy(false);
          this.loadSessions();
          return;
        }
        buffer += decoder.decode(value, {stream: true});
        const lines = buffer.split('\n');
        buffer = lines.pop() || '';
        for (const line of lines) {
          if (line.startsWith('data: ')) {
            try {
              const evt = JSON.parse(line.slice(6));
              if (evt.type === 'session') {
                if (!this.sessionId) {
                  this.sessionId = evt.data.session_id;
                  this.loadSessions();
                }
              } else if (evt.type === 'done') {
                this._removeActivity();
                this.loadSessions();
              } else {
                this._handleEvent(evt);
              }
            } catch(e) { /* skip bad JSON */ }
          }
        }
        reader.read().then(processChunk);
      };
      reader.read().then(processChunk);
    }).catch(err => {
      this._removeActivity();
      this._setBusy(false);
      this._addError('连接失败，请检查服务连接后重试。');
    });
  }

  _ensureWS() {
    return new Promise(resolve => {
      if (this.ws && this.ws.readyState === 1) { resolve(); return; }
      if (!this.ws || this.ws.readyState >= 2) {
        if (this.sessionId) this._connectWS(this.sessionId);
      }
      let elapsed = 0;
      const iv = setInterval(() => {
        elapsed += 50;
        if (this.ws && this.ws.readyState === 1) {
          clearInterval(iv); resolve(); return;
        }
        if (elapsed >= 3000) { clearInterval(iv); resolve(); }
      }, 50);
    });
  }

  // ── Event dispatch ──────────────────────────────────────────────

  _handleEvent(evt) {
    switch (evt.type) {
      case 'text_chunk':
        this._removeActivity();
        if (!this._curMsgEl) this._startAssistantStream();
        this._textBuf += evt.data.text;
        this._renderStream();
        break;
      case 'thinking_chunk':
        this._showActivity('thinking', '正在分析',
          evt.data.text ? evt.data.text.slice(0, 60) : '');
        break;
      case 'tool_start':
        this._removeActivity();
        this._addToolCard(evt.data.name, evt.data.inputs, 'running');
        this._showActivity('tool-running', `正在执行：${evt.data.name}`, '');
        break;
      case 'tool_end':
        this._removeActivity();
        this._completeToolCard(evt.data.name, evt.data.result, evt.data.permitted);
        break;
      case 'tool_stopped':
        this._stopToolCard(evt.data.name, evt.data.result);
        break;
      case 'permission_request':
        this._removeActivity();
        this._showApproval(evt.data.description);
        break;
      case 'permission_response':
        this._resolveApproval(evt.data.granted);
        break;
      case 'turn_done':
        this._removeActivity();
        this._finishTurn(evt.data.input_tokens, evt.data.output_tokens);
        this._setBusy(false);
        break;
      case 'status':
        if (evt.data.state === 'running') {
          this._setBusy(true);
          this.setStatus('running');
          this._showActivity('', '处理中', '');
        } else if (evt.data.state === 'stopping') {
          this._setBusy(true);
          this._stopping = true;
          this._setBusy(true);
          this.setStatus('stopping');
          this._showActivity('', '正在停止',
            '当前调用结束后停止；不会强行中断正在执行的操作。');
          if (this._pendingApproval) this._resolveApproval(false);
        } else if (evt.data.state === 'stopped') {
          this._finishTurn(0, 0);
          this.setStatus('stopped');
        } else if (evt.data.state === 'idle') {
          this._removeActivity();
          this._setBusy(false);
          this.setStatus('connected');
          this.loadSessions();
        }
        break;
      case 'command_result':
        this._removeActivity();
        this._addCommandResult(evt.data.command, evt.data.output);
        break;
      case 'interactive_menu':
        this._removeActivity();
        this._addInteractiveMenu(evt.data);
        break;
      case 'input_request':
        this._removeActivity();
        this._addInputRequest(evt.data);
        break;
      case 'error':
        if (evt.data.message !== 'Agent is busy') {
          this._finishTurn(0, 0);
          this._setBusy(false);
        }
        this._addError(evt.data.message);
        break;
    }
  }

  // ── Message rendering (bubbles + streaming) ────────────────────

  _clearChat() {
    const el = document.getElementById('messages');
    el.innerHTML = '<div style="flex:1"></div>';
    this._curMsgEl = null; this._thinkEl = null; this._activityEl = null;
    this._textBuf = ''; this._toolCards = {};
    this._toolCounter = 0; this._approvalEl = null;
    this._pendingApproval = false;
  }

  _addUserBubble(text) {
    const el = document.createElement('div');
    el.className = 'msg user';
    el.innerHTML = `<div class="role-tag">你</div><div class="bubble"></div>`;
    el.querySelector('.bubble').textContent = text;
    document.getElementById('messages').appendChild(el);
    this._scrollBottom();
  }

  _addAssistantBubble(content) {
    const el = document.createElement('div');
    el.className = 'msg assistant';
    el.innerHTML = `<div class="role-tag">农事助手</div><div class="bubble"></div>`;
    el.querySelector('.bubble').innerHTML = this._renderMd(content);
    document.getElementById('messages').appendChild(el);
    this._scrollBottom();
  }

  _startAssistantStream() {
    this._removeActivity();
    this._textBuf = '';
    const el = document.createElement('div');
    el.className = 'msg assistant';
    el.innerHTML = `<div class="role-tag">农事助手</div><div class="bubble"></div>`;
    document.getElementById('messages').appendChild(el);
    this._curMsgEl = el.querySelector('.bubble');
    this.streaming = true;
  }

  _renderStream() {
    if (!this._curMsgEl) return;
    if (!this._rafPending) {
      this._rafPending = true;
      requestAnimationFrame(() => {
        this._rafPending = false;
        if (this._curMsgEl) {
          this._curMsgEl.innerHTML = this._renderMd(this._textBuf);
          this._scrollBottom();
        }
      });
    }
  }

  _finishTurn(tokIn, tokOut) {
    this._removeActivity();
    if (this._curMsgEl) this._curMsgEl.innerHTML = this._renderMd(this._textBuf);
    this.streaming = false;
    this._curMsgEl = null;
    this._textBuf = '';
    if (tokIn || tokOut) {
      const meta = document.createElement('div');
      meta.className = 'turn-meta';
      meta.textContent = `输入 ${(tokIn||0).toLocaleString()} · 输出 ${(tokOut||0).toLocaleString()} 个词元`;
      document.getElementById('messages').appendChild(meta);
    }
    this._scrollBottom();
  }

  _addError(msg) {
    const raw = String(msg || '服务暂时不可用，请稍后重试。');
    let text = '';
    if (raw === 'Agent is busy') {
      text = '当前对话仍在处理中，请稍候。';
    } else if (/(no model|model.{0,30}not configured|api key|provider.{0,30}not configured)/i.test(raw)) {
      text = '模型未配置或密钥无效，请打开“连接设置”检查。';
    } else if (this._selectedProvider === 'ollama'
               || /(ollama|127\.0\.0\.1:11434|localhost:11434)/i.test(raw)) {
      text = '无法连接到 Ollama，请确认 Ollama 服务已启动，并检查连接地址。';
    } else if (/(ECONNREFUSED|connection refused|failed to connect|network error|fetch failed|timed? ?out)/i.test(raw)) {
      text = '无法连接到模型服务，请检查网络、服务地址和模型状态。';
    }
    const el = document.createElement('div');
    el.style.cssText = 'color:var(--red);font-size:15px;padding:10px 12px;background:var(--accent-soft);border-radius:var(--radius);margin:8px 0;max-width:min(680px,95%)';
    if (text) {
      el.textContent = text;
    } else {
      el.appendChild(document.createTextNode('模型服务返回错误，请检查连接设置。'));
      const details = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = '错误详情';
      const detail = document.createElement('pre');
      detail.textContent = raw;
      detail.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0 0';
      details.append(summary, detail);
      el.appendChild(details);
    }
    document.getElementById('messages').appendChild(el);
    this._scrollBottom();
  }

  setStatus(state) {
    const dot = document.getElementById('status-dot');
    const txt = document.getElementById('status-text');
    if (!dot || !txt) return;
    dot.className = 'dot' + (state === 'disconnected' ? ' off' : '')
      + (state === 'running' || state === 'stopping' ? ' busy' : '');
    const labels = {
      idle: '就绪', connected: '已连接', running: '处理中',
      disconnected: '未连接', 'no-ws': '正在切换连接',
      'connecting...': '正在连接', 'reconnecting...': '正在重连',
      stopping: '正在停止', stopped: '已停止',
    };
    txt.textContent = labels[state] || state;
  }
}
