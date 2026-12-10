// The G-code listing: the program's lines in the dashboard, only the rows in view drawn (a program can be
// 100,000 lines), the active line followed while a job runs.
import { esc, $ } from './util.js';

const ROW_H = 20;          // must match .row height in style.css
const OVERSCAN = 30;       // extra G-code rows rendered above/below the visible area

const codeEl = $('code');
const rowsEl = $('codeRows');
let codeLines = [];
let activeLine = 0;
let followCode = true;
let rendered = { first: -1, last: -1, active: -1 };
let loading = false;   // the program is being fetched: the empty list says so

const TOKEN_CLASS = { G: 'tk-g', M: 'tk-m', F: 'tk-f', S: 'tk-s', T: 'tk-t', N: 'tk-n' };
const TOKEN_RE = /(\([^)]*\)?|;.*$)|([A-Za-z])(\s*[-+]?[\d.]*)/g;

function highlight(line) {
  let out = '', last = 0, m;
  TOKEN_RE.lastIndex = 0;
  while ((m = TOKEN_RE.exec(line))) {
    out += esc(line.slice(last, m.index));
    if (m[1]) {
      out += `<span class="tk-c">${esc(m[1])}</span>`;
    } else {
      const L = m[2].toUpperCase();
      const cls = TOKEN_CLASS[L] || ('XYZABCUVWIJKRPQ'.includes(L) ? 'tk-xyz' : '');
      out += cls ? `<span class="${cls}">${esc(m[0])}</span>` : esc(m[0]);
    }
    last = TOKEN_RE.lastIndex;
  }
  return out + esc(line.slice(last));
}

// The highlighted text of the lines drawn lately (by index; emptied when the program changes)
const highlighted = new Map();

function highlightLine(i) {
  let html = highlighted.get(i);
  if (html === undefined) {
    if (highlighted.size > 1000) highlighted.clear();
    html = highlight(codeLines[i]);
    highlighted.set(i, html);
  }
  return html;
}

const rowClass = (n) => n === activeLine ? 'row active' : n < activeLine ? 'row done' : 'row';

export function renderCode(force = false) {
  if (!codeLines.length) {
    rowsEl.innerHTML = `<div class="code-empty">${loading ? 'Loading program…' : 'No program loaded'}</div>`;
    rendered = { first: -1, last: -1, active: -1 };
    return;
  }
  const top = codeEl.scrollTop, h = codeEl.clientHeight;
  // The rows drawn stay while the visible ones are well inside them: following a running job then only
  // changes the classes of the rows between the old and the new active line, and rebuilds every
  // OVERSCAN / 2 lines instead of with every line.
  const seenFirst = Math.floor(top / ROW_H), seenLast = Math.ceil((top + h) / ROW_H);
  if (!force && rendered.first >= 0 && rowsEl.childElementCount === rendered.last - rendered.first
      && (rendered.first === 0 || seenFirst - rendered.first >= OVERSCAN / 2)
      && (rendered.last === codeLines.length || rendered.last - seenLast >= OVERSCAN / 2)) {
    if (activeLine !== rendered.active) {
      const from = Math.max(rendered.first + 1, Math.min(rendered.active, activeLine));
      const to = Math.min(rendered.last, Math.max(rendered.active, activeLine));
      for (let n = from; n <= to; n++) rowsEl.children[n - 1 - rendered.first].className = rowClass(n);
      rendered.active = activeLine;
    }
    return;
  }
  const first = Math.max(0, seenFirst - OVERSCAN);
  const last = Math.min(codeLines.length, seenLast + OVERSCAN);
  let html = '';
  for (let i = first; i < last; i++) {
    html += `<div class="${rowClass(i + 1)}"><span class="ln">${i + 1}</span><span class="code-text">${highlightLine(i)}</span></div>`;
  }
  rowsEl.style.transform = `translateY(${first * ROW_H}px)`;
  rowsEl.innerHTML = html;
  rendered = { first, last, active: activeLine };
}

function scrollToActive() {
  if (!followCode || !activeLine) return;
  const target = (activeLine - 1) * ROW_H - codeEl.clientHeight / 3;
  codeEl.scrollTop = Math.max(0, target);
}

export function setActiveLine(n) {
  if (n === activeLine) return;
  activeLine = n;
  scrollToActive();
  renderCode();
}

/** The listing's own events: scrolling, and the Follow button after the user scrolled away. */
export function initCode() {
  codeEl.addEventListener('scroll', () => renderCode());
  new ResizeObserver(() => renderCode()).observe(codeEl);
  // Only real user input stops auto-follow (programmatic scrolls also fire 'scroll').
  for (const ev of ['wheel', 'touchstart', 'pointerdown']) {
    codeEl.addEventListener(ev, () => {
      if (!followCode) return;
      followCode = false;
      $('resumeBtn').hidden = false;
    }, { passive: true });
  }
  $('resumeBtn').addEventListener('click', () => {
    followCode = true;
    $('resumeBtn').hidden = true;
    scrollToActive();
  });
}

export const getLines = () => codeLines;
export const lineCount = () => codeLines.length;
export const isFollowing = () => followCode;
export function setCodeLoading(on) { loading = on; }
/** Another program: its lines. */
export function setLines(text) {
  codeLines = text ? text.replace(/\r?\n$/, '').split(/\r?\n/) : [];
  highlighted.clear();
  rendered = { first: -1, last: -1, active: -1 };   // the rows drawn are of the old program
  $('codeSpacer').style.height = codeLines.length * ROW_H + 'px';
}
/** The list is empty (a program is being loaded). */
export function clearLines() { codeLines = []; }
/** Back to the first line, after a program was shown. */
export function restartActive() {
  activeLine = -1;
  setActiveLine(0);
}
