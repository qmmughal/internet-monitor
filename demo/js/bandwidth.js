/**
 * bandwidth.js — Live Speed: the real download/upload rate right now
 *
 * Unlike the speed test, this generates no traffic of its own. It reads the
 * operating system's byte counters through the local API once a second
 * (GET /api/v1/traffic/live) and shows how fast data is actually flowing
 * through the chosen adapter. Polling runs only while the section is open.
 * Without the local API there is nothing real to show, so the view says so.
 */

'use strict';

const BandwidthView = (() => {
  const POLL_MS = 1000;
  const MAX_POINTS = 120;
  const AVG_POINTS = 60;
  const el = id => document.getElementById(id);

  let _enabled = false;
  let _timer = null;
  let _busy = false;
  let _paused = false;
  let _unit = 'bits';
  let _iface = 'primary';
  let _chart = null;
  let _ifaceNames = '';
  let _s = null; // per-selection session: samples, peaks, data totals

  function resetSession() {
    _s = { samples: [], rxPeak: 0, txPeak: 0, prev: null, lastRx: 0, lastTx: 0, since: null, cur: null };
    if (_chart) {
      _chart.data.labels = [];
      _chart.data.datasets.forEach(ds => { ds.data = []; });
      _chart.update('none');
    }
    ['bw-rx', 'bw-tx', 'bw-rx-peak', 'bw-tx-peak', 'bw-avg', 'bw-total'].forEach(id => { el(id).textContent = '—'; });
    el('bw-since').textContent = '';
  }

  /* ── Formatting ──────────────────────────────────────────────── */
  function fmtRate(bps) {
    if (bps === null || bps === undefined) return '—';
    if (_unit === 'bits') return TrafficView.rate(bps);
    if (bps >= 1e9) return `${(bps / 1e9).toFixed(2)} GB/s`;
    if (bps >= 1e6) return `${(bps / 1e6).toFixed(2)} MB/s`;
    if (bps >= 1e3) return `${(bps / 1e3).toFixed(1)} kB/s`;
    return `${Math.round(bps)} B/s`;
  }

  function axisValue(bps) {
    if (_unit === 'bits') return TrafficView.rate(bps);
    return fmtRate(bps);
  }

  /* ── Setup ───────────────────────────────────────────────────── */
  function init() {
    _enabled = DataSource.mode() === 'live';
    el('bw-unavailable').hidden = _enabled;
    el('bw-content').hidden = !_enabled;
    if (!_enabled) return;
    try {
      _unit = localStorage.getItem('wm_bw_unit') === 'bytes' ? 'bytes' : 'bits';
    } catch (_) { /* storage blocked */ }
    el('bw-unit').value = _unit;
    el('bw-unit').addEventListener('change', e => {
      _unit = e.target.value;
      try { localStorage.setItem('wm_bw_unit', _unit); } catch (_) { /* storage blocked */ }
      if (_chart) _chart.update('none');
      renderStats();
    });
    el('bw-iface').addEventListener('change', e => { _iface = e.target.value; resetSession(); });
    el('bw-pause').addEventListener('click', () => {
      _paused = !_paused;
      el('bw-pause').textContent = _paused ? 'Resume' : 'Pause';
      el('bw-pause').setAttribute('aria-pressed', String(_paused));
    });
    el('bw-reset').addEventListener('click', resetSession);
    initChart();
    resetSession();
  }

  function initChart() {
    const ctx = el('bw-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    _chart = new Chart(ctx, {
      type: 'line',
      data: {
        labels: [],
        datasets: [
          { label: 'Download', data: [], themeColor: '--accent-3', themeFill: 0.12,
            borderWidth: 2, fill: true, tension: 0.25, pointRadius: 0 },
          { label: 'Upload', data: [], themeColor: '--accent', themeFill: 0.08,
            borderWidth: 2, fill: true, tension: 0.25, pointRadius: 0 },
        ].map(ChartManager.paintDataset),
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: 'index', intersect: false },
        scales: {
          x: { ticks: { maxTicksLimit: 8, font: { size: 10 } }, grid: { display: false } },
          y: { beginAtZero: true, ticks: { font: { size: 10 }, callback: v => axisValue(v) } },
        },
        plugins: {
          legend: { display: true, position: 'top', labels: { boxWidth: 10, font: { size: 11 } } },
          tooltip: { callbacks: { label: c => `${c.dataset.label}: ${fmtRate(c.raw)}` } },
        },
      },
    });
  }

  /* ── Polling (only while the section is visible) ─────────────── */
  function show() {
    if (!_enabled || _timer) return;
    tick();
    _timer = setInterval(tick, POLL_MS);
  }

  function hide() {
    clearInterval(_timer);
    _timer = null;
  }

  async function tick() {
    if (_busy || _paused || document.hidden) return;
    _busy = true;
    try {
      const res = await DataSource.fetchJSON('api/v1/traffic/live', { timeout: 5000 });
      onReading(res);
    } catch (err) {
      el('bw-conn').textContent = `Live speed unavailable: ${err.message}`;
    } finally {
      _busy = false;
    }
  }

  /* ── Reading → selection ─────────────────────────────────────── */
  function pick(res) {
    const list = (res.interfaces || []).filter(i => i.type !== 'loopback');
    if (_iface === 'all') {
      const real = list.filter(i => i.type !== 'virtual'); // virtual adapters mirror real traffic
      const sum = k => real.reduce((s, i) => s + (i[k] || 0), 0);
      const rated = real.some(i => i.rx_bps !== null);
      return {
        label: `All interfaces (${real.length})`,
        rx: rated ? sum('rx_bps') : null, tx: rated ? sum('tx_bps') : null,
        rxTotal: sum('bytes_recv_total'), txTotal: sum('bytes_sent_total'), link: null,
      };
    }
    const i = _iface === 'primary' ? list.find(x => x.primary) : list.find(x => x.name === _iface);
    if (!i) return null;
    const parts = [i.name, i.type, i.link_speed_mbps ? `${i.link_speed_mbps} Mbps link` : null];
    if (i.is_up === false) parts.push('down');
    return {
      label: parts.filter(Boolean).join(' · '),
      rx: i.rx_bps, tx: i.tx_bps, rxTotal: i.bytes_recv_total, txTotal: i.bytes_sent_total,
      link: i.link_speed_mbps || null,
    };
  }

  function syncInterfaceOptions(res) {
    const names = (res.interfaces || []).filter(i => i.type !== 'loopback').map(i => i.name);
    const key = names.join('\n');
    if (key === _ifaceNames) return;
    _ifaceNames = key;
    const sel = el('bw-iface');
    sel.innerHTML = '<option value="primary">Active connection</option><option value="all">All interfaces</option>'
      + names.map(n => `<option value="${escapeHTML(n)}">${escapeHTML(n)}</option>`).join('');
    sel.value = names.includes(_iface) || _iface === 'primary' || _iface === 'all' ? _iface : 'primary';
    if (sel.value !== _iface) { _iface = sel.value; resetSession(); }
  }

  function onReading(res) {
    if (!res || res.mode !== 'live') {
      el('bw-conn').textContent = (res && (res.error || res.hint)) || 'Live speed unavailable';
      return;
    }
    syncInterfaceOptions(res);
    renderInterfaces(res.interfaces || []);
    const cur = pick(res);
    if (!cur) {
      el('bw-conn').textContent = _iface === 'primary' ? 'No active connection found' : `${_iface} is not present`;
      return;
    }
    el('bw-conn').textContent = cur.label;

    // Totals since the session started: add each counter step; a counter that goes
    // backwards means the adapter restarted, so that step is skipped.
    if (!_s.since) _s.since = new Date();
    if (_s.prev) {
      const dRx = cur.rxTotal - _s.prev.rx;
      const dTx = cur.txTotal - _s.prev.tx;
      if (dRx >= 0) _s.lastRx += dRx;
      if (dTx >= 0) _s.lastTx += dTx;
    }
    _s.prev = { rx: cur.rxTotal, tx: cur.txTotal };
    _s.cur = cur;

    if (cur.rx !== null && cur.rx !== undefined) {
      _s.samples.push({ rx: cur.rx, tx: cur.tx });
      if (_s.samples.length > MAX_POINTS) _s.samples.shift();
      _s.rxPeak = Math.max(_s.rxPeak, cur.rx);
      _s.txPeak = Math.max(_s.txPeak, cur.tx);
      if (_chart) {
        const d = _chart.data;
        d.labels.push(formatTime(new Date()));
        d.datasets[0].data.push(cur.rx);
        d.datasets[1].data.push(cur.tx);
        while (d.labels.length > MAX_POINTS) {
          d.labels.shift();
          d.datasets.forEach(ds => ds.data.shift());
        }
        _chart.update('none');
      }
    }
    renderStats();
  }

  /* ── Rendering ───────────────────────────────────────────────── */
  function meter(bar, sub, bps, link) {
    if (bps === null || bps === undefined) {
      el(bar).style.width = '0';
      el(sub).textContent = 'Measuring…';
      return;
    }
    if (!link) {
      el(bar).style.width = '0';
      el(sub).textContent = _iface === 'all' ? 'Sum of all physical and VPN adapters' : 'Link speed not reported';
      return;
    }
    const pct = Math.min(100, (bps * 8) / (link * 1e6) * 100);
    el(bar).style.width = `${pct.toFixed(1)}%`;
    el(sub).textContent = `${pct < 0.1 && pct > 0 ? '<0.1' : pct.toFixed(1)}% of the ${link} Mbps adapter link`;
  }

  function renderStats() {
    if (!_s || !_s.cur) return;
    const cur = _s.cur;
    el('bw-rx').textContent = cur.rx === null ? 'Measuring…' : fmtRate(cur.rx);
    el('bw-tx').textContent = cur.tx === null ? 'Measuring…' : fmtRate(cur.tx);
    meter('bw-rx-bar', 'bw-rx-sub', cur.rx, cur.link);
    meter('bw-tx-bar', 'bw-tx-sub', cur.tx, cur.link);
    if (_s.samples.length) {
      el('bw-rx-peak').textContent = fmtRate(_s.rxPeak);
      el('bw-tx-peak').textContent = fmtRate(_s.txPeak);
      const recent = _s.samples.slice(-AVG_POINTS);
      const avg = k => recent.reduce((s, x) => s + x[k], 0) / recent.length;
      el('bw-avg').textContent = `${fmtRate(avg('rx'))} / ${fmtRate(avg('tx'))}`;
    }
    el('bw-total').textContent = `${TrafficView.bytes(_s.lastRx)} / ${TrafficView.bytes(_s.lastTx)}`;
    if (_s.since) el('bw-since').textContent = `since ${formatTime(_s.since)}`;
  }

  function renderInterfaces(list) {
    const rows = list.filter(i => i.type !== 'loopback');
    el('bw-iface-tbody').innerHTML = rows.length ? rows.map(i => `
      <tr>
        <td>${i.primary ? '<strong>★ ' : ''}${escapeHTML(i.name)}${i.primary ? '</strong>' : ''}</td>
        <td>${escapeHTML(i.type)}${i.is_up === false ? ' <span class="muted small">(down)</span>' : ''}</td>
        <td>${i.link_speed_mbps ? `${escapeHTML(i.link_speed_mbps)} Mbps` : '—'}</td>
        <td class="mono">${escapeHTML(fmtRate(i.rx_bps))}</td>
        <td class="mono">${escapeHTML(fmtRate(i.tx_bps))}</td>
      </tr>`).join('') : '<tr><td colspan="5" class="empty-state">No interfaces reported</td></tr>';
  }

  return { init, show, hide };
})();
