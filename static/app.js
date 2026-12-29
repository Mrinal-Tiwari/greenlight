/* Greenlight - single page UI (no dependencies, no CDN) */
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const money = n => n == null ? '—' : '$' + Number(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const main = $('#main');
let cleanup = () => {};

const STAGES = [
  ['ingest', 'Ingest document'], ['extract', 'Extract fields'], ['validate', 'Validate completeness'],
  ['vendor', 'Verify vendor & bank'], ['po', 'Find purchase order'], ['match', '3-way line match'],
  ['fraud', 'Duplicate & fraud screen'], ['decision', 'Decision']];

/* short, crisp labels + tone for every decision code */
const PILL = {
  AUTO_APPROVED: ['Ready to Pay', 'ok'], MISSING_FIELDS: ['Information Missing', 'info'], UNREADABLE: ['Information Missing · Unreadable', 'info'],
  UNRECOGNIZED_VENDOR: ['Fraud Risk · Unknown Vendor', 'bad'], BANK_DETAIL_CHANGE: ['Fraud Risk · Bank Change', 'bad'], VENDOR_IDENTITY_MISMATCH: ['Fraud Risk · Identity', 'bad'],
  DUPLICATE_INVOICE: ['Fraud Risk · Duplicate', 'bad'], PO_VENDOR_MISMATCH: ['Fraud Risk · PO Mismatch', 'bad'],
  MISSING_RECEIPT: ['Needs Review · Receipt', 'warn'], QUANTITY_MISMATCH: ['Needs Review · Quantity', 'warn'], PRICE_VARIANCE: ['Needs Review · Price', 'warn'],
  UOM_MISMATCH: ['Needs Review · Unit', 'warn'], UNLISTED_CHARGE: ['Needs Review · Extra Charge', 'warn'], NO_PO: ['Needs Review · No PO', 'warn'],
  TOTAL_MISMATCH: ['Needs Review · Math', 'warn'], PERIOD_END_REVIEW: ['Needs Review · Period End', 'warn'], ERROR: ['Error', 'bad'] };
const LABEL = Object.fromEntries(Object.entries(PILL).map(([k, v]) => [k, v[0]]));
const ICON = { APPROVED: '✓', EXCEPTION: '!', HOLD: '✕', INFO_NEEDED: '?', REJECTED: '✕', ERROR: '!' };
const STATUS_TEXT = { APPROVED: 'Ready to Pay', EXCEPTION: 'Needs Review', HOLD: 'Fraud Risk', INFO_NEEDED: 'Information Missing', REJECTED: 'Rejected', RUNNING: 'Running', ERROR: 'Error' };
const STATUS_TONE = { APPROVED: 'ok', EXCEPTION: 'warn', HOLD: 'bad', INFO_NEEDED: 'info', REJECTED: 'bad', RUNNING: 'neu', ERROR: 'bad' };
const COLORS = { APPROVED: '#10B981', EXCEPTION: '#F59E0B', HOLD: '#EF4444', INFO_NEEDED: '#3B82F6', REJECTED: '#94A3B8' };

async function api(path, opts) {
  const r = await fetch('/api' + path, opts);
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch { } throw new Error(m); }
  return r.json();
}
function toast(msg, err) {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast' + (err ? ' err' : ''); t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => t.hidden = true, 3800);
}
const pill = (tone, txt, nodot) => `<span class="chip t-${tone}${nodot ? ' nodot' : ''}">${esc(txt)}</span>`;
const codePill = code => { const p = PILL[code]; return p ? pill(p[1], p[0]) : pill('neu', code || '—'); };
const statusPill = s => pill(STATUS_TONE[s] || 'neu', STATUS_TEXT[s] || s);
const RES_TEXT = { approved: 'Approved by reviewer', rejected: 'Rejected', info_requested: 'Info requested', auto_approved: 'Touchless' };
const ago = ts => { const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? 'just now' : s < 3600 ? Math.floor(s / 60) + 'm ago' : s < 86400 ? Math.floor(s / 3600) + 'h ago' : Math.floor(s / 86400) + 'd ago'; };
const toneOfSample = code => (PILL[code] || ['', 'neu'])[1];

/* ---------- header ---------- */
/* reviewer identity: account pill + popover card (no real auth). The app always opens as "Demo Reviewer";
   "Switch reviewer" changes the name for the current session only, and the next time the app is opened it is "Demo Reviewer" again. */
const DEFAULT_REVIEWER = 'Demo Reviewer';
let currentReviewer = DEFAULT_REVIEWER;
localStorage.removeItem('reviewer');                       // ignore any name saved by an earlier version
const getReviewer = () => (currentReviewer || '').trim();
const initials = n => n.split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0].toUpperCase()).join('') || '?';
const REVIEWER_ROLE = 'AP Lead · Reviewer';
const REVIEWER_NOTE = 'Signs off approvals and audit trails.';
let rvOpen = false, rvMode = 'menu';          // rvMode: 'menu' (signed-in actions) | 'form' (name input)
const syncReviewerNames = () => document.querySelectorAll('.rvname').forEach(e => { e.textContent = getReviewer() || '(sign in, top right)'; });

function renderReviewer() {
  const box = $('#reviewerBox'), name = getReviewer();
  box.innerHTML = (name
    ? `<button class="rv-pill" id="rvBtn" aria-haspopup="dialog" aria-expanded="false" aria-controls="rvPop" aria-label="Reviewer account: ${esc(name)}"><span class="av">${esc(initials(name))}</span>${esc(name)}<span class="ed">▾</span></button>`
    : `<button class="rv-pill unset" id="rvBtn" aria-haspopup="dialog" aria-expanded="false" aria-controls="rvPop" aria-label="Sign in as reviewer">Sign in</button>`)
    + `<div class="acct-pop" id="rvPop" role="dialog" aria-label="Reviewer account" hidden></div>`;
  rvOpen = false;
  $('#rvBtn').onclick = () => (rvOpen ? closeReviewerPopover() : openReviewerPopover(!getReviewer()));
}
function renderReviewerPopover() {
  const pop = $('#rvPop'), name = getReviewer();
  if (rvMode === 'form') {
    pop.innerHTML = `<form class="acct-form" id="rvForm" autocomplete="off">
      <label class="acct-label" for="rvIn">${name ? 'Switch reviewer' : 'Sign in as reviewer'}</label>
      <input id="rvIn" maxlength="30" placeholder="Your name" value="${esc(name)}" aria-describedby="rvHint">
      <div class="acct-hint" id="rvHint">${REVIEWER_NOTE} <kbd>Enter</kbd> to ${name ? 'save' : 'sign in'} · <kbd>Esc</kbd> to cancel</div>
      <div class="acct-err" id="rvErr" role="alert" hidden>Enter a name to continue.</div></form>`;
    const inp = $('#rvIn');
    $('#rvForm').onsubmit = e => {
      e.preventDefault();
      const v = inp.value.trim().replace(/\s+/g, ' ');
      if (!v) { $('#rvErr').hidden = false; inp.focus(); return; }
      currentReviewer = v;
      renderReviewer(); syncReviewerNames(); toast(`Signing off as ${v}.`);
    };
    inp.oninput = () => { $('#rvErr').hidden = true; };
    inp.focus(); inp.select();
  } else {
    pop.innerHTML = `<div class="acct-head"><span class="av">${esc(initials(name))}</span><div class="acct-id"><b title="${esc(name)}">${esc(name)}</b><span>${REVIEWER_ROLE}</span></div></div>
      <p class="acct-note">${REVIEWER_NOTE}</p><hr>
      <button class="acct-item" id="rvSwitch" type="button"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 3l4 4-4 4"/><path d="M20 7H9a5 5 0 00-5 5"/><path d="M8 21l-4-4 4-4"/><path d="M4 17h11a5 5 0 005-5"/></svg>Switch reviewer</button>`;
    $('#rvSwitch').onclick = () => { rvMode = 'form'; renderReviewerPopover(); };
    $('#rvSwitch').focus();
  }
}
function openReviewerPopover(focusInput) {
  if (typeof closeMenu === 'function') closeMenu();            // never show both popovers at once
  rvMode = (focusInput || !getReviewer()) ? 'form' : 'menu';
  rvOpen = true; $('#rvPop').hidden = false; $('#rvBtn').setAttribute('aria-expanded', 'true');
  renderReviewerPopover();
}
function closeReviewerPopover(returnFocus) {
  if (!rvOpen) return;
  rvOpen = false; $('#rvPop').hidden = true; $('#rvBtn').setAttribute('aria-expanded', 'false');
  if (returnFocus) $('#rvBtn').focus();
}
// capture phase + composedPath: still works when another handler stops propagation (the ⋮ button) or re-renders the card
document.addEventListener('click', e => { if (rvOpen && !e.composedPath().includes($('#reviewerBox'))) closeReviewerPopover(); }, true);
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape' || !rvOpen) return;
  if (rvMode === 'form' && getReviewer()) { rvMode = 'menu'; renderReviewerPopover(); }   // first Esc cancels the name input
  else closeReviewerPopover(true);                                                       // next Esc closes the card
});
window.addEventListener('hashchange', () => closeReviewerPopover());
renderReviewer();

/* overflow menu: demo tools live here, not on the landing page */
const menuBtn = $('#menuBtn'), menuPop = $('#menuPop');
const closeMenu = () => { menuPop.hidden = true; menuBtn.setAttribute('aria-expanded', 'false'); };
menuBtn.onclick = e => { e.stopPropagation(); const open = menuPop.hidden; menuPop.hidden = !open; menuBtn.setAttribute('aria-expanded', String(open)); if (open) $('[role=menuitem]', menuPop).focus(); };
document.addEventListener('click', e => { if (!menuPop.hidden && !e.target.closest('#menuBox')) closeMenu(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape' && !menuPop.hidden) { closeMenu(); menuBtn.focus(); } });
$('#miDemo').onclick = async () => { closeMenu(); try { openDrawer(await api('/samples')); } catch (e) { toast(e.message, true); } };
$('#miReset').onclick = async () => {
  closeMenu();
  if (await resetData()) { if (location.hash.startsWith('#/run/')) location.hash = '#/'; else route(); }
};
api('/samples').then(s => { $('#miDemo span').textContent = `Demo invoices (${s.length})`; }).catch(() => {});
api('/health').then(h => {
  const p = $('#llmPill'); p.classList.add(h.llm ? 'on' : 'off');
  $('#llmText').textContent = h.llm ? 'Gemini live' : 'Offline mode';
  p.title = h.llm ? `LLM reads the PDF (${h.model}); the rule-based parser is the automatic fallback` : 'No LLM key: deterministic rule-based parser only';
}).catch(() => { $('#llmText').textContent = 'Server unreachable'; });
async function refreshBadge() {
  try { const s = await api('/stats'); const b = $('#navBadge'); b.hidden = !s.needs_review; b.textContent = s.needs_review; } catch { }
}

/* ---------- router ---------- */
// The app swaps page content without a page load, so the browser would keep the previous page's scroll position
// (an invoice opened from the bottom of the dashboard appeared scrolled halfway down). Every page starts at the top.
if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
const toTop = () => window.scrollTo(0, 0);
function route() {
  cleanup(); cleanup = () => {};
  closeDrawer(true);
  const h = location.hash || '#/';
  if (!h.startsWith('#/run/')) toTop();            // the run page scrolls up once its content is in (see viewRun), so the old page doesn't jump first
  document.querySelectorAll('nav a').forEach(a => a.classList.remove('on'));
  if (h.startsWith('#/run/')) { viewRun(h.slice(6)); }
  else if (h.startsWith('#/dashboard')) { $('[data-nav=dashboard]').classList.add('on'); viewDashboard(); }
  else if (h.startsWith('#/sheet')) { $('[data-nav=sheet]').classList.add('on'); viewSheet(); }
  else if (h.startsWith('#/upload')) { viewUpload(); }
  else { viewNew(); }
  refreshBadge();
}
window.addEventListener('hashchange', route);

/* ---------- home: production-style landing ---------- */
const TABS = [['all', 'All'], ['ready', 'Ready to Pay'], ['review', 'Needs Review'], ['fraud', 'Fraud Risk'], ['info', 'Information Missing']];
const FRAUD = ['UNRECOGNIZED_VENDOR', 'BANK_DETAIL_CHANGE', 'DUPLICATE_INVOICE', 'VENDOR_IDENTITY_MISMATCH', 'PO_VENDOR_MISMATCH'];
const catOf = s => s.expected === 'AUTO_APPROVED' ? 'ready' : FRAUD.includes(s.expected) ? 'fraud' : ['MISSING_FIELDS', 'UNREADABLE'].includes(s.expected) ? 'info' : 'review';

async function startSample(file, btn) {
  if (btn) btn.disabled = true;
  try { const r = await api('/samples/' + encodeURIComponent(file) + '/run', { method: 'POST' }); location.hash = '#/run/' + r.id; }
  catch (e) { toast(e.message, true); if (btn) btn.disabled = false; }
}
async function resetData() {
  if (!confirm('Delete all runs and restore seed data?')) return false;
  try { await api('/reset', { method: 'POST' }); toast('Data reset.'); refreshBadge(); return true; } catch (e) { toast(e.message, true); return false; }
}
async function runAllSamples() {
  try { await api('/run-all-samples', { method: 'POST' }); location.hash = '#/dashboard'; } catch (e) { toast(e.message, true); }
}

/* ---------- shared: page-wide PDF drag & drop ---------- */
function installPageDrop(onFiles, label) {
  const veil = document.createElement('div');
  veil.className = 'dropveil'; veil.hidden = true;
  veil.innerHTML = `<div>${esc(label)}<span>PDF only · up to 10 MB each</span></div>`;
  document.body.appendChild(veil);
  let depth = 0;
  const hasFiles = e => e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
  const onEnter = e => { if (!hasFiles(e)) return; e.preventDefault(); depth++; veil.hidden = false; };
  const onOver = e => { if (hasFiles(e)) e.preventDefault(); };
  const onLeave = e => { if (!hasFiles(e)) return; depth = Math.max(0, depth - 1); if (!depth) veil.hidden = true; };
  const onDrop = e => { if (!hasFiles(e)) return; e.preventDefault(); depth = 0; veil.hidden = true; onFiles(e.dataTransfer.files); };
  window.addEventListener('dragenter', onEnter); window.addEventListener('dragover', onOver);
  window.addEventListener('dragleave', onLeave); window.addEventListener('drop', onDrop);
  return () => { ['dragenter', 'dragover', 'dragleave', 'drop'].forEach((n, i) => window.removeEventListener(n, [onEnter, onOver, onLeave, onDrop][i])); veil.remove(); };
}

/* ---------- home: bold, calm landing ---------- */
function viewNew() {
  main.innerHTML = `
  <section class="hero">
    <span class="glow"></span>
    <h1 class="hero-h">Approve invoices with <span class="grad">zero blind spots.</span></h1>
    <p class="hero-p">Automated 3-way matching, fraud controls, and exception routing for Accounts Payable.</p>
    <div class="cta">
      <a class="btn pri lg" id="procBtn" href="#/upload">Process Invoices<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M13 6l6 6-6 6"/></svg></a>
    </div>
  </section>
`;
  // dropping on the home page hands the files to the guided upload screen (nothing runs yet)
  cleanup = installPageDrop(files => { if (addFiles(files)) location.hash = '#/upload'; }, 'Drop invoice PDFs to add them');
}

/* ---------- upload queue (module state survives navigation) ---------- */
const MAX_BYTES = 10 * 1024 * 1024, MAX_FILES = 50;
const queue = [];
let processing = false, uidSeq = 0;
const fmtSize = b => b < 1024 ? b + ' B' : b < 1048576 ? Math.round(b / 1024) + ' KB' : (b / 1048576).toFixed(1) + ' MB';

function addFiles(list) {
  let added = 0; const skipped = [];
  for (const f of [...list]) {
    if (!/\.pdf$/i.test(f.name) && f.type !== 'application/pdf') { skipped.push(`${f.name} (not a PDF)`); continue; }
    if (f.size === 0) { skipped.push(`${f.name} (empty)`); continue; }
    if (f.size > MAX_BYTES) { skipped.push(`${f.name} (over 10 MB)`); continue; }
    if (queue.length >= MAX_FILES) { skipped.push(`limit of ${MAX_FILES} files`); break; }
    if (queue.some(q => q.status === 'queued' && q.name === f.name && q.size === f.size && q.file.lastModified === f.lastModified)) continue;
    queue.push({ uid: ++uidSeq, file: f, name: f.name, size: f.size, status: 'queued' });
    added++;
  }
  if (skipped.length) toast('Skipped: ' + skipped.slice(0, 3).join(', ') + (skipped.length > 3 ? '…' : ''), true);
  renderQueue();
  return added;
}

async function waitRun(it) {
  const t0 = Date.now();
  while (Date.now() - t0 < 150000) {
    const r = await api('/runs/' + it.runId);
    if (r.done) { it.status = 'done'; it.code = (r.decision || {}).code; it.stage = ''; refreshBadge(); return; }
    it.stage = `Stage ${Math.min((r.events || []).filter(e => e.status !== 'running').length + 1, 8)} of 8`;
    renderQueue();
    await new Promise(res => setTimeout(res, 350));
  }
  it.status = 'error'; it.err = 'Timed out waiting for the result';
}

async function startCheck() {
  if (processing) return;
  const batch = queue.filter(q => q.status === 'queued');
  if (!batch.length) return;
  const single = queue.length === 1;
  processing = true; renderQueue();
  for (const it of batch) {
    if (!queue.includes(it) || it.status !== 'queued') continue;   // removed while an earlier file was running
    it.status = 'processing'; it.stage = 'Uploading'; renderQueue();
    try {
      const fd = new FormData(); fd.append('file', it.file);
      const r = await api('/runs', { method: 'POST', body: fd });       // existing single-invoice endpoint
      it.runId = r.id; renderQueue();
      if (single) location.hash = '#/run/' + r.id;                       // one file: jump straight to the live run view
      await waitRun(it);
    } catch (e) { it.status = 'error'; it.err = e.message; }
    renderQueue();
  }
  processing = false; renderQueue();
}

function renderQueue() {
  const box = $('#queue'); if (!box) return;
  const pdfIc = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5"/></svg>';
  box.innerHTML = queue.map(it => {
    const st = it.status === 'queued' ? pill('neu', 'Queued')
      : it.status === 'processing' ? `<span class="chip t-info busy">Processing${it.stage ? ' · ' + esc(it.stage) : ''}</span>`
      : it.status === 'done' ? codePill(it.code)
      : `<span class="chip t-bad" title="${esc(it.err || '')}">Error</span>`;
    const go = !!it.runId;
    return `<div class="qrow${go ? ' clk' : ''}" data-uid="${it.uid}"${go ? ' role="link" tabindex="0"' : ''}>
      <span class="qic">${pdfIc}</span>
      <div class="qn"><b title="${esc(it.name)}">${esc(it.name)}</b><span>${fmtSize(it.size)}${it.status === 'error' && it.err ? ' · ' + esc(it.err) : ''}</span></div>
      <div class="qs">${st}</div>
      ${it.status === 'queued' ? `<button class="qx" data-rm="${it.uid}" aria-label="Remove ${esc(it.name)}" title="Remove">×</button>` : go ? '<span class="qgo">›</span>' : '<span class="qx-sp"></span>'}
    </div>`;
  }).join('');
  const queued = queue.filter(q => q.status === 'queued').length;
  const finished = queue.filter(q => q.status === 'done' || q.status === 'error').length;
  const btn = $('#startBtn'), sum = $('#qsum'), clr = $('#clearBtn');
  btn.disabled = processing || !queued;
  btn.textContent = processing ? `Checking ${Math.min(finished + 1, queue.length)} of ${queue.length}…` : `Start Check${queued > 1 ? ` (${queued})` : ''}`;
  clr.hidden = processing || !queue.length;
  const done = queue.filter(q => q.status === 'done');
  if (!queue.length) sum.textContent = '';
  else if (!processing && finished && !queued) {
    const ok = done.filter(q => q.code === 'AUTO_APPROVED').length, errs = queue.filter(q => q.status === 'error').length;
    sum.innerHTML = `<b>${done.length} checked</b> · ${ok} ready to pay · ${done.length - ok} need attention${errs ? ` · ${errs} failed` : ''} · <a href="#/dashboard">Open Dashboard →</a>`;
  } else sum.textContent = `${queue.length} file${queue.length > 1 ? 's' : ''} ready · processed one after another`;
}

function viewUpload() {
  main.innerHTML = `
  <section class="upl">
    <h1>Process invoices</h1>
    <div class="eyebrow-label">WHAT HAPPENS TO EACH INVOICE</div>
    <ol class="steps3" aria-label="What happens to each invoice">
      <li><span class="sn">1</span><h3>Read &amp; Extract</h3><p>Pulls vendor, line items, totals, and bank details from digital or scanned PDFs.</p><span class="tech">Gemini extraction + schema validation</span></li>
      <li><span class="sn">2</span><h3>Verify &amp; Match</h3><p>Checks the invoice against your PO and goods receipt, while flagging bank changes, near-duplicates, and unknown vendors.</p><span class="tech">3-way match + deterministic fraud rules</span></li>
      <li><span class="sn">3</span><h3>Decide &amp; Route</h3><p>Marks clean matches Ready to Pay and routes exceptions to the right owner with a ready-to-send email draft.</p><span class="tech">Audit trail + reviewer sign-off</span></li>
    </ol>
    <div class="dz" id="dz" role="button" tabindex="0" aria-label="Add invoice PDFs">
      <input type="file" id="file" accept="application/pdf,.pdf" multiple hidden>
      <div class="upic"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4"/><path d="M7 9l5-5 5 5"/><path d="M5 20h14"/></svg></div>
      <b>Drop invoice PDFs here, or click to browse</b>
      <span>One or many files · digital or scanned · up to 10 MB each</span>
    </div>
    <div class="qlist" id="queue" aria-live="polite"></div>
    <div class="qbar"><div class="qsum" id="qsum"></div><div class="qbtns"><button class="btn ghost" id="clearBtn" hidden>Clear list</button><button class="btn pri" id="startBtn">Start Check</button></div></div>
  </section>`;
  const dz = $('#dz'), file = $('#file');
  dz.onclick = () => file.click();
  dz.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); file.click(); } };
  file.onchange = () => { addFiles(file.files); file.value = ''; };
  ['dragenter', 'dragover'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove('over'); }));
  const q = $('#queue');
  const open = el => { const row = el.closest('.qrow'); const it = row && queue.find(x => x.uid === +row.dataset.uid); if (it && it.runId) location.hash = '#/run/' + it.runId; };
  q.onclick = e => {
    const rm = e.target.closest('[data-rm]');
    if (rm) { const i = queue.findIndex(x => x.uid === +rm.dataset.rm); if (i >= 0 && queue[i].status === 'queued') queue.splice(i, 1); renderQueue(); return; }
    open(e.target);
  };
  q.onkeydown = e => { if (e.key === 'Enter') open(e.target); };
  $('#startBtn').onclick = startCheck;
  $('#clearBtn').onclick = () => { for (let i = queue.length - 1; i >= 0; i--) if (queue[i].status !== 'processing') queue.splice(i, 1); renderQueue(); };
  renderQueue();
  cleanup = installPageDrop(files => addFiles(files), 'Drop invoice PDFs to add them');
}

/* ---------- samples drawer ---------- */
let drawerEl, scrimEl;
function closeDrawer(instant) {
  if (!drawerEl) return;
  drawerEl.classList.remove('open'); scrimEl.classList.remove('open');
  const d = drawerEl, s = scrimEl; drawerEl = scrimEl = null;
  setTimeout(() => { d.remove(); s.remove(); }, instant ? 0 : 250);
  document.removeEventListener('keydown', escClose);
}
const escClose = e => { if (e.key === 'Escape') closeDrawer(); };
function openDrawer(samples) {
  closeDrawer(true);
  scrimEl = document.createElement('div'); scrimEl.className = 'scrim'; scrimEl.onclick = () => closeDrawer();
  drawerEl = document.createElement('aside'); drawerEl.className = 'drawer'; drawerEl.setAttribute('role', 'dialog'); drawerEl.setAttribute('aria-label', 'All samples');
  document.body.append(scrimEl, drawerEl);
  let tab = 'all';
  const draw = () => {
    const count = k => samples.filter(s => k === 'all' || catOf(s) === k).length;
    const rows = samples.filter(s => tab === 'all' || catOf(s) === tab);
    drawerEl.innerHTML = `
      <header><div><h2>Demo invoices</h2><p>14 built-in invoices for testing and demos</p></div><button class="btn ghost sm" id="dClose" aria-label="Close">✕</button></header>
      <div class="tabs">${TABS.map(([k, n]) => `<button data-tab="${k}" class="${tab === k ? 'on' : ''}">${n}<span class="n">${count(k)}</span></button>`).join('')}</div>
      <div class="dlist">${rows.map(s => `<div class="drow" title="${esc(s.description)}"><div class="tt"><b>${esc(s.title)}</b><span>${codePill(s.expected)}</span></div>
        <button class="btn sm" data-run="${esc(s.file)}">Run</button></div>`).join('')}</div>
      <div class="dfoot"><span class="muted">Samples share PO balances. Reset between takes.</span><button class="btn sm" id="dReset">Reset data</button><button class="btn sm pri" id="dAll">Run all</button></div>`;
    drawerEl.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { tab = b.dataset.tab; draw(); });
    drawerEl.querySelectorAll('[data-run]').forEach(b => b.onclick = () => startSample(b.dataset.run, b));
    $('#dClose', drawerEl).onclick = () => closeDrawer();
    $('#dAll', drawerEl).onclick = () => runAllSamples();
    $('#dReset', drawerEl).onclick = async () => { await resetData(); };
  };
  draw();
  document.addEventListener('keydown', escClose);
  requestAnimationFrame(() => { scrimEl && scrimEl.classList.add('open'); drawerEl && drawerEl.classList.add('open'); });
}

/* ---------- run page ---------- */
async function viewRun(id) {
  let run;
  try { run = await api('/runs/' + id); } catch (e) { main.innerHTML = `<div class="card empty">Run not found. <a href="#/">Start a new one</a></div>`; toTop(); return; }
  main.innerHTML = `
  <div class="runhead"><a class="btn sm" href="#/dashboard">← Dashboard</a><h1 id="rTitle"></h1><span id="rStatus"></span><span class="muted" id="rSub"></span><button class="btn sm" id="sheetBtn" style="margin-left:auto" hidden></button></div>
  <div class="rungrid">
    <div class="card"><h2>Live run</h2><div id="stages">${STAGES.map(([k, t], i) => stageHTML(k, t, i, null)).join('')}</div></div>
    <div id="col2"><div class="card empty" id="waiting">Processing… the decision appears when the last stage finishes.</div></div>
    <div class="col3 card"><div class="ptabs"><button class="on" data-tab="pdf">Document</button><button data-tab="fields">Extracted data</button></div><div id="tabBody"></div></div>
  </div>`;
  toTop();
  $('#rTitle').textContent = run.filename;
  $('#rSub').textContent = `run ${run.id}`;
  let tab = 'pdf', cur = run;
  const drawTab = () => {
    main.querySelectorAll('[data-tab]').forEach(b => b.classList.toggle('on', b.dataset.tab === tab));
    $('#tabBody').innerHTML = tab === 'pdf' ? `<iframe class="pdf" src="/api/runs/${esc(id)}/pdf#toolbar=0&navpanes=0"></iframe>` : fieldsHTML(cur.extracted);
  };
  main.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { tab = b.dataset.tab; drawTab(); });
  drawTab();
  const setStage = ev => {
    const el = $('#st-' + ev.stage); if (!el) return;
    el.outerHTML = stageHTML(ev.stage, ev.title, STAGES.findIndex(s => s[0] === ev.stage), ev, true);
  };
  const finish = async () => {
    cur = await api('/runs/' + id);
    $('#rStatus').innerHTML = statusPill(cur.status);
    const sb = $('#sheetBtn'), poNo = (cur.decision || {}).po_number;
    sb.hidden = false; sb.textContent = poNo ? `View ${poNo} in sheet →` : 'View Master Sheet →'; sb.onclick = () => openSheetDrawer(cur);
    renderResult(cur, () => finish());
    drawTab(); refreshBadge();
  };
  if (run.done) { run.events.forEach(setStage); await finish(); return; }
  $('#rStatus').innerHTML = pill('neu', 'Running');
  const es = new EventSource(`/api/runs/${id}/stream`);
  cleanup = () => es.close();
  es.addEventListener('stage', async e => {
    const ev = JSON.parse(e.data); setStage(ev);
    if (ev.stage === 'extract' && ev.status !== 'running') { cur = await api('/runs/' + id); if (tab === 'fields') drawTab(); }
  });
  es.addEventListener('done', async () => { es.close(); await finish(); });
  es.onerror = () => { };
}

/* ---------- plain-English display helpers (presentation only: backend text and decisions are unchanged) ---------- */
const num = n => n == null || n === '' ? '—' : Number(n).toLocaleString('en-US', { maximumFractionDigits: 4 });
const unitsOf = n => `${num(n)} unit${Math.abs(Number(n)) === 1 ? '' : 's'}`;
// 2000 -> 2,000 but leave invoice/PO numbers, dates, masked accounts and decimals alone
const commaNums = s => String(s ?? '').replace(/(?<![\w$*\-./,])(\d{4,})(?![\w\-/*]|[.,]\d)/g, m => Number(m).toLocaleString('en-US'));
const prettySource = s => String(s ?? '').replace(/Gemini\s*\(?gemini-([\d.]+)-([a-z0-9-]+)\)?/gi,
  (_, v, rest) => `Gemini ${v} ${rest.split('-').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')}`);
function relabel(s) {
  return String(s ?? '').replace(/^HOLD:\s*/, 'Fraud Risk: ').replace(/^Exception:\s*/, 'Needs Review: ')
    .replace(/^Auto-approved \(touchless\)/, 'Ready to Pay')
    .replace(/^Required fields missing/, 'Information Missing: required fields')
    .replace(/^Unreadable document/, 'Information Missing: unreadable document');
}
function bannerTitle(run, d) {
  const st = run.resolution.state, approver = ((run.resolution.history || []).filter(h => h.action === 'approve').pop() || {}).by;
  if (run.status === 'REJECTED') return 'Rejected by reviewer';
  if (st === 'approved') return `Approved by ${approver || 'reviewer'}`;
  if (run.status === 'APPROVED' && d.code === 'AUTO_APPROVED' && st !== 'auto_approved') return 'Ready to Pay · awaiting approval';
  return relabel(d.title || run.status);
}
function nextAction(run, d) {
  const st = run.resolution.state;
  if (st === 'approved') return d.vendor_id && d.po_number ? 'Approved and posted to the ledger.' : 'Approved. Nothing to post: no vendor or PO was matched.';
  if (st === 'rejected') return 'Rejected. No further action.';
  if (run.status === 'APPROVED' && d.code === 'AUTO_APPROVED' && st !== 'auto_approved') return 'Approve to post it to the ledger.';
  return d.next_action || '';
}
const statusLabel = run => (run.status === 'APPROVED' && run.resolution.state === 'none') ? 'Awaiting approval' : (STATUS_LABEL[run.resolution.state] || 'Pending review');
function cleanText(s) {
  let t = relabel(String(s ?? ''));
  t = t.replace(/^Extracted via (.+?): (\d+) line\(s\), total ([\d.]+|n\/a)\./, (_, src, n, tot) => {
    src = prettySource(src);
    const who = /rule-based/i.test(src) ? 'the rule-based parser' : src;
    return `Extracted with ${who}: ${n} line${n === '1' ? '' : 's'}, total ${tot === 'n/a' ? 'not found' : money(Number(tot))}.`;
  });
  t = prettySource(t);
  t = t.replace(/(\d[\d,]*) invoiced <= ([\d,]+) received & unbilled \(PO balance after: ([\d,]+)\)\./,
    (_, a, b, c) => `${a} invoiced; ${b} received and not yet billed (${c} left on the PO after this invoice).`);
  return commaNums(t);
}
/* quantity / price findings -> { head, body } a non-technical reviewer can read in two seconds */
function friendly(f) {
  const e = f.evidence || {}, ln = f.line ? `Line ${f.line} · ` : '';
  if (f.code === 'QUANTITY_MISMATCH' && 'ordered' in e) {
    const remain = Math.max(e.ordered - e.billed_before, 0), over = e.invoiced - remain;
    return { head: `${ln}Over-billed by ${unitsOf(over)} (${money(f.variance)}):`,
      body: `Invoiced ${num(e.invoiced)}, but only ${unitsOf(remain)} remain on the PO (${num(e.ordered)} ordered minus ${num(e.billed_before)} already billed).` };
  }
  if (f.code === 'QUANTITY_MISMATCH' && 'received' in e) {
    const open = Math.max(e.received - e.billed_before, 0), over = e.invoiced - open;
    return { head: `${ln}Over-billed by ${unitsOf(over)} (${money(f.variance)}):`,
      body: `Invoiced ${num(e.invoiced)}, but only ${num(open)} unbilled unit${open === 1 ? '' : 's'} remain (${num(e.received)} received minus ${num(e.billed_before)} previously billed).` };
  }
  if (f.code === 'MISSING_RECEIPT') {
    const why = e.received ? `${num(e.received)} received minus ${num(e.billed_before)} already billed leaves nothing to invoice` : 'nothing has been received against this line yet';
    return { head: `${ln}No goods receipt for ${unitsOf(e.invoiced)} (${money(f.variance)}):`,
      body: `Invoiced ${num(e.invoiced)}, but ${why}. The goods may have arrived without being receipted yet.` };
  }
  if (f.code === 'PRICE_VARIANCE' && 'invoice_price' in e) {
    const diff = e.invoice_price - e.po_price, qty = diff ? Math.round(Math.abs(e.signed_variance / diff)) : 0;
    const above = diff > 0, pct = Math.abs(diff) / e.po_price * 100;
    const tol = /vendor tolerance ([\d.]+)% \/ (\$[\d,.]+)/.exec(f.detail || ''), off = /(Line variances offset.*)$/.exec(f.detail || '');
    return { head: `${ln}${above ? 'Overpriced' : 'Underpriced'} by ${money(Math.abs(diff))} per unit (${money(Math.abs(e.signed_variance))} total):`,
      body: `Invoiced at ${money(e.invoice_price)} per unit; the PO price is ${money(e.po_price)} (${pct.toFixed(1)}% ${above ? 'above' : 'below'}, ${unitsOf(qty)}).`
        + (tol ? ` This vendor's allowed tolerance is ${tol[1]}% or ${tol[2]}.` : '') + (off ? ' ' + cleanText(off[1]) : '') };
  }
  return null;
}
function checkNote(run, l, c) {
  if (!c.ok) {
    const f = (run.findings || []).find(x => x.line === l.inv_line &&
      ((c.name === 'quantity' && ['QUANTITY_MISMATCH', 'MISSING_RECEIPT'].includes(x.code)) || (c.name === 'price' && x.code === 'PRICE_VARIANCE')));
    const fr = f && friendly(f);
    if (fr) return fr.body;
  }
  return cleanText(c.note);
}
const STATUS_LABEL = { none: 'Pending review', auto_approved: 'Ready to Pay · posted automatically (earlier version)', approved: 'Approved',
  rejected: 'Rejected', info_requested: 'Waiting on info' };

function stageHTML(k, title, i, ev, enter) {
  const st = ev ? (ev.status === 'running' ? 'running' : ev.status) : 'pending';
  return `<div class="stage ${st}${enter ? ' enter' : ''}" id="st-${k}"><div class="dot">${st === 'ok' ? '✓' : st === 'fail' ? '✕' : st === 'warn' ? '!' : st === 'skip' ? '–' : i + 1}</div>
    <div class="body"><div class="t"><span>${esc(title)}</span><span class="time">${ev && ev.status !== 'running' ? ev.t + 's' : ''}</span></div>
    <div class="sum">${ev ? esc(cleanText(ev.summary)) : ''}</div></div></div>`;
}

function fieldsHTML(ex) {
  if (!ex) return `<div class="empty">Nothing extracted yet.</div>`;
  const c = ex.confidence || {};
  const cf = k => c[k] != null && c[k] !== 0 ? `<span class="conf ${c[k] < .7 ? 'low' : ''}">${Math.round(c[k] * 100)}%</span>` : (c[k] === 0 ? `<span class="conf low">not found</span>` : '');
  const v = (x, k) => (x == null || x === '' ? '<span style="color:var(--bad)">missing</span>' : esc(x)) + (k ? cf(k) : '');
  const acct = ex.bank && ex.bank.account_number ? '••••' + esc(ex.bank.account_number.slice(-4)) : null;
  return `<dl class="kv">
    <dt>Vendor</dt><dd>${v(ex.vendor_name, 'vendor_name')}</dd>
    <dt>Tax ID</dt><dd>${v(ex.vendor_tax_id)}</dd>
    <dt>Invoice #</dt><dd>${v(ex.invoice_number, 'invoice_number')}</dd>
    <dt>Invoice date</dt><dd>${v(ex.invoice_date, 'invoice_date')}</dd>
    <dt>PO reference</dt><dd>${ex.po_reference ? esc(ex.po_reference) : '<span class="muted">none on invoice</span>'}${cf('po_reference')}</dd>
    <dt>Bank account</dt><dd>${acct ? acct + ' · ' + esc((ex.bank.bank_name || '')) : '<span class="muted">not stated</span>'}${cf('bank')}</dd>
    <dt>Subtotal</dt><dd>${money(ex.subtotal)}</dd><dt>Tax</dt><dd>${money(ex.tax_amount)}</dd>
    <dt>Total</dt><dd><b>${ex.total == null ? '<span style="color:var(--bad)">missing</span>' : money(ex.total)}</b>${cf('total')}</dd></dl>
  <div class="flagline">${ex.bank_change_notice ? pill('bad', 'Bank-change notice on document') : ''}${ex.urgency_language ? pill('warn', 'Urgency language') : ''}</div>
  <h2 style="margin-top:16px">Line items ${cf('lines')}</h2>
  <table><tr><th>Item</th><th class="n">Qty</th><th>UoM</th><th class="n">Price</th><th class="n">Total</th></tr>
  ${(ex.lines || []).map(l => `<tr><td>${esc(l.item_code || '')}<div class="muted">${esc(l.description)}</div></td><td class="n">${num(l.quantity)}</td><td>${esc(l.uom || '')}</td><td class="n">${money(l.unit_price)}</td><td class="n">${money(l.line_total)}</td></tr>`).join('') || '<tr><td colspan=5 class="empty">No lines found</td></tr>'}
  ${(ex.charges || []).map(l => `<tr><td colspan="4">${esc(l.description)} <span class="muted">(${esc(l.kind)})</span></td><td class="n">${money(l.amount)}</td></tr>`).join('')}</table>`;
}


function renderResult(run, reload) {
  const d = run.decision || {};
  const col = $('#col2');
  const sev = r => r >= 60 ? '#EF4444' : r >= 25 ? '#F59E0B' : '#10B981';
  const matchEv = (run.events || []).find(e => e.stage === 'match' && e.status !== 'running');
  const lines = (matchEv && matchEv.detail.lines) || [];
  const fin = ['approved', 'rejected', 'auto_approved'].includes(run.resolution.state);
  const prim = (run.findings || []).find(f => f.code === d.code), pf = prim && friendly(prim);
  const alsoFound = (/ Also found: .*$/.exec(d.summary || '') || [''])[0];
  const summary = pf ? `${pf.head} ${pf.body}${alsoFound}` : cleanText(d.summary || '');
  col.innerHTML = `
  <div class="banner ${esc(run.status)}"><div class="ic">${ICON[run.status] || '•'}</div><div style="flex:1">
    <h2>${esc(bannerTitle(run, d))}</h2><div>${esc(summary)}</div>
    <div class="meta">
      <div>Route to<b>${d.owner ? esc(d.owner) : 'No exceptions'}</b></div>
      <div>Next action<b style="max-width:340px">${esc(nextAction(run, d))}</b></div>
      <div>Risk score<b>${d.risk ?? 0}/100</b><div class="risk"><i style="width:${d.risk || 0}%;background:${sev(d.risk || 0)}"></i></div></div>
      <div>Amount<b>${money((run.extracted || {}).total)}</b></div>
      <div>Status<b>${esc(statusLabel(run))}</b></div></div></div></div>
  ${(run.findings || []).length ? `<div class="card"><h2>What needs attention (${run.findings.length})</h2>${run.findings.map(f => `
    <div class="finding ${esc(f.severity)}"><div class="h">${codePill(f.code)}
      ${f.owner ? pill('owner', '→ ' + f.owner, true) : ''}${f.line ? `<span class="conf">line ${f.line}</span>` : ''}${f.variance ? `<span class="v">${money(f.variance)}</span>` : ''}</div>
      <p>${(fr => fr ? `<b>${esc(fr.head)}</b> ${esc(fr.body)}` : esc(cleanText(f.detail)))(friendly(f))}</p>
      ${Object.keys(f.evidence || {}).length ? `<details><summary>Evidence</summary><pre class="ev">${esc(JSON.stringify(f.evidence, null, 2))}</pre></details>` : ''}</div>`).join('')}</div>` : ''}
  ${d.auto_cleared_items && d.auto_cleared_items.length ? `<div class="card"><h2>Auto-cleared under policy (3-part test)</h2>${d.auto_cleared_items.map(c => `<div class="finding" style="border-left-color:var(--okdot)"><p>${esc(cleanText(c.message))}</p></div>`).join('')}</div>` : ''}
  ${lines.length ? `<div class="card"><h2>Line-by-line 3-way match <span class="muted" style="font-weight:500">${esc(matchEv.detail.po_number || '')}</span></h2>${lines.map(l => `
    <div class="lm"><div class="lh"><span>${l.inv_line ? 'Line ' + l.inv_line + ': ' : ''}${esc(l.description)}</span><span>${money(l.inv_total)}</span></div>
      ${l.po_line ? `<div class="facts"><span>Invoiced <b>${num(l.inv_qty)} ${esc(l.inv_uom || '')}</b> @ <b>${money(l.inv_price)}</b></span><span>PO <b>${num(l.po_qty)} ${esc(l.po_uom)}</b> @ <b>${money(l.po_price)}</b></span>
      ${l.received != null ? `<span>Received <b>${num(l.received)}</b></span><span>Billed before <b>${num(l.billed_before)}</b></span>` : ''}</div>` : ''}
      ${(l.checks || []).map(c => `<div class="chk ${c.ok ? 'y' : 'n'}"><span class="m">${c.ok ? '✓' : '✕'}</span><span>${esc(checkNote(run, l, c))}</span></div>`).join('')}</div>`).join('')}</div>` : ''}
  <div id="actionsCard"></div>
  <div class="card"><h2>Audit trail</h2><ul class="hist">
    <li>${esc(new Date(run.created_at * 1000).toLocaleString())}: received <b>${esc(run.filename)}</b>, sha256 ${esc((run.ingest || {}).sha256 || '')}…</li>
    ${(run.events || []).filter(e => e.status !== 'running' && e.stage !== 'decision').map(e => `<li>${e.t}s ${esc(e.title)}: ${esc(cleanText(e.summary).slice(0, 140))}</li>`).join('')}
    ${(run.resolution.history || []).map(h => `<li><b>${esc(h.by)}</b> ${esc(h.action.replace('_', ' '))}${h.note ? ': “' + esc(h.note) + '”' : ''} (${esc(new Date(h.at * 1000).toLocaleString())})</li>`).join('')}</ul></div>`;
  renderActions(run, fin, reload);
}

function renderActions(run, fin, reload) {
  const box = $('#actionsCard');
  const drafts = (run.drafts || []).map(draftHTML).join('');
  if (run.resolution.state === 'auto_approved') {   // only rows created by an earlier version that posted automatically
    box.innerHTML = `<div class="card"><h2>Reviewer actions</h2><p class="note" style="margin:0">Nothing to do. An earlier version of the app posted this invoice to the ledger automatically.</p></div>`; return;
  }
  const st = run.resolution.state;
  box.innerHTML = `<div class="card"><h2>Reviewer actions</h2>
    ${fin ? `<p class="note" style="margin:0">Final: <b>${esc(st)}</b>. No further action possible.</p>` : `
    <textarea id="note" placeholder="Add a note (optional)"></textarea>
    <div class="acts"><button class="btn ok" id="aApprove">Approve</button>
      <button class="btn bad" id="aReject">Reject</button><button class="btn info" id="aInfo">Request info</button></div>
    <p class="note">Reviewing as <b class="rvname">${esc(getReviewer() || '(sign in, top right)')}</b>. Approve posts the invoice to the ledger. Reject and Request info draft an email addressed to the right owner.</p>`}
    ${drafts}</div>`;
  let busy = false;
  const labels = { approve: 'Approving…', reject: 'Rejecting…', request_info: 'Drafting email…' };
  const go = async action => {
    if (busy) return;
    if (!getReviewer()) { openReviewerPopover(true); return toast('Sign in as a reviewer to continue.', true); }
    busy = true;
    const btns = [$('#aApprove'), $('#aReject'), $('#aInfo')], clicked = { approve: btns[0], reject: btns[1], request_info: btns[2] }[action];
    const orig = clicked.textContent; btns.forEach(b => b.disabled = true); clicked.textContent = labels[action];
    try {
      const r = await api('/runs/' + run.id + '/action', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, reviewer: getReviewer(), note: ($('#note') || {}).value || '' }) });
      toast(r.message); reload();
    } catch (e) { toast(e.message, true); busy = false; btns.forEach(b => b.disabled = false); clicked.textContent = orig; }
  };
  if (!fin) { $('#aApprove').onclick = () => go('approve'); $('#aReject').onclick = () => go('reject'); $('#aInfo').onclick = () => go('request_info'); }
  box.querySelectorAll('[data-copy]').forEach(b => b.onclick = () => { navigator.clipboard.writeText($('#' + b.dataset.copy).value); toast('Copied.'); });
}

function draftHTML(d, i) {
  const mail = `mailto:${encodeURIComponent(d.to || '')}?subject=${encodeURIComponent(d.subject)}&body=${encodeURIComponent(d.body)}`;
  return `<div class="draft"><div class="dh"><span><b>${d.action === 'reject' ? 'Rejection' : 'Follow-up'} email draft</b> to ${esc(d.to_label)} ${d.to ? '&lt;' + esc(d.to) + '&gt;' : ''}</span><span class="muted">written by: ${esc(prettySource(d.source))}</span></div>
    <div class="dh"><span><b>Subject:</b> ${esc(d.subject)}</span></div>
    <textarea id="dr${i}">${esc(d.body)}</textarea>
    <div class="dh"><span></span><span><button class="btn sm" data-copy="dr${i}">Copy</button> <a class="btn sm" href="${mail}">Open in mail app</a></span></div></div>`;
}

/* ---------- dashboard ---------- */
function donutSVG(entries, total) {
  const R = 56, C = 2 * Math.PI * R; let off = 0;
  const segs = entries.filter(([, v]) => v > 0).map(([k, v]) => {
    const len = C * v / total; const s = `<circle cx="75" cy="75" r="${R}" fill="none" stroke="${COLORS[k] || '#94A3B8'}" stroke-width="16" stroke-dasharray="${len.toFixed(2)} ${(C - len).toFixed(2)}" stroke-dashoffset="${(-off).toFixed(2)}"><title>${esc(STATUS_TEXT[k] || k)}: ${v}</title></circle>`;
    off += len; return s;
  }).join('');
  return `<svg viewBox="0 0 150 150" role="img" aria-label="Outcomes"><circle cx="75" cy="75" r="${R}" fill="none" stroke="#232833" stroke-width="16"/>${segs}</svg>`;
}

async function viewDashboard() {
  main.innerHTML = `
  <div class="dhead"><div><h1>Dashboard</h1><p class="sub">History, status and outputs across runs</p></div>
    <div class="acts"><button class="btn" id="dReset">Reset</button><button class="btn" id="dAll">Run all samples</button><a class="btn pri" href="#/upload">New run</a></div></div>
  <div id="batch"></div>
  <div class="kpis" id="kpis"></div>
  <div class="dgrid"><div class="card" id="cOut"></div><div class="card" id="cCause"></div></div>
  <div class="card"><div class="toolbar"><h2>Run history</h2><div class="spacer"></div>
    <input id="fq" placeholder="Search vendor or invoice…" aria-label="Search">
    <select id="fs" aria-label="Status"><option value="">All statuses</option><option value="NEEDS">Awaiting action</option>${['APPROVED', 'EXCEPTION', 'HOLD', 'INFO_NEEDED', 'REJECTED'].map(x => `<option value="${x}">${STATUS_TEXT[x]}</option>`).join('')}</select>
    <select id="fc" aria-label="Cause"><option value="">All decisions</option>${Object.keys(PILL).filter(k => k !== 'ERROR').map(x => `<option value="${x}">${esc(LABEL[x])}</option>`).join('')}</select></div>
    <div class="tbl" id="tbl"></div></div>`;
  $('#dAll').onclick = async () => { try { await api('/run-all-samples', { method: 'POST' }); load(); } catch (e) { toast(e.message, true); } };
  $('#dReset').onclick = async () => { if (!confirm('Delete all runs and restore seed data?')) return; try { await api('/reset', { method: 'POST' }); load(); } catch (e) { toast(e.message, true); } };
  const filters = { q: '', status: '', code: '' };
  let timer, last = { s: null, runs: [] };
  ['fq', 'fs', 'fc'].forEach((id, i) => { const el = $('#' + id), key = ['q', 'status', 'code'][i]; el.oninput = el.onchange = () => { filters[key] = el.value; drawTable(); }; });
  cleanup = () => clearTimeout(timer);

  async function load() {
    let s, runs;
    try { [s, runs] = await Promise.all([api('/stats'), api('/runs')]); } catch { timer = setTimeout(load, 4000); return; }
    last = { s, runs }; refreshBadge();
    const b = s.batch;
    $('#batch').innerHTML = b.running ? `<div class="card" style="margin-bottom:14px"><b>Running samples… ${b.done}/${b.total}</b><div class="prog"><i style="width:${100 * b.done / Math.max(1, b.total)}%"></i></div></div>` : '';
    drawKpis(s); drawCharts(s); drawTable();
    clearTimeout(timer); timer = setTimeout(load, b.running ? 900 : 4000);
  }
  function drawKpis(s) {
    $('#kpis').innerHTML = [
      ['Invoices processed', s.total, `avg ${s.avg_seconds}s per run`, ''],
      ['Touchless rate', s.touchless_rate + '%', 'industry avg 32–38%', 'color:#34D399'],
      ['Exception rate', s.exception_rate + '%', 'industry avg ~20%', ''],
      ['Needs a human', s.needs_review, 'open items awaiting action', ''],
      ['Ready to pay', money(s.approved_amount), 'verified clean or approved', ''],
      ['Fraud risk stopped', money(s.fraud_risk_blocked), 'bank change, duplicate, unknown vendor', 'color:#F87171']]
      .map(([t, v, h, st]) => `<div class="kpi"><small>${t}</small><b style="${st}">${v}</b><span>${h}</span></div>`).join('');
  }
  function drawCharts(s) {
    const total = s.total, order = ['APPROVED', 'EXCEPTION', 'HOLD', 'INFO_NEEDED', 'REJECTED'];
    const ents = order.map(k => [k, s.by_status[k] || 0]);
    $('#cOut').innerHTML = `<h2>Outcomes</h2><div class="donutwrap"><div class="donut">${total ? donutSVG(ents, total) : donutSVG([], 1)}<div class="mid"><b>${total}</b><span>invoices</span></div></div>
      <div class="legend">${ents.filter(([, v]) => v).map(([k, v]) => `<div><i style="background:${COLORS[k]}"></i>${esc(STATUS_TEXT[k])}<b>${v}</b></div>`).join('') || '<span class="muted">No runs yet</span>'}</div></div>`;
    const codes = Object.entries(s.by_code).sort((a, b) => b[1] - a[1]); const mx = Math.max(1, ...codes.map(c => c[1]));
    const colorFor = k => ({ ok: '#10B981', warn: '#F59E0B', bad: '#EF4444', info: '#3B82F6' }[toneOfSample(k)] || '#94A3B8');
    $('#cCause').innerHTML = `<h2>Root causes</h2>${codes.map(([k, v]) => `<div class="bar"><span class="l" title="${esc(LABEL[k] || k)}">${esc(LABEL[k] || k)}</span><span class="tr"><i style="width:${100 * v / mx}%;background:${colorFor(k)}"></i></span><span class="c">${v}</span></div>`).join('') || '<div class="empty">No exceptions yet</div>'}`;
  }
  function drawTable() {
    const { runs } = last;
    const open = ['none', 'info_requested'];
    const view = runs.filter(r => r.done && (!filters.status || r.status === filters.status || (filters.status === 'NEEDS' && ['HOLD', 'EXCEPTION', 'INFO_NEEDED', 'APPROVED'].includes(r.status) && open.includes(r.resolution))) &&
      (!filters.code || r.code === filters.code) && (!filters.q || ((r.vendor || '') + ' ' + (r.invoice_number || '') + ' ' + r.filename).toLowerCase().includes(filters.q.toLowerCase())));
    $('#tbl').innerHTML = `<table><tr><th>Invoice</th><th class="n">Amount</th><th>Decision</th><th>Route to</th><th class="n">Risk</th><th>When</th></tr>
      ${view.map(r => `<tr class="clk" data-id="${esc(r.id)}"><td><b>${esc(r.vendor || 'Unknown vendor')}</b><span class="sm2">${esc(r.invoice_number || r.filename)}</span></td>
        <td class="n">${money(r.total)}</td>
        <td>${codePill(r.code)}${r.status === 'APPROVED' && r.resolution === 'none' ? '<span class="sm2">Awaiting approval</span>' : (RES_TEXT[r.resolution] && r.resolution !== 'auto_approved' ? `<span class="sm2">${esc(RES_TEXT[r.resolution])}</span>` : '')}</td>
        <td>${r.owner ? esc(r.owner) : '<span class="muted">—</span>'}</td>
        <td class="n"><b style="color:${r.risk >= 60 ? '#F87171' : r.risk >= 25 ? '#FBBF24' : '#34D399'}">${r.risk ?? 0}</b></td><td class="muted">${ago(r.created_at)}</td></tr>`).join('') ||
        `<tr><td colspan="6" class="empty">${runs.length ? 'No runs match these filters.' : 'No runs yet. <a href="#/upload">Process an invoice</a> or click <b>Run all samples</b>.'}</td></tr>`}</table>`;
    main.querySelectorAll('tr.clk').forEach(tr => tr.onclick = () => location.hash = '#/run/' + tr.dataset.id);
  }
  load();
}

/* ---------- Master Sheet: read-only reference data (vendors, POs & receipts, ledger) ---------- */
const SHEET_TABS = [['vendors', 'Vendors'], ['pos', 'POs & Receipts'], ['ledger', 'Ledger']];
const hit = (q, ...vals) => !q || vals.join(' ').toLowerCase().includes(q.toLowerCase());
const emptyRow = n => `<tr><td colspan="${n}" class="empty">No matching rows</td></tr>`;
const bankText = (name, last4) => last4 ? `${name ? esc(name) + ' · ' : ''}••••${esc(last4)}` : '<span class="muted">—</span>';

function vendorsTable(ref, q, hl = {}, compact = false) {
  const rows = ref.vendors.filter(v => hit(q, v.id, v.name, v.tax_id, v.bank_name, v.email));
  return `<table class="sheet"><thead><tr><th>ID</th><th>Vendor</th><th>Tax ID</th><th>Bank on file</th><th class="n">Price tolerance</th>${compact ? '' : '<th>Billing contact</th>'}</tr></thead><tbody>
    ${rows.map(v => `<tr class="${hl.vendor === v.id ? 'hl' : ''}"><td>${esc(v.id)}</td><td><b>${esc(v.name)}</b></td><td>${esc(v.tax_id)}</td><td>${bankText(v.bank_name, v.bank_last4)}</td>
      <td class="n">${Number(v.price_pct).toFixed(1)}% / ${money(v.price_abs_usd)}</td>${compact ? '' : `<td class="muted">${esc(v.email || '')}</td>`}</tr>`).join('') || emptyRow(compact ? 5 : 6)}</tbody></table>`;
}
function posTable(ref, q, hl = {}, compact = false) {
  const body = [];
  for (const p of ref.pos) {
    let first = true;
    for (const l of p.lines) {
      if (!hit(q, p.po_number, p.vendor_name, l.item_code, l.description)) continue;
      const on = hl.po === p.po_number && (!hl.lines || !hl.lines.size || hl.lines.has(l.line));
      const poCell = first ? `<b>${esc(p.po_number)}</b>${compact ? '' : `<span class="sub2">${esc(p.vendor_name || '')}</span>`}<span class="sub2">${compact ? '' : esc(p.date) + ' · '}tax ${(p.tax_rate * 100).toFixed(0)}% · freight ${p.freight_allowed ? 'allowed' : 'not allowed'}</span>` : '';
      body.push(`<tr class="${on ? 'hl' : ''}${first ? ' grp' : ''}"><td>${poCell}</td><td class="n">${l.line}</td><td>${esc(l.item_code)}${compact ? `<span class="sub2">${esc(l.description)}</span>` : ''}</td>${compact ? '' : `<td>${esc(l.description)}</td>`}<td>${esc(l.uom)}</td>
        <td class="n">${num(l.ordered)}</td><td class="n">${money(l.unit_price)}</td><td class="n">${num(l.received)}</td><td class="n">${num(l.billed)}</td><td class="n">${num(l.left_on_po)}</td><td class="n">${num(l.billable_now)}</td></tr>`);
      first = false;
    }
  }
  return `<table class="sheet"><thead><tr><th>PO</th><th class="n">Ln</th><th>Item</th>${compact ? '' : '<th>Description</th>'}<th>UoM</th><th class="n">Ordered</th><th class="n">Unit price</th><th class="n">Received</th>
    <th class="n" title="Sum of this PO line across processed invoices in the ledger">Billed</th><th class="n" title="Ordered minus billed">${compact ? 'Left' : 'Left on PO'}</th><th class="n" title="Received minus billed: what can be invoiced right now">${compact ? 'Billable' : 'Billable now'}</th></tr></thead>
    <tbody>${body.join('') || emptyRow(compact ? 10 : 11)}</tbody></table>`;
}
function ledgerTable(ref, q, hl = {}) {
  const rows = ref.ledger.filter(r => hit(q, r.invoice_number, r.vendor_name, r.po_number, r.invoice_date, r.total));
  return `<table class="sheet"><thead><tr><th>Invoice #</th><th>Vendor</th><th>Date</th><th>PO</th><th class="n">Total</th><th>Source</th><th>Paid to</th></tr></thead><tbody>
    ${rows.map(r => `<tr class="${(hl.invoice && r.invoice_number === hl.invoice) || (hl.po && r.po_number === hl.po) ? 'hl' : ''}">
      <td><b>${r.run_id ? `<a href="#/run/${esc(r.run_id)}">${esc(r.invoice_number || '(no number)')}</a>` : esc(r.invoice_number || '(no number)')}</b></td><td>${esc(r.vendor_name || r.vendor_id)}</td><td>${esc(r.invoice_date || '')}</td><td>${esc(r.po_number || '')}</td>
      <td class="n">${money(r.total)}</td><td>${r.source === 'seed' ? pill('neu', 'Seeded') : pill('ok', 'Processed')}</td><td>${bankText('', r.bank_last4)}</td></tr>`).join('') || emptyRow(7)}</tbody></table>`;
}

let sheetTab = 'vendors';
const sheetQ = { vendors: '', pos: '', ledger: '' };
async function viewSheet() {
  main.innerHTML = `
  <div class="dhead"><div><h1>Master Sheet</h1><p class="sub">Read-only reference data every check runs against. Billed quantities and the ledger update live as invoices are approved.</p></div>
    <div class="acts"><button class="btn" id="shRefresh">Refresh</button></div></div>
  <div class="card"><div class="tabs flat" id="shTabs" role="tablist"></div>
    <div class="toolbar"><input id="shQ" aria-label="Filter rows"><span class="muted" id="shCount"></span></div>
    <div class="sheet-wrap" id="shBody"><div class="empty">Loading…</div></div></div>`;
  let ref = null;
  const PLACE = { vendors: 'Filter vendors, tax ID, bank…', pos: 'Filter by PO, vendor, item…', ledger: 'Filter by invoice #, vendor, PO…' };
  const draw = () => {
    if (!ref) return;
    const q = sheetQ[sheetTab];
    const totals = { vendors: ref.vendors.length, pos: ref.pos.reduce((n, p) => n + p.lines.length, 0), ledger: ref.ledger.length };
    $('#shTabs').innerHTML = SHEET_TABS.map(([k, n]) => `<button role="tab" data-tab="${k}" class="${sheetTab === k ? 'on' : ''}" aria-selected="${sheetTab === k}">${n}<span class="n">${totals[k]}</span></button>`).join('');
    $('#shTabs').querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { sheetTab = b.dataset.tab; const i = $('#shQ'); i.value = sheetQ[sheetTab]; i.placeholder = PLACE[sheetTab]; draw(); });
    $('#shBody').innerHTML = sheetTab === 'vendors' ? vendorsTable(ref, q) : sheetTab === 'pos' ? posTable(ref, q) : ledgerTable(ref, q);
    const shown = [...$('#shBody').querySelectorAll('tbody tr')].filter(tr => !tr.querySelector('.empty')).length;
    $('#shCount').textContent = `${shown} of ${totals[sheetTab]} ${sheetTab === 'pos' ? 'PO lines' : sheetTab === 'ledger' ? 'invoices' : 'vendors'}`;
  };
  const load = async () => { try { ref = await api('/reference'); draw(); } catch (e) { $('#shBody').innerHTML = `<div class="empty">Could not load reference data: ${esc(e.message)}</div>`; } };
  const qi = $('#shQ'); qi.value = sheetQ[sheetTab]; qi.placeholder = PLACE[sheetTab];
  qi.oninput = () => { sheetQ[sheetTab] = qi.value; draw(); };
  $('#shRefresh').onclick = load;
  await load();
}

/* slide-over that shows the relevant sheet rows right next to the invoice, without leaving the run page */
function openSlideOver(title, sub, bodyHTML) {
  closeDrawer(true);
  scrimEl = document.createElement('div'); scrimEl.className = 'scrim soft'; scrimEl.onclick = () => closeDrawer();
  drawerEl = document.createElement('aside'); drawerEl.className = 'drawer wide'; drawerEl.setAttribute('role', 'dialog'); drawerEl.setAttribute('aria-label', title);
  drawerEl.innerHTML = `<header><div><h2>${esc(title)}</h2><p>${esc(sub)}</p></div><button class="btn ghost sm" id="dClose" aria-label="Close">✕</button></header><div class="dbody">${bodyHTML}</div>`;
  document.body.append(scrimEl, drawerEl);
  $('#dClose', drawerEl).onclick = () => closeDrawer();
  document.addEventListener('keydown', escClose);
  requestAnimationFrame(() => { scrimEl && scrimEl.classList.add('open'); drawerEl && drawerEl.classList.add('open'); });
}
async function openSheetDrawer(run) {
  let ref;
  try { ref = await api('/reference'); } catch (e) { return toast(e.message, true); }
  const d = run.decision || {}, po = d.po_number, poObj = ref.pos.find(p => p.po_number === po);
  const vendorId = d.vendor_id || (poObj && poObj.vendor_id) || null;
  const matchEv = (run.events || []).find(e => e.stage === 'match' && e.status !== 'running');
  const lines = new Set(((matchEv && matchEv.detail.lines) || []).map(l => l.po_line).filter(Boolean));
  const dup = (run.findings || []).find(f => f.code === 'DUPLICATE_INVOICE');
  const orig = dup && dup.evidence && dup.evidence.original;
  const ex = run.extracted || {};
  const vendorSec = !vendorId ? `<p class="cap">No vendor could be matched to this invoice.</p>`
    : (d.vendor_id ? '' : `<p class="cap">The invoice says “${esc(ex.vendor_name || 'unknown')}”, which is not in the vendor master. Showing the vendor that ${esc(po)} was issued to.</p>`)
      + `<div class="sheet-wrap">${vendorsTable({ vendors: ref.vendors.filter(v => v.id === vendorId) }, '', { vendor: vendorId }, true)}</div>`;
  const posList = poObj ? [poObj] : ref.pos.filter(p => p.vendor_id === vendorId);
  const poSec = posList.length
    ? `${poObj ? '' : '<p class="cap">No PO was matched to this invoice. Showing this vendor’s POs.</p>'}<div class="sheet-wrap">${posTable({ pos: posList }, '', { po, lines }, true)}</div>`
    : `<p class="cap">No PO to show.</p>`;
  const ledRows = ref.ledger.filter(r => (po && r.po_number === po) || (vendorId && r.vendor_id === vendorId));
  const ledSec = `<div class="sheet-wrap">${ledgerTable({ ledger: ledRows }, '', { po, invoice: orig })}</div>`;
  openSlideOver(poObj ? `${po} · reference data` : 'Reference data', `Rows the checks used for ${ex.invoice_number || 'this invoice'}. Highlighted rows are the ones that matter for this decision.`,
    `<section class="dsec"><h3>Vendor</h3>${vendorSec}</section>
     <section class="dsec"><h3>PO &amp; receipts</h3><p class="cap">Billed = sum of processed invoices for each line (from the ledger). Left = ordered − billed. Billable = received − billed.</p>${poSec}</section>
     <section class="dsec"><h3>Ledger</h3><p class="cap">Processed and seeded invoices for this ${po ? 'PO and vendor' : 'vendor'}.${orig ? ` The earlier invoice ${esc(orig)} is highlighted.` : ''}</p>${ledSec}</section>
     <p style="margin-top:22px"><a class="btn" href="#/sheet">Open the full Master Sheet →</a></p>`);
}

route();

