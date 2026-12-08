/**
 * reports.js — Performance Reports & Peak-Hour Analysis view.
 *
 * Combines continuous ongoing monitoring (download/upload adapter traffic,
 * latency, DNS, packet loss, Wi-Fi signal) with real Cloudflare speed tests
 * over 24h, 2d, 3d, weekly (7d) and 30d windows.
 * Every value from the API is escaped before insertion into the DOM.
 */

'use strict';

const PerformanceReports = (() => {
  const el = id => document.getElementById(id);
  const live = () => typeof DataSource !== 'undefined' && DataSource.mode() === 'live';

  const PERIOD_TEXT = {
    '24h': 'Last 24 hours',
    '1d': 'Last 24 hours',
    '2d': 'Last 2 days',
    '3d': 'Last 3 days',
    '7d': 'Last 7 days (Weekly)',
    week: 'Last 7 days (Weekly)',
    '14d': 'Last 14 days',
    '30d': 'Last 30 days',
    '90d': 'Last 90 days',
  };

  let _period = '24h';
  let _report = null;
  let _timelineChart = null;
  let _hourlyChart = null;
  let _runningTest = false;

  function periodLabel(p) {
    return PERIOD_TEXT[p] || `Period ${p}`;
  }

  function formatMbps(val, digits = 1) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
    return `${Number(val).toFixed(digits)} Mbps`;
  }

  function formatBytes(n) {
    if (n === null || n === undefined) return '—';
    const v = Number(n);
    if (!Number.isFinite(v)) return '—';
    if (v >= 1024 ** 3) return `${(v / 1024 ** 3).toFixed(2)} GB`;
    if (v >= 1024 ** 2) return `${(v / 1024 ** 2).toFixed(1)} MB`;
    if (v >= 1024) return `${(v / 1024).toFixed(1)} KB`;
    return `${Math.round(v)} B`;
  }

  function renderPeakFindings(findings) {
    if (!findings || !findings.length) return '<li class="muted">Not enough data yet.</li>';
    return findings.map(f => `<li>${escapeHTML(f)}</li>`).join('');
  }

  function post(path, body, timeout = 180000) {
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
  }

  function init() {
    const unavail = el('rep-unavailable');
    const content = el('rep-content');
    if (!unavail || !content) return;
    const isLive = live();
    unavail.hidden = isLive;
    content.hidden = !isLive;
    if (!isLive) return;

    el('rep-periods')?.addEventListener('click', e => {
      const btn = e.target.closest('button[data-period]');
      if (!btn) return;
      _period = btn.dataset.period;
      el('rep-periods').querySelectorAll('button[data-period]').forEach(b => {
        const active = b.dataset.period === _period;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', String(active));
      });
      load();
    });

    el('btn-rep-refresh')?.addEventListener('click', load);
    el('btn-rep-speedtest')?.addEventListener('click', runRealSpeedTest);
    el('btn-rep-sched-save')?.addEventListener('click', saveSchedule);

    ['rep-param-select', 'rep-show-real', 'rep-show-ongoing', 'rep-show-peak'].forEach(id => {
      el(id)?.addEventListener('change', () => {
        if (_report) drawTimeline(_report);
      });
    });

    syncSpeedTestPage();
  }

  function updateExportLinks() {
    const offset = -new Date().getTimezoneOffset();
    const qs = `period=${encodeURIComponent(_period)}&utc_offset_min=${encodeURIComponent(offset)}`;
    ['html', 'pdf', 'md', 'csv', 'json'].forEach(fmt => {
      const a = el(`rep-exp-${fmt}`);
      if (a) a.href = `api/v1/reports/performance/export?${qs}&format=${fmt}`;
    });
  }

  async function load() {
    if (!live()) return;
    updateExportLinks();
    const meta = el('rep-meta');
    if (meta) meta.textContent = `Loading ${periodLabel(_period)}…`;
    try {
      const offset = -new Date().getTimezoneOffset();
      const rep = await DataSource.fetchJSON(
        `api/v1/reports/performance?period=${encodeURIComponent(_period)}&utc_offset_min=${encodeURIComponent(offset)}`,
        { timeout: 15000 },
      );
      _report = rep;
      render(rep);
    } catch (err) {
      if (meta) meta.textContent = `Unavailable: ${err.message}`;
    }
  }

  async function runRealSpeedTest() {
    if (_runningTest || !live()) return;
    _runningTest = true;
    const btn = el('btn-rep-speedtest');
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Running speed test…';
    }
    try {
      const res = await post('api/v1/speedtest', { max_mb: 50 }, 180000);
      if (res.mode !== 'live') throw new Error((res.errors || []).join(', ') || 'speed test failed');
      Toast.success('Real speed test recorded', `↓ ${res.download_mbps ?? '—'} Mbps · ↑ ${res.upload_mbps ?? '—'} Mbps`);
      await load();
      await syncSpeedTestPage();
    } catch (err) {
      Toast.error('Speed test failed', err.message);
    } finally {
      _runningTest = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = 'Run real speed test';
      }
    }
  }

  async function saveSchedule() {
    if (!live()) return;
    const btn = el('btn-rep-sched-save');
    if (btn) btn.disabled = true;
    try {
      const payload = {
        enabled: Boolean(el('rep-sched-enabled')?.checked),
        interval_minutes: parseInt(el('rep-sched-interval')?.value || '60', 10),
        max_mb: parseInt(el('rep-sched-maxmb')?.value || '25', 10),
        skip_on_battery: Boolean(el('rep-sched-battery')?.checked),
      };
      const st = await post('api/v1/speedtest/schedule', payload, 15000);
      renderSchedule(st);
      Toast.success('Schedule updated', st.enabled
        ? `Every ${st.interval_minutes} min (up to ${st.estimated_daily_mb} MB/day)`
        : 'Scheduled real speed tests disabled');
    } catch (err) {
      Toast.error('Could not save schedule', err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function renderSchedule(st) {
    if (!st) return;
    if (el('rep-sched-enabled')) el('rep-sched-enabled').checked = Boolean(st.enabled);
    if (el('rep-sched-interval')) el('rep-sched-interval').value = String(st.interval_minutes || 60);
    if (el('rep-sched-maxmb')) el('rep-sched-maxmb').value = String(st.max_mb || 25);
    if (el('rep-sched-battery')) el('rep-sched-battery').checked = Boolean(st.skip_on_battery);
    const statusEl = el('rep-sched-status');
    if (statusEl) {
      if (!st.enabled) {
        statusEl.textContent = 'Off by default';
      } else {
        const nextTxt = st.next_run_ts ? formatDateTime(new Date(st.next_run_ts * 1000)) : 'pending';
        statusEl.textContent = `Enabled · ~${st.estimated_daily_mb} MB/day max · next: ${nextTxt}`;
      }
    }
  }

  function render(rep) {
    const cov = rep.coverage || {};
    const rel = rep.reliability || {};
    const sm = rep.summary || {};
    const st = sm.speedtest || {};
    const on = sm.ongoing || {};
    const par = sm.parameters || {};
    const pk = rep.peak_analysis || {};

    el('rep-meta').textContent =
      `${cov.period_label || periodLabel(_period)} · ${cov.samples || 0} samples · `
      + `${cov.coverage_pct ?? 0}% coverage · ${cov.gap_count || 0} monitoring gap(s) · `
      + `Reliability ${rel.grade || '—'} (${rel.score != null ? `${rel.score}/100` : 'need ≥ 6 samples'})`;

    const stDown = st.download_mbps;
    const stUp = st.upload_mbps;
    const inet = par.internet_ms;
    const loss = par.loss_pct;
    const tile = (title, main, sub) => `
      <div class="stat-tile">
        <div class="stat-title">${escapeHTML(title)}</div>
        <div class="stat-value">${escapeHTML(main)}</div>
        <div class="small muted">${escapeHTML(sub)}</div>
      </div>`;

    el('rep-summary').innerHTML = [
      tile(
        'Real Download (Speed Test)',
        stDown ? `${stDown.avg} Mbps` : '—',
        stDown ? `normal ${stDown.median} · range ${stDown.min}–${stDown.max} (${st.count} test${st.count === 1 ? '' : 's'})` : 'no real speed test in window',
      ),
      tile(
        'Real Upload (Speed Test)',
        stUp ? `${stUp.avg} Mbps` : '—',
        stUp ? `normal ${stUp.median} · range ${stUp.min}–${stUp.max} (${st.total_data_used_mb} MB used)` : 'click "Run real speed test"',
      ),
      tile(
        'Ongoing Download (Adapter)',
        on.download_avg_mbps != null ? `${on.download_avg_mbps} Mbps` : '—',
        on.download_peak_mbps != null ? `peak ${on.download_peak_mbps} Mbps · ${formatBytes(on.total_rx_bytes)} total` : 'no traffic samples',
      ),
      tile(
        'Ongoing Upload (Adapter)',
        on.upload_avg_mbps != null ? `${on.upload_avg_mbps} Mbps` : '—',
        on.upload_peak_mbps != null ? `peak ${on.upload_peak_mbps} Mbps · ${formatBytes(on.total_tx_bytes)} total` : 'no traffic samples',
      ),
      tile(
        'Latency & Packet Loss',
        inet ? `${inet.avg} ms` : '—',
        inet ? `normal ${inet.median} ms · max ${inet.max} ms · loss ${loss ? `${loss.avg}%` : '—'}` : 'no latency probes',
      ),
      tile(
        'Reliability & Uptime',
        rel.uptime_pct != null ? `${rel.uptime_pct}%` : '—',
        `grade ${rel.grade || '—'} · ${rel.incidents_count ?? 0} incident(s) · gaps excluded`,
      ),
    ].join('');

    renderPeakCards(pk);
    el('rep-peak-findings').innerHTML = renderPeakFindings(pk.findings);
    drawTimeline(rep);
    drawHourly(rep);
    renderDaily(rep.daily_summary || []);
    renderTests(rep.speedtests || []);
    if (rep.schedule) renderSchedule(rep.schedule);
    el('rep-limitations').innerHTML = (rep.limitations || []).map(l => `<li>${escapeHTML(l)}</li>`).join('');
  }

  function renderPeakCards(pk) {
    const norm = pk.normal_baseline || {};
    const busy = (pk.busiest_traffic_hours || [])[0];
    const slow = (pk.slowest_speed_hours || [])[0];
    const quiet = (pk.quietest_hours || [])[0];
    const highLat = (pk.highest_latency_hours || [])[0];

    const card = (cls, title, timeLabel, detail) => `
      <div class="peak-card ${cls}">
        <div class="stat-title">${escapeHTML(title)}</div>
        <div class="peak-time">${escapeHTML(timeLabel)}</div>
        <div class="small muted">${escapeHTML(detail)}</div>
      </div>`;

    const congestionHour = slow || (highLat && norm.internet_ms != null && highLat.internet_ms_avg >= norm.internet_ms * 1.25 ? highLat : null);
    el('rep-peak-cards').innerHTML = [
      card(
        'peak-usage',
        'Peak Usage Time',
        busy ? busy.label : '—',
        busy ? `ongoing ↓ ${busy.ongoing_down_avg_mbps ?? 0} / ↑ ${busy.ongoing_up_avg_mbps ?? 0} Mbps` : 'not enough traffic data',
      ),
      card(
        'peak-congestion',
        'Peak Congestion / Slowest',
        congestionHour ? congestionHour.label : 'None detected',
        slow
          ? `real speed ↓ ${slow.speedtest_down_avg_mbps} Mbps`
          : (congestionHour ? `latency ${congestionHour.internet_ms_avg} ms (vs ${norm.internet_ms} ms normal)` : 'run real speed tests at multiple hours'),
      ),
      card(
        'peak-normal',
        'Normal Time (Median)',
        norm.speedtest_down_mbps != null ? `${norm.speedtest_down_mbps} Mbps ↓` : (norm.internet_ms != null ? `${norm.internet_ms} ms` : '—'),
        `ongoing ↓ ${norm.ongoing_down_mbps ?? '—'} Mbps · latency ${norm.internet_ms ?? '—'} ms`,
      ),
      card(
        'peak-quiet',
        'Best / Off-Peak Time',
        quiet ? quiet.label : '—',
        quiet ? `latency ${quiet.internet_ms_avg ?? '—'} ms · ongoing ↓ ${quiet.ongoing_down_avg_mbps ?? 0} Mbps` : 'needs ≥ 2 active hours',
      ),
    ].join('');
  }

  function bucketLabel(ts) {
    const d = new Date(ts * 1000);
    if ((_report?.coverage?.window_s || 0) <= 86400) {
      return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    }
    return `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
  }

  function drawTimeline(rep) {
    const ctx = el('rep-timeline-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (_timelineChart) _timelineChart.destroy();

    const tl = rep.timeline || [];
    const labels = tl.map(b => bucketLabel(b.ts));
    const showReal = Boolean(el('rep-show-real')?.checked ?? true);
    const showOngoing = Boolean(el('rep-show-ongoing')?.checked ?? true);
    const showPeak = Boolean(el('rep-show-peak')?.checked ?? false);
    const overlay = el('rep-param-select')?.value || 'internet_ms';

    const datasets = [];
    if (showReal) {
      datasets.push({
        label: 'Real Download (Mbps)',
        data: tl.map(b => b.speedtest_down_mbps),
        themeColor: '--accent-3',
        borderWidth: 2.5,
        pointRadius: 5,
        pointHoverRadius: 7,
        spanGaps: true,
        yAxisID: 'mbps',
        tension: 0.2,
      });
      datasets.push({
        label: 'Real Upload (Mbps)',
        data: tl.map(b => b.speedtest_up_mbps),
        themeColor: '--accent',
        borderWidth: 2,
        borderDash: [5, 4],
        pointRadius: 4,
        pointHoverRadius: 6,
        spanGaps: true,
        yAxisID: 'mbps',
        tension: 0.2,
      });
    }
    if (showOngoing) {
      datasets.push({
        label: 'Ongoing Download (avg Mbps)',
        data: tl.map(b => b.ongoing_down_avg_mbps),
        themeColor: '--accent-2',
        themeFill: 0.12,
        fill: true,
        borderWidth: 1.8,
        pointRadius: 0,
        spanGaps: false,
        yAxisID: 'mbps',
        tension: 0.25,
      });
      datasets.push({
        label: 'Ongoing Upload (avg Mbps)',
        data: tl.map(b => b.ongoing_up_avg_mbps),
        themeColor: '--text-secondary',
        borderWidth: 1.5,
        pointRadius: 0,
        spanGaps: false,
        yAxisID: 'mbps',
        tension: 0.25,
      });
    }
    if (showPeak) {
      datasets.push({
        label: 'Ongoing Download Peak (Mbps)',
        data: tl.map(b => b.ongoing_down_peak_mbps),
        themeColor: '--accent-warn',
        borderWidth: 1.4,
        borderDash: [2, 3],
        pointRadius: 0,
        spanGaps: false,
        yAxisID: 'mbps',
        tension: 0.2,
      });
    }

    const overlayMeta = {
      internet_ms: { label: 'Internet latency (ms)', key: 'internet_ms_avg', unit: 'ms', color: '--accent-warn' },
      gateway_ms: { label: 'Router latency (ms)', key: 'gateway_ms_avg', unit: 'ms', color: '--accent-warn' },
      dns_ms: { label: 'DNS lookup (ms)', key: 'dns_ms_avg', unit: 'ms', color: '--accent-warn' },
      loss_pct: { label: 'Packet loss (%)', key: 'loss_pct_avg', unit: '%', color: '--accent-danger' },
      signal_dbm: { label: 'Wi-Fi signal (dBm)', key: 'signal_dbm_avg', unit: 'dBm', color: '--accent-warn' },
    }[overlay];

    if (overlayMeta) {
      datasets.push({
        label: overlayMeta.label,
        data: tl.map(b => b[overlayMeta.key]),
        themeColor: overlayMeta.color,
        borderWidth: 1.8,
        pointRadius: 1.5,
        spanGaps: false,
        yAxisID: 'param',
        tension: 0.2,
      });
    }

    const gaps = (rep.coverage && rep.coverage.gaps) || [];
    const gapShade = {
      id: 'repGapShade',
      beforeDatasetsDraw(chart) {
        if (!gaps.length || !tl.length) return;
        const { ctx: c, chartArea: a, scales: { x } } = chart;
        c.save();
        c.fillStyle = ChartManager.color('--text-muted', 0.12);
        gaps.forEach(g => {
          const i0 = tl.findIndex(b => b.ts >= g.start);
          let i1 = tl.findIndex(b => b.ts >= g.end);
          if (i0 < 0) return;
          if (i1 < 0) i1 = tl.length - 1;
          const x0 = x.getPixelForValue(i0);
          const x1 = x.getPixelForValue(Math.max(i0, i1));
          c.fillRect(x0, a.top, Math.max(3, x1 - x0), a.bottom - a.top);
        });
        c.restore();
      },
    };

    const scales = {
      x: { ticks: { maxTicksLimit: 10, font: { size: 11 } }, grid: { display: false } },
      mbps: {
        position: 'left',
        beginAtZero: true,
        grid: { color: Chart.defaults.borderColor },
        title: { display: true, text: 'Mbps' },
      },
    };
    if (overlayMeta) {
      scales.param = {
        position: 'right',
        beginAtZero: overlay !== 'signal_dbm',
        suggestedMin: overlay === 'signal_dbm' ? -90 : undefined,
        suggestedMax: overlay === 'signal_dbm' ? -30 : undefined,
        grid: { display: false },
        title: { display: true, text: overlayMeta.unit },
      };
    }

    _timelineChart = new Chart(ctx, {
      type: 'line',
      data: { labels, datasets: datasets.map(ChartManager.paintDataset) },
      plugins: [gapShade],
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: 'index', intersect: false },
        scales,
        plugins: {
          legend: { display: true, position: 'top', labels: { boxWidth: 10, font: { size: 11 } } },
        },
      },
    });
  }

  function drawHourly(rep) {
    const ctx = el('rep-hourly-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (_hourlyChart) _hourlyChart.destroy();

    const hours = rep.hourly_profile || [];
    _hourlyChart = new Chart(ctx, {
      type: 'bar',
      data: {
        labels: hours.map(h => h.label),
        datasets: [
          {
            label: 'Real Speed Test ↓ (Mbps)',
            data: hours.map(h => h.speedtest_down_avg_mbps),
            themeColors: ['--accent-3'],
            themeAlpha: 0.78,
            borderRadius: 4,
            yAxisID: 'mbps',
          },
          {
            label: 'Ongoing Download ↓ (Mbps)',
            data: hours.map(h => h.ongoing_down_avg_mbps),
            themeColors: ['--accent'],
            themeAlpha: 0.65,
            borderRadius: 4,
            yAxisID: 'mbps',
          },
          {
            type: 'line',
            label: 'Internet Latency (ms)',
            data: hours.map(h => h.internet_ms_avg),
            themeColor: '--accent-warn',
            borderWidth: 2,
            pointRadius: 2.5,
            spanGaps: true,
            yAxisID: 'ms',
            tension: 0.25,
          },
        ].map(ChartManager.paintDataset),
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: 'index', intersect: false },
        scales: {
          x: { grid: { display: false }, ticks: { font: { size: 11 } } },
          mbps: { position: 'left', beginAtZero: true, title: { display: true, text: 'Mbps' } },
          ms: { position: 'right', beginAtZero: true, grid: { display: false }, title: { display: true, text: 'ms' } },
        },
        plugins: {
          legend: { display: true, position: 'top', labels: { boxWidth: 10, font: { size: 11 } } },
        },
      },
    });
  }

  function renderDaily(rows) {
    const card = el('rep-daily-card');
    const tbody = el('rep-daily-tbody');
    if (!card || !tbody) return;
    card.hidden = rows.length <= 1;
    if (rows.length <= 1) {
      tbody.innerHTML = '';
      return;
    }
    tbody.innerHTML = rows.map(d => {
      const realDown = d.speedtest_down_avg_mbps != null
        ? `${d.speedtest_down_avg_mbps} (${d.speedtest_down_min_mbps}–${d.speedtest_down_max_mbps})`
        : '—';
      const onDown = d.ongoing_down_avg_mbps != null
        ? `${d.ongoing_down_avg_mbps} / ${d.ongoing_down_peak_mbps}`
        : '—';
      return `<tr>
        <td class="mono">${escapeHTML(d.date)}</td>
        <td class="mono">${escapeHTML(realDown)}</td>
        <td class="mono">${escapeHTML(d.speedtest_up_avg_mbps ?? '—')}</td>
        <td class="mono">${escapeHTML(onDown)}</td>
        <td class="mono">${escapeHTML(d.ongoing_up_avg_mbps ?? '—')}</td>
        <td>${escapeHTML(d.internet_ms_avg != null ? `${d.internet_ms_avg} ms` : '—')}</td>
        <td>${escapeHTML(d.loss_pct_avg != null ? `${d.loss_pct_avg}%` : '—')}</td>
        <td>${escapeHTML(d.signal_dbm_avg != null ? `${d.signal_dbm_avg} dBm` : '—')}</td>
        <td>${escapeHTML(d.uptime_pct != null ? `${d.uptime_pct}%` : '—')}</td>
        <td>${escapeHTML(String(d.speedtest_count ?? 0))}</td>
      </tr>`;
    }).join('');
  }

  function renderTests(tests) {
    const tbody = el('rep-tests-tbody');
    const count = el('rep-tests-count');
    if (!tbody) return;
    if (count) count.textContent = `${tests.length} test${tests.length === 1 ? '' : 's'}`;
    if (!tests.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty-state">No real speed tests recorded in this period yet.</td></tr>';
      return;
    }
    tbody.innerHTML = [...tests].reverse().slice(0, 100).map(t => `<tr>
      <td class="mono small">${escapeHTML(formatDateTime(new Date(t.ts * 1000)))}</td>
      <td><span class="mode-pill">${escapeHTML(t.trigger || 'manual')}</span></td>
      <td class="mono">${escapeHTML(formatMbps(t.download_mbps))}</td>
      <td class="mono">${escapeHTML(formatMbps(t.upload_mbps))}</td>
      <td>${escapeHTML(t.latency_ms != null ? `${t.latency_ms} ms` : '—')}</td>
      <td>${escapeHTML(t.jitter_ms != null ? `${t.jitter_ms} ms` : '—')}</td>
      <td>${escapeHTML(t.data_used_mb != null ? `${t.data_used_mb} MB` : '—')}</td>
    </tr>`).join('');
  }

  async function syncSpeedTestPage() {
    if (!live() || typeof SpeedTest === 'undefined' || typeof ChartManager === 'undefined') return;
    try {
      const res = await DataSource.fetchJSON('api/v1/speedtest/history?window=604800&limit=30');
      const items = (res.tests || []).filter(t => t.mode === 'live').map(t => ({
        ts: t.ts * 1000,
        ping: t.latency_ms,
        jitter: t.jitter_ms,
        download: t.download_mbps,
        upload: t.upload_mbps,
        throughputSimulated: false,
      }));
      if (items.length) {
        const list = SpeedTest.getResults();
        list.length = 0;
        items.forEach(x => list.push(x));
        ChartManager.initSpeedHistoryChart(list);
      }
    } catch (_) { /* keep in-session speed test results if history unavailable */ }
  }

  return {
    init,
    show: () => live() && load(),
    syncSpeedTestPage,
    formatMbps,
    formatBytes,
    periodLabel,
    renderPeakFindings,
  };
})();

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { PerformanceReports };
}
