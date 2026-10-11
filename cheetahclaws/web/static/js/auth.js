/* Login / register / logout flow for the chat UI. */

Object.assign(ChatApp.prototype, {

  _showLogin() {
    document.getElementById('login-overlay').style.display = 'flex';
  },

  _hideLogin() {
    document.getElementById('login-overlay').style.display = 'none';
  },

  async bootstrap() {
    if (window.CC_CHAT_UI_ERROR) {
      const warning = document.getElementById('service-warning');
      warning.textContent = window.CC_CHAT_UI_ERROR;
      warning.style.display = 'block';
      document.getElementById('prompt-input').disabled = true;
      document.getElementById('send-btn').disabled = true;
      return;
    }
    try {
      const r = await fetch('/api/auth/bootstrap', {credentials:'same-origin'});
      const d = await r.json();
      if (d.no_auth) {
        this._authed = true;
        this._hideLogin();
        await this.whoami();
        this.loadSessions();
        return;
      }
      this._authMode = d.has_users ? 'login' : 'register';
      this._renderAuthMode();
      const who = await this.whoami();
      if (who) {
        this._hideLogin();
        this.loadSessions();
      } else {
        this._showLogin();
      }
    } catch(e) {
      const who = await this.whoami();
      if (who) { this._hideLogin(); this.loadSessions(); }
      else { this._showLogin(); }
    }
  },

  _renderAuthMode() {
    const isReg = this._authMode === 'register';
    document.getElementById('auth-mode-label').textContent =
      isReg ? '创建首个账户' : '登录后继续';
    document.getElementById('auth-submit-btn').textContent =
      isReg ? '创建账户' : '登录';
    document.getElementById('auth-toggle-link').textContent = isReg
      ? '已有账户？去登录'
      : '首次使用？创建账户';
  },

  toggleAuthMode(e) {
    e.preventDefault();
    this._authMode = this._authMode === 'register' ? 'login' : 'register';
    this._renderAuthMode();
    document.getElementById('login-err').textContent = '';
  },

  async doAuth(e) {
    e.preventDefault();
    const username = document.getElementById('login-username').value.trim();
    const password = document.getElementById('login-pwd').value;
    const errEl = document.getElementById('login-err');
    errEl.textContent = '';
    if (!username || !password) {
      errEl.textContent = '请填写用户名和密码';
      return;
    }
    const url = this._authMode === 'register'
      ? '/api/auth/register' : '/api/auth/login';
    try {
      const r = await fetch(url, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({username, password}),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        const messages = {
          'invalid credentials': '用户名或密码不正确。',
          'username taken': '该用户名已被使用。',
          'username >= 2 chars, password >= 6': '用户名至少 2 个字符，密码至少 6 个字符。',
        };
        errEl.textContent = messages[d.error] || '登录或创建账户失败，请检查信息后重试。';
        return;
      }
      this._authed = true;
      this._user = d.user || null;
      this._hideLogin();
      document.getElementById('login-pwd').value = '';
      this._renderUserFoot();
      this.loadSessions();
    } catch(err) { errEl.textContent = '连接失败，请检查网络后重试'; }
  },

  async whoami() {
    try {
      const r = await fetch('/api/auth/whoami', {credentials:'same-origin'});
      if (!r.ok) return null;
      const d = await r.json();
      this._user = d.user;
      this._authed = true;
      this._renderUserFoot();
      return d.user;
    } catch(e) { return null; }
  },

  _renderUserFoot() {
    const el = document.getElementById('sidebar-user');
    if (!el) return;
    el.textContent = this._user ? this._user.username : '—';
  },

  async logout() {
    try {
      await fetch('/api/auth/logout', {
        method: 'POST', credentials: 'same-origin',
      });
    } catch(e) {}
    this._authed = false;
    this._user = null;
    this._disconnectWS();
    this.sessionId = null;
    location.reload();
  },

  async _fetchAuth(url, opts) {
    const r = await fetch(url, {credentials:'same-origin', ...opts});
    if (r.status === 401) {
      this._showLogin();
      throw new Error('auth required');
    }
    return r;
  },
});
