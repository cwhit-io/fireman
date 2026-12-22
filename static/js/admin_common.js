/**
 * Shared admin helpers: import panel toggle/loading and small UI affordances.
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
    var copyBound = window.__emberAdminCopy;
    if (!copyBound) {
      window.__emberAdminCopy = true;
      document.addEventListener('click', function (event) {
        var button = event.target.closest('[data-copy]');
        if (!button) return;
        navigator.clipboard.writeText(button.dataset.copy).then(function () {
          var label = button.textContent;
          button.textContent = 'Copied';
          setTimeout(function () { button.textContent = label; }, 1200);
        });
      });
    }

    var sidebar = document.getElementById('sidebar');
    var menuToggle = document.getElementById('menu-toggle');
    if (sidebar && menuToggle) {
      menuToggle.addEventListener('click', function () {
        // dashboard.js toggles its bootstrap utility classes first; replace
        // them with sb-open so our flex-column mobile drawer wins cleanly.
        var open = sidebar.classList.contains('!block');
        sidebar.classList.remove('!block', '!hidden');
        sidebar.classList.toggle('sb-open', open);
        menuToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      });
    }

    document.querySelectorAll('[data-toggle-import]').forEach(function (button) {
      button.addEventListener('click', function () {
        var panelId = button.getAttribute('aria-controls') || 'admin-import-panel';
        var panel = document.getElementById(panelId);
        if (!panel) return;
        var opening = panel.hasAttribute('hidden');
        if (opening) {
          panel.removeAttribute('hidden');
        } else {
          panel.setAttribute('hidden', '');
        }
        button.setAttribute('aria-expanded', opening ? 'true' : 'false');
      });
    });

    document.querySelectorAll('[data-import-form]').forEach(function (form) {
      form.addEventListener('submit', function () {
        var progress = form.querySelector('[data-import-progress]');
        if (progress) progress.removeAttribute('hidden');
        var submit = form.querySelector('button[type="submit"]');
        if (submit) {
          submit.disabled = true;
          submit.textContent = 'Importing…';
        }
      });
    });
  });
})();
