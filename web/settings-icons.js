// The icons of the shop devices (settings-shop.js): any Material Design Icon is looked up by its name (the Pi
// downloads it once), and the icon picker, opened under a device by its icon button: the icon it has in Home
// Assistant, the app's own icons, or any mdi: icon by its name (as in Home Assistant), shown as it is typed.
import { sentence, UNREACHABLE } from './msg.js';
import { SHOP_ICONS, shopIcon } from './shop.js';
import { esc, setHint } from './settings-core.js';

export const MDI_NAME = /^mdi:[a-z0-9]+(?:-[a-z0-9]+)*$/;
const MDI_LIBRARY = 'https://pictogrammers.com/library/mdi/';

export const iconLabel = (icon) => SHOP_ICONS[icon]?.label || icon;

/** An mdi: icon's drawing, added to the shared icons (topbar-boot.js SHOP_ICONS) so that shopIcon() draws it,
 *  filled (Material Design Icons are shapes, the app's own icons lines). */
export function shopIconAdd(icon, path) {
  if (MDI_NAME.test(icon || '') && path) {
    SHOP_ICONS[icon] = { label: icon, svg: `<path style="fill:currentColor;stroke:none" d="${esc(path)}"/>` };
  }
}

/** Look an mdi: icon up (the server downloads it once): {ok, icon, path} or {ok: false, message}. */
export async function shopIconFetch(name) {
  try {
    const r = await fetch('/api/shop/icon?name=' + encodeURIComponent(name), { cache: 'no-store' });
    const res = await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
    if (res.ok) shopIconAdd(res.icon, res.path);
    return res;
  } catch {
    return { ok: false, message: UNREACHABLE };
  }
}

export const iconBtn = (icon) => `<button class="shop-ic-btn" type="button" data-act="icon" aria-expanded="false"`
  + ` title="Icon: ${esc(iconLabel(icon))} – change it" aria-label="Icon: ${esc(iconLabel(icon))}">${shopIcon(icon)}</button>`;

// ---- The picker

const pickBox = document.createElement('div');
pickBox.className = 'icon-pick';
pickBox.setAttribute('role', 'group');
pickBox.setAttribute('aria-label', 'Choose an icon');
let pick = null;          // {btn, current, haIcon, done(icon), back()}
let pickTimer = 0, pickSeq = 0;

/** Open the picker under `btn`'s row. done(icon) is called with the one chosen; back() gives the control that gets the
 *  keyboard focus afterwards when `btn` is gone (its list was drawn again). */
export function pickOpen(btn, current, haIcon, done, back) {
  if (pick?.btn === btn) { pickClose(); return; }
  pickClose();
  pick = { btn, current, haIcon, done, back };
  btn.setAttribute('aria-expanded', 'true');
  btn.closest('li').appendChild(pickBox);
  pickBox.innerHTML = '<div class="icon-pick-opts"></div>'
    + '<div class="icon-pick-mdi"><span class="icon-pick-prev" aria-hidden="true"></span>'
    + `<input type="text" placeholder="mdi:saw-blade" spellcheck="false" autocapitalize="off" aria-label="Material Design Icon name" value="${esc(MDI_NAME.test(current) ? current : '')}">`
    + '<button class="vbtn" type="button" data-act="use" disabled>Use</button></div>'
    + `<p class="set-hint icon-pick-msg">Any icon from <a href="${MDI_LIBRARY}" target="_blank" rel="noopener">Material Design Icons</a>, by the name Home Assistant uses.</p>`;
  pickOpts();
  pickLook();
  if (haIcon && !SHOP_ICONS[haIcon]) shopIconFetch(haIcon).then(() => { if (pick?.haIcon === haIcon) pickOpts(); });
}
function pickOpts() {
  const opts = (pick.haIcon && SHOP_ICONS[pick.haIcon] ? [[pick.haIcon, 'In Home Assistant']] : [])
    .concat(Object.keys(SHOP_ICONS).filter((k) => !MDI_NAME.test(k)).map((k) => [k, SHOP_ICONS[k].label]));
  pickBox.querySelector('.icon-pick-opts').innerHTML = opts.map(([k, label]) =>
    `<button class="icon-pick-opt" type="button" data-icon="${esc(k)}" aria-pressed="${k === pick.current}" title="${esc(k === pick.haIcon ? `${label}: ${k}` : label)}">`
    + `${shopIcon(k)}<span>${esc(label)}</span></button>`).join('');
}
export function pickClose() {
  if (!pick) return;
  pick.btn.setAttribute('aria-expanded', 'false');
  pick = null;
  clearTimeout(pickTimer);
  pickBox.remove();
}
/** Close the picker if it is open under a button inside `box` (that part of the page is about to be drawn again). */
export function pickCloseIn(box) {
  if (pick && box.contains(pick.btn)) pickClose();
}
function pickChoose(icon) {
  const { done, btn, back } = pick;
  pickClose();
  done(icon);
  (btn.isConnected ? btn : back?.())?.focus();
}
/** The name typed: look it up after a short pause, and show it. */
function pickLook() {
  clearTimeout(pickTimer);
  const input = pickBox.querySelector('input'), prev = pickBox.querySelector('.icon-pick-prev');
  const use = pickBox.querySelector('[data-act="use"]'), msg = pickBox.querySelector('.icon-pick-msg');
  let name = input.value.trim().toLowerCase();
  if (name && !name.startsWith('mdi:')) name = 'mdi:' + name;
  use.disabled = true;
  use.dataset.icon = '';
  prev.innerHTML = '';
  if (!name) return;
  if (!MDI_NAME.test(name)) {
    setHint(msg, 'A name is like mdi:saw-blade: small letters, digits and dashes.', 'err', 'icon-pick-msg');
    return;
  }
  const show = (res) => {
    if (!pick || pickBox.querySelector('input') !== input) return;
    prev.innerHTML = res.ok ? shopIcon(res.icon) : '';
    use.disabled = !res.ok;
    use.dataset.icon = res.ok ? res.icon : '';
    setHint(msg, res.ok ? `${res.icon}: press Use (or Enter).` : sentence(res.message), res.ok ? 'ok' : 'err', 'icon-pick-msg');
  };
  if (SHOP_ICONS[name]) { show({ ok: true, icon: name }); return; }
  setHint(msg, 'Looking it up…', '', 'icon-pick-msg');
  const seq = ++pickSeq;
  pickTimer = setTimeout(async () => {
    const res = await shopIconFetch(name);
    if (seq === pickSeq) show(res);
  }, 400);
}
pickBox.addEventListener('input', (e) => { if (e.target.matches('input')) pickLook(); });
pickBox.addEventListener('click', (e) => {
  e.stopPropagation();   // not the device's own buttons (the picker sits in its row)
  const opt = e.target.closest('.icon-pick-opt');
  const use = e.target.closest('[data-act="use"]');
  if (opt) pickChoose(opt.dataset.icon);
  else if (use?.dataset.icon) pickChoose(use.dataset.icon);
});
pickBox.addEventListener('keydown', (e) => {
  e.stopPropagation();   // Enter here isn't the row's Enter (Add, or save the name)
  if (e.key === 'Escape') { const btn = pick.btn; pickClose(); btn.focus(); }
  else if (e.key === 'Enter' && e.target.matches('input')) {
    e.preventDefault();
    const icon = pickBox.querySelector('[data-act="use"]').dataset.icon;
    if (icon) pickChoose(icon);
  }
});
pickBox.addEventListener('change', (e) => e.stopPropagation());   // typing a name isn't renaming the device
document.addEventListener('click', (e) => {   // a click elsewhere closes it
  if (pick && !pickBox.contains(e.target) && !pick.btn.contains(e.target)) pickClose();
});
