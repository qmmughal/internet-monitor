/**
 * insights.js — Network Black Box, Application Readiness and Verified Repairs views.
 *
 * Backed by the local API (internet_monitor/incidents.py, readiness.py, repairs.py). Without
 * the local server these pages explain what they need instead of showing simulated data.
 * Every value from the API is escaped before it is inserted into the page.
 */

'use strict';

const Insights = (() => {
  const el = id => document.getElementById(id);
  const live = () => DataSource.mode() === 'live';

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

  function dur(s) {
    if (s === null || s === undefined) return 'ongoing';
    s = Math.round(s);
    if (s >= 3600) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
    if (s >= 60) return `${Math.floor(s / 60)} min ${s % 60} s`;
    return `${s} s`;
  }
  const when = ts => (ts ? escapeHTML(formatDateTime(new Date(ts * 1000))) : '—');
  const SEV = { critical: 'diag-critical', high: 'diag-critical', medium: 'diag-warning', low: 'diag-info' };
  const STATUS = { ready: 'ok', degraded: 'warning', not_ready: 'critical', unknown: 'info' };

  function setupGate(prefix) {
    el(`${prefix}-unavailable`).hidden = live();
    el(`${prefix}-content`).hidden = !live();
    return live();
  }

  /* ══ Network Black Box ═══════════════════════════════════════ */
  const BlackBox = (() => {
    let _chart = null;
    let _items = [];
    let _selected = new Set();

    function init() {
      if (!setupGate('bb')) return;
      el('bb-window').addEventListener('change', load);
      el('bb-kind').addEventListener('change', load);
      el('btn-bb-refresh').addEventListener('click', load);
      el('bb-tbody').addEventListener('click', e => {
        const btn = e.target.closest('button[data-replay]');
        if (btn) replay(btn.dataset.replay);
      });
      el('bb-tbody').addEventListener('change', e => {
        if (!e.target.matches('input[data-pick]')) return;
        if (e.target.checked) _selected.add(e.target.dataset.pick); else _selected.delete(e.target.dataset.pick);
        renderCompare();
      });
    }

    async function load() {
      const tbody = el('bb-tbody');
      tbody.innerHTML = '<tr><td colspan="7" class="empty-state scanning">Loading incidents…</td></tr>';
      const kind = el('bb-kind').value;
      try {
        const res = await DataSource.fetchJSON(
          `api/v1/incidents?window=${encodeURIComponent(el('bb-window').value)}${kind ? `&kind=${encodeURIComponent(kind)}` : ''}`);
        _items = res.incidents;
        el('bb-note').textContent = res.persistent
          ? 'Recorded on disk; kept across restarts.'
          : 'Storage is off: incidents are kept in memory only.';
        const active = _items.filter(i => ['detected', 'ongoing'].includes(i.state));
        el('bb-active').innerHTML = active.length
          ? active.map(i => `<div class="diag-finding ${SEV[i.severity] || 'diag-warning'}"><div class="diag-title">
              Happening now: ${escapeHTML(i.title)} <span class="muted small">since ${when(i.started_ts)}</span></div></div>`).join('')
          : '<div class="diag-finding diag-ok"><div class="diag-title">No incident in progress.</div></div>';
        tbody.innerHTML = _items.length ? _items.map(i => `<tr>
            <td><input type="checkbox" data-pick="${escapeHTML(i.incident_id)}" aria-label="Select for comparison"
              ${_selected.has(i.incident_id) ? 'checked' : ''}></td>
            <td class="mono small">${when(i.started_ts)}</td>
            <td>${escapeHTML(dur(i.duration_s))}</td>
            <td><span class="sev-dot ${SEV[i.severity] || ''}"></span>${escapeHTML(i.title)}</td>
            <td><span class="mode-pill">${escapeHTML(i.state)}</span></td>
            <td class="small">${escapeHTML(i.suspected_root_cause || '—')}
              <span class="muted">(${escapeHTML(i.confidence || 'low')})</span></td>
            <td><button type="button" class="btn btn-outline btn-sm" data-replay="${escapeHTML(i.incident_id)}">Replay</button></td>
          </tr>`).join('')
          : '<tr><td colspan="7" class="empty-state">No incidents in this period. Incidents are recorded automatically while the monitor runs.</td></tr>';
        renderCompare();
      } catch (err) {
        tbody.innerHTML = `<tr><td colspan="7" class="empty-state">Unavailable: ${escapeHTML(err.message)}</td></tr>`;
      }
    }

    function hypothesesHTML(inc) {
      return (inc.hypotheses || []).map(h => `
        <div class="diag-finding ${h.confidence === 'high' ? 'diag-warning' : 'diag-info'}">
          <div class="diag-title">${escapeHTML(h.cause)} <span class="muted small">confidence: ${escapeHTML(h.confidence)}</span></div>
          <ul class="diag-evidence">
            ${(h.supporting || []).map(x => `<li>✔ ${escapeHTML(x)}</li>`).join('')}
            ${(h.contradicting || []).map(x => `<li>✘ ${escapeHTML(x)}</li>`).join('')}
          </ul>
          ${h.next_step ? `<div class="small">Next step: ${escapeHTML(h.next_step)}</div>` : ''}
          ${(h.repair_ids || []).length ? `<div class="small"><a class="link" href="#repairs">Repairs that may help: ${h.repair_ids.map(escapeHTML).join(', ')}</a></div>` : ''}
        </div>`).join('') || '<div class="small muted">Not enough evidence for a hypothesis.</div>';
    }

    async function replay(id) {
      const panel = el('bb-replay');
      panel.hidden = false;
      el('bb-replay-body').innerHTML = '<div class="empty-state scanning">Loading the recording…</div>';
      try {
        const [inc, tl] = await Promise.all([
          DataSource.fetchJSON(`api/v1/incidents/${encodeURIComponent(id)}`),
          DataSource.fetchJSON(`api/v1/incidents/${encodeURIComponent(id)}/timeline`),
        ]);
        el('bb-replay-title').textContent = `${inc.title} — ${dur(inc.duration_s)}`;
        const base = `api/v1/incidents/${encodeURIComponent(id)}/export`;
        el('bb-replay-body').innerHTML = `
          <div class="small muted">${when(inc.started_ts)} → ${inc.ended_ts ? when(inc.ended_ts) : 'ongoing'} ·
            state ${escapeHTML(inc.state)} · ${escapeHTML((inc.monitoring_coverage || {}).samples ?? '?')} samples ·
            ${(tl.gaps || []).length} monitoring gap(s)</div>
          <div class="export-row">Export (names and addresses removed):
            <a class="link" href="${base}?format=html" download>HTML report</a> ·
            <a class="link" href="${base}?format=pdf" download>PDF</a> ·
            <a class="link" href="${base}?format=md" download>Markdown</a> ·
            <a class="link" href="${base}?format=json" download>OIIF JSON</a> ·
            <a class="link" href="${base}?format=csv" download>CSV</a></div>
          <h3 class="sub-title">What was observed</h3>
          <ul class="diag-evidence">${(inc.observations || []).map(o => `<li>${escapeHTML(o)}</li>`).join('') || '<li>No individual observations.</li>'}</ul>
          <h3 class="sub-title">Suspected causes <span class="muted small">(not proven)</span></h3>
          ${hypothesesHTML(inc)}
          <h3 class="sub-title">Events in the window</h3>
          <ul class="diag-evidence">${(tl.events || []).map(e => `<li>${when(e.ts)} ${escapeHTML(e.detail || e.type)}</li>`).join('') || '<li>None.</li>'}</ul>`;
        drawTimeline(inc, tl);
      } catch (err) {
        el('bb-replay-body').innerHTML = `<div class="empty-state">Unavailable: ${escapeHTML(err.message)}</div>`;
      }
    }

    function drawTimeline(inc, tl) {
      const ctx = el('bb-chart');
      if (!ctx || typeof Chart === 'undefined') return;
      const samples = tl.samples || [];
      const labels = samples.map(s => formatTime(new Date(s.ts * 1000)));
      const startIdx = samples.findIndex(s => s.ts >= inc.started_ts);
      let endIdx = inc.ended_ts ? samples.findIndex(s => s.ts >= inc.ended_ts) : samples.length - 1;
      if (endIdx < 0) endIdx = samples.length - 1;
      const shade = {
        id: 'incidentShade',
        beforeDatasetsDraw(chart) {
          if (startIdx < 0) return;
          const { ctx: c, chartArea: a, scales: { x } } = chart;
          c.save();
          c.fillStyle = ChartManager.color('--accent-danger', 0.12);
          const x0 = x.getPixelForValue(startIdx);
          const x1 = x.getPixelForValue(Math.max(startIdx, endIdx));
          c.fillRect(x0, a.top, Math.max(2, x1 - x0), a.bottom - a.top);
          c.restore();
        },
      };
      if (_chart) _chart.destroy();
      const line = (label, key, color, axis = 'ms') => ({
        label, data: samples.map(s => s[key]), themeColor: color, borderWidth: 2, pointRadius: 0,
        spanGaps: false, yAxisID: axis, tension: 0.2,
      });
      _chart = new Chart(ctx, {
        type: 'line',
        data: {
          labels,
          datasets: [
            line('Internet ms', 'internet_ms', '--accent'),
            line('Router ms', 'gateway_ms', '--accent-3'),
            line('DNS ms', 'dns_ms', '--accent-2'),
            line('Signal dBm', 'signal_dbm', '--accent-warn', 'dbm'),
          ].map(ChartManager.paintDataset),
        },
        plugins: [shade],
        options: {
          responsive: true, maintainAspectRatio: false, animation: false,
          interaction: { mode: 'index', intersect: false },
          scales: {
            x: { ticks: { maxTicksLimit: 8, font: { size: 10 } }, grid: { display: false } },
            ms: { position: 'left', beginAtZero: true, title: { display: true, text: 'ms' } },
            dbm: { position: 'right', suggestedMin: -90, suggestedMax: -30, grid: { display: false },
              title: { display: true, text: 'dBm' } },
          },
          plugins: { legend: { position: 'top', labels: { boxWidth: 10, font: { size: 11 } } } },
        },
      });
    }

    function renderCompare() {
      const picked = _items.filter(i => _selected.has(i.incident_id));
      const card = el('bb-compare');
      card.hidden = picked.length < 2;
      if (picked.length < 2) return;
      const row = (label, fn) => `<tr><th scope="row">${escapeHTML(label)}</th>${picked.map(i => `<td>${escapeHTML(fn(i) ?? '—')}</td>`).join('')}</tr>`;
      el('bb-compare-table').innerHTML = `<thead><tr><th></th>${picked.map(i => `<th scope="col">${when(i.started_ts)}</th>`).join('')}</tr></thead><tbody>
        ${row('Incident', i => i.title)}
        ${row('Duration', i => dur(i.duration_s))}
        ${row('Worst internet latency (ms)', i => (i.peak || {}).internet_ms)}
        ${row('Worst router loss (%)', i => (i.peak || {}).gateway_loss_pct)}
        ${row('Weakest signal (dBm)', i => (i.peak || {}).signal_dbm)}
        ${row('Normal internet latency (ms)', i => ((i.baseline || {}).internet_ms || {}).median)}
        ${row('Most likely cause', i => i.suspected_root_cause)}
        ${row('Interfaces', i => (i.affected_interfaces || []).map(x => x.type).join(', '))}
        ${row('Relapses', i => i.relapses)}</tbody>`;
    }

    return { init, show: () => live() && load() };
  })();

  /* ══ Application Readiness ═══════════════════════════════════ */
  const Readiness = (() => {
    let _running = false;
    let _trend = null;
    let _hist = {};

    function init() {
      if (!setupGate('ar')) return;
      el('btn-ar-run').addEventListener('click', run);
      el('ar-trend-profile').addEventListener('change', drawTrend);
      DataSource.fetchJSON('api/v1/applications/readiness').then(render).catch(() => {});
    }

    async function run() {
      if (_running) return;
      _running = true;
      const btn = el('btn-ar-run');
      btn.disabled = true;
      btn.textContent = 'Checking…';
      el('ar-results').innerHTML = '<div class="empty-state scanning">Checking every profile (about 10 seconds)…</div>';
      try {
        render(await post('api/v1/applications/readiness', {}));
      } catch (err) {
        el('ar-results').innerHTML = `<div class="empty-state">Check failed: ${escapeHTML(err.message)}</div>`;
      } finally {
        _running = false;
        btn.disabled = false;
        btn.textContent = 'Check now';
      }
    }

    async function render(res) {
      if (!res || !res.results) return;
      let hist = {};
      try {
        const h = await DataSource.fetchJSON('api/v1/applications/readiness/history?window=604800');
        _hist = {};
        h.history.slice().sort((a, b) => a.ts - b.ts).forEach(x => {
          (hist[x.profile] = hist[x.profile] || []).push(x.score);
          (_hist[x.profile] = _hist[x.profile] || []).push(x);
        });
      } catch (_) { hist = {}; _hist = {}; }
      const sel = el('ar-trend-profile');
      const keep = sel.value;
      const names = Object.fromEntries(res.results.map(r => [r.profile, r.name]));
      const withData = Object.keys(_hist).filter(p => _hist[p].length > 1);
      sel.innerHTML = withData.map(p => `<option value="${escapeHTML(p)}">${escapeHTML(names[p] || p)}</option>`).join('');
      if (withData.includes(keep)) sel.value = keep;
      el('ar-trend-card').hidden = !withData.length;
      drawTrend();
      el('ar-time').textContent = `Checked ${formatDateTime(new Date(res.results[0] ? res.results[0].ts * 1000 : Date.now()))}`;
      el('ar-results').innerHTML = res.results.map(r => {
        const m = r.measured || {};
        const trend = (hist[r.profile] || []).filter(v => v !== null).slice(-8);
        return `<div class="ready-card diag-finding diag-${STATUS[r.status] || 'info'}">
          <div class="ready-head"><span class="diag-title">${escapeHTML(r.name)}</span>
            <span class="ready-score">${r.score === null ? '—' : escapeHTML(r.score)}</span></div>
          <div class="small">${escapeHTML(r.status.replace('_', ' '))} ·
            latency ${m.latency_ms ?? '—'} ms · jitter ${m.jitter_ms ?? '—'} ms · loss ${m.loss_pct ?? '—'}%</div>
          ${trend.length > 1 ? `<div class="small muted">Last scores: ${trend.map(escapeHTML).join(' · ')}</div>` : ''}
          ${(r.failed_required || []).concat(r.failed_optional || []).length
            ? `<div class="small warn-text">Failed: ${(r.failed_required || []).concat(r.failed_optional || []).map(escapeHTML).join(', ')}</div>` : ''}
          ${(r.advice || []).map(a => `<div class="small">→ ${escapeHTML(a)}</div>`).join('')}
          <details class="small"><summary>How this was measured</summary>
            <ul class="diag-evidence">${(r.endpoints || []).map(ep => `<li>${escapeHTML(ep.label)}${ep.required ? '' : ' (optional)'}:
              ${ep.stages.map(s => `${escapeHTML(s.stage)} ${s.ok ? '✔' : '✘'}${s.ms != null ? ` ${escapeHTML(s.ms)} ms` : ''}`).join(' · ')}</li>`).join('')}</ul>
            <div>Score: ${Object.entries(r.components || {}).map(([k, v]) => `${escapeHTML(k)} ${v === null ? 'n/a' : escapeHTML(v)} × ${escapeHTML((r.weights || {})[k] ?? 0)}`).join(' + ')}</div>
            <div class="muted">Limits: ${(r.limitations || []).map(escapeHTML).join(' ')}</div>
          </details>
        </div>`;
      }).join('');
      el('ar-note').textContent = res.note || '';
    }

    function drawTrend() {
      const ctx = el('ar-trend');
      const rows = _hist[el('ar-trend-profile').value] || [];
      if (!ctx || typeof Chart === 'undefined' || !rows.length) return;
      if (_trend) _trend.destroy();
      _trend = new Chart(ctx, {
        type: 'line',
        data: {
          labels: rows.map(r => formatDateTime(new Date(r.ts * 1000))),
          datasets: [ChartManager.paintDataset({ label: 'Score', data: rows.map(r => r.score), themeColor: '--accent',
            borderWidth: 2, pointRadius: 3, spanGaps: false, tension: 0.2 })],
        },
        options: {
          responsive: true, maintainAspectRatio: false, animation: false,
          scales: { x: { ticks: { maxTicksLimit: 6, font: { size: 10 } }, grid: { display: false } },
            y: { min: 0, max: 100, title: { display: true, text: 'score' } } },
          plugins: { legend: { display: false } },
        },
      });
    }

    return { init, show: () => {} };
  })();

  /* ══ Verified Repairs ════════════════════════════════════════ */
  const Repairs = (() => {
    let _attempt = null;

    function init() {
      if (!setupGate('rp')) return;
      el('rp-catalog').addEventListener('click', e => {
        const b = e.target.closest('button[data-prepare]');
        if (b) prepare(b.dataset.prepare);
      });
      el('rp-plan').addEventListener('click', e => {
        if (e.target.id === 'btn-rp-apply') apply();
        if (e.target.id === 'btn-rp-verify') verify();
        if (e.target.id === 'btn-rp-cancel') { _attempt = null; el('rp-plan').hidden = true; }
      });
    }

    async function load() {
      try {
        const res = await DataSource.fetchJSON('api/v1/repairs');
        el('rp-catalog').innerHTML = res.repairs.map(r => `
          <div class="diag-finding diag-info">
            <div class="diag-title">${escapeHTML(r.title)} <span class="muted small">${escapeHTML(r.mode)} · disruption: ${escapeHTML(r.disruption)}</span></div>
            <div class="small">${escapeHTML(r.description)}</div>
            ${r.blocked_reason ? `<div class="small warn-text">${escapeHTML(r.blocked_reason)}</div>`
              : `<button type="button" class="btn btn-outline btn-sm mt-2" data-prepare="${escapeHTML(r.id)}">${r.mode === 'guided' ? 'Show steps' : 'Prepare'}</button>`}
          </div>`).join('');
      } catch (err) {
        el('rp-catalog').innerHTML = `<div class="empty-state">Unavailable: ${escapeHTML(err.message)}</div>`;
      }
      loadHistory();
    }

    function measureHTML(m) {
      if (!m) return '—';
      const g = m.gateway || {}; const i = m.internet || {}; const d = m.dns || {};
      return `router ${g.median_ms ?? '—'} ms (${g.loss_pct ?? '—'}% loss) · internet ${i.median_ms ?? '—'} ms ·
        DNS ${d.ok ?? '—'}/${d.of ?? '—'} ok, ${d.median_ms ?? '—'} ms`;
    }

    async function prepare(id) {
      const box = el('rp-plan');
      box.hidden = false;
      box.innerHTML = '<div class="empty-state scanning">Measuring a baseline…</div>';
      try {
        _attempt = await post('api/v1/repairs/prepare', { repair_id: id });
        const p = _attempt.plan;
        box.innerHTML = `<div class="card-header"><span class="card-title">${escapeHTML(_attempt.title)}</span></div>
          <p class="small">${escapeHTML(_attempt.impact)}</p>
          <p class="small">Before: ${escapeHTML(measureHTML(_attempt.baseline))}</p>
          ${p.mode === 'guided'
            ? `<ol class="small">${p.steps.map(s => `<li>${escapeHTML(s)}</li>`).join('')}</ol>
               <p class="small muted">The app does not change anything for this repair. When you have done the steps, measure the effect.</p>
               <button type="button" class="btn btn-primary btn-sm" id="btn-rp-verify">I did this — measure now</button>`
            : `${p.command ? `<p class="small">Command: <code>${escapeHTML(p.command.join(' '))}</code></p>` : ''}
               <button type="button" class="btn btn-primary btn-sm" id="btn-rp-apply">Apply</button>`}
          <button type="button" class="btn btn-outline btn-sm" id="btn-rp-cancel">Cancel</button>
          <div id="rp-result"></div>`;
      } catch (err) {
        box.innerHTML = `<div class="empty-state">Cannot prepare: ${escapeHTML(err.message)}</div>`;
      }
    }

    async function apply() {
      if (!_attempt || !_attempt.confirm_token) return;
      if (!window.confirm(`Apply "${_attempt.title}"?\n\n${_attempt.impact}`)) return;
      el('rp-result').innerHTML = '<div class="empty-state scanning">Applying, then measuring again…</div>';
      try {
        showOutcome(await post('api/v1/repairs/execute',
          { attempt_id: _attempt.attempt_id, token: _attempt.confirm_token, confirm: true }));
      } catch (err) {
        el('rp-result').innerHTML = `<div class="empty-state">${escapeHTML(err.message)}</div>`;
      }
      _attempt.confirm_token = null;
      loadHistory();
    }

    async function verify() {
      if (!_attempt) return;
      el('rp-result').innerHTML = '<div class="empty-state scanning">Measuring…</div>';
      try {
        showOutcome(await post('api/v1/repairs/verify', { attempt_id: _attempt.attempt_id }));
      } catch (err) {
        el('rp-result').innerHTML = `<div class="empty-state">${escapeHTML(err.message)}</div>`;
      }
      loadHistory();
    }

    function showOutcome(rec) {
      if (rec.status === 'failed') {
        el('rp-result').innerHTML = `<div class="diag-finding diag-critical"><div class="diag-title">The repair failed</div>
          <div class="small mono">${escapeHTML((rec.result || {}).error || (rec.result || {}).output || '')}</div></div>`;
        return;
      }
      const v = (rec.verification || []).slice(-1)[0] || {};
      el('rp-result').innerHTML = `<div class="diag-finding ${rec.outcome === 'improved' ? 'diag-ok' : rec.outcome === 'worse' ? 'diag-critical' : 'diag-warning'}">
        <div class="diag-title">Outcome: ${escapeHTML((rec.outcome || 'applied').replace('_', ' '))}</div>
        <div class="small">After: ${escapeHTML(measureHTML(v.measurement))}</div>
        <ul class="diag-evidence">${(v.better || []).map(x => `<li>✔ ${escapeHTML(x)}</li>`).join('')}${(v.worse || []).map(x => `<li>✘ ${escapeHTML(x)}</li>`).join('')}</ul>
        <div class="small muted">${escapeHTML(v.note || '')}</div></div>`;
    }

    async function loadHistory() {
      try {
        const res = await DataSource.fetchJSON('api/v1/repairs/history?limit=30');
        el('rp-history').innerHTML = res.attempts.length ? res.attempts.map(r => {
          const v = (r.verification || []).slice(-1)[0];
          return `<tr><td class="mono small">${when(r.created_ts)}</td><td>${escapeHTML(r.title)}</td>
            <td>${escapeHTML(r.status)}</td><td>${escapeHTML(r.outcome || '—')}</td>
            <td class="small">${escapeHTML(measureHTML(r.baseline))}</td><td class="small">${v ? escapeHTML(measureHTML(v.measurement)) : '—'}</td></tr>`;
        }).join('') : '<tr><td colspan="6" class="empty-state">No repairs attempted yet.</td></tr>';
      } catch (err) {
        el('rp-history').innerHTML = `<tr><td colspan="6" class="empty-state">${escapeHTML(err.message)}</td></tr>`;
      }
    }

    return { init, show: () => live() && load() };
  })();

  function init() {
    BlackBox.init();
    Readiness.init();
    Repairs.init();
  }

  function show(section) {
    if (section === 'blackbox') BlackBox.show();
    if (section === 'readiness') Readiness.show();
    if (section === 'repairs') Repairs.show();
  }

  return { init, show };
})();
