// Shop devices (Home Assistant; chosen in Settings > Home Assistant > Shop devices), switched from the
// top bar on every page. On a computer: a chip per device after the machine's name, lit while it is on; a
// click switches it. Those that don't fit fold into a "+N" chip that opens the list. On a phone: a plug
// button next to the air button, opening the list under the top bar. A fan with presets in Home Assistant
// (an air purifier's Auto, Sleep...) has them as buttons under it in the list, and on a computer a second
// half to its chip, showing the preset, that opens the list under it. shop = state.shop as the server sends
// it, {devices: [{entity, name, icon, state, pct, presets, preset}], error}, or null when none are set up
// (nav.js passes it on). The server only switches the devices in that list (ShopDevices in observatory/shop.py).
import { esc, setHidden } from './util.js';
import { SHOP_ICONS, shopIcon } from './shop.js';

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
  shopBar = bar.querySelector('.shop-bar');   // the bar's own, from topbar-boot.js (and as the last page showed them)
  shopBtn = bar.querySelector('.shop-btn');
  shopBtn.innerHTML = shopIcon('plug');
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
  if (shopLast) shopDevices(shopLast);
  let d = shopDevice(entity);
  shopPost('switch', { entity: entity, on: on }, function (why) {
    delete shopPending[entity];
    if (shopLast) shopDevices(shopLast);
    shopFail('Could not switch ' + (d ? d.name : entity) + ': ' + why, el);
  });
}
/** Set a fan's preset; an off fan is turned on with it (the server does both in one call). */
function shopPreset(entity, preset, el) {
  let d = shopDevice(entity);
  shopPresetPending[entity] = { preset: preset, until: Date.now() + SHOP_PENDING_FOR };
  if (d && d.state === 'off') shopPending[entity] = { on: true, until: Date.now() + SHOP_PENDING_FOR };
  if (shopLast) shopDevices(shopLast);
  shopPost('preset', { entity: entity, preset: preset }, function (why) {
    delete shopPresetPending[entity];
    delete shopPending[entity];
    if (shopLast) shopDevices(shopLast);
    shopFail('Could not set ' + (d ? d.name : entity) + ' to ' + preset + ': ' + why, el);
  });
}
export function shopDevices(shop) {
  let bar = document.querySelector('.topbar');
  if (!bar || !bar.querySelector('.shop-bar') || !document.getElementById('pagenav')) return;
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
}

