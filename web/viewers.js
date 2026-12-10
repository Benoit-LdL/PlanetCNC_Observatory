// Viewers: left of the status in the top bar, how many browsers have the app open (observatory/viewers.py);
// hovering lists them. The button is in the bar from topbar-boot.js; nav.js hands in the state: showViewers(v, me).
// The System page draws the same rows (viewerRows).
import { esc, setAttr, setText, setHidden } from './util.js';

let viewLast = null, viewMe = null;
const viewBtn = document.querySelector('.topbar .viewers');
let viewPanel = null;

/** The pages' names, as the menu has them (and the camera page, which has no menu). */
function pageNames() {
  const names = { camera: 'Camera' };
  for (const link of document.querySelectorAll('#pagenav .pagelink')) {
    names[link.dataset.nav] = link.lastElementChild.textContent;
  }
  return names;
}

if (viewBtn) {
  viewPanel = document.createElement('div');
  viewPanel.className = 'shop-panel viewers-panel';
  viewPanel.hidden = true;
  viewPanel.setAttribute('role', 'dialog');
  viewPanel.setAttribute('aria-label', 'Viewers');
  viewPanel.innerHTML = '<div class="sys-head"><h2>Viewers</h2></div><div class="viewer-list"></div>';
  document.body.appendChild(viewPanel);
  // Shown while the pointer is over the button or the list; a short delay to cross the gap between them.
  let viewHide = null;
  const viewEnter = () => { clearTimeout(viewHide); if (viewPanel.hidden) openViewers(true); };
  const viewLeave = () => { clearTimeout(viewHide); viewHide = setTimeout(() => openViewers(false), 200); };
  viewBtn.addEventListener('mouseenter', viewEnter);
  viewBtn.addEventListener('mouseleave', viewLeave);
  viewPanel.addEventListener('mouseenter', viewEnter);
  viewPanel.addEventListener('mouseleave', viewLeave);
  // Keyboard and touch: the button opens it on focus or click, and Escape or leaving it closes it
  viewBtn.addEventListener('focus', viewEnter);
  viewBtn.addEventListener('click', viewEnter);
  viewBtn.addEventListener('blur', viewLeave);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !viewPanel.hidden) openViewers(false); });
}

function ago(sec) {
  sec = Math.max(0, sec);
  return sec < 60 ? 'just now' : sec < 3600 ? Math.round(sec / 60) + ' min' : sec < 86400
    ? Math.floor(sec / 3600) + ' h ' + Math.round(sec % 3600 / 60) + ' min' : Math.floor(sec / 86400) + ' d';
}

/** The viewers as rows: the browser, then the page, the address and for how long. v = {list, now}; `me`: this
 *  browser's id (nav.js myViewerId), marked. */
export function viewerRows(v, me) {
  const pages = pageNames();
  return v.list.map((x) => '<div class="viewer-row' + (x.id === me ? ' me' : '') + '"><b>' + esc(x.agent || 'Unknown browser') + '</b>'
    + '<small>' + esc([pages[x.page] || '', x.ip, ago(v.now - x.since)].filter(Boolean).join(' · ')) + '</small></div>').join('')
    || '<p class="viewer-none">Nobody</p>';
}

function openViewers(open) {
  if (open && !viewLast) return;   // nothing known yet
  viewPanel.hidden = !open;
  viewBtn.setAttribute('aria-expanded', String(!!open));
  if (!open) return;
  viewPanel.querySelector('.viewer-list').innerHTML = viewerRows(viewLast, viewMe);
  const top = document.querySelector('.topbar').getBoundingClientRect().bottom + 8;
  if (innerWidth <= 700) {   // on a phone: across the screen (style.css)
    viewPanel.style.top = Math.round(top) + 'px';
    viewPanel.style.left = '';
  } else {
    window.placePop(viewPanel, viewBtn, { align: 'end', top });
  }
}

/** v = {list: state.viewers, now: state.server_time}, from nav.js; me: this browser's id. */
export function showViewers(v, me) {
  if (!viewBtn || !v || !v.list) return;
  viewLast = v;
  viewMe = me;
  const n = v.list.length;
  setHidden(viewBtn, false);
  setText(viewBtn.querySelector('span'), String(n));
  setAttr(viewBtn, 'aria-label', n + (n === 1 ? ' browser has' : ' browsers have') + ' the app open');
  if (!viewPanel.hidden) viewPanel.querySelector('.viewer-list').innerHTML = viewerRows(v, me);
}
