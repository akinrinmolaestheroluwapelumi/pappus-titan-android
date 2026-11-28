const $ = (id) => document.getElementById(id);
let allResults = [];
let activeFilter = 'ALL';
let deferredInstallPrompt = null;
let knownSignals = new Set();
let isFirstLoad = true;

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmt(value, digits=5) {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString(undefined, {maximumFractionDigits:digits}) : '—';
}
function signalClass(signal) {
  if (signal === 'CALL') return 'call';
  if (signal === 'PUT') return 'put';
  if (signal === 'WAIT') return 'wait';
  return 'no-trade';
}
function showToast(message) {
  const toast = $('toast'); toast.textContent = message; toast.classList.add('show');
  clearTimeout(showToast.timer); showToast.timer = setTimeout(() => toast.classList.remove('show'), 2600);
}
function timeLabel(value) {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
}
function filteredResults() {
  return allResults.filter(r => {
    if (activeFilter === 'ALL') return true;
    if (activeFilter === 'TRADE') return ['CALL','PUT'].includes(r.signal);
    return r.market === activeFilter;
  });
}
function renderCard(r, index) {
  const cls = signalClass(r.signal);
  const reasons = (r.reasons || []).map(x => `<li>${escapeHtml(x)}</li>`).join('');
  const forex = r.market === 'FOREX';
  const binaryInfo = r.binary_expiry || 'Not recommended';
  const cfdPlan = r.cfd_stop != null ? `SL ${fmt(r.cfd_stop)} · TP ${fmt(r.cfd_target_2r)}` : 'No active plan';
  const payout = r.payout != null ? `${fmt(r.payout,1)}% · break-even ${fmt(r.break_even_win_rate,1)}%` : 'Not supplied by feed';
  const action = ['CALL','PUT'].includes(r.signal)
    ? `<button class="primary" data-log="${index}">＋ Log setup</button>`
    : `<button data-expand="${index}">View analysis</button>`;
  return `<article class="signal-card ${cls}" data-card="${index}">
    <div class="signal-main">
      <div class="signal-top">
        <div class="pair-lockup"><span class="market-chip">${forex?'FOREX':'IQ OTC'}</span><span class="pair-name">${escapeHtml(r.pair)}</span></div>
        <span class="signal-badge ${cls}">${escapeHtml(r.signal)}</span>
      </div>
      <div class="signal-middle">
        <div><div class="score-label">CONFLUENCE SCORE</div><div class="score-number">${fmt(r.score,0)}<small> / 100</small></div><div class="score-track"><div class="score-fill" style="width:${Math.min(100,Math.max(0,Number(r.score)||0))}%"></div></div></div>
        <div class="regime">${escapeHtml(r.regime || '—')}<div class="strategy">${escapeHtml(r.strategy || '—')}</div></div>
      </div>
      <div class="metric-row">
        <div class="metric"><span>RSI 14</span><strong>${fmt(r.rsi,1)}</strong></div>
        <div class="metric"><span>ATR %</span><strong>${fmt(r.atr_pct,4)}%</strong></div>
        <div class="metric"><span>LAST CLOSE</span><strong>${fmt(r.close,6)}</strong></div>
      </div>
      <div class="card-actions">${action}<button data-expand="${index}">Details ↗</button></div>
    </div>
    <div class="signal-detail">
      <div class="detail-title">${escapeHtml(r.status || 'ANALYSIS')}</div>
      <ul class="reasons">${reasons || '<li>No diagnostic details returned.</li>'}</ul>
      <div class="plan-grid">
        <div class="plan-box"><span>BINARY EXPIRY GUIDE</span><strong>${escapeHtml(binaryInfo)}</strong></div>
        <div class="plan-box"><span>CFD STRUCTURE (REFERENCE)</span><strong>${escapeHtml(cfdPlan)}</strong></div>
        <div class="plan-box"><span>OTC PAYOUT / BREAK-EVEN</span><strong>${escapeHtml(payout)}</strong></div>
        <div class="plan-box"><span>DATA QUALITY</span><strong>${r.bars_used ? `${r.bars_used} bars · age ${r.data_age_seconds}s` : 'Preview only'}</strong></div>
      </div>
      <div class="muted-note">Entry reference: ${fmt(r.entry_reference,6)}. A confluence score is not a calibrated win probability. Verify price and broker payout before any decision.</div>
    </div>
  </article>`;
}
function renderSignals() {
  const items = filteredResults();
  $('signalsList').innerHTML = items.length ? items.map((r, i) => renderCard(r, allResults.indexOf(r))).join('') : '<div class="empty-state">No instruments match this filter. Check the connected watchlist and feed status.</div>';
  $('scannedCount').textContent = allResults.length;
  $('callCount').textContent = allResults.filter(x => x.signal === 'CALL').length;
  $('putCount').textContent = allResults.filter(x => x.signal === 'PUT').length;
  $('blockedCount').textContent = allResults.filter(x => x.signal === 'NO TRADE').length;
  $('signalsList').querySelectorAll('[data-expand]').forEach(btn => btn.addEventListener('click', () => {
    const card = btn.closest('.signal-card'); card.classList.toggle('expanded');
  }));
  $('signalsList').querySelectorAll('[data-log]').forEach(btn => btn.addEventListener('click', () => logSetup(allResults[Number(btn.dataset.log)])));
}
async function loadHealth() {
  try {
    const h = await fetch('/api/health').then(r => r.json());
    const live = h.mode === 'LIVE DATA CONFIGURED';
    $('modeBadge').textContent = live ? 'LIVE DATA CONFIGURED' : 'DEMO PREVIEW';
    $('modeBadge').className = `mode-badge ${live?'live':'demo'}`;
    $('dataModeText').textContent = live ? 'LIVE PROVIDER' : 'SIMULATED';
    $('lastUpdated').textContent = h.last_scan_utc ? timeLabel(h.last_scan_utc) : '—';
    $('iqStatus').textContent = h.source_status?.iq || (live ? 'Awaiting catalogue check' : 'API key required');
    $('forexStatus').textContent = h.source_status?.forex || (live ? 'Awaiting catalogue check' : 'API key required');
    $('iqDot').className = `status-dot ${String(h.source_status?.iq||'').startsWith('connected')?'good':''}`;
    $('forexDot').className = `status-dot ${String(h.source_status?.forex||'').startsWith('connected')?'good':''}`;
    $('errorList').textContent = (h.errors || []).join(' · ');
  } catch (e) {
    $('iqStatus').textContent = 'Server unavailable'; $('forexStatus').textContent = 'Server unavailable';
    $('errorList').textContent = 'Cannot reach PAPPUS backend.';
  }
}
async function loadScan(force=false) {
  $('refreshBtn').disabled = true;
  $('refreshBtn').innerHTML = '<span>↻</span> Scanning';
  try {
    const response = await fetch(`/api/scan${force?'?force=true':''}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'Scan failed');
    const next = data.results || [];
    const currentSignals = new Set(next.filter(x => ['CALL','PUT'].includes(x.signal)).map(x => `${x.market}:${x.pair}:${x.signal}:${x.candle_time||'demo'}`));
    if (!isFirstLoad && !data.demo && 'Notification' in window && Notification.permission === 'granted') {
      const newOnes = [...currentSignals].filter(x => !knownSignals.has(x));
      if (newOnes.length) {
        const body = newOnes.slice(0,3).join('\n');
        if ('serviceWorker' in navigator) navigator.serviceWorker.ready.then(reg => reg.showNotification('PAPPUS TITAN · New setup', {body, icon:'/static/icon.svg'})).catch(()=>{});
        else new Notification('PAPPUS TITAN · New setup', {body, icon:'/static/icon.svg'});
      }
    }
    knownSignals = currentSignals;
    isFirstLoad = false;
    allResults = next;
    $('scanMessage').textContent = data.demo
      ? 'SIMULATED PREVIEW: these cards demonstrate the interface only. No live prices are connected and no trade should be based on these examples.'
      : `${next.length} instruments analysed from closed 5-minute candles. The scanner refreshes no more often than every ${Math.round(300/60)} minutes to respect data-plan limits.`;
    $('lastUpdated').textContent = timeLabel(data.last_scan_utc);
    renderSignals();
    if (data.errors?.length) $('errorList').textContent = data.errors.slice(0,8).join(' · ');
    else $('errorList').textContent = '';
    await loadHealth();
  } catch (e) {
    $('scanMessage').textContent = `Scanner error: ${e.message}`;
    showToast('Unable to refresh the scanner');
  } finally {
    $('refreshBtn').disabled = false;
    $('refreshBtn').innerHTML = '<span>↻</span> Refresh';
  }
}
async function logSetup(r) {
  if (!r || !['CALL','PUT'].includes(r.signal)) return;
  const payload = {market:r.market, symbol:r.pair, direction:r.signal, score:r.score, entry_price:r.entry_reference, expiry_bars:r.expiry_bars, notes:`${r.strategy}; ${r.status}`};
  try {
    await fetch('/api/history', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)}).then(async res => {if(!res.ok) throw new Error('Could not save setup'); return res.json();});
    showToast('Setup added to your journal'); await loadJournal();
  } catch(e) { showToast(e.message); }
}
async function settleTrade(id, outcome) {
  try {
    const response = await fetch(`/api/history/${encodeURIComponent(id)}`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({outcome, notes:'Manually settled in PAPPUS'})});
    if(!response.ok) throw new Error('Could not update result');
    showToast(`Result recorded: ${outcome}`); await loadJournal();
  } catch(e) { showToast(e.message); }
}
async function loadJournal() {
  try {
    const [s,h] = await Promise.all([fetch('/api/stats').then(r=>r.json()), fetch('/api/history?limit=15').then(r=>r.json())]);
    $('journalTotal').textContent = s.logged_trades || 0;
    $('journalWins').textContent = s.wins || 0;
    $('journalLosses').textContent = s.losses || 0;
    $('journalRate').textContent = s.win_rate == null ? '—' : `${s.win_rate}%`;
    $('journalNote').textContent = s.notice;
    $('journalList').innerHTML = (h.trades || []).length ? h.trades.map(t => {
      const result = t.outcome ? `<b class="${t.outcome==='WIN'?'bull-text':t.outcome==='LOSS'?'bear-text':''}">${escapeHtml(t.outcome)}</b>` : `<button data-settle="${escapeHtml(t.id)}" data-outcome="WIN">WIN</button> <button data-settle="${escapeHtml(t.id)}" data-outcome="LOSS">LOSS</button> <button data-settle="${escapeHtml(t.id)}" data-outcome="TIE">TIE</button>`;
      return `<div class="journal-item"><div><strong>${escapeHtml(t.market)} · ${escapeHtml(t.symbol)} · ${escapeHtml(t.direction)}</strong><small>Score ${t.score}/100 · ${new Date(t.created_at).toLocaleString()}</small></div><div>${result}</div></div>`;
    }).join('') : '<div class="empty-state">No recorded trades yet. Log a confirmed setup to start your own test journal.</div>';
    $('journalList').querySelectorAll('[data-settle]').forEach(b => b.addEventListener('click', () => settleTrade(b.dataset.settle, b.dataset.outcome)));
  } catch(e) { $('journalList').textContent = 'Journal storage is unavailable.'; }
}

$('refreshBtn').addEventListener('click', () => loadScan(true));
document.querySelectorAll('.filter').forEach(btn => btn.addEventListener('click', () => {
  document.querySelectorAll('.filter').forEach(x => x.classList.remove('active'));
  btn.classList.add('active'); activeFilter = btn.dataset.filter; renderSignals();
}));

window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault(); deferredInstallPrompt = event; $('installBtn').hidden = false;
});
$('installBtn').addEventListener('click', async () => {
  if (!deferredInstallPrompt) return;
  deferredInstallPrompt.prompt(); await deferredInstallPrompt.userChoice; deferredInstallPrompt = null; $('installBtn').hidden = true;
});
if ('serviceWorker' in navigator) window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(()=>{}));

// These are foreground/open-app alerts. True background push while the app is
// closed needs a push service plus VAPID credentials and is not enabled in MVP 0.1.
$('enableAlerts').addEventListener('click', async () => {
  if (!('Notification' in window)) { showToast('This browser does not support notifications'); return; }
  const permission = await Notification.requestPermission();
  showToast(permission === 'granted' ? 'Alerts enabled while PAPPUS is open' : 'Notification permission not granted');
});

(async function boot(){
  await Promise.all([loadHealth(), loadJournal()]);
  await loadScan(false);
  setInterval(() => loadScan(false), 30000);
})();
