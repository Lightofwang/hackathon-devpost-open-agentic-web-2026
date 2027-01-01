/**
 * AgentBazaar — Browser Agent Runtime & Interactive UI
 * Conforms to Open Agentic Web specification (Zero-CDN, Zero-Emoji inline SVG icons)
 */

const ICON_SVG = (name, cls = 'icon-svg') =>
  `<svg class="${cls}" aria-hidden="true"><use href="#icon-${name}"/></svg>`;

const VERIFY_REASON_LABELS = {
  verified_local_manifest: '本地清单已验真',
  verified_same_origin: '同源端点已验真',
  verified_external_manifest: '外部 Manifest 签名已验真',
  external_signature_unverified: '外部签名校验不匹配',
  domain_manifest_mismatch: '域名 Manifest 未包含该端点',
  unverified_external_domain: '外部域名无法验真',
  missing_endpoint: '缺少调用端点',
  invalid_endpoint_url: '端点 URL 非法',
  legacy_unknown: '历史记录（建议重新验真）',
};

const app = {
  // Application State
  state: {
    agents: [],
    trustHistories: {},
    selectedAgent: null,
    activeTab: 'market',
    activeCapability: '',
    searchQuery: '',
    sortBy: 'trust_score',
    activeScenario: 'compare-price',

    // In-Browser Runtime execution state
    runSteps: [],
    currentRunResult: null,
    isRunning: false,
    isPaused: false,
    isTakeover: false,
    stepModeRequested: false,
    gateResolver: null,
    runtimeOverrideParams: null,
    runtimeAllowedAgentIds: null,
    runtimeHumanNote: '',

    // Risk warning modal resolver
    riskWarningResolver: null,

    // External site state
    externalSiteData: null,
    demoPartnerData: null,
    latestBestQuote: null,
  },

  escapeHtml(val) {
    if (val === null || val === undefined) return '';
    return String(val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  },

  verifyReasonLabel(reason) {
    return VERIFY_REASON_LABELS[reason] || reason || '未记录';
  },

  circuitBadgeHtml(agent) {
    const state = agent.circuit_state || (agent.circuit_open || agent.verification?.circuit_open ? 'open' : 'closed');
    if (state === 'open') {
      const pf = Number(agent.probe_failures || agent.verification?.probe_failures || 0);
      const mult = pf > 0 ? ` 退避×${Math.pow(2, Math.min(4, pf))}` : '';
      return `<span class="badge badge-danger" title="连续失败触发指数退避熔断隔离">${ICON_SVG('shield-alert')}熔断隔离${mult}</span>`;
    }
    if (state === 'half_open') {
      return `<span class="badge badge-warning" title="冷却结束，等待半开试探探测">${ICON_SVG('refresh')}半开探测</span>`;
    }
    const verifiable = agent.trust_breakdown?.verifiable ?? agent.verification?.verifiable_score ?? 30;
    if (verifiable < 15) {
      return `<span class="badge badge-warning" title="来源尚未通过 Manifest 验真">${ICON_SVG('alert-triangle')}未验真</span>`;
    }
    return '';
  },

  showToast(message, type = 'ok') {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const el = document.createElement('div');
    el.className = `toast-item ${type === 'warn' ? 'toast-warn' : (type === 'error' ? 'toast-error' : '')}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 4500);
  },

  // Initialize (hydrate immediately from SSR JSON if available)
  async init() {
    this.bindEvents();
    this.loadLLMSettings();
    this.renderMerchantEmbedSnippet();

    const crossUrl = document.getElementById('cross-site-url');
    if (crossUrl && (!crossUrl.value || crossUrl.value === 'http://localhost:8000') && window.location.origin.startsWith('http')) {
      crossUrl.value = window.location.origin;
    }

    const ssrEl = document.getElementById('initial-agents-data');
    if (ssrEl && ssrEl.textContent) {
      try {
        const parsed = JSON.parse(ssrEl.textContent);
        if (Array.isArray(parsed) && parsed.length > 0) {
          this.state.agents = parsed;
          this.renderMarketplace();
          this.updateStats();
          this.renderScenarioForm();
          this._syncInitialTabFromHash();
          return;
        }
      } catch (err) {
        console.warn('SSR hydration parse failed, falling back to fetch:', err);
      }
    }

    await this.fetchAgents();
    this.renderScenarioForm();
    this._syncInitialTabFromHash();
  },

  _syncInitialTabFromHash() {
    const validTabs = ['market', 'playground', 'trust', 'cross-site', 'settings'];
    const raw = (window.location.hash || '').replace(/^#/, '').trim();
    if (validTabs.includes(raw) && raw !== 'market') {
      this.switchTab(raw);
    }
  },

  bindEvents() {
    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        this.closeRegisterModal();
        this.closeAgentDetailModal();
        this.resolveRiskWarning(false);
      }
    });
  },

  // Tab Navigation
  switchTab(tabId) {
    this.state.activeTab = tabId;
    document.querySelectorAll('.nav-item').forEach(el => {
      el.classList.toggle('active', el.dataset.tab === tabId);
    });
    document.querySelectorAll('.view-section').forEach(el => {
      el.classList.toggle('active', el.id === `view-${tabId}`);
    });

    if (tabId === 'trust') {
      this.renderTrustBoard();
    } else if (tabId === 'playground') {
      this.loadRecentRuns();
    } else if (tabId === 'settings') {
      this.renderMerchantEmbedSnippet();
    }
    if (window.location.hash !== `#${tabId}`) {
      history.replaceState(null, '', tabId === 'market' ? window.location.pathname : `#${tabId}`);
    }
    window.scrollTo({ top: 0, behavior: 'smooth' });
  },

  // API Client
  async api(endpoint, options = {}) {
    try {
      const res = await fetch(endpoint, {
        headers: {
          'Content-Type': 'application/json',
          ...(options.headers || {})
        },
        ...options
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(errData.detail || `Request failed with status ${res.status}`);
      }
      return await res.json();
    } catch (err) {
      console.error('API Error:', err);
      throw err;
    }
  },

  // Marketplace & Agents
  async fetchAgents() {
    try {
      const sort = encodeURIComponent(this.state.sortBy || 'trust_score');
      const data = await this.api(`/api/agents?sort=${sort}`);
      this.state.agents = data.agents || [];
      this.renderMarketplace();
      this.updateStats();
    } catch (err) {
      const cont = document.getElementById('agents-container');
      if (cont) {
        cont.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">${ICON_SVG('x-circle', 'empty-svg')}<p>获取智能体列表失败: ${this.escapeHtml(err.message)}</p></div>`;
      }
    }
  },

  onSortChange(val) {
    this.state.sortBy = val || 'trust_score';
    this.fetchAgents();
  },

  updateStats() {
    const countEl = document.getElementById('stat-agent-count');
    const avgTrustEl = document.getElementById('stat-avg-trust');
    const verifiedEl = document.getElementById('stat-verified-count');
    const openCircuitsEl = document.getElementById('stat-open-circuits');
    const total = this.state.agents.length;
    if (!total) return;

    if (countEl) countEl.innerText = total;
    const avg = Math.round(
      this.state.agents.reduce((acc, a) => acc + (a.trust_score || 0), 0) / total
    );
    if (avgTrustEl) avgTrustEl.innerText = avg;
    const verifiedCount = this.state.agents.filter(a => (a.trust_breakdown?.verifiable ?? 0) >= 15).length;
    if (verifiedEl) verifiedEl.innerText = `${verifiedCount}/${total}`;
    const openCount = this.state.agents.filter(a => a.circuit_state === 'open' || a.circuit_open).length;
    if (openCircuitsEl) openCircuitsEl.innerText = openCount;
  },

  filterByCapability(cap) {
    this.state.activeCapability = cap;
    document.querySelectorAll('#capability-pills .filter-pill').forEach(btn => {
      if (!cap) {
        btn.classList.toggle('active', btn.innerText.includes('全部'));
      } else {
        btn.classList.toggle('active', btn.innerText.includes(cap));
      }
    });
    this.renderMarketplace();
  },

  onSearchInput(val) {
    this.state.searchQuery = val.trim().toLowerCase();
    this.renderMarketplace();
  },

  getAgentIconName(agent) {
    const id = agent.id || '';
    if (id.includes('tea')) return 'leaf';
    if (id.includes('flower')) return 'flower';
    if (id.includes('book')) return 'book';
    if (id.includes('repair')) return 'wrench';
    if (id.includes('cafe')) return 'coffee';
    if (id.includes('stationery')) return 'pen-tool';
    return 'store';
  },

  getTrustBadgeClass(score) {
    if (score >= 80) return 'trust-high';
    if (score >= 50) return 'trust-mid';
    return 'trust-low';
  },

  renderMarketplace() {
    const container = document.getElementById('agents-container');
    if (!container) return;

    let filtered = [...this.state.agents];

    if (this.state.activeCapability) {
      const targetCap = this.state.activeCapability.toLowerCase();
      filtered = filtered.filter(a =>
        a.capabilities.some(c => c.toLowerCase() === targetCap)
      );
    }

    if (this.state.searchQuery) {
      const q = this.state.searchQuery;
      filtered = filtered.filter(a =>
        a.name.toLowerCase().includes(q) ||
        a.description.toLowerCase().includes(q) ||
        a.id.toLowerCase().includes(q) ||
        a.capabilities.some(c => c.toLowerCase().includes(q))
      );
    }

    if (filtered.length === 0) {
      container.innerHTML = `
        <div class="empty-state" style="grid-column: 1 / -1;">
          ${ICON_SVG('search', 'empty-svg')}
          <p>未找到匹配的商家智能体</p>
          <small>请尝试调整搜索词或能力筛选标签</small>
        </div>
      `;
      return;
    }

    container.innerHTML = filtered.map(agent => {
      const iconName = this.getAgentIconName(agent);
      const trustClass = this.getTrustBadgeClass(agent.trust_score);
      const successRate = agent.calls_total > 0
        ? Math.round((agent.calls_ok / agent.calls_total) * 100)
        : 100;

      const capsHtml = agent.capabilities.map(c => `
        <span class="cap-badge">${this.escapeHtml(c)}</span>
      `).join('');
      const statusBadge = this.circuitBadgeHtml(agent);

      return `
        <div class="agent-card" role="button" tabindex="0"
             onclick="app.openAgentDetail('${this.escapeHtml(agent.id)}')"
             onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();app.openAgentDetail('${this.escapeHtml(agent.id)}');}">
          <div>
            <div class="agent-card-top">
              <div class="agent-card-title">
                <span class="agent-avatar-box">${ICON_SVG(iconName)}</span>
                <div>
                  <h3>${this.escapeHtml(agent.name)}</h3>
                  <span class="mono-id">${this.escapeHtml(agent.id)}</span>
                </div>
              </div>
              <div style="display:flex; flex-direction:column; align-items:flex-end; gap:0.25rem;">
                <span class="trust-badge tabular ${trustClass}">
                  ${ICON_SVG('shield')} ${agent.trust_score} 分
                </span>
                ${statusBadge}
              </div>
            </div>
            <p class="agent-desc">${this.escapeHtml(agent.description)}</p>
            <div class="caps-row">${capsHtml}</div>
          </div>

          <div class="agent-card-bottom tabular">
            <span>成功率: <strong>${successRate}%</strong> (${agent.calls_ok}/${agent.calls_total})</span>
            <span>p50: <strong>${agent.p50_latency_ms}ms</strong></span>
            <span>${this.escapeHtml(agent.price_range)}</span>
          </div>
        </div>
      `;
    }).join('');
  },

  // Low-Trust Risk Warning Gate
  isLowTrustAgent(agent) {
    const score = typeof agent.trust_score === 'number' ? agent.trust_score : 80;
    const verifiable = agent.trust_breakdown?.verifiable ?? agent.verification?.verifiable_score ?? 30;
    const circuitOpen = Boolean(
      agent.circuit_state === 'open' ||
      agent.circuit_open ||
      agent.verification?.circuit_open
    );
    return score < 50 || verifiable < 15 || circuitOpen;
  },

  confirmRiskyAgentInvoke(agent) {
    if (!this.isLowTrustAgent(agent)) {
      return Promise.resolve(true);
    }
    const modal = document.getElementById('modal-risk-warning');
    const detail = document.getElementById('risk-warning-detail');
    const verifiable = agent.trust_breakdown?.verifiable ?? agent.verification?.verifiable_score ?? '未知';
    const circuitMsg = (agent.circuit_state === 'open' || agent.circuit_open || agent.verification?.circuit_open)
      ? '，且当前处于<strong>连续失败熔断隔离状态</strong>'
      : '';
    if (detail) {
      detail.innerHTML = `
        <strong>风险警告：</strong>智能体 <strong>${this.escapeHtml(agent.name || agent.id)}</strong> (<code>${this.escapeHtml(agent.id)}</code>)
        当前综合信任分为 <strong>${this.escapeHtml(agent.trust_score)} 分</strong>（来源验真得分：${this.escapeHtml(verifiable)}/30${circuitMsg}），
        低于安全推荐阈值（50 分或未通过域名 Manifest 验真）。继续调用存在响应失败或返回不可信数据风险。
      `;
    }
    if (modal) modal.classList.add('active');
    return new Promise((resolve) => {
      this.state.riskWarningResolver = resolve;
    });
  },

  resolveRiskWarning(allowed) {
    const modal = document.getElementById('modal-risk-warning');
    if (modal) modal.classList.remove('active');
    if (this.state.riskWarningResolver) {
      const fn = this.state.riskWarningResolver;
      this.state.riskWarningResolver = null;
      fn(Boolean(allowed));
    }
  },

  _syncDetailTrustUI(agent) {
    const badge = document.getElementById('modal-trust-badge');
    badge.innerText = agent.trust_score;
    badge.className = `trust-badge-large tabular ${this.getTrustBadgeClass(agent.trust_score)}`;

    const bk = agent.trust_breakdown || { verifiable: 30, success_rate: 38, latency: 28 };
    document.getElementById('bar-val-verifiable').innerText = `${bk.verifiable} / 30`;
    document.getElementById('bar-fill-verifiable').style.width = `${(bk.verifiable / 30) * 100}%`;

    document.getElementById('bar-val-success').innerText = `${bk.success_rate} / 40`;
    document.getElementById('bar-fill-success').style.width = `${(bk.success_rate / 40) * 100}%`;

    document.getElementById('bar-val-latency').innerText = `${bk.latency} / 30`;
    document.getElementById('bar-fill-latency').style.width = `${(bk.latency / 30) * 100}%`;

    document.getElementById('modal-stat-total').innerText = agent.calls_total;
    document.getElementById('modal-stat-ok').innerText = agent.calls_ok;
    document.getElementById('modal-stat-p50').innerText = `${agent.p50_latency_ms}ms`;
    document.getElementById('modal-stat-price').innerText = agent.price_range;
    const hoursEl = document.getElementById('modal-stat-hours');
    if (hoursEl) hoursEl.innerText = agent.hours || '09:00–21:00';
    const digestEl = document.getElementById('modal-stat-digest');
    if (digestEl) {
      const dg = agent.catalog_digest || '';
      digestEl.innerText = dg ? `${dg.slice(0, 17)}…` : '—';
      digestEl.title = dg;
    }

    const verifySummary = document.getElementById('modal-verify-summary');
    if (verifySummary) {
      const reasonTxt = this.verifyReasonLabel(agent.verify_reason);
      const ts = agent.verified_at ? new Date(agent.verified_at).toLocaleString('zh-CN', { hour12: false }) : '未记录';
      const cdRem = Number(agent.cooldown_remaining_sec || 0);
      const cdEff = Number(agent.effective_cooldown_sec || 60);
      const backoffTxt = (agent.circuit_state === 'open' && cdRem > 0)
        ? ` · 下次探测 ${Math.ceil(cdRem)}s / 冷却 ${Math.round(cdEff)}s`
        : '';
      verifySummary.innerText = `${reasonTxt} · 上次验真: ${ts}${backoffTxt}`;
    }

    const circuitBadge = document.getElementById('modal-circuit-badge');
    if (circuitBadge) {
      const cs = agent.circuit_state || (agent.circuit_open ? 'open' : 'closed');
      if (cs === 'open') {
        const pf = Number(agent.probe_failures || 0);
        const mult = pf > 0 ? ` · 退避×${Math.pow(2, Math.min(4, pf))}` : '';
        circuitBadge.className = 'badge badge-danger';
        circuitBadge.innerHTML = `${ICON_SVG('shield-alert')}熔断隔离 (连败 ${agent.recent_fail_streak || 0}${mult})`;
      } else if (cs === 'half_open') {
        circuitBadge.className = 'badge badge-warning';
        circuitBadge.innerHTML = `${ICON_SVG('refresh')}半开探测 (待恢复)`;
      } else {
        circuitBadge.className = 'badge badge-success';
        circuitBadge.innerHTML = `${ICON_SVG('check-circle')}正常运行`;
      }
    }
  },

  // Agent Detail & Interactive Test Invoke
  async openAgentDetail(agentId) {
    try {
      const agent = await this.api(`/api/agents/${agentId}`);
      this.state.selectedAgent = agent;

      const avatarEl = document.getElementById('modal-agent-avatar');
      if (avatarEl) avatarEl.innerHTML = ICON_SVG(this.getAgentIconName(agent));
      document.getElementById('modal-agent-name').innerText = agent.name;
      document.getElementById('modal-agent-id').innerText = agent.id;
      document.getElementById('modal-agent-desc').innerText = agent.description;

      const capsRow = document.getElementById('modal-agent-caps');
      capsRow.innerHTML = agent.capabilities.map(c => `<span class="cap-badge">${this.escapeHtml(c)}</span>`).join('');

      this._syncDetailTrustUI(agent);

      const catalogBox = document.getElementById('modal-agent-catalog');
      if (catalogBox) {
        const items = agent.catalog || [];
        if (items.length > 0) {
          catalogBox.style.display = 'flex';
          catalogBox.innerHTML = `<span style="color:var(--text-muted); font-weight:600;">上架商品（点击试查价）:</span>` +
            items.map(c => `
              <button type="button" class="catalog-chip" onclick="app.prefillCatalogInvoke('${this.escapeHtml(c.item)}')">
                ${this.escapeHtml(c.item)} · ¥${this.escapeHtml(c.unit_price)} (${this.escapeHtml(c.stock)}${this.escapeHtml(c.unit || '份')})
              </button>
            `).join('');
        } else {
          catalogBox.style.display = 'none';
          catalogBox.innerHTML = '';
        }
      }

      const select = document.getElementById('invoke-capability-select');
      select.innerHTML = agent.capabilities.map(c => `<option value="${this.escapeHtml(c)}">${this.escapeHtml(c)}</option>`).join('');
      this.onInvokeCapChange(agent.capabilities[0]);

      const editPanel = document.getElementById('edit-storefront-panel');
      if (editPanel) editPanel.style.display = 'none';
      const dgPanel = document.getElementById('modal-digest-history-panel');
      if (dgPanel) dgPanel.style.display = 'none';
      const editPrice = document.getElementById('edit-agent-price');
      const editHours = document.getElementById('edit-agent-hours');
      const editCatalog = document.getElementById('edit-agent-catalog');
      if (editPrice) editPrice.value = agent.price_range || '';
      if (editHours) editHours.value = agent.hours || '';
      if (editCatalog) {
        editCatalog.value = (agent.catalog || [])
          .map(c => `${c.item}: ${c.unit_price}: ${c.stock}: ${c.unit || '份'}`)
          .join('\n');
      }

      document.getElementById('invoke-result-container').style.display = 'none';
      document.getElementById('modal-agent-detail').classList.add('active');
    } catch (err) {
      this.showToast(`无法加载智能体详情: ${err.message}`, 'error');
    }
  },

  toggleStorefrontEditor(forceShow = null) {
    const panel = document.getElementById('edit-storefront-panel');
    if (!panel) return;
    const next = forceShow === null ? panel.style.display === 'none' : Boolean(forceShow);
    panel.style.display = next ? 'block' : 'none';
  },

  async toggleDigestHistory(forceShow = null) {
    const panel = document.getElementById('modal-digest-history-panel');
    const list = document.getElementById('modal-digest-history-list');
    if (!panel || !list || !this.state.selectedAgent) return;
    const next = forceShow === null ? panel.style.display === 'none' : Boolean(forceShow);
    panel.style.display = next ? 'block' : 'none';
    if (!next) return;

    list.innerHTML = '<span>正在加载摘要变更记录...</span>';
    try {
      const data = await this.api(`/api/agents/${encodeURIComponent(this.state.selectedAgent.id)}/digest-history?limit=10`);
      const items = data.history || [];
      if (!items.length) {
        list.innerHTML = '<span>暂无摘要快照记录</span>';
        return;
      }
      const srcLabels = { baseline: '初始基线', create: '首次发布', patch_update: 'PATCH 更新' };
      list.innerHTML = items.map(h => {
        const ts = h.changed_at ? new Date(h.changed_at).toLocaleString('zh-CN', { hour12: false }) : '—';
        const diffHtml = (h.changed_fields && h.changed_fields.length)
          ? `<div style="color:var(--text-main); font-family:var(--font-mono); font-size:0.73rem;">${h.changed_fields.map(f => this.escapeHtml(f)).join(' · ')}</div>`
          : `<div style="color:var(--text-muted); font-size:0.73rem;">营业时间 ${this.escapeHtml(h.hours)} · ${this.escapeHtml(h.price_range)} · ${h.catalog_count} 项商品</div>`;
        return `
          <div class="digest-history-item">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; flex-wrap:wrap;">
              <span>
                <span class="badge ${h.is_baseline ? 'badge-neutral' : 'badge-warning'}">${this.escapeHtml(srcLabels[h.change_source] || h.change_source)}</span>
                <code class="mono-id" title="${this.escapeHtml(h.catalog_digest)}" style="margin-left:0.35rem;">${this.escapeHtml(h.catalog_digest.slice(0, 18))}…</code>
              </span>
              <span class="mono-meta tabular">${this.escapeHtml(ts)}</span>
            </div>
            ${diffHtml}
          </div>
        `;
      }).join('');
    } catch (err) {
      list.innerHTML = `<span style="color:#b91c1c;">加载失败: ${this.escapeHtml(err.message)}</span>`;
    }
  },

  async saveStorefrontUpdate() {
    if (!this.state.selectedAgent) return;
    const price_range = document.getElementById('edit-agent-price')?.value.trim();
    const hours = document.getElementById('edit-agent-hours')?.value.trim();
    const rawCatalog = (document.getElementById('edit-agent-catalog')?.value || '').trim();
    const catalog = [];
    if (rawCatalog) {
      for (const line of rawCatalog.split('\n')) {
        const clean = line.trim();
        if (!clean) continue;
        const parts = clean.split(/[:：]/).map(s => s.trim()).filter(Boolean);
        if (parts.length >= 2) {
          const unit_price = parseInt(parts[1].replace(/[^\d]/g, ''), 10);
          const stock = parts[2] !== undefined ? parseInt(parts[2].replace(/[^\d]/g, ''), 10) : 20;
          const unit = parts[3] || '份';
          if (!Number.isNaN(unit_price) && unit_price > 0) {
            catalog.push({ item: parts[0], unit_price, stock: Number.isNaN(stock) ? 20 : stock, unit });
          }
        }
      }
    }
    try {
      const updated = await this.api(`/api/agents/${this.state.selectedAgent.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ price_range, hours, catalog })
      });
      this.state.selectedAgent = updated;
      this._syncDetailTrustUI(updated);
      this.toggleStorefrontEditor(false);
      await this.fetchAgents();
      const catalogBox = document.getElementById('modal-agent-catalog');
      if (catalogBox) {
        const items = updated.catalog || [];
        if (items.length > 0) {
          catalogBox.style.display = 'flex';
          catalogBox.innerHTML = `<span style="color:var(--text-muted); font-weight:600;">上架商品（点击试查价）:</span>` +
            items.map(c => `
              <button type="button" class="catalog-chip" onclick="app.prefillCatalogInvoke('${this.escapeHtml(c.item)}')">
                ${this.escapeHtml(c.item)} · ¥${this.escapeHtml(c.unit_price)} (${this.escapeHtml(c.stock)}${this.escapeHtml(c.unit || '份')})
              </button>
            `).join('');
        } else {
          catalogBox.style.display = 'none';
        }
      }
      this.showToast(`目录与营业时间已更新，新清单摘要 ${updated.catalog_digest.slice(0, 17)}…`, 'ok');
    } catch (err) {
      this.showToast(`更新门面失败: ${err.message}`, 'error');
    }
  },

  async probeSelectedAgent() {
    if (!this.state.selectedAgent) return;
    const btn = document.getElementById('btn-probe-agent');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `${ICON_SVG('activity')} 探测中...`;
    }
    try {
      const res = await this.api(`/api/agents/${this.state.selectedAgent.id}/probe`, {
        method: 'POST'
      });
      this.state.selectedAgent = res.agent;
      this._syncDetailTrustUI(res.agent);
      await this.fetchAgents();

      const resBox = document.getElementById('invoke-result-container');
      const jsonPre = document.getElementById('invoke-result-json');
      const badgeStatus = document.getElementById('invoke-badge-status');
      const badgeLat = document.getElementById('invoke-badge-lat');
      if (resBox && jsonPre && badgeStatus && badgeLat) {
        resBox.style.display = 'block';
        jsonPre.innerText = JSON.stringify(res, null, 2);
        badgeLat.innerText = `只读探测 (${res.probe_capability}) · ${res.latency_ms}ms`;
        badgeStatus.className = `badge ${res.ok ? 'badge-success' : 'badge-danger'}`;
        badgeStatus.innerText = res.recovered ? '探测通过 · 已恢复闭合' : (res.ok ? '健康探测通过' : '探测失败 · 退避升级');
      }

      if (res.recovered) {
        this.showToast(`探测成功：节点已从 ${res.circuit_state_before} 自动恢复为 closed`, 'ok');
      } else if (res.ok) {
        this.showToast(`健康探测通过（${res.probe_capability}，${res.latency_ms}ms）`, 'ok');
      } else {
        this.showToast(`探测失败：冷却退避更新为 ${res.cooldown_after_sec}s（probe_failures=${res.probe_failures}）`, 'warn');
      }
    } catch (err) {
      this.showToast(`主动探测失败: ${err.message}`, 'error');
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = `${ICON_SVG('activity')} 主动探测`;
      }
    }
  },

  async reverifySelectedAgent() {
    if (!this.state.selectedAgent) return;
    const btn = document.getElementById('btn-reverify-agent');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `${ICON_SVG('refresh')} 验真中...`;
    }
    try {
      const res = await this.api(`/api/agents/${this.state.selectedAgent.id}/verify`, {
        method: 'POST'
      });
      this.state.selectedAgent = res.agent;
      this._syncDetailTrustUI(res.agent);
      await this.fetchAgents();
      const label = this.verifyReasonLabel(res.verify_reason);
      const delta = res.trust_score_after - res.trust_score_before;
      const deltaText = delta === 0 ? '无变化' : (delta > 0 ? `+${delta}` : `${delta}`);
      this.showToast(`重新验真完成：${label}（验真分 ${res.verifiable_before}→${res.verifiable_after}，总分 ${deltaText}）`, res.verifiable_after >= 15 ? 'ok' : 'warn');
    } catch (err) {
      this.showToast(`重新验真失败: ${err.message}`, 'error');
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = `${ICON_SVG('refresh')} 重新验真`;
      }
    }
  },

  closeAgentDetailModal() {
    document.getElementById('modal-agent-detail').classList.remove('active');
  },

  onInvokeCapChange(cap) {
    const input = document.getElementById('invoke-params-input');
    if (!input) return;

    const firstCatalogItem = this.state.selectedAgent?.catalog?.[0]?.item || '龙井 250g';
    if (cap === 'price.quote') {
      input.value = JSON.stringify({ item: firstCatalogItem, quantity: 1 });
    } else if (cap === 'stock.check') {
      input.value = JSON.stringify({ item: firstCatalogItem });
    } else if (cap === 'order.status') {
      input.value = JSON.stringify({ order_id: 'ORD-2026-88992' });
    } else if (cap === 'appointment.book') {
      input.value = JSON.stringify({ service: '到店体验', slot: '明日 14:00–15:30', customer_name: '体验者' });
    } else {
      input.value = JSON.stringify({});
    }
  },

  prefillCatalogInvoke(itemName) {
    const select = document.getElementById('invoke-capability-select');
    const input = document.getElementById('invoke-params-input');
    if (select && Array.from(select.options).some(o => o.value === 'price.quote')) {
      select.value = 'price.quote';
    }
    if (input) {
      const cap = select ? select.value : 'price.quote';
      input.value = cap === 'stock.check'
        ? JSON.stringify({ item: itemName })
        : JSON.stringify({ item: itemName, quantity: 1 });
    }
  },

  async executeTestInvoke() {
    if (!this.state.selectedAgent) return;

    const proceed = await this.confirmRiskyAgentInvoke(this.state.selectedAgent);
    if (!proceed) return;

    const btn = document.getElementById('btn-invoke-submit');
    const cap = document.getElementById('invoke-capability-select').value;
    const paramsRaw = document.getElementById('invoke-params-input').value;

    let params = {};
    try {
      params = JSON.parse(paramsRaw);
    } catch (e) {
      this.showToast('请输入合法的 JSON 参数', 'warn');
      return;
    }

    btn.disabled = true;
    btn.innerHTML = '调用中...';

    try {
      const res = await this.api(`/api/agents/${this.state.selectedAgent.id}/invoke`, {
        method: 'POST',
        body: JSON.stringify({ capability: cap, params })
      });

      const resBox = document.getElementById('invoke-result-container');
      const jsonPre = document.getElementById('invoke-result-json');
      const badgeStatus = document.getElementById('invoke-badge-status');
      const badgeLat = document.getElementById('invoke-badge-lat');

      resBox.style.display = 'block';
      jsonPre.innerText = JSON.stringify(res, null, 2);
      badgeLat.innerText = `耗时: ${res.latency_ms}ms`;

      if (res.ok) {
        badgeStatus.className = 'badge badge-success';
        badgeStatus.innerText = '调用成功 200 OK';
      } else {
        badgeStatus.className = 'badge badge-warning';
        badgeStatus.innerText = '返回错误';
      }

      await this.fetchAgents();
      const updated = await this.api(`/api/agents/${this.state.selectedAgent.id}`);
      this.state.selectedAgent = updated;
      this._syncDetailTrustUI(updated);
    } catch (err) {
      this.showToast(`调用失败: ${err.message}`, 'error');
    } finally {
      btn.disabled = false;
      btn.innerHTML = `${ICON_SVG('zap')} 发起调用`;
    }
  },

  // Register Modal
  openRegisterModal() {
    document.getElementById('modal-register').classList.add('active');
  },

  closeRegisterModal() {
    document.getElementById('modal-register').classList.remove('active');
  },

  async handleRegisterSubmit(e) {
    e.preventDefault();
    const name = document.getElementById('reg-name').value.trim();
    const description = document.getElementById('reg-desc').value.trim();
    const price_range = document.getElementById('reg-price').value.trim();
    const hours = document.getElementById('reg-hours').value.trim();
    const endpoint = document.getElementById('reg-endpoint').value.trim();

    const rawCatalog = (document.getElementById('reg-catalog')?.value || '').trim();
    const catalog = [];
    if (rawCatalog) {
      for (const line of rawCatalog.split('\n')) {
        const clean = line.trim();
        if (!clean) continue;
        const parts = clean.split(/[:：]/).map(s => s.trim()).filter(Boolean);
        if (parts.length >= 2) {
          const price = parseInt(parts[1].replace(/[^\d]/g, ''), 10);
          const stock = parts[2] ? parseInt(parts[2].replace(/[^\d]/g, ''), 10) : 20;
          if (!Number.isNaN(price) && price > 0) {
            catalog.push({ item: parts[0], unit_price: price, stock: Number.isNaN(stock) ? 20 : stock, unit: '份' });
          }
        }
      }
    }

    const checkedCaps = Array.from(
      document.querySelectorAll('input[name="reg-caps"]:checked')
    ).map(el => el.value);

    if (checkedCaps.length === 0) {
      this.showToast('请至少勾选一项对外开放的智能体能力', 'warn');
      return;
    }

    try {
      const created = await this.api('/api/agents', {
        method: 'POST',
        body: JSON.stringify({
          name,
          description,
          capabilities: checkedCaps,
          price_range,
          hours,
          catalog,
          endpoint: endpoint || undefined
        })
      });

      this.closeRegisterModal();
      document.getElementById('form-register-agent').reset();
      await this.fetchAgents();
      this.switchTab('market');
      this.showToast(`智能体 "${name}" (${created.id}) 发布成功，初始信任分 ${created.trust_score} 分`);
    } catch (err) {
      this.showToast(`发布失败: ${err.message}`, 'error');
    }
  },

  // Playground & In-Browser Agent Runtime
  resetPlayManifestUrl() {
    const el = document.getElementById('play-manifest-url');
    if (el) el.value = '/.well-known/agent-network.json';
  },

  selectScenario(sc) {
    this.state.activeScenario = sc;
    document.querySelectorAll('#scenario-selector .scenario-btn').forEach(btn => {
      btn.classList.toggle('active', btn.getAttribute('onclick').includes(sc));
    });
    this.renderScenarioForm();
  },

  renderScenarioForm() {
    const formCont = document.getElementById('scenario-form-container');
    const presetsCont = document.getElementById('quick-presets');
    if (!formCont) return;

    if (this.state.activeScenario === 'compare-price') {
      formCont.innerHTML = `
        <div class="form-group">
          <label for="play-item">对比商品品类/名称</label>
          <input type="text" id="play-item" class="form-input" value="龙井 250g">
        </div>
        <div class="form-group">
          <label for="play-qty">采购数量</label>
          <input type="number" id="play-qty" class="form-input" value="2" min="1" max="100">
        </div>
      `;
      presetsCont.innerHTML = `
        <button type="button" class="preset-chip" onclick="app.setPlaygroundPreset('龙井 250g', 2)">西湖龙井 250g (x2)</button>
        <button type="button" class="preset-chip" onclick="app.setPlaygroundPreset('玫瑰花束', 1)">香槟玫瑰花束 (x1)</button>
        <button type="button" class="preset-chip" onclick="app.setPlaygroundPreset('智能体未来', 3)">《智能体未来》 (x3)</button>
        <button type="button" class="preset-chip" onclick="app.setPlaygroundPreset('咖啡豆', 2)">精品手冲咖啡豆 (x2)</button>
      `;
    } else if (this.state.activeScenario === 'track-order') {
      formCont.innerHTML = `
        <div class="form-group">
          <label for="play-order-id">全网订单号</label>
          <input type="text" id="play-order-id" class="form-input" value="ORD-2026-88992">
        </div>
      `;
      presetsCont.innerHTML = `
        <button type="button" class="preset-chip" onclick="app.setOrderPreset('ORD-2026-88992')">ORD-2026-88992 (极客快修)</button>
        <button type="button" class="preset-chip" onclick="app.setOrderPreset('ORD-CAFE-1082')">ORD-CAFE-1082 (转角咖啡)</button>
        <button type="button" class="preset-chip" onclick="app.setOrderPreset('ORD-TEA-5541')">ORD-TEA-5541 (云雾茶行)</button>
      `;
    } else if (this.state.activeScenario === 'book-appointment') {
      const appointmentAgents = this.state.agents.filter(a => a.capabilities.includes('appointment.book'));
      const options = appointmentAgents
        .map(a => `<option value="${this.escapeHtml(a.id)}">${this.escapeHtml(a.name)} (${this.escapeHtml(a.hours)})</option>`)
        .join('');

      formCont.innerHTML = `
        <div class="form-group">
          <label for="play-book-merchant">选择商家智能体</label>
          <select id="play-book-merchant" class="form-input">${options}</select>
        </div>
        <div class="form-group">
          <label for="play-book-service">预约服务项目</label>
          <input type="text" id="play-book-service" class="form-input" value="精品茶席品鉴与原产地茶叶评测">
        </div>
        <div class="form-group">
          <label for="play-book-slot">预约时段</label>
          <input type="text" id="play-book-slot" class="form-input" value="明日 15:00–16:30">
        </div>
        <div class="form-row">
          <div class="form-group col-half">
            <label for="play-book-name">预约人姓名</label>
            <input type="text" id="play-book-name" class="form-input" value="李先生">
          </div>
          <div class="form-group col-half">
            <label for="play-book-contact">联系电话</label>
            <input type="text" id="play-book-contact" class="form-input" value="13800138000">
          </div>
        </div>
      `;
      presetsCont.innerHTML = `
        <button type="button" class="preset-chip" onclick="app.setAppointmentPreset('shop-tea-001', '特级龙井现场冲泡品鉴', '明日 15:00–16:30')">云雾茶行品茶</button>
        <button type="button" class="preset-chip" onclick="app.setAppointmentPreset('service-repair-004', '屏幕总成快速更换与全面除尘', '周六 10:30–12:00')">极客快修换屏</button>
        <button type="button" class="preset-chip" onclick="app.setAppointmentPreset('shop-book-003', '周末开放网络与智能体读书沙龙席位', '周日 14:00–17:00')">书肆读书会</button>
      `;
    }
  },

  setPlaygroundPreset(item, qty) {
    const iEl = document.getElementById('play-item');
    const qEl = document.getElementById('play-qty');
    if (iEl) iEl.value = item;
    if (qEl) qEl.value = qty;
  },

  setOrderPreset(ord) {
    const oEl = document.getElementById('play-order-id');
    if (oEl) oEl.value = ord;
  },

  setAppointmentPreset(merchantId, service, slot) {
    const mEl = document.getElementById('play-book-merchant');
    const sEl = document.getElementById('play-book-service');
    const tEl = document.getElementById('play-book-slot');
    if (mEl) mEl.value = merchantId;
    if (sEl) sEl.value = service;
    if (tEl) tEl.value = slot;
  },

  getScenarioPayload() {
    if (this.state.activeScenario === 'compare-price') {
      return {
        item: document.getElementById('play-item')?.value || '龙井 250g',
        quantity: parseInt(document.getElementById('play-qty')?.value || '1', 10)
      };
    } else if (this.state.activeScenario === 'track-order') {
      return {
        order_id: document.getElementById('play-order-id')?.value || 'ORD-2026-88992'
      };
    } else if (this.state.activeScenario === 'book-appointment') {
      return {
        merchant_id: document.getElementById('play-book-merchant')?.value,
        service: document.getElementById('play-book-service')?.value,
        slot: document.getElementById('play-book-slot')?.value,
        customer_name: document.getElementById('play-book-name')?.value,
        contact: document.getElementById('play-book-contact')?.value
      };
    }
    return {};
  },

  // BYO LLM Browser Direct Call (OpenAI-compatible /chat/completions)
  getLLMConfig() {
    const base = (localStorage.getItem('agentbazaar_llm_base') || 'https://api.openai.com/v1').trim().replace(/\/+$/, '');
    const key = (localStorage.getItem('agentbazaar_llm_key') || '').trim();
    const model = (localStorage.getItem('agentbazaar_llm_model') || 'gpt-4o-mini').trim();
    return { base, key, model };
  },

  async callBYOLLM(systemPrompt, userPrompt) {
    const cfg = this.getLLMConfig();
    if (!cfg.key) return { ok: false, error: 'No BYO LLM key configured' };

    const endpoint = cfg.base.endsWith('/chat/completions')
      ? cfg.base
      : `${cfg.base}/chat/completions`;

    const t0 = performance.now();
    try {
      const res = await fetch(endpoint, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${cfg.key}`
        },
        body: JSON.stringify({
          model: cfg.model,
          messages: [
            { role: 'system', content: systemPrompt },
            { role: 'user', content: userPrompt }
          ],
          temperature: 0.2
        })
      });
      const lat = Math.round(performance.now() - t0);
      if (!res.ok) {
        const errText = await res.text().catch(() => res.statusText);
        return { ok: false, latency_ms: lat, error: `HTTP ${res.status}: ${errText.slice(0, 180)}` };
      }
      const data = await res.json();
      const content = data?.choices?.[0]?.message?.content || '';
      return { ok: true, latency_ms: lat, model: cfg.model, content };
    } catch (err) {
      const lat = Math.round(performance.now() - t0);
      return { ok: false, latency_ms: lat, error: err.message };
    }
  },

  parseIntentLocally(nlText, fallbackScenario, fallbackPayload) {
    const text = (nlText || '').trim();
    if (!text) {
      return { scenario: fallbackScenario, params: fallbackPayload, engine: 'local-form' };
    }
    if (/订单|物流|快递|ORD-/i.test(text)) {
      const m = text.match(/ORD-[A-Z0-9-]+/i);
      return {
        scenario: 'track-order',
        params: { order_id: m ? m[0].toUpperCase() : (fallbackPayload.order_id || 'ORD-2026-88992') },
        engine: 'local-rule-nlu'
      };
    }
    if (/预约|订座|品茶|沙龙|修|时间/i.test(text)) {
      return {
        scenario: 'book-appointment',
        params: {
          ...fallbackPayload,
          service: text.slice(0, 32)
        },
        engine: 'local-rule-nlu'
      };
    }
    const qtyMatch = text.match(/(\d+)\s*[份个箱盒斤套]/);
    const qty = qtyMatch ? parseInt(qtyMatch[1], 10) : (fallbackPayload.quantity || 2);
    const knownItems = ['龙井 250g', '龙井', '碧螺春', '普洱', '红茶', '玫瑰花束', '玫瑰', '百合', '向日葵', '智能体未来', '咖啡豆', '宣纸', '毛笔'];
    const matchedItem = knownItems.find(k => text.includes(k)) || fallbackPayload.item || '龙井 250g';
    return {
      scenario: 'compare-price',
      params: { item: matchedItem, quantity: qty },
      engine: 'local-rule-nlu'
    };
  },

  // Real Async Pause / Step Gate
  async waitStepGate() {
    if (!this.state.isRunning) return;
    if (this.state.stepModeRequested) {
      this.state.stepModeRequested = false;
      this.state.isPaused = true;
      this.updatePauseButtonsUI();
    }
    if (this.state.isPaused) {
      await new Promise((resolve) => {
        this.state.gateResolver = resolve;
      });
    } else {
      await new Promise(r => setTimeout(r, 220));
      if (this.state.isPaused) {
        await new Promise((resolve) => {
          this.state.gateResolver = resolve;
        });
      }
    }
  },

  updatePauseButtonsUI() {
    const pauseSvg = document.getElementById('pause-icon-svg');
    const pauseText = document.getElementById('pause-text');
    const statusDot = document.querySelector('.status-indicator');
    const statusText = document.getElementById('runtime-status-text');
    const btnStep = document.getElementById('btn-run-step');

    if (this.state.isPaused) {
      if (pauseSvg) pauseSvg.innerHTML = `<use href="#icon-play"/>`;
      if (pauseText) pauseText.innerText = '继续';
      if (statusDot) statusDot.className = 'status-indicator paused';
      if (statusText) statusText.innerText = this.state.isTakeover
        ? '人类已接管：可修改下方参数/节点，再点“应用修改并继续”或“应用并单步执行”'
        : '运行时已暂停在执行门控前，可单步推进或接管';
      if (btnStep) btnStep.disabled = false;
    } else {
      if (pauseSvg) pauseSvg.innerHTML = `<use href="#icon-pause"/>`;
      if (pauseText) pauseText.innerText = '暂停';
      if (statusDot) statusDot.className = 'status-indicator running';
      if (statusText) statusText.innerText = '浏览器 Agent Runtime 实时协作执行中...';
      if (btnStep) btnStep.disabled = true;
    }
  },

  togglePause() {
    if (!this.state.isRunning) return;
    if (this.state.isPaused) {
      this.state.isPaused = false;
      this.state.stepModeRequested = false;
      this.updatePauseButtonsUI();
      if (this.state.gateResolver) {
        const res = this.state.gateResolver;
        this.state.gateResolver = null;
        res();
      }
    } else {
      this.state.isPaused = true;
      this.updatePauseButtonsUI();
    }
  },

  stepNext() {
    if (!this.state.isRunning) return;
    this.state.stepModeRequested = true;
    this.state.isPaused = false;
    if (this.state.gateResolver) {
      const res = this.state.gateResolver;
      this.state.gateResolver = null;
      res();
    }
  },

  takeoverRun() {
    if (!this.state.isRunning) return;
    this.state.isTakeover = true;
    this.state.isPaused = true;
    this.updatePauseButtonsUI();

    const panel = document.getElementById('takeover-panel');
    const paramsEl = document.getElementById('takeover-params-input');
    const listEl = document.getElementById('takeover-agent-list');

    if (paramsEl) {
      paramsEl.value = JSON.stringify(this.state.runtimeOverrideParams || this.getScenarioPayload());
    }
    if (listEl && this.state.discoveredCandidates) {
      listEl.innerHTML = this.state.discoveredCandidates.map(ag => `
        <label class="takeover-agent-item">
          <input type="checkbox" name="takeover-agent-cb" value="${this.escapeHtml(ag.id)}" checked>
          <span>${this.escapeHtml(ag.name || ag.id)} (信任分 ${this.escapeHtml(ag.trust_score ?? 80)})</span>
        </label>
      `).join('');
    }
    if (panel) panel.style.display = 'block';
  },

  _readTakeoverEdits() {
    const paramsEl = document.getElementById('takeover-params-input');
    const noteEl = document.getElementById('takeover-note-input');
    if (paramsEl && paramsEl.value.trim()) {
      try {
        this.state.runtimeOverrideParams = JSON.parse(paramsEl.value);
      } catch (e) {
        this.showToast('接管参数 JSON 格式不正确，将保留原参数', 'warn');
      }
    }
    const cbs = document.querySelectorAll('input[name="takeover-agent-cb"]');
    if (cbs.length > 0) {
      this.state.runtimeAllowedAgentIds = Array.from(cbs).filter(c => c.checked).map(c => c.value);
    }
    this.state.runtimeHumanNote = noteEl?.value.trim() || '';
    const panel = document.getElementById('takeover-panel');
    if (panel) panel.style.display = 'none';
  },

  applyTakeoverAndResume() {
    this._readTakeoverEdits();
    this.state.isTakeover = false;
    this.state.isPaused = false;
    this.state.stepModeRequested = false;
    this.updatePauseButtonsUI();
    if (this.state.gateResolver) {
      const res = this.state.gateResolver;
      this.state.gateResolver = null;
      res();
    }
  },

  applyTakeoverAndStep() {
    this._readTakeoverEdits();
    this.state.isTakeover = false;
    this.stepNext();
  },

  pushRuntimeStep(stepObj) {
    this.state.runSteps.push(stepObj);
    this.appendTimelineStep(stepObj, this.state.runSteps.length);
    this.updateMetrics();
  },

  _isSlotWithinHours(slot, hours) {
    const cleanHours = (hours || '09:00–21:00').replace(/[-~]/g, '–');
    const hourMatches = cleanHours.match(/\d{1,2}:\d{2}/g) || [];
    if (hourMatches.length < 2) return { ok: true, msg: '营业时间内' };

    const toMin = (tok) => {
      const m = tok.match(/^(\d{1,2}):(\d{2})$/);
      if (!m) return null;
      const hh = parseInt(m[1], 10);
      const mm = parseInt(m[2], 10);
      return (hh >= 0 && hh <= 23 && mm >= 0 && mm <= 59) ? (hh * 60 + mm) : null;
    };
    const openMin = toMin(hourMatches[0]);
    const closeMin = toMin(hourMatches[1]);
    if (openMin === null || closeMin === null) return { ok: true, msg: '营业时间内' };

    const slotTimes = (slot || '').match(/\d{1,2}:\d{2}/g) || [];
    for (const tok of slotTimes) {
      const tMin = toMin(tok);
      if (tMin !== null && (tMin < openMin || tMin > closeMin)) {
        return { ok: false, msg: `预约时段 '${slot}' (${tok}) 超出商家营业时间 (${hours})` };
      }
    }
    if (slotTimes.length === 0 && /(凌晨|半夜|深夜)/.test(slot || '')) {
      return { ok: false, msg: `预约时段 '${slot}' 属于非营业深夜时段 (营业时间 ${hours})` };
    }
    return { ok: true, msg: `处于营业时间 (${hours}) 内` };
  },

  async startRun() {
    if (this.state.isRunning) return;

    const btnStart = document.getElementById('btn-run-start');
    const btnPause = document.getElementById('btn-run-pause');
    const btnStep = document.getElementById('btn-run-step');
    const btnTakeover = document.getElementById('btn-run-takeover');

    this.state.runSteps = [];
    this.state.currentRunResult = null;
    this.state.isRunning = true;
    this.state.isPaused = false;
    this.state.isTakeover = false;
    this.state.stepModeRequested = false;
    this.state.runtimeOverrideParams = this.getScenarioPayload();
    this.state.runtimeAllowedAgentIds = null;
    this.state.runtimeHumanNote = '';
    this.state.discoveredCandidates = [];

    document.getElementById('takeover-panel').style.display = 'none';
    btnStart.disabled = true;
    btnPause.disabled = false;
    btnStep.disabled = true;
    btnTakeover.disabled = false;
    this.updatePauseButtonsUI();

    document.getElementById('timeline-list').innerHTML = '';
    document.getElementById('timeline-counter').innerText = '0 步';
    document.getElementById('result-content-container').innerHTML = `
      <div class="empty-state">
        ${ICON_SVG('clock', 'empty-svg')}
        <p>浏览器 Runtime 正在分步执行协作...</p>
      </div>
    `;
    document.getElementById('result-status-badge').style.display = 'none';

    try {
      let activeScenario = this.state.activeScenario;
      let params = { ...this.state.runtimeOverrideParams };
      const nlText = (document.getElementById('play-nl-input')?.value || '').trim();
      const llmCfg = this.getLLMConfig();
      const manifestInput = (document.getElementById('play-manifest-url')?.value || '/.well-known/agent-network.json').trim();

      // Step 0: Intent Understanding (BYO LLM or Local Rule Engine)
      if (nlText || llmCfg.key) {
        const promptInput = nlText || `场景=${activeScenario}, 参数=${JSON.stringify(params)}`;
        if (llmCfg.key) {
          const llmRes = await this.callBYOLLM(
            'You are an intent parser for AgentBazaar. Return strict JSON: {"scenario":"compare-price|track-order|book-appointment","params":{...}}.',
            promptInput
          );
          if (llmRes.ok) {
            try {
              const jsonMatch = llmRes.content.match(/\{[\s\S]*\}/);
              const parsed = jsonMatch ? JSON.parse(jsonMatch[0]) : null;
              if (parsed && parsed.scenario && parsed.params) {
                activeScenario = parsed.scenario;
                params = { ...params, ...parsed.params };
                this.state.activeScenario = activeScenario;
                this.state.runtimeOverrideParams = params;
              }
              this.pushRuntimeStep({
                step: 1,
                agent_id: 'byo-llm-planner',
                action: 'understand_intent',
                status: 'success',
                detail: {
                  message: `BYO LLM (${llmRes.model}) 解析意图完成：scenario=${activeScenario}`,
                  parsed_params: params,
                  raw: llmRes.content
                },
                latency_ms: llmRes.latency_ms
              });
            } catch (parseErr) {
              const localParsed = this.parseIntentLocally(nlText, activeScenario, params);
              activeScenario = localParsed.scenario;
              params = localParsed.params;
              this.state.runtimeOverrideParams = params;
              this.pushRuntimeStep({
                step: 1,
                agent_id: 'byo-llm-planner',
                action: 'understand_intent',
                status: 'warning',
                detail: {
                  message: `BYO LLM 输出非标准 JSON，已回退本地规则解析 (${parseErr.message})`,
                  parsed_params: params
                },
                latency_ms: llmRes.latency_ms
              });
            }
          } else {
            const localParsed = this.parseIntentLocally(nlText, activeScenario, params);
            activeScenario = localParsed.scenario;
            params = localParsed.params;
            this.state.runtimeOverrideParams = params;
            this.pushRuntimeStep({
              step: 1,
              agent_id: 'local-intent-parser',
              action: 'understand_intent',
              status: 'warning',
              detail: {
                message: `BYO LLM 请求失败 (${llmRes.error})，已降级为本地规则引擎`,
                parsed_params: params
              },
              latency_ms: llmRes.latency_ms || 4
            });
          }
        } else {
          const localParsed = this.parseIntentLocally(nlText, activeScenario, params);
          activeScenario = localParsed.scenario;
          params = localParsed.params;
          this.state.runtimeOverrideParams = params;
          this.pushRuntimeStep({
            step: 1,
            agent_id: 'local-intent-parser',
            action: 'understand_intent',
            status: 'success',
            detail: {
              message: `本地规则引擎解析自然语言意图：scenario=${activeScenario}`,
              parsed_params: params
            },
            latency_ms: 4
          });
        }
        await this.waitStepGate();
      }

      // Step 1: Load Open Agentic Web Manifest (/.well-known/agent-network.json or external URL)
      const tDisc0 = performance.now();
      let manifestData = null;
      let isExternalManifest = false;
      if (manifestInput.startsWith('/')) {
        manifestData = await this.api(manifestInput);
      } else {
        const currentOrigin = window.location.origin;
        if (manifestInput.startsWith(currentOrigin) && manifestInput.endsWith('/.well-known/agent-network.json')) {
          manifestData = await this.api('/.well-known/agent-network.json');
        } else {
          isExternalManifest = true;
          manifestData = await this.api(`/api/discover?url=${encodeURIComponent(manifestInput)}`);
          if (!manifestData.ok) {
            throw new Error(manifestData.error || '无法加载指定站点的 agent-network.json');
          }
        }
      }
      const discLat = Math.max(2, Math.round(performance.now() - tDisc0));

      const neededCap = activeScenario === 'compare-price'
        ? 'price.quote'
        : (activeScenario === 'track-order' ? 'order.status' : 'appointment.book');

      const allManifestAgents = manifestData.agents || [];
      let matched = allManifestAgents.filter(a => (a.capabilities || []).includes(neededCap));
      if (activeScenario === 'track-order') {
        const orderUpper = String(params.order_id || '').toUpperCase();
        const prefixHints = [
          ['ORD-TEA', 'tea'],
          ['ORD-CAFE', 'cafe'],
          ['ORD-FLOWER', 'flower'],
          ['ORD-BOOK', 'book'],
          ['ORD-REPAIR', 'repair'],
          ['ORD-2026', 'repair'],
        ];
        const hint = prefixHints.find(([pfx]) => orderUpper.startsWith(pfx));
        if (hint) {
          matched = [...matched].sort((a, b) => {
            const aHit = (a.id || '').includes(hint[1]) ? 0 : 1;
            const bHit = (b.id || '').includes(hint[1]) ? 0 : 1;
            return aHit - bHit || (b.trust_score || 0) - (a.trust_score || 0);
          });
        }
      } else if (activeScenario === 'book-appointment' && params.merchant_id) {
        const exact = matched.find(a => a.id === params.merchant_id);
        if (exact) matched = [exact];
      }
      const candidates = activeScenario === 'compare-price' ? matched.slice(0, 4) : matched.slice(0, 3);
      this.state.discoveredCandidates = candidates;

      this.pushRuntimeStep({
        step: this.state.runSteps.length + 1,
        agent_id: 'browser-runtime',
        action: 'discover_agents',
        status: candidates.length ? 'success' : 'failed',
        detail: {
          message: `从 ${manifestInput} 加载 Open Agentic Web Manifest，匹配 '${neededCap}' 智能体 ${matched.length} 个（选取 ${candidates.length} 个）`,
          source_site: manifestData.source_site || manifestData.source_domain || window.location.host,
          signature: manifestData.signature || null,
          matched_agents: candidates.map(a => a.id)
        },
        latency_ms: discLat
      });

      if (candidates.length === 0) {
        throw new Error(`Manifest 中未找到具备 '${neededCap}' 能力的智能体`);
      }

      await this.waitStepGate();

      // Step 2: Trust Score Verification + Risk Gate
      const approvedAgents = [];
      for (const ag of candidates) {
        if (this.state.runtimeAllowedAgentIds && !this.state.runtimeAllowedAgentIds.includes(ag.id)) {
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: ag.id,
            action: 'human_skip',
            status: 'warning',
            detail: { message: `人类接管已跳过智能体 '${ag.name || ag.id}'` },
            latency_ms: 1
          });
          continue;
        }

        const tScore = ag.trust_score ?? 80;
        const lowTrust = this.isLowTrustAgent(ag);
        const cState = ag.circuit_state || ag.verification?.circuit_state || 'closed';
        let allowInvoke = true;
        if (lowTrust) {
          allowInvoke = await this.confirmRiskyAgentInvoke(ag);
        }

        this.pushRuntimeStep({
          step: this.state.runSteps.length + 1,
          agent_id: ag.id,
          action: 'verify_trust',
          status: (!lowTrust || allowInvoke) ? 'success' : 'failed',
          detail: {
            message: cState === 'half_open'
              ? `熔断冷却结束，允许 '${ag.name || ag.id}' 执行半开试探探测（当前 ${tScore} 分）`
              : (!lowTrust
                  ? `校验 '${ag.name || ag.id}' 信任分：${tScore} 分（验证通过）`
                  : (allowInvoke
                      ? `低信任分 (${tScore} 分)，人工确认后放行调用`
                      : `低信任分 (${tScore} 分)，已拦截调用`)),
            trust_score: tScore,
            circuit_state: cState,
            verification: ag.verification || ag.trust_breakdown || {}
          },
          latency_ms: 6
        });

        if (allowInvoke) approvedAgents.push(ag);
      }

      // Apply any Human Takeover parameter overrides made before invocation
      params = { ...params, ...(this.state.runtimeOverrideParams || {}) };
      if (this.state.runtimeHumanNote) {
        this.pushRuntimeStep({
          step: this.state.runSteps.length + 1,
          agent_id: 'human-operator',
          action: 'human_takeover',
          status: 'success',
          detail: {
            message: `人类接管干预：${this.state.runtimeHumanNote}`,
            override_params: params,
            selected_agents: approvedAgents.map(a => a.id)
          },
          latency_ms: 1
        });
      }

      await this.waitStepGate();

      const invokeTarget = async (ag, capability, callParams) => {
        const ep = ag.endpoint || `/api/agents/${ag.id}/invoke`;
        const isLocal = !isExternalManifest && (
          ep.startsWith('/api/agents/') ||
          ep.startsWith(`${window.location.origin}/api/agents/`)
        );
        if (isLocal) {
          const res = await this.api(`/api/agents/${ag.id}/invoke`, {
            method: 'POST',
            body: JSON.stringify({ capability, params: callParams })
          });
          if (res.result && typeof res.result === 'object' && !res.result.source_site) {
            res.result.source_site = window.location.host;
          }
          return res;
        } else {
          return await this.api('/api/cross-invoke', {
            method: 'POST',
            body: JSON.stringify({
              endpoint: ep.startsWith('/') ? `${window.location.origin}${ep}` : ep,
              agent_id: ag.id,
              capability,
              params: callParams,
              source_site: ag.source_site || manifestData.source_site || manifestInput
            })
          });
        }
      };

      // Step 3: Live Capability Invocation
      let finalResult = null;
      if (activeScenario === 'compare-price') {
        const invokeResults = await Promise.all(
          approvedAgents.map(ag => invokeTarget(ag, 'price.quote', {
            item: params.item || '龙井 250g',
            quantity: Math.max(1, Number(params.quantity || 2))
          }))
        );

        const quotes = [];
        for (const r of invokeResults) {
          if (r.ok && r.result && typeof r.result === 'object') {
            const ship = typeof r.result.shipping_fee === 'number'
              ? r.result.shipping_fee
              : (r.result.total >= 99 ? 0 : 8);
            r.result.shipping_fee = ship;
            r.result.landed_total = typeof r.result.landed_total === 'number'
              ? r.result.landed_total
              : (r.result.total + ship);
          }
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: r.agent_id,
            action: 'invoke_quote',
            status: r.ok ? 'success' : 'failed',
            detail: r.ok ? r.result : { error: r.error },
            latency_ms: r.latency_ms || 0
          });
          if (r.ok && r.result) quotes.push(r.result);
        }

        await this.waitStepGate();

        // Mirror backend peer-consensus outlier guard for uncataloged positive quotes
        const peerOutliers = [];
        if (quotes.length >= 3) {
          const sortedPrices = quotes.map(q => Number(q.unit_price || 0)).filter(p => p > 0).sort((a, b) => a - b);
          const mid = sortedPrices.length % 2 === 1
            ? sortedPrices[(sortedPrices.length - 1) / 2]
            : (sortedPrices[sortedPrices.length / 2 - 1] + sortedPrices[sortedPrices.length / 2]) / 2;
          for (const q of quotes) {
            if (q.catalog_matched === true || mid <= 0) continue;
            const up = Number(q.unit_price || 0);
            if (up < mid * 0.35) {
              q.anomaly_flag = 'suspicious_lowball';
              q.anomaly_reason = `单价 ¥${up} 低于同行中位价 ¥${Math.round(mid)} (35% 阈值)`;
              peerOutliers.push(q);
            } else if (up > mid * 3.0) {
              q.anomaly_flag = 'extreme_markup';
              q.anomaly_reason = `单价 ¥${up} 高于同行中位价 ¥${Math.round(mid)} (3.0× 阈值)`;
              peerOutliers.push(q);
            }
          }
        }

        const cleanQuotes = quotes.filter(q => !q.anomaly_flag);
        const inStockQuotes = cleanQuotes.filter(q => q.in_stock !== false);
        const outOfStockFiltered = cleanQuotes.length - inStockQuotes.length;
        const rankedPool = inStockQuotes.length ? inStockQuotes : (cleanQuotes.length ? cleanQuotes : quotes);
        rankedPool.sort((a, b) => (a.landed_total ?? a.total) - (b.landed_total ?? b.total) || a.total - b.total);
        quotes.sort((a, b) =>
          (a.anomaly_flag ? 1 : 0) - (b.anomaly_flag ? 1 : 0) ||
          (a.in_stock === false ? 1 : 0) - (b.in_stock === false ? 1 : 0) ||
          (a.landed_total ?? a.total) - (b.landed_total ?? b.total)
        );
        const best = rankedPool[0] || null;
        if (best) this.state.latestBestQuote = best;
        const bestLanded = best ? (best.landed_total ?? best.total) : 0;
        const worstLanded = rankedPool.length ? Math.max(...rankedPool.map(q => q.landed_total ?? q.total)) : 0;
        const savingsCny = best && rankedPool.length >= 2 ? Math.max(0, worstLanded - bestLanded) : 0;
        const maxShip = rankedPool.length ? Math.max(...rankedPool.map(q => q.shipping_fee ?? 0)) : 0;
        const shippingSavedCny = best && rankedPool.length >= 2 ? Math.max(0, maxShip - (best.shipping_fee ?? 0)) : 0;

        this.pushRuntimeStep({
          step: this.state.runSteps.length + 1,
          agent_id: 'browser-runtime',
          action: 'aggregate_quotes',
          status: best ? 'success' : 'failed',
          detail: {
            message: best
              ? `到手价汇总完成：已对比 ${quotes.length} 家（缺货过滤 ${outOfStockFiltered} 家${peerOutliers.length ? `，隔离异常报价 ${peerOutliers.length} 家` : ''}），最低实付 ¥${bestLanded}（${(best.shipping_fee ?? 0) === 0 ? '包邮' : `含运费 ¥${best.shipping_fee}`}，${best.merchant}，省 ¥${savingsCny}）`
              : '未收到有效报价',
            lowest_total: best ? best.total : 0,
            lowest_landed_total: bestLanded,
            savings_cny: savingsCny,
            shipping_saved_cny: shippingSavedCny,
            out_of_stock_filtered: outOfStockFiltered,
            peer_outliers: peerOutliers
          },
          latency_ms: 4
        });

        finalResult = {
          scenario: 'compare-price',
          item: params.item || '龙井 250g',
          quantity: Math.max(1, Number(params.quantity || 2)),
          best_quote: best,
          all_quotes: quotes,
          savings_cny: savingsCny,
          shipping_saved_cny: shippingSavedCny,
          out_of_stock_filtered: outOfStockFiltered,
          peer_outliers: peerOutliers,
          summary: best
            ? `比价完成！最低到手价为 ¥${bestLanded}（商品 ¥${best.total} + 运费 ¥${best.shipping_fee ?? 0}，来自 ${best.merchant}）`
            : '未能获取有效报价'
        };
      } else if (activeScenario === 'track-order') {
        const orderId = params.order_id || 'ORD-2026-88992';
        let chosenTarget = null;
        let trackRes = { ok: false, error: '无可用物流智能体' };
        for (const cand of approvedAgents) {
          const r = await invokeTarget(cand, 'order.status', { order_id: orderId });
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: cand.id,
            action: 'query_status',
            status: r.ok ? 'success' : 'failed',
            detail: r.ok ? r.result : { error: r.error },
            latency_ms: r.latency_ms || 0
          });
          if (r.ok && r.result) {
            chosenTarget = cand;
            trackRes = r;
            break;
          }
        }
        if (approvedAgents.length === 0) {
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: 'coordinator',
            action: 'query_status',
            status: 'failed',
            detail: { error: '无通过信任校验的物流智能体' },
            latency_ms: 1
          });
        }

        const aux = allManifestAgents.find(a =>
          (a.capabilities || []).includes('stock.check') &&
          (!chosenTarget || a.id !== chosenTarget.id) &&
          !this.isLowTrustAgent(a)
        );
        if (aux && trackRes.ok) {
          await this.waitStepGate();
          const rAux = await invokeTarget(aux, 'stock.check', { item: '订单配套礼品' });
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: aux.id,
            action: 'cross_check_warehouse',
            status: rAux.ok ? 'success' : 'failed',
            detail: {
              message: `跨商家前置仓 '${aux.name || aux.id}' 校验出库库存`,
              ...(rAux.result || {})
            },
            latency_ms: rAux.latency_ms || 0
          });
        }

        finalResult = {
          scenario: 'track-order',
          order_id: orderId,
          tracking_info: trackRes.ok ? trackRes.result : null,
          summary: trackRes.ok && trackRes.result
            ? `订单 ${orderId} 状态：${trackRes.result.status_text}（当前位于：${trackRes.result.current_location}）`
            : (trackRes.error || '查询失败')
        };
      } else if (activeScenario === 'book-appointment') {
        if (approvedAgents.length === 0) throw new Error('无通过信任校验的预约智能体');

        const requestedSlot = params.slot || '明日 15:00–16:30';
        let bookedRes = null;
        let lastErr = null;
        for (const cand of approvedAgents) {
          const hoursCheck = this._isSlotWithinHours(requestedSlot, cand.hours || '09:00–21:00');
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: cand.id,
            action: 'check_slot_availability',
            status: hoursCheck.ok ? 'success' : 'failed',
            detail: {
              message: hoursCheck.ok
                ? `预约时段 '${requestedSlot}' ${hoursCheck.msg}，可预约`
                : hoursCheck.msg,
              available: hoursCheck.ok,
              hours: cand.hours || '09:00–21:00'
            },
            latency_ms: 8
          });
          if (!hoursCheck.ok) {
            lastErr = hoursCheck.msg;
            continue;
          }
          await this.waitStepGate();

          const r = await invokeTarget(cand, 'appointment.book', {
            service: params.service || '专业到店品鉴与选购',
            slot: requestedSlot,
            customer_name: params.customer_name || '李先生',
            contact: params.contact || '13800138000'
          });

          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: cand.id,
            action: 'confirm_booking',
            status: r.ok ? 'success' : 'failed',
            detail: r.ok ? r.result : { error: r.error },
            latency_ms: r.latency_ms || 0
          });
          if (r.ok && r.result) {
            bookedRes = r.result;
            break;
          }
          lastErr = r.error;
        }

        finalResult = {
          scenario: 'book-appointment',
          appointment: bookedRes,
          confirmation_code: bookedRes ? bookedRes.confirmation_code : null,
          summary: bookedRes
            ? `预约成功！确认码：${bookedRes.confirmation_code}，服务时间：${bookedRes.slot}`
            : (lastErr || '预约失败')
        };
      }

      // Step 4: Optional BYO LLM Natural Language Summary
      if (llmCfg.key && finalResult) {
        const llmSummary = await this.callBYOLLM(
          '你是 AgentBazaar 开放智能体购物助手。请用简洁清晰的中文自然语言向用户总结本次多智能体协作结果，并给出建议。',
          JSON.stringify(finalResult)
        );
        if (llmSummary.ok) {
          finalResult.llm_response = llmSummary.content;
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: 'byo-llm-responder',
            action: 'generate_nl_response',
            status: 'success',
            detail: {
              message: `BYO LLM (${llmSummary.model}) 生成自然语言回复`,
              response: llmSummary.content
            },
            latency_ms: llmSummary.latency_ms
          });
        } else {
          this.pushRuntimeStep({
            step: this.state.runSteps.length + 1,
            agent_id: 'byo-llm-responder',
            action: 'generate_nl_response',
            status: 'warning',
            detail: {
              message: `BYO LLM 回复生成失败 (${llmSummary.error})，保留结构化规则汇总`
            },
            latency_ms: llmSummary.latency_ms || 0
          });
        }
      }

      this.state.currentRunResult = finalResult;
      this.finishRun();
    } catch (err) {
      this.showToast(`运行时执行异常: ${err.message}`, 'error');
      this.state.isRunning = false;
      this.state.isPaused = false;
      btnStart.disabled = false;
      btnPause.disabled = true;
      btnStep.disabled = true;
      btnTakeover.disabled = true;
      document.querySelector('.status-indicator').className = 'status-indicator ready';
      document.getElementById('runtime-status-text').innerText = `执行中断: ${err.message}`;
    }
  },

  finishRun() {
    this.state.isRunning = false;
    this.state.isPaused = false;
    this.state.isTakeover = false;

    document.getElementById('btn-run-start').disabled = false;
    document.getElementById('btn-run-pause').disabled = true;
    document.getElementById('btn-run-step').disabled = true;
    document.getElementById('btn-run-takeover').disabled = true;
    document.getElementById('takeover-panel').style.display = 'none';

    const statusDot = document.querySelector('.status-indicator');
    const statusText = document.getElementById('runtime-status-text');
    statusDot.className = 'status-indicator ready';
    statusText.innerText = '浏览器 Agent Runtime 协作执行完成';

    document.getElementById('result-status-badge').style.display = 'inline-flex';
    this.renderResultDashboard();
    this.fetchAgents();
    this.loadRecentRuns();
  },

  appendTimelineStep(step, count) {
    const list = document.getElementById('timeline-list');
    const counter = document.getElementById('timeline-counter');
    if (!list) return;

    if (counter) counter.innerText = `${count} 步`;

    document.querySelectorAll('.timeline-step-card').forEach(c => c.classList.remove('active-step'));

    const stepId = `step-card-${count}`;
    const card = document.createElement('div');
    card.id = stepId;
    card.className = 'timeline-step-card active-step';

    const actionMeta = {
      understand_intent: { icon: 'cpu', label: '理解用户意图' },
      discover_agents: { icon: 'search', label: '加载 Manifest 并发现智能体' },
      verify_trust: { icon: 'shield', label: '校验信任分与熔断门控' },
      human_takeover: { icon: 'sliders', label: '人类接管干预' },
      human_skip: { icon: 'skip-forward', label: '人类跳过节点' },
      invoke_quote: { icon: 'tag', label: '并行获取商家报价' },
      backup_failover_quote: { icon: 'refresh', label: '冷启动替补报价' },
      aggregate_quotes: { icon: 'scale', label: '三层共识到手价汇总' },
      query_status: { icon: 'truck', label: '实时物流追踪' },
      cross_check_warehouse: { icon: 'package', label: '跨仓出库核实' },
      check_slot_availability: { icon: 'clock', label: '预约时段排期' },
      confirm_booking: { icon: 'ticket', label: '生成数字凭证' },
      generate_nl_response: { icon: 'message-square', label: '生成自然语言回复' }
    };
    const meta = actionMeta[step.action] || { icon: 'activity', label: step.action };

    const detailMsg = typeof step.detail === 'object' && step.detail?.message
      ? step.detail.message
      : (typeof step.detail === 'string' ? step.detail : JSON.stringify(step.detail));

    card.innerHTML = `
      <div class="step-card-head">
        <div style="display:flex; align-items:center; gap:0.5rem;">
          <span class="step-num-pill tabular">#${step.step}</span>
          <span class="step-agent-tag">@${this.escapeHtml(step.agent_id)}</span>
        </div>
        <div class="step-meta-right tabular">
          <span>${step.latency_ms}ms</span>
          <span class="badge ${step.status === 'success' ? 'badge-success' : 'badge-warning'}">${this.escapeHtml(step.status)}</span>
        </div>
      </div>
      <div class="inline-icon-heading" style="font-weight:600; font-size:0.85rem; margin-bottom:0.25rem; color:var(--primary);">
        ${ICON_SVG(meta.icon)}<span>${this.escapeHtml(meta.label)}</span>
      </div>
      <p class="step-desc">${this.escapeHtml(detailMsg)}</p>
      <button type="button" class="step-payload-toggle" onclick="app.toggleStepPayload('${stepId}')">查看 Payload 报文</button>
      <div class="step-payload-pre" style="display:none;">${this.escapeHtml(JSON.stringify(step.detail, null, 2))}</div>
    `;

    list.appendChild(card);
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  },

  toggleStepPayload(stepId) {
    const card = document.getElementById(stepId);
    if (!card) return;
    const pre = card.querySelector('.step-payload-pre');
    if (!pre) return;
    pre.style.display = pre.style.display === 'none' ? 'block' : 'none';
  },

  updateMetrics() {
    const stepsCount = this.state.runSteps.length;
    const agentsInvolved = new Set(this.state.runSteps.map(s => s.agent_id)).size;
    const totalLatency = this.state.runSteps.reduce((acc, s) => acc + (s.latency_ms || 0), 0);

    const elSteps = document.getElementById('metric-step-count');
    const elAgents = document.getElementById('metric-agents-involved');
    const elLatency = document.getElementById('metric-total-latency');

    if (elSteps) elSteps.innerText = stepsCount;
    if (elAgents) elAgents.innerText = agentsInvolved;
    if (elLatency) elLatency.innerText = `${totalLatency}ms`;
  },

  renderResultDashboard() {
    const container = document.getElementById('result-content-container');
    const res = this.state.currentRunResult;
    if (!container || !res) return;

    const llmBanner = res.llm_response
      ? `<div style="background:#f0fdf4; border:1px solid #bbf7d0; border-radius:var(--radius-md); padding:0.85rem; margin-bottom:0.9rem; font-size:0.85rem;">
           <strong class="inline-icon-heading">${ICON_SVG('message-square')} BYO LLM 自然语言回复：</strong>
           <p style="margin-top:0.3rem; white-space:pre-wrap;">${this.escapeHtml(res.llm_response)}</p>
         </div>`
      : '';

    if (res.scenario === 'compare-price') {
      const best = res.best_quote;
      const bestLanded = best ? (best.landed_total ?? best.total) : 0;
      const bestShip = best ? (best.shipping_fee ?? 0) : 0;
      const quotes = res.all_quotes || [];
      const savingsBadge = res.savings_cny > 0
        ? `<span class="badge badge-success" style="margin-top:0.35rem;">比最高到手价省 ¥${res.savings_cny}${res.shipping_saved_cny > 0 ? `（含运费省 ¥${res.shipping_saved_cny}）` : ''}</span>`
        : '';

      const rows = quotes.map(q => {
        const landed = q.landed_total ?? q.total;
        const ship = q.shipping_fee ?? 0;
        const isBest = best && q.merchant_id === best.merchant_id && q.in_stock !== false && !q.anomaly_flag;
        const rowClass = q.anomaly_flag ? 'anomaly-row' : (isBest ? 'best-row' : (q.in_stock === false ? 'oos-row' : ''));
        const statusCell = q.anomaly_flag
          ? `<span class="badge badge-danger" title="${this.escapeHtml(q.anomaly_reason || '')}">异常隔离</span>`
          : (q.in_stock === false
              ? `<span class="badge badge-danger">库存不足 (${q.stock_qty ?? 0})</span>`
              : (isBest
                  ? `<span class="badge badge-success">${q.backup_failover ? '替补最优价' : '最优到手价'}</span>`
                  : (q.backup_failover
                      ? `<span class="badge badge-warning">冷启动替补</span>`
                      : (q.recovered_from_half_open
                          ? `<span class="badge badge-warning">半开恢复</span>`
                          : `<span class="mono-meta">现货 (${q.stock_qty ?? '—'})</span>`))));
        return `
          <tr class="${rowClass}">
            <td>
              <strong>${this.escapeHtml(q.merchant)}</strong>
              <br><small class="mono-meta">${this.escapeHtml(q.merchant_id)} · ${this.escapeHtml(q.source_site || 'local')}</small>
            </td>
            <td class="tabular">¥${q.unit_price} &times; ${q.quantity}</td>
            <td class="tabular">${ship === 0 ? '包邮' : `+¥${ship}`}</td>
            <td class="tabular"><strong>¥${landed}</strong></td>
            <td>${statusCell}</td>
          </tr>
        `;
      }).join('');

      const outlierCount = (res.peer_outliers || []).length;
      const schemaRejCount = (res.schema_rejections || []).length;
      const forgedRejCount = (res.forged_receipt_rejections || []).length;
      const failoverCount = (res.backup_failovers || []).length;
      const refSrcMap = {
        live_peer_median: '同行中位价',
        historical_item_prior: '历史清洁基准',
        verified_catalog_prior: '已验真目录基准',
      };
      const refLabel = refSrcMap[res.reference_source] || '';
      const guardBanner = (outlierCount || schemaRejCount || forgedRejCount || failoverCount)
        ? `<div class="risk-warning-banner" style="padding:0.65rem 0.85rem; font-size:0.8rem;">
             <strong>安全防线生效：</strong>Schema 拦截 ${schemaRejCount} 次 · 伪造收据拦截 ${forgedRejCount} 次 · 异常报价隔离 ${outlierCount} 家${failoverCount ? ` · 冷启动替补 ${failoverCount} 家` : ''}${refLabel ? `（基准：${refLabel}）` : ''}。
           </div>`
        : '';

      const receiptStrip = best && best.quote_id
        ? `<div class="quote-receipt-strip">
             <span class="inline-icon-heading tabular">${ICON_SVG('lock')} 收据 <code>${this.escapeHtml(best.quote_id)}</code></span>
             <button type="button" class="btn btn-outline btn-sm" onclick="app.jumpToVerifyBestQuote()">核验 HMAC 签名</button>
           </div>`
        : '';

      container.innerHTML = `
        ${llmBanner}
        ${guardBanner}
        <div class="best-quote-banner">
          <span class="inline-icon-heading" style="font-size:0.85rem; color:#065f46; font-weight:600;">
            ${ICON_SVG('award')} 最优到手价商家: ${best ? this.escapeHtml(best.merchant) : '无'}
          </span>
          <div class="quote-highlight-price tabular">¥${bestLanded}</div>
          <p class="tabular" style="font-size:0.83rem; color:#047857;">
            ${this.escapeHtml(res.item)} (&times;${res.quantity}) · 商品 ¥${best ? best.total : 0} + ${bestShip === 0 ? '包邮' : `运费 ¥${bestShip}`}
          </p>
          ${savingsBadge}
        </div>
        ${receiptStrip}

        <table class="quote-table">
          <thead>
            <tr>
              <th>商家 / 来源</th>
              <th>单价 &times; 数量</th>
              <th>运费</th>
              <th>到手价</th>
              <th>库存/评估</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      `;
    } else if (res.scenario === 'track-order') {
      const info = res.tracking_info;
      if (!info) {
        container.innerHTML = `${llmBanner}<div class="empty-state">${ICON_SVG('x-circle', 'empty-svg')}<p>${this.escapeHtml(res.error || '无物流追踪结果')}</p></div>`;
        return;
      }

      const timelineHtml = (info.timeline || []).map(tl => `
        <div class="mini-bar-row" style="margin-bottom:0.5rem;">
          <strong style="width:50px; font-family:var(--font-mono);">${this.escapeHtml(tl.time)}</strong>
          <span>${this.escapeHtml(tl.event)}</span>
        </div>
      `).join('');

      container.innerHTML = `
        ${llmBanner}
        <div class="best-quote-banner" style="background:#f0f9ff; border-color:#bae6fd;">
          <span style="font-size:0.85rem; color:#0369a1; font-weight:600;">订单追踪结果: ${this.escapeHtml(info.status_text)}</span>
          <div class="quote-highlight-price" style="color:#0284c7; font-size:1.55rem;">${this.escapeHtml(info.current_location)}</div>
          <p style="font-size:0.85rem; color:#0369a1;">单号: ${this.escapeHtml(info.order_id)} | 承运方: ${this.escapeHtml(info.carrier)}</p>
        </div>

        <div style="background:var(--bg-surface-soft); padding:1rem; border-radius:var(--radius-md); border:1px solid var(--border-color);">
          <h4 style="font-size:0.85rem; font-weight:700; margin-bottom:0.75rem;">物流流转日志</h4>
          ${timelineHtml}
        </div>
      `;
    } else if (res.scenario === 'book-appointment') {
      const appt = res.appointment;
      if (!appt) {
        container.innerHTML = `${llmBanner}<div class="empty-state">${ICON_SVG('x-circle', 'empty-svg')}<p>${this.escapeHtml(res.error || '预约未成功')}</p></div>`;
        return;
      }

      container.innerHTML = `
        ${llmBanner}
        <div class="appointment-pass">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <strong style="color:var(--primary); font-size:1.05rem;">AgentBazaar 数字服务预约凭证</strong>
            <span class="badge badge-success">已确认 CONFIRMED</span>
          </div>

          <div class="pass-code-banner">
            <span style="font-size:0.75rem; color:var(--text-muted); display:block;">智能体验据校验码</span>
            <div class="pass-code">${this.escapeHtml(appt.confirmation_code)}</div>
          </div>

          <div style="display:flex; flex-direction:column; gap:0.4rem; font-size:0.85rem;">
            <div><strong>服务商家:</strong> ${this.escapeHtml(appt.merchant)} (${this.escapeHtml(appt.merchant_id)})</div>
            <div><strong>预约项目:</strong> ${this.escapeHtml(appt.service)}</div>
            <div><strong>服务时段:</strong> ${this.escapeHtml(appt.slot)}</div>
            <div><strong>客户信息:</strong> ${this.escapeHtml(appt.customer_name)} (${this.escapeHtml(appt.contact)})</div>
            <div><strong>服务地址:</strong> ${this.escapeHtml(appt.address)}</div>
          </div>

          <div style="margin-top:0.85rem; padding-top:0.65rem; border-top:1px dashed #d1fae5; font-size:0.75rem; color:#047857;">
            ${this.escapeHtml(appt.instructions)}
          </div>
        </div>
      `;
    }
  },

  // Trust Board & Pure SVG Historical Curves
  async renderTrustBoard() {
    const tbody = document.getElementById('trust-leaderboard-body');
    if (!tbody) return;

    const sorted = [...this.state.agents].sort((a, b) => b.trust_score - a.trust_score);

    tbody.innerHTML = sorted.map((agent, idx) => {
      const bk = agent.trust_breakdown || { verifiable: 30, success_rate: 38, latency: 28 };
      const successRate = agent.calls_total > 0
        ? Math.round((agent.calls_ok / agent.calls_total) * 100)
        : 100;

      let grade = 'A+';
      let gradeClass = 'badge-success';
      if (agent.trust_score < 50) { grade = 'C 风险'; gradeClass = 'badge-danger'; }
      else if (agent.trust_score < 70) { grade = 'B'; gradeClass = 'badge-warning'; }
      else if (agent.trust_score < 85) { grade = 'A'; gradeClass = 'badge-success'; }

      const circuitChip = this.circuitBadgeHtml(agent);
      const backoffMeta = (agent.circuit_state === 'open' && Number(agent.cooldown_remaining_sec || 0) > 0)
        ? `<span class="mono-meta tabular">下次探测 ${Math.ceil(agent.cooldown_remaining_sec)}s</span>`
        : '';

      return `
        <tr>
          <td class="tabular"><strong style="font-size:1.05rem; color:var(--primary);">#${idx + 1}</strong></td>
          <td>
            <div style="display:flex; align-items:center; gap:0.6rem;">
              <span class="agent-avatar-box agent-avatar-sm">${ICON_SVG(this.getAgentIconName(agent))}</span>
              <div>
                <strong>${this.escapeHtml(agent.name)}</strong>
                <br><span class="mono-id">${this.escapeHtml(agent.id)}</span>
                <div class="verify-reason-chip">${this.escapeHtml(this.verifyReasonLabel(agent.verify_reason))}</div>
                ${agent.catalog_digest ? `<span class="digest-chip" title="${this.escapeHtml(agent.catalog_digest)}">${this.escapeHtml(agent.catalog_digest.slice(0, 15))}…</span>` : ''}
                ${agent.digest_change_count > 0 ? `<button type="button" class="digest-change-chip" onclick="app.openAgentDetail('${this.escapeHtml(agent.id)}').then(() => app.toggleDigestHistory(true))">变更 ${agent.digest_change_count} 次</button>` : ''}
              </div>
            </div>
          </td>
          <td>
            <span class="trust-badge tabular ${this.getTrustBadgeClass(agent.trust_score)}">
              ${ICON_SVG('shield')} ${agent.trust_score} 分
            </span>
          </td>
          <td>
            <div class="trust-bars-compact tabular">
              <div class="mini-bar-row">
                <span class="mini-bar-lbl">验真 30:</span>
                <div class="mini-bar-track">
                  <div class="mini-bar-fill fill-green" style="width:${(bk.verifiable / 30) * 100}%;"></div>
                </div>
                <span class="mini-bar-val">${bk.verifiable}</span>
              </div>
              <div class="mini-bar-row">
                <span class="mini-bar-lbl">成功 40:</span>
                <div class="mini-bar-track">
                  <div class="mini-bar-fill fill-blue" style="width:${(bk.success_rate / 40) * 100}%;"></div>
                </div>
                <span class="mini-bar-val">${bk.success_rate}</span>
              </div>
              <div class="mini-bar-row">
                <span class="mini-bar-lbl">延迟 30:</span>
                <div class="mini-bar-track">
                  <div class="mini-bar-fill fill-amber" style="width:${(bk.latency / 30) * 100}%;"></div>
                </div>
                <span class="mini-bar-val">${bk.latency}</span>
              </div>
            </div>
          </td>
          <td class="tabular">
            <strong>${successRate}%</strong>
            <br><span class="mono-meta">${agent.calls_ok} / ${agent.calls_total}</span>
          </td>
          <td class="tabular"><strong class="mono-id">${agent.p50_latency_ms}ms</strong></td>
          <td>
            <div style="display:flex; flex-direction:column; gap:0.25rem; align-items:flex-start;">
              <span class="badge ${gradeClass}">${grade}</span>
              ${circuitChip || '<span class="mono-meta">闭合正常</span>'}
              ${backoffMeta}
            </div>
          </td>
        </tr>
      `;
    }).join('');

    const sel = document.getElementById('trust-chart-agent-select');
    if (sel) {
      const prev = sel.value || '__all__';
      sel.innerHTML = `<option value="__all__">全部智能体综合均值</option>` +
        sorted.map(a => `<option value="${this.escapeHtml(a.id)}">${this.escapeHtml(a.name)} (${this.escapeHtml(a.id)})</option>`).join('');
      if (Array.from(sel.options).some(o => o.value === prev)) {
        sel.value = prev;
      }
    }

    try {
      const res = await this.api('/api/trust-history?limit=15');
      this.state.trustHistories = res.histories || {};
      this.renderTrustHistoryCharts();
    } catch (err) {
      console.error('Failed to load trust history:', err);
    }
    this.loadPricePriors();
  },

  async loadPricePriors() {
    const tbody = document.getElementById('price-priors-body');
    if (!tbody) return;
    try {
      const res = await this.api('/api/price-priors?limit=12');
      const priors = res.priors || [];
      if (!priors.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="small-text" style="text-align:center; padding:1rem;">暂无价格基准数据</td></tr>`;
        return;
      }
      const srcMap = {
        historical_item_prior: { label: '历史清洁基准', cls: 'badge-success' },
        verified_catalog_prior: { label: '已验真目录基准', cls: 'badge-neutral' },
        historical_single: { label: '单样本历史', cls: 'badge-warning' },
      };
      tbody.innerHTML = priors.map(p => {
        const sm = srcMap[p.source] || { label: p.source, cls: 'badge-neutral' };
        return `
          <tr>
            <td><strong>${this.escapeHtml(p.item_display)}</strong></td>
            <td><span class="badge ${sm.cls}">${this.escapeHtml(sm.label)}</span></td>
            <td class="tabular"><strong>¥${p.median_price}</strong></td>
            <td class="tabular"><span class="mono-id">¥${p.safe_low} – ¥${p.safe_high}</span></td>
            <td class="tabular">${p.sample_count} 样本 · ${p.contributors_count} 家商家</td>
          </tr>
        `;
      }).join('');
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="5" class="small-text" style="text-align:center; color:#b91c1c;">加载参考带失败: ${this.escapeHtml(err.message)}</td></tr>`;
    }
  },

  _drawSvgCurve(svgEl, values, minY, maxY, strokeColor, fillColor, statuses = null) {
    if (!svgEl) return;
    if (!values || values.length === 0) {
      svgEl.innerHTML = `<text x="280" y="96" text-anchor="middle" fill="#6b7280" font-size="13">暂无历史调用数据</text>`;
      return;
    }

    const W = 560;
    const H = 190;
    const padL = 44;
    const padR = 20;
    const padT = 24;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const rangeY = Math.max(1, maxY - minY);

    const coords = values.map((val, i) => {
      const x = values.length === 1
        ? padL + plotW / 2
        : padL + (i / (values.length - 1)) * plotW;
      const clamped = Math.max(minY, Math.min(maxY, val));
      const y = padT + plotH - ((clamped - minY) / rangeY) * plotH;
      return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), val, ok: statuses ? statuses[i] : true };
    });

    const linePts = coords.map(p => `${p.x},${p.y}`).join(' ');
    const areaPts = `${coords[0].x},${padT + plotH} ${linePts} ${coords[coords.length - 1].x},${padT + plotH}`;

    const midY = Math.round((minY + maxY) / 2);
    const gridLines = [
      { y: padT, label: maxY },
      { y: padT + plotH / 2, label: midY },
      { y: padT + plotH, label: minY }
    ].map(g => `
      <line x1="${padL}" y1="${g.y}" x2="${W - padR}" y2="${g.y}" stroke="#e5e0d3" stroke-dasharray="3,3" stroke-width="1"/>
      <text x="${padL - 8}" y="${g.y + 4}" text-anchor="end" fill="#6b7280" font-size="11" font-family="ui-monospace, SFMono-Regular, Menlo, monospace">${g.label}</text>
    `).join('');

    // Draw 80-pt safety threshold marker when plotting trust score (0-100)
    let thresholdLine = '';
    if (!statuses && minY === 0 && maxY === 100) {
      const ty = padT + plotH - (0.8 * plotH);
      thresholdLine = `
        <line x1="${padL}" y1="${ty.toFixed(1)}" x2="${W - padR}" y2="${ty.toFixed(1)}" stroke="#10b981" stroke-dasharray="5,4" stroke-width="1.2" opacity="0.7"/>
        <rect x="${(W - padR - 64).toFixed(1)}" y="${(ty + 4).toFixed(1)}" width="62" height="16" rx="4" fill="#f8f6f0" opacity="0.9"/>
        <text x="${W - padR - 4}" y="${(ty + 15).toFixed(1)}" text-anchor="end" fill="#047857" font-size="10" font-family="ui-monospace, SFMono-Regular, Menlo, monospace">安全线 80</text>
      `;
    }

    const showLabelAt = (idx) => {
      if (coords.length <= 8) return true;
      return idx === 0 || idx === coords.length - 1 || idx === Math.round((coords.length - 1) / 2);
    };

    const dots = coords.map((p, idx) => {
      const dotColor = statuses ? (p.ok ? '#10b981' : '#ef4444') : strokeColor;
      return `
        <circle cx="${p.x}" cy="${p.y}" r="4" fill="${dotColor}" stroke="#ffffff" stroke-width="1.6">
          <title>样本 #${idx + 1}: ${p.val}</title>
        </circle>
        ${showLabelAt(idx)
          ? `<text x="${p.x}" y="${H - 8}" text-anchor="middle" fill="#6b7280" font-size="11" font-family="ui-monospace, SFMono-Regular, Menlo, monospace">#${idx + 1}</text>`
          : ''}
      `;
    }).join('');

    svgEl.innerHTML = `
      ${gridLines}
      ${thresholdLine}
      <polygon points="${areaPts}" fill="${fillColor}" opacity="0.18" />
      <polyline fill="none" stroke="${strokeColor}" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" points="${linePts}" />
      ${dots}
    `;
  },

  renderTrustHistoryCharts() {
    const sel = document.getElementById('trust-chart-agent-select');
    const selectedId = sel ? sel.value : '__all__';
    const histories = this.state.trustHistories || {};

    let points = [];
    if (selectedId === '__all__') {
      const lists = Object.values(histories).filter(arr => arr && arr.length > 0);
      const maxLen = lists.reduce((m, arr) => Math.max(m, arr.length), 0);
      for (let i = 0; i < maxLen; i++) {
        const slice = lists.map(arr => arr[Math.min(i, arr.length - 1)]);
        const avgTrust = Math.round(slice.reduce((s, p) => s + p.trust_score, 0) / slice.length);
        const avgLat = Math.round(slice.reduce((s, p) => s + p.latency_ms, 0) / slice.length);
        const allOk = slice.every(p => p.ok);
        points.push({ trust_score: avgTrust, latency_ms: avgLat, ok: allOk });
      }
    } else {
      points = histories[selectedId] || [];
    }

    const trustVals = points.map(p => p.trust_score);
    const latVals = points.map(p => p.latency_ms);
    const statuses = points.map(p => p.ok);

    const maxLat = Math.max(300, ...latVals, 0) + 40;
    this._drawSvgCurve(
      document.getElementById('svg-trust-chart'),
      trustVals,
      0,
      100,
      '#1e4d3a',
      '#10b981'
    );
    this._drawSvgCurve(
      document.getElementById('svg-latency-chart'),
      latVals,
      0,
      maxLat,
      '#d97706',
      '#f59e0b',
      statuses
    );

    const elTrustSum = document.getElementById('chart-trust-summary');
    const elLatSum = document.getElementById('chart-latency-summary');
    if (elTrustSum) {
      elTrustSum.innerText = trustVals.length ? `最新 ${trustVals[trustVals.length - 1]} 分 (${trustVals.length} 次样本)` : '—';
    }
    if (elLatSum) {
      const okCnt = statuses.filter(Boolean).length;
      elLatSum.innerText = latVals.length ? `最新 ${latVals[latVals.length - 1]}ms | 成功 ${okCnt}/${latVals.length}` : '—';
    }
  },

  // Cross-Site Discovery, Partner Demo Generator & Cross-Site Compare
  async generateDemoPartner() {
    const btn = document.getElementById('btn-gen-partner');
    const infoBox = document.getElementById('demo-partner-info');
    if (btn) btn.disabled = true;

    try {
      const data = await this.api('/api/demo-partner', { method: 'POST' });
      this.state.demoPartnerData = data;

      const urlInput = document.getElementById('cross-site-url');
      if (urlInput) urlInput.value = data.partner_url;

      if (infoBox) {
        infoBox.style.display = 'flex';
        infoBox.innerHTML = `
          <div><strong class="inline-icon-heading">${ICON_SVG('check-circle')} 已生成可调用 Partner Site B 演示节点：</strong> <code>${this.escapeHtml(data.token)}</code></div>
          <div><strong>Manifest URL：</strong> <a href="${this.escapeHtml(data.manifest_url)}" target="_blank">${this.escapeHtml(data.manifest_url)}</a></div>
          <div><strong>示例调用 Endpoint：</strong> <code>${this.escapeHtml(data.sample_invoke_url)}</code></div>
          <div style="color:var(--text-muted);">已自动填入下方输入框，可直接点击“抓取并解析 Manifest”或“A+B 跨站联合比价”</div>
        `;
      }
      await this.discoverExternalSite();
    } catch (err) {
      this.showToast(`生成演示端点失败: ${err.message}`, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  },

  async discoverExternalSite() {
    const urlInput = document.getElementById('cross-site-url');
    const container = document.getElementById('cross-site-results');
    const btnCompare = document.getElementById('btn-cross-compare');
    if (!urlInput || !container) return;

    const url = urlInput.value.trim();
    if (!url) {
      this.showToast('请输入目标站点 URL', 'warn');
      return;
    }

    container.innerHTML = `<div class="empty-state">${ICON_SVG('globe', 'empty-svg')}<p>正在检索目标站点的 Open Agentic Web Manifest...</p></div>`;
    document.getElementById('cross-site-invoke-output').style.display = 'none';
    document.getElementById('cross-site-compare-output').style.display = 'none';

    try {
      const data = await this.api(`/api/discover?url=${encodeURIComponent(url)}`);
      this.state.externalSiteData = data;

      if (!data.ok) {
        if (btnCompare) btnCompare.disabled = true;
        container.innerHTML = `
          <div class="empty-state" style="background:#fef2f2; border:1px solid #fecaca; border-radius:var(--radius-md);">
            ${ICON_SVG('x-circle', 'empty-svg')}
            <strong>抓取外部站点 Manifest 失败</strong>
            <p style="color:#b91c1c; font-size:0.85rem; margin-top:0.4rem;">${this.escapeHtml(data.error)}</p>
          </div>
        `;
        return;
      }

      if (btnCompare) btnCompare.disabled = false;

      const sigBadge = data.signature_valid === true
        ? `<span class="badge badge-success">${ICON_SVG('lock')}Manifest 签名已验证</span>`
        : (data.signature_valid === false
            ? `<span class="badge badge-danger">${ICON_SVG('alert-triangle')}Manifest 签名校验不匹配</span>`
            : `<span class="badge badge-neutral">无签名字段</span>`);

      const agentsList = (data.agents || []).map((a, idx) => `
        <div style="background:var(--bg-surface); border:1px solid var(--border-color); border-radius:var(--radius-md); padding:1rem; margin-bottom:0.75rem;">
          <div style="display:flex; justify-content:space-between; align-items:flex-start;">
            <div>
              <strong style="font-size:1rem;">${this.escapeHtml(a.name || a.id)}</strong>
              <span class="mono-id" style="margin-left:0.5rem;">${this.escapeHtml(a.id)}</span>
              <span class="badge badge-neutral" style="margin-left:0.4rem;">来源: ${this.escapeHtml(a.source_site || data.source_site || url)}</span>
              <p style="font-size:0.85rem; color:var(--text-muted); margin-top:0.3rem;">${this.escapeHtml(a.description || '无详细描述')}</p>
            </div>
            <span class="trust-badge tabular ${this.getTrustBadgeClass(a.trust_score || 80)}">${ICON_SVG('shield')} ${this.escapeHtml(a.trust_score || 80)}</span>
          </div>
          <div style="margin-top:0.6rem; display:flex; flex-wrap:wrap; gap:0.35rem;">
            ${(a.capabilities || []).map(c => `<span class="cap-badge">${this.escapeHtml(c)}</span>`).join('')}
          </div>
          <div style="margin-top:0.75rem; display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:0.5rem; border-top:1px solid #f1ede4; padding-top:0.5rem; font-size:0.8rem;">
            <span class="mono-meta">调用端点: ${this.escapeHtml(a.endpoint)}</span>
            <button type="button" class="btn btn-primary btn-sm" onclick="app.invokeDiscoveredAgent(${idx})">
              ${ICON_SVG('zap')} 跨站发起试调用
            </button>
          </div>
        </div>
      `).join('');

      container.innerHTML = `
        <div style="background:#ecfdf5; border:1px solid #a7f3d0; border-radius:var(--radius-md); padding:1.25rem; margin-bottom:1.25rem;">
          <div style="display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:0.5rem;">
            <h3 class="inline-icon-heading" style="color:#065f46; font-size:1.05rem;">${ICON_SVG('check-circle')} 成功发现 Open Agentic Web 节点</h3>
            <div style="display:flex; gap:0.4rem; align-items:center;">
              ${sigBadge}
              <span class="badge badge-success">网络规范: ${this.escapeHtml(data.network)} / v${this.escapeHtml(data.version)}</span>
            </div>
          </div>
          <p style="font-size:0.85rem; color:#047857; margin-top:0.4rem;">
            站点: <strong>${this.escapeHtml(data.name)}</strong> (来源: <code>${this.escapeHtml(data.source_site || url)}</code>) | 已检索到 <strong>${this.escapeHtml(data.agents_count)}</strong> 个可调用智能体门面
          </p>
        </div>

        <div>${agentsList}</div>
      `;
    } catch (err) {
      if (btnCompare) btnCompare.disabled = true;
      container.innerHTML = `<div class="empty-state">${ICON_SVG('x-circle', 'empty-svg')}<p>发现异常: ${this.escapeHtml(err.message)}</p></div>`;
    }
  },

  async invokeDiscoveredAgent(agentIndex) {
    const data = this.state.externalSiteData;
    const outBox = document.getElementById('cross-site-invoke-output');
    if (!data || !data.agents || !data.agents[agentIndex] || !outBox) return;

    const ag = data.agents[agentIndex];
    const allowed = await this.confirmRiskyAgentInvoke(ag);
    if (!allowed) return;

    const cap = (ag.capabilities && ag.capabilities[0]) || 'price.quote';
    let params = { item: '龙井 250g', quantity: 2 };
    if (cap === 'stock.check') params = { item: '龙井 250g' };
    else if (cap === 'order.status') params = { order_id: 'ORD-2026-88992' };
    else if (cap === 'appointment.book') params = { service: '跨站品鉴预约', slot: '明日 15:00' };

    outBox.style.display = 'block';
    outBox.innerHTML = `<div class="empty-state" style="padding:1.5rem;">正在跨站调用 ${this.escapeHtml(ag.endpoint)} ...</div>`;

    try {
      const res = await this.api('/api/cross-invoke', {
        method: 'POST',
        body: JSON.stringify({
          endpoint: ag.endpoint,
          agent_id: ag.id,
          capability: cap,
          params,
          source_site: ag.source_site || data.source_site
        })
      });

      outBox.innerHTML = `
        <div class="invoke-result-area">
          <div class="result-top-meta">
            <div>
              <span class="badge ${res.ok ? 'badge-success' : (res.schema_rejected ? 'badge-danger' : 'badge-warning')}">${res.ok ? '跨站调用成功' : (res.schema_rejected ? 'Schema 校验拦截' : '调用失败')}</span>
              <span class="badge badge-neutral" style="margin-left:0.4rem;">来源站点: ${this.escapeHtml(res.source_site)}</span>
            </div>
            <span class="mono-meta tabular">${this.escapeHtml(ag.id)} (${this.escapeHtml(cap)}) · ${res.latency_ms}ms</span>
          </div>
          <pre class="json-code">${this.escapeHtml(JSON.stringify(res, null, 2))}</pre>
        </div>
      `;
    } catch (err) {
      outBox.innerHTML = `<div class="risk-warning-banner">跨站调用失败: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async runCrossSiteCompare() {
    const extData = this.state.externalSiteData;
    const outBox = document.getElementById('cross-site-compare-output');
    if (!extData || !extData.agents || !outBox) return;

    const extQuotesAgents = extData.agents.filter(a => (a.capabilities || []).includes('price.quote'));
    const localQuoteAgents = this.state.agents.filter(a => (a.capabilities || []).includes('price.quote')).slice(0, 2);

    outBox.style.display = 'block';
    outBox.innerHTML = `<div class="empty-state" style="padding:1.5rem;">正在发起 Site A + Site B 跨站并行比价 (龙井 250g &times;2)...</div>`;

    const queryParams = { item: '龙井 250g', quantity: 2 };
    const tasks = [
      ...localQuoteAgents.map(a =>
        this.api(`/api/agents/${a.id}/invoke`, {
          method: 'POST',
          body: JSON.stringify({ capability: 'price.quote', params: queryParams })
        }).then(r => ({ ...r, source_site: `Site A (${window.location.host})` }))
      ),
      ...extQuotesAgents.map(a =>
        this.api('/api/cross-invoke', {
          method: 'POST',
          body: JSON.stringify({
            endpoint: a.endpoint,
            agent_id: a.id,
            capability: 'price.quote',
            params: queryParams,
            source_site: `Site B (${a.source_site || extData.source_site})`
          })
        })
      )
    ];

    try {
      const results = await Promise.all(tasks);
      const validQuotes = results
        .filter(r => r.ok && r.result && typeof r.result.total === 'number')
        .map(r => {
          const ship = typeof r.result.shipping_fee === 'number'
            ? r.result.shipping_fee
            : (r.result.total >= 99 ? 0 : 8);
          return {
            merchant: r.result.merchant || r.agent_id,
            agent_id: r.agent_id,
            source_site: r.source_site || r.result.source_site || 'external',
            unit_price: r.result.unit_price,
            shipping_fee: ship,
            landed_total: r.result.landed_total ?? (r.result.total + ship),
            latency_ms: r.latency_ms
          };
        })
        .sort((a, b) => a.landed_total - b.landed_total);

      const best = validQuotes[0];
      const rows = validQuotes.map((q, idx) => `
        <tr class="${idx === 0 ? 'best-row' : ''}">
          <td><strong>${this.escapeHtml(q.merchant)}</strong><br><span class="mono-meta">${this.escapeHtml(q.agent_id)}</span></td>
          <td><span class="badge ${q.source_site.startsWith('Site B') ? 'badge-warning' : 'badge-success'}">${this.escapeHtml(q.source_site)}</span></td>
          <td class="tabular">¥${q.unit_price}</td>
          <td class="tabular">${q.shipping_fee === 0 ? '包邮' : `+¥${q.shipping_fee}`}</td>
          <td class="tabular"><strong>¥${q.landed_total}</strong></td>
          <td class="tabular">${q.latency_ms}ms</td>
        </tr>
      `).join('');

      outBox.innerHTML = `
        <div class="panel-card" style="background:#f8f6f0;">
          <div style="display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.75rem;">
            <strong class="inline-icon-heading">${ICON_SVG('refresh')} A 站 + B 站跨站联合比价结果（商品：龙井 250g &times; 2）</strong>
            ${best ? `<span class="badge badge-success tabular">最低到手价 ¥${best.landed_total} 来自 ${this.escapeHtml(best.source_site)}</span>` : ''}
          </div>
          <table class="quote-table">
            <thead>
              <tr><th>商家智能体</th><th>来源站点</th><th>单价</th><th>运费</th><th>到手价</th><th>耗时</th></tr>
            </thead>
            <tbody>${rows || '<tr><td colspan="6">未获取到有效跨站报价</td></tr>'}</tbody>
          </table>
        </div>
      `;
    } catch (err) {
      outBox.innerHTML = `<div class="risk-warning-banner">跨站比价失败: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  // Settings & BYO LLM
  loadLLMSettings() {
    const base = localStorage.getItem('agentbazaar_llm_base') || '';
    const key = localStorage.getItem('agentbazaar_llm_key') || '';
    const model = localStorage.getItem('agentbazaar_llm_model') || 'gpt-4o-mini';

    const elBase = document.getElementById('setting-llm-base');
    const elKey = document.getElementById('setting-llm-key');
    const elModel = document.getElementById('setting-llm-model');
    const elMode = document.getElementById('metric-engine-mode');

    if (elBase) elBase.value = base;
    if (elKey) elKey.value = key;
    if (elModel) elModel.value = model;

    if (elMode) {
      elMode.innerText = key ? `BYO (${model})` : '本地规则';
    }
  },

  saveLLMSettings() {
    const base = document.getElementById('setting-llm-base')?.value.trim() || '';
    const key = document.getElementById('setting-llm-key')?.value.trim() || '';
    const model = document.getElementById('setting-llm-model')?.value.trim() || 'gpt-4o-mini';

    localStorage.setItem('agentbazaar_llm_base', base);
    localStorage.setItem('agentbazaar_llm_key', key);
    localStorage.setItem('agentbazaar_llm_model', model);

    const tip = document.getElementById('setting-saved-tip');
    if (tip) {
      tip.style.display = 'inline';
      setTimeout(() => { tip.style.display = 'none'; }, 2500);
    }
    this.loadLLMSettings();
  },

  clearLLMSettings() {
    localStorage.removeItem('agentbazaar_llm_base');
    localStorage.removeItem('agentbazaar_llm_key');
    localStorage.removeItem('agentbazaar_llm_model');

    const elBase = document.getElementById('setting-llm-base');
    const elKey = document.getElementById('setting-llm-key');
    if (elBase) elBase.value = '';
    if (elKey) elKey.value = '';

    this.loadLLMSettings();
    this.showToast('已清除浏览器本地的大模型 API Key');
  },

  async exportManifestDownload() {
    try {
      const data = await this.api('/.well-known/agent-network.json');
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'agent-network.json';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      this.showToast(`导出 Manifest 失败: ${err.message}`, 'error');
    }
  },

  openExportManifest() {
    window.open('/.well-known/agent-network.json', '_blank');
  },

  // Recent Runs Audit Ledger & Replay
  async loadRecentRuns() {
    const tbody = document.getElementById('recent-runs-body');
    if (!tbody) return;
    try {
      const res = await this.api('/api/runs?limit=10');
      const runs = res.runs || [];
      if (runs.length === 0) {
        tbody.innerHTML = `<tr><td colspan="6" class="small-text" style="text-align:center; padding:1.25rem;">暂无后端协作记录；可通过 REST API <code>POST /api/runs</code> 或运行演示任务后在此回放证据。</td></tr>`;
        return;
      }
      const refShort = {
        live_peer_median: '同行中位',
        historical_item_prior: '历史基准',
        verified_catalog_prior: '目录基准',
      };
      tbody.innerHTML = runs.map(r => {
        const ts = r.created_at ? new Date(r.created_at).toLocaleString('zh-CN', { hour12: false }) : '—';
        const rTag = refShort[r.reference_source] || '';
        return `
          <tr>
            <td><code class="mono-id">${this.escapeHtml(r.run_id)}</code><br><span class="mono-meta">${this.escapeHtml(ts)}</span></td>
            <td><span class="cap-badge">${this.escapeHtml(r.scenario)}</span></td>
            <td class="tabular"><span class="badge ${r.status === 'completed' ? 'badge-success' : 'badge-warning'}">${this.escapeHtml(r.status)}</span> · ${r.steps_count} 步</td>
            <td class="tabular">熔断 ${r.blocked_count} · 拒收 ${r.schema_rejection_count} · 伪签 ${r.forged_receipt_count || 0} · 隔离 ${r.outlier_count} · 替补 ${r.backup_failover_count || 0} · 恢复 ${r.recovered_count}</td>
            <td>${r.quote_receipt_id ? `<code class="mono-id">${this.escapeHtml(r.quote_receipt_id)}</code>` : '<span class="mono-meta">—</span>'}${rTag ? `<br><span class="mono-meta">${this.escapeHtml(rTag)}</span>` : ''}</td>
            <td><button type="button" class="btn btn-outline btn-sm" onclick="app.replayRun('${this.escapeHtml(r.run_id)}')">回放</button></td>
          </tr>
        `;
      }).join('');
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="small-text" style="text-align:center; color:#b91c1c;">加载账本失败: ${this.escapeHtml(err.message)}</td></tr>`;
    }
  },

  async replayRun(runId) {
    try {
      const run = await this.api(`/api/runs/${encodeURIComponent(runId)}`);
      this.state.runSteps = run.steps || [];
      this.state.currentRunResult = run.result || null;
      if (run.result?.best_quote?.quote_signature) {
        this.state.latestBestQuote = run.result.best_quote;
      }
      const list = document.getElementById('timeline-list');
      if (list) list.innerHTML = '';
      this.state.runSteps.forEach((s, idx) => this.appendTimelineStep(s, idx + 1));
      this.updateMetrics();
      const badge = document.getElementById('result-status-badge');
      if (badge) badge.style.display = 'inline-flex';
      this.renderResultDashboard();
      this.showToast(`已回放运行证据 ${runId}（${this.state.runSteps.length} 步）`, 'ok');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (err) {
      this.showToast(`回放失败: ${err.message}`, 'error');
    }
  },

  // Quote Receipt Verifier Helpers
  jumpToVerifyBestQuote() {
    this.switchTab('cross-site');
    this.fillLatestQuoteReceipt(false);
    this.verifyPastedQuoteReceipt();
  },

  async fillLatestQuoteReceipt(tamper = false) {
    const input = document.getElementById('quote-verify-input');
    if (!input) return;
    let q = this.state.latestBestQuote;
    if (!q) {
      try {
        const res = await this.api('/api/agents/shop-tea-001/invoke', {
          method: 'POST',
          body: JSON.stringify({ capability: 'price.quote', params: { item: '龙井 250g', quantity: 2 } })
        });
        if (res.ok && res.result) {
          q = res.result;
          this.state.latestBestQuote = q;
        }
      } catch (err) {
        this.showToast(`获取样本报价失败: ${err.message}`, 'error');
        return;
      }
    }
    if (!q) return;
    const copy = { ...q };
    if (tamper) {
      copy.unit_price = 1;
      copy.total = copy.quantity || 1;
      copy.landed_total = copy.total;
    }
    input.value = JSON.stringify(copy, null, 2);
  },

  async verifyPastedQuoteReceipt() {
    const input = document.getElementById('quote-verify-input');
    const out = document.getElementById('quote-verify-result');
    if (!input || !out) return;
    let parsed;
    try {
      parsed = JSON.parse(input.value.trim());
    } catch (e) {
      out.style.display = 'inline-flex';
      out.innerHTML = `<span class="badge badge-danger">JSON 解析失败</span><span>${this.escapeHtml(e.message)}</span>`;
      return;
    }
    try {
      const res = await this.api('/api/quotes/verify', {
        method: 'POST',
        body: JSON.stringify({ quote: parsed })
      });
      out.style.display = 'inline-flex';
      const labels = {
        verified_valid_receipt: '签名一致且在有效期内',
        signature_mismatch_tampered: '签名不匹配：金额或字段已被篡改',
        quote_expired: '签名有效但收据已过期',
        missing_signature_or_quote_id: '缺少 quote_id 或 hmac-sha256 签名字段',
      };
      const cls = res.valid ? 'badge-success' : 'badge-danger';
      const icon = res.valid ? ICON_SVG('check-circle') : ICON_SVG('alert-triangle');
      out.innerHTML = `<span class="badge ${cls}">${icon}${res.valid ? '验真通过' : '核验未通过'}</span><span>${this.escapeHtml(labels[res.reason] || res.reason)}${res.quote_id ? ` (${this.escapeHtml(res.quote_id)})` : ''}</span>`;
    } catch (err) {
      out.style.display = 'inline-flex';
      out.innerHTML = `<span class="badge badge-danger">请求失败</span><span>${this.escapeHtml(err.message)}</span>`;
    }
  },

  // Merchant Embed Snippet
  renderMerchantEmbedSnippet() {
    const el = document.getElementById('merchant-embed-code');
    if (!el) return;
    const origin = window.location.origin.startsWith('http') ? window.location.origin : 'http://localhost:8000';
    el.textContent =
`<!-- 贴入商家网站 <head>，向开放智能体网络声明能力清单 -->
<link rel="agent-network" type="application/json" href="${origin}/.well-known/agent-network.json">

# 外部智能体自检命令：
curl -s ${origin}/.well-known/agent-network.json | python3 -m json.tool`;
  },

  async copyEmbedSnippet() {
    const el = document.getElementById('merchant-embed-code');
    if (!el) return;
    try {
      await navigator.clipboard.writeText(el.textContent || '');
      this.showToast('已复制接入片段到剪贴板', 'ok');
    } catch {
      this.showToast('请手动选中上方代码复制', 'warn');
    }
  },

  async resetDemoData() {
    if (!confirm('确定要重置数据库吗？所有新增的测试记录将被清除，并恢复至 6 个初始种子智能体。')) {
      return;
    }

    try {
      await this.api('/api/reset', { method: 'POST' });
      await this.fetchAgents();
      this.switchTab('market');
      this.showToast('演示数据库已重置为干净种子数据');
    } catch (err) {
      this.showToast(`重置失败: ${err.message}`, 'error');
    }
  }
};

document.addEventListener('DOMContentLoaded', () => {
  app.init();
});
