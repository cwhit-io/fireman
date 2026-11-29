// Light/dark toggle. Persists "ember" or "ember-dark" in localStorage.
// Runs before CSS when loaded from <head>, so the saved theme paints first.
(function () {
  var LIGHT = 'ember';
  var DARK = 'ember-dark';
  var LEGACY_DARK = {
    dark: 1,
    synthwave: 1,
    halloween: 1,
    forest: 1,
    luxury: 1,
    dracula: 1,
    night: 1,
    dim: 1,
    coffee: 1,
    abyss: 1,
    black: 1
  };

  function read() {
    try { return localStorage.getItem('theme'); } catch (e) { return null; }
  }

  function write(theme) {
    try { localStorage.setItem('theme', theme); } catch (e) {}
  }

  function resolve(name) {
    if (name === DARK || LEGACY_DARK[name]) return DARK;
    return LIGHT;
  }

  function sync() {
    var dark = document.documentElement.getAttribute('data-theme') === DARK;
    var label = dark ? 'Switch to light theme' : 'Switch to dark theme';
    document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
      btn.setAttribute('aria-pressed', dark ? 'true' : 'false');
      btn.setAttribute('aria-label', label);
      btn.title = label;
    });
  }

  function apply(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    write(theme);
    sync();
  }

  var stored = read();
  var theme = resolve(stored);
  document.documentElement.setAttribute('data-theme', theme);
  if (stored !== theme) write(theme);

  function bind() {
    sync();
    document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
      if (btn.dataset.themeBound) return;
      btn.dataset.themeBound = '1';
      btn.addEventListener('click', function () {
        var current = document.documentElement.getAttribute('data-theme');
        apply(current === DARK ? LIGHT : DARK);
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }
})();
