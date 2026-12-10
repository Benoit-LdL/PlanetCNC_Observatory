// The few helpers the Surfacing page's modules share.

export const $ = (id) => document.getElementById(id);
export const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
export const writeHeaders = { 'X-CNC-Control': '1', 'Content-Type': 'application/json' };

// The state updates come 5 times a second: write the page only when the text or title really changes.
const tips = new WeakMap();   // the title each element was last given (tooltip.js moves a hovered one aside)
export function setText(el, text) { if (el.textContent !== text) el.textContent = text; }
export function setTip(el, text) { if (tips.get(el) !== text) { tips.set(el, text); el.title = text; } }
