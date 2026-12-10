// Help popups: in each .set-group, the .set-help paragraphs move into a popup behind a round "?"
// next to the group's title. A .set-help with data-help-for="<input id>" goes behind a "?" next to
// that field's label instead (or next to the element with that id, e.g. a page title). It opens on hover or keyboard focus, and stays open when clicked
// (for touch screens) until clicked again, Escape, or a click elsewhere. The paragraphs keep their
// ids, so text filled in by other code (folder defaults, camera addresses) still lands in them.

let open = null;   // { btn, pop, pinned }
let hideTimer = null;

function place(btn, pop) {
  const r = btn.getBoundingClientRect();
  pop.style.left = '0px';
  pop.style.top = '0px';
  const w = pop.offsetWidth, h = pop.offsetHeight;
  const left = Math.min(Math.max(8, r.left - 12), window.innerWidth - w - 8);
  let top = r.bottom + 6;
  if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 6);   // no room below: above
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
}

function show(btn, pop, pinned = false) {
  clearTimeout(hideTimer);
  if (open && open.pop !== pop) hide();
  if (!pop.textContent.trim()) return;   // nothing to say right now (e.g. no camera)
  pop.hidden = false;
  btn.setAttribute('aria-expanded', 'true');
  place(btn, pop);
  open = { btn, pop, pinned: pinned || open?.pinned || false };
}

function hide() {
  clearTimeout(hideTimer);
  if (!open) return;
  open.pop.hidden = true;
  open.btn.setAttribute('aria-expanded', 'false');
  open = null;
}

const hideSoon = () => {
  clearTimeout(hideTimer);
  if (open && !open.pinned) hideTimer = setTimeout(hide, 180);   // time to move onto the popup
};

let n = 0;
let globalsOn = false;   // the document/window listeners are installed once, however often initHelp runs

export function initHelp(root = document) {
  for (const group of root.querySelectorAll('.set-group')) {
    const title = group.querySelector(':scope > h3');
    const items = [...group.querySelectorAll(':scope > .set-help:not([data-help-for])')];
    if (title && items.length) attach(title, items);
  }
  const byField = new Map();
  for (const el of root.querySelectorAll('.set-help[data-help-for]')) {
    const id = el.dataset.helpFor;
    byField.set(id, [...(byField.get(id) || []), el]);
  }
  for (const [id, items] of byField) {
    const label = root.querySelector(`label[for="${CSS.escape(id)}"]`) || root.querySelector(`#${CSS.escape(id)}`);
    // In the label, or in its .help-at part (a checkbox label: next to the text, not the box)
    const host = label?.querySelector('.help-at') || label;
    if (host) attach(host, items, host.querySelector(':scope > .unit'));
  }
  if (globalsOn) return;
  globalsOn = true;
  document.addEventListener('click', (e) => { if (open && !open.pop.contains(e.target)) hide(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && open) { open.btn.focus(); hide(); } });
  // The page (or what holds the "?") scrolls: a popup left behind would point at nothing. Other things
  // scrolling on their own (an update log) leave it.
  document.addEventListener('scroll', (e) => {
    if (open && (e.target === document || e.target.contains?.(open.btn))) hide();
  }, true);
  window.addEventListener('resize', hide);
}

/** A "?" in `title` (before `before`, else at the end) showing `items` in a popup. */
function attach(title, items, before = null) {
  const name = [...title.childNodes].filter((c) => c.nodeType === Node.TEXT_NODE).map((c) => c.textContent).join('').trim();
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'help-btn';
  btn.textContent = '?';
  btn.setAttribute('aria-label', `About ${name || title.textContent.trim()}`);
  btn.setAttribute('aria-expanded', 'false');
  const pop = document.createElement('div');
  pop.className = 'help-pop';
  pop.id = `help-${++n}`;
  pop.setAttribute('role', 'tooltip');
  pop.hidden = true;
  items.forEach((el) => pop.appendChild(el));
  btn.setAttribute('aria-describedby', pop.id);
  title.insertBefore(btn, before);
  document.body.appendChild(pop);

  btn.addEventListener('mouseenter', () => show(btn, pop));
  btn.addEventListener('mouseleave', hideSoon);
  btn.addEventListener('focus', () => show(btn, pop));
  btn.addEventListener('blur', () => { if (!pop.contains(document.activeElement)) hideSoon(); });
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    e.preventDefault();      // inside a <label>: don't also open the field
    if (open?.pop === pop && open.pinned) hide();
    else { show(btn, pop, true); if (open) open.pinned = true; }
  });
  pop.addEventListener('mouseenter', () => clearTimeout(hideTimer));
  pop.addEventListener('mouseleave', hideSoon);
}
