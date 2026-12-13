// The Raspberry Pi's health rings and the air quality in the menu (and, on a phone, the air button and its panel
// in the top bar), the air alert, and the popups that explain a ring (what is said in them: gauge-info.js).
// nav.js hands in the state: piGauges(pi) and airGauges(air).
import { esc, setAttr, setText, setHtml, setHidden } from './util.js';
import { shopIcon } from './shop.js';
import { AIR_INFO, airAgo, airUpdated, gaugePopHtml, airSummaryHtml, piSummaryHtml, climateHtml } from './gauge-info.js';

// Ring gauges for the Pi's health, in every .pi-gauges box (the menu; the dashboard's Pi card
// on a phone). pi = {gauges: [{key, label, value, unit, frac, level, tip}], power: {level, text}}
// as nav.js makes it, or null to hide them.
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
export function piGauges(pi) {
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
}
function piSummaryOn(el, pi) {
  if (el.tabIndex !== 0) el.tabIndex = 0;
  setAttr(el, 'aria-label', 'Raspberry Pi' + (pi.up ? ', ' + pi.up : '') + (pi.power ? ', ' + pi.power.text : ''));
  el.piSummary = pi;
}


// The air quality rings, in every .air-gauges box (the menu; on a phone, the panel of the air button in
// the top bar). air = {gauges: [...as above], status: {level, text}, climate: '21° 47 %', title, fresh,
// at: when the sensor last reported (ms, this device's clock)} as nav.js makes it, or null to hide them.
/** Make `el` open the air summary popup (status, last update, temperature, humidity) on hover, focus or a tap. */
function airSummaryOn(el, air) {
  if (el.tabIndex !== 0) el.tabIndex = 0;
  setAttr(el, 'aria-label', 'Air quality: ' + air.status.text + (air.at != null ? ', ' + airUpdated(air) : ''));
  el.airSummary = air;
}
export function airGauges(air) {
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
}

// ---- The air alert, while a value is raised (amber) or high (red), saying which: in a glowing orange frame
// while raised, in blinking hazard tape once one is high (style.css). On a computer: a small box next to the
// menu's air rings, on the dashboard and the Surfacing page only. On a phone: the same frame around the air
// button and the message in its panel, on every page
// (the button is on every page). It goes when the values are back in the green.
// While nothing is measured (air.down: the sensor offline, Home Assistant unreachable) the same box says so,
// in a steady red frame: the air isn't being watched, so no alert would come.
// On a computer the box can be folded to a small sign in the same frame (it covers what is behind it): a click
// on the sign opens it again. Folded stays folded from page to page (sessionStorage) for that kind of alert only:
// another kind (raised -> high, or the connection lost) opens it again, and so does the next alert after this one.
let ALERT_PAGES = { dashboard: true, surfacing: true };
let alertEl = null;
let alertHtml = '';        // what the box says now: a live region announces what is put into it, so it is only rewritten when this changes
let alertOffPage = false;  // hidden because this page is none of ALERT_PAGES (on a computer): nothing to place until the window is resized
let alertAir = null;       // the air last shown, to show it again when the box is folded or opened
const FOLD_KEY = 'obs.airAlertFolded';   // the kind of alert folded (alertKind), in sessionStorage
function foldedKind() {
  try { return sessionStorage.getItem(FOLD_KEY) || ''; } catch (e) { return ''; }
}
function setFolded(kind) {
  try { if (kind) sessionStorage.setItem(FOLD_KEY, kind); else sessionStorage.removeItem(FOLD_KEY); } catch (e) { /* no storage */ }
}
function alertKind(down, high) {
  return down ? 'down:' + down.head : high ? 'high' : 'raised';
}
// Beside the menu's rings (a computer), where the box can be folded; else in the phone's air panel
function railRings() {
  let rail = document.querySelector('.rail .air-gauges');
  return rail && rail.offsetParent ? rail : null;
}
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
  alertAir = air;
  if (!on) {
    if (alertEl) setHidden(alertEl, true);
    alertHtml = '';
    alertOffPage = false;
    if (air) setFolded('');   // over: the next alert is shown in full
    return;
  }
  if (!alertEl) {
    alertEl = document.createElement('div');
    alertEl.className = 'air-alert';
    alertEl.addEventListener('click', function (e) {
      let b = e.target.closest('[data-fold]');
      if (!b) return;
      setFolded(b.getAttribute('data-fold'));
      airAlert(alertAir);
      let again = alertEl.querySelector('[data-fold]');   // keep the keyboard where it was
      if (again) again.focus();
    });
  }
  let kind = alertKind(down, high);
  let folded = !!railRings() && foldedKind() === kind;
  alertEl.classList.toggle('folded', folded);
  alertEl.classList.toggle('high', high && !down);
  alertEl.classList.toggle('down', !!down);
  // Assertive for what is bad (a high value, nothing measured), polite for "raised"
  let role = high || down ? 'alert' : 'status';
  if (alertEl.getAttribute('role') !== role) alertEl.setAttribute('role', role);
  let head = down ? down.head : 'Air quality ' + (high ? 'high' : 'raised');
  let html = folded
    ? '<button type="button" class="air-alert-unfold" data-fold="" title="' + esc(head) + ': show" aria-label="'
      + esc(head) + ': show the air alert">⚠</button>'
    : (down
    ? '<div class="air-alert-in"><b class="air-alert-head">⚠ ' + esc(down.head) + '</b>'
      + '<p>' + esc(down.text) + '</p><p class="air-alert-foot">The air isn\'t being watched: no alert would come.</p></div>'
    : '<div class="air-alert-in"><b class="air-alert-head">⚠ Air quality ' + (high ? 'high' : 'raised')
      + '</b><ul>'
      + over.map(function (g) {
        let unit = AIR_INFO[g.key] && AIR_INFO[g.key].unit;
        return '<li class="' + g.level + '"><b>' + esc(g.label) + '</b> ' + esc(g.value) + (unit ? ' ' + unit : '')
          + ' <span>' + (g.level === 'err' ? 'high' : 'raised') + '</span></li>';
      }).join('') + '</ul></div>');
  if (!folded) {
    html = html.replace('<div class="air-alert-in">', '<div class="air-alert-in"><button type="button" class="air-alert-fold" data-fold="'
      + esc(kind) + '" title="Fold to a small sign" aria-label="Fold the air alert">'
      + '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h12"/></svg></button>');
  }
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
  let rail = railRings();
  if (rail) {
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
addEventListener('resize', function () {
  alertOffPage = false;
  if (alertAir) airAlert(alertAir);   // computer <-> phone layout: folded only beside the menu's rings
  placeAirAlert();
});

// ---- The air button in the top bar, on a phone (the menu there is a bottom bar, without the air rings).
// Its colour is the worst reading's (as the dot next to Air); the alert's frame around it while the air
// alert is on (above). A tap opens a panel under the top bar: status, temperature and humidity, the rings, the alert.
let airBtn = null, airPanel = null;
function airButton(air) {
  let bar = document.querySelector('.topbar');
  if (!bar || !bar.querySelector('.air-btn')) return;
  if (!airBtn) {
    airBtn = bar.querySelector('.air-btn');   // in the bar from topbar-boot.js (and as the last page showed it)
    airBtn.innerHTML = shopIcon('air');       // the air filter's icon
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


let gaugePop = null;   // {el: the ring (or "Air", "Pi"...), box: the popup}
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

