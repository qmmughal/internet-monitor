/**
 * live.js — Dashboard features backed by the local API (`internet-monitor serve`)
 *
 * History, alerts, channel recommendations, device discovery, the throughput
 * test, the signal survey and plain-language explanations. In browser demo
 * mode none of this runs; the dashboard keeps its simulated behaviour.
 * Every value from the API is escaped before it is inserted into the page.
 */

'use strict';

const LiveFeatures = (() => {
  let _lastAlertId = 0;
  let _alertTimer = null;
  let _devices = [];

  const api = (path, opts) => DataSource.fetchJSON(path, opts);
  const post = (path, body, timeout = 60000) => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeout);
    return fetch(path, {
      method: 'POST',
      cache: 'no-store',
      signal: ctrl.signal,
      headers: { 'X-Internet-Monitor': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    }).then(async res => {
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }).catch(err => {
      throw err.name === 'AbortError' ? new Error('request timed out') : err;
    }).finally(() => clearTimeout(timer));
  };
  const el = id => document.getElementById(id);
  const fmt = (v, unit = '') => (v === null || v === undefined ? '—' : `${escapeHTML(v)}${unit}`);
  const SEV = { ok: 'diag-ok', info: 'diag-info', warning: 'diag-warning', critical: 'diag-critical' };

  function enabled() { return DataSource.usesApi(); }
  function isLive() { return DataSource.mode() === 'live'; }

  /* ── Setup ───────────────────────────────────────────────────── */
  async function init() {
    if (!enabled()) return;
    el('history-subtitle').textContent = 'Collected by the local server every few seconds. Kept in memory only — lost when the server stops.';
    el('history-stats-card').hidden = false;
    el('events-card').hidden = false;
    el('browser-rules').hidden = true;
    el('live-rules').hidden = false;
    if (isLive()) initDeviceControls();
    initAsk();
    initSurvey();
    refreshAlerts(true);
    _alertTimer = setInterval(() => refreshAlerts(false), 10000);
  }

  /* ── History ─────────────────────────────────────────────────── */
  async function refreshHistory() {
    try {
      const [hist, stats, events] = await Promise.all([
        api('api/v1/history?window=3600&limit=720'),
        api('api/v1/history/stats?window=3600'),
        api('api/v1/events?window=86400'),
      ]);
      const entries = hist.samples.filter(s => s.signal_dbm != null)
        .map(s => ({ ts: s.ts * 1000, signal: s.signal_dbm }));
      ChartManager.initHistoryChart(entries);
      renderHistoryTable(hist.samples);
      renderStats(stats);
      renderEvents(events.events);
      renderRules(stats.thresholds);
    } catch (err) {
      el('history-stats').innerHTML = `<div class="empty-state">History unavailable: ${escapeHTML(err.message)}</div>`;
    }
  }

  function renderHistoryTable(samples) {
    const tbody = el('history-tbody');
    const rows = [...samples].reverse().slice(0, 100);
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty-state">No samples yet — the server samples every few seconds.</td></tr>';
      return;
    }
    const label = { live: 'Live', estimated: 'Estimated', simulated: 'Simulated', unavailable: 'Unavailable' };
    tbody.innerHTML = rows.map(s => {
      const mode = s.signal_mode || s.mode;
      const sig = s.signal_dbm;
      return `<tr>
        <td class="mono small">${escapeHTML(formatDateTime(new Date(s.ts * 1000)))}</td>
        <td>${s.ssid ? escapeHTML(s.ssid) : '<span class="muted">—</span>'}</td>
        <td class="mono">${sig == null ? '—' : escapeHTML(sig)}</td>
        <td>${sig == null ? '—' : `<span class="quality-pill quality-${SignalUtils.qualityClass(sig)}">${SignalUtils.dbmToPercent(sig)}%</span>`}</td>
        <td>${fmt(s.channel)}</td>
        <td>${fmt(s.band)}</td>
        <td><span class="mode-pill mode-${escapeHTML(mode)}">${escapeHTML(label[mode] || mode)}</span></td>
      </tr>`;
    }).join('');
  }

  function renderStats(data) {
    const st = data.stats;
    const base = data.baseline || {};
    const tile = (title, m, unit) => {
      const s = st[m];
      const b = base[m];
      const change = b ? `<div class="small muted">${b.change >= 0 ? '+' : ''}${escapeHTML(b.change)}${unit} vs previous hour</div>` : '';
      return `<div class="stat-tile">
        <div class="stat-title">${escapeHTML(title)}</div>
        <div class="stat-value">${s ? `${escapeHTML(s.p50)}${unit}` : '—'}</div>
        <div class="small muted">${s ? `median · min ${escapeHTML(s.min)} · max ${escapeHTML(s.max)} · p95 ${escapeHTML(s.p95)}` : 'no data yet'}</div>
        ${change}
      </div>`;
    };
    el('history-stats').innerHTML = [
      tile('Signal', 'signal_dbm', ' dBm'),
      tile('Router latency', 'gateway_ms', ' ms'),
      tile('Internet latency', 'internet_ms', ' ms'),
      tile('DNS lookup', 'dns_ms', ' ms'),
    ].join('');
    const notes = [`${st.samples} samples`];
    if (st.connected_pct != null) notes.push(`connected ${st.connected_pct}%`);
    if (st.estimated_signal_samples) notes.push(`${st.estimated_signal_samples} estimated`);
    if (st.simulated_samples) notes.push(`${st.simulated_samples} SIMULATED`);
    if (data.collector && !data.collector.running) notes.push('collector stopped');
    if (data.collector && data.collector.last_error) notes.push(`collector error: ${data.collector.last_error}`);
    el('history-stats-note').textContent = notes.join(' · ');
  }

  function renderEvents(events) {
    const list = el('events-list');
    const recent = [...events].reverse().slice(0, 20);
    list.innerHTML = recent.length
      ? recent.map(e => `<div class="diag-finding ${e.type === 'disconnect' ? 'diag-warning' : 'diag-info'}">
          <div class="diag-title"><span class="diag-sev">${escapeHTML(e.type.replace('_', ' ').toUpperCase())}</span>
          ${escapeHTML(e.detail)}</div>
          <div class="small muted">${escapeHTML(formatDateTime(new Date(e.ts * 1000)))}</div></div>`).join('')
      : '<div class="empty-state">No roaming or disconnect events in the last 24 hours.</div>';
  }

  function renderRules(th) {
    if (!th) return;
    el('live-rules').innerHTML = `
      <div class="small">Live alerts are raised by the server from real measurements using these thresholds
      (edit <code>config.json</code> to change them):</div>
      <ul class="diag-evidence">
        <li>Weak signal: below ${escapeHTML(th.weak_signal_dbm)} dBm for 3 samples</li>
        <li>Sudden drop: ${escapeHTML(th.signal_drop_db)} dB below the recent median</li>
        <li>Latency spike: ${escapeHTML(th.latency_spike_factor)}× the recent median and ≥ ${escapeHTML(th.latency_min_ms)} ms</li>
        <li>Slow DNS: over ${escapeHTML(th.dns_slow_ms)} ms three times in a row</li>
        <li>Repeated disconnects: ${escapeHTML(th.disconnects_per_hour)} or more per hour</li>
        <li>New devices: from device scans</li>
      </ul>`;
  }

  function exportHistory(format) {
    const a = document.createElement('a');
    a.href = `api/v1/history/export?format=${format === 'json' ? 'json' : 'csv'}`;
    a.download = '';
    a.click();
  }

  async function clearHistory() {
    if (!confirm('Delete all history and alerts held by the server?')) return false;
    await post('api/v1/history/clear');
    await refreshHistory();
    return true;
  }

  /* ── Alerts ──────────────────────────────────────────────────── */
  async function refreshAlerts(initial) {
    let data;
    try { data = await api('api/v1/alerts'); } catch (_) { return; }
    const alerts = data.alerts || [];
    const active = alerts.filter(a => !a.acknowledged);
    const badge = el('alert-badge');
    badge.textContent = active.length > 9 ? '9+' : active.length;
    badge.style.display = active.length ? '' : 'none';
    if (!initial) {
      alerts.filter(a => a.id > _lastAlertId).forEach(a =>
        Toast[a.severity === 'critical' ? 'error' : a.severity === 'warning' ? 'warning' : 'info'](
          a.simulated ? `${a.title} (simulated)` : a.title, a.detail));
    }
    _lastAlertId = alerts.reduce((m, a) => Math.max(m, a.id), _lastAlertId);
    if (State.currentSection === 'alerts') renderAlerts(alerts);
  }

  function renderAlerts(alerts) {
    const list = el('alerts-list');
    const recent = [...alerts].reverse().slice(0, 50);
    if (!recent.length) {
      list.innerHTML = '<div class="empty-state">No alerts. The server raises alerts from real measurements.</div>';
      return;
    }
    list.innerHTML = recent.map(a => `
      <div class="diag-finding ${SEV[a.severity] || 'diag-info'}${a.acknowledged ? ' acked' : ''}">
        <div class="diag-title"><span class="diag-sev">${escapeHTML(a.severity.toUpperCase())}</span> ${escapeHTML(a.title)}
          ${a.simulated ? '<span class="sim-tag">Simulated</span>' : ''}
          <span class="muted small">${escapeHTML(formatTime(new Date(a.ts * 1000)))}</span></div>
        <div class="small">${escapeHTML(a.detail)}</div>
        ${a.evidence && a.evidence.length ? `<ul class="diag-evidence">${a.evidence.map(e => `<li>${escapeHTML(e)}</li>`).join('')}</ul>` : ''}
        ${a.acknowledged ? '<div class="small muted">Acknowledged</div>'
          : `<div><button type="button" class="btn btn-outline btn-sm" data-ack="${Number(a.id)}">Acknowledge</button></div>`}
      </div>`).join('');
    list.querySelectorAll('[data-ack]').forEach(btn => btn.addEventListener('click', async () => {
      await post('api/v1/alerts/ack', { id: Number(btn.dataset.ack) });
      refreshAlerts(true).then(() => api('api/v1/alerts').then(d => renderAlerts(d.alerts)));
    }));
  }

  async function showAlerts() {
    const data = await api('api/v1/alerts').catch(() => ({ alerts: [] }));
    renderAlerts(data.alerts);
  }

  async function clearAlerts() {
    await post('api/v1/alerts/clear');
    await refreshAlerts(true);
    renderAlerts([]);
  }

  /* ── Channels ────────────────────────────────────────────────── */
  async function renderChannels() {
    const out = el('channel-result');
    let data;
    try { data = await api('api/v1/channels', { timeout: 30000 }); } catch (err) {
      out.innerHTML = `<div class="empty-state">Channel analysis unavailable: ${escapeHTML(err.message)}</div>`;
      return;
    }
    if (data.mode === 'unavailable') {
      out.innerHTML = `<div class="empty-state">Channel analysis unavailable: ${escapeHTML(data.error || '')}</div>`;
      return;
    }
    const parts = Object.entries(data.bands)
      .filter(([, b]) => b.access_points || b.your_channels.length)
      .map(([band, b]) => {
        const rec = b.recommendation;
        let body;
        if (b.recommendation_withheld) body = `<div class="small">${escapeHTML(b.recommendation_withheld)}</div>`;
        else if (rec) body = `<div class="small"><strong>${rec.channel ? `Suggested channel ${escapeHTML(rec.channel)}` : 'Any channel'}:</strong> ${escapeHTML(rec.reason)} <span class="muted">(confidence: ${escapeHTML(rec.confidence)})</span></div>`;
        else body = '<div class="small muted">Not enough data.</div>';
        const yours = b.your_channels.length ? ` · yours on ${b.your_channels.map(escapeHTML).join(', ')}` : '';
        return `<div class="diag-finding diag-info"><div class="diag-title">${escapeHTML(band)}
          <span class="muted small">${escapeHTML(b.access_points)} access points${yours}</span></div>${body}</div>`;
      });
    out.innerHTML = (parts.join('') || '<div class="empty-state">No access points in the scan.</div>')
      + `<div class="small muted">${escapeHTML(data.method)}</div>`
      + `<ul class="diag-evidence">${data.assumptions.map(a => `<li>${escapeHTML(a)}</li>`).join('')}</ul>`;
  }

  /* ── Devices ─────────────────────────────────────────────────── */
  const DEVICE_TYPES = {
    router: 'Router / gateway', network: 'Network equipment', computer: 'Computer', this_computer: 'This computer',
    phone: 'Phone', tablet: 'Tablet', tv: 'TV / streaming', speaker: 'Smart speaker', printer: 'Printer',
    camera: 'Camera', console: 'Game console', nas: 'NAS / server', iot: 'Smart home / IoT', vm: 'Virtual machine',
    unknown: 'Unknown',
  };
  const svg = body => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
  const TYPE_ICONS = {
    router: svg('<rect x="2" y="14" width="20" height="7" rx="2"/><path d="M6 17.5h.01M10 17.5h.01M8 14V9M16 14V9M5 6.5a10 10 0 0 1 14 0"/>'),
    network: svg('<rect x="9" y="2" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="16" y="16" width="6" height="6" rx="1"/><path d="M12 8v4M5 16v-2h14v2"/>'),
    computer: svg('<rect x="2" y="4" width="20" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>'),
    this_computer: svg('<rect x="2" y="4" width="20" height="13" rx="2"/><path d="M8 21h8M12 17v4M8.5 10.5l2.5 2.5 4.5-4.5"/>'),
    phone: svg('<rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M11 18h2"/>'),
    tablet: svg('<rect x="4" y="2" width="16" height="20" rx="2"/><path d="M11 18h2"/>'),
    tv: svg('<rect x="2" y="5" width="20" height="13" rx="2"/><path d="M8 22h8M9 2l3 3 3-3"/>'),
    speaker: svg('<rect x="5" y="2" width="14" height="20" rx="3"/><circle cx="12" cy="14" r="3.5"/><path d="M12 6h.01"/>'),
    printer: svg('<path d="M6 9V2h12v7"/><rect x="2" y="9" width="20" height="8" rx="2"/><rect x="6" y="14" width="12" height="8"/>'),
    camera: svg('<path d="M23 7l-7 5 7 5V7z"/><rect x="1" y="5" width="15" height="14" rx="2"/>'),
    console: svg('<rect x="2" y="7" width="20" height="11" rx="5"/><path d="M7 11v3M5.5 12.5h3M15 12h.01M18 13h.01"/>'),
    nas: svg('<rect x="3" y="3" width="18" height="8" rx="2"/><rect x="3" y="13" width="18" height="8" rx="2"/><path d="M7 7h.01M7 17h.01"/>'),
    iot: svg('<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/>'),
    vm: svg('<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M7 8l3 3-3 3M13 14h4"/>'),
    unknown: svg('<circle cx="12" cy="12" r="10"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 2.5-3 4.5M12 17.5h.01"/>'),
  };
  const WEB_PORTS = [80, 8080, 443, 8443, 5000, 5001, 8123, 32400];

  function initDeviceControls() {
    el('probe-label').hidden = false;
    el('identify-label').hidden = false;
    const ident = el('device-identify');
    try { ident.checked = localStorage.getItem('wm_identify') !== '0'; } catch (_) { /* storage unavailable */ }
    ident.addEventListener('change', () => {
      try { localStorage.setItem('wm_identify', ident.checked ? '1' : '0'); } catch (_) { /* storage unavailable */ }
    });
    el('device-type-filter').addEventListener('change', () => renderDevices());
    el('device-sort').addEventListener('change', () => renderDevices());
    // Show the last scan the server already has, so the page is not empty after a reload.
    api('api/v1/devices').then(result => { if (result?.result?.data) showDeviceResult(result); }).catch(() => {});
  }

  async function scanDevices() {
    const probe = el('device-probe').checked;
    const identify = el('device-identify').checked;
    if (probe && !confirm('Active probe pings every address on your local network once. Only continue on a network you own or are authorised to scan.')) {
      return null;
    }
    const result = await post('api/v1/devices/scan', { probe, identify }, 150000);
    if (result.result.mode === 'unavailable') throw new Error(result.result.error);
    showDeviceResult(result);
    renderSecurity();
    return result;
  }

  function showDeviceResult(result) {
    _devices = result.result.data;
    el('device-type-filter').hidden = false;
    el('device-sort').hidden = false;
    renderDevices();
    const id = result.identify;
    const vendorsMissing = !result.vendor_database;
    el('device-notes').innerHTML = `<div>${escapeHTML(result.method)}`
      + `${result.sweep ? ` · probed ${escapeHTML(result.sweep.probed ?? 0)} addresses` : ''}`
      + `${id ? ` · identified ${escapeHTML(id.devices)} devices in ${escapeHTML(id.duration_s)} s` : ''}</div>`
      + (vendorsMissing ? `<div class="vendor-hint">Vendor names need the public MAC vendor list (about 5 MB, downloaded once from ieee.org).
          <button type="button" class="btn btn-outline btn-sm" id="btn-vendor-update">Download vendor list</button></div>` : '')
      + `<ul class="diag-evidence">${result.limitations.map(l => `<li>${escapeHTML(l)}</li>`).join('')}</ul>`;
    const btn = el('btn-vendor-update');
    if (btn) btn.addEventListener('click', updateVendors);
  }

  async function updateVendors() {
    const btn = el('btn-vendor-update');
    btn.disabled = true;
    btn.textContent = 'Downloading…';
    try {
      const res = await post('api/v1/devices/vendors/update', {}, 120000);
      if (!res.ok) throw new Error((res.errors || []).join('; ') || 'download failed');
      Toast.success('Vendor list installed', `${res.entries.toLocaleString()} vendors. Scanning again…`);
      await scanDevices();
    } catch (err) {
      Toast.error('Vendor list not downloaded', err.message);
      btn.disabled = false;
      btn.textContent = 'Download vendor list';
    }
  }

  const ipKey = ip => (ip || '').split('.').map(n => n.padStart(3, '0')).join('.');
  const LEGAL = /[,.]?\s+(inc|corp|corporation|co|ltd|llc|limited|gmbh|technolog(y|ies)|electronics?|communications?|international|systems)\b.*$/i;
  function vendorShort(vendor) {
    if (!vendor || /\(virtual\)/.test(vendor)) return null;
    return vendor.replace(LEGAL, '').split(/\s+/).slice(0, 2).join(' ') || null;
  }
  function displayName(d) {
    if (d.name || d.hostname) return d.name || d.hostname;
    if (d.is_self) return 'This computer';
    const kind = d.type && d.type !== 'unknown' ? (d.type_label || '').split(' / ')[0] : 'device';
    const maker = vendorShort(d.vendor);
    return maker ? `${maker} ${kind.toLowerCase().replace(/^tv\b/, 'TV')}` : (d.is_gateway ? 'Router / gateway' : `Unnamed ${kind.toLowerCase().replace(/^tv\b/, 'TV')}`);
  }

  function sortDevices(list) {
    const by = el('device-sort').value;
    const cmp = {
      ip: (a, b) => ipKey(a.ip).localeCompare(ipKey(b.ip)),
      name: (a, b) => displayName(a).localeCompare(displayName(b), undefined, { sensitivity: 'base' }),
      type: (a, b) => (a.type_label || '').localeCompare(b.type_label || '') || ipKey(a.ip).localeCompare(ipKey(b.ip)),
      seen: (a, b) => (b.first_seen || '').localeCompare(a.first_seen || ''),
    }[by] || (() => 0);
    return list.slice().sort(cmp);
  }

  function renderDeviceSummary() {
    const box = el('device-summary');
    const counts = {};
    _devices.forEach(d => { counts[d.type || 'unknown'] = (counts[d.type || 'unknown'] || 0) + 1; });
    const active = el('device-type-filter').value;
    const select = el('device-type-filter');
    select.innerHTML = '<option value="">All types</option>' + Object.keys(counts).sort()
      .map(t => `<option value="${escapeHTML(t)}"${t === active ? ' selected' : ''}>${escapeHTML(DEVICE_TYPES[t] || t)} (${counts[t]})</option>`).join('');
    box.hidden = !_devices.length;
    box.innerHTML = `<button type="button" class="type-chip${active ? '' : ' active'}" data-type="">All <strong>${_devices.length}</strong></button>`
      + Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([t, n]) => `
        <button type="button" class="type-chip type-${escapeHTML(t)}${t === active ? ' active' : ''}" data-type="${escapeHTML(t)}">
          ${TYPE_ICONS[t] || TYPE_ICONS.unknown}${escapeHTML(DEVICE_TYPES[t] || t)} <strong>${n}</strong></button>`).join('');
    box.querySelectorAll('[data-type]').forEach(chip => chip.addEventListener('click', () => {
      el('device-type-filter').value = chip.dataset.type;
      renderDevices();
    }));
  }

  function deviceCard(d) {
    const type = d.type || 'unknown';
    const name = displayName(d);
    const services = (d.services || []).filter((s, i, all) => all.findIndex(x => x.name === s.name) === i);
    const web = (d.services || []).find(s => WEB_PORTS.includes(s.port));
    const webUrl = web ? `${[443, 8443, 5001].includes(web.port) ? 'https' : 'http'}://${d.ip}${[80, 443].includes(web.port) ? '' : `:${web.port}`}/` : null;
    const confidence = d.type_source === 'user' ? 'set by you' : `${d.type_confidence || 'low'} confidence`;
    const options = Object.entries(DEVICE_TYPES).filter(([k]) => k !== 'this_computer' || d.is_self)
      .map(([k, label]) => `<option value="${k}"${d.type_source === 'user' && d.type === k ? ' selected' : ''}>${escapeHTML(label)}</option>`).join('');
    return `
      <div class="device-card type-${escapeHTML(type)}${d.is_self ? ' is-self' : ''}" data-device="${escapeHTML(d.mac)}">
        <div class="device-head">
          <div class="device-type-icon" title="${escapeHTML(d.type_label || 'Unknown')}">${TYPE_ICONS[type] || TYPE_ICONS.unknown}</div>
          <div class="device-type">
            <div class="device-type-label">${escapeHTML(d.type_label || 'Unknown')}</div>
            <div class="device-confidence conf-${escapeHTML(d.type_source === 'user' ? 'user' : d.type_confidence || 'low')}">${escapeHTML(confidence)}</div>
          </div>
          ${d.new ? '<span class="sim-tag new-tag">New</span>' : ''}
          ${d.is_gateway ? '<span class="sim-tag gw-tag">Gateway</span>' : ''}
        </div>
        <div class="device-name" title="${escapeHTML(name)}">${escapeHTML(name)}</div>
        ${d.hostname && d.hostname !== name ? `<div class="device-host small muted">${escapeHTML(d.hostname)}${d.hostname_source ? ` · ${escapeHTML(d.hostname_source)}` : ''}</div>` : ''}
        <dl class="device-facts">
          <dt>IP</dt><dd class="mono">${webUrl ? `<a class="link" href="${escapeHTML(webUrl)}" target="_blank" rel="noopener noreferrer">${escapeHTML(d.ip)}</a>` : escapeHTML(d.ip)}</dd>
          <dt>MAC</dt><dd class="mono">${escapeHTML(d.mac)}${d.randomized_mac ? ' <span class="muted">(private)</span>' : ''}</dd>
          <dt>Vendor</dt><dd>${escapeHTML(d.vendor || (d.randomized_mac ? 'Hidden (private MAC)' : 'Unknown'))}</dd>
          ${d.netbios_name && d.netbios_name !== d.hostname ? `<dt>NetBIOS</dt><dd>${escapeHTML(d.netbios_name)}</dd>` : ''}
          ${d.http_title ? `<dt>Web page</dt><dd title="${escapeHTML(d.http_title)}">${escapeHTML(d.http_title)}</dd>` : ''}
          ${d.interface ? `<dt>Via</dt><dd class="mono">${escapeHTML(d.interface)}</dd>` : ''}
          <dt>First seen</dt><dd>${escapeHTML(d.first_seen ? formatDateTime(new Date(d.first_seen)) : '—')}</dd>
          ${d.identified_at ? `<dt>Identified</dt><dd>${escapeHTML(formatDateTime(new Date(d.identified_at)))}</dd>` : ''}
        </dl>
        ${services.length
          ? `<div class="service-chips">${services.map(s => `<span class="service-chip" title="TCP port ${escapeHTML(s.port)}">${escapeHTML(s.name)}</span>`).join('')}</div>`
          : (d.identified_at ? '<div class="small muted">No common services answered</div>' : '')}
        <details class="device-why">
          <summary>Why “${escapeHTML(d.type_label || 'Unknown')}”?</summary>
          <ul>${(d.type_reasons || []).map(r => `<li>${escapeHTML(r)}</li>`).join('')}</ul>
        </details>
        <div class="device-actions">
          <button type="button" class="btn btn-outline btn-sm" data-act="rename">Rename</button>
          <label class="visually-hidden" for="type-${escapeHTML(d.mac)}">Device type</label>
          <select class="select-sm device-type-select" id="type-${escapeHTML(d.mac)}" data-act="type" title="Set the device type">
            <option value="">Type: auto</option>${options}
          </select>
          ${webUrl ? `<a class="btn btn-outline btn-sm" href="${escapeHTML(webUrl)}" target="_blank" rel="noopener noreferrer" title="Open the device's web page">Open</a>` : ''}
          ${d.is_self ? '' : '<button type="button" class="btn btn-outline btn-sm btn-forget" data-act="forget" title="Remove from the known-device list">Forget</button>'}
        </div>
      </div>`;
  }

  function renderDevices() {
    const grid = el('devices-grid');
    const f = (el('device-filter').value || '').toLowerCase();
    renderDeviceSummary();
    const type = el('device-type-filter').value;
    const list = sortDevices(_devices.filter(d => (!type || d.type === type) && (!f || [d.ip, d.mac, d.name, d.vendor,
      d.hostname, d.type_label, d.http_title, ...(d.services || []).map(s => s.name)]
      .some(v => (v || '').toLowerCase().includes(f)))));
    if (!list.length) {
      grid.innerHTML = `<div class="empty-state">${_devices.length ? 'No devices match your filter' : 'No devices in the neighbour table yet.'}</div>`;
      return;
    }
    grid.innerHTML = list.map(deviceCard).join('');
    grid.querySelectorAll('[data-device]').forEach(card => {
      const mac = card.dataset.device;
      const device = () => _devices.find(x => x.mac === mac);
      card.querySelector('[data-act="rename"]').addEventListener('click', async () => {
        const name = prompt(`Name for ${mac}`, device()?.name || device()?.hostname || '');
        if (name === null) return;
        try {
          await post('api/v1/devices/name', { mac, name: name.trim() || null });
          device().name = name.trim() || null;
          renderDevices();
        } catch (err) { Toast.error('Rename failed', err.message); }
      });
      card.querySelector('[data-act="type"]').addEventListener('change', async e => {
        const kind = e.target.value || null;
        try {
          await post('api/v1/devices/type', { mac, type: kind });
          const fresh = await api('api/v1/devices');
          if (fresh?.result?.data) _devices = fresh.result.data;
          renderDevices();
          Toast.success('Device type saved', kind ? DEVICE_TYPES[kind] : 'Back to the automatic guess');
        } catch (err) { Toast.error('Could not set the type', err.message); }
      });
      const forget = card.querySelector('[data-act="forget"]');
      if (forget) forget.addEventListener('click', async () => {
        if (!confirm(`Forget ${displayName(device())} (${mac})? Its name and type are removed; it shows up as new if seen again.`)) return;
        try {
          await post('api/v1/devices/forget', { mac });
          _devices = _devices.filter(x => x.mac !== mac);
          renderDevices();
          Toast.info('Device forgotten', mac);
        } catch (err) { Toast.error('Could not forget the device', err.message); }
      });
    });
  }

  async function renderSecurity() {
    const card = el('security-card');
    const out = el('security-result');
    try {
      const data = await api('api/v1/security');
      card.hidden = false;
      out.innerHTML = (data.findings.length
        ? data.findings.map(f => `<div class="diag-finding ${SEV[f.severity] || 'diag-info'}">
            <div class="diag-title"><span class="diag-sev">${escapeHTML(f.severity.toUpperCase())}</span> ${escapeHTML(f.title)}</div>
            <div class="small">${escapeHTML(f.evidence)}</div>
            ${f.advice ? `<div class="small"><strong>Advice:</strong> ${escapeHTML(f.advice)}</div>` : ''}</div>`).join('')
        : '<div class="empty-state">No security observations.</div>')
        + `<div class="small muted">${escapeHTML(data.note)}</div>`;
    } catch (_) { card.hidden = true; }
  }

  /* ── Speed test (server-side, real throughput) ───────────────── */
  function runSpeedTest() {
    return post('api/v1/speedtest', { max_mb: 50 }, 180000);
  }

  /* ── Survey ──────────────────────────────────────────────────── */
  function initSurvey() {
    el('survey-form').addEventListener('submit', async e => {
      e.preventDefault();
      const label = el('survey-label').value.trim();
      if (!label) { el('survey-label').focus(); return; }
      const btn = el('btn-survey');
      btn.disabled = true;
      btn.textContent = 'Recording…';
      try {
        const res = await post('api/v1/survey/points', { label, samples: 5 }, 60000);
        if (!res.ok) throw new Error(res.error || 'no signal reading');
        el('survey-label').value = '';
        Toast.success('Location recorded', `${res.point.label}: ${res.point.median_dbm} dBm`);
        loadSurvey();
      } catch (err) {
        Toast.error('Could not record', err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Record here';
      }
    });
    loadSurvey();
  }

  async function loadSurvey() {
    const out = el('survey-result');
    let rep;
    try { rep = await api('api/v1/survey'); } catch (_) { return; }
    if (!rep.points.length) { out.innerHTML = ''; return; }
    const zone = { ok: 'diag-ok', weak: 'diag-warning', dead: 'diag-critical' };
    out.innerHTML = rep.points.map(p => `
      <div class="diag-finding ${zone[p.zone] || 'diag-info'}">
        <div class="diag-title">${escapeHTML(p.label)} <span class="muted small">${escapeHTML(p.median_dbm)} dBm · ${escapeHTML(p.quality)} · ${escapeHTML(p.zone)}</span>
        ${p.mode === 'simulated' ? '<span class="sim-tag">Simulated</span>' : ''}</div>
      </div>`).join('')
      + rep.advice.map(a => `<div class="small">${escapeHTML(a)}</div>`).join('');
  }

  /* ── Ask / explain ───────────────────────────────────────────── */
  async function initAsk() {
    const form = el('ask-form');
    form.hidden = false;
    try {
      const st = await api('api/v1/ai/status');
      el('ask-note').textContent = st.enabled
        ? `Explanations use ${st.provider} (${st.model})${st.external ? ', an external service' : ''}; identifiers are ${st.identifiers_redacted ? 'redacted' : 'NOT redacted'} before sending.`
        : 'AI is off: explanations are built from the rule-based check. Enable it in config.json (see docs/AI.md).';
    } catch (_) { /* status unavailable: keep the form, the server falls back to rule-based answers */ }
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const out = el('ask-result');
      const btn = el('btn-ask');
      btn.disabled = true;
      out.innerHTML = '<div class="empty-state scanning">Preparing an explanation…</div>';
      try {
        const res = await post('api/v1/ai/ask', { question: el('ask-input').value.slice(0, 500) }, 180000);
        out.innerHTML = renderAnswer(res);
      } catch (err) {
        out.innerHTML = `<div class="empty-state">Explanation failed: ${escapeHTML(err.message)}</div>`;
      } finally {
        btn.disabled = false;
      }
    });
  }

  function renderAnswer(res) {
    const a = res.answer;
    const list = (items, f) => items.length ? `<ul class="diag-evidence">${items.map(i => `<li>${f(i)}</li>`).join('')}</ul>` : '';
    const src = res.source === 'ai' ? `AI (${escapeHTML(res.provider)} ${escapeHTML(res.model || '')})` : 'rule-based';
    return `<div class="diag-finding diag-info">
      <div class="diag-title">${escapeHTML(a.summary)}</div>
      <div class="small muted">Source: ${src}${res.reason ? ` — ${escapeHTML(res.reason)}` : ''}</div>
      ${a.observations.length ? '<div class="small"><strong>Observed</strong></div>' : ''}${list(a.observations, o => `${escapeHTML(o.fact)} — ${escapeHTML(o.evidence)}`)}
      ${a.hypotheses.length ? '<div class="small"><strong>Possible causes</strong></div>' : ''}${list(a.hypotheses, h => `${escapeHTML(h.cause)} (${escapeHTML(h.confidence)})`)}
      ${a.recommendations.length ? '<div class="small"><strong>Suggested steps</strong> (not applied automatically)</div>' : ''}${list(a.recommendations, r => `${escapeHTML(r.action)} — ${escapeHTML(r.why)}`)}
      ${a.limitations.length ? `<div class="small muted">Limitations: ${a.limitations.map(escapeHTML).join('; ')}</div>` : ''}
    </div>`;
  }

  return {
    init, enabled, isLive, refreshHistory, exportHistory, clearHistory, refreshAlerts, showAlerts, clearAlerts,
    renderChannels, scanDevices, renderDevices, runSpeedTest, renderAnswer,
    stop: () => clearInterval(_alertTimer),
  };
})();
