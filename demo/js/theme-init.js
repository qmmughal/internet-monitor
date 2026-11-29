/**
 * theme-init.js — runs in <head> so the saved theme and layout apply before first paint
 * (an inline script would be blocked by the Content-Security-Policy).
 */
(function () {
  'use strict';
  var theme = 'dark', layout = 'normal';
  try {
    theme = localStorage.getItem('wm_theme') || 'dark';
    layout = localStorage.getItem('wm_layout') || 'normal';
  } catch (_) { /* storage unavailable */ }
  // Bookmarkable overrides, e.g. ?view=live&theme=midnight for a wall display.
  var params = new URLSearchParams(location.search);
  var THEMES = ['system', 'dark', 'light', 'midnight', 'ocean', 'arctic', 'sand'];
  if (THEMES.indexOf(params.get('theme')) !== -1) theme = params.get('theme');
  if (params.get('view') === 'live') layout = 'compact';
  if (params.get('view') === 'normal') layout = 'normal';
  try {
    if (params.has('theme')) localStorage.setItem('wm_theme', theme);
    if (params.has('view')) localStorage.setItem('wm_layout', layout);
  } catch (_) { /* storage unavailable */ }
  if (theme === 'system') {
    theme = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  document.documentElement.setAttribute('data-theme', theme);
  if (layout === 'compact') document.documentElement.setAttribute('data-layout', 'compact');
})();
