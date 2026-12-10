// The top bar and the page menu, drawn before the page is first shown. A plain script placed right
// after the menu (<nav id="pagenav">), so it runs while the page loads: the menu, and the machine
// name, status, E-stop and update dot as the previous page last showed them (kept in
// sessionStorage by nav.js). With the page transition in style.css the bar and the menu stay
// still when moving between pages; the page's own scripts take over from its first update.
// It also runs the day / night switch, the logo at the top left (the theme itself is set by theme-boot.js).
// What this script does, and nothing else (the live parts are ES modules that nav.js loads: gauges.js, shop-bar.js,
// viewers.js, estop.js): the bar's and the menu's HTML, with empty places for the air, shop and viewers buttons
// and the rings; the day / night switch; the logo's parallax; and the restore. The restore also pastes what the
// widgets looked like when the previous page was left (a snapshot of their HTML, kept by nav.js), so they are
// there before the first picture and their modules only take over.
(function () {
  'use strict';
  let FILLED = { system: true };   // filled icons; the others are drawn as outlines
  let ICON = {
    dashboard: '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/>'
      + '<rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
    // media/surfacing-a.svg: the bit (shank and wide head) over the stock, one half surfaced, and the way it goes
    surfacing: '<g class="a-bit"><rect x="7.5" y="2" width="3" height="5" rx="0.5"/><rect x="4" y="7" width="10" height="3.5" rx="1"/></g>'
      + '<path d="M3 14.5H15V12.5H21V21H3Z"/><path d="M16 5H21M19 3l2 2-2 2"/>',
    // media/stock-bit-b.svg: a block of stock and an end mill
    materials: '<g class="a-stock"><path d="M2 12l6-3 6 3-6 3z"/><path d="M2 12v6.5l6 3 6-3V12M8 15v6.5"/></g>'
      + '<g class="a-mill"><rect x="16.5" y="2" width="5" height="6" rx="0.5"/><path d="M17.5 8V20.5H20.5V8"/>'
      + '<path d="M17.5 11.5l3-1.5M17.5 14.5l3-1.5M17.5 17.5l3-1.5"/></g>',
    // a clock with an arrow going back round it: the jobs so far
    history: '<path d="M3 12a9 9 0 1 0 2.64-6.36L3 8.3"/><path d="M3 3v5.3h5.3"/><path d="M12 7v5l3.5 2"/>',
    settings: '<circle cx="12" cy="12" r="3"/>'
      + '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06'
        + 'a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4'
        + 'a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3'
        + 'a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06'
        + 'A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09'
        + 'a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9'
        + 'a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
    // mdiServerOutline (Material Design Icons, Apache 2.0): a filled shape, see .pagelink svg.fill
    system: '<path d="M2 4.6V9.4C2 10.3 2.5 11 3.2 11H20.9C21.5 11 22.1 10.3 22.1 9.4V4.6C22 3.7 21.5 3 20.8 3H3.2'
      + 'C2.5 3 2 3.7 2 4.6M20 9H4V5H20V9M2 14.6V19.4C2 20.3 2.5 21 3.2 21H20.9C21.5 21 22.1 20.3 22.1 19.4'
      + 'V14.6C22.1 13.7 21.6 13 20.9 13H3.2C2.5 13 2 13.7 2 14.6M20 19H4V15H20V19Z"/>'
      + '<path class="a-led" d="M10 8V6H9V8H10ZM5 8H7V6H5V8ZM10 18V16H9V18H10ZM5 18H7V16H5V18Z"/>',
  };
  let PAGES = [
    ['dashboard', '/', 'Dashboard', 'The machine, live'],
    ['surfacing', '/surfacing', 'Surfacing', 'Make a program that surfaces rough stock flat'],
    ['materials', '/materials', 'Stock &amp; Bit', 'The stocks and surfacing bits used by Surfacing'],
    ['history', '/history', 'History', 'Jobs, statistics and maintenance'],
    ['settings', '/settings', 'Settings', 'Machine name, camera, Files folder, tool in the 3D view, Telegram and timelapse, MQTT, air quality, logs'],
    ['system', '/system', 'System', 'Versions, updates, the Raspberry Pi'],
  ];
  // The bar itself, the same on every page (each page has an empty <header class="topbar" id="topbar">): the logo
  // that switches day / night, the name, the status and the E-stop (estop.js and nav.js fill them in).
  const PEOPLE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/>'
    + '<path d="M15.5 4.7a3.5 3.5 0 0 1 0 6.6M18 14.2a6.5 6.5 0 0 1 3.5 5.8"/></svg>';
  let topbar = document.getElementById('topbar');
  if (topbar) {
    topbar.innerHTML = '<button class="logo-btn" id="themeBtn" type="button"><img class="logo-night" src="logo-moon.png" alt="" width="40" height="40">'
      + '<img class="logo-day" src="logo-space.png" alt="" width="40" height="40"></button>'
      + '<a class="brand" href="/" title="Observatory: the dashboard"><span class="brand-text"><b>Observatory</b>'
      + '<span id="machineName">PlanetCNC</span></span></a>'
      // The shop devices, the air button and the viewers: filled by shop-bar.js, gauges.js and viewers.js
      + '<div class="shop-bar" role="group" aria-label="Shop devices" hidden></div><span class="topbar-gap"></span>'
      + '<button class="shop-btn" type="button" aria-expanded="false" hidden></button>'
      + '<button class="air-btn" type="button" aria-expanded="false" hidden></button>'
      + '<button class="viewers" type="button" aria-expanded="false" hidden>' + PEOPLE_ICON + '<span></span></button>'
      + '<div class="status" id="status" data-state="offline">Offline</div>'
      + '<button class="estop-btn" type="button" data-estop disabled><svg viewBox="0 0 24 24" aria-hidden="true">'
      + '<path d="M8.2 2h7.6L22 8.2v7.6L15.8 22H8.2L2 15.8V8.2z"/><path d="M12 7.5v5.5M12 16.5v.01"/></svg>'
      + '<span class="estop-label">E-STOP</span></button>';
  }
  let nav = document.getElementById('pagenav');
  if (nav) {
    let cur = nav.getAttribute('data-page');
    nav.innerHTML = PAGES.map(function (p) {
      let on = p[0] === cur;
      return '<a class="pagelink' + (on ? ' active' : '') + '" href="' + p[1] + '" data-nav="' + p[0] + '" data-desc="' + p[3] + '" title="' + p[3] + '"'
        + (on ? ' aria-current="page"' : '') + '><span class="ind"><svg viewBox="0 0 24 24" aria-hidden="true"'
        + (FILLED[p[0]] ? ' class="fill"' : '') + '>' + ICON[p[0]] + '</svg>'
        + (p[0] === 'system' || p[0] === 'history' ? '<i class="nav-dot" hidden></i>' : '') + '</span><span>' + p[2] + '</span></a>';
    }).join('')
      // The air quality (when set up) and the Raspberry Pi's health at the bottom of the menu, on every
      // page (filled by nav.js)
      + '<div class="air-gauges" hidden></div><div class="pi-gauges" hidden></div>';

    // The icons' animations (style.css, .play): with a mouse, while it is on the item; on a phone (no
    // hover), the item tapped plays once the page it opens is there: after it is built and the page
    // transition is done, never on the page being left
    let links = nav.querySelectorAll('.pagelink');
    let mouse = matchMedia('(hover: hover)').matches;
    for (const link of links) {
      if (mouse) {
        link.addEventListener('mouseenter', () => link.classList.add('play'));
        link.addEventListener('mouseleave', () => link.classList.remove('play'));
      } else {
        link.addEventListener('click', () => {
          try { sessionStorage.setItem('obs.menuPlay', link.getAttribute('data-nav')); } catch (e) { /* no storage */ }
        });
      }
    }
    if (!mouse) {
      let tapped = null;
      try { tapped = sessionStorage.getItem('obs.menuPlay'); sessionStorage.removeItem('obs.menuPlay'); } catch (e) { /* no storage */ }
      let mine = tapped === cur && nav.querySelector('.pagelink[data-nav="' + cur + '"]');
      if (mine) {
        let play = function () { setTimeout(function () { mine.classList.add('play'); }, 350); };
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', play); else play();
      }
    }
  }

  // Parallax: when the page scrolls, the sky behind the cards follows at a quarter of the speed,
  // so it seems far away. Only the page itself (the document, or a page's main.page), not the
  // panels inside it (G-code, console). style.css reads --sky-shift.
  let skyAt = 0, skyFrame = 0;
  document.addEventListener('scroll', function (e) {
    let t = e.target === document ? document.scrollingElement : e.target;
    if (!t || !(t === document.scrollingElement || (t.classList && t.classList.contains('page')))) return;
    skyAt = t.scrollTop;
    if (!skyFrame) {
      skyFrame = requestAnimationFrame(function () {
        skyFrame = 0;
        document.documentElement.style.setProperty('--sky-shift', (-skyAt * 0.25).toFixed(1) + 'px');
      });
    }
  }, { capture: true, passive: true });

  // Day / night: the logo at the top left is the switch (its turning wheel is in style.css, .logo-btn).
  // The new theme spreads over the page in a circle growing from the logo, as a view transition; where
  // the browser has none, or with reduced motion, it just switches.
  let root = document.documentElement;
  let btn = document.getElementById('themeBtn');
  function label() {
    if (!btn) return;
    let dark = root.getAttribute('data-theme') !== 'light';
    btn.title = dark ? 'Switch to day mode' : 'Switch to night mode';
    btn.setAttribute('aria-label', btn.title);
  }
  // The device's own day / night (theme-boot.js): followed live; a click on the logo overrides it until
  // the device switches next, and a click back to the device's theme drops the override.
  let deviceMq = matchMedia('(prefers-color-scheme: light)');
  function deviceTheme() { return deviceMq.matches ? 'light' : 'dark'; }
  function applyTheme(next) {
    if (root.getAttribute('data-theme') === next) return;
    root.setAttribute('data-theme', next);
    label();
    document.dispatchEvent(new CustomEvent('themechange', { detail: next }));   // the 3D views recolour
  }
  function setTheme(next) {
    let device = deviceTheme();
    try {
      if (next === device) localStorage.removeItem('obs.themePick');
      else localStorage.setItem('obs.themePick', JSON.stringify({ theme: next, device: device }));
    } catch (e) { /* not remembered */ }
    applyTheme(next);
  }
  deviceMq.addEventListener('change', function () {
    try { localStorage.removeItem('obs.themePick'); } catch (e) { /* no storage */ }
    applyTheme(deviceTheme());
  });
  // Another tab switched with its logo, or the device switched there first: the same here
  window.addEventListener('storage', function (e) {
    if (e.key !== 'obs.themePick') return;
    let pick = null;
    try { pick = JSON.parse(e.newValue); } catch (err) { /* unreadable: follow the device */ }
    applyTheme(window.themeFor(pick, deviceTheme()));
  });
  label();
  if (btn) {
    // After a click the wheel turns all the way (the new logo upright), not back to the hover preview:
    // that waits until the pointer has left the logo, or the focus has
    let unswitch = function () { btn.classList.remove('switched'); };
    btn.addEventListener('mouseleave', unswitch);
    btn.addEventListener('blur', unswitch);
    btn.addEventListener('click', function () {
      btn.classList.add('switched');
      let next = root.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
      let calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (!document.startViewTransition || calm) { setTheme(next); return; }
      let r = btn.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
      let end = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));   // to the farthest corner
      root.classList.add('theme-anim');   // before the old picture is taken: the whole page in one (style.css)
      let vt = document.startViewTransition(function () { setTheme(next); });
      vt.ready.then(function () {
        root.animate({ clipPath: ['circle(0px at ' + x + 'px ' + y + 'px)', 'circle(' + end + 'px at ' + x + 'px ' + y + 'px)'] },
          { duration: 650, easing: 'cubic-bezier(.4, 0, .2, 1)', pseudoElement: '::view-transition-new(root)' });
      }).catch(function () { /* skipped: the theme is switched all the same */ });
      vt.finished.then(function () { root.classList.remove('theme-anim'); }, function () { root.classList.remove('theme-anim'); });
    });
  }

  let c = null;
  try { c = JSON.parse(sessionStorage.getItem('obs.topbar') || 'null'); } catch (e) { /* no storage */ }
  if (!c) return;
  let name = document.getElementById('machineName');
  if (name && c.name) { name.textContent = c.name; }
  let st = document.getElementById('status');
  if (st && c.status) { st.setAttribute('data-state', c.status[0]); st.textContent = c.status[1]; }
  let dot = nav && nav.querySelector('[data-nav=system] .nav-dot');
  if (dot) dot.hidden = !c.dot;
  let mdot = nav && nav.querySelector('[data-nav=history] .nav-dot');
  if (mdot) mdot.hidden = !c.maint;
  // The widgets as they were (nav.js: SNAPSHOT): each place takes the HTML the previous page had in it
  if (c.snap && c.snap.v === 1) {
    for (const sel in c.snap.html) {
      const el = document.querySelector(sel);
      if (el) el.outerHTML = c.snap.html[sel];
    }
  }
  if (c.estop) {
    // As last shown. Pressing it before this page's first update just asks the server, which
    // refuses when TNG isn't connected - the E-stop only ever switches TNG's E-stop on.
    let bs = document.querySelectorAll('.topbar [data-estop]');
    for (let i = 0; i < bs.length; i++) {
      bs[i].querySelector('.estop-label').textContent = c.estop.label;
      bs[i].title = c.estop.title;
      bs[i].disabled = c.estop.disabled;
      bs[i].classList.toggle('on', c.estop.on);
    }
  }
})();
