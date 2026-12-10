// Small helpers every page module needs, in one place (no build step: modules import this file).

export const $ = (id) => document.getElementById(id);

const ESCAPED = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
/** `t` as HTML text or attribute value (also null and numbers: they become text). */
export const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ESCAPED[c]);

/** 1536 -> '2 KB', 3 MB -> '3.0 MB'. */
export const fmtSize = (n) => n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : (n / 1048576).toFixed(1) + ' MB';

/** Epoch seconds as a short local date and time. */
export const fmtDate = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });

// The top bar is refreshed on every state message (5-10 a second): these write to the page only what changed
// (a same-value write still counts as a change for the browser).
export function setAttr(el, name, value) { value = String(value); if (el.getAttribute(name) !== value) el.setAttribute(name, value); }
export function setText(el, text) { if (el.textContent !== text) el.textContent = text; }
export function setHtml(el, html) { if (el.lastHtml !== html) { el.lastHtml = html; el.innerHTML = html; } }
export function setHidden(el, hidden) { if (el.hidden !== hidden) el.hidden = hidden; }

/** A path in the Files folder: `name` in `dir` ('' = the folder itself). */
export const joinPath = (dir, name) => (dir ? dir + '/' : '') + name;
