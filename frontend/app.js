const state = {
  token: localStorage.getItem('smartlead_token') || '',
  username: localStorage.getItem('smartlead_user') || '',
  view: 'overview',
  catFilter: 'All',
  fuTab: 'Hot',
  leads: [],
  summary: null,
  selectedLeadId: null,
  selectedLead: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function showToast(msg, isError = false) {
  const el = $('toast');
  el.textContent = msg;
  el.className = isError ? 'toast error' : 'toast';
  setTimeout(() => el.classList.add('hidden'), 3200);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers['Authorization'] = `Bearer ${state.token}`;
  if (options.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';

  const res = await fetch(path, { ...options, headers });
  if (res.status === 401 && path !== '/api/auth/login') {
    logout();
    throw new Error('Session expired. Please sign in again.');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function catBadge(cat) {
  const c = (cat || 'Cold').toLowerCase();
  if (c === 'hot') return '<span class="badge b-hot">🔥 Hot</span>';
  if (c === 'warm') return '<span class="badge b-warm">🌤️ Warm</span>';
  return '<span class="badge b-cold">❄️ Cold</span>';
}

function sentBadge(s) {
  if (s === 'positive') return '<span class="badge b-pos">Positive</span>';
  if (s === 'negative') return '<span class="badge b-neg">Negative</span>';
  return '<span class="badge b-neu">Neutral</span>';
}

function stageBadge(stage) {
  const map = { Converted: 'b-pos', Negotiating: 'b-warm', Lost: 'b-neg', Interested: 'b-cold' };
  return `<span class="badge ${map[stage] || 'b-neu'}">${escapeHtml(stage || 'New')}</span>`;
}

function kwChips(kws) {
  if (!kws || !kws.length) return '';
  return `<div class="kw-row">${kws.slice(0, 6).map((k) => `<span class="kw-chip">#${escapeHtml(k)}</span>`).join('')}</div>`;
}

function fmtTime(iso) {
  if (!iso) return '—';
  return String(iso).slice(0, 16).replace('T', ' ');
}

function fmtDayLabel(iso) {
  if (!iso) return 'Timeline';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
  return d.toLocaleDateString(undefined, { day: '2-digit', month: 'short', year: 'numeric' });
}

function sourceBadge(src, dir) {
  if (src === 'smb_echo') {
    return '<span class="msg-src-pill echo">WhatsApp Business App Echo</span>';
  }
  if (src === 'smb_history') {
    return `<span class="msg-src-pill history">Synced History (${dir === 'outbound' ? 'Owner' : 'Customer'})</span>`;
  }
  if (src === 'whatsapp_export') {
    return '<span class="msg-src-pill history">.txt Export</span>';
  }
  if (src === 'manual') {
    return '<span class="msg-src-pill">Manual Entry</span>';
  }
  return '<span class="msg-src-pill">WhatsApp Cloud</span>';
}

function toDatetimeLocal(iso) {
  if (!iso) return '';
  const s = String(iso).trim();
  const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(s);
  const d = new Date(hasTz ? s : `${s}Z`);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function setAuthUI(loggedIn) {
  $('loginView').classList.toggle('hidden', loggedIn);
  $('appView').classList.toggle('hidden', !loggedIn);
  if (loggedIn) {
    $('signedUser').textContent = state.username || 'owner';
    loadAll();
  }
}

function logout() {
  state.token = '';
  state.username = '';
  localStorage.removeItem('smartlead_token');
  localStorage.removeItem('smartlead_user');
  setAuthUI(false);
}

function switchView(viewName) {
  state.view = viewName;
  ['overview', 'detail', 'followups', 'webhook'].forEach((v) => {
    $(`view-${v}`).classList.toggle('hidden', v !== viewName);
  });
  document.querySelectorAll('.nav-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.view === viewName || (viewName === 'detail' && btn.dataset.view === 'overview'));
  });
  if (viewName === 'webhook') loadMetaStatus();
  if (viewName === 'followups') renderFollowups();
}

async function loadAll() {
  try {
    const params = new URLSearchParams();
    if (state.catFilter !== 'All') params.set('category', state.catFilter);
    const stFilter = $('stageFilter').value;
    if (stFilter) params.set('stage', stFilter);
    const q = $('searchInput').value.trim();
    if (q) params.set('search', q);

    const [summary, leads] = await Promise.all([
      api('/api/dashboard/summary'),
      api(`/api/leads?${params.toString()}`),
    ]);
    state.summary = summary;
    state.leads = leads;
    renderSummary();
    renderLeadsGrid();
    if (state.view === 'followups') renderFollowups();
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderSummary() {
  const s = state.summary;
  if (!s) return;
  const hot = s.categories?.Hot || 0;
  const warm = s.categories?.Warm || 0;
  const cold = s.categories?.Cold || 0;
  const other = warm + cold;

  $('kpiGrid').innerHTML = `
    <div class="kpi-card" style="--accent:var(--amber);">
      <div class="kpi-label">Total Leads</div>
      <div class="kpi-val">${s.total_leads}</div>
      <div class="kpi-hint">${s.total_messages} messages · ${s.total_remarks} remarks</div>
    </div>
    <div class="kpi-card" style="--accent:var(--hot);">
      <div class="kpi-label">Hot Leads</div>
      <div class="kpi-val">${hot}</div>
      <div class="kpi-hint">Immediate / quote buyers</div>
    </div>
    <div class="kpi-card" style="--accent:var(--cold);">
      <div class="kpi-label">Warm &amp; Cold</div>
      <div class="kpi-val">${other}</div>
      <div class="kpi-hint">${warm} Warm · ${cold} Cold</div>
    </div>
    <div class="kpi-card" style="--accent:var(--green);">
      <div class="kpi-label">Follow-Ups Due</div>
      <div class="kpi-val">${s.follow_ups_due || 0}</div>
      <div class="kpi-hint">Pending / overdue outreach</div>
    </div>
  `;

  // Donut SVG
  const total = Math.max(1, hot + warm + cold);
  const r = 54;
  const c = 2 * Math.PI * r;
  const segHot = (hot / total) * c;
  const segWarm = (warm / total) * c;
  const segCold = (cold / total) * c;

  $('donutBox').innerHTML = `
    <svg width="144" height="144" viewBox="0 0 144 144">
      <circle cx="72" cy="72" r="${r}" fill="none" stroke="rgba(148,163,184,0.12)" stroke-width="18" />
      <circle cx="72" cy="72" r="${r}" fill="none" stroke="#fb7185" stroke-width="18"
        stroke-dasharray="${segHot} ${c}" transform="rotate(-90 72 72)" />
      <circle cx="72" cy="72" r="${r}" fill="none" stroke="#fbbf24" stroke-width="18"
        stroke-dasharray="${segWarm} ${c}" stroke-dashoffset="${-segHot}" transform="rotate(-90 72 72)" />
      <circle cx="72" cy="72" r="${r}" fill="none" stroke="#38bdf8" stroke-width="18"
        stroke-dasharray="${segCold} ${c}" stroke-dashoffset="${-(segHot + segWarm)}" transform="rotate(-90 72 72)" />
      <text x="72" y="70" text-anchor="middle" fill="#f8fafc" font-size="22" font-weight="800">${s.total_leads}</text>
      <text x="72" y="88" text-anchor="middle" fill="#94a3b8" font-size="11">LEADS</text>
    </svg>
    <div style="display:flex;flex-direction:column;gap:8px;font-size:0.86rem;">
      <div>${catBadge('Hot')} <strong>${hot}</strong> <span style="color:var(--muted);">Priority</span></div>
      <div>${catBadge('Warm')} <strong>${warm}</strong> <span style="color:var(--muted);">Regular</span></div>
      <div>${catBadge('Cold')} <strong>${cold}</strong> <span style="color:var(--muted);">Nurturing</span></div>
    </div>
  `;

  // Funnel bars
  const stageList = ['New', 'Interested', 'Negotiating', 'Converted', 'Lost'];
  const maxStage = Math.max(1, ...stageList.map((st) => s.stages?.[st] || 0));
  const colors = { New: '#94a3b8', Interested: '#38bdf8', Negotiating: '#fbbf24', Converted: '#34d399', Lost: '#f87171' };
  $('funnelBox').innerHTML = stageList.map((st) => {
    const val = s.stages?.[st] || 0;
    const pct = Math.round((val / maxStage) * 100);
    return `
      <div class="funnel-row">
        <span>${escapeHtml(st)}</span>
        <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:${colors[st]};"></div></div>
        <strong class="mono" style="text-align:right;">${val}</strong>
      </div>
    `;
  }).join('');

  $('sentimentRow').innerHTML = `
    <span class="badge b-pos">Positive: ${s.sentiments?.positive || 0}</span>
    <span class="badge b-neu">Neutral: ${s.sentiments?.neutral || 0}</span>
    <span class="badge b-neg">Negative: ${s.sentiments?.negative || 0}</span>
  `;

  const topKws = (s.top_keywords || []).slice(0, 4).map((k) => `#${k.keyword}`).join(' ');
  $('topKeywordsHint').textContent = topKws || 'No keywords yet';
}

function leadCardHtml(l) {
  const replyLine = l.last_manual_reply
    ? `<div style="margin-top:6px;font-size:0.78rem;color:var(--green);"><strong>Your reply:</strong> ${escapeHtml(l.last_manual_reply.slice(0, 90))}</div>`
    : '';
  return `
    <div class="lead-card" data-lead-id="${l.id}">
      <div class="lead-top">
        <div>
          <div class="lead-name">${escapeHtml(l.name || l.phone)}</div>
          <div class="lead-phone">${escapeHtml(l.phone)}</div>
        </div>
        <div class="badge-row">${catBadge(l.category)} ${stageBadge(l.stage)}</div>
      </div>
      <div class="lead-snippet">${escapeHtml(l.insight_summary || l.last_message || l.ai_summary || 'No messages yet.')}</div>
      ${replyLine}
      ${kwChips(l.keywords)}
      <div class="lead-footer">
        <span>${sentBadge(l.sentiment)} · ${escapeHtml((l.urgency || 'low').toUpperCase())} · ${escapeHtml(l.intent)}</span>
        <span>💬 ${l.message_count} · 📝 ${l.remark_count}</span>
      </div>
    </div>
  `;
}

function renderLeadsGrid() {
  $('leadCountLabel').textContent = `${state.leads.length} lead(s)`;
  if (!state.leads.length) {
    $('leadsGrid').innerHTML = '<div style="color:var(--muted);padding:12px;">No leads match the selected filters. Capture a test message or connect Meta webhooks.</div>';
    return;
  }
  $('leadsGrid').innerHTML = state.leads.map(leadCardHtml).join('');
  $('leadsGrid').querySelectorAll('.lead-card').forEach((card) => {
    card.addEventListener('click', () => openLeadDetail(Number(card.dataset.leadId)));
  });
}

async function openLeadDetail(leadId) {
  try {
    const lead = await api(`/api/leads/${leadId}`);
    state.selectedLeadId = leadId;
    state.selectedLead = lead;
    renderDetail();
    switchView('detail');
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderDetail() {
  const l = state.selectedLead;
  if (!l) return;

  $('detailTitle').textContent = l.name || l.phone;
  $('detailSubtitle').textContent = `${l.phone} · source: ${l.source} · follow-up: ${l.follow_up_status}`;
  $('detailBadges').innerHTML = `${catBadge(l.category)} ${stageBadge(l.stage)} ${sentBadge(l.sentiment)}`;

  const msgs = l.messages || [];
  if (!msgs.length) {
    $('chatBox').innerHTML = '<div style="color:var(--muted);">No messages captured yet.</div>';
  } else {
    let lastDay = '';
    const htmlChunks = [];
    msgs.forEach((m) => {
      const dayLbl = fmtDayLabel(m.timestamp);
      if (dayLbl !== lastDay) {
        htmlChunks.push(`<div class="timeline-day-sep"><span>${escapeHtml(dayLbl)}</span></div>`);
        lastDay = dayLbl;
      }
      const who = m.direction === 'outbound' ? 'Owner · Manual Reply' : 'Customer';
      htmlChunks.push(`
        <div class="msg-row ${m.direction === 'outbound' ? 'out' : 'in'}">
          <div class="bubble ${m.direction === 'outbound' ? 'out' : 'in'}">
            <div>${escapeHtml(m.body)}</div>
            <div class="bubble-meta">
              <span>${who} · ${fmtTime(m.timestamp)}</span>
              ${sourceBadge(m.source, m.direction)}
            </div>
          </div>
        </div>
      `);
    });
    $('chatBox').innerHTML = htmlChunks.join('');
  }
  $('chatBox').scrollTop = $('chatBox').scrollHeight;

  $('aiInsightsBox').innerHTML = `
    <div><strong>Classification:</strong> ${catBadge(l.category)}</div>
    <div><strong>Urgency:</strong> <span class="badge b-amber">${escapeHtml((l.urgency || 'low').toUpperCase())}</span></div>
    <div><strong>Detected Intent:</strong> <code class="mono">${escapeHtml(l.intent)}</code></div>
    <div><strong>Sentiment:</strong> ${sentBadge(l.sentiment)}</div>
    <div><strong>Product Interest:</strong> ${escapeHtml(l.product_interest || 'Not specified')}</div>
    <div><strong>Marketing Insight:</strong> ${escapeHtml(l.insight_summary || l.ai_summary || 'Awaiting inbound message analysis.')}</div>
    ${l.last_manual_reply ? `<div><strong>Your Last Reply:</strong> ${escapeHtml(l.last_manual_reply)}</div>` : ''}
    ${kwChips(l.keywords)}
  `;

  $('editName').value = l.name || '';
  $('editCategory').value = l.category || 'Cold';
  $('editStage').value = l.stage || 'New';
  $('editFuStatus').value = l.follow_up_status || 'pending';
  $('editAssigned').value = l.assigned_to || '';
  $('editNextFu').value = toDatetimeLocal(l.next_follow_up);
  $('editInterest').value = l.product_interest || '';

  renderRemarks(l.remarks || []);
}

function renderRemarks(remarks) {
  const box = $('remarksList');
  if (!remarks.length) {
    box.innerHTML = '<div style="color:var(--muted);font-size:0.83rem;">No owner remarks yet. Add one above.</div>';
    return;
  }
  box.innerHTML = remarks.map((r) => `
    <div class="remark-item" data-remark-id="${r.id}">
      <div class="remark-head">
        <span><strong>${escapeHtml(r.author)}</strong> · ${fmtTime(r.updated_at || r.created_at)}</span>
        <div style="display:flex;gap:6px;">
          <button type="button" class="btn btn-sm edit-remark-btn">Edit</button>
          <button type="button" class="btn btn-sm btn-danger del-remark-btn">Delete</button>
        </div>
      </div>
      <div class="remark-text">${escapeHtml(r.text)}</div>
      <div class="remark-edit-wrap hidden" style="margin-top:8px;">
        <textarea class="remark-edit-input" rows="2">${escapeHtml(r.text)}</textarea>
        <div style="display:flex;gap:6px;margin-top:6px;">
          <button type="button" class="btn btn-primary btn-sm save-remark-btn">Save</button>
          <button type="button" class="btn btn-sm cancel-remark-btn">Cancel</button>
        </div>
      </div>
    </div>
  `).join('');

  box.querySelectorAll('.remark-item').forEach((item) => {
    const rid = Number(item.dataset.remarkId);
    const textEl = item.querySelector('.remark-text');
    const editWrap = item.querySelector('.remark-edit-wrap');
    item.querySelector('.edit-remark-btn').addEventListener('click', () => {
      textEl.classList.add('hidden');
      editWrap.classList.remove('hidden');
    });
    item.querySelector('.cancel-remark-btn').addEventListener('click', () => {
      editWrap.classList.add('hidden');
      textEl.classList.remove('hidden');
    });
    item.querySelector('.save-remark-btn').addEventListener('click', async () => {
      const updatedText = item.querySelector('.remark-edit-input').value.trim();
      if (!updatedText) return;
      try {
        await api(`/api/leads/${state.selectedLeadId}/remarks/${rid}`, {
          method: 'PATCH',
          body: JSON.stringify({ text: updatedText }),
        });
        showToast('Remark updated');
        await openLeadDetail(state.selectedLeadId);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    item.querySelector('.del-remark-btn').addEventListener('click', async () => {
      try {
        await api(`/api/leads/${state.selectedLeadId}/remarks/${rid}`, { method: 'DELETE' });
        showToast('Remark deleted');
        await openLeadDetail(state.selectedLeadId);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

function renderFollowups() {
  const list = state.leads.filter(
    (l) => l.category === state.fuTab && !['Converted', 'Lost'].includes(l.stage)
  );
  if (!list.length) {
    $('followupsGrid').innerHTML = `<div style="color:var(--muted);">No open ${state.fuTab} follow-ups.</div>`;
    return;
  }
  $('followupsGrid').innerHTML = list.map((l) => `
    <div class="lead-card" data-lead-id="${l.id}">
      <div class="lead-top">
        <div>
          <div class="lead-name">${escapeHtml(l.name || l.phone)}</div>
          <div class="lead-phone">${escapeHtml(l.phone)}</div>
        </div>
        ${catBadge(l.category)}
      </div>
      <div class="lead-snippet">
        <strong>Stage:</strong> ${escapeHtml(l.stage)} · <strong>Status:</strong> ${escapeHtml(l.follow_up_status)}<br/>
        <strong>Due:</strong> ${fmtTime(l.next_follow_up)}
      </div>
      <div class="lead-footer">
        <button type="button" class="btn btn-sm open-fu-btn">Open Chat</button>
        <button type="button" class="btn btn-primary btn-sm done-fu-btn">Mark Completed</button>
      </div>
    </div>
  `).join('');

  $('followupsGrid').querySelectorAll('.lead-card').forEach((card) => {
    const id = Number(card.dataset.leadId);
    card.querySelector('.open-fu-btn').addEventListener('click', (e) => {
      e.stopPropagation();
      openLeadDetail(id);
    });
    card.querySelector('.done-fu-btn').addEventListener('click', async (e) => {
      e.stopPropagation();
      try {
        await api(`/api/leads/${id}`, {
          method: 'PATCH',
          body: JSON.stringify({ follow_up_status: 'completed' }),
        });
        showToast('Follow-up marked completed');
        await loadAll();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

async function loadMetaStatus() {
  try {
    const [h, coex] = await Promise.all([
      fetch('/health').then((r) => r.json()),
      api('/api/coexistence/status'),
    ]);
    const cb = `${window.location.origin}/webhooks/whatsapp`;
    const c = coex.counts || {};
    const events = (coex.recent_events || []).slice(0, 6);
    const eventsHtml = events.length
      ? events
          .map(
            (ev) =>
              `<div style="font-size:0.78rem;padding:5px 8px;border-radius:8px;background:rgba(15,23,42,0.75);margin-top:5px;">
                <code class="mono">${escapeHtml(ev.field)}</code> · ${escapeHtml(ev.summary)}
                <span style="color:var(--muted);float:right;">${fmtTime(ev.received_at)}</span>
              </div>`
          )
          .join('')
      : '<div style="color:var(--muted);font-size:0.8rem;margin-top:6px;">No webhook events logged yet. Run a Coexistence Sync Test on the right to preview.</div>';

    $('metaStatusBox').innerHTML = `
      <div><strong>Service &amp; DB:</strong> <span class="badge b-pos">${escapeHtml(h.status)} · ${escapeHtml(h.database)}</span> <span class="badge b-amber">Manual Chat Lock: ${coex.manual_chat_only ? 'ON' : 'OFF'}</span></div>
      <div><strong>Meta Callback URL:</strong> <code class="mono">${escapeHtml(cb)}</code></div>
      <div><strong>YCloud Coexistence URL:</strong> <code class="mono">${escapeHtml(window.location.origin + '/webhooks/ycloud')}</code></div>
      <div><strong>Embedded Signup Provider:</strong> <code class="mono">${escapeHtml(coex.embedded_signup_provider || 'meta_tech_provider')}</code></div>
      <div><strong>Business Phone Configured:</strong> ${coex.business_number_configured ? `✅ <code class="mono">${escapeHtml(coex.business_number)}</code>` : '⚠️ Set WHATSAPP_BUSINESS_NUMBER in .env (or partner webhook metadata)'}</div>
      <div><strong>Single-User Lock:</strong> ${coex.single_user_lock_enabled ? `🔒 Active (${escapeHtml(coex.target_lead_phone || coex.target_lead_name || 'Strict')})` : '🌐 Open (Capturing all business chats)'}</div>
      <div><strong>Verify Token / App Secret:</strong> ${coex.verify_token_configured ? '✅ Verify Token' : '⚠️ Missing Verify Token'} · ${coex.app_secret_configured ? '✅ HMAC Signature Enforced' : '⚠️ Optional APP_SECRET'}</div>
      <div><strong>Subscribed Coexistence Fields:</strong> <code class="mono">messages</code>, <code class="mono">smb_message_echoes</code>, <code class="mono">history</code> (optional), <code class="mono">smb_app_state_sync</code></div>
      <div class="mini-metrics">
        <div class="mini-metric"><div class="m-lbl">Cloud Inbound</div><div class="m-val">${c.cloud_inbound || 0}</div></div>
        <div class="mini-metric"><div class="m-lbl">Business App Echoes</div><div class="m-val">${c.smb_echo || 0}</div></div>
        <div class="mini-metric"><div class="m-lbl">Synced History</div><div class="m-val">${c.smb_history || 0}</div></div>
        <div class="mini-metric"><div class="m-lbl">Webhook Events</div><div class="m-val">${c.total_webhook_events || 0}</div></div>
      </div>
      <div style="margin-top:8px;"><strong>Recent Coexistence Events (Deduplicated)</strong>${eventsHtml}</div>
    `;
    if ($('privPhone')) $('privPhone').value = coex.target_lead_phone || '';
    if ($('privName')) $('privName').value = coex.target_lead_name || '';
    if ($('privLock')) $('privLock').checked = Boolean(coex.single_user_lock_enabled);
    if ($('privManual')) $('privManual').checked = Boolean(coex.manual_chat_only);
  } catch (err) {
    showToast(err.message, true);
  }
}

// --- Event Wiring ---
$('loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('loginError').classList.add('hidden');
  try {
    const data = await api('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({
        username: $('loginUser').value.trim(),
        password: $('loginPass').value,
      }),
    });
    state.token = data.access_token;
    state.username = data.username;
    localStorage.setItem('smartlead_token', state.token);
    localStorage.setItem('smartlead_user', state.username);
    setAuthUI(true);
  } catch (err) {
    $('loginError').textContent = err.message;
    $('loginError').classList.remove('hidden');
  }
});

$('logoutBtn').addEventListener('click', logout);
$('refreshBtn').addEventListener('click', loadAll);
$('backToOverviewBtn').addEventListener('click', () => { switchView('overview'); loadAll(); });

document.querySelectorAll('.nav-btn').forEach((btn) => {
  btn.addEventListener('click', () => switchView(btn.dataset.view));
});

$('catTabs').querySelectorAll('.pill-tab').forEach((tab) => {
  tab.addEventListener('click', () => {
    $('catTabs').querySelectorAll('.pill-tab').forEach((t) => t.classList.remove('active'));
    tab.classList.add('active');
    state.catFilter = tab.dataset.cat;
    loadAll();
  });
});

$('fuTabs').querySelectorAll('.pill-tab').forEach((tab) => {
  tab.addEventListener('click', () => {
    $('fuTabs').querySelectorAll('.pill-tab').forEach((t) => t.classList.remove('active'));
    tab.classList.add('active');
    state.fuTab = tab.dataset.fu;
    renderFollowups();
  });
});

$('stageFilter').addEventListener('change', loadAll);
$('searchInput').addEventListener('input', () => {
  clearTimeout(window._searchTimer);
  window._searchTimer = setTimeout(loadAll, 220);
});

$('leadEditForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const nextVal = $('editNextFu').value;
  try {
    await api(`/api/leads/${state.selectedLeadId}`, {
      method: 'PATCH',
      body: JSON.stringify({
        name: $('editName').value.trim() || null,
        category: $('editCategory').value,
        stage: $('editStage').value,
        follow_up_status: $('editFuStatus').value,
        assigned_to: $('editAssigned').value.trim() || null,
        product_interest: $('editInterest').value.trim() || null,
        next_follow_up: nextVal ? new Date(nextVal).toISOString() : null,
      }),
    });
    showToast('Lead updated');
    await openLeadDetail(state.selectedLeadId);
  } catch (err) {
    showToast(err.message, true);
  }
});

$('addRemarkForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    await api(`/api/leads/${state.selectedLeadId}/remarks`, {
      method: 'POST',
      body: JSON.stringify({
        text: $('newRemarkText').value.trim(),
        author: $('newRemarkAuthor').value.trim() || 'owner',
      }),
    });
    $('newRemarkText').value = '';
    showToast('Remark added');
    await openLeadDetail(state.selectedLeadId);
  } catch (err) {
    showToast(err.message, true);
  }
});

$('quickMsgForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const l = state.selectedLead;
  if (!l) return;
  try {
    await api('/api/messages/capture', {
      method: 'POST',
      body: JSON.stringify({
        phone: l.phone,
        name: l.name,
        direction: $('quickMsgDir').value,
        text: $('quickMsgText').value.trim(),
      }),
    });
    $('quickMsgText').value = '';
    showToast('Message saved');
    await openLeadDetail(l.id);
  } catch (err) {
    showToast(err.message, true);
  }
});

$('openCaptureModalBtn').addEventListener('click', () => $('captureModal').classList.remove('hidden'));
$('closeCaptureModalBtn').addEventListener('click', () => $('captureModal').classList.add('hidden'));

$('modalCaptureForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    await api('/api/messages/capture', {
      method: 'POST',
      body: JSON.stringify({
        phone: $('capPhone').value.trim(),
        name: $('capName').value.trim() || null,
        direction: $('capDir').value,
        text: $('capText').value.trim(),
      }),
    });
    $('captureModal').classList.add('hidden');
    $('capText').value = '';
    showToast('Message captured & analyzed');
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
});

$('refreshCoexBtn').addEventListener('click', loadMetaStatus);

$('privacyLockForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const res = await api('/api/coexistence/privacy', {
      method: 'POST',
      body: JSON.stringify({
        single_user_lock_enabled: $('privLock').checked,
        target_lead_phone: $('privPhone').value.trim(),
        target_lead_name: $('privName').value.trim(),
        manual_chat_only: $('privManual').checked,
      }),
    });
    showToast(`Privacy lock ${res.single_user_lock_enabled ? 'ENABLED' : 'OPEN'} · Manual-only: ${res.manual_chat_only}`);
    await loadMetaStatus();
  } catch (err) {
    showToast(err.message, true);
  }
});

$('coexSimForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const res = await api('/api/coexistence/simulate', {
      method: 'POST',
      body: JSON.stringify({
        scenario: $('simScenario').value,
        phone: $('simPhone').value.trim(),
        name: $('simName').value.trim() || null,
        text: $('simText').value.trim() || null,
      }),
    });
    const sim = res.simulation || {};
    showToast(`Coexistence synced ${sim.messages_saved || 0} msg(s) · ${sim.contacts_synced || 0} contact(s)`);
    await loadMetaStatus();
    await loadAll();
    if (res.lead?.id) {
      await openLeadDetail(res.lead.id);
    }
  } catch (err) {
    showToast(err.message, true);
  }
});

$('importExportForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const res = await api('/api/messages/import-export', {
      method: 'POST',
      body: JSON.stringify({
        phone: $('impPhone').value.trim(),
        owner_name: $('impOwner').value.trim(),
        export_text: $('impText').value,
      }),
    });
    showToast(`Imported ${res.messages_imported} message(s)`);
    $('impText').value = '';
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
});

setAuthUI(Boolean(state.token));
