// The top bar and the page menu, drawn before the page is first shown. A plain script placed right
// after the menu (<nav id="pagenav">), so it runs while the page loads: the menu, and the machine
// name, status, E-stop and update dot as the previous page last showed them (kept in
// sessionStorage by nav.js). With the page transition in style.css the bar and the menu stay
// still when moving between pages; the page's own scripts take over from its first update.
// It also runs the day / night switch, the logo at the top left (the theme itself is set by theme-boot.js).
// Sections, in order (window functions exposed): the menu and the Pi rings (piGauges); the air alert and
// the air button and panel (airGauges); shop devices (shopDevices, shopIcon); what an air value and the
// Pi's power mean, in the gauge popups (climateHtml); the day / night switch; the viewers button
// (showViewers, viewerRows); the logo's parallax.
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
  // that switches day / night, the name, the status and the E-stop (system-ui.js and nav.js fill them in).
  let topbar = document.getElementById('topbar');
  if (topbar) {
    topbar.innerHTML = '<button class="logo-btn" id="themeBtn" type="button"><img class="logo-night" src="logo-moon.png" alt="" width="40" height="40">'
      + '<img class="logo-day" src="logo-space.png" alt="" width="40" height="40"></button>'
      + '<a class="brand" href="/" title="Observatory: the dashboard"><span class="brand-text"><b>Observatory</b>'
      + '<span id="machineName">PlanetCNC</span></span></a><span class="topbar-gap"></span>'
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

  // Ring gauges for the Pi's health, in every .pi-gauges box (the menu; the dashboard's Pi card
  // on a phone). pi = {gauges: [{key, label, value, unit, frac, level, tip}], power: {level, text}}
  // as nav.js makes it, or null to hide them. Shared with nav.js through window.
  function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  // The top bar is refreshed on every state message (5-10 a second): these write to the page only what changed
  function setAttr(el, name, value) { value = String(value); if (el.getAttribute(name) !== value) el.setAttribute(name, value); }
  function setText(el, text) { if (el.textContent !== text) el.textContent = text; }
  function setHtml(el, html) { if (el.lastHtml !== html) { el.lastHtml = html; el.innerHTML = html; } }
  function setHidden(el, hidden) { if (el.hidden !== hidden) el.hidden = hidden; }
  function ringHtml(g) {
    return '<span class="gauge" data-g="' + g.key + '"><svg viewBox="0 0 40 40" aria-hidden="true">'
      + '<circle class="g-track" cx="20" cy="20" r="16"/><circle class="g-val" cx="20" cy="20" r="16" pathLength="100"/></svg>'
      + '<b></b><span>' + esc(g.label) + '</span></span>';
  }
  /** Draw the rings of `gauges` in `box` (rebuilt only when the set of rings changes); `before` and
   *  `after` are extra HTML around them, put in when the box is rebuilt. */
  function fillRings(box, gauges, before, after) {
    let keys = gauges.map(function (g) { return g.key; }).join(',');
    if (box.getAttribute('data-keys') !== keys) {
      box.setAttribute('data-keys', keys);
      box.innerHTML = before + gauges.map(ringHtml).join('') + after;
    }
    for (let k = 0; k < gauges.length; k++) {
      let g = gauges[k], el = box.querySelector('[data-g="' + g.key + '"]');
      setAttr(el, 'data-level', g.level);
      setAttr(el.querySelector('.g-val'), 'stroke-dasharray', Math.round(Math.max(0, Math.min(1, g.frac)) * 100) + ' 100');
      setHtml(el.querySelector('b'), esc(g.value) + '<small>' + esc(g.unit) + '</small>');
    }
  }
  window.piGauges = function (pi) {
    let boxes = document.querySelectorAll('.pi-gauges');
    for (let i = 0; i < boxes.length; i++) {
      let box = boxes[i];
      setHidden(box, !pi || !pi.gauges.length);
      if (box.hidden) continue;
      fillRings(box, pi.gauges, '<span class="air-cap pi-cap"><i></i>Pi</span>',
        '<span class="pi-power" hidden><svg viewBox="0 0 24 24" aria-hidden="true">'
        + '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg></span>');
      let pw = box.querySelector('.pi-power');
      setHidden(pw, !pi.power || !pi.power.level);
      // The dot before "Pi", as before "Air": green when the power is fine, amber or red on a power
      // problem, grey when the Pi doesn't say (no vcgencmd)
      setAttr(box.querySelector('.pi-cap'), 'data-level', pi.power ? pi.power.level : 'off');
      if (pi.power) setAttr(pw, 'data-level', pi.power.level);
      // The rings and "Pi" speak for themselves: no popup, no tooltip, nothing to click or focus. Only the
      // power sign (a problem) explains itself, in the same popup as the air rings (below).
      for (let k = 0; k < pi.gauges.length; k++) {
        let g = pi.gauges[k], el = box.querySelector('[data-g="' + g.key + '"]');
        setAttr(el, 'aria-label', g.tip);
      }
      piSummaryOn(pw, pi);
      if (gaugePop && !gaugePop.box.hidden && gaugePop.el.isConnected && box.contains(gaugePop.el)) showGaugePop(gaugePop.el);
    }
    // The dashboard's Pi card (a phone): its power chip
    let chip = document.getElementById('sysPower');
    if (chip && pi) {
      piSummaryOn(chip, pi);
      if (gaugePop && !gaugePop.box.hidden && gaugePop.el === chip) showGaugePop(chip);
    }
  };
  function piSummaryOn(el, pi) {
    if (el.tabIndex !== 0) el.tabIndex = 0;
    setAttr(el, 'aria-label', 'Raspberry Pi' + (pi.up ? ', ' + pi.up : '') + (pi.power ? ', ' + pi.power.text : ''));
    el.piSummary = pi;
  }

  // The air quality rings, in every .air-gauges box (the menu; on a phone, the panel of the air button in
  // the top bar). air = {gauges: [...as above], status: {level, text}, climate: '21° 47 %', title, fresh,
  // at: when the sensor last reported (ms, this device's clock)} as nav.js makes it, or null to hide them.
  // How old the readings are: "5 s ago", and the time itself ("Last update 14:16:43 (5 s ago)")
  function airAgo(air) {
    let s = Math.max(0, (Date.now() - air.at) / 1000);
    return s < 60 ? Math.round(s) + ' s ago' : s < 3600 ? Math.round(s / 60) + ' min ago'
      : s < 86400 ? Math.floor(s / 3600) + ' h ' + Math.round(s % 3600 / 60) + ' min ago' : Math.floor(s / 86400) + ' d ago';
  }
  function airUpdated(air) {
    if (air.at == null) return '';
    return 'Last update ' + airClock(air) + ' (' + airAgo(air) + ')';
  }
  function airClock(air) {
    return new Date(air.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }
  /** Make `el` open the air summary popup (status, last update, temperature, humidity) on hover, focus or a tap. */
  function airSummaryOn(el, air) {
    if (el.tabIndex !== 0) el.tabIndex = 0;
    setAttr(el, 'aria-label', 'Air quality: ' + air.status.text + (air.at != null ? ', ' + airUpdated(air) : ''));
    el.airSummary = air;
  }
  window.airGauges = function (air) {
    airButton(air);   // first: its panel holds a box of rings, filled below
    let boxes = document.querySelectorAll('.air-gauges');
    for (let i = 0; i < boxes.length; i++) {
      let box = boxes[i];
      setHidden(box, !air);
      if (!air) continue;
      fillRings(box, air.gauges, '<span class="air-cap"><i></i>Air</span>', '<span class="air-climate"></span>');
      box.classList.toggle('down', !!air.down);   // the rings greyed: what they show isn't measured now
      let cap = box.querySelector('.air-cap');
      setAttr(cap, 'data-level', air.status.level);
      let clim = box.querySelector('.air-climate');
      setHtml(clim, climateHtml(air, ' '));   // side by side, on one line
      // "Air": the status and the last update in the same popup as the rings (below), not a browser tooltip.
      // The temperature and humidity have none: they speak for themselves.
      airSummaryOn(cap, air);
      // The rings explain themselves in a popup (below), instead of a browser tooltip
      for (let k = 0; k < air.gauges.length; k++) {
        let g = air.gauges[k], el = box.querySelector('[data-g="' + g.key + '"]');
        if (el.tabIndex !== 0) el.tabIndex = 0;
        setAttr(el, 'aria-label', g.tip);
        el.airGauge = g;
      }
      // New values while its popup is open: update it (only then: a closed popup stays closed)
      if (gaugePop && !gaugePop.box.hidden && gaugePop.el.isConnected && box.contains(gaugePop.el)) showGaugePop(gaugePop.el);
    }
    airAlert(air);
  };

  // ---- The air alert, while a value is raised (amber) or high (red), saying which: in a glowing orange frame
  // while raised, in blinking hazard tape once one is high (style.css). On a computer: a small box next to the
  // menu's air rings, on the dashboard and the Surfacing page only. On a phone: the same frame around the air
  // button and the message in its panel, on every page
  // (the button is on every page). It can't be hidden (for now): it goes when the values are back in the green.
  // While nothing is measured (air.down: the sensor offline, Home Assistant unreachable) the same box says so,
  // in a steady red frame: the air isn't being watched, so no alert would come.
  let ALERT_PAGES = { dashboard: true, surfacing: true };
  let alertEl = null;
  let alertHtml = '';        // what the box says now: a live region announces what is put into it, so it is only rewritten when this changes
  let alertOffPage = false;  // hidden because this page is none of ALERT_PAGES (on a computer): nothing to place until the window is resized
  function alertPage() {
    let nav = document.getElementById('pagenav');
    return !!nav && !!ALERT_PAGES[nav.getAttribute('data-page')];
  }
  function airAlert(air) {
    if (!document.getElementById('pagenav')) return;
    let over = air && air.fresh ? air.gauges.filter(function (g) { return g.level; }) : [];
    let high = over.some(function (g) { return g.level === 'err'; });
    let down = air && air.down;
    let on = over.length > 0 || !!down;
    // On a phone the same frame goes around the air button (its panel holds the message)
    if (airBtn) {
      airBtn.classList.toggle('alert', !!on);
      airBtn.classList.toggle('high', !!on && high && !down);
      airBtn.classList.toggle('down', !!down);
    }
    if (!on) {
      if (alertEl) setHidden(alertEl, true);
      alertHtml = '';
      alertOffPage = false;
      return;
    }
    if (!alertEl) {
      alertEl = document.createElement('div');
      alertEl.className = 'air-alert';
    }
    alertEl.classList.toggle('high', high && !down);
    alertEl.classList.toggle('down', !!down);
    // Assertive for what is bad (a high value, nothing measured), polite for "raised"
    let role = high || down ? 'alert' : 'status';
    if (alertEl.getAttribute('role') !== role) alertEl.setAttribute('role', role);
    let html = down
      ? '<div class="air-alert-in"><b class="air-alert-head">⚠ ' + esc(down.head) + '</b>'
        + '<p>' + esc(down.text) + '</p><p class="air-alert-foot">The air isn\'t being watched: no alert would come.</p></div>'
      : '<div class="air-alert-in"><b class="air-alert-head">⚠ Air quality ' + (high ? 'high' : 'raised')
        + '</b><ul>'
        + over.map(function (g) {
          let unit = AIR_INFO[g.key] && AIR_INFO[g.key].unit;
          return '<li class="' + g.level + '"><b>' + esc(g.label) + '</b> ' + esc(g.value) + (unit ? ' ' + unit : '')
            + ' <span>' + (g.level === 'err' ? 'high' : 'raised') + '</span></li>';
        }).join('') + '</ul></div>';
    // This runs on every state message: only rewrite and place the box when what it says changed
    let changed = html !== alertHtml;
    if (changed) {
      alertHtml = html;
      alertEl.innerHTML = html;
    }
    if (changed || (alertEl.hidden && !alertOffPage)) {
      alertEl.hidden = false;
      alertOffPage = false;
      placeAirAlert();
    }
  }
  // Beside the menu's air rings; on a phone (no rings in the menu) in the air button's panel, under its rings
  function placeAirAlert() {
    if (!alertEl || alertEl.hidden) return;
    let rail = document.querySelector('.rail .air-gauges');
    if (rail && rail.offsetParent) {
      if (!alertPage()) { alertEl.hidden = true; alertOffPage = true; return; }   // on a computer: the dashboard and Surfacing only
      if (alertEl.parentNode !== document.body) document.body.appendChild(alertEl);
      alertEl.classList.remove('inline');
      let r = rail.getBoundingClientRect();
      alertEl.style.left = Math.round(r.right + 8) + 'px';
      alertEl.style.top = Math.round(Math.max(8, Math.min(r.top, innerHeight - alertEl.offsetHeight - 8))) + 'px';
    } else if (airPanel) {
      if (airPanel.lastElementChild !== alertEl) airPanel.appendChild(alertEl);   // last: after the rings
      alertEl.classList.add('inline');
      alertEl.style.left = alertEl.style.top = '';
    }
  }
  addEventListener('resize', function () { alertOffPage = false; placeAirAlert(); });

  // ---- The air button in the top bar, on a phone (the menu there is a bottom bar, without the air rings).
  // Its colour is the worst reading's (as the dot next to Air); the alert's frame around it while the air
  // alert is on (above). A tap opens a panel under the top bar: status, temperature and humidity, the rings, the alert.
  let airBtn = null, airPanel = null;
  function airButton(air) {
    let bar = document.querySelector('.topbar');
    if (!bar) return;
    if (!airBtn) {
      airBtn = document.createElement('button');
      airBtn.type = 'button';
      airBtn.className = 'air-btn';
      airBtn.setAttribute('aria-expanded', 'false');
      airBtn.innerHTML = shopIcon('air');   // the air filter's icon
      bar.insertBefore(airBtn, bar.querySelector('.viewers') || bar.querySelector('.status'));
      airPanel = document.createElement('div');
      airPanel.className = 'air-panel';
      airPanel.hidden = true;
      airPanel.setAttribute('role', 'dialog');
      airPanel.setAttribute('aria-label', 'Air quality');
      airPanel.innerHTML = '<div class="sys-head"><h2>Air quality <small class="air-age"></small></h2><span class="sys-up air-panel-clim"></span>'
        + '<span class="sys-power air-panel-status"></span></div><div class="air-gauges inline"></div>';
      document.body.appendChild(airPanel);
      airBtn.addEventListener('click', function () { openAirPanel(airPanel.hidden); });
      document.addEventListener('click', function (e) {   // a tap elsewhere closes it
        if (!airPanel.hidden && !airPanel.contains(e.target) && !airBtn.contains(e.target)) openAirPanel(false);
      });
      document.addEventListener('keydown', function (e) { if (e.key === 'Escape') openAirPanel(false); });
    }
    setHidden(airBtn, !air);
    if (!air) { openAirPanel(false); return; }
    setAttr(airBtn, 'data-level', air.status.level);
    let upd = airUpdated(air);
    let airTitle = 'Air quality: ' + air.status.text;
    if (airBtn.title !== airTitle) airBtn.title = airTitle;
    setAttr(airBtn, 'aria-label', airTitle + (upd ? ', ' + upd : ''));
    // How old the readings are, next to the title; a tap shows the summary popup, with the time itself
    let age = airPanel.querySelector('.air-age');
    setText(age, air.at == null ? '' : airAgo(air));
    airSummaryOn(age, air);
    if (gaugePop && !gaugePop.box.hidden && gaugePop.el === age) showGaugePop(age);
    let st = airPanel.querySelector('.air-panel-status');
    setAttr(st, 'data-level', air.status.level);
    setText(st, air.status.text);   // in full: it wraps (a title never shows on a phone)
    setHtml(airPanel.querySelector('.air-panel-clim'), climateHtml(air, ' · '));
  }
  function openAirPanel(open) {
    if (!airPanel) return;
    airPanel.hidden = !open;
    airBtn.setAttribute('aria-expanded', String(!!open));
    if (open) {
      airPanel.style.top = Math.round(document.querySelector('.topbar').getBoundingClientRect().bottom + 8) + 'px';
      placeAirAlert();
    }
  }

  // ---- Shop devices (Home Assistant; chosen in Settings > Home Assistant > Shop devices), switched from the
  // top bar on every page. On a computer: a chip per device after the machine's name, lit while it is on; a
  // click switches it. Those that don't fit fold into a "+N" chip that opens the list. On a phone: a plug
  // button next to the air button, opening the list under the top bar. A fan with presets in Home Assistant
  // (an air purifier's Auto, Sleep...) has them as buttons under it in the list, and on a computer a second
  // half to its chip, showing the preset, that opens the list under it. shop = state.shop as the server sends
  // it, {devices: [{entity, name, icon, state, pct, presets, preset}], error}, or null when none are set up
  // (nav.js passes it on). The server only switches the devices in that list (ShopDevices in observatory/shop.py).
  let SHOP_ICONS = {
    plug: {
      label: 'Plug',
      svg: '<path d="M9 3v5M15 3v5"/><path d="M6 8h12v3a6 6 0 0 1-12 0z"/><path d="M12 17v4"/>',
    },
    fan: { label: 'Fan', svg: '<g class="shop-spin"><circle cx="12" cy="12" r="1.5"/>'
      + [0, 120, 240].map((a) => '<path transform="rotate(' + a + ' 12 12)" '
        + 'd="M12 10.2C8.6 8.6 8 3.2 12.5 2.6c4.2-.5 4.6 5-.5 7.6"/>').join('')
      + '</g>' },
    light: {
      label: 'Light',
      svg: '<path d="M9 18h6M10 21h4"/>'
        + '<path d="M12 3a6 6 0 0 0-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0 0 12 3z"/>',
    },
    air: { label: 'Air filter', svg: '<path d="M3 8h11a3 3 0 1 0-3-3"/><path d="M3 12h15a3 3 0 1 1-3 3"/><path d="M3 16h7"/>' },
    vacuum: {
      label: 'Dust extraction',
      svg: '<rect x="3" y="11" width="10" height="8" rx="3"/><path d="M5 11V9h6v2"/>'
        + '<path d="M8 9V6a2 2 0 0 1 2-2h7a3 3 0 0 1 3 3v14"/><path d="M17 21h5"/><path d="M5 21h.01M11 21h.01"/>',
    },
  };
  function shopIcon(key) { return '<svg viewBox="0 0 24 24" aria-hidden="true">' + (SHOP_ICONS[key] || SHOP_ICONS.plug).svg + '</svg>'; }
  window.SHOP_ICONS = SHOP_ICONS;   // for Settings (shop.js)
  window.shopIcon = shopIcon;
  let SHOP_PENDING_FOR = 8000;   // after a switch, wait this long for Home Assistant to show the new state
  let shopBar = null, shopMore = null, shopBtn = null, shopPanel = null, shopToast = null;
  let shopLast = null, shopShape = '', shopToastTimer = 0, shopFrom = null;
  let shopSig = '';              // the whole input of the last redraw: nothing is redrawn while it is the same
  let shopFitSig = '', shopFitAt = 0;   // what the top bar's text said when the chips were last fitted, and when
  let shopPending = {};          // entity -> {on, until}: switched here, the new state not seen yet
  let shopPresetPending = {};    // entity -> {preset, until}: a preset chosen here, not seen yet
  let CARET = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 10l5 5 5-5"/></svg>';

  function shopStateText(d, p, pp) {
    if (pp) return 'Setting ' + pp.preset + '…';
    if (p) return p.on ? 'Turning on…' : 'Turning off…';
    if (d.state === 'on') return 'On' + (d.preset ? ' · ' + d.preset : '') + (d.pct != null ? ' · ' + d.pct + ' %' : '')
      + (d.off_at ? ' · off at ' + new Date(d.off_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '');
    if (d.state === 'off') return 'Off';
    if (d.state == null) return '…';
    if (d.state === 'missing') return 'Not found in Home Assistant';
    return d.state.charAt(0).toUpperCase() + d.state.slice(1);
  }
  function shopBuild(bar) {
    if (shopBar) return;
    shopBar = document.createElement('div');
    shopBar.className = 'shop-bar';
    shopBar.setAttribute('role', 'group');
    shopBar.setAttribute('aria-label', 'Shop devices');
    bar.insertBefore(shopBar, bar.querySelector('.topbar-gap') || bar.querySelector('.viewers') || bar.querySelector('.status'));
    shopBtn = document.createElement('button');
    shopBtn.type = 'button';
    shopBtn.className = 'shop-btn';
    shopBtn.setAttribute('aria-expanded', 'false');
    shopBtn.innerHTML = shopIcon('plug');
    bar.insertBefore(shopBtn, bar.querySelector('.air-btn') || bar.querySelector('.viewers') || bar.querySelector('.status'));
    shopPanel = document.createElement('div');
    shopPanel.className = 'shop-panel';
    shopPanel.hidden = true;
    shopPanel.setAttribute('role', 'dialog');
    shopPanel.setAttribute('aria-label', 'Shop devices');
    shopPanel.innerHTML = '<div class="sys-head"><h2>Shop devices</h2></div><div class="shop-devs"></div><p class="shop-msg" aria-live="polite"></p>';
    document.body.appendChild(shopPanel);
    shopBtn.addEventListener('click', function () { openShopPanel(shopPanel.hidden, shopBtn); });
    shopBar.addEventListener('click', function (e) {
      let chip = e.target.closest('.shop-chip');
      if (!chip) return;
      if (chip.hasAttribute('aria-haspopup')) {   // "+N", or a fan's preset half: the list, under it
        openShopPanel(shopPanel.hidden || shopFrom !== chip, chip);
        return;
      }
      shopSwitch(chip.getAttribute('data-entity'), chip.getAttribute('aria-pressed') !== 'true', chip);
    });
    shopPanel.addEventListener('change', function (e) {
      let row = e.target.closest('.shop-dev');
      if (row) shopSwitch(row.getAttribute('data-entity'), e.target.checked, row);
    });
    shopPanel.addEventListener('click', function (e) {
      let b = e.target.closest('.shop-preset');
      if (b && !b.disabled && b.getAttribute('aria-pressed') !== 'true') {
        shopPreset(b.parentNode.getAttribute('data-entity'), b.getAttribute('data-preset'), b);
      }
    });
    document.addEventListener('click', function (e) {   // a click elsewhere closes the list
      if (!shopPanel.hidden && !shopPanel.contains(e.target) && !shopBtn.contains(e.target)
          && !e.target.closest('.shop-bar [aria-haspopup]')) openShopPanel(false);
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') openShopPanel(false); });
    addEventListener('resize', function () { shopFit(); openShopPanel(false); });
  }
  function openShopPanel(open, from) {
    if (!shopPanel) return;
    shopPanel.hidden = !open;
    shopFrom = open ? from : null;
    shopBtn.setAttribute('aria-expanded', String(!!open && from === shopBtn));
    let openers = shopBar.querySelectorAll('[aria-haspopup]');
    for (let i = 0; i < openers.length; i++) openers[i].setAttribute('aria-expanded', String(!!open && from === openers[i]));
    if (!open) return;
    if (shopToast) shopToast.hidden = true;   // the list says it from now on
    let top = document.querySelector('.topbar').getBoundingClientRect().bottom + 8;
    // On a computer, under the "+N" chip or the preset half; on a phone (style.css), across the screen like the air panel
    if (from && shopBar.contains(from)) {
      window.placePop(shopPanel, from, { align: 'start', top: top });
    } else {
      shopPanel.style.top = Math.round(top) + 'px';
      shopPanel.style.left = '';
    }
    // Opened from a fan's preset half: its presets, ready for the keyboard
    let ent = from && from.getAttribute('data-preset-for');
    let cur = ent && shopPanel.querySelector('.shop-presets[data-entity="' + ent + '"] .shop-preset[aria-pressed="true"]');
    if (cur && !cur.disabled) cur.focus();
  }
  /** Fold the chips that don't fit into the "+N" chip (on a computer; on a phone the bar isn't shown). */
  function shopFit() {
    if (!shopBar || shopBar.hidden || !shopBar.offsetParent) return;
    let chips = Array.prototype.filter.call(shopBar.children, function (el) { return el !== shopMore; });   // a chip, or a fan's two halves
    for (let i = 0; i < chips.length; i++) chips[i].hidden = false;
    shopMore.hidden = true;
    let n = chips.length;
    while (n > 0 && shopBar.scrollWidth > shopBar.clientWidth + 1) {
      chips[--n].hidden = true;
      shopMore.hidden = false;
      shopMore.textContent = '+' + (chips.length - n);
      shopMore.title = 'More shop devices';
    }
  }
  /** shopFit() on every state message would un-hide the chips and measure them each time: only when the top bar's text
   *  (names, status, viewers, the "+N") is not what it was, and now and then for what the text doesn't tell (fonts). */
  function shopFitIfNeeded(bar) {
    let sig = bar.textContent, now = Date.now();
    if (sig === shopFitSig && now - shopFitAt < 2000) return;
    shopFit();
    shopFitSig = bar.textContent;
    shopFitAt = now;
  }
  function shopSay(text, near) {
    let msg = shopPanel.querySelector('.shop-msg');
    if (!shopPanel.hidden) { msg.textContent = text; return; }
    // Not in the open list: a note under the chip or the button for a few seconds
    if (!shopToast) {
      shopToast = document.createElement('div');
      shopToast.className = 'help-pop shop-toast';
      shopToast.setAttribute('role', 'alert');
      document.body.appendChild(shopToast);
    }
    shopToast.textContent = text;
    shopToast.hidden = false;
    let r = (near && near.offsetParent ? near : shopBtn).getBoundingClientRect();
    window.placePop(shopToast, r, { align: 'start', top: r.bottom + 8 });
    clearTimeout(shopToastTimer);
    shopToastTimer = setTimeout(function () { shopToast.hidden = true; }, 6000);
  }
  function shopDevice(entity) {
    return shopLast ? shopLast.devices.find(function (x) { return x.entity === entity; }) : undefined;
  }
  /** POST to /api/shop/<path>; on a failure (also no answer within 8 s) fail(why), else clear the message. */
  function shopPost(path, body, fail) {
    let ctl = new AbortController(), t = setTimeout(function () { ctl.abort(); }, 8000);
    fetch('/api/shop/' + path, {
      method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify(body), signal: ctl.signal,
    }).then(function (r) {
      return r.json().catch(function () { return { ok: false, message: 'HTTP ' + r.status }; });
    }).then(function (res) {
      clearTimeout(t);
      if (!res.ok) fail(res.message || 'failed');
      else shopPanel.querySelector('.shop-msg').textContent = '';
    }, function () { clearTimeout(t); fail('the Raspberry Pi is not reachable'); });
  }
  function shopFail(t, el) {
    shopSay(t.charAt(0).toUpperCase() + t.slice(1) + (/[.!?]$/.test(t) ? '' : '.'), el);
  }
  function shopSwitch(entity, on, el) {
    shopPending[entity] = { on: on, until: Date.now() + SHOP_PENDING_FOR };
    if (shopLast) window.shopDevices(shopLast);
    let d = shopDevice(entity);
    shopPost('switch', { entity: entity, on: on }, function (why) {
      delete shopPending[entity];
      if (shopLast) window.shopDevices(shopLast);
      shopFail('Could not switch ' + (d ? d.name : entity) + ': ' + why, el);
    });
  }
  /** Set a fan's preset; an off fan is turned on with it (the server does both in one call). */
  function shopPreset(entity, preset, el) {
    let d = shopDevice(entity);
    shopPresetPending[entity] = { preset: preset, until: Date.now() + SHOP_PENDING_FOR };
    if (d && d.state === 'off') shopPending[entity] = { on: true, until: Date.now() + SHOP_PENDING_FOR };
    if (shopLast) window.shopDevices(shopLast);
    shopPost('preset', { entity: entity, preset: preset }, function (why) {
      delete shopPresetPending[entity];
      delete shopPending[entity];
      if (shopLast) window.shopDevices(shopLast);
      shopFail('Could not set ' + (d ? d.name : entity) + ' to ' + preset + ': ' + why, el);
    });
  }
  window.shopDevices = function (shop) {
    let bar = document.querySelector('.topbar');
    if (!bar || !document.getElementById('pagenav')) return;
    shopBuild(bar);
    shopLast = shop;
    let none = !shop || !shop.devices.length;
    setHidden(shopBar, none);
    setHidden(shopBtn, none);
    if (none) { openShopPanel(false); return; }
    // A Home Assistant icon ("mdi:saw-blade") comes with its path (checked by the server: path characters
    // only); drawn filled, the inline style beating the generic svg rules (fill: none)
    shop.devices.forEach(function (d) {
      if (d.path) SHOP_ICONS[d.icon] = { label: d.icon, svg: '<path style="fill:currentColor;stroke:none" d="' + d.path + '"/>' };
    });
    let now = Date.now();
    for (let eid in shopPending) {
      let p0 = shopPending[eid], d0 = shop.devices.find(function (x) { return x.entity === eid; });
      if (!d0 || now > p0.until || d0.state === (p0.on ? 'on' : 'off')) delete shopPending[eid];
    }
    for (let pid in shopPresetPending) {
      let q0 = shopPresetPending[pid], e0 = shop.devices.find(function (x) { return x.entity === pid; });
      if (!e0 || now > q0.until || e0.preset === q0.preset) delete shopPresetPending[pid];
    }
    // The same as the last time (the messages come 5-10 times a second, this changes every few seconds): only the fit
    let sig = JSON.stringify([shop, shopPending, shopPresetPending]);
    if (sig === shopSig) { shopFitIfNeeded(bar); return; }
    shopSig = sig;
    let shape = JSON.stringify(shop.devices.map(function (d) { return [d.entity, d.name, d.icon, d.presets || []]; }));
    let list = shopPanel.querySelector('.shop-devs');
    if (shape !== shopShape) {
      shopShape = shape;
      shopFitAt = 0;   // the chips are new: fit them now
      let wasOpen = !shopPanel.hidden;
      shopBar.innerHTML = shop.devices.map(function (d) {
        let chip = '<button type="button" class="shop-chip" data-entity="' + esc(d.entity) + '">' + shopIcon(d.icon)
          + '<span>' + esc(d.name) + '</span></button>';
        if (!(d.presets || []).length) return chip;
        return '<span class="shop-group">' + chip + '<button type="button" class="shop-chip shop-preset-btn" data-preset-for="'
          + esc(d.entity) + '" aria-haspopup="dialog" aria-expanded="false"><span></span>' + CARET + '</button></span>';
      }).join('') + '<button type="button" class="shop-chip shop-more" aria-haspopup="dialog" hidden></button>';
      shopMore = shopBar.querySelector('.shop-more');
      if (wasOpen && shopFrom && !shopBar.contains(shopFrom) && shopFrom !== shopBtn) openShopPanel(false);   // its chip is gone
      list.innerHTML = shop.devices.map(function (d) {
        let presets = d.presets || [];
        return '<label class="shop-dev" data-entity="' + esc(d.entity) + '"><span class="shop-ic">' + shopIcon(d.icon) + '</span>'
          + '<span class="shop-txt"><b>' + esc(d.name) + '</b><small></small></span>'
          + '<input type="checkbox" role="switch" aria-label="' + esc(d.name) + '"></label>'
          + (presets.length ? '<div class="shop-presets" role="group" aria-label="' + esc(d.name) + ' preset" data-entity="' + esc(d.entity) + '">'
            + presets.map(function (m) {
              return '<button type="button" class="shop-preset" data-preset="' + esc(m) + '">' + esc(m) + '</button>';
            }).join('') + '</div>' : '');
      }).join('');
    }
    let anyOn = false;
    for (let i = 0; i < shop.devices.length; i++) {
      let d = shop.devices[i], p = shopPending[d.entity], pp = shopPresetPending[d.entity];
      let usable = !shop.error && (d.state === 'on' || d.state === 'off');
      let on = p ? p.on : d.state === 'on';
      let state = p ? 'pending' : usable ? d.state : 'bad';
      let text = shop.error ? 'Home Assistant not reachable' : shopStateText(d, p, pp);
      anyOn = anyOn || d.state === 'on';
      let chip = shopBar.querySelector('.shop-chip[data-entity="' + d.entity + '"]');
      chip.setAttribute('data-state', state);
      chip.setAttribute('aria-pressed', String(on));
      chip.disabled = !usable || !!p;
      chip.title = d.name + ': ' + text
        + (usable && !p ? (on ? ' – click to turn it off' : ' – click to turn it on') : '');
      let row = list.querySelector('.shop-dev[data-entity="' + d.entity + '"]');
      row.setAttribute('data-state', state);
      let input = row.querySelector('input');
      input.checked = on;
      input.disabled = !usable || !!p;
      row.querySelector('small').textContent = text;
      row.title = d.entity;
      let group = list.querySelector('.shop-presets[data-entity="' + d.entity + '"]');
      if (group) {
        let preset = pp ? pp.preset : d.preset, pbs = group.querySelectorAll('.shop-preset');
        for (let j = 0; j < pbs.length; j++) {
          let mine = pbs[j].getAttribute('data-preset') === preset;
          pbs[j].setAttribute('aria-pressed', String(mine));
          pbs[j].setAttribute('data-state', mine ? (pp ? 'pending' : on ? 'on' : 'off') : '');
          pbs[j].disabled = !usable || !!p || !!pp;
          const pname = pbs[j].getAttribute('data-preset');
          pbs[j].title = mine ? (pp ? 'Setting it…' : 'The preset' + (on ? '' : ' (when on)'))
            : on ? 'Switch to ' + pname : 'Turn on in ' + pname;
        }
        let half = shopBar.querySelector('.shop-preset-btn[data-preset-for="' + d.entity + '"]');
        half.querySelector('span').textContent = preset || 'Preset';
        half.setAttribute('data-state', state);
        half.disabled = !usable;
        half.title = d.name + ' preset' + (preset ? ': ' + preset : '') + (usable ? ' – click to choose' : '');
      }
    }
    shopBtn.classList.toggle('on', anyOn);
    shopBtn.title = 'Shop devices' + (anyOn ? ' (some on)' : '');
    shopBtn.setAttribute('aria-label', shopBtn.title);
    // Home Assistant not reachable: why, in the list (until it is back)
    let msg = shopPanel.querySelector('.shop-msg');
    if (shop.error) msg.textContent = shop.error.charAt(0).toUpperCase() + shop.error.slice(1) + '.';
    else if (msg.getAttribute('data-ha')) msg.textContent = '';
    msg.setAttribute('data-ha', shop.error ? '1' : '');
    shopFitIfNeeded(bar);
  };

  // ---- What an air-quality value means, in a popup on the ring (hover, focus, or a tap on a phone).
  // VOC and NOx are Sensirion indexes: they compare the air with the room's own recent past (VOC 100 =
  // the average of the last 24 h, NOx 1 = clean air), so they show events, not health limits; the band
  // edges are a rule of thumb (the same as the rings' amber and red). Dust is measured (µg/m³), so it
  // has health guidelines: WHO 2021, which are 24-hour and yearly averages, not limits for one reading.
  let LEARN = 'A rule of thumb, not a health limit. Learns the room in about a day after a first start.';
  let AIR_INFO = {
    voc: {
      name: 'VOC index', unit: '',
      text: 'Compared with this room\'s last 24 hours (= 100). Rises with finishes, glue, paint, solvents or cooking.',
      bands: [[1, 'Normal or better than usual'], [101, 'Slightly raised'], [150, 'Clearly raised: ventilate'],
              [250, 'High'], [400, 'Very high: ventilate now and find the source']],
      warn: 2, err: 3,
      foot: LEARN, source: 'Sensirion VOC index',
    },
    nox: {
      name: 'NOx index', unit: '',
      text: '1 is clean air. Rises with a gas stove, a fire or candle, or traffic fumes.',
      bands: [[1, 'Normal'], [20, 'Noticeable: ventilate'], [150, 'High'], [300, 'Very high']],
      warn: 1, err: 2,
      foot: LEARN, source: 'Sensirion NOx index',
    },
    pm25: {
      name: 'PM2.5', unit: 'µg/m³',
      text: 'Fine dust from sanding and cutting; it goes deep into the lungs.',
      // From the WHO 2021 guidelines (5 a year, 15 a day) and the ring's red (50): measured values, with decimals
      bands: [[0, 'Clean: below the WHO yearly guideline'], [5, 'Fine: below the WHO 24-hour guideline'],
              [15, 'Raised: run the dust extraction, ventilate'], [50, 'High: dust extraction and a mask']],
      warn: 2, err: 3, measured: true, who: [15, 5],
    },
    pm10: {
      name: 'PM10', unit: 'µg/m³',
      text: 'Coarser dust from sawing and routing (PM2.5 included).',
      bands: [[0, 'Clean: below the WHO yearly guideline'], [15, 'Fine: below the WHO 24-hour guideline'],
              [45, 'Raised: run the dust extraction, ventilate'], [100, 'High: dust extraction and a mask']],
      warn: 2, err: 3, measured: true, who: [45, 15],
    },
    // No WHO guideline of their own: no table, and no colour on the ring (PM2.5 and PM10 include them)
    pm1: {
      name: 'PM1', unit: 'µg/m³',
      text: 'The finest dust, up to 1 µm: smoke and the finest sanding dust. It reaches deepest into the lungs.',
      foot: 'No WHO guideline of its own: it is part of PM2.5, whose ring turns amber and red.',
    },
    pm4: {
      name: 'PM4', unit: 'µg/m³',
      text: 'Dust up to 4 µm, between PM2.5 and PM10 (PM2.5 included).',
      foot: 'No WHO guideline of its own: it is part of PM10, whose ring turns amber and red.',
    },
  };

  let gaugePop = null;   // {el: the ring (or "Air", "Pi"...), box: the popup}
  // bands: [first value, meaning]. The indexes (VOC, NOx) are whole numbers up to 500, shown as 1–100, 101–149...;
  // dust is measured with decimals, shown as 0–5, 5–15... (a value on the edge is in the higher range, as for the rings)
  // warn and err (in AIR_INFO) name the bands that start at the ring's amber and red edge: those two starts come
  // from the server (air.limits, as g.warnAt and g.errAt), the rest are written here.
  function bandStarts(info, g) {
    return info.bands.map(function (b, i) {
      return i === info.warn && g.warnAt != null ? g.warnAt : i === info.err && g.errAt != null ? g.errAt : b[0];
    });
  }
  function bandOf(info, starts, v) {
    let i = starts.length - 1;
    while (i > 0 && (info.measured ? v : Math.round(v)) < starts[i]) i--;
    return i;
  }
  function gaugePopHtml(g) {
    let info = AIR_INFO[g.key], v = g.v, starts = info.bands && bandStarts(info, g);
    let num = function (x) { return x == null ? '–' : x < 10 && info.unit ? x.toFixed(1) : String(Math.round(x)); };
    let level = function (from) { return g.errAt != null && from >= g.errAt ? 'err' : g.warnAt != null && from >= g.warnAt ? 'warn' : ''; };
    let h = '<b class="gp-head">' + esc(info.name) + ' <span>' + (v == null ? 'no value' : esc(num(v)) + (info.unit ? ' ' + info.unit : ''))
      + '</span></b>';
    // The table first, under the title: where the value is, at a glance; the explanation after it
    if (info.bands) {
      let on = v == null ? -1 : bandOf(info, starts, v);
      h += '<table class="gp-bands">';
      for (let i = 0; i < info.bands.length; i++) {
        let from = starts[i], next = i + 1 < starts.length ? starts[i + 1] : null;
        let range = info.measured ? from + (next == null ? '+' : '–' + next) : from + '–' + (next == null ? 500 : next - 1);
        h += '<tr class="' + (i === on ? 'on ' : '') + level(from) + '"><td>' + range + '</td><td>' + esc(info.bands[i][1]) + '</td></tr>';
      }
      h += '</table>';
    }
    h += '<p>' + esc(info.text) + '</p>';
    // One footnote: the caveat, and the source last
    let foot = info.who ? 'Short peaks while sanding are normal: the guidelines are averages.'
      + ' Source: WHO 2021 guidelines, ' + info.who[0] + ' ' + info.unit + ' over 24 h, ' + info.who[1] + ' over a year.'
      : info.foot + (info.source ? ' Source: ' + info.source + '.' : '');
    h += '<p class="gp-foot">' + esc(foot) + '</p>';
    return h;
  }
  // The summary, on "Air", the temperature and humidity, and (phone) the age next to the panel's title:
  // the status with its dot (as on "Air"), when the sensor last reported, the temperature and humidity
  function airSummaryHtml(air) {
    let rows = [];
    if (air.at != null) rows.push(['Last update', airClock(air) + ' · ' + airAgo(air)]);
    if (air.temp) rows.push(['Temperature', air.temp + 'C']);
    if (air.hum) rows.push(['Humidity', air.hum]);
    return '<b class="gp-head">Air quality</b>'
      + '<span class="gp-status" data-level="' + esc(air.status.level) + '"><i></i>' + esc(air.status.text) + '</span>'
      + (rows.length ? '<table class="gp-facts">' + rows.map(function (r) {
        return '<tr><td>' + esc(r[0]) + '</td><td>' + esc(r[1]) + '</td></tr>';
      }).join('') + '</table>' : '');
  }
  // ---- The Raspberry Pi's summary, in the same popup, on the power sign (a power problem); the rings
  // themselves have none. Their names in it:
  let PI_INFO = { cpu: { name: 'CPU' }, mem: { name: 'Memory' }, temp: { name: 'Temperature' }, disk: { name: 'Disk' } };
  // What a power problem means (vcgencmd get_throttled), by the server's stable power code
  // (pi.py power_status); the display text is the fallback key for an older server
  let PI_POWER = {
    undervolt: 'The power supply gives too little right now: use a good 5 V supply and a short, thick cable.',
    throttled: 'The Pi runs slower to protect itself (power or heat).',
    temp_limit: 'The Pi is at its temperature limit and slows down: check its cooling.',
    undervolt_boot: 'The power dipped at some point since the Pi started: check the supply and its cable.',
    throttled_boot: 'The Pi ran slower at some point since it started (power or heat).',
  };
  let PI_POWER_BY_TEXT = { 'Under-voltage!': 'undervolt', 'Throttled': 'throttled', 'Temperature limit': 'temp_limit',
    'Under-voltage since boot': 'undervolt_boot', 'Throttled since boot': 'throttled_boot' };
  function piSummaryHtml(pi) {
    let rows = [];
    if (pi.up) rows.push(['Running for', pi.up.replace(/^Up /, '')]);
    pi.gauges.forEach(function (g) {
      if (!PI_INFO[g.key]) return;
      let v = g.value + ' ' + (g.unit === '°' ? '°C' : g.unit);
      rows.push([PI_INFO[g.key].name, /GB/.test(g.detail || '') ? v + ' · ' + g.detail.replace(/^\S+ /, '') : v]);
    });
    let h = '<b class="gp-head">Raspberry Pi</b>';
    if (pi.power) h += '<span class="gp-status" data-level="' + esc(pi.power.level) + '"><i></i>' + esc(pi.power.text) + '</span>';
    if (rows.length) {
      h += '<table class="gp-facts">' + rows.map(function (r) { return '<tr><td>' + esc(r[0]) + '</td><td>' + esc(r[1]) + '</td></tr>'; }).join('') + '</table>';
    }
    let why = pi.power && PI_POWER[pi.power.code || PI_POWER_BY_TEXT[pi.power.text]];
    if (why) h += '<p>' + esc(why) + '</p>';
    if (pi.throttled != null) h += '<p class="gp-foot">vcgencmd get_throttled = 0x' + pi.throttled.toString(16) + '</p>';
    return h;
  }
  function popHtml(el) {
    return el.airGauge ? gaugePopHtml(el.airGauge)
      : el.airSummary ? airSummaryHtml(el.airSummary) : el.piSummary ? piSummaryHtml(el.piSummary) : '';
  }
  function showGaugePop(el) {
    if (!hasPop(el)) return;
    if (!gaugePop) {
      let box = document.createElement('div');
      box.className = 'help-pop gauge-pop';
      box.setAttribute('role', 'tooltip');
      document.body.appendChild(box);
      gaugePop = { el: el, box: box };
    }
    gaugePop.el = el;
    let pop = gaugePop.box;
    pop.innerHTML = popHtml(el);
    pop.hidden = false;
    // Beside the ring (the menu), or below it when there's no room (the phone's Air card)
    window.placePop(pop, el, { side: 'right', gap: 10 });
  }
  function hideGaugePop() { if (gaugePop) gaugePop.box.hidden = true; }
  let airRing = function (t) {
    return t && t.closest ? t.closest('.air-gauges .gauge, .air-gauges .air-cap, .air-age, '
      + '.pi-gauges .pi-power, #sysPower') : null;
  };
  function hasPop(el) { return !!el && !!(el.airGauge || el.airSummary || el.piSummary); }
  document.addEventListener('mouseover', function (e) { let el = airRing(e.target); if (hasPop(el)) showGaugePop(el); });
  document.addEventListener('mouseout', function (e) { if (airRing(e.target) && !airRing(e.relatedTarget)) hideGaugePop(); });
  document.addEventListener('focusin', function (e) { let el = airRing(e.target); if (el) showGaugePop(el); else hideGaugePop(); });
  document.addEventListener('click', function (e) {   // a tap on a phone: show it; elsewhere: hide it
    let el = airRing(e.target);
    if (hasPop(el)) showGaugePop(el); else hideGaugePop();
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') hideGaugePop(); });
  // Only the scrolling of the page or of what holds the ring: the G-code list following a job and the
  // consoles scroll all the time, elsewhere on the page (tooltip.js does the same)
  addEventListener('scroll', function (e) {
    if (gaugePop && (e.target === document || (e.target.contains && e.target.contains(gaugePop.el)))) hideGaugePop();
  }, true);
  addEventListener('resize', hideGaugePop);

  // The temperature and humidity, each after its icon (a thermometer, a drop), joined by `sep`
  // (a line break in the narrow menu).
  let CLIMATE_ICON = {
    temp: '<path d="M14 14.76V3.5a2.5 2.5 0 0 0-5 0v11.26a4.5 4.5 0 1 0 5 0z"/>',
    hum: '<path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/>',
  };
  function climateHtml(air, sep) {
    return ['temp', 'hum'].filter(function (k) { return air[k]; }).map(function (k) {
      return '<span class="clim"><svg viewBox="0 0 24 24" aria-hidden="true">' + CLIMATE_ICON[k] + '</svg>' + esc(air[k]) + '</span>';
    }).join(esc(sep));
  }
  window.climateHtml = climateHtml;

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

  // ---- Viewers: left of the status, how many browsers have the app open (observatory/viewers.py); hovering
  // lists them. The pages' HTML only has the status: the button is added here, before the page shows.
  let PEOPLE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/>'
    + '<path d="M15.5 4.7a3.5 3.5 0 0 1 0 6.6M18 14.2a6.5 6.5 0 0 1 3.5 5.8"/></svg>';
  let VIEW_PAGES = { camera: 'Camera' };   // the page names (the menu's, PAGES above) and the camera page, which has no menu
  PAGES.forEach(function (p) { VIEW_PAGES[p[0]] = p[2].replace('&amp;', '&'); });
  let viewBtn = null, viewPanel = null, viewLast = null;
  let statusEl = document.getElementById('status');
  if (statusEl && statusEl.parentNode.classList.contains('topbar')) {
    viewBtn = document.createElement('button');
    viewBtn.type = 'button';
    viewBtn.className = 'viewers';
    viewBtn.hidden = true;
    viewBtn.setAttribute('aria-expanded', 'false');
    viewBtn.innerHTML = PEOPLE_ICON + '<span></span>';
    statusEl.parentNode.insertBefore(viewBtn, statusEl);
    viewPanel = document.createElement('div');
    viewPanel.className = 'shop-panel viewers-panel';
    viewPanel.hidden = true;
    viewPanel.setAttribute('role', 'dialog');
    viewPanel.setAttribute('aria-label', 'Viewers');
    viewPanel.innerHTML = '<div class="sys-head"><h2>Viewers</h2></div><div class="viewer-list"></div>';
    document.body.appendChild(viewPanel);
    // Shown while the pointer is over the button or the list; a short delay to cross the gap between them.
    let viewHide = null;
    function viewEnter() { clearTimeout(viewHide); if (viewPanel.hidden) openViewers(true); }
    function viewLeave() { clearTimeout(viewHide); viewHide = setTimeout(function () { openViewers(false); }, 200); }
    viewBtn.addEventListener('mouseenter', viewEnter);
    viewBtn.addEventListener('mouseleave', viewLeave);
    viewPanel.addEventListener('mouseenter', viewEnter);
    viewPanel.addEventListener('mouseleave', viewLeave);
    // Keyboard and touch: the button opens it on focus or click, and Escape or leaving it closes it
    viewBtn.addEventListener('focus', viewEnter);
    viewBtn.addEventListener('click', viewEnter);
    viewBtn.addEventListener('blur', viewLeave);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !viewPanel.hidden) openViewers(false); });
  }
  function ago(sec) {
    sec = Math.max(0, sec);
    return sec < 60 ? 'just now' : sec < 3600 ? Math.round(sec / 60) + ' min' : sec < 86400
      ? Math.floor(sec / 3600) + ' h ' + Math.round(sec % 3600 / 60) + ' min' : Math.floor(sec / 86400) + ' d';
  }
  /** The viewers as rows: the browser, then the page, the address and for how long. Also used by the System page. */
  window.viewerRows = function (v) {
    let me = window.myViewerId ? window.myViewerId() : null;   // this browser's id, kept by nav.js
    return v.list.map(function (x) {
      return '<div class="viewer-row' + (x.id === me ? ' me' : '') + '"><b>' + esc(x.agent || 'Unknown browser') + '</b>'
        + '<small>' + esc([VIEW_PAGES[x.page] || '', x.ip, ago(v.now - x.since)].filter(Boolean).join(' · ')) + '</small></div>';
    }).join('') || '<p class="viewer-none">Nobody</p>';
  };
  function openViewers(open) {
    viewPanel.hidden = !open;
    viewBtn.setAttribute('aria-expanded', String(!!open));
    if (!open) return;
    viewPanel.querySelector('.viewer-list').innerHTML = window.viewerRows(viewLast);
    let top = document.querySelector('.topbar').getBoundingClientRect().bottom + 8;
    if (innerWidth <= 700) {   // on a phone: across the screen (style.css)
      viewPanel.style.top = Math.round(top) + 'px';
      viewPanel.style.left = '';
    } else {
      window.placePop(viewPanel, viewBtn, { align: 'end', top: top });
    }
  }
  /** v = {list: state.viewers, now: state.server_time}, from nav.js. */
  window.showViewers = function (v) {
    if (!viewBtn || !v || !v.list) return;
    viewLast = v;
    let n = v.list.length;
    setHidden(viewBtn, false);
    setText(viewBtn.querySelector('span'), String(n));
    setAttr(viewBtn, 'aria-label', n + (n === 1 ? ' browser has' : ' browsers have') + ' the app open');
    if (!viewPanel.hidden) viewPanel.querySelector('.viewer-list').innerHTML = window.viewerRows(v);
  };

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
  if (c.pi) window.piGauges(c.pi);
  if (c.air) window.airGauges(c.air);
  if (c.shop) window.shopDevices(c.shop);
  if (c.viewers) window.showViewers(c.viewers);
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
