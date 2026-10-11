/* Farmer-first structured record flow; all server content is rendered as text. */
(() => {
  const labelsFallback = {
    event_type: '农事类型', date: '日期', crop: '作物', variety: '品种',
    area_mu: '面积（亩）', notes: '补充说明',
  };
  const periodOptions = [['', '请选择'], ['base', '底肥'], ['topdress', '追肥']];
  const amountBasisOptions = [['', '选择基准'], ['per_mu', '每亩用量'], ['total', '本次总量']];
  const eventFieldsByCategory = {
    fertilization: [
      ['fertilizer_type', '肥料类型', 'text'],
      ['period', '施肥时期', 'select', periodOptions],
      ['application_method', '施肥方式', 'text'],
      ['amount_raw', '施肥量（填写数字和单位，如 2斤/亩）', 'text'],
      ['amount_basis', '施肥量基准', 'select', amountBasisOptions],
    ],
    irrigation: [
      ['operation_type', '灌排类型（灌水/排水/晒田等）', 'text'],
      ['method', '灌水方式', 'text'],
      ['amount_raw', '水量（填写数字和单位，如 8毫米或1方/亩）', 'text'],
      ['amount_basis', '水量基准', 'select', amountBasisOptions],
    ],
    protection: [
      ['target', '防治对象', 'text'],
      ['pesticide_name', '农药名称', 'text'],
      ['dosage', '药剂剂量（填写数值和单位/稀释倍数）', 'text'],
      ['application_method', '施药方式', 'text'],
    ],
  };

  const surveyFieldGroups = [
    {title: '农户与田块信息（选填）', fields: [
      ['contact.name', '农户姓名', 'text'], ['contact.phone', '联系电话', 'tel'],
      ['contact.location', '田块位置描述', 'text'], ['contact.longitude', '田块经度', 'number'],
      ['contact.latitude', '田块纬度', 'number'],
    ]},
    {title: '耕作整地与播种移栽', fields: [
      ['tillage_info.previous_crop', '前茬作物', 'text'],
      ['tillage_info.straw_management', '秸秆处理', 'text'],
      ['tillage_info.field_soaking_date', '泡田日期', 'date'],
      ['tillage_info.tillage_date', '耕地日期', 'date'],
      ['tillage_info.tillage_method', '耕地方式', 'text'],
      ['tillage_info.tillage_depth_cm', '耕地深度（厘米）', 'number'],
      ['tillage_info.puddling_date', '打浆日期', 'date'],
      ['tillage_info.land_leveling_date', '平地日期', 'date'],
      ['tillage_info.land_leveling_method', '平地方式', 'text'],
      ['sowing_info.planting_method', '种植方式', 'text'],
      ['sowing_info.sowing_date', '播种日期', 'date'],
      ['sowing_info.seed_rate_kg_per_mu', '播种量（斤/亩或千克/亩，照实填写单位）', 'text'],
      ['sowing_info.sowing_depth_cm', '播种深度（厘米）', 'number'],
      ['sowing_info.seedling_date', '育秧日期', 'date'],
      ['sowing_info.transplanting_date', '移栽日期', 'date'],
      ['sowing_info.row_spacing_cm', '行距（厘米）', 'number'],
      ['sowing_info.plant_spacing_cm', '株距（厘米）', 'number'],
      ['sowing_info.plants_per_hill', '每穴株数', 'number'],
      ['sowing_info.base_seedlings_wan_per_mu', '基本苗（万株/亩）', 'number'],
    ]},
    {title: '关键生育期', fields: [
      ['scouting_and_phenology.emergence_date', '出苗日期', 'date'],
      ['scouting_and_phenology.overwintering_date', '越冬日期（冬小麦）', 'date'],
      ['scouting_and_phenology.greening_date', '返青日期（冬小麦）', 'date'],
      ['scouting_and_phenology.tillering_date', '分蘖日期', 'date'],
      ['scouting_and_phenology.jointing_date', '拔节日期', 'date'],
      ['scouting_and_phenology.booting_date', '孕穗日期', 'date'],
      ['scouting_and_phenology.heading_date', '抽穗日期', 'date'],
      ['scouting_and_phenology.flowering_date', '开花日期', 'date'],
      ['scouting_and_phenology.filling_date', '灌浆日期', 'date'],
      ['scouting_and_phenology.maturity_stage', '成熟日期', 'date'],
    ]},
    {title: '收获与成本', fields: [
      ['harvest_info.harvest_date', '收获日期', 'date'],
      ['harvest_info.yield_kg_per_mu', '亩产量（斤/亩或千克/亩，照实填写单位）', 'text'],
      ['harvest_info.moisture_content_pct', '收获含水量（%）', 'number'],
      ['cost_and_economics.seed_cost_per_mu', '种子成本（元/亩）', 'number'],
      ['cost_and_economics.fertilizer_cost_per_mu', '肥料成本（元/亩）', 'number'],
      ['cost_and_economics.pesticide_cost_per_mu', '农药成本（元/亩）', 'number'],
      ['cost_and_economics.irrigation_cost_per_mu', '灌溉成本（元/亩）', 'number'],
      ['cost_and_economics.machinery_cost_per_mu', '机械作业成本（元/亩）', 'number'],
      ['cost_and_economics.land_rent_per_mu', '土地租金（元/亩）', 'number'],
      ['cost_and_economics.selling_price_per_mu', '粮食销售价格/收益（元/亩）', 'number'],
    ]},
  ];
  const nutrientFields = [
    ['period', '施肥时期', 'select', periodOptions],
    ['date', '日期', 'date'], ['npk_ratio', 'N-P-K 配比（选填）', 'text'],
    ['n', 'N含量（%）', 'number'],
    ['p2o5', 'P₂O₅含量（%）', 'number'], ['k2o', 'K₂O含量（%）', 'number'],
    ['product_name', '肥料产品名称', 'text'],
    ['product_amount_raw', '产品用量（填写数字和单位）', 'text'],
    ['product_amount_basis', '产品用量基准', 'select', amountBasisOptions],
    ['application_method', '施肥方式', 'text'],
  ];
  const scoutingFields = [
    ['date', '巡田日期', 'date'], ['growth_stage_or_leaf_age', '生育期/叶龄', 'text'],
    ['observation_notes', '巡田见闻', 'textarea'],
  ];
  const recordCollections = [
    ['fertilization_records', '施肥记录', '肥料'],
    ['irrigation_records', '灌溉记录', '灌溉'],
    ['plant_protection_records', '植保记录', '植保'],
  ];

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined && text !== null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
  }

  function pathParts(path) {
    return String(path).replace(/\[(\d+)\]/g, '.$1').split('.').filter(Boolean);
  }

  function fieldMetaPath(path) {
    return String(path).replace(/^record\./, '').replace(/\.(\d+)(?=\.|$)/g, '[$1]');
  }

  function getPath(obj, path) {
    return pathParts(path).reduce((value, key) => value && value[key], obj);
  }

  function setPath(obj, path, value) {
    const parts = pathParts(path);
    if (!parts.length) return;
    let cursor = obj;
    parts.slice(0, -1).forEach((key, index) => {
      const nextIsIndex = /^\d+$/.test(parts[index + 1]);
      if (!cursor[key] || typeof cursor[key] !== 'object'
          || Array.isArray(cursor[key]) !== nextIsIndex) {
        cursor[key] = nextIsIndex ? [] : {};
      }
      cursor = cursor[key];
    });
    cursor[parts[parts.length - 1]] = value;
  }

  function reindexFieldStates(list, cardPredicate, indexKey, prefix) {
    Array.from(list && list.children || []).filter(cardPredicate).forEach((card, index) => {
      card.dataset[indexKey] = String(index);
      const marker = `${prefix}[`;
      (card.querySelectorAll ? card.querySelectorAll('[data-field-state]') : []).forEach((control) => {
        const path = control.dataset.fieldState || '';
        if (!path.startsWith(marker)) return;
        const closing = path.indexOf(']', marker.length);
        if (closing >= 0) control.dataset.fieldState = `${prefix}[${index}]${path.slice(closing + 1)}`;
      });
    });
  }

  function mergeObjects(target, patch) {
    Object.entries(patch || {}).forEach(([key, value]) => {
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        const base = target[key] && typeof target[key] === 'object' && !Array.isArray(target[key])
          ? target[key] : {};
        target[key] = mergeObjects(base, value);
      } else target[key] = value;
    });
    return target;
  }

  function datePrecision(raw) {
    const value = String(raw || '').trim();
    if (!value) return 'unknown';
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return 'day';
    if (/^\d{4}年\d{1,2}月$/.test(value) || /^\d{4}-\d{1,2}$/.test(value)
        || /^\d{1,2}月$/.test(value)) return 'month';
    if (/至|到|~|～|—|–/.test(value)) return 'range';
    return 'unknown';
  }

  const fieldStateOptions = [
    ['', '已记录/未标记'], ['unknown', '保留为未知'],
    ['unrecorded', '保留为未记录'], ['not_implemented', '标记为未实施'],
  ];

  Object.assign(ChatApp.prototype, {
    async _agriRequest(path, options = {}) {
      const headers = Object.assign({}, options.headers || {});
      if (options.body !== undefined && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
      const response = await this._fetchAuth(`/api/agri${path}`, {
        credentials: 'same-origin', ...options, headers,
      });
      const contentType = response.headers.get('Content-Type') || '';
      const payload = contentType.includes('application/json')
        ? await response.json().catch(() => ({})) : {};
      if (!response.ok) {
        const error = new Error(payload.error || `请求失败（${response.status}）`);
        error.status = response.status;
        error.details = payload.details;
        throw error;
      }
      return payload;
    },

    _agriMessage(message, kind = 'info') {
      const content = document.getElementById('agri-content');
      if (!content) return;
      const target = content.querySelector('[data-agri-message]') || node('div');
      target.className = `agri-card ${kind === 'error' ? 'error' : ''}`;
      target.dataset.agriMessage = 'true';
      target.setAttribute('role', kind === 'error' ? 'alert' : 'status');
      target.textContent = message;
      if (!target.parentNode) content.prepend(target);
    },

    _agriOpenWorkspace(title) {
      const panel = document.getElementById('agri-workspace');
      if (!panel) return;
      panel.classList.add('open');
      panel.setAttribute('aria-hidden', 'false');
      document.getElementById('agri-title').textContent = title;
      document.getElementById('settings-panel')?.classList.remove('open');
    },

    _agriCloseWorkspace() {
      const panel = document.getElementById('agri-workspace');
      if (!panel) return;
      panel.classList.remove('open');
      panel.setAttribute('aria-hidden', 'true');
    },

    async openAgriView(view) {
      const titles = {
        record: '记农事', records: '我的记录', context: '地块与作季',
        capabilities: '功能与连接',
      };
      const title = titles[view] || titles.record;
      this._agriOpenWorkspace(title);
      const content = document.getElementById('agri-content');
      content.replaceChildren();
      try {
        if (view === 'records') await this._agriLoadRecords(content);
        else if (view === 'context') await this._agriLoadContext(content);
        else if (view === 'capabilities') await this._agriLoadCapabilities(content);
        else await this._agriRenderRecordWorkspace(content);
      } catch (error) {
        this._agriMessage(error.message || '暂时无法读取农事服务，请稍后重试。', 'error');
      }
      document.getElementById('sidebar')?.classList.remove('open');
    },

    async _agriLoadSchema() {
      if (this._agriSchema) return this._agriSchema;
      this._agriSchema = await this._agriRequest('/schema');
      return this._agriSchema;
    },

    async _agriLoadContext(content) {
      const result = await this._agriRequest('/context');
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h4', '我的地块与作季'));
      const plots = Array.isArray(result.plots) ? result.plots : [];
      const seasons = Array.isArray(result.seasons) ? result.seasons : [];
      if (!plots.length && !seasons.length) {
        section.appendChild(node('p', '还没有可选的地块或作季。记农事时可先按本次描述记录。', 'agri-muted'));
      }
      section.appendChild(node('p', `地块：${plots.length} 个`, 'agri-muted'));
      plots.forEach((plot) => section.appendChild(this._agriSimpleEntry(plot)));
      section.appendChild(node('p', `作季：${seasons.length} 个`, 'agri-muted'));
      seasons.forEach((season) => section.appendChild(this._agriSimpleEntry(season)));
      content.appendChild(section);
    },

    _agriSimpleEntry(value) {
      const row = node('div', undefined, 'agri-card');
      const name = value && (value.name || value.label || value.season_label || value.id);
      row.textContent = [name, value && value.crop_type, value && value.area_mu != null ? `${value.area_mu} 亩` : '']
        .filter(Boolean).join(' · ') || '信息待补充';
      return row;
    },

    async _agriLoadCapabilities(content) {
      const session = this.sessionId ? `?session_id=${encodeURIComponent(this.sessionId)}` : '';
      const result = await this._agriRequest(`/capabilities${session}`);
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h4', '可用的农事能力'));
      const items = Array.isArray(result.capabilities) ? result.capabilities : [];
      if (!items.length) section.appendChild(node('p', '目前没有已发布的能力状态。', 'agri-muted'));
      items.forEach((item) => {
        const card = node('div', undefined, 'agri-card');
        card.appendChild(node('strong', item.name || item.id || '农事能力'));
        card.appendChild(node('div', item.description || '暂无说明。', 'agri-muted'));
        const status = item.available ? '可用' : (item.status || '未接入');
        card.appendChild(node('div', `状态：${status}`, 'agri-muted'));
        section.appendChild(card);
      });
      section.appendChild(node('p', '遥感、GIS/栅格分析和作物模型计算尚未接入本网页。', 'agri-muted'));
      content.appendChild(section);

      const skillsSection = node('section', undefined, 'agri-section');
      skillsSection.appendChild(node('h4', '可用的技能规范'));
      const skills = result.skills && Array.isArray(result.skills.items) ? result.skills.items : [];
      if (!skills.length) {
        skillsSection.appendChild(node('p', '未加载可展示的农业技能摘要（not_ready）；不会执行技能指令。', 'agri-muted'));
      } else {
        skills.forEach((skill) => {
          const card = node('div', undefined, 'agri-card');
          card.appendChild(node('strong', skill.name || '技能规范'));
          card.appendChild(node('div', skill.description || '暂无摘要。', 'agri-muted'));
          card.appendChild(node('div', '状态：只读规范摘要，不代表网页已执行。', 'agri-muted'));
          skillsSection.appendChild(card);
        });
      }
      content.appendChild(skillsSection);

      const technical = node('details', undefined, 'agri-section');
      technical.appendChild(node('summary', '技术连接状态（只读）'));
      const mcp = result.mcp_status || {};
      technical.appendChild(node('p', mcp.message
        || 'MCP 状态未知；本页面不会自动初始化或连接 MCP。', 'agri-muted'));
      content.appendChild(technical);
    },

    async _agriLoadRecords(content) {
      const result = await this._agriRequest('/records');
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h4', '已确认的农事记录'));
      const records = Array.isArray(result.records) ? result.records : [];
      if (!records.length) section.appendChild(node('p', '还没有正式保存的农事记录。确认草稿后，记录会出现在这里。', 'agri-muted'));
      records.forEach((record) => {
        const row = node('article', undefined, 'agri-record');
        row.appendChild(node('strong', this._agriRecordTitle(record)));
        row.appendChild(node('p', this._agriRecordSummary(record), 'agri-muted'));
        const actions = node('div', undefined, 'agri-actions');
        const detail = node('button', '查看记录');
        detail.type = 'button';
        detail.addEventListener('click', () => this._agriShowRecord(record.id));
        const exportButton = node('button', '导出标准 JSON');
        exportButton.type = 'button';
        exportButton.addEventListener('click', () => { window.location.href = `/api/agri/records/${encodeURIComponent(record.id)}/export`; });
        actions.append(detail, exportButton);
        row.appendChild(actions);
        section.appendChild(row);
      });
      content.appendChild(section);
    },

    _agriRecordData(record) {
      if (!record || typeof record !== 'object') return {};
      if (record.record && typeof record.record === 'object') return record.record;
      if (record.data && record.data.record && typeof record.data.record === 'object') return record.data.record;
      if (record.data && typeof record.data === 'object') return record.data;
      return record;
    },

    _agriRecordTitle(record) {
      const data = this._agriRecordData(record);
      return [data.event_type || data.activity_type || data.operation || data.crop,
        data.date || data.date_text, record && (record.id || '')]
        .filter(Boolean).join(' · ') || '农事记录';
    },

    _agriRecordSummary(record) {
      const data = this._agriRecordData(record);
      const items = Object.entries(data).filter(([key]) => key !== 'events').slice(0, 4).map(([key, value]) =>
        `${key}: ${typeof value === 'object' ? JSON.stringify(value) : value}`);
      return items.join(' · ') || '已正式保存';
    },

    async _agriShowRecord(id) {
      const result = await this._agriRequest(`/records/${encodeURIComponent(id)}`);
      const content = document.getElementById('agri-content');
      content.replaceChildren();
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h4', '农事记录详情'));
      section.appendChild(node('pre', JSON.stringify(result, null, 2), 'agri-card'));
      content.appendChild(section);
    },

    async _agriEnsureSession() {
      if (this.sessionId) return this.sessionId;
      const response = await this._fetchAuth('/api/prompt', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({prompt: '', session_id: ''}),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.session_id) throw new Error(result.error || '请先登录并建立对话。');
      this.sessionId = result.session_id;
      this._loadSettings();
      this._connectWS(this.sessionId);
      if (this.loadSessions) this.loadSessions();
      return this.sessionId;
    },

    async createAgriDraft(sourceText = '') {
      const startGeneration = this._agriSessionGeneration || 0;
      try {
        const sessionId = await this._agriEnsureSession();
        if (startGeneration !== (this._agriSessionGeneration || 0)
            || sessionId !== this.sessionId) return;
        const text = sourceText || document.getElementById('prompt-input').value.trim();
        const attachmentIds = (this._agriPendingAttachments || []).map((item) => item.id).filter(Boolean);
        const form = this._agriCollectStructuredForm(document.getElementById('agri-content'));
        if (form.collection_errors && form.collection_errors.length) {
          this._agriMessage(form.collection_errors[0], 'error');
          return;
        }
        const selected = this._agriSelectedContext || {};
        const selectedContext = Object.assign({}, selected.context || {}, form.context || {});
        const fixedPair = !!(selected.plot_id && selected.season_id);
        const hasExplicitUnknown = (path) => {
          const state = form.field_meta && form.field_meta[fieldMetaPath(path)]
            && form.field_meta[fieldMetaPath(path)].state;
          return ['unknown', 'unrecorded'].includes(state);
        };
        const areaState = form.field_meta && form.field_meta['basic_info.area_mu'];
        const areaUnknown = areaState && ['unknown', 'unrecorded'].includes(areaState.state);
        const contextReady = fixedPair || ((!!selectedContext.plot_name || hasExplicitUnknown('context.plot_name'))
          && (!!selectedContext.season_label || hasExplicitUnknown('context.season_label'))
          && (!!selectedContext.crop_type || hasExplicitUnknown('basic_info.crop_type'))
          && (selectedContext.area_mu != null || areaUnknown));
        if (!contextReady) {
          this._agriSourceBuffer = text;
          this._agriOpenWorkspace('记农事');
          await this.openAgriView('record');
          const sourceInput = document.getElementById('agri-source-text');
          if (sourceInput) sourceInput.value = text;
          this._agriMessage('请先在表单确认地块、作季和作物后再建立草稿，确保记录归属正确；面积可明确标为未知。', 'info');
          return;
        }
        if (!text && !attachmentIds.length && !form.hasData) {
          this._agriOpenWorkspace('记农事');
          await this.openAgriView('record');
          this._agriMessage('请先写下本次农事，或添加照片、文件、录音。', 'info');
          return;
        }
        const context = Object.assign({}, this._agriSelectedContext || {});
        context.context = Object.assign({}, context.context || {}, form.context);
        const basicInfo = form.data.record && form.data.record.basic_info;
        if (basicInfo) {
          if (context.context.plot_name && !basicInfo.management_zone) {
            basicInfo.management_zone = context.context.plot_name;
          }
          if (context.context.crop_type && !basicInfo.crop_type) {
            basicInfo.crop_type = context.context.crop_type;
          }
          if (context.context.area_mu != null) basicInfo.area_mu = Number(context.context.area_mu);
        } else if (Object.keys(context.context).length) {
          form.data.record = {basic_info: {}};
          if (context.context.plot_name) form.data.record.basic_info.management_zone = context.context.plot_name;
          if (context.context.crop_type) form.data.record.basic_info.crop_type = context.context.crop_type;
          if (context.context.area_mu != null) {
            form.data.record.basic_info.area_mu = Number(context.context.area_mu);
          }
        }
        form.hasData = form.hasData || Object.keys(context.context).length > 0;
        let result = await this._agriRequest('/drafts', {
          method: 'POST', body: JSON.stringify({
            session_id: sessionId, text, attachment_ids: attachmentIds,
            mode: this._agriRecordMode || 'append',
            plot_id: context.plot_id || null, season_id: context.season_id || null,
            context: context.context || null,
          }),
        });
        if (sessionId !== this.sessionId || startGeneration !== (this._agriSessionGeneration || 0)) {
          if (!this._agriDraftBySession) this._agriDraftBySession = new Map();
          this._agriDraftBySession.set(sessionId, result);
          return;
        }
        this._agriSelectedContext = {
          plot_id: result.plot_id || context.plot_id || null,
          season_id: result.season_id || context.season_id || null,
          context: result.context || context.context || {},
        };
        if (form.hasData) {
          result = await this._agriRequest(`/drafts/${encodeURIComponent(result.id)}`, {
            method: 'PATCH', body: JSON.stringify({revision: result.revision,
              patch: {data: form.data, field_meta: form.field_meta}}),
          });
          if (sessionId !== this.sessionId || startGeneration !== (this._agriSessionGeneration || 0)) {
            if (!this._agriDraftBySession) this._agriDraftBySession = new Map();
            this._agriDraftBySession.set(sessionId, result);
            return;
          }
        }
        this._agriDraft = result;
        document.getElementById('prompt-input').value = '';
        this._agriPendingAttachments = [];
        if (this._agriPendingAttachmentsBySession) this._agriPendingAttachmentsBySession.set(sessionId, []);
        await this.openAgriView('record');
        this._agriDraft = result;
        this._agriRenderDraft(result);
      } catch (error) {
        this._addError(error.message || '创建农事草稿失败。');
      }
    },

    async _agriRenderRecordWorkspace(content) {
      const schema = await this._agriLoadSchema();
      const context = await this._agriRequest('/context');
      this._agriAvailableContext = context;
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h4', '本次农事'));
      section.appendChild(node('p', '先填写本次操作；信息不足时只补问必要内容，确认后才会成为正式记录。地块、作季、作物和面积会在创建时绑定；如需更换，请取消草稿并重新创建。', 'agri-muted'));
      const mode = node('select');
      mode.id = 'agri-record-mode';
      [["append", "日常追加"], ["initial", "首次建档"]].forEach(([value, label]) => {
        const option = node('option', label);
        option.value = value;
        mode.appendChild(option);
      });
      mode.value = this._agriRecordMode || 'append';
      mode.addEventListener('change', () => { this._agriRecordMode = mode.value; });
      section.appendChild(node('label', '记录方式', 'agri-field')).appendChild(mode);

      const savedContext = this._agriSelectedContext || {};
      const availablePlots = context.plots || [];
      const availableSeasons = context.seasons || [];
      if (!savedContext.plot_id && !savedContext.season_id && availablePlots.length === 1
          && availableSeasons.length === 1 && availableSeasons[0].plot_id === availablePlots[0].id) {
        const onlySeason = availableSeasons[0];
        const onlyPlot = availablePlots[0];
        this._agriSelectedContext = {plot_id: onlyPlot.id, season_id: onlySeason.id,
          context: {plot_name: onlyPlot.name, season_label: onlySeason.label || onlySeason.season_label,
            crop_type: onlySeason.crop_type || onlyPlot.crop_type, area_mu: onlyPlot.area_mu}};
      }
      const plotSelect = this._agriContextSelect('agri-plot', '关联地块（可暂不选择）', context.plots || []);
      const seasonSelect = this._agriContextSelect('agri-season', '关联作季（可暂不选择）', context.seasons || []);
      section.append(plotSelect.label, seasonSelect.label);
      seasonSelect.select.addEventListener('change', () => {
        const season = (context.seasons || []).find((item) => item.id === seasonSelect.select.value);
        if (season && season.plot_id) plotSelect.select.value = season.plot_id;
      });
      const selectedSeason = (context.seasons || []).find((item) => item.id === seasonSelect.select.value);
      const selectedPlotId = plotSelect.select.value || (selectedSeason && selectedSeason.plot_id);
      const selectedPlot = (context.plots || []).find((item) => item.id === selectedPlotId);
      const selectedContext = this._agriSelectedContext?.context || {};
      const seasonLabel = this._agriFarmField('season_label', '作季名称', 'text',
        (selectedSeason && (selectedSeason.label || selectedSeason.season_label || selectedSeason.name))
          || selectedContext.season_label || '');
      section.appendChild(seasonLabel);
      section.appendChild(node('label', '农事描述或附件说明', 'agri-field'));
      const source = node('textarea');
      source.id = 'agri-source-text';
      source.placeholder = '例如：今天早上给东田追肥两斤。日期不确定时照实写，不需要猜。';
      source.value = this._agriSourceBuffer || '';
      source.addEventListener('input', () => { this._agriSourceBuffer = source.value; });
      section.appendChild(source);
      const fieldSection = node('section', undefined, 'agri-card');
      fieldSection.appendChild(node('strong', '田间基础信息（可选）'));
      const plotNameField = this._agriFarmField('plot_name', '地块名称', 'text',
        (selectedPlot && selectedPlot.name) || selectedContext.plot_name || '');
      if (selectedPlot) plotNameField.querySelector('input').readOnly = true;
      fieldSection.appendChild(plotNameField);
      const crop = node('label', '作物', 'agri-field');
      const cropSelect = node('select');
      cropSelect.dataset.farmField = 'crop_type';
      [['', '暂不填写'], ['rice', '水稻'], ['winter_wheat', '冬小麦'], ['spring_wheat', '春小麦']]
        .forEach(([value, label]) => {
          const option = node('option', label);
          option.value = value;
          cropSelect.appendChild(option);
        });
      cropSelect.value = (selectedSeason && selectedSeason.crop_type)
        || (selectedPlot && selectedPlot.crop_type) || selectedContext.crop_type || '';
      if ((selectedSeason && selectedSeason.crop_type) || (selectedPlot && selectedPlot.crop_type)) {
        cropSelect.disabled = true;
      }
      fieldSection.appendChild(crop).appendChild(cropSelect);
      crop.appendChild(this._agriFieldStateControl('record.basic_info.crop_type', {}, cropSelect));
      const areaField = this._agriFarmField('area_mu', '面积（亩）', 'number',
        (selectedPlot && selectedPlot.area_mu != null) ? selectedPlot.area_mu : (selectedContext.area_mu ?? ''));
      if (selectedPlot && selectedPlot.area_mu != null) areaField.querySelector('input').readOnly = true;
      fieldSection.append(
        areaField,
        this._agriFarmField('variety_name', '品种（可选）', 'text', ''),
        this._agriFarmField('crop_year', '生产年份（可选）', 'number', ''),
      );
      section.appendChild(fieldSection);
      const surveyDetails = node('details', undefined, 'agri-card');
      surveyDetails.appendChild(node('summary', '补充完整调查表（可选）'));
      this._agriRenderSurveyEditor(surveyDetails);
      surveyDetails.open = mode.value === 'initial';
      section.appendChild(surveyDetails);
      this._agriRenderEventEditor(section, [], 'entry');
      const advanced = node('details', undefined, 'agri-card');
      advanced.appendChild(node('summary', '高级导入（可选）'));
      advanced.appendChild(node('p', '通常使用上方中文表单即可；需要批量导入时可粘贴 record 与 events JSON。', 'agri-muted'));
      const manual = node('textarea');
      manual.id = 'agri-manual-json';
      manual.rows = 8;
      manual.setAttribute('aria-label', '高级结构化农事 JSON');
      manual.value = JSON.stringify({record: {}, events: []}, null, 2);
      advanced.appendChild(manual);
      const manualApply = node('button', '应用高级 JSON');
      manualApply.type = 'button';
      manualApply.addEventListener('click', () => this._agriApplyManualJSON(manual.value));
      advanced.appendChild(manualApply);
      section.appendChild(advanced);
      if (this._agriPendingAttachments && this._agriPendingAttachments.length) {
        const attached = node('div', `已附加 ${this._agriPendingAttachments.length} 个来源`, 'agri-muted');
        section.appendChild(attached);
      }
      const actions = node('div', undefined, 'agri-actions');
      const create = node('button', '建立农事草稿', 'primary');
      create.type = 'button';
      create.addEventListener('click', () => {
        const selectedSeason = (context.seasons || []).find((item) => item.id === seasonSelect.select.value);
        const selectedPlot = (context.plots || []).find((item) => item.id === plotSelect.select.value);
        if (selectedPlot && selectedSeason && selectedSeason.plot_id
            && selectedSeason.plot_id !== selectedPlot.id) {
          this._agriMessage('所选作季不属于当前地块，请改选匹配的地块和作季。', 'error');
          return;
        }
        const plotId = plotSelect.select.value || (selectedSeason && selectedSeason.plot_id) || null;
        const plot = selectedPlot || (context.plots || []).find((item) => item.id === plotId);
        const form = this._agriCollectStructuredForm(section);
        if (form.collection_errors && form.collection_errors.length) {
          this._agriSourceBuffer = source.value;
          this._agriMessage(form.collection_errors[0], 'error');
          return;
        }
        const formContext = Object.assign({}, form.context);
        if (!formContext.plot_name && plot) formContext.plot_name = plot.name || '';
        if (!formContext.season_label && selectedSeason) {
          formContext.season_label = selectedSeason.label || selectedSeason.season_label || selectedSeason.name || '';
        }
        if (formContext.area_mu == null && plot && plot.area_mu != null) {
          formContext.area_mu = Number(plot.area_mu);
        }
        if (!formContext.crop_type && selectedSeason && selectedSeason.crop_type) {
          formContext.crop_type = selectedSeason.crop_type;
        }
        const explicitlyUnrecorded = (path) => {
          const state = form.field_meta && form.field_meta[fieldMetaPath(path)]
            && form.field_meta[fieldMetaPath(path)].state;
          return ['unknown', 'unrecorded'].includes(state);
        };
        const areaExplicitlyUnknown = explicitlyUnrecorded('basic_info.area_mu');
        const plotExplicitlyUnknown = explicitlyUnrecorded('context.plot_name');
        const seasonExplicitlyUnknown = explicitlyUnrecorded('context.season_label');
        const cropExplicitlyUnknown = explicitlyUnrecorded('basic_info.crop_type');
        if (!(plotId && seasonSelect.select.value)
            && ((!formContext.plot_name && !plotExplicitlyUnknown)
              || (!formContext.season_label && !seasonExplicitlyUnknown)
              || (!formContext.crop_type && !cropExplicitlyUnknown)
              || (formContext.area_mu == null && !areaExplicitlyUnknown))) {
          this._agriSourceBuffer = source.value;
          this._agriMessage('建立草稿前请确认地块名称、作季名称和作物；面积可填写数值，或在面积信息状态中明确标为未知/未记录。', 'error');
          return;
        }
        this._agriSelectedContext = {plot_id: plotId,
          season_id: seasonSelect.select.value || null, context: formContext};
        this._agriSourceBuffer = source.value;
        this.createAgriDraft(source.value.trim());
      });
      actions.appendChild(create);
      section.appendChild(actions);
      content.appendChild(section);
      if (this._agriDraft && this._agriDraft.session_id === this.sessionId
          && !['cancelled', 'confirmed'].includes(this._agriDraft.status)) {
        this._agriRenderDraft(this._agriDraft);
      }
      void schema;
    },

    _agriContextSelect(id, label, values) {
      const wrapper = node('label', label, 'agri-field');
      const select = node('select');
      select.id = id;
      const blank = node('option', '不指定');
      blank.value = '';
      select.appendChild(blank);
      values.forEach((item) => {
        const option = node('option', item.name || item.label || item.season_label || item.id);
        option.value = item.id || '';
        select.appendChild(option);
      });
      const state = this._agriSelectedContext || {};
      select.value = id === 'agri-plot' ? (state.plot_id || '') : (state.season_id || '');
      wrapper.appendChild(select);
      return {label: wrapper, select};
    },

    _agriFieldMetaAt(fieldMeta, path) {
      const canonical = fieldMetaPath(path);
      const legacy = String(path).replace(/\.(\d+)(?=\.|$)/g, '[$1]');
      return (fieldMeta || {})[canonical] || (fieldMeta || {})[path]
        || (fieldMeta || {})[legacy] || {};
    },

    _agriFieldStateControl(path, meta = {}, sourceInput = null) {
      const canonicalPath = fieldMetaPath(path);
      const label = node('label', '信息状态', 'agri-field agri-field-state');
      const select = node('select');
      select.dataset.fieldState = canonicalPath;
      const metaRaw = meta && meta.raw != null ? String(meta.raw) : '';
      const inputRaw = sourceInput && sourceInput.value != null ? String(sourceInput.value) : '';
      select.dataset.fieldStateRaw = metaRaw || inputRaw;
      if (sourceInput && sourceInput.addEventListener) {
        const updateRaw = () => {
          select.dataset.fieldStateRaw = sourceInput.value;
          if (String(sourceInput.value || '').trim()) select.value = '';
        };
        sourceInput.addEventListener('input', updateRaw);
        sourceInput.addEventListener('change', updateRaw);
      }
      fieldStateOptions.forEach(([value, text]) => {
        const option = node('option', text);
        option.value = value;
        select.appendChild(option);
      });
      select.value = meta && ['unknown', 'unrecorded', 'not_implemented'].includes(meta.state)
        ? meta.state : '';
      label.appendChild(select);
      return label;
    },

    _agriCollectFieldMeta(root, current = {}) {
      const fieldMeta = {};
      Object.entries(current || {}).forEach(([path, meta]) => {
        const canonical = fieldMetaPath(path);
        if (!Object.prototype.hasOwnProperty.call(fieldMeta, canonical) || !path.startsWith('record.')) {
          fieldMeta[canonical] = meta;
        }
      });
      const indexedPrefixes = [];
      if (root && root.querySelectorAll) {
        if (Array.from(root.querySelectorAll('[data-agri-event-list]'))
          .some((list) => list.dataset && list.dataset.agriEventList)) indexedPrefixes.push('events');
        if (Array.from(root.querySelectorAll('[data-fertilizer-nutrient-list]'))
          .some((list) => list.dataset && list.dataset.fertilizerNutrientList)) {
          indexedPrefixes.push('fertilizer_nutrients');
        }
        if (Array.from(root.querySelectorAll('[data-scouting-list]'))
          .some((list) => list.dataset && list.dataset.scoutingList)) {
          indexedPrefixes.push('scouting_and_phenology.scouting_records');
        }
        root.querySelectorAll('[data-record-array-list]').forEach((list) => {
          if (list.dataset.recordArrayList) indexedPrefixes.push(list.dataset.recordArrayList);
        });
      }
      Object.keys(fieldMeta).forEach((path) => {
        if (indexedPrefixes.some((prefix) => path.startsWith(`${prefix}[`))) delete fieldMeta[path];
      });
      const controls = root && root.querySelectorAll ? root.querySelectorAll('[data-field-state]') : [];
      controls.forEach((select) => {
        const path = fieldMetaPath(select.dataset.fieldState);
        if (!path) return;
        if (['unknown', 'unrecorded', 'not_implemented'].includes(select.value)) {
          const raw = String(select.dataset.fieldStateRaw || '').trim()
            || (select.value === 'unrecorded' ? '未记录' : '未知');
          fieldMeta[path] = Object.assign({}, fieldMeta[path] || {}, {
            state: select.value, source: 'farmer_reported', raw, precision: datePrecision(raw),
          });
        } else if (Object.prototype.hasOwnProperty.call(fieldMeta, path)) {
          const raw = String(select.dataset.fieldStateRaw || '').trim();
          if (raw) {
            fieldMeta[path] = {state: 'known', source: 'farmer_reported', raw,
              precision: datePrecision(raw)};
          } else delete fieldMeta[path];
        }
      });
      const collectionLabels = {known: '有记录', not_implemented: '明确未实施',
        unrecorded: '未记录', unknown: '未知'};
      const collectionStates = root && root.querySelectorAll
        ? root.querySelectorAll('[data-survey-collection-state]') : [];
      collectionStates.forEach((select) => {
        if (!select.dataset.surveyCollectionState) return;
        const path = fieldMetaPath(select.dataset.surveyCollectionState);
        if (!path) return;
        const raw = collectionLabels[select.value];
        if (raw) {
          fieldMeta[path] = {state: select.value, source: 'farmer_reported', raw,
            precision: 'unknown'};
        } else delete fieldMeta[path];
      });
      return fieldMeta;
    },

    _agriFarmField(key, labelText, type = 'text', value = '') {
      const label = node('label', labelText, 'agri-field');
      const input = node('input');
      input.type = type;
      input.dataset.farmField = key;
      if (type === 'number') input.step = 'any';
      input.value = value == null ? '' : String(value);
      label.appendChild(input);
      const recordField = ({area_mu: 'area_mu', crop_type: 'crop_type',
        variety_name: 'variety_name', crop_year: 'crop_year'})[key];
      if (key === 'plot_name') label.appendChild(this._agriFieldStateControl('context.plot_name', {}, input));
      else if (recordField) label.appendChild(this._agriFieldStateControl(`record.basic_info.${recordField}`, {}, input));
      else if (key === 'season_label') label.appendChild(this._agriFieldStateControl('context.season_label', {}, input));
      return label;
    },

    _agriSurveyField(path, labelText, type = 'text', options = [], value = '', fieldMeta = {}) {
      const label = node('label', labelText, 'agri-field');
      let input;
      if (type === 'select') {
        input = node('select');
        options.forEach(([valueOption, text]) => {
          const option = node('option', text);
          option.value = valueOption;
          input.appendChild(option);
        });
      } else if (type === 'textarea') input = node('textarea');
      else {
        input = node('input');
        input.type = type === 'date' ? 'text' : type;
        if (type === 'number') input.step = 'any';
        if (type === 'date') input.placeholder = 'YYYY-MM-DD、年月或范围；不确定请选信息状态';
      }
      input.dataset.surveyField = path;
      input.value = Array.isArray(value) ? value.join('、') : (value == null ? '' : String(value));
      label.appendChild(input);
      label.appendChild(this._agriFieldStateControl(`record.${path}`, this._agriFieldMetaAt(fieldMeta, `record.${path}`), input));
      return label;
    },

    _agriRecordCollectionStateControl(path, values = [], fieldMeta = {}) {
      const label = node('label', '记录状态', 'agri-field');
      const select = node('select');
      select.dataset.surveyCollectionState = path;
      const options = [
        ['', '请选择状态'], ['known', '有记录'], ['not_implemented', '明确未实施'],
        ['unrecorded', '未记录'], ['unknown', '未知'],
      ];
      options.forEach(([value, text]) => {
        const option = node('option', text);
        option.value = value;
        select.appendChild(option);
      });
      const meta = this._agriFieldMetaAt(fieldMeta, path);
      select.value = ['known', 'not_implemented', 'unrecorded', 'unknown'].includes(meta.state)
        ? meta.state : (values.length ? 'known' : '');
      label.appendChild(select);
      return label;
    },

    _agriRenderSurveyEditor(container, record = {}, fieldMeta = {}, questions = []) {
      const details = node('details', undefined, 'agri-section');
      details.appendChild(node('summary', '完整调查标准字段（可选）'));
      const survey = node('section', undefined, 'agri-card');
      survey.appendChild(node('h4', '农事调查标准信息（选填）'));
      survey.appendChild(node('p', '可填写已有的播种、施肥、灌溉、巡田、收获和成本资料；不确定的内容可以留空。', 'agri-muted'));
      surveyFieldGroups.forEach((group) => {
        const section = node('section', undefined, 'agri-card');
        section.appendChild(node('h5', group.title));
        group.fields.forEach(([path, label, type]) => section.appendChild(this._agriSurveyField(
          path, label, type, [], getPath(record, path), fieldMeta)));
        survey.appendChild(section);
      });
      const technology = node('section', undefined, 'agri-card');
      technology.appendChild(node('h5', '小麦耕作与滴灌技术'));
      technology.appendChild(this._agriSurveyField('sowing_technology', '播种/耕作技术（可用顿号或分号分隔）', 'textarea', [], record.sowing_technology, fieldMeta));
      const drip = this._agriSurveyField('drip_tape', '滴灌带铺设时机', 'select', [
        ['', '暂不填写'], ['播种时铺设', '播种时铺设'], ['苗后铺设', '苗后铺设'], ['暂不考虑', '暂不考虑'],
      ], record.drip_tape, fieldMeta);
      technology.appendChild(drip);
      survey.appendChild(technology);
      this._agriRenderNutrientEditor(survey,
        Array.isArray(record.fertilizer_nutrients) ? record.fertilizer_nutrients : [], fieldMeta);
      this._agriRenderScoutingEditor(survey,
        Array.isArray(getPath(record, 'scouting_and_phenology.scouting_records'))
          ? getPath(record, 'scouting_and_phenology.scouting_records') : [], fieldMeta);
      recordCollections.forEach(([path, title]) => {
        const collection = node('section', undefined, 'agri-card');
        collection.appendChild(node('h5', title));
        collection.appendChild(this._agriRecordCollectionStateControl(
          path, Array.isArray(getPath(record, path)) ? getPath(record, path) : [], fieldMeta));
        this._agriRenderRecordArrayEditor(collection, record, path, title, fieldMeta);
        survey.appendChild(collection);
      });
      const surveyPaths = surveyFieldGroups.flatMap((group) => group.fields.map(([path]) => path))
        .concat(['sowing_technology', 'drip_tape']);
      const hasProvidedValue = surveyPaths.some((path) => {
        const value = getPath(record, path);
        return value != null && value !== '' && (!Array.isArray(value) || value.length > 0);
      }) || (Array.isArray(record.fertilizer_nutrients) && record.fertilizer_nutrients.length > 0)
        || (Array.isArray(getPath(record, 'scouting_and_phenology.scouting_records'))
          && getPath(record, 'scouting_and_phenology.scouting_records').length > 0);
      const metaPaths = Object.keys(fieldMeta || {}).map(fieldMetaPath);
      const questionPaths = (Array.isArray(questions) ? questions : [])
        .map((question) => fieldMetaPath(question.field || ''));
      details.open = this._agriRecordMode === 'initial' || hasProvidedValue || surveyPaths.some((path) => {
        const canonical = fieldMetaPath(path);
        return metaPaths.includes(canonical) || questionPaths.includes(canonical);
      }) || recordCollections.some(([path]) => {
        const values = getPath(record, path);
        return (Array.isArray(values) && values.length > 0)
          || metaPaths.includes(path) || questionPaths.includes(path);
      }) || ['fertilizer_nutrients', 'scouting_and_phenology.scouting_records']
        .some((path) => metaPaths.some((metaPath) => metaPath.startsWith(`${path}[`))
          || questionPaths.some((questionPath) => questionPath.startsWith(`${path}[`)));
      details.appendChild(survey);
      container.appendChild(details);
      return details;
    },

    _agriNutrientCard(value = {}, index = 0, fieldMeta = {}) {
      const card = node('article', undefined, 'agri-card agri-nutrient-card');
      card.dataset.fertilizerNutrient = 'true';
      card.dataset.nutrientIndex = index;
      nutrientFields.forEach(([key, labelText, type, options]) => {
        const label = node('label', labelText, 'agri-field');
        let input;
        if (type === 'select') {
          input = node('select');
          options.forEach(([optionValue, optionText]) => {
            const option = node('option', optionText);
            option.value = optionValue;
            input.appendChild(option);
          });
          input.value = value[key] || '';
        } else {
          input = node('input');
          input.type = type;
          if (type === 'number') input.step = 'any';
          input.value = value[key] == null ? '' : String(value[key]);
        }
        input.dataset.nutrientField = key;
        label.appendChild(input);
        const path = `fertilizer_nutrients[${index}].${key}`;
        label.appendChild(this._agriFieldStateControl(path, this._agriFieldMetaAt(fieldMeta, path), input));
        card.appendChild(label);
      });
      const remove = node('button', '删除这条肥料配方');
      remove.type = 'button';
      remove.addEventListener('click', () => {
        const list = card.parentNode;
        card.remove();
        reindexFieldStates(list, (item) => item.dataset.fertilizerNutrient === 'true',
          'nutrientIndex', 'fertilizer_nutrients');
      });
      card.appendChild(remove);
      return card;
    },

    _agriRenderNutrientEditor(container, nutrients = [], fieldMeta = {}) {
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h5', '肥料养分与产品配方（可添加多条）'));
      section.appendChild(node('p', '填写 N、P₂O₅、K₂O 含量百分比及产品用量；原始单位和用量基准请照实选择。', 'agri-muted'));
      const list = node('div');
      list.dataset.fertilizerNutrientList = 'true';
      (Array.isArray(nutrients) ? nutrients : []).forEach((item, index) => list.appendChild(this._agriNutrientCard(item, index, fieldMeta)));
      const add = node('button', '添加肥料配方');
      add.type = 'button';
      add.addEventListener('click', () => list.appendChild(this._agriNutrientCard({}, list.children.length, fieldMeta)));
      section.append(list, add);
      container.appendChild(section);
      return list;
    },

    _agriScoutingCard(value = {}, index = 0, fieldMeta = {}) {
      const card = node('article', undefined, 'agri-card agri-scouting-card');
      card.dataset.scoutingRecord = 'true';
      card.dataset.scoutingIndex = index;
      scoutingFields.forEach(([key, labelText, type]) => {
        const label = node('label', labelText, 'agri-field');
        const input = type === 'textarea' ? node('textarea') : node('input');
        if (type !== 'textarea') input.type = type;
        input.dataset.scoutingField = key;
        input.value = value[key] == null ? '' : String(value[key]);
        label.appendChild(input);
        const path = `scouting_and_phenology.scouting_records[${index}].${key}`;
        label.appendChild(this._agriFieldStateControl(path, this._agriFieldMetaAt(fieldMeta, path), input));
        card.appendChild(label);
      });
      const remove = node('button', '删除这次巡田');
      remove.type = 'button';
      remove.addEventListener('click', () => {
        const list = card.parentNode;
        card.remove();
        reindexFieldStates(list, (item) => item.dataset.scoutingRecord === 'true',
          'scoutingIndex', 'scouting_and_phenology.scouting_records');
      });
      card.appendChild(remove);
      return card;
    },

    _agriRenderScoutingEditor(container, records = [], fieldMeta = {}) {
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h5', '巡田见闻（可添加多次）'));
      const list = node('div');
      list.dataset.scoutingList = 'true';
      (Array.isArray(records) ? records : []).forEach((item, index) => list.appendChild(this._agriScoutingCard(item, index, fieldMeta)));
      const add = node('button', '添加巡田记录');
      add.type = 'button';
      add.addEventListener('click', () => list.appendChild(this._agriScoutingCard({}, list.children.length, fieldMeta)));
      section.append(list, add);
      container.appendChild(section);
      return list;
    },

    _agriRecordArrayCard(path, index, value = {}, properties = {}, fieldMeta = {}) {
      const card = node('article', undefined, 'agri-card agri-record-array-card');
      card.dataset.recordArrayCard = path;
      card.dataset.recordArrayIndex = index;
      const labels = {date: '日期', amount_kg_per_mu: '用量（kg/亩）', amount_mm: '水量（mm）',
        method: '方式', fertilizer_type: '肥料类型', operation_type: '操作类型',
        target: '防治对象', pesticide_name: '农药名称', dosage: '剂量', notes: '补充说明'};
      Object.entries(properties).forEach(([key, schema]) => {
        const label = node('label', labels[key] || schema.title || key, 'agri-field');
        const type = schema.type === 'number' || schema.type === 'integer' ? 'number'
          : (key === 'date' ? 'text' : 'text');
        const input = type === 'textarea' ? node('textarea') : node('input');
        input.type = type;
        input.dataset.recordArrayField = key;
        input.value = value[key] == null ? '' : String(value[key]);
        label.appendChild(input);
        const fieldPath = fieldMetaPath(`record.${path}[${index}].${key}`);
        label.appendChild(this._agriFieldStateControl(fieldPath, this._agriFieldMetaAt(fieldMeta, fieldPath), input));
        card.appendChild(label);
      });
      const remove = node('button', '删除这条记录');
      remove.type = 'button';
      remove.addEventListener('click', () => {
        const list = card.parentNode;
        card.remove();
        reindexFieldStates(list,
          (item) => item.dataset.recordArrayCard === path, 'recordArrayIndex', path);
      });
      card.appendChild(remove);
      return card;
    },

    _agriRenderRecordArrayEditor(container, record, path, title, fieldMeta = {}) {
      const values = getPath(record, path);
      const entries = Array.isArray(values) ? values : [];
      const recordSchema = (this._agriSchema && this._agriSchema.json_schema
        && this._agriSchema.json_schema.record) || {};
      const schemaPath = path.split('.').reduce((schema, key) => schema && schema.properties && schema.properties[key],
        recordSchema);
      const itemSchema = schemaPath && schemaPath.items || {};
      const itemReference = String(itemSchema.$ref || '').replace(/^#\/\$defs\//, '');
      const referencedItem = itemReference && recordSchema.$defs && recordSchema.$defs[itemReference];
      const properties = itemSchema.properties || (referencedItem && referencedItem.properties)
        || Object.fromEntries(Object.keys(entries[0] || {}).map((key) => [key, {}]));
      if (!entries.length && !Object.keys(properties).length) return;
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h5', `${title}（可编辑/增删）`));
      const list = node('div');
      list.dataset.recordArrayList = path;
      entries.forEach((value, index) => list.appendChild(
        this._agriRecordArrayCard(path, index, value, properties, fieldMeta)));
      const add = node('button', `添加${title}`);
      add.type = 'button';
      add.addEventListener('click', () => list.appendChild(
        this._agriRecordArrayCard(path, list.children.length, {}, properties, fieldMeta)));
      section.append(list, add);
      container.appendChild(section);
    },

    _agriCollectRecordArrays(root) {
      const lists = root && root.querySelectorAll ? root.querySelectorAll('[data-record-array-list]') : [];
      return Array.from(lists).map((list) => {
        const path = list.dataset.recordArrayList;
        const cards = Array.from(list.children || []).filter((card) => card.dataset.recordArrayCard === path);
        const values = cards.map((card) => {
          const item = {};
          card.querySelectorAll('[data-record-array-field]').forEach((input) => {
            const raw = String(input.value || '').trim();
            if (!raw) return;
            item[input.dataset.recordArrayField] = input.type === 'number' && Number.isFinite(Number(raw))
              ? Number(raw) : raw;
          });
          return item;
        }).filter((item) => Object.keys(item).length);
        return {path, values};
      });
    },

    _agriRecordCollectionErrors(root, fieldMeta = {}, mode = this._agriRecordMode || 'append') {
      const counts = new Map(this._agriCollectRecordArrays(root)
        .map(({path, values}) => [path, values.length]));
      const errors = [];
      recordCollections.forEach(([path, title]) => {
        const state = fieldMeta[path] && fieldMeta[path].state;
        const count = counts.get(path) || 0;
        if (state === 'known' && count === 0) {
          errors.push(`${title}已标记“有记录”，请至少添加一条事件，或更正记录状态。`);
        } else if (mode === 'initial'
            && !['known', 'not_implemented', 'unrecorded', 'unknown'].includes(state)) {
          errors.push(`完整建档请确认${title}状态：有记录、明确未实施、未记录或未知。`);
        }
      });
      return errors;
    },

    _agriRenderEventEditor(container, events = [], scope = 'entry', fieldMeta = {}) {
      const section = node('section', undefined, 'agri-section');
      section.appendChild(node('h4', '本次田间操作（可添加多笔）'));
      section.appendChild(node('p', '可分别记录追肥、灌溉或植保；未确认的日期和用量可以留空。', 'agri-muted'));
      const list = node('div');
      list.dataset.agriEventList = scope;
      (Array.isArray(events) ? events : []).forEach((event, index) => list.appendChild(this._agriEventCard(event, scope, index, fieldMeta)));
      const add = node('button', '添加一笔操作');
      add.type = 'button';
      add.addEventListener('click', () => list.appendChild(this._agriEventCard({}, scope, list.children.length, fieldMeta)));
      section.append(list, add);
      container.appendChild(section);
      return list;
    },

    _agriEventCard(event = {}, scope = 'entry', index = 0, fieldMeta = {}) {
      const card = node('article', undefined, 'agri-card agri-event-card');
      card.dataset.agriEvent = 'true';
      card.dataset.eventScope = scope;
      card.dataset.eventIndex = index;
      const categoryLabel = node('label', '操作类型', 'agri-field');
      const category = node('select');
      category.dataset.eventField = 'category';
      [['fertilization', '追肥'], ['irrigation', '灌溉'], ['protection', '植保']]
        .forEach(([value, label]) => {
          const option = node('option', label);
          option.value = value;
          category.appendChild(option);
        });
      const selectedCategory = event.category === 'plant_protection' ? 'protection'
        : (event.category || 'fertilization');
      category.value = selectedCategory;
      categoryLabel.appendChild(category);
      card.appendChild(categoryLabel);
      const fields = node('div', undefined, 'agri-event-fields');
      const renderFields = (values = event) => {
        fields.replaceChildren();
        const common = [
          ['date', '日期（如不确定可留空）', 'text'],
          ...(eventFieldsByCategory[category.value] || eventFieldsByCategory.fertilization),
          ['raw', '补充说明', 'textarea'],
        ];
        common.forEach(([key, labelText, type, options]) => {
          const label = node('label', labelText, 'agri-field');
          let input;
          if (type === 'select') {
            input = node('select');
            (options || []).forEach(([value, text]) => {
              const option = node('option', text);
              option.value = value;
              input.appendChild(option);
            });
            input.value = values[key] || '';
          } else if (type === 'textarea') {
            input = node('textarea');
            input.value = values[key] || '';
          } else {
            input = node('input');
            input.type = type;
            input.value = values[key] == null ? '' : String(values[key]);
          }
          input.dataset.eventField = key;
          label.appendChild(input);
          if (key !== 'category') {
            const path = `events[${index}].${key}`;
            label.appendChild(this._agriFieldStateControl(path, this._agriFieldMetaAt(fieldMeta, path), input));
          }
          fields.appendChild(label);
        });
      };
      renderFields(event);
      category.addEventListener('change', () => {
        const values = {};
        fields.querySelectorAll('[data-event-field]').forEach((input) => {
          values[input.dataset.eventField] = input.value;
        });
        renderFields(values);
      });
      card.appendChild(fields);
      const remove = node('button', '删除这笔操作');
      remove.type = 'button';
      remove.addEventListener('click', () => {
        const list = card.parentNode;
        card.remove();
        reindexFieldStates(list, (item) => item.dataset.agriEvent === 'true',
          'eventIndex', 'events');
      });
      card.appendChild(remove);
      return card;
    },

    _agriCollectEvents(root, scope = 'entry') {
      const cards = root && root.querySelectorAll ? root.querySelectorAll(`[data-agri-event][data-event-scope="${scope}"]`) : [];
      return Array.from(cards).map((card, index) => {
        const event = {};
        card.querySelectorAll('[data-event-field]').forEach((input) => {
          if (input.value != null && String(input.value).trim()) {
            event[input.dataset.eventField] = String(input.value).trim();
          }
        });
        const eventIndexValue = card.dataset && card.dataset.eventIndex;
        const canonicalIndex = Number.isInteger(Number(eventIndexValue)) && eventIndexValue !== undefined
          ? Number(eventIndexValue) : index;
        const explicitUnknownPeriod = Array.from(card.querySelectorAll('[data-field-state]') || []).some((control) =>
          fieldMetaPath(control.dataset.fieldState) === `events[${canonicalIndex}].period`
            && control.value === 'unknown');
        return {event, explicitUnknownPeriod};
      }).filter(({event, explicitUnknownPeriod}) => explicitUnknownPeriod
        || Object.keys(event).some((key) => key !== 'category'
          && key !== 'amount_basis' && !(key === 'period' && event[key] === 'unknown')))
        .map(({event}) => event);
    },

    _agriNutrientFromEvent(event = {}) {
      return {
        period: event.period || 'unknown', date: event.date || '', npk_ratio: event.npk_ratio || '',
        n: event.n, p2o5: event.p2o5, k2o: event.k2o,
        product_name: event.product_name || '',
        product_amount_raw: event.amount_raw || '',
        product_amount_basis: event.amount_basis || 'unknown',
        application_method: event.application_method || event.method || '',
      };
    },

    _agriCollectNutrients(root) {
      const cards = root && root.querySelectorAll ? root.querySelectorAll('[data-fertilizer-nutrient]') : [];
      return Array.from(cards).map((card) => {
        const item = {};
        card.querySelectorAll('[data-nutrient-field]').forEach((input) => {
          const raw = String(input.value || '').trim();
          if (!raw) return;
          const key = input.dataset.nutrientField;
          item[key] = input.type === 'number' && Number.isFinite(Number(raw)) ? Number(raw) : raw;
        });
        return item;
      }).filter((item) => ['date', 'npk_ratio', 'n', 'p2o5', 'k2o', 'product_name', 'product_amount_raw', 'application_method']
        .some((key) => Object.prototype.hasOwnProperty.call(item, key)))
        .map((item) => Object.fromEntries(Object.entries({
          category: 'fertilization', date: item.date, period: item.period,
          product_name: item.product_name, npk_ratio: item.npk_ratio,
          n: item.n, p2o5: item.p2o5, k2o: item.k2o,
          amount_raw: item.product_amount_raw, amount_basis: item.product_amount_basis,
          application_method: item.application_method,
        }).filter(([, value]) => value !== undefined && value !== '')));
    },

    _agriCollectScoutingRecords(root) {
      const cards = root && root.querySelectorAll ? root.querySelectorAll('[data-scouting-record]') : [];
      return Array.from(cards).map((card) => {
        const item = {};
        card.querySelectorAll('[data-scouting-field]').forEach((input) => {
          const value = String(input.value || '').trim();
          if (value) item[input.dataset.scoutingField] = value;
        });
        return item;
      }).filter((item) => Object.keys(item).length > 0);
    },

    _agriMergeNutrientsIntoEvents(events, nutrientEvents) {
      const result = (events || []).map((event) => Object.assign({}, event));
      const signature = (event) => [event.date || '', event.period || '',
        String(event.product_name || event.fertilizer_type || '').trim().toLowerCase()].join('|');
      (nutrientEvents || []).forEach((nutrient) => {
        const key = signature(nutrient);
        const existing = result.find((event) => event.category === 'fertilization'
          && key !== '||' && signature(event) === key);
        if (existing) Object.assign(existing, nutrient);
        else result.push(Object.assign({}, nutrient));
      });
      return result;
    },

    _agriCollectStructuredForm(root) {
      const record = {basic_info: {}};
      const context = {};
      const fieldMeta = this._agriCollectFieldMeta(root, {});
      const isUnknown = (path) => {
        const meta = fieldMeta[fieldMetaPath(path)];
        return meta && ['unknown', 'unrecorded', 'not_implemented'].includes(meta.state);
      };
      const fields = root && root.querySelectorAll ? root.querySelectorAll('[data-farm-field]') : [];
      fields.forEach((input) => {
        const key = input.dataset.farmField;
        const raw = String(input.value || '').trim();
        const recordKey = ({plot_name: 'management_zone', area_mu: 'area_mu', crop_type: 'crop_type',
          variety_name: 'variety_name', crop_year: 'crop_year'})[key];
        const statePath = key === 'plot_name' ? 'context.plot_name' : `basic_info.${recordKey}`;
        if (recordKey && isUnknown(statePath)) {
          if (key === 'area_mu') record.basic_info.area_mu = null;
          return;
        }
        if (key === 'season_label') {
          if (raw) context.season_label = raw;
        } else if (!raw) return;
        else if (key === 'plot_name') {
          context.plot_name = raw;
          record.basic_info.management_zone = raw;
        } else if (key === 'area_mu') {
          const value = Number(raw);
          if (Number.isFinite(value)) {
            record.basic_info.area_mu = value;
            context.area_mu = value;
          }
        } else if (key === 'crop_year') {
          const value = Number(raw);
          if (Number.isInteger(value)) record.basic_info.crop_year = value;
        } else if (key === 'crop_type' || key === 'variety_name') {
          record.basic_info[key] = raw;
          if (key === 'crop_type') context.crop_type = raw;
        }
      });
      const surveyFields = root && root.querySelectorAll ? root.querySelectorAll('[data-survey-field]') : [];
      surveyFields.forEach((input) => {
        const path = input.dataset.surveyField;
        if (isUnknown(path)) return;
        const raw = String(input.value || '').trim();
        if (!raw) return;
        let value = raw;
        if (input.type === 'number') {
          value = Number(raw);
          if (!Number.isFinite(value)) return;
          if (path.endsWith('.plants_per_hill') && !Number.isInteger(value)) return;
        } else if (path === 'sowing_technology') {
          value = raw.split(/[,，;；、\n]+/).map((item) => item.trim()).filter(Boolean);
          if (!value.length) return;
        }
        if (path === 'sowing_technology' || path === 'drip_tape') setPath(record, path, value);
        else setPath(record, path, value);
      });
      const events = this._agriMergeNutrientsIntoEvents(
        this._agriCollectEvents(root), this._agriCollectNutrients(root));
      const scoutingRecords = this._agriCollectScoutingRecords(root);
      if (scoutingRecords.length) {
        setPath(record, 'scouting_and_phenology.scouting_records', scoutingRecords);
      }
      const recordArrays = this._agriCollectRecordArrays(root);
      recordArrays.forEach(({path, values}) => {
        if (values.length) setPath(record, path, values);
      });
      const collectionErrors = this._agriRecordCollectionErrors(root, fieldMeta);
      const hasRecord = Object.keys(record).some((key) => key !== 'basic_info'
        || Object.keys(record.basic_info).length > 0);
      const hasFieldMeta = Object.keys(fieldMeta).length > 0;
      return {data: {record: hasRecord ? record : {}, events}, context, field_meta: fieldMeta,
        collection_errors: collectionErrors, hasData: hasRecord || events.length > 0 || hasFieldMeta};
    },

    async _agriApplyManualJSON(raw) {
      let data;
      try { data = JSON.parse(raw); }
      catch (_) { this._agriMessage('JSON 格式无效，请修正后重试。', 'error'); return; }
      if (!data || typeof data !== 'object' || Array.isArray(data)
          || !data.record || typeof data.record !== 'object' || Array.isArray(data.record)
          || !Array.isArray(data.events)
          || Object.keys(data).some((key) => !['record', 'events', 'field_meta'].includes(key))
          || (data.field_meta != null && (!data.field_meta || typeof data.field_meta !== 'object'
            || Array.isArray(data.field_meta)))) {
        this._agriMessage('请提供包含 record 对象和 events 数组的 JSON；field_meta 可选。', 'error');
        return;
      }
      const manualFieldMeta = data.field_meta || {};
      delete data.field_meta;
      const generation = this._agriSessionGeneration || 0;
      let initialFieldMeta = Object.assign({}, manualFieldMeta);
      try {
        const sessionId = await this._agriEnsureSession();
        if (generation !== (this._agriSessionGeneration || 0) || sessionId !== this.sessionId) return;
        let draft = this._agriDraft;
        if (!draft || draft.session_id !== sessionId || ['cancelled', 'confirmed'].includes(draft.status)) {
          const available = this._agriAvailableContext || {};
          const selectedSeasonId = document.getElementById('agri-season')?.value || this._agriSelectedContext?.season_id || '';
          const selectedPlotId = document.getElementById('agri-plot')?.value || this._agriSelectedContext?.plot_id || '';
          const selectedSeason = (available.seasons || []).find((item) => item.id === selectedSeasonId);
          const plotId = selectedPlotId || (selectedSeason && selectedSeason.plot_id) || null;
          const selectedPlot = (available.plots || []).find((item) => item.id === plotId);
          if (selectedPlotId && selectedSeason && selectedSeason.plot_id
              && selectedSeason.plot_id !== selectedPlotId) {
            this._agriMessage('所选作季不属于当前地块，请改选匹配的地块和作季。', 'error');
            return;
          }
          const basicInfo = data.record.basic_info && typeof data.record.basic_info === 'object'
            ? data.record.basic_info : {};
          const formContext = this._agriCollectStructuredForm(document.getElementById('agri-content'));
          const creationContext = Object.assign({}, this._agriSelectedContext?.context || {}, formContext.context || {});
          creationContext.plot_name = (selectedPlot && selectedPlot.name)
            || formContext.context.plot_name || basicInfo.management_zone || creationContext.plot_name;
          creationContext.season_label = (selectedSeason && (selectedSeason.label
            || selectedSeason.season_label || selectedSeason.name))
            || formContext.context.season_label || creationContext.season_label;
          creationContext.crop_type = (selectedSeason && selectedSeason.crop_type)
            || (selectedPlot && selectedPlot.crop_type) || formContext.context.crop_type
            || basicInfo.crop_type || creationContext.crop_type;
          initialFieldMeta = Object.assign({}, formContext.field_meta || {}, manualFieldMeta);
          const areaExplicitlyUnknown = initialFieldMeta['basic_info.area_mu']
            && ['unknown', 'unrecorded'].includes(initialFieldMeta['basic_info.area_mu'].state);
          if (!(plotId && selectedSeasonId)
              && (!creationContext.plot_name || !creationContext.season_label || !creationContext.crop_type
                || (creationContext.area_mu == null && basicInfo.area_mu == null && !areaExplicitlyUnknown))) {
            this._agriMessage('创建JSON草稿前请先在表单确认地块、作季和作物；面积须填写或显式标为未知/未记录。', 'error');
            return;
          }
          if (selectedPlot && selectedPlot.area_mu != null) {
            if (basicInfo.area_mu != null && Number(basicInfo.area_mu) !== Number(selectedPlot.area_mu)) {
              this._agriMessage('JSON 面积与所选地块登记面积不同，请先修正后再导入。', 'error');
              return;
            }
            creationContext.area_mu = Number(selectedPlot.area_mu);
          } else if (formContext.context.area_mu != null) {
            creationContext.area_mu = Number(formContext.context.area_mu);
          } else if (basicInfo.area_mu != null && Number.isFinite(Number(basicInfo.area_mu))) {
            creationContext.area_mu = Number(basicInfo.area_mu);
          }
          if (creationContext.area_mu != null) basicInfo.area_mu = Number(creationContext.area_mu);
          if (creationContext.plot_name && !basicInfo.management_zone) {
            basicInfo.management_zone = creationContext.plot_name;
          }
          if (creationContext.crop_type && !basicInfo.crop_type) {
            basicInfo.crop_type = creationContext.crop_type;
          }
          if (Object.keys(basicInfo).length) data.record.basic_info = basicInfo;
          const created = await this._agriRequest('/drafts', {
            method: 'POST', body: JSON.stringify({session_id: sessionId, text: '',
              attachment_ids: [], plot_id: plotId, season_id: selectedSeasonId || null,
              context: Object.keys(creationContext).length ? creationContext : null,
              mode: this._agriRecordMode || 'append'}),
          });
          if (generation !== (this._agriSessionGeneration || 0) || sessionId !== this.sessionId) return;
          draft = created;
        }
        const immutableContext = draft.context || {};
        const existingBasicInfo = data.record.basic_info && typeof data.record.basic_info === 'object'
          ? data.record.basic_info : {};
        const currentArea = getPath(draft.data || {}, 'record.basic_info.area_mu');
        if (immutableContext.area_mu != null) {
          if (existingBasicInfo.area_mu != null
              && Number(existingBasicInfo.area_mu) !== Number(immutableContext.area_mu)) {
            this._agriMessage('JSON 面积与草稿创建时绑定的地块面积不同；请取消草稿并重新创建。', 'error');
            return;
          }
          existingBasicInfo.area_mu = Number(immutableContext.area_mu);
        } else if (existingBasicInfo.area_mu != null
            && Number(existingBasicInfo.area_mu) !== Number(currentArea)) {
          this._agriMessage('草稿创建时未绑定面积；请取消草稿，并在新建表单填写面积后重新创建。', 'error');
          return;
        } else if (currentArea != null) {
          existingBasicInfo.area_mu = currentArea;
        }
        if (immutableContext.plot_name && existingBasicInfo.management_zone
            && existingBasicInfo.management_zone !== immutableContext.plot_name) {
          this._agriMessage('JSON 地块名称与草稿归属不同；请取消草稿并重新创建。', 'error');
          return;
        }
        if (immutableContext.plot_name && !existingBasicInfo.management_zone) {
          existingBasicInfo.management_zone = immutableContext.plot_name;
        }
        if (immutableContext.crop_type && existingBasicInfo.crop_type
            && existingBasicInfo.crop_type !== immutableContext.crop_type) {
          this._agriMessage('JSON 作物与草稿创建时绑定的上下文不同；请取消草稿并重新创建。', 'error');
          return;
        }
        if (immutableContext.crop_type && !existingBasicInfo.crop_type) {
          existingBasicInfo.crop_type = immutableContext.crop_type;
        }
        if (Object.keys(existingBasicInfo).length) data.record.basic_info = existingBasicInfo;
        const updated = await this._agriRequest(`/drafts/${encodeURIComponent(draft.id)}`, {
          method: 'PATCH', body: JSON.stringify({revision: draft.revision,
            patch: Object.assign({data}, Object.keys(initialFieldMeta).length
              ? {field_meta: initialFieldMeta} : {})}),
        });
        if (generation !== (this._agriSessionGeneration || 0) || sessionId !== this.sessionId) return;
        this._agriDraft = updated;
        await this.openAgriView('record');
        this._agriDraft = updated;
        this._agriRenderDraft(updated);
        this._agriMessage('手动 JSON 已写入草稿；可编辑字段并按校验提示补充。');
      } catch (error) {
        this._agriMessage(error.message || '手动 JSON 未能写入草稿。', 'error');
      }
    },

    async _agriParseDraft() {
      const draft = this._agriDraft;
      if (!draft || draft.session_id !== this.sessionId) return;
      if (this._agriParseController) this._agriParseController.abort();
      const sessionId = draft.session_id;
      const controller = new AbortController();
      this._agriParseController = controller;
      const generation = (this._agriParseGeneration || 0) + 1;
      this._agriParseGeneration = generation;
      this._agriMessage('正在整理草稿并校验字段…');
      try {
        const result = await this._agriRequest(`/drafts/${encodeURIComponent(draft.id)}/parse`, {
          method: 'POST', body: JSON.stringify({revision: draft.revision}), signal: controller.signal,
        });
        if (generation !== this._agriParseGeneration || sessionId !== this.sessionId
            || this._agriDraft?.id !== draft.id) return;
        this._agriDraft = result;
        this._agriRenderDraft(result);
      } catch (error) {
        if (error.name === 'AbortError') return;
        this._agriMessage(error.message || '草稿整理失败，可稍后重试。', 'error');
      }
    },

    _agriRenderDraft(draft) {
      const content = document.getElementById('agri-content');
      if (!content || !draft) return;
      const old = content.querySelector('[data-agri-draft]');
      if (old) old.remove();
      const section = node('section', undefined, 'agri-section');
      section.dataset.agriDraft = 'true';
      section.appendChild(node('h4', '待确认草稿'));
      section.appendChild(node('p', `状态：${draft.status || '待整理'} · 版本 ${draft.revision}`, 'agri-muted'));
      if (draft.status === 'confirmed' || draft.record_id) {
        const recordId = draft.record_id || draft.id;
        const receipt = node('div', undefined, 'agri-card');
        receipt.appendChild(node('strong', '农事记录已正式保存'));
        receipt.appendChild(node('p', `记录编号：${recordId}`, 'agri-muted'));
        const detail = node('button', '查看正式记录');
        detail.type = 'button';
        detail.addEventListener('click', () => this._agriShowRecord(recordId));
        receipt.appendChild(detail);
        section.appendChild(receipt);
        content.appendChild(section);
        return;
      }
      if (Array.isArray(draft.sources) && draft.sources.length) {
        const sources = node('div', undefined, 'agri-card');
        sources.appendChild(node('strong', '来源'));
        draft.sources.forEach((source) => sources.appendChild(node('div',
          typeof source === 'string' ? source : (source.filename || source.text || source.id || '已附加来源'))));
        section.appendChild(sources);
      }
      (draft.questions || []).forEach((question) => {
        section.appendChild(node('div', `${question.field ? `${question.field}：` : ''}${question.message || '请补充必要信息。'}`, 'agri-card warning'));
      });
      (draft.errors || []).forEach((error) => section.appendChild(node('div',
        `${error.field ? `${error.field}：` : ''}${error.message || '需要修正'}`, 'agri-card error')));
      (draft.warnings || []).forEach((warning) => section.appendChild(node('div',
        `${warning.field ? `${warning.field}：` : ''}${warning.message || '请核对'}`, 'agri-card warning')));

      const data = draft.data && typeof draft.data === 'object' ? draft.data : {};
      const record = data.record && typeof data.record === 'object' ? data.record : {};
      const labels = (this._agriSchema && this._agriSchema.labels) || labelsFallback;
      const flattened = this._agriFlatten(data);
      delete flattened.events;
      delete flattened['record.fertilizer_nutrients'];
      delete flattened['record.scouting_and_phenology.scouting_records'];
      const arrayPaths = [
        ['fertilization_records', '底肥与追肥记录'],
        ['irrigation_records', '灌溉记录'],
        ['plant_protection_records', '植保记录'],
      ];
      arrayPaths.forEach(([path]) => { delete flattened[`record.${path}`]; });
      const paths = Object.keys(labels).map((path) => path.startsWith('record.')
        ? path : `record.${path}`);
      const specializedPaths = new Set(['record.fertilizer_nutrients', 'fertilizer_nutrients',
        'record.scouting_and_phenology.scouting_records', ...arrayPaths.map(([path]) => `record.${path}`)]);
      surveyFieldGroups.forEach((group) => group.fields.forEach(([path]) => specializedPaths.add(path)));
      ['sowing_technology', 'drip_tape'].forEach((path) => specializedPaths.add(path));
      const specializedCanonicalPaths = new Set([...specializedPaths].map(fieldMetaPath));
      const allPaths = [...new Set([...paths, ...Object.keys(flattened)])]
        .filter((path) => !specializedCanonicalPaths.has(fieldMetaPath(path)));
      const fields = node('div');
      fields.appendChild(node('strong', '核对并编辑'));
      allPaths.forEach((path) => {
        const labelPath = path.startsWith('record.') ? path.slice('record.'.length) : path;
        const label = node('label', `${labels[path] || labels[labelPath] || labelPath}${(this._agriSchema?.units || {})[path] || (this._agriSchema?.units || {})[labelPath] ? `（${(this._agriSchema?.units || {})[path] || (this._agriSchema?.units || {})[labelPath]}）` : ''}`, 'agri-field');
        const input = node('textarea');
        input.dataset.fieldPath = path;
        input.rows = 1;
        const value = Object.prototype.hasOwnProperty.call(flattened, path) ? flattened[path] : getPath(data, path);
        input.value = value === undefined || value === null ? ''
          : (typeof value === 'object' ? JSON.stringify(value) : String(value));
        if (path === 'record.basic_info.area_mu') {
          input.readOnly = true;
          input.title = '面积在创建草稿时与地块上下文绑定；如需更改，请取消并重新创建草稿。';
        }
        label.appendChild(input);
        label.appendChild(this._agriFieldStateControl(path,
          this._agriFieldMetaAt(draft.field_meta, path), input));
        fields.appendChild(label);
      });
      if (!allPaths.length) fields.appendChild(node('p', '服务返回后可在此核对结构化字段。', 'agri-muted'));
      section.appendChild(fields);
      const nutrientEvents = (Array.isArray(data.events) ? data.events : []).filter((event) =>
        event.category === 'fertilization' && (event.n != null || event.p2o5 != null
          || event.k2o != null || event.npk_ratio));
      const nutrientsFromRecord = getPath(data, 'record.fertilizer_nutrients');
      const surveyRecord = Object.assign({}, record, {fertilizer_nutrients: nutrientEvents.length
        ? nutrientEvents.map((event) => this._agriNutrientFromEvent(event))
        : (Array.isArray(nutrientsFromRecord) ? nutrientsFromRecord : [])});
      const regularEvents = (Array.isArray(data.events) ? data.events : []).filter((event) =>
        !nutrientEvents.includes(event));
      const surveyDetails = node('details');
      surveyDetails.open = false;
      surveyDetails.appendChild(node('summary', '补充/修改完整调查字段（可选）'));
      this._agriRenderSurveyEditor(surveyDetails, surveyRecord, draft.field_meta || {}, draft.questions || []);
      this._agriRenderEventEditor(section, regularEvents, 'draft', draft.field_meta || {});
      section.appendChild(surveyDetails);

      const contextFields = node('div');
      contextFields.appendChild(node('strong', '创建时绑定的地块与作季信息'));
      const contextLabels = {plot_name: '地块名称', season_label: '作季', crop_type: '作物', area_mu: '面积（亩）'};
      Object.entries(contextLabels).forEach(([key, labelText]) => {
        const value = (draft.context || {})[key];
        const row = node('div', undefined, 'agri-field');
        row.appendChild(node('span', `${labelText}：`));
        row.appendChild(node('span', value === undefined || value === null || value === ''
          ? '未指定' : String(value)));
        contextFields.appendChild(row);
      });
      contextFields.appendChild(node('p', '归属信息创建后不可编辑；需要更换地块或作季时，请取消此草稿并重新创建。', 'agri-muted'));
      section.appendChild(contextFields);

      const questionInput = node('textarea');
      questionInput.id = 'agri-reply-text';
      questionInput.placeholder = '如有追问，请补充本次必要信息';
      section.appendChild(node('label', '补充回答', 'agri-field')).appendChild(questionInput);
      const ackWarnings = this._agriCheckbox('agri-ack-warnings', '我已核对并接受以上提示');
      const ackUnknown = this._agriCheckbox('agri-ack-unknown', '我确认未知或未记录的项目保持未知');
      const allowDuplicate = this._agriCheckbox('agri-allow-duplicate', '我已核对疑似重复提示，确认这是另一笔真实操作');
      section.append(ackWarnings.label, ackUnknown.label, allowDuplicate.label);
      const actions = node('div', undefined, 'agri-actions');
      const parse = node('button', '重新整理并校验');
      parse.type = 'button';
      parse.addEventListener('click', () => this._agriParseDraft());
      const reply = node('button', '提交补充回答');
      reply.type = 'button';
      reply.addEventListener('click', () => this._agriReplyDraft(questionInput.value));
      const save = node('button', '保存修改');
      save.type = 'button';
      save.addEventListener('click', () => this._agriSaveDraftFields());
      const confirm = node('button', '确认并正式保存', 'primary');
      confirm.type = 'button';
      confirm.disabled = (draft.errors || []).length > 0;
      confirm.addEventListener('click', () => this._agriConfirmDraft(
        ackWarnings.input.checked, ackUnknown.input.checked, allowDuplicate.input.checked));
      const cancel = node('button', '取消草稿');
      cancel.type = 'button';
      cancel.addEventListener('click', () => this._agriCancelDraft());
      actions.append(parse, reply, save, confirm, cancel);
      section.appendChild(actions);
      content.appendChild(section);
    },

    _agriFlatten(value, prefix = '', result = {}) {
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        Object.entries(value).forEach(([key, child]) => this._agriFlatten(child, prefix ? `${prefix}.${key}` : key, result));
      } else if (prefix) result[prefix] = value;
      return result;
    },

    _agriCheckbox(id, labelText) {
      const label = node('label', undefined, 'agri-check');
      const input = node('input');
      input.type = 'checkbox';
      input.id = id;
      label.append(input, node('span', labelText));
      return {label, input};
    },

    async _agriSaveDraftFields() {
      const draft = this._agriDraft;
      if (!draft) return draft;
      const data = {};
      const content = document.getElementById('agri-content');
      const fieldMeta = this._agriCollectFieldMeta(content, draft.field_meta || {});
      document.querySelectorAll('#agri-content [data-field-path]').forEach((input) => {
        const path = input.dataset.fieldPath;
        const current = getPath(draft.data || {}, path);
        let value = input.value;
        const state = fieldMeta[fieldMetaPath(path)] && fieldMeta[fieldMetaPath(path)].state;
        if (state && ['unknown', 'unrecorded', 'not_implemented'].includes(state)) {
          value = null;
        }
        if (typeof current === 'number' && value != null && String(value).trim() !== ''
            && Number.isFinite(Number(value))) value = Number(value);
        if (current && typeof current === 'object' && value != null && String(value).trim() !== '') {
          try { value = JSON.parse(value); }
          catch (_) { this._agriMessage(`字段“${path}”需要有效的 JSON。`, 'error'); return null; }
        }
        if (value === '') value = null;
        const same = typeof current === 'object' && current !== null
          ? JSON.stringify(current) === JSON.stringify(value)
          : String(current ?? '') === String(value ?? '');
        if (!same) setPath(data, path, value);
      });
      content.querySelectorAll('[data-survey-field]').forEach((input) => {
        const path = `record.${input.dataset.surveyField}`;
        const current = getPath(draft.data || {}, path);
        const state = fieldMeta[fieldMetaPath(path)] && fieldMeta[fieldMetaPath(path)].state;
        const raw = String(input.value || '').trim();
        let value = raw || null;
        if (['unknown', 'unrecorded', 'not_implemented'].includes(state)) value = null;
        else if (input.type === 'number' && raw && Number.isFinite(Number(raw))) value = Number(raw);
        else if (input.dataset.surveyField === 'sowing_technology' && raw) {
          value = raw.split(/[,，;；、\n]+/).map((item) => item.trim()).filter(Boolean);
        }
        if (JSON.stringify(current ?? null) !== JSON.stringify(value)) setPath(data, path, value);
      });
      const events = this._agriMergeNutrientsIntoEvents(
        this._agriCollectEvents(document.getElementById('agri-content'), 'draft'),
        this._agriCollectNutrients(document.getElementById('agri-content')));
      const currentEvents = Array.isArray(draft.data && draft.data.events) ? draft.data.events : [];
      if (JSON.stringify(events) !== JSON.stringify(currentEvents)) data.events = events;
      const scoutingRecords = this._agriCollectScoutingRecords(document.getElementById('agri-content'));
      const currentScoutingRecords = getPath(draft.data || {}, 'record.scouting_and_phenology.scouting_records') || [];
      if (JSON.stringify(scoutingRecords) !== JSON.stringify(currentScoutingRecords)) {
        setPath(data, 'record.scouting_and_phenology.scouting_records', scoutingRecords);
      }
      this._agriCollectRecordArrays(document.getElementById('agri-content')).forEach(({path, values}) => {
        const currentValues = getPath(draft.data || {}, `record.${path}`) || [];
        if (JSON.stringify(values) !== JSON.stringify(currentValues)) setPath(data, `record.${path}`, values);
      });
      const draftRoot = content.querySelector('[data-agri-draft]') || content;
      const collectionErrors = this._agriRecordCollectionErrors(draftRoot, fieldMeta);
      if (collectionErrors.length) {
        this._agriMessage(collectionErrors[0], 'error');
        return null;
      }
      const patch = {};
      if (Object.keys(data).length) patch.data = mergeObjects(
        JSON.parse(JSON.stringify(draft.data || {})), data);
      if (JSON.stringify(fieldMeta) !== JSON.stringify(draft.field_meta || {})) patch.field_meta = fieldMeta;
      if (!Object.keys(patch).length) return draft;
      try {
        const result = await this._agriRequest(`/drafts/${encodeURIComponent(draft.id)}`, {
          method: 'PATCH', body: JSON.stringify({revision: draft.revision, patch}),
        });
        this._agriDraft = result;
        this._agriRenderDraft(result);
        this._agriMessage('修改已保存到草稿，请继续核对。');
        return result;
      } catch (error) { this._agriMessage(error.message || '草稿修改未保存。', 'error'); return null; }
    },

    async _agriReplyDraft(text) {
      const draft = this._agriDraft;
      if (!draft || !text.trim()) return;
      try {
        const result = await this._agriRequest(`/drafts/${encodeURIComponent(draft.id)}/replies`, {
          method: 'POST', body: JSON.stringify({revision: draft.revision, text: text.trim()}),
        });
        this._agriDraft = result;
        this._agriRenderDraft(result);
        await this._agriParseDraft();
      } catch (error) { this._agriMessage(error.message || '补充信息未提交。', 'error'); }
    },

    async _agriConfirmDraft(acknowledgeWarnings, acknowledgeUnknown, allowDuplicate) {
      const draft = this._agriDraft;
      if (!draft || (draft.errors || []).length) return;
      if ((draft.warnings || []).length && !acknowledgeWarnings) {
        this._agriMessage('请先核对并确认以上提示。', 'error');
        return;
      }
      const hasUnknown = Object.values(draft.field_meta || {}).some((meta) =>
        meta && ['unknown', 'unrecorded', 'not_implemented', 'not_recorded'].includes(meta.status || meta.state));
      if (hasUnknown && !acknowledgeUnknown) {
        this._agriMessage('请确认未知或未记录项目仍按未知保留。', 'error');
        return;
      }
      try {
        const savedDraft = await this._agriSaveDraftFields();
        if (!savedDraft) return;
        const current = savedDraft;
        if (current.id !== draft.id) return;
        const result = await this._agriRequest(`/drafts/${encodeURIComponent(current.id)}/confirm`, {
          method: 'POST', body: JSON.stringify({
            revision: current.revision, acknowledge_warnings: acknowledgeWarnings,
            acknowledge_unknown: acknowledgeUnknown, allow_duplicate: !!allowDuplicate,
          }),
        });
        const recordId = result.record_id || result.id;
        const confirmed = Object.assign({}, current, {
          status: 'confirmed', record_id: recordId,
          record: result.record || (result.data && result.data.record) || null,
          data: result.data && result.data.record ? result.data : current.data,
        });
        this._agriDraft = confirmed;
        this._agriRenderDraft(confirmed);
        this._agriMessage(`已正式保存农事记录${recordId ? `（${recordId}）` : ''}。`);
      } catch (error) { this._agriMessage(error.message || '确认失败，请核对草稿后重试。', 'error'); }
    },

    async _agriCancelDraft() {
      const draft = this._agriDraft;
      if (!draft) return;
      this._agriParseGeneration = (this._agriParseGeneration || 0) + 1;
      if (this._agriParseController) this._agriParseController.abort();
      try {
        const result = await this._agriRequest(`/drafts/${encodeURIComponent(draft.id)}/cancel`, {
          method: 'POST', body: JSON.stringify({}),
        });
        this._agriDraft = result;
        this._agriMessage('草稿已取消，没有写入正式记录。');
        this._agriRenderDraft(result);
      } catch (error) { this._agriMessage(error.message || '取消请求未确认，请检查草稿状态。', 'error'); }
    },

    _agriSwitchSession(sessionId) {
      if (this._agriCurrentSession === sessionId) return;
      this._agriCurrentSession = sessionId;
      this._agriSessionGeneration = (this._agriSessionGeneration || 0) + 1;
      this._agriParseGeneration = (this._agriParseGeneration || 0) + 1;
      if (this._agriParseController) this._agriParseController.abort();
      this._agriDraft = null;
      this._agriSourceBuffer = '';
      this._agriSelectedContext = {};
      if (this._mediaSwitchSession) this._mediaSwitchSession(sessionId);
    },

    async restoreAgriDraft(sessionId) {
      if (!sessionId) return;
      this._agriSwitchSession(sessionId);
      try {
        const result = await this._agriRequest(`/drafts?session_id=${encodeURIComponent(sessionId)}`);
        if (this.sessionId !== sessionId) return;
        const drafts = Array.isArray(result.drafts) ? result.drafts : [];
        this._agriDraft = (this._agriDraftBySession && this._agriDraftBySession.get(sessionId))
          || drafts.find((item) => !['cancelled', 'confirmed'].includes(item.status)) || null;
        if (this._agriDraft && document.getElementById('agri-workspace')?.classList.contains('open')) {
          await this.openAgriView('record');
          this._agriRenderDraft(this._agriDraft);
        }
      } catch (_) { /* session history remains usable when agri is unavailable */ }
    },

    _agriBindWorkspace() {
      document.querySelectorAll('[data-agri-open]').forEach((button) => {
        button.addEventListener('click', () => this.openAgriView(button.dataset.agriOpen));
      });
      document.getElementById('agri-close')?.addEventListener('click', () => this._agriCloseWorkspace());
      document.getElementById('mode-record')?.addEventListener('click', () => this._setAgriComposerMode('record'));
      document.getElementById('mode-consult')?.addEventListener('click', () => this._setAgriComposerMode('consult'));
    },

    _setAgriComposerMode(mode) {
      const wasRecordingMode = this._agriComposerMode !== 'consult';
      this._agriComposerMode = mode;
      const record = mode === 'record';
      if (wasRecordingMode && !record && this._mediaCancelPending) this._mediaCancelPending();
      document.getElementById('mode-record')?.setAttribute('aria-pressed', String(record));
      document.getElementById('mode-consult')?.setAttribute('aria-pressed', String(!record));
      document.getElementById('send-btn').textContent = record ? '生成草稿' : '发送咨询';
      document.getElementById('prompt-input').placeholder = record
        ? '描述今天做了什么，例如：今早给东田追肥两斤'
        : '输入你想咨询的农事问题';
      document.getElementById('media-actions').hidden = !record;
    },
  });

  const chatSend = ChatApp.prototype.send;
  ChatApp.prototype.send = function() {
    if (this._agriComposerMode !== 'consult') return this.createAgriDraft();
    return chatSend.call(this);
  };

  document.addEventListener('DOMContentLoaded', () => {
    if (window.app) {
      app._setAgriComposerMode('record');
      app._agriBindWorkspace();
    }
  });
})();
