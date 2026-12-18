const STORAGE_KEY = 'al_jannat_store_khata_v8';
const API_BASE = window.location.protocol.startsWith('http') ? '' : 'http://127.0.0.1:8000';

let appState = {
  customers: [],
  transactions: [],
  whatsappLogs: [],
  emailLogs: [],
  paymentSettings: {
    ownerName: 'Muhammad Abdullah',
    easypaisa: '03234209185',
    jazzcash: '03234209185'
  },
  currentMonth: new Date().toISOString().slice(0, 7),
  todayDay: new Date().getDate(),
  backend: 'local',
  openaiConfigured: false,
  whatsappCloudConfigured: false,
  whatsappWeb: { connected: false, loggedIn: false, state: 'offline' },
  smtpConfigured: false
};

let chatHistory = [];
let mediaRecorder = null;
let audioChunks = [];
let activeStream = null;
let speechRec = null;
let isRecording = false;
let voiceAutoSubmitOnStop = false;
let liveFinalTranscript = '';
let baseInputPrefix = '';
let audioCtx = null;
let meterRaf = null;
let voiceSilenceTimer = null;
let whisperStreamTimer = null;
let speechRecGotResult = false;
let whisperInFlight = false;
let waPollTimer = null;

const TAB_META = {
  overview: ['Store Overview', 'Voice se udhaar darj karein, cumulative total dekhein aur WhatsApp receipts bhejein.'],
  customers: ['Customers & Credit Limits', 'Har customer ki udhaar limit, WhatsApp number aur monthly due date manage karein.'],
  bills: ['Itemized Bills & History', 'Mukammal tareekh, waqt aur previous-to-total hisab ke sath ledger dekhein.'],
  whatsapp: ['WhatsApp & Soft Reminders', 'EasyPaisa/JazzCash details aur automated WhatsApp notification queue.'],
  ranking: ['Monthly Khata Ranking', 'Is mahine ke sabse zyada udhaar wale customers ki ranking.'],
  ai: ['Al-Jannat AI Assistant', 'Store ke saaman, accounts aur live actions ke liye OpenAI assistant.']
};

function fmtRs(val) {
  const n = Math.round(Number(val) || 0);
  return 'Rs. ' + n.toLocaleString('en-PK');
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function isWaSentStatus(status) {
  return status === 'sent' || status === 'sent_cloud' || status === 'sent_whatsapp_web' || status === 'opened_whatsapp';
}

function applyStateResponse(data) {
  const nextState = data && (data.state || (Array.isArray(data.customers) ? data : null));
  if (nextState) {
    appState = { ...appState, ...nextState };
    localStorage.setItem(STORAGE_KEY, JSON.stringify(appState));
    renderAll();
    return true;
  }
  return false;
}

function showToast(html) {
  const banner = document.getElementById('toastBanner');
  document.getElementById('toastMessage').innerHTML = html;
  banner.classList.remove('hidden');
}

function computeCustomerBalance(customerId) {
  let total = 0;
  for (const tx of appState.transactions) {
    if (tx.customerId === customerId) {
      total += tx.type === 'payment' ? -Number(tx.amount || 0) : Number(tx.amount || 0);
    }
  }
  return Math.max(0, total);
}

function getCustomerMonthlyDebit(customerId) {
  const month = appState.currentMonth || new Date().toISOString().slice(0, 7);
  let sum = 0;
  for (const tx of appState.transactions) {
    if (tx.customerId === customerId && tx.type !== 'payment' && String(tx.date || '').startsWith(month)) {
      sum += Number(tx.amount || 0);
    }
  }
  return sum;
}

function switchTab(tabId) {
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.add('hidden'));
  const panel = document.getElementById('tab-' + tabId);
  if (panel) panel.classList.remove('hidden');

  document.querySelectorAll('.nav-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === tabId);
  });

  const meta = TAB_META[tabId] || TAB_META.overview;
  document.getElementById('pageTitle').textContent = meta[0];
  document.getElementById('pageSubtitle').textContent = meta[1];

  if (window.innerWidth < 1024) {
    document.getElementById('sidebar').classList.add('hidden');
  }
}

async function syncFromBackend() {
  try {
    const res = await fetch(`${API_BASE}/api/state`);
    if (!res.ok) throw new Error('Backend error');
    const data = await res.json();
    appState = { ...appState, ...data };
    localStorage.setItem(STORAGE_KEY, JSON.stringify(appState));
  } catch (e) {
    const cached = localStorage.getItem(STORAGE_KEY);
    if (cached) {
      try { appState = { ...appState, ...JSON.parse(cached) }; } catch {}
    }
    appState.backend = 'local';
  }
  renderAll();
}

function renderBadges() {
  const bBackend = document.getElementById('badgeBackend');
  const isOnline = appState.backend && appState.backend !== 'local';
  bBackend.innerHTML = isOnline
    ? '<span class="w-2 h-2 rounded-full bg-emerald-500"></span>Live SQLite'
    : '<span class="w-2 h-2 rounded-full bg-amber-500"></span>Local Mode';

  const bOpenAI = document.getElementById('badgeOpenAI');
  bOpenAI.innerHTML = appState.openaiConfigured
    ? '<span class="w-2 h-2 rounded-full bg-emerald-500"></span>Active'
    : '<span class="w-2 h-2 rounded-full bg-amber-500"></span>Rule Mode';

  const bWa = document.getElementById('badgeWaWeb');
  const wa = appState.whatsappWeb || {};
  const btnLabel = document.getElementById('btnConnectWaLabel');
  const topWaLabel = document.getElementById('btnTopWaLabel');
  if (appState.whatsappCloudConfigured) {
    bWa.innerHTML = '<span class="w-2 h-2 rounded-full bg-emerald-500"></span>Cloud API';
    btnLabel.textContent = 'WhatsApp Cloud Ready';
    if (topWaLabel) topWaLabel.textContent = 'WhatsApp Cloud';
  } else if (wa.loggedIn) {
    bWa.innerHTML = '<span class="w-2 h-2 rounded-full bg-emerald-500"></span>Connected';
    btnLabel.textContent = 'WhatsApp Web Connected';
    if (topWaLabel) topWaLabel.textContent = 'WhatsApp Connected';
  } else if (wa.state === 'qr_pending') {
    bWa.innerHTML = '<span class="w-2 h-2 rounded-full bg-orange-500"></span>Scan QR';
    btnLabel.textContent = 'Scan QR in Edge';
    if (topWaLabel) topWaLabel.textContent = 'WhatsApp: Scan QR';
  } else if (appState.isCloud || wa.state === 'edge_not_found') {
    bWa.innerHTML = '<span class="w-2 h-2 rounded-full bg-amber-500"></span>1-Click Link';
    btnLabel.textContent = 'Cloud API Setup';
    if (topWaLabel) topWaLabel.textContent = 'WhatsApp Link';
  } else {
    bWa.innerHTML = '<span class="w-2 h-2 rounded-full bg-zinc-400"></span>Standby';
    btnLabel.textContent = 'Connect WhatsApp Web';
    if (topWaLabel) topWaLabel.textContent = 'Connect WhatsApp';
  }

  const ps = appState.paymentSettings || {};
  document.getElementById('sidebarOwnerName').textContent = ps.ownerName || 'Muhammad Abdullah';
  document.getElementById('sidebarOwnerNumber').textContent = ps.easypaisa || ps.jazzcash || '03234209185';
  document.getElementById('payOwnerName').value = ps.ownerName || '';
  document.getElementById('payEasypaisa').value = ps.easypaisa || '';
  document.getElementById('payJazzcash').value = ps.jazzcash || '';
  document.getElementById('chatEngineBadge').textContent = appState.openaiConfigured ? 'OpenAI GPT-4o-mini' : 'Smart Store AI';
}

function renderAll() {
  renderBadges();

  const customers = appState.customers || [];
  const txs = appState.transactions || [];
  const waLogs = appState.whatsappLogs || [];

  let totalReceivable = 0;
  let alertsCount = 0;
  const enriched = customers.map(c => {
    const balance = computeCustomerBalance(c.id);
    const monthlyDebit = getCustomerMonthlyDebit(c.id);
    const limit = Number(c.limit || 5000);
    const pct = limit > 0 ? Math.min(100, Math.round((balance / limit) * 100)) : 0;
    const breached = limit > 0 && balance >= limit;
    const near = limit > 0 && balance >= limit * 0.8 && balance < limit;
    if (breached || near) alertsCount++;
    totalReceivable += balance;
    return { ...c, balance, monthlyDebit, limit, pct, breached, near };
  }).sort((a, b) => b.balance - a.balance);

  const topMonthly = [...enriched].sort((a, b) => b.monthlyDebit - a.monthlyDebit)[0];
  const sentWa = waLogs.filter(w => isWaSentStatus(w.status)).length;
  const readyWa = waLogs.filter(w => !isWaSentStatus(w.status)).length;

  document.getElementById('kpiTotalReceivable').textContent = fmtRs(totalReceivable);
  document.getElementById('kpiCustomerCount').textContent = `${customers.length} active accounts`;
  document.getElementById('kpiTopCustomer').textContent = topMonthly && topMonthly.monthlyDebit > 0 ? topMonthly.name : '—';
  document.getElementById('kpiTopAmount').textContent = topMonthly ? `${fmtRs(topMonthly.monthlyDebit)} this month` : 'Rs. 0 this month';
  document.getElementById('kpiAlertsCount').textContent = String(alertsCount);
  document.getElementById('kpiAlertsSub').textContent = alertsCount > 0 ? `${alertsCount} account(s) need attention` : 'All accounts under limit';
  document.getElementById('kpiWaCount').textContent = `${sentWa} Sent`;
  document.getElementById('kpiWaSub').textContent = `${readyWa} ready in queue`;

  // Overview Customers
  const ovCustEl = document.getElementById('overviewCustomersList');
  if (!enriched.length) {
    ovCustEl.innerHTML = '<div class="text-xs text-zinc-400 py-6 text-center">No customer accounts yet.</div>';
  } else {
    ovCustEl.innerHTML = enriched.slice(0, 8).map(c => {
      const pill = c.breached
        ? '<span class="text-[10px] font-bold px-2 py-0.5 rounded-full bg-rose-100 text-rose-700">Limit Exceeded</span>'
        : c.near
          ? '<span class="text-[10px] font-bold px-2 py-0.5 rounded-full bg-amber-100 text-amber-700">Near Limit</span>'
          : '<span class="text-[10px] font-bold px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700">Healthy</span>';
      const barColor = c.breached ? 'bg-rose-500' : c.near ? 'bg-amber-500' : 'orange-gradient';
      return `
        <div class="p-3.5 rounded-2xl border border-stone-200/80 bg-stone-50/50 hover:bg-white transition space-y-2.5">
          <div class="flex items-center justify-between gap-3">
            <div class="flex items-center gap-3 min-w-0">
              <div class="w-9 h-9 rounded-xl bg-orange-100 text-orange-700 font-extrabold text-xs flex items-center justify-center shrink-0">
                ${escapeHtml(c.name.slice(0, 2).toUpperCase())}
              </div>
              <div class="min-w-0">
                <div class="flex items-center gap-2 flex-wrap">
                  <span class="text-sm font-bold text-zinc-900 truncate">${escapeHtml(c.name)}</span>
                  ${pill}
                </div>
                <div class="text-[11px] text-zinc-500 mono">${escapeHtml(c.phone || 'No WhatsApp no.')} · Due: ${c.dueDay || 1}</div>
              </div>
            </div>
            <div class="text-right shrink-0">
              <div class="mono text-sm font-extrabold text-zinc-900">${fmtRs(c.balance)}</div>
              <div class="mono text-[10px] text-zinc-400">Limit ${fmtRs(c.limit)}</div>
            </div>
          </div>
          <div class="flex items-center gap-2.5">
            <div class="flex-1 h-2 bg-stone-200/80 rounded-full overflow-hidden">
              <div class="h-full ${barColor} rounded-full" style="width:${c.pct}%"></div>
            </div>
            ${c.balance > 0 ? `<button type="button" onclick="quickPayCustomer('${escapeHtml(c.name)}', ${c.balance})" class="text-[11px] font-bold text-emerald-700 hover:text-emerald-800 cursor-pointer shrink-0">Pay / Clear</button>` : ''}
            <button type="button" onclick="openCustomerModal('${escapeHtml(c.id)}')" class="text-[11px] font-bold text-zinc-600 hover:text-orange-600 cursor-pointer shrink-0">Edit</button>
            <button type="button" onclick="sendCustomerWhatsApp('${escapeHtml(c.id)}')" class="text-[11px] font-bold px-2 py-0.5 rounded-md bg-emerald-50 text-emerald-700 hover:bg-emerald-100 cursor-pointer shrink-0">WhatsApp</button>
          </div>
        </div>
      `;
    }).join('');
  }

  // Overview Recent Bills
  const custMap = Object.fromEntries(customers.map(c => [c.id, c]));
  const sortedTxs = [...txs].reverse();
  const ovBillsEl = document.getElementById('overviewRecentBills');
  if (!sortedTxs.length) {
    ovBillsEl.innerHTML = '<div class="text-xs text-zinc-400 py-6 text-center">No entries yet. Use the voice bar above to record your first entry.</div>';
  } else {
    ovBillsEl.innerHTML = sortedTxs.slice(0, 6).map(tx => {
      const cust = custMap[tx.customerId] || { id: tx.customerId, name: 'Customer', phone: '' };
      const isPay = tx.type === 'payment';
      const itemsStr = Array.isArray(tx.items) && tx.items.length ? tx.items.join(', ') : (tx.note || (isPay ? 'Payment Received' : 'Store Purchase'));
      return `
        <div class="py-3 flex items-center justify-between gap-3">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <span class="text-xs font-bold text-zinc-900">${escapeHtml(cust.name)}</span>
              <span class="text-[10px] font-bold px-2 py-0.5 rounded-full ${isPay ? 'bg-emerald-100 text-emerald-700' : 'bg-orange-100 text-orange-700'}">
                ${isPay ? 'Jama' : 'Udhaar'}
              </span>
              <span class="mono text-[10px] text-zinc-400">${escapeHtml(tx.date || '')} ${escapeHtml(tx.time || '')}</span>
            </div>
            <div class="text-xs text-zinc-500 truncate mt-0.5">${escapeHtml(itemsStr)}</div>
          </div>
          <div class="flex items-center gap-2.5 shrink-0">
            <div class="text-right">
              <div class="mono text-xs font-extrabold ${isPay ? 'text-emerald-600' : 'text-zinc-900'}">
                ${isPay ? '-' : '+'}${fmtRs(tx.amount)}
              </div>
              <div class="mono text-[10px] text-zinc-400">
                ${tx.prevBalance != null ? fmtRs(tx.prevBalance) + ' → ' + fmtRs(tx.newBalance) : ''}
              </div>
            </div>
            <button type="button" onclick="sendCustomerWhatsApp('${escapeHtml(cust.id)}')" class="text-[11px] font-bold px-2.5 py-1 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-emerald-700 border border-emerald-200 cursor-pointer">WhatsApp</button>
          </div>
        </div>
      `;
    }).join('');
  }

  // Full Customers Grid
  const qCust = (document.getElementById('customerSearch')?.value || '').trim().toLowerCase();
  const filteredCust = enriched.filter(c => !qCust || c.name.toLowerCase().includes(qCust) || String(c.phone || '').includes(qCust));
  document.getElementById('customersGrid').innerHTML = filteredCust.map(c => `
    <div class="p-4 rounded-2xl border border-stone-200 bg-stone-50/40 space-y-3">
      <div class="flex items-start justify-between gap-2">
        <div>
          <div class="text-sm font-extrabold text-zinc-900">${escapeHtml(c.name)}</div>
          <div class="mono text-xs text-zinc-500 mt-0.5">${escapeHtml(c.phone || 'Phone not set')}</div>
        </div>
        <div class="text-right">
          <div class="mono text-base font-extrabold text-orange-600">${fmtRs(c.balance)}</div>
          <div class="mono text-[10px] text-zinc-400">Limit ${fmtRs(c.limit)} · Due ${c.dueDay || 1}</div>
        </div>
      </div>
      <div class="flex items-center gap-2 pt-1">
        <button type="button" onclick="openCustomerModal('${escapeHtml(c.id)}')" class="flex-1 py-2 rounded-xl border border-stone-200 bg-white hover:bg-stone-50 text-xs font-bold text-zinc-700 cursor-pointer">Edit Settings</button>
        <button type="button" onclick="sendSoftReminder('${escapeHtml(c.id)}')" class="flex-1 py-2 rounded-xl orange-gradient text-white text-xs font-bold cursor-pointer">WhatsApp Reminder</button>
      </div>
    </div>
  `).join('') || '<div class="col-span-2 text-xs text-zinc-400 py-8 text-center">No matching customers.</div>';

  // Bills Table
  const qBill = (document.getElementById('billSearch')?.value || '').trim().toLowerCase();
  const filteredTxs = sortedTxs.filter(tx => {
    const c = custMap[tx.customerId] || { name: '' };
    const txt = `${c.name} ${(tx.items || []).join(' ')} ${tx.note || ''}`.toLowerCase();
    return !qBill || txt.includes(qBill);
  });
  document.getElementById('billsTableBody').innerHTML = filteredTxs.map(tx => {
    const c = custMap[tx.customerId] || { name: 'Customer', phone: '' };
    const isPay = tx.type === 'payment';
    const itemsStr = Array.isArray(tx.items) && tx.items.length ? tx.items.join(', ') : (tx.note || '—');
    return `
      <tr class="hover:bg-stone-50/60">
        <td class="py-3 pr-4 mono text-zinc-500 whitespace-nowrap">${escapeHtml(tx.date || '')} <span class="text-zinc-400">${escapeHtml(tx.time || '')}</span></td>
        <td class="py-3 pr-4 font-bold text-zinc-900">${escapeHtml(c.name)}</td>
        <td class="py-3 pr-4 text-zinc-600">${escapeHtml(itemsStr)}</td>
        <td class="py-3 pr-4">
          <span class="text-[10px] font-bold px-2 py-0.5 rounded-full ${isPay ? 'bg-emerald-100 text-emerald-700' : 'bg-orange-100 text-orange-700'}">${isPay ? 'Payment' : 'Udhaar'}</span>
        </td>
        <td class="py-3 pr-4 text-right mono font-bold ${isPay ? 'text-emerald-600' : 'text-zinc-900'}">${fmtRs(tx.amount)}</td>
        <td class="py-3 pr-4 text-right mono text-zinc-500">${tx.prevBalance != null ? fmtRs(tx.prevBalance) + ' → ' + fmtRs(tx.newBalance) : '—'}</td>
        <td class="py-3 text-right">
          <button type="button" onclick="sendSoftReminder('${escapeHtml(c.id)}')" class="text-[11px] font-bold text-orange-600 hover:underline cursor-pointer">WhatsApp</button>
        </td>
      </tr>
    `;
  }).join('') || '<tr><td colspan="7" class="py-8 text-center text-zinc-400">No bills found.</td></tr>';

  // Monthly Ranking
  const maxM = Math.max(1, ...enriched.map(c => c.monthlyDebit));
  document.getElementById('rankingBars').innerHTML = [...enriched]
    .sort((a, b) => b.monthlyDebit - a.monthlyDebit)
    .map((c, idx) => {
      const w = Math.round((c.monthlyDebit / maxM) * 100);
      return `
        <div class="space-y-1.5">
          <div class="flex items-center justify-between text-xs">
            <span class="font-bold text-zinc-800">#${idx + 1} ${escapeHtml(c.name)}</span>
            <span class="mono font-extrabold text-orange-600">${fmtRs(c.monthlyDebit)}</span>
          </div>
          <div class="h-3 bg-stone-100 rounded-full overflow-hidden">
            <div class="h-full orange-gradient rounded-full transition-all" style="width:${w}%"></div>
          </div>
        </div>
      `;
    }).join('') || '<div class="text-xs text-zinc-400">No monthly data yet.</div>';

  // WhatsApp Queue
  const waListEl = document.getElementById('whatsappLogsList');
  waListEl.innerHTML = [...waLogs].reverse().map(log => {
    const sent = isWaSentStatus(log.status);
    return `
      <div class="p-3.5 rounded-2xl border ${sent ? 'border-emerald-200 bg-emerald-50/30' : 'border-stone-200 bg-stone-50/60'} space-y-2">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="text-xs font-extrabold text-zinc-900">${escapeHtml(log.customerName || 'Customer')}</span>
            <span class="mono text-[11px] text-zinc-500">${escapeHtml(log.phone || '')}</span>
          </div>
          <span class="text-[10px] font-bold px-2 py-0.5 rounded-full ${sent ? 'bg-emerald-100 text-emerald-700' : 'bg-orange-100 text-orange-700'}">
            ${escapeHtml(log.status || 'ready')}
          </span>
        </div>
        <pre class="whitespace-pre-wrap font-sans text-xs text-zinc-600 bg-white border border-stone-100 rounded-xl p-2.5">${escapeHtml(log.message || '')}</pre>
        <div class="flex items-center justify-between gap-2">
          <span class="text-[10px] text-zinc-400 mono">${escapeHtml(log.createdAt || '')}</span>
          <div class="flex items-center gap-2">
            <button type="button" onclick="triggerWhatsApp('${escapeHtml(log.id)}', '${escapeHtml(log.waUrl || '')}')" class="text-[11px] font-bold px-3 py-1 rounded-lg orange-gradient text-white cursor-pointer">Send Now</button>
          </div>
        </div>
      </div>
    `;
  }).join('') || '<div class="text-xs text-zinc-400 py-6 text-center">No WhatsApp messages logged yet.</div>';

  // Email Queue
  const emLogs = appState.emailLogs || [];
  document.getElementById('emailLogsList').innerHTML = [...emLogs].reverse().slice(0, 12).map(em => `
    <div class="p-3 rounded-xl border border-stone-200 bg-stone-50/50 flex items-center justify-between gap-3">
      <div class="min-w-0">
        <div class="text-xs font-bold text-zinc-900 truncate">${escapeHtml(em.subject || 'Ledger Alert')}</div>
        <div class="text-[11px] text-zinc-500 truncate">${escapeHtml(em.recipient || '')} · ${escapeHtml(em.status || '')}</div>
      </div>
      ${em.mailtoUrl ? `<a href="${escapeHtml(em.mailtoUrl)}" class="text-[11px] font-bold text-orange-600 hover:underline shrink-0">Open Mail</a>` : ''}
    </div>
  `).join('') || '<div class="text-xs text-zinc-400 py-4 text-center">No email logs yet.</div>';
}

function formatEntryToast(data, prefixLabel = 'Saved') {
  const entries = Array.isArray(data.entries) && data.entries.length ? data.entries : [data];
  const limitItems = entries.filter(e => e.action === 'credit_limit_updated' || e.tx?.type === 'credit_limit');
  if (limitItems.length && limitItems.length === entries.length) {
    const parts = limitItems.map(e => `<strong>${escapeHtml(e.customer?.name || '')}</strong> limit → <span class="mono">${fmtRs(e.newLimit ?? e.tx?.amount)}</span>`);
    return `Credit limit updated (${parts.join(', ')})`;
  }
  const sentNow = isWaSentStatus(data.whatsapp?.status);
  const waActionBtn = !sentNow && data.whatsapp?.waUrl
    ? ` <a href="${escapeHtml(data.whatsapp.waUrl)}" target="_blank" class="underline font-extrabold text-emerald-700 ml-1">Send on WhatsApp ↗</a>`
    : '';
  const waStatus = sentNow ? 'WhatsApp sent automatically!' : ((data.whatsapp?.detail || 'WhatsApp ready') + waActionBtn);
  const summaryParts = entries.map(e => {
    if (e.action === 'credit_limit_updated' || e.tx?.type === 'credit_limit') {
      return `<strong>${escapeHtml(e.customer?.name || '')}</strong> limit: <span class="mono">${fmtRs(e.newLimit ?? e.tx?.amount)}</span>`;
    }
    return `<strong>${escapeHtml(e.customer?.name || '')}</strong> total: <span class="mono">${fmtRs(e.newBalance)}</span>`;
  });
  return `${escapeHtml(prefixLabel)} ${entries.length} update(s): ${summaryParts.join(' · ')} · ${waStatus}`;
}

async function submitEntryText(text) {
  const clean = (text || '').trim();
  if (!clean) return;
  document.getElementById('voiceStatusText').textContent = 'AI processing entry...';
  try {
    const res = await fetch(`${API_BASE}/api/ai-entry`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: clean })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed');
    applyStateResponse(data);
    showToast(formatEntryToast(data, 'Saved'));
    const sentNow = isWaSentStatus(data.whatsapp?.status);
    if (document.getElementById('autoWaToggle').checked && data.whatsapp?.waUrl && !sentNow && !appState.whatsappWeb?.loggedIn && !appState.whatsappCloudConfigured) {
      window.open(data.whatsapp.waUrl, '_blank');
    }
  } catch (e) {
    showToast(`<span class="text-rose-700">Error: ${escapeHtml(e.message)}</span>`);
  } finally {
    document.getElementById('voiceStatusText').textContent = 'Whisper Urdu/English AI ready';
  }
}

async function triggerWhatsApp(logId, waUrl) {
  try {
    const res = await fetch(`${API_BASE}/api/whatsapp/send/${encodeURIComponent(logId)}`, { method: 'POST' });
    const data = await res.json();
    applyStateResponse(data);
    if (isWaSentStatus(data.status)) {
      showToast('WhatsApp message sent automatically!');
      return;
    }
  } catch {}
  if (waUrl) window.open(waUrl, '_blank');
}

async function sendCustomerWhatsApp(custId) {
  const existing = [...(appState.whatsappLogs || [])].reverse().find(l => l.customerId === custId);
  if (existing && existing.id) {
    await triggerWhatsApp(existing.id, existing.waUrl);
    return;
  }
  await sendSoftReminder(custId);
}

function openCustomerModal(custId) {
  const cust = (appState.customers || []).find(c => c.id === custId);
  if (!cust) return;
  document.getElementById('editCustId').value = cust.id;
  document.getElementById('modalCustTitle').textContent = `Edit ${cust.name}`;
  document.getElementById('editCustPhone').value = cust.phone || '';
  document.getElementById('editCustLimit').value = cust.limit || 5000;
  document.getElementById('editCustDueDay').value = cust.dueDay || 1;
  document.getElementById('customerModal').classList.remove('hidden');
}

async function saveCustomerSettings() {
  const id = document.getElementById('editCustId').value;
  const phone = document.getElementById('editCustPhone').value.trim();
  const limit = Number(document.getElementById('editCustLimit').value || 5000);
  const dueDay = Number(document.getElementById('editCustDueDay').value || 1);
  try {
    const res = await fetch(`${API_BASE}/api/customers/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone, limit, dueDay })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Update failed');
    applyStateResponse(data);
    document.getElementById('customerModal').classList.add('hidden');
    showToast('Customer settings updated!');
  } catch (err) {
    showToast(`<span class="text-rose-700">Error: ${escapeHtml(err.message)}</span>`);
  }
}

async function sendSoftReminder(customerId = '') {
  const url = customerId
    ? `${API_BASE}/api/reminders/run?customer_id=${encodeURIComponent(customerId)}`
    : `${API_BASE}/api/reminders/run?force_all=true`;
  try {
    const res = await fetch(url, { method: 'POST' });
    const data = await res.json();
    applyStateResponse(data);
    const first = (data.reminders || [])[0];
    if (first && first.waUrl && !isWaSentStatus(first.status)) {
      window.open(first.waUrl, '_blank');
    }
    showToast(`${data.count || 0} WhatsApp reminder(s) ready/sent with EasyPaisa & JazzCash details!`);
  } catch (e) {
    showToast('Could not run reminders: ' + escapeHtml(e.message));
  }
}

function appendChatBubble(containerId, role, text) {
  const box = document.getElementById(containerId);
  const isUser = role === 'user';
  const div = document.createElement('div');
  div.className = isUser
    ? 'ml-auto max-w-[85%] orange-gradient text-white rounded-2xl rounded-tr-sm px-4 py-2.5 text-xs leading-relaxed shadow-sm'
    : 'mr-auto max-w-[90%] bg-white border border-stone-200 text-zinc-800 rounded-2xl rounded-tl-sm px-4 py-2.5 text-xs leading-relaxed shadow-xs whitespace-pre-wrap';
  div.textContent = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function sendChatMessage(message, sourceContainer) {
  const clean = (message || '').trim();
  if (!clean) return;
  appendChatBubble('miniChatMessages', 'user', clean);
  appendChatBubble('fullChatMessages', 'user', clean);
  chatHistory.push({ role: 'user', content: clean });

  try {
    const res = await fetch(`${API_BASE}/api/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: clean, history: chatHistory.slice(-8) })
    });
    const data = await res.json();
    if (data.state) {
      appState = { ...appState, ...data.state };
      renderAll();
    }
    const reply = data.reply || 'Done.';
    chatHistory.push({ role: 'assistant', content: reply });
    appendChatBubble('miniChatMessages', 'assistant', reply);
    appendChatBubble('fullChatMessages', 'assistant', reply);
  } catch (e) {
    const err = 'Backend connect nahi ho saka: ' + e.message;
    appendChatBubble('miniChatMessages', 'assistant', err);
    appendChatBubble('fullChatMessages', 'assistant', err);
  }
}

function quickPayCustomer(name, balance) {
  const inp = document.getElementById('aiInput');
  inp.value = `${name} ne ${balance} jama karwaye`;
  inp.focus();
  showToast(`<strong>${escapeHtml(name)}</strong> ka poora khata (<span class="mono">${fmtRs(balance)}</span>) clear karne ke liye <strong>Save + WhatsApp</strong> dabayein, ya raqam change karein.`);
}

function stopAudioVisualizer() {
  if (meterRaf) cancelAnimationFrame(meterRaf);
  meterRaf = null;
  if (audioCtx) {
    audioCtx.close().catch(() => {});
    audioCtx = null;
  }
  document.querySelectorAll('#waveBox .wave-bar').forEach(b => { b.style.transform = ''; });
}

function startAudioVisualizer(stream) {
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    audioCtx = new AC();
    const src = audioCtx.createMediaStreamSource(stream);
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 64;
    src.connect(analyser);
    const data = new Uint8Array(analyser.frequencyBinCount);
    const bars = Array.from(document.querySelectorAll('#waveBox .wave-bar'));
    let hadEnergy = false;
    let lastSoundAt = Date.now();
    const tick = () => {
      if (!isRecording) return;
      analyser.getByteFrequencyData(data);
      let sum = 0;
      for (let k = 0; k < data.length; k++) sum += data[k];
      const avg = sum / (data.length || 1);
      if (avg > 14) {
        hadEnergy = true;
        lastSoundAt = Date.now();
      } else if (hadEnergy && !speechRecGotResult && Date.now() - lastSoundAt > 1900 && document.getElementById('aiInput').value.trim().length >= 3) {
        stopVoiceCapture(true);
        return;
      }
      bars.forEach((bar, i) => {
        const val = data[i + 1] || 0;
        const scale = Math.max(0.35, Math.min(1.6, 0.35 + (val / 160)));
        bar.style.animation = 'none';
        bar.style.transform = `scaleY(${scale})`;
      });
      meterRaf = requestAnimationFrame(tick);
    };
    tick();
  } catch {}
}

function setMicActiveUI(active) {
  const btn = document.getElementById('btnVoice');
  const waveBox = document.getElementById('waveBox');
  if (active) {
    waveBox.classList.remove('hidden');
    waveBox.classList.add('flex');
    btn.classList.remove('orange-gradient');
    btn.classList.add('bg-rose-600', 'animate-pulse');
  } else {
    waveBox.classList.add('hidden');
    waveBox.classList.remove('flex');
    btn.classList.add('orange-gradient');
    btn.classList.remove('bg-rose-600', 'animate-pulse');
  }
}

function scheduleWaStatusPoll(delayMs) {
  if (waPollTimer) clearTimeout(waPollTimer);
  if (appState.isCloud) return;
  waPollTimer = setTimeout(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/whatsapp/status`);
      if (res.ok) {
        const wa = await res.json();
        appState.whatsappWeb = wa;
        renderBadges();
      }
    } catch {}
    scheduleWaStatusPoll(appState.whatsappWeb?.state === 'qr_pending' ? 4000 : 15000);
  }, delayMs);
}

function stopVoiceCapture(autoSubmit) {
  if (voiceSilenceTimer) {
    clearTimeout(voiceSilenceTimer);
    voiceSilenceTimer = null;
  }
  if (whisperStreamTimer) {
    clearInterval(whisperStreamTimer);
    whisperStreamTimer = null;
  }
  if (!isRecording) return;
  voiceAutoSubmitOnStop = Boolean(autoSubmit);
  isRecording = false;
  setMicActiveUI(false);
  stopAudioVisualizer();
  if (speechRec) {
    const rec = speechRec;
    speechRec = null;
    try { rec.stop(); } catch {}
  }
  if (mediaRecorder && mediaRecorder.state === 'recording') {
    try { mediaRecorder.stop(); } catch {}
  } else {
    if (activeStream) {
      activeStream.getTracks().forEach(t => t.stop());
      activeStream = null;
    }
    const currentText = document.getElementById('aiInput').value.trim();
    if (voiceAutoSubmitOnStop && currentText) {
      document.getElementById('aiInput').value = '';
      submitEntryText(currentText);
    } else {
      document.getElementById('voiceStatusText').textContent = 'Live Voice Typing + Whisper AI ready';
    }
  }
}

function launchWebSpeechEngine(aiInput, resetSilenceTimer) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return false;
  let chosenLang = document.getElementById('voiceLang')?.value || 'ur-PK';
  let triedFallbackLang = false;

  const startRec = () => {
    if (!isRecording) return;
    try {
      const rec = new SR();
      speechRec = rec;
      rec.lang = chosenLang;
      rec.continuous = true;
      rec.interimResults = true;
      rec.maxAlternatives = 1;
      rec.onresult = (ev) => {
        speechRecGotResult = true;
        let finals = '';
        let interims = '';
        for (let i = 0; i < ev.results.length; i++) {
          const txt = ev.results[i][0].transcript;
          if (ev.results[i].isFinal) finals += txt + ' ';
          else interims += txt;
        }
        liveFinalTranscript = finals.trim();
        const combined = (baseInputPrefix + finals + interims).replace(/\s+/g, ' ').trim();
        aiInput.value = combined;
        aiInput.scrollLeft = aiInput.scrollWidth;
        if (combined.length >= 3) resetSilenceTimer();
      };
      rec.onerror = (ev) => {
        if ((ev.error === 'language-not-supported' || ev.error === 'service-not-allowed') && !triedFallbackLang && isRecording) {
          triedFallbackLang = true;
          chosenLang = 'en-US';
          setTimeout(startRec, 120);
        }
      };
      rec.onend = () => {
        // Keep listening continuously if browser auto-ended Web Speech mid-session
        if (isRecording && speechRec === rec && !speechRecGotResult) {
          setTimeout(startRec, 150);
        }
      };
      rec.start();
    } catch {}
  };
  startRec();
  return true;
}

async function startVoiceRecording() {
  if (isRecording) {
    stopVoiceCapture(true);
    return;
  }

  const statusEl = document.getElementById('voiceStatusText');
  const aiInput = document.getElementById('aiInput');
  liveFinalTranscript = '';
  speechRecGotResult = false;
  whisperInFlight = false;
  baseInputPrefix = aiInput.value.trim() ? aiInput.value.trim() + ' ' : '';
  isRecording = true;
  voiceAutoSubmitOnStop = true;
  setMicActiveUI(true);
  aiInput.focus();
  statusEl.textContent = 'Bolna shuru karein — alfaaz foran upar box mein type honge...';

  const resetSilenceTimer = () => {
    if (voiceSilenceTimer) clearTimeout(voiceSilenceTimer);
    voiceSilenceTimer = setTimeout(() => {
      if (isRecording && aiInput.value.trim().length >= 3) {
        stopVoiceCapture(true);
      }
    }, 1850);
  };

  // Engine A: Start Web Speech API first for zero-latency word-by-word live typing
  const hasWebSpeech = launchWebSpeechEngine(aiInput, resetSilenceTimer);

  // Brief yield so Windows audio driver attaches Web Speech cleanly before MediaRecorder opens
  await new Promise(r => setTimeout(r, 90));
  if (!isRecording) return;

  // Engine B: Noise-suppressed Mic Capture + Live Meter + Fast Whisper Fallback
  try {
    activeStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
    });
    if (!isRecording) {
      activeStream.getTracks().forEach(t => t.stop());
      activeStream = null;
      return;
    }
    startAudioVisualizer(activeStream);
    audioChunks = [];
    const preferredMime = MediaRecorder.isTypeSupported('audio/webm;codecs=opus') ? 'audio/webm;codecs=opus' : undefined;
    mediaRecorder = preferredMime
      ? new MediaRecorder(activeStream, { mimeType: preferredMime, audioBitsPerSecond: 64000 })
      : new MediaRecorder(activeStream);
    mediaRecorder.ondataavailable = (e) => { if (e.data.size > 0) audioChunks.push(e.data); };
    mediaRecorder.onstop = async () => {
      stopAudioVisualizer();
      if (whisperStreamTimer) {
        clearInterval(whisperStreamTimer);
        whisperStreamTimer = null;
      }
      if (activeStream) {
        activeStream.getTracks().forEach(t => t.stop());
        activeStream = null;
      }
      const typedSoFar = aiInput.value.trim();
      const shouldSubmit = voiceAutoSubmitOnStop;

      if (typedSoFar && !shouldSubmit && typedSoFar.length >= 3) {
        statusEl.textContent = 'Typed! Edit karein ya Add Entry dabayein.';
        aiInput.focus();
        return;
      }

      if (shouldSubmit && typedSoFar && !appState.openaiConfigured) {
        aiInput.value = '';
        await submitEntryText(typedSoFar);
        return;
      }

      const blob = new Blob(audioChunks, { type: mediaRecorder.mimeType || 'audio/webm' });
      if (blob.size < 1400) {
        if (shouldSubmit && typedSoFar) {
          aiInput.value = '';
          await submitEntryText(typedSoFar);
        }
        statusEl.textContent = 'Live Voice Typing + Whisper AI ready';
        return;
      }

      const reader = new FileReader();
      reader.onloadend = async () => {
        const b64 = String(reader.result || '').split(',')[1] || '';
        if (!b64) return;
        if (shouldSubmit) {
          statusEl.textContent = 'Saving spoken entry & auto-sending WhatsApp...';
          try {
            const res = await fetch(`${API_BASE}/api/ai-voice`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ audioBase64: b64, mimeType: blob.type || 'audio/webm' })
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Voice save failed');
            aiInput.value = '';
            applyStateResponse(data);
            showToast(formatEntryToast(data, `Voice "${data.transcript || ''}" →`));
            statusEl.textContent = `Last spoken: "${data.transcript || typedSoFar}"`;
          } catch (err) {
            if (typedSoFar) {
              aiInput.value = '';
              await submitEntryText(typedSoFar);
            } else {
              showToast('Voice error: ' + escapeHtml(err.message));
              statusEl.textContent = 'Live Voice Typing + Whisper AI ready';
            }
          }
        } else {
          statusEl.textContent = 'Whisper typing into box...';
          try {
            const res = await fetch(`${API_BASE}/api/transcribe`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ audioBase64: b64, mimeType: blob.type || 'audio/webm' })
            });
            const data = await res.json();
            if (res.ok && data.transcript) {
              aiInput.value = (baseInputPrefix + data.transcript).trim();
              aiInput.focus();
            }
          } catch {}
          statusEl.textContent = 'Typed! Add Entry dabayein.';
        }
      };
      reader.readAsDataURL(blob);
    };
    mediaRecorder.start(200);

    // Fast rolling Whisper live-typing stream if Web Speech hasn't typed yet
    whisperStreamTimer = setInterval(() => {
      if (!isRecording || speechRecGotResult || whisperInFlight || !appState.openaiConfigured || audioChunks.length < 3) {
        return;
      }
      const snap = new Blob(audioChunks, { type: mediaRecorder.mimeType || 'audio/webm' });
      if (snap.size < 1400) return;
      whisperInFlight = true;
      const r = new FileReader();
      r.onloadend = async () => {
        try {
          const b64 = String(r.result || '').split(',')[1] || '';
          if (!b64 || !isRecording || speechRecGotResult) return;
          const res = await fetch(`${API_BASE}/api/transcribe`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ audioBase64: b64, mimeType: snap.type || 'audio/webm' })
          });
          if (res.ok && isRecording && !speechRecGotResult) {
            const data = await res.json();
            if (data.transcript) {
              aiInput.value = (baseInputPrefix + data.transcript).replace(/\s+/g, ' ').trim();
              aiInput.scrollLeft = aiInput.scrollWidth;
            }
          }
        } catch {}
        finally { whisperInFlight = false; }
      };
      r.readAsDataURL(snap);
    }, 900);
  } catch (e) {
    if (!hasWebSpeech) {
      isRecording = false;
      setMicActiveUI(false);
      showToast('Mic permission required.');
    }
  }
}

// Event Bindings
document.querySelectorAll('.nav-btn').forEach(btn => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});
document.querySelectorAll('[data-go-tab]').forEach(btn => {
  btn.addEventListener('click', () => switchTab(btn.dataset.goTab));
});
document.getElementById('mobileMenuBtn').addEventListener('click', () => {
  document.getElementById('sidebar').classList.toggle('hidden');
});

document.getElementById('aiForm').addEventListener('submit', (e) => {
  e.preventDefault();
  const inp = document.getElementById('aiInput');
  const v = inp.value;
  inp.value = '';
  submitEntryText(v);
});

document.querySelectorAll('.sample-chip').forEach(chip => {
  chip.addEventListener('click', () => {
    document.getElementById('aiInput').value = chip.dataset.sample;
  });
});

document.getElementById('btnVoice').addEventListener('click', startVoiceRecording);
document.getElementById('btnStopVoiceOnly').addEventListener('click', () => stopVoiceCapture(false));
document.getElementById('btnStopVoice').addEventListener('click', () => stopVoiceCapture(true));

document.getElementById('toastClose').addEventListener('click', () => {
  document.getElementById('toastBanner').classList.add('hidden');
});

document.getElementById('miniChatForm').addEventListener('submit', (e) => {
  e.preventDefault();
  const inp = document.getElementById('miniChatInput');
  const val = inp.value;
  inp.value = '';
  sendChatMessage(val);
});

document.getElementById('chatForm').addEventListener('submit', (e) => {
  e.preventDefault();
  const inp = document.getElementById('chatInput');
  const val = inp.value;
  inp.value = '';
  sendChatMessage(val);
});

document.querySelectorAll('.chat-prompt-chip').forEach(ch => {
  ch.addEventListener('click', () => sendChatMessage(ch.dataset.chatPrompt));
});

document.getElementById('newCustomerForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const payload = {
    name: document.getElementById('custName').value.trim(),
    phone: document.getElementById('custPhone').value.trim(),
    limit: Number(document.getElementById('custLimit').value || 5000),
    dueDay: Number(document.getElementById('custDueDay').value || 1)
  };
  if (!payload.name) {
    showToast('<span class="text-rose-700">Customer name likhein.</span>');
    return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/customers`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Customer add nahi ho saka');
    applyStateResponse(data);
    e.target.reset();
    document.getElementById('custLimit').value = '5000';
    document.getElementById('custDueDay').value = '1';
    showToast(`Customer <strong>${escapeHtml(payload.name)}</strong> added successfully!`);
  } catch (err) {
    showToast(`<span class="text-rose-700">Error: ${escapeHtml(err.message)}</span>`);
  }
});

document.getElementById('customerSearch').addEventListener('input', renderAll);
document.getElementById('billSearch').addEventListener('input', renderAll);

document.getElementById('closeCustomerModal').addEventListener('click', () => {
  document.getElementById('customerModal').classList.add('hidden');
});
document.getElementById('btnSaveCustModal').addEventListener('click', saveCustomerSettings);
document.getElementById('btnModalRemind').addEventListener('click', () => {
  const id = document.getElementById('editCustId').value;
  document.getElementById('customerModal').classList.add('hidden');
  sendSoftReminder(id);
});

document.getElementById('btnSavePaymentSettings').addEventListener('click', async () => {
  const payload = {
    ownerName: document.getElementById('payOwnerName').value.trim(),
    easypaisa: document.getElementById('payEasypaisa').value.trim(),
    jazzcash: document.getElementById('payJazzcash').value.trim()
  };
  try {
    const res = await fetch(`${API_BASE}/api/payment-settings`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Update failed');
    applyStateResponse(data);
    showToast('EasyPaisa & JazzCash account updated!');
  } catch (err) {
    showToast(`<span class="text-rose-700">Error: ${escapeHtml(err.message)}</span>`);
  }
});

document.getElementById('btnQuickReminders').addEventListener('click', () => sendSoftReminder(''));
document.getElementById('btnRunAllReminders').addEventListener('click', () => sendSoftReminder(''));

async function connectOrFocusWhatsApp() {
  if (appState.isCloud) {
    switchTab('whatsapp');
    showToast('Cloud server par Edge available nahi — Render Environment mein WHATSAPP_TOKEN lagayein ya 1-click Send link use karein.');
    return;
  }
  showToast('Checking / opening WhatsApp Web in Microsoft Edge...');
  try {
    const res = await fetch(`${API_BASE}/api/whatsapp/connect`, { method: 'POST' });
    const data = await res.json();
    await syncFromBackend();
    if (data.state === 'edge_not_found') {
      switchTab('whatsapp');
      showToast('Microsoft Edge is environment par nahi mila — 1-click WhatsApp link ya Meta Cloud API use karein.');
      return;
    }
    scheduleWaStatusPoll(data.loggedIn ? 15000 : 4000);
    showToast(data.loggedIn ? 'WhatsApp Web connected & auto-sending active!' : 'Edge window open hai — WhatsApp QR scan karein.');
  } catch (e) {
    showToast('WhatsApp Web launch error: ' + escapeHtml(e.message));
  }
}

const btnTopWa = document.getElementById('btnTopWa');
if (btnTopWa) {
  btnTopWa.addEventListener('click', async () => {
    if (appState.whatsappWeb?.loggedIn) {
      switchTab('whatsapp');
    } else {
      await connectOrFocusWhatsApp();
    }
  });
}

document.getElementById('btnConnectWa').addEventListener('click', connectOrFocusWhatsApp);

document.getElementById('btnRefreshWaStatus').addEventListener('click', async () => {
  await fetch(`${API_BASE}/api/whatsapp/status`).catch(() => {});
  await syncFromBackend();
  showToast('WhatsApp Web status refreshed.');
});

document.getElementById('btnReset').addEventListener('click', async () => {
  if (!confirm('Reset demo data?')) return;
  const res = await fetch(`${API_BASE}/api/reset`, { method: 'POST' });
  const data = await res.json();
  if (res.ok && applyStateResponse(data)) {
    showToast('Demo data reset.');
  }
});

syncFromBackend();
scheduleWaStatusPoll(4000);
