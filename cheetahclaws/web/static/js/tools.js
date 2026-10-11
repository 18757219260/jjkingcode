/* Tool, activity, and command result rendering for chat sessions. */

Object.assign(ChatApp.prototype, {
  _addToolCard(name, inputs, status, result) {
    const id = 'tool-' + this._toolCounter++;
    const card = document.createElement('details');
    card.className = 'tool-card' + (status === 'done' ? ' done' : '')
      + (status === 'denied' ? ' denied' : '')
      + (status === 'stopped' ? ' stopped' : '');
    card.id = id;

    const summary = document.createElement('summary');
    if (status === 'running') {
      const spinner = document.createElement('span');
      spinner.className = 'spinner';
      summary.appendChild(spinner);
    }
    const title = document.createElement('span');
    title.className = 'tool-name';
    title.textContent = name;
    const badge = document.createElement('span');
    badge.className = `tool-badge ${status}`;
    badge.textContent = this._toolStatus(status);
    summary.append(title, badge);

    const body = document.createElement('div');
    body.className = 'tool-body';
    const inputLabel = document.createElement('div');
    inputLabel.className = 'label';
    inputLabel.textContent = '输入';
    const inputContent = document.createElement('pre');
    inputContent.textContent = typeof inputs === 'string'
      ? inputs : JSON.stringify(inputs || {}, null, 2);
    body.append(inputLabel, inputContent);
    if (result) this._appendToolOutput(body, result);
    card.append(summary, body);

    document.getElementById('messages').appendChild(card);
    this._toolCards[name + ':' + (this._toolCounter - 1)] = card;
    this._toolCards['__last__' + name] = card;
    this._scrollBottom();
  },

  _toolStatus(status) {
    return ({running: '进行中', done: '已完成', denied: '已拒绝',
      stopped: '已停止', error: '出错'})[status] || status;
  },

  _appendToolOutput(body, result) {
    const label = document.createElement('div');
    label.className = 'label';
    label.textContent = '结果';
    const content = document.createElement('pre');
    content.textContent = result;
    body.append(label, content);
  },

  _completeToolCard(name, result, permitted) {
    const card = this._toolCards['__last__' + name];
    if (!card) return;
    const status = permitted ? 'done' : 'denied';
    card.className = 'tool-card ' + status;
    const summary = card.querySelector('summary');
    summary.querySelector('.spinner')?.remove();
    const badge = summary.querySelector('.tool-badge');
    badge.className = 'tool-badge ' + status;
    badge.textContent = this._toolStatus(status);
    if (result && card.querySelectorAll('.tool-body .label').length < 2) {
      this._appendToolOutput(card.querySelector('.tool-body'), result);
    }
  },

  _stopToolCard(name, result) {
    const card = this._toolCards['__last__' + name];
    if (!card) return;
    card.className = 'tool-card stopped';
    const summary = card.querySelector('summary');
    summary.querySelector('.spinner')?.remove();
    const badge = summary.querySelector('.tool-badge');
    badge.className = 'tool-badge stopped';
    badge.textContent = this._toolStatus('stopped');
    if (result && card.querySelectorAll('.tool-body .label').length < 2) {
      this._appendToolOutput(card.querySelector('.tool-body'), result);
    }
  },

  _showActivity(type, label, detail) {
    if (!this._activityEl) {
      this._activityEl = document.createElement('div');
      this._activityEl.className = 'activity-indicator';
      this._activityEl.innerHTML = '<span class="ai-spinner"></span>'
        + '<div class="ai-text"><span class="ai-label"></span> '
        + '<span class="ai-dots"></span> <span class="ai-detail"></span></div>';
      document.getElementById('messages').appendChild(this._activityEl);
      this._scrollBottom();
    }
    this._activityEl.className = 'activity-indicator' + (type ? ' ' + type : '');
    this._activityEl.querySelector('.ai-label').textContent = label || '处理中';
    const detailEl = this._activityEl.querySelector('.ai-detail');
    detailEl.textContent = detail || '';
    detailEl.style.display = detail ? '' : 'none';
    this._scrollBottom();
  },

  _removeActivity() {
    if (this._activityEl) { this._activityEl.remove(); this._activityEl = null; }
    if (this._thinkEl) { this._thinkEl.remove(); this._thinkEl = null; }
  },

  _addInputRequest(data) {
    const el = document.createElement('div');
    el.className = 'msg assistant';
    const role = document.createElement('div');
    role.className = 'role-tag';
    role.textContent = '需要补充信息';
    const box = document.createElement('div');
    box.style.cssText = 'max-width:min(500px,95%);padding:12px;border:1px solid var(--border);border-radius:10px;background:var(--surface)';
    const prompt = document.createElement('div');
    prompt.textContent = data.prompt || '';
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;gap:8px;margin-top:10px';
    const input = document.createElement('input');
    input.type = 'text';
    input.placeholder = data.placeholder || '';
    input.style.cssText = 'flex:1;min-width:0;min-height:44px;padding:8px;border:1px solid var(--border);border-radius:8px;background:var(--bg)';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'sp-btn';
    button.textContent = '继续';
    const submit = () => {
      const value = input.value.trim();
      const command = String(data.command || '')
        + (value ? ' ' + value : ' general project improvement');
      const promptInput = document.getElementById('prompt-input');
      promptInput.value = command;
      this.send();
      box.style.opacity = '.5';
      box.style.pointerEvents = 'none';
    };
    button.addEventListener('click', submit);
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) submit();
    });
    row.append(input, button);
    box.append(prompt, row);
    el.append(role, box);
    document.getElementById('messages').appendChild(el);
    this._scrollBottom();
    setTimeout(() => input.focus(), 100);
  },

  _addInteractiveMenu(data) {
    const el = document.createElement('div');
    el.className = 'msg assistant';
    const heading = document.createElement('div');
    heading.className = 'role-tag';
    heading.textContent = '可选操作';
    const list = document.createElement('div');
    list.style.cssText = 'display:grid;grid-template-columns:1fr;gap:8px;max-width:680px;margin-top:6px';
    (data.items || []).forEach(item => {
      const button = document.createElement('button');
      button.type = 'button';
      button.style.cssText = 'min-height:48px;padding:8px 12px;text-align:left;border:1px solid var(--border);border-radius:9px;background:var(--surface)';
      const label = document.createElement('span');
      label.textContent = item.label || '';
      const command = document.createElement('span');
      command.textContent = item.cmd || '';
      command.style.cssText = 'display:block;color:var(--muted);font-size:14px';
      button.append(label, command);
      button.addEventListener('click', () => {
        const input = document.getElementById('prompt-input');
        input.value = item.cmd || '';
        this.send();
      });
      list.appendChild(button);
    });
    el.append(heading, list);
    document.getElementById('messages').appendChild(el);
    this._scrollBottom();
  },

  _addCommandResult(command, output) {
    const el = document.createElement('div');
    el.className = 'msg assistant';
    const role = document.createElement('div');
    role.className = 'role-tag';
    role.textContent = '系统';
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    const title = document.createElement('div');
    title.textContent = command;
    title.style.cssText = 'margin-bottom:6px;color:var(--accent)';
    const result = document.createElement('pre');
    result.textContent = output;
    result.style.cssText = 'margin:0;white-space:pre-wrap;overflow-wrap:anywhere';
    bubble.append(title, result);
    el.append(role, bubble);
    document.getElementById('messages').appendChild(el);
    this._scrollBottom();
  },
});
