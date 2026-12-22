/**
 * Impose template admin: live layout preview, derived geometry, conditional
 * fields and grid/margin calculations. Progressive enhancement only — the
 * form still validates and saves on the server without this script.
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

    function num(id) {
      var raw = val(id);
      if (raw === '' || raw === null) return null;
      var parsed = parseFloat(raw);
      return isFinite(parsed) ? parsed : null;
    }

    function fmt(value) {
      if (!isFinite(value)) return '';
      return String(Math.round(value * 1000) / 1000);
    }

    function dimsFromSelect(id) {
      var select = el(id);
      if (!select || !select.value) return null;
      var option = select.options[select.selectedIndex];
      if (!option) return null;
      var w = parseFloat(option.dataset.widthIn);
      var h = parseFloat(option.dataset.heightIn);
      if (!isFinite(w) || !isFinite(h) || w <= 0 || h <= 0) return null;
      return { w: w, h: h, label: option.textContent.trim(), named: true };
    }

    function dimsFromInputs(widthId, heightId) {
      var w = num(widthId);
      var h = num(heightId);
      if (w === null || h === null || w <= 0 || h <= 0) return null;
      return {
        w: w,
        h: h,
        label: fmt(w) + ' × ' + fmt(h) + ' in',
        named: false,
      };
    }

    function cutDims() {
      return dimsFromSelect('id_cut_size') || dimsFromInputs('id_cut_width', 'id_cut_height');
    }

    function sheetDims() {
      return dimsFromSelect('id_sheet_size') || dimsFromInputs('id_sheet_width', 'id_sheet_height');
    }

    function bleedValue() {
      var b = num('id_bleed');
      return b === null ? 0 : b;
    }

    function updateDerived() {
      var cutOut = el('tpl-derived-cut');
      var sheetOut = el('tpl-derived-sheet');
      var cut = cutDims();
      var sheet = sheetDims();
      if (cutOut) {
        cutOut.textContent = cut
          ? cut.label + (cut.named ? ' — from Print Size' : ' — manual fallback')
          : 'Choose a cut size or enter manual dimensions';
      }
      if (sheetOut) {
        sheetOut.textContent = sheet
          ? sheet.label + (sheet.named ? ' — from Print Size' : ' — manual fallback')
          : 'Choose a sheet size or enter manual dimensions';
      }
    }

    function hasErrors(node) {
      if (!node) return false;
      return !!node.querySelector('.errorlist, .errors');
    }

    function togglePanel(selector, visible) {
      Array.prototype.forEach.call(document.querySelectorAll(selector), function (node) {
        node.classList.toggle('tpl-hidden', !visible && !hasErrors(node));
      });
    }

    function updateVisibility() {
      togglePanel('.tpl-manual-cut', !val('id_cut_size'));
      togglePanel('.tpl-manual-sheet', !val('id_sheet_size'));
      togglePanel('.tpl-manual-margins', !cutDims());

      var printBox = el('id_print_barcode');
      var printing = !printBox || printBox.checked;
      ['id_barcode_x', 'id_barcode_y', 'id_barcode_width', 'id_barcode_height']
        .forEach(function (id) {
          var input = el(id);
          if (!input) return;
          var row = input.closest('.form-row');
          if (!row) return;
          row.classList.toggle('tpl-hidden', !printing && !hasErrors(row));
        });
      updateBarcodeNote();
    }

    function updateBarcodeNote() {
      var note = el('tpl-barcode-override');
      if (!note) return;
      var select = el('id_cutter_program');
      var option = select && select.selectedOptions ? select.selectedOptions[0] : null;
      var x = option && option.dataset ? option.dataset.barcodeXIn : undefined;
      var y = option && option.dataset ? option.dataset.barcodeYIn : undefined;
      var printBox = el('id_print_barcode');
      var printing = !printBox || printBox.checked;
      if (x !== undefined && y !== undefined && printing) {
        note.textContent =
          'This cutter program sets the barcode position to ' +
          fmt(parseFloat(x)) + ' in from left, ' + fmt(parseFloat(y)) +
          ' in from bottom — the template coordinates below are ignored.';
        note.classList.remove('tpl-hidden');
      } else {
        note.textContent = '';
        note.classList.add('tpl-hidden');
      }
    }

    function fitGrid() {
      var cut = cutDims();
      var sheet = sheetDims();
      if (!cut || !sheet) return null;
      var bleed = bleedValue();
      var cellW = cut.w + 2 * bleed;
      var cellH = cut.h + 2 * bleed;
      if (cellW <= 0 || cellH <= 0) return null;
      var maxCols = Math.max(1, Math.floor((sheet.w + 0.000001) / cellW));
      var maxRows = Math.max(1, Math.floor((sheet.h + 0.000001) / cellH));
      return { cols: maxCols, rows: maxRows, cells: maxCols * maxRows };
    }

    function updateFitNote() {
      var button = el('tpl-fit-grid');
      var note = el('tpl-fit-grid-note');
      if (!button || !note) return;
      var fit = fitGrid();
      if (!fit) {
        button.disabled = true;
        note.textContent = 'Choose cut and sheet sizes to calculate the max grid.';
        return;
      }
      button.disabled = false;
      var cols = parseInt(val('id_columns'), 10) || 1;
      var rows = parseInt(val('id_rows'), 10) || 1;
      if (cols === fit.cols && rows === fit.rows) {
        note.textContent = 'Already fitted: ' + fit.cols + ' × ' + fit.rows +
          ' = ' + fit.cells + ' cells';
      } else {
        note.textContent = 'Max grid: ' + fit.cols + ' × ' + fit.rows +
          ' = ' + fit.cells + ' cells';
      }
    }

    function updateLocal() {
      updateDerived();
      updateVisibility();
      updateFitNote();
    }

    function collectParams() {
      return new URLSearchParams({
        cut_size: val('id_cut_size'),
        sheet_size: val('id_sheet_size'),
        cut_width: val('id_cut_width'),
        cut_height: val('id_cut_height'),
        sheet_width: val('id_sheet_width'),
        sheet_height: val('id_sheet_height'),
        bleed: val('id_bleed'),
        columns: val('id_columns'),
        rows: val('id_rows'),
        margin_top: val('id_margin_top'),
        margin_right: val('id_margin_right'),
        margin_bottom: val('id_margin_bottom'),
        margin_left: val('id_margin_left'),
        barcode_x: val('id_barcode_x'),
        barcode_y: val('id_barcode_y'),
        barcode_width: val('id_barcode_width'),
        barcode_height: val('id_barcode_height'),
        print_barcode: el('id_print_barcode') && el('id_print_barcode').checked ? '1' : '0',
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
      updateLocal();
      fetchPreview(180);
    }

    var watched = [
      'id_cut_size', 'id_sheet_size',
      'id_cut_width', 'id_cut_height',
      'id_sheet_width', 'id_sheet_height',
      'id_bleed', 'id_columns', 'id_rows',
      'id_margin_top', 'id_margin_right', 'id_margin_bottom', 'id_margin_left',
      'id_barcode_x', 'id_barcode_y', 'id_barcode_width', 'id_barcode_height',
      'id_print_barcode', 'id_cutter_program',
    ];
    watched.forEach(function (id) {
      var field = el(id);
      if (!field) return;
      field.addEventListener('input', onFieldChange);
      field.addEventListener('change', onFieldChange);
    });

    var fitButton = el('tpl-fit-grid');
    if (fitButton) {
      fitButton.addEventListener('click', function () {
        var fit = fitGrid();
        if (!fit) return;
        var cols = el('id_columns');
        var rows = el('id_rows');
        if (cols) cols.value = fit.cols;
        if (rows) rows.value = fit.rows;
        updateLocal();
        fetchPreview(0);
      });
    }

    var startSelect = el('tpl-start-from');
    if (startSelect) {
      startSelect.addEventListener('change', function () {
        if (!this.value) return;
        var base = this.dataset.addUrl || window.location.pathname;
        window.location.href = base + '?duplicate=' + encodeURIComponent(this.value);
      });
    }

    updateLocal();
    fetchPreview(0);
  });
})();
