// Small helpers every page module needs, in one place (no build step: modules import this file).

export const $ = (id) => document.getElementById(id);

const ESCAPED = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
/** `t` as HTML text or attribute value (also null and numbers: they become text). */
export const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ESCAPED[c]);

/** 1536 -> '2 KB', 3 MB -> '3.0 MB'. */
export const fmtSize = (n) => n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : (n / 1048576).toFixed(1) + ' MB';

/** Epoch seconds as a short local date and time. */
export const fmtDate = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
