/**
 * Impose template admin: live layout preview and derived geometry from the
 * paired CutterProfile. Progressive enhancement only — the form still
 * validates and saves on the server without this script.
 */
(function () {
  'use strict';

  function ready(fn) {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', fn);
    } else {
      fn();
    }
  }

  ready(function () {
    var form = document.getElementById('impositiontemplate_form');
    var panel = document.getElementById('impose-layout-preview');
    if (!form || !panel) return;

    var previewUrl = panel.dataset.previewUrl || '';
    var svgBox = document.getElementById('impose-preview-svg');
    var warningBox = document.getElementById('impose-preview-warnings');
    var csrfInput = form.querySelector('[name=csrfmiddlewaretoken]');

    function el(id) {
      return document.getElementById(id);
    }

    function val(id) {
      var node = el(id);
      return node ? node.value : '';
    }

    function fmt(value) {
      if (!isFinite(value)) return '—';
      return String(Math.round(value * 1000) / 1000);
    }

    function selectedProfileOption() {
      var select = el('id_cutter_profile');
      if (!select || !select.value) return null;
      return select.options[select.selectedIndex] || null;
    }

    function profileDims() {
      var option = selectedProfileOption();
      if (!option || !option.dataset) return null;
      var cutW = parseFloat(option.dataset.cutWidthIn);
      var cutH = parseFloat(option.dataset.cutHeightIn);
      var sheetW = parseFloat(option.dataset.sheetWidthIn);
      var sheetH = parseFloat(option.dataset.sheetHeightIn);
      return {
        cut:
          isFinite(cutW) && isFinite(cutH)
            ? fmt(cutW) + ' × ' + fmt(cutH) + ' in'
            : null,
        sheet:
          isFinite(sheetW) && isFinite(sheetH)
            ? fmt(sheetW) + ' × ' + fmt(sheetH) + ' in'
            : null,
      };
    }

    function updateDerived() {
      var cutOut = el('tpl-derived-cut');
      var sheetOut = el('tpl-derived-sheet');
      var dims = profileDims();
      if (cutOut) {
        cutOut.textContent = dims && dims.cut ? dims.cut : 'Choose a cutter profile';
      }
      if (sheetOut) {
        sheetOut.textContent = dims && dims.sheet ? dims.sheet : 'Choose a cutter profile';
      }
    }

    function collectParams() {
      return new URLSearchParams({
        cutter_profile: val('id_cutter_profile'),
      });
    }

    function updateMetrics(metrics) {
      if (!metrics) return;
      Object.keys(metrics).forEach(function (key) {
        if (key === 'fits') return;
        var out = panel.querySelector('[data-metric="' + key + '"]');
        if (out) out.textContent = metrics[key] || '—';
      });
    }

    function updateWarnings(warnings) {
      if (!warningBox) return;
      warningBox.innerHTML = '';
      if (!warnings || !warnings.length) {
        warningBox.hidden = true;
        return;
      }
      warnings.forEach(function (text) {
        var line = document.createElement('div');
        line.textContent = text;
        warningBox.appendChild(line);
      });
      warningBox.hidden = false;
    }

    var fetchTimer = null;
    var fetchSeq = 0;

    function fetchPreview(delay) {
      if (!previewUrl) return;
      clearTimeout(fetchTimer);
      fetchTimer = setTimeout(function () {
        var seq = ++fetchSeq;
        fetch(previewUrl, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/x-www-form-urlencoded',
            'X-CSRFToken': csrfInput ? csrfInput.value : '',
          },
          body: collectParams().toString(),
          credentials: 'same-origin',
        })
          .then(function (response) { return response.json(); })
          .then(function (payload) {
            if (seq !== fetchSeq) return;
            if (payload.svg && svgBox) svgBox.innerHTML = payload.svg;
            updateMetrics(payload.metrics);
            updateWarnings(payload.warnings);
          })
          .catch(function () {});
      }, delay);
    }

    function onFieldChange() {
      updateDerived();
      fetchPreview(180);
    }

    ['id_cutter_profile', 'id_printer_profile', 'id_paper_stock'].forEach(
      function (id) {
        var field = el(id);
        if (!field) return;
        field.addEventListener('input', onFieldChange);
        field.addEventListener('change', onFieldChange);
      }
    );

    var startSelect = el('tpl-start-from');
    if (startSelect) {
      startSelect.addEventListener('change', function () {
        if (!this.value) return;
        var base = this.dataset.addUrl || window.location.pathname;
        window.location.href = base + '?duplicate=' + encodeURIComponent(this.value);
      });
    }

    updateDerived();
    fetchPreview(0);
  });
})();
