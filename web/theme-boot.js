// Day or night, before the page is drawn (a plain script in <head>): what the device is set to, unless
// the logo at the top left (the switch) chose the other one since the device last switched. The choice
// is kept with the device's theme of that moment, so it lasts only until the device changes (e.g. at
// dusk). topbar-boot.js runs the switch and follows the device while the page is open.
(function () {
  'use strict';
  // The theme to show for the device's `device`: the logo's `pick` ({theme, device}) while it was made for it
  // (topbar-boot.js uses this too)
  window.themeFor = (pick, device) =>
    pick && pick.device === device && (pick.theme === 'light' || pick.theme === 'dark') ? pick.theme : device;
  // What this browser remembers is kept under one prefix, obs.*; the names it had before are moved once
  // (this script runs first on every page but the camera page, so the other files only know the new names).
  const MOVED = { themePick: 'obs.themePick', cncTab: 'obs.tab', cncCamPick: 'obs.camPick',
    cncCamHidden: 'obs.camHidden', cncOutline: 'obs.outline', 'surfacing.form': 'obs.surfacing.form',
    'view.machine': 'obs.viewMachine',
    viewerId: 'obs.viewerId' };
  try {
    for (const old in MOVED) {
      const v = localStorage.getItem(old);
      if (v === null) continue;
      if (localStorage.getItem(MOVED[old]) === null) localStorage.setItem(MOVED[old], v);
      localStorage.removeItem(old);
    }
  } catch (e) { /* no storage */ }
  const device = matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  let pick = null;
  try {
    localStorage.removeItem('theme');   // the old choice, kept forever: the device decides again
    pick = JSON.parse(localStorage.getItem('obs.themePick'));
  } catch (e) { /* no storage, or nothing readable */ }
  const t = window.themeFor(pick, device);
  if (t === device) try { localStorage.removeItem('obs.themePick'); } catch (e) { /* no storage, or no pick to drop */ }
  document.documentElement.setAttribute('data-theme', t);
})();
