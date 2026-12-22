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
    var geometryFieldIds = [
      'id_sheet_size', 'id_cut_size',
      'id_bleed', 'id_columns', 'id_rows',
      'id_margin_top', 'id_margin_right', 'id_margin_bottom', 'id_margin_left',
      'id_gutter_horizontal', 'id_gutter_vertical',
      'id_crease_lines', 'id_slit_lines', 'id_perforation_lines',
    ];
    var initialGeometry = {};

    function el(id) {
      return document.getElementById(id);
    }

    function val(id) {
      var node = el(id);
      return node ? node.value : '';
    }

    // Capture the server-rendered geometry so previews can mirror save_model,
    // which drops imported exact line arrays when geometry fields are edited.
    geometryFieldIds.forEach(function (id) {
      initialGeometry[id] = val(id);
    });

    function geometryChanged() {
      return geometryFieldIds.some(function (id) {
        return val(id) !== initialGeometry[id];
      });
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
        name: val('id_name'),
        duplo_code: val('id_duplo_code'),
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
        crease_lines: val('id_crease_lines'),
        slit_lines: val('id_slit_lines'),
        perforation_lines: val('id_perforation_lines'),
        duplo_settings: val('id_duplo_settings'),
        geometry_changed: geometryChanged() ? '1' : '0',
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

    function duploLineText(line) {
      var parts = [];
      if (line.position_in !== undefined && line.position_in !== null) {
        parts.push(String(line.position_in) + ' in');
      }
      if (line.position_mm !== undefined && line.position_mm !== null) {
        parts.push(String(line.position_mm) + ' mm');
      }
      return parts.join(' / ');
    }

    function renderDuploList(listId, items, emptyText, formatter) {
      var list = el(listId);
      if (!list) return;
      list.innerHTML = '';
      if (!items || !items.length) {
        var empty = document.createElement('li');
        empty.textContent = emptyText;
        list.appendChild(empty);
        return;
      }
      items.forEach(function (item) {
        var li = document.createElement('li');
        li.textContent = formatter(item);
        list.appendChild(li);
      });
    }

    function updateDuplo(duplo) {
      if (!duplo) return;
      var taskOut = el('cutter-duplo-task');
      var gridOut = el('cutter-duplo-grid');
      var nameOut = el('cutter-duplo-name');
      var barcodeOut = el('cutter-duplo-barcode');
      var layout = duplo.layout || null;
      if (taskOut) {
        taskOut.textContent =
          layout && layout.task_number !== null && layout.task_number !== undefined
            ? String(layout.task_number)
            : '—';
      }
      if (gridOut) {
        gridOut.textContent = layout
          ? String(layout.grid.columns) + ' × ' + String(layout.grid.rows)
          : '—';
      }
      if (nameOut) {
        nameOut.textContent = layout ? (layout.duplo_job_name || '—') : '—';
      }
      if (barcodeOut) {
        barcodeOut.textContent = layout ? (layout.barcode_value || '—') : '—';
      }

      var errorBox = el('cutter-duplo-errors');
      if (errorBox) {
        errorBox.innerHTML = '';
        var errors = duplo.errors || [];
        errors.forEach(function (text) {
          var line = document.createElement('div');
          line.textContent = text;
          errorBox.appendChild(line);
        });
        errorBox.hidden = !errors.length;
      }

      var body = el('cutter-duplo-layout-body');
      if (body) {
        if (layout) {
          var settings = duplo.settings || {};
          var slotItems = Object.keys(settings.slots || {}).map(function (slotKey) {
            var slot = settings.slots[slotKey];
            var tools = slot.tools || {};
            return (
              'Slot ' + slotKey + ': ' + (slot.module || '') +
              ' — L ' + (tools.left || '—') + ', R ' + (tools.right || '—')
            );
          });
          var machineItems = Object.keys(settings.machine || {}).map(function (key) {
            return key + ': ' + settings.machine[key];
          });
          body.innerHTML =
            '<div class="cutter-duplo-block"><h3>Slitter channels (1–8, from right edge)</h3>' +
            '<ul id="cutter-duplo-slitters"></ul></div>' +
            '<div class="cutter-duplo-block"><h3>Slot modules &amp; tools</h3>' +
            '<ul id="cutter-duplo-slots"></ul></div>' +
            '<div class="cutter-duplo-block"><h3>Machine settings</h3>' +
            '<ul id="cutter-duplo-machine"></ul></div>' +
            '<div class="cutter-duplo-block"><h3>Marks, fold &amp; flags</h3>' +
            '<ul id="cutter-duplo-jobmeta"></ul></div>' +
            '<div class="cutter-duplo-block"><h3>Longitudinal cuts/slits (from right edge)</h3>' +
            '<ul id="cutter-duplo-longitudinal"></ul></div>' +
            '<div class="cutter-duplo-block"><h3>Transverse cuts (from lead edge)</h3>' +
            '<ul id="cutter-duplo-transverse"></ul></div>' +
            '<div class="cutter-duplo-block"><h3>Creases (from lead edge)</h3>' +
            '<ul id="cutter-duplo-creases"></ul></div>' +
            '<div class="cutter-duplo-block"><h3>Perforations</h3>' +
            '<ul id="cutter-duplo-perforations"></ul></div>';
          renderDuploList(
            'cutter-duplo-slitters',
            layout.slitters || [],
            'No slitter channels',
            function (slitter) {
              return (
                'Slitter ' + slitter.channel + ': ' +
                (slitter.unused
                  ? 'unused'
                  : String(slitter.in) + ' in / ' + String(slitter.mm) + ' mm')
              );
            }
          );
          renderDuploList(
            'cutter-duplo-slots',
            slotItems,
            'No slot modules',
            function (line) { return line; }
          );
          renderDuploList(
            'cutter-duplo-machine',
            machineItems,
            'No machine settings',
            function (line) { return line; }
          );
          var fold = settings.fold || {};
          var flags = settings.flags || {};
          renderDuploList(
            'cutter-duplo-jobmeta',
            [
              'Side mark: ' + (settings.side_mark_units || 0) + ' units (0.1 mm)',
              'Lead mark: ' + (settings.lead_mark_units || 0) + ' units (0.1 mm)',
              'Fold: ' + (fold.fold_type || '—') + ' ' + (fold.folds || []),
              'Header flags: c0=' + (flags.c0 !== undefined ? flags.c0 : '—') +
                ', c1=' + (flags.c1 !== undefined ? flags.c1 : '—'),
              'Opaque preserved bytes: ' + Object.keys(settings.opaque || {}).length,
            ],
            'No marks or flags',
            function (line) { return line; }
          );
          renderDuploList(
            'cutter-duplo-longitudinal',
            layout.longitudinal_cuts,
            'No longitudinal cuts',
            duploLineText
          );
          renderDuploList(
            'cutter-duplo-transverse',
            layout.transverse_cuts,
            'No transverse cuts',
            duploLineText
          );
          renderDuploList(
            'cutter-duplo-creases',
            layout.creases,
            'No creases',
            duploLineText
          );
          renderDuploList(
            'cutter-duplo-perforations',
            layout.perforations,
            'No perforations',
            function (line) {
              return (
                (line.orientation ? line.orientation + ': ' : '') +
                duploLineText(line)
              );
            }
          );
        } else {
          body.innerHTML =
            '<p class="tpl-muted">Choose sheet and cut sizes to derive the Duplo layout.</p>';
        }
      }

      var checkBox = el('cutter-duplo-checks');
      if (checkBox) {
        checkBox.innerHTML = '';
        (duplo.checks || []).forEach(function (check) {
          var row = document.createElement('div');
          row.className =
            'cutter-duplo-check ' +
            (check.ok ? 'is-ok' : 'is-fail') +
            ' cutter-duplo-check-' +
            (check.severity || 'info');
          var title = document.createElement('strong');
          title.textContent = check.name || '';
          var detail = document.createElement('span');
          detail.textContent = check.detail || '';
          row.appendChild(title);
          row.appendChild(detail);
          checkBox.appendChild(row);
        });
      }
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
            updateDuplo(payload.duplo);
          })
          .catch(function () {});
      }, delay);
    }

    function onFieldChange() {
      updateLocal();
      fetchPreview(180);
    }

    var watched = [
      'id_name', 'id_duplo_code',
      'id_sheet_size', 'id_cut_size',
      'id_bleed', 'id_columns', 'id_rows',
      'id_margin_top', 'id_margin_right', 'id_margin_bottom', 'id_margin_left',
      'id_gutter_horizontal', 'id_gutter_vertical',
      'id_barcode_x', 'id_barcode_y', 'id_barcode_width', 'id_barcode_height',
      'id_crease_lines', 'id_slit_lines', 'id_perforation_lines',
      'id_duplo_settings',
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
