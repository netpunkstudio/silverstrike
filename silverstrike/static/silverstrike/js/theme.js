/*
 * Light/dark theme switching. templates/_theme_init.html sets the initial
 * data-theme on <html>; this file handles the toggle button and later changes,
 * and fires a "themechange" event on document whenever the theme changes.
 */
(function () {
  'use strict';

  var KEY = 'silverstrike-theme';
  var root = document.documentElement;
  var osDark = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  var choice = null; // keeps the choice for this page when localStorage is unavailable

  function valid(theme) {
    return theme === 'dark' || theme === 'light' ? theme : null;
  }

  function readChoice() {
    try {
      choice = valid(window.localStorage.getItem(KEY));
    } catch (e) { /* storage blocked: keep the in-memory choice */ }
    return choice;
  }

  function apply() {
    var theme = choice || (osDark && osDark.matches ? 'dark' : 'light');
    var changed = theme !== root.getAttribute('data-theme');
    root.setAttribute('data-theme', theme);
    $('.theme-toggle').attr('aria-pressed', String(theme === 'dark'));
    if (changed) {
      $(document).trigger('themechange', theme);
    }
  }

  $(document).on('click', '.theme-toggle', function () {
    choice = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    try {
      window.localStorage.setItem(KEY, choice);
    } catch (e) { /* the choice lasts until the next page load */ }
    apply();
  });

  function refresh() {
    readChoice();
    apply();
  }

  if (osDark) {
    if (osDark.addEventListener) {
      osDark.addEventListener('change', apply);
    } else {
      osDark.addListener(apply);
    }
  }
  // changed in another tab, or since this page went into the back/forward cache
  window.addEventListener('storage', refresh);
  window.addEventListener('pageshow', function (e) {
    if (e.persisted) {
      refresh();
    }
  });

  refresh();
})();
