/*
 * Makes every Chart.js chart follow the light/dark theme. Load it right after
 * Chart.bundle.min.js; pages then create charts as usual.
 */
(function () {
  'use strict';

  var defaults = Chart.defaults;
  // light is whatever Chart.js ships with
  var THEMES = {
    light: {
      text: defaults.global.defaultFontColor,
      grid: defaults.scale.gridLines.color,
      zeroLine: defaults.scale.gridLines.zeroLineColor,
      tooltip: defaults.global.tooltips.backgroundColor,
      arcBorder: defaults.global.elements.arc.borderColor
    },
    dark: {
      text: '#b4bec8',
      grid: 'rgba(255, 255, 255, 0.1)',
      zeroLine: 'rgba(255, 255, 255, 0.3)',
      tooltip: 'rgba(66, 80, 94, 0.95)',
      arcBorder: '#1e252d'
    }
  };
  // series colours with too little contrast on the dark background
  var DARK_SERIES = {
    '#357ca5': '#4f9fcc',
    '#ca195a': '#e8437f',
    '#555299': '#8a86d6',
    '#00796b': '#1fa393',
    '#c2185b': '#d63d78',
    'green': '#2fa866',
    'red': '#f0625a',
    'blue': '#5b93f5'
  };

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function darkSeries(color) {
    return Array.isArray(color) ? color.map(darkSeries) : DARK_SERIES[color] || color;
  }

  function themeDefaults(theme) {
    defaults.global.defaultFontColor = theme.text;
    defaults.global.tooltips.backgroundColor = theme.tooltip;
    defaults.global.elements.arc.borderColor = theme.arcBorder;
    defaults.scale.gridLines.color = theme.grid;
    defaults.scale.gridLines.zeroLineColor = theme.zeroLine;
  }

  // An existing chart has its own copy of the defaults.
  function themeChart(chart, theme) {
    var scales = chart.options.scales || {};
    chart.options.tooltips.backgroundColor = theme.tooltip;
    chart.options.elements.arc.borderColor = theme.arcBorder;
    (scales.xAxes || []).concat(scales.yAxes || []).forEach(function (axis) {
      axis.gridLines.color = theme.grid;
      axis.gridLines.zeroLineColor = theme.zeroLine;
    });
  }

  // Runs on every update, so datasets added or recoloured later are covered too.
  function themeDatasets(chart) {
    chart.data.datasets.forEach(function (dataset) {
      var state = dataset._theme = dataset._theme || {};
      ['backgroundColor', 'borderColor'].forEach(function (prop) {
        if (dataset[prop] === undefined) {
          return;
        }
        if (!state[prop] || state[prop].applied !== dataset[prop]) {
          state[prop] = {original: dataset[prop]};
        }
        var original = state[prop].original;
        dataset[prop] = state[prop].applied = isDark() ? darkSeries(original) : original;
      });
    });
  }

  Chart.plugins.register({beforeUpdate: themeDatasets});
  themeDefaults(THEMES[isDark() ? 'dark' : 'light']);

  $(document).on('themechange', function () {
    var theme = THEMES[isDark() ? 'dark' : 'light'];
    themeDefaults(theme);
    Object.keys(Chart.instances).forEach(function (id) {
      var chart = Chart.instances[id];
      themeChart(chart, theme);
      chart.update(0);
    });
  });
})();
