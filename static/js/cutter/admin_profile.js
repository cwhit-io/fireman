/**
 * Cutter profile admin: live geometry preview, derived dimensions, fit-grid
 * helper, and start-from-template/profile quick links.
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
    var form = document.getElementById('cutterprofile_form');
    var panel = document.getElementById('cutter-layout-preview');
    if (!form || !panel) return;

    var previewUrl = panel.dataset.previewUrl || '';
    var svgBox = document.getElementById('cutter-preview-svg');
    var warningBox = document.getElementById('cutter-preview-warnings');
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
      return {
        w: w,
        h: h,
        label: option.textContent.trim().replace(/\s+/g, ' '),
      };
    }

    function updateDerived() {
      var sheetOut = el('cutter-derived-sheet');
      var cutOut = el('cutter-derived-cut');
      var sheet = dimsFromSelect('id_sheet_size');
      var cut = dimsFromSelect('id_cut_size');
      if (sheetOut) {
        sheetOut.textContent = sheet ? sheet.label : 'Choose a sheet size';
      }
      if (cutOut) {
        cutOut.textContent = cut ? cut.label : 'Choose a cut size';
      }
    }

    function fitGrid() {
      var sheet = dimsFromSelect('id_sheet_size');
      var cut = dimsFromSelect('id_cut_size');
      if (!sheet || !cut) return null;
      var bleed = num('id_bleed') || 0;
      var gutterH = num('id_gutter_horizontal') || 0;
      var gutterV = num('id_gutter_vertical') || 0;
      var cellW = cut.w + 2 * bleed;
      var cellH = cut.h + 2 * bleed;
      if (cellW <= 0 || cellH <= 0) return null;
      var maxCols = Math.max(
        1,
        Math.floor((sheet.w + gutterH + 0.000001) / (cellW + gutterH))
      );
      var maxRows = Math.max(
        1,
        Math.floor((sheet.h + gutterV + 0.000001) / (cellH + gutterV))
      );
      return { cols: maxCols, rows: maxRows, cells: maxCols * maxRows };
    }

    function updateFitNote() {
      var button = el('cutter-fit-grid');
      var note = el('cutter-fit-grid-note');
      if (!button || !note) return;
      var fit = fitGrid();
      if (!fit) {
        button.disabled = true;
        note.textContent = 'Choose sheet and cut sizes to calculate the max grid.';
        return;
      }
      button.disabled = false;
      var cols = parseInt(val('id_columns'), 10) || 1;
      var rows = parseInt(val('id_rows'), 10) || 1;
      if (cols === fit.cols && rows === fit.rows) {
        note.textContent =
          'Already fitted: ' + fit.cols + ' × ' + fit.rows +
          ' = ' + fit.cells + ' cells';
      } else {
        note.textContent =
          'Max grid: ' + fit.cols + ' × ' + fit.rows +
          ' = ' + fit.cells + ' cells';
      }
    }

    function updateLocal() {
      updateDerived();
      updateFitNote();
    }

    function collectParams() {
      return new URLSearchParams({
        sheet_size: val('id_sheet_size'),
        cut_size: val('id_cut_size'),
        bleed: val('id_bleed'),
        columns: val('id_columns'),
        rows: val('id_rows'),
        margin_top: val('id_margin_top'),
        margin_right: val('id_margin_right'),
        margin_bottom: val('id_margin_bottom'),
        margin_left: val('id_margin_left'),
        gutter_horizontal: val('id_gutter_horizontal'),
        gutter_vertical: val('id_gutter_vertical'),
        barcode_x: val('id_barcode_x'),
        barcode_y: val('id_barcode_y'),
        barcode_width: val('id_barcode_width'),
        barcode_height: val('id_barcode_height'),
        print_barcode:
          el('id_print_barcode') && el('id_print_barcode').checked ? '1' : '0',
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
      'id_sheet_size', 'id_cut_size',
      'id_bleed', 'id_columns', 'id_rows',
      'id_margin_top', 'id_margin_right', 'id_margin_bottom', 'id_margin_left',
      'id_gutter_horizontal', 'id_gutter_vertical',
      'id_barcode_x', 'id_barcode_y', 'id_barcode_width', 'id_barcode_height',
      'id_print_barcode',
    ];
    watched.forEach(function (id) {
      var field = el(id);
      if (!field) return;
      field.addEventListener('input', onFieldChange);
      field.addEventListener('change', onFieldChange);
    });

    var fitButton = el('cutter-fit-grid');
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

    var templateSelect = el('cutter-start-from-template');
    if (templateSelect) {
      templateSelect.addEventListener('change', function () {
        if (!this.value) return;
        var base = this.dataset.addUrl || window.location.pathname;
        window.location.href =
          base + '?template=' + encodeURIComponent(this.value);
      });
    }

    var profileSelect = el('cutter-start-from-profile');
    if (profileSelect) {
      profileSelect.addEventListener('change', function () {
        if (!this.value) return;
        var base = this.dataset.addUrl || window.location.pathname;
        window.location.href =
          base + '?duplicate=' + encodeURIComponent(this.value);
      });
    }

    updateLocal();
    fetchPreview(0);
  });
})();
