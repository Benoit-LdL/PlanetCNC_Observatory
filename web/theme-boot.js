// Day or night, before the page is drawn (a plain script in <head>): what the device is set to, unless
// the logo at the top left (the switch) chose the other one since the device last switched. The choice
// is kept with the device's theme of that moment, so it lasts only until the device changes (e.g. at
// dusk). topbar-boot.js runs the switch and follows the device while the page is open.
(function () {
  // The theme to show for the device's `device`: the logo's `pick` ({theme, device}) while it was made for it
  // (topbar-boot.js uses this too)
  window.themeFor = function (pick, device) {
    return pick && pick.device === device && (pick.theme === 'light' || pick.theme === 'dark') ? pick.theme : device;
  };
  var device = matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  var pick = null;
  try {
    localStorage.removeItem('theme');   // the old choice, kept forever: the device decides again
    pick = JSON.parse(localStorage.getItem('themePick'));
  } catch (e) { /* no storage, or nothing readable */ }
  var t = window.themeFor(pick, device);
  if (t === device) try { localStorage.removeItem('themePick'); } catch (e) { /* no storage, or no pick to drop */ }
  document.documentElement.setAttribute('data-theme', t);
})();
