/**
 * security.js — Security Center: attack signs, internet exposure, risky services and fixes.
 *
 * Backed by POST /api/v1/security/scan (see internet_monitor/audit.py). The only change
 * the page can make is removing a UPnP port forward that the last check listed, and only
 * after the user confirms. Every value from the API is escaped before it is inserted.
 */

'use strict';

const SecurityView = (() => {
  let _report = null;
  let _tab = 'all';
  let _running = false;
  let _autoRan = false;

  const el = id => document.getElementById(id);
  const SEV_LABEL = { critical: 'Critical', warning: 'Warning', info: 'Info', ok: 'Passed' };
  const LEVEL = {
    good: ['Looking good', 'No serious risks found.'],
    needs_attention: ['Needs attention', 'Some risks should be fixed.'],
    at_risk: ['At risk', 'Fix the critical issues first.'],
  };

  function post(path, body, timeout = 120000) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeout);
    return fetch(path, {
      method: 'POST', cache: 'no-store', signal: ctrl.signal,
      headers: { 'X-Internet-Monitor': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    }).then(async res => {
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }).catch(err => { throw err.name === 'AbortError' ? new Error('request timed out') : err; })
      .finally(() => clearTimeout(timer));
  }

  function init() {
    const live = DataSource.mode() === 'live';
    el('sec-unavailable').hidden = live;
    el('sec-content').hidden = !live;
    if (!live) return;
    el('btn-sec-scan').addEventListener('click', () => runCheck());
    el('sec-show-ok').addEventListener('change', render);
    try { el('sec-identify').checked = localStorage.getItem('wm_sec_identify') !== '0'; } catch (_) { /* no storage */ }
    el('sec-identify').addEventListener('change', e => {
      try { localStorage.setItem('wm_sec_identify', e.target.checked ? '1' : '0'); } catch (_) { /* no storage */ }
    });
    // Restore the last report the server holds (e.g. after a page reload).
    DataSource.fetchJSON('api/v1/security/report').then(r => { _report = r; render(); }).catch(() => {});
  }

  function show() {
    if (DataSource.mode() !== 'live') return;
    loadAlerts();
    if (!_report && !_autoRan && !_running) { // first visit: a quick check without re-scanning devices
      _autoRan = true;
      runCheck({ quick: true });
    }
  }

  async function runCheck({ quick = false } = {}) {
    if (_running) return;
    _running = true;
    const btn = el('btn-sec-scan');
    btn.disabled = true;
    const identify = !quick && el('sec-identify').checked;
    try {
      if (identify) {
        btn.lastChild.textContent = ' Checking devices…';
        await post('api/v1/devices/scan', { probe: false, identify: true }, 150000);
      }
      btn.lastChild.textContent = ' Checking…';
      el('sec-checked').textContent = 'Checking attack signs, router port forwards, firewall, services and DNS (about 10 s)…';
      _report = await post('api/v1/security/scan', {});
      render();
      loadAlerts();
      const s = _report.summary;
      const issues = s.critical + s.warning;
      if (issues) Toast.warning('Security check complete', `${issues} issue(s) to fix`);
      else Toast.success('Security check complete', 'No serious risks found');
    } catch (err) {
      el('sec-checked').textContent = `Check failed: ${err.message}`;
      Toast.error('Security check failed', err.message);
    } finally {
      _running = false;
      btn.disabled = false;
      btn.lastChild.textContent = ' Run security check';
    }
  }

  function renderHero() {
    const r = _report;
    const s = r.summary;
    const ring = el('sec-ring');
    const circumference = 2 * Math.PI * 52;
    ring.style.strokeDasharray = `${circumference}`;
    ring.style.strokeDashoffset = `${circumference * (1 - r.score / 100)}`;
    el('sec-score').className = `sec-score level-${r.level}`;
    el('sec-score-value').textContent = r.score;
    const [title, sub] = LEVEL[r.level] || ['', ''];
    el('sec-level').innerHTML = `${escapeHTML(title)} <span class="muted small">${escapeHTML(sub)}</span>`;
    el('sec-counts').innerHTML = ['critical', 'warning', 'info', 'ok']
      .map(k => `<span class="sec-count sev-${k}"><strong>${escapeHTML(s[k] || 0)}</strong> ${escapeHTML(SEV_LABEL[k])}</span>`).join('');
    const when = r.checked_at ? formatDateTime(new Date(r.checked_at * 1000)) : '';
    el('sec-checked').textContent = `Last checked ${when} · took ${r.duration_s} s`;
    const issues = s.critical + s.warning;
    const badge = el('security-badge');
    badge.textContent = issues;
    badge.dataset.count = issues;
    badge.classList.toggle('badge-warn', !s.critical && issues > 0);
  }

  function renderTabs(visible) {
    const cats = [{ id: 'all', title: 'All' }, ..._report.categories];
    el('sec-tabs').innerHTML = cats.map(c => {
      const items = _report.findings.filter(f => (c.id === 'all' || f.category === c.id));
      const issues = items.filter(f => f.severity === 'critical' || f.severity === 'warning').length;
      return `<button type="button" role="tab" class="sec-tab${c.id === _tab ? ' active' : ''}" data-tab="${escapeHTML(c.id)}"
        aria-selected="${c.id === _tab}">${escapeHTML(c.title)}${issues ? ` <span class="sec-tab-count">${issues}</span>` : ''}</button>`;
    }).join('');
    el('sec-tabs').querySelectorAll('[data-tab]').forEach(b => b.addEventListener('click', () => {
      _tab = b.dataset.tab;
      render();
    }));
    return visible;
  }

  function findingCard(f) {
    const cat = (_report.categories.find(c => c.id === f.category) || {}).title || f.category;
    const tipLabel = f.severity === 'ok' ? 'Tip' : 'How to fix';
    return `
      <article class="sec-finding sev-${escapeHTML(f.severity)}">
        <header class="sec-finding-head">
          <span class="sec-sev sev-${escapeHTML(f.severity)}">${escapeHTML(SEV_LABEL[f.severity] || f.severity)}</span>
          <h3>${escapeHTML(f.title)}</h3>
          <span class="sec-cat">${escapeHTML(cat)}</span>
        </header>
        ${f.evidence?.length ? `<ul class="sec-evidence">${f.evidence.map(e => `<li>${escapeHTML(e)}</li>`).join('')}</ul>` : ''}
        ${f.why ? `<p class="sec-why"><strong>Why it matters:</strong> ${escapeHTML(f.why)}</p>` : ''}
        ${f.fix?.length ? `<div class="sec-fix"><strong>${tipLabel}:</strong><ol>${f.fix.map(s => `<li>${escapeHTML(s)}</li>`).join('')}</ol></div>` : ''}
        ${f.fix_command ? `<div class="sec-cmd"><span class="small muted">Run in ${escapeHTML(f.fix_command.shell)}:</span>
            <code>${escapeHTML(f.fix_command.command)}</code>
            <button type="button" class="btn btn-outline btn-sm" data-copy="${escapeHTML(f.fix_command.command)}">Copy</button></div>` : ''}
        ${f.action ? `<div class="sec-action"><button type="button" class="btn btn-danger btn-sm" data-fix="${escapeHTML(f.id)}">${escapeHTML(f.action.label)}</button>
            <span class="small muted">Asks the router to close this port forward.</span></div>` : ''}
      </article>`;
  }

  function render() {
    if (!_report) return;
    renderHero();
    const showOk = el('sec-show-ok').checked;
    const items = _report.findings.filter(f => (_tab === 'all' || f.category === _tab) && (showOk || f.severity !== 'ok'));
    renderTabs();
    const box = el('sec-findings');
    const hiddenOk = _report.findings.filter(f => (_tab === 'all' || f.category === _tab) && f.severity === 'ok').length;
    box.innerHTML = items.length ? items.map(findingCard).join('')
      : `<div class="empty-state">Nothing to fix here${hiddenOk && !showOk ? ` · ${hiddenOk} check(s) passed` : ''}.</div>`;
    box.querySelectorAll('[data-copy]').forEach(b => b.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(b.dataset.copy);
        Toast.success('Copied', 'Paste it into the shell shown');
      } catch (_) { Toast.error('Copy failed', 'Select the command and copy it by hand'); }
    }));
    box.querySelectorAll('[data-fix]').forEach(b => b.addEventListener('click', () => applyFix(b.dataset.fix, b)));
    el('sec-limits').innerHTML = (_report.limitations || []).map(l => `<li>${escapeHTML(l)}</li>`).join('');
  }

  async function applyFix(id, btn) {
    const f = _report.findings.find(x => x.id === id);
    if (!f || !f.action) return;
    if (!confirm(`${f.action.label}?\n\n${f.title}\n\nThe program that opened it may open it again; turn off its port-forwarding option or UPnP on the router.`)) return;
    btn.disabled = true;
    try {
      const res = await post('api/v1/security/fix', { action: f.action.type, mapping: f.action.mapping });
      if (!res.ok) throw new Error(res.error || 'the router refused');
      Toast.success('Port forward removed', f.title);
      _report = await DataSource.fetchJSON('api/v1/security/report');
      render();
    } catch (err) {
      Toast.error('Could not remove it', err.message);
      btn.disabled = false;
    }
  }

  async function loadAlerts() {
    const box = el('sec-alerts');
    try {
      const { alerts } = await DataSource.fetchJSON('api/v1/alerts');
      const sec = alerts.filter(a => ['security', 'new_device'].includes(a.type)).slice(-8).reverse();
      box.innerHTML = sec.length ? sec.map(a => `
        <div class="diag-finding ${a.severity === 'critical' ? 'diag-critical' : a.severity === 'warning' ? 'diag-warning' : 'diag-info'}${a.acknowledged ? ' acked' : ''}">
          <div class="diag-title"><span class="diag-sev">${escapeHTML(a.severity.toUpperCase())}</span> ${escapeHTML(a.title)}
            <span class="muted small">· ${escapeHTML(formatDateTime(new Date(a.ts * 1000)))}</span></div>
          <div class="small">${escapeHTML(a.detail)}</div>
        </div>`).join('') : '<div class="empty-state">No security alerts.</div>';
    } catch (err) {
      box.innerHTML = `<div class="empty-state">Alerts unavailable: ${escapeHTML(err.message)}</div>`;
    }
  }

  return { init, show, runCheck };
})();
