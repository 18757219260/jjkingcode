/* Connection settings limited to provider, model, and API credentials. */

Object.assign(ChatApp.prototype, {

  initTheme() {
    // This interface stays warm white regardless of OS or older saved choices.
    document.documentElement.setAttribute('data-theme', 'light');
  },

  toggleSettings() {
    const panel = document.getElementById('settings-panel');
    panel.classList.toggle('open');
    if (panel.classList.contains('open')) this._loadSettings();
  },

  async _loadSettings() {
    const list = document.getElementById('sp-model-list');
    const sid = this.sessionId;
    if (sid) {
      try {
        const r = await this._fetchAuth(`/api/config?sid=${encodeURIComponent(sid)}`);
        const cfg = await r.json();
        if (r.ok && this.sessionId === sid) this._renderConfig(cfg);
      } catch (_) {
        document.getElementById('sp-current-model').textContent =
          '读取当前模型失败，请稍后重试。';
      }
    } else {
      document.getElementById('sp-current-model').textContent =
        '请先新建对话，再查看或调整连接设置。';
      document.getElementById('sp-api-keys').textContent =
        '新建对话后可设置当前模型的连接信息。';
    }
    try {
      const r = await this._fetchAuth('/api/models');
      const data = await r.json();
      if (!r.ok) throw new Error('models unavailable');
      this._renderModels(data.providers || []);
    } catch (_) {
      list.textContent = '无法读取模型列表，请检查服务连接。';
    }
  },

  _providerForModel(model) {
    const name = String(model || '').toLowerCase();
    const prefix = name.includes('/') ? name.split('/', 1)[0] : '';
    const known = ['anthropic','openai','gemini','deepseek','ollama','qwen',
      'kimi','zhipu','minimax','custom'];
    if (known.includes(prefix)) return prefix;
    if (/claude/.test(name)) return 'anthropic';
    if (/gemini/.test(name)) return 'gemini';
    if (/deepseek/.test(name)) return 'deepseek';
    if (/qwen/.test(name)) return 'qwen';
    if (/kimi/.test(name)) return 'kimi';
    if (/glm/.test(name)) return 'zhipu';
    if (/minimax|abab/.test(name)) return 'minimax';
    if (/ollama|gemma|llama|mistral/.test(name)) return 'ollama';
    return 'openai';
  },

  _renderConfig(cfg) {
    this._settingsConfig = cfg;
    this._selectedProvider = this._providerForModel(cfg.model);
    document.getElementById('sp-current-model').textContent = cfg.model || '尚未选择模型';
    document.getElementById('sp-permission').value = cfg.permission_mode || 'auto';
    document.getElementById('sp-tool-profile').value = cfg.tool_profile || 'full';
    document.getElementById('sp-thinking').className =
      'sp-toggle' + (cfg.thinking ? ' on' : '');
    document.getElementById('sp-verbose').className =
      'sp-toggle' + (cfg.verbose ? ' on' : '');
    document.getElementById('sp-max-tokens').value = cfg.max_tokens || 40000;
    document.getElementById('sp-thinking-budget').value = cfg.thinking_budget || 10000;
    this._renderApiKey();
  },

  _renderApiKey() {
    const provider = this._selectedProvider || 'openai';
    const cfg = this._settingsConfig || {};
    const configured = cfg.api_keys_configured || {};
    const keysEl = document.getElementById('sp-api-keys');
    keysEl.replaceChildren();
    const row = document.createElement('div');
    row.className = 'sp-key-row';
    const dot = document.createElement('span');
    const has = !!configured[provider] || provider === 'ollama';
    dot.className = 'key-dot ' + (has ? 'ok' : 'missing');
    const name = document.createElement('span');
    name.className = 'provider-name';
    name.textContent = provider;
    row.append(dot, name);
    if (provider === 'ollama') {
      const baseUrl = document.createElement('input');
      baseUrl.className = 'sp-input';
      baseUrl.type = 'url';
      baseUrl.autocomplete = 'off';
      baseUrl.placeholder = 'Ollama 服务地址';
      baseUrl.value = cfg.ollama_base_url || '';
      baseUrl.addEventListener('change', () => {
        this.updateConfig('ollama_base_url', baseUrl.value.trim());
      });
      row.appendChild(baseUrl);
    } else {
      const input = document.createElement('input');
      input.className = 'sp-input';
      input.type = 'password';
      input.autocomplete = 'off';
      input.placeholder = has ? '已配置（留空不修改）' : '输入 API 密钥';
      input.addEventListener('change', () => {
        this.setApiKey(provider, input.value);
        input.value = '';
      });
      row.appendChild(input);
    }
    keysEl.appendChild(row);
    const asr = document.createElement('div');
    asr.className = 'sp-key-row';
    const asrDot = document.createElement('span');
    asrDot.className = 'key-dot ' + (configured.dashscope ? 'ok' : 'missing');
    const asrName = document.createElement('span');
    asrName.className = 'provider-name';
    asrName.textContent = 'Qwen 语音转写';
    const asrInput = document.createElement('input');
    asrInput.className = 'sp-input';
    asrInput.type = 'password';
    asrInput.autocomplete = 'off';
    asrInput.ariaLabel = '阿里云DashScope语音识别密钥';
    asrInput.placeholder = configured.dashscope ? '语音已配置（留空不修改）' : '输入 DashScope API Key';
    asrInput.title = '与聊天模型密钥独立；仅当前对话生效。跨会话或重启请设置后端 DASHSCOPE_API_KEY。';
    asrInput.addEventListener('change', () => {
      this.setApiKey('dashscope', asrInput.value.trim());
      asrInput.value = '';
    });
    asr.append(asrDot, asrName, asrInput);
    keysEl.appendChild(asr);
  },

  _renderModels(providers) {
    const listEl = document.getElementById('sp-model-list');
    const currentModel = document.getElementById('sp-current-model').textContent;
    const groups = providers.map(p => {
      if (!p.models.length && p.provider !== 'ollama') return '';
      const models = p.models.map(m => {
        const full = `${p.provider}/${m}`;
        const active = currentModel === full || currentModel === m;
        return `<div class="sp-model-item${active ? ' active' : ''}"
          data-model="${this._escapeHtml(full)}">${this._esc(m)}</div>`;
      }).join('');
      return `<details class="sp-model-group">
        <summary>${this._esc(p.provider)} (${p.models.length})
          ${!p.has_api_key && p.needs_api_key ? '<span>需要 API 密钥</span>' : ''}
        </summary>${models}</details>`;
    }).join('');
    listEl.innerHTML = groups || '没有可用模型，请检查连接配置。';
    listEl.querySelectorAll('.sp-model-item').forEach(el => {
      el.onclick = () => this.selectModel(el.dataset.model);
    });
  },

  async selectModel(model) {
    if (!this.sessionId) {
      document.getElementById('sp-current-model').textContent =
        '请先新建对话，再选择模型。';
      return;
    }
    const ok = await this.updateConfig('model', model);
    if (!ok) return;
    document.getElementById('sp-current-model').textContent = model;
    this._settingsConfig = this._settingsConfig || {};
    this._settingsConfig.model = model;
    this._selectedProvider = this._providerForModel(model);
    this._renderApiKey();
    document.querySelectorAll('.sp-model-item').forEach(el => {
      el.classList.toggle('active', el.dataset.model === model);
    });
  },

  async toggleConfig(key) {
    const el = document.getElementById('sp-' + key);
    if (!el) return;
    const isOn = el.classList.contains('on');
    if (await this.updateConfig(key, !isOn)) el.classList.toggle('on');
  },

  async updateConfig(key, value) {
    if (!this.sessionId) return false;
    try {
      const r = await this._fetchAuth('/api/config', {
        method: 'PATCH',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({session_id: this.sessionId, config: {[key]: value}}),
      });
      if (!r.ok) {
        document.getElementById('sp-current-model').textContent =
          '保存失败，请检查模型连接设置。';
        return false;
      }
      return true;
    } catch (_) {
      document.getElementById('sp-current-model').textContent =
        '保存失败，请检查服务连接。';
      return false;
    }
  },

  async setApiKey(provider, value) {
    if (!value) return;
    if (!this.sessionId) {
      document.getElementById('sp-current-model').textContent =
        '请先新建对话，再设置连接密钥。';
      return;
    }
    const keyMap = {
      anthropic:'anthropic_api_key', openai:'openai_api_key',
      gemini:'gemini_api_key', kimi:'kimi_api_key', qwen:'qwen_api_key',
      zhipu:'zhipu_api_key', dashscope:'dashscope_api_key', deepseek:'deepseek_api_key',
      minimax:'minimax_api_key', custom:'custom_api_key',
    };
    const key = keyMap[provider];
    if (!key) return;
    const saved = await this.updateConfig(key, value);
    value = '';
    if (saved) await this._loadSettings();
  },
});
