// The app's tooltips: anything with a title="..." shows it in the app's popup style (.help-pop in
// style.css: the same colours, corners and shadow as the other popups), not in the browser's own box.
// Works for every element, also those added later: on hover the title moves aside (data-tip) so the
// browser doesn't show its own, and comes back when the pointer leaves, so the pages keep reading and
// setting .title as before. Mouse only: a phone has no hover, and a tap does what it always did.
// In the top layer (a popover) where the browser has it, so it shows over an open dialog too.
(function () {
  var SHOW_AFTER = 450;     // ms resting on it, about the browser's own delay
  var AGAIN_WITHIN = 300;   // ms: moving on to the next button shows its tip at once
  var tip = null, el = null, timer = 0, lastHide = 0, poll = 0;
  var popover = typeof HTMLElement !== 'undefined' && 'showPopover' in HTMLElement.prototype;

  function box() {
    if (tip) return tip;
    tip = document.createElement('div');
    tip.className = 'help-pop tip-pop';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    if (popover) tip.setAttribute('popover', 'manual');
    document.body.appendChild(tip);
    return tip;
  }

  /** Take the title over from `t` (the browser doesn't show it then); false when it has none. */
  function take(t) {
    var text = t.getAttribute('title');
    if (!text || !text.trim()) return false;
    t.setAttribute('data-tip', text);
    t.removeAttribute('title');
    return true;
  }
  // The page sets a new title while the pointer is on it (a status, every second): take that one too, and
  // show it, so the browser's box never comes back and the tip stays up to date
  var watch = typeof MutationObserver !== 'undefined' && new MutationObserver(function () {
    if (!el || !el.hasAttribute('title')) return;
    var before = el.getAttribute('data-tip');
    take(el);
    var now = el.getAttribute('data-tip') || '';
    if (tip && !tip.hidden && now !== before) { tip.textContent = now; place(); }   // same text again: nothing to redo
  });
  /** Give the title back, unless the page set a new one meanwhile. */
  function giveBack(t) {
    if (!t) return;
    if (watch) watch.disconnect();
    if (t.hasAttribute('data-tip')) {
      if (!t.hasAttribute('title')) t.setAttribute('title', t.getAttribute('data-tip'));
      t.removeAttribute('data-tip');
    }
  }

  function place() {
    var r = el.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight, gap = 8;
    var x = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, innerWidth - w - 8));
    var y = r.bottom + gap + h <= innerHeight - 8 ? r.bottom + gap : r.top - gap - h;   // below, or above when no room
    tip.style.left = Math.round(x) + 'px';
    tip.style.top = Math.round(Math.max(8, y)) + 'px';
  }
  function show() {
    if (!el || !el.isConnected) return;
    box();
    tip.textContent = el.getAttribute('data-tip') || '';
    // Without popovers, inside an open modal dialog: in it, or the dialog would cover the tip
    if (!popover) {
      var dlg = el.closest('dialog[open]');
      var home = dlg || document.body;
      if (tip.parentNode !== home) home.appendChild(tip);
    }
    tip.hidden = false;
    if (popover) { try { tip.hidePopover(); tip.showPopover(); } catch (e) { /* shown as a plain box */ } }
    place();
  }
  function hide() {
    clearTimeout(timer);
    if (tip && !tip.hidden) {
      tip.hidden = true;
      if (popover) { try { tip.hidePopover(); } catch (e) { /* not open */ } }
      lastHide = Date.now();
    }
    giveBack(el);
    el = null;
    clearInterval(poll); poll = 0;   // nothing followed: no polling
  }

  var since = 0;   // when the pointer came onto it (kept when the page redraws it: see below)
  /** The pointer is on `target`: its tip after the usual delay, or after `wait` ms. */
  function hover(target, wait) {
    var t = target && target.closest ? target.closest('[title], [data-tip]') : null;
    if (t === el) return;
    hide();
    if (!t || !take(t) && !t.hasAttribute('data-tip')) return;
    el = t;
    if (!poll) poll = setInterval(follow, 300);   // only while a tip is followed (mouse only)
    if (watch) watch.observe(t, { attributes: true, attributeFilter: ['title'] });
    if (wait == null) { since = Date.now(); wait = since - lastHide < AGAIN_WITHIN ? 0 : SHOW_AFTER; }
    timer = setTimeout(show, wait);
  }
  document.addEventListener('pointerover', function (e) { if (e.pointerType === 'mouse') hover(e.target); }, true);
  // The page redraws what is under the pointer (values updated every second): the tip follows the new one
  var px = -1, py = -1;
  document.addEventListener('pointermove', function (e) { if (e.pointerType === 'mouse') { px = e.clientX; py = e.clientY; } }, true);
  function follow() {
    if (!el || el.isConnected) return;
    var shown = tip && !tip.hidden;
    el = null;   // gone: nothing to give back
    hide();
    // Shown: at once; not yet: after what was left of the delay (a value redrawn faster than it, every
    // second, would otherwise never show its tip)
    var keep = since;
    if (px >= 0) hover(document.elementFromPoint(px, py), shown ? 0 : Math.max(0, SHOW_AFTER - (Date.now() - since)));
    since = keep;
  }
  document.addEventListener('pointerout', function (e) {
    if (!el || e.pointerType !== 'mouse') return;
    var to = e.relatedTarget;
    if (!to || !el.contains(to)) hide();
  }, true);
  // A click, a key, scrolling it away or leaving the window: gone, as the browser's own. Only the scrolling of
  // what holds it: the G-code list following the job scrolls all the time, elsewhere on the page.
  document.addEventListener('pointerdown', hide, true);
  document.addEventListener('keydown', hide, true);
  addEventListener('scroll', function (e) {
    if (el && (e.target === document || (e.target.contains && e.target.contains(el)))) hide();
  }, true);
  addEventListener('blur', hide);
  document.addEventListener('mouseleave', hide);
})();
