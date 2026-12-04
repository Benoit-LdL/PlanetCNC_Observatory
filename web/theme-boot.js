// Day or night, before the page is drawn (a plain script in <head>): what the device is set to, unless
// the logo at the top left (the switch) chose the other one since the device last switched. The choice
// is kept with the device's theme of that moment, so it lasts only until the device changes (e.g. at
// dusk). topbar-boot.js runs the switch and follows the device while the page is open.
(function () {
  var mq = window.matchMedia && matchMedia('(prefers-color-scheme: light)');
  var device = mq && mq.matches ? 'light' : 'dark';
  var t = device, pick = null;
  try {
    localStorage.removeItem('theme');   // the old choice, kept forever: the device decides again
    pick = JSON.parse(localStorage.getItem('themePick'));
  } catch (e) { /* no storage, or nothing readable */ }
  if (pick && pick.device === device && (pick.theme === 'light' || pick.theme === 'dark')) t = pick.theme;
  else try { localStorage.removeItem('themePick'); } catch (e) { /* no storage */ }
  document.documentElement.setAttribute('data-theme', t);
})();
