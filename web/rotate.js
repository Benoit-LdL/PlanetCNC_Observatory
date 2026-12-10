// Rotate a program about Z, for the dashboard's Rotate bar (rotate-ui.js): the part is turned on the
// stock, and moved so it keeps its place next to the work zero (see anchorShift). Z, feeds, speeds, tools
// and the order of the moves stay exactly as they are; only X, Y, I and J change, so the cut is the same,
// climb or conventional milling included (a rotation never swaps G2 and G3).
//
//   analyseProgram(text)          once per program: reads it, and lists what can't be rotated safely
//   rotateProgram(analysis, deg)  quick (each change of the angle): the rotated program
//   runRotateJob(state, job)      both of them as messages, for rotate-worker.js (big programs freeze the page)
//
// Refused, rather than risk a wrong cut: arcs in the XZ or YZ plane (G18, G19), programs that change
// offsets or the coordinate system themselves (G10 L2/L20, G52, G92, G68, scaling, polar), subprograms and
// macro calls (G65, G66), tilted planes (G68.2 to G68.4), parameters and expressions, rotary or extra axes, and moves to an X or Y the program never gave.
// Moves in machine coordinates (G53) are kept as they are: the machine's own positions don't turn.
//
// Lengths are in mm inside; the program's own units (G20/G21) when written.
// Angles in degrees, counter-clockwise (to the left) seen from above, as in G-code.

const WORD_RE = /([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+))/g;
const HEADER_START = '(--- Rotated on the CNC dashboard ---)';
const HEADER_END = '(--- end of rotation ---)';
const CYCLES = new Set([73, 81, 82, 83, 84, 85, 86, 87, 88, 89]);
const HEADER_START_LINES = 60, HEADER_LENGTH_LINES = 12;   // where our own header is looked for
const MAX_PROBLEMS = 50;      // problems listed at most
const ARC_SAG_MM = 0.01;      // arcs are sampled this close for the cut area

/** A line split into code and comments: [{code: true|false, text}]. */
function segments(line) {
  const segs = [];
  let cur = '', depth = 0;
  const push = (code) => { if (cur) segs.push({ code, text: cur }); cur = ''; };
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (depth === 0 && ch === ';') {
      push(true);
      segs.push({ code: false, text: line.slice(i) });
      return segs;
    }
    if (ch === '(') {
      if (depth === 0) push(true);
      depth++;
      cur += ch;
      continue;
    }
    if (depth > 0) {
      cur += ch;
      if (ch === ')') { depth--; if (depth === 0) push(false); }
      continue;
    }
    cur += ch;
  }
  push(depth === 0);
  return segs;
}

/** Words of a line with where they are, or why it can't be read. */
function parseLine(line) {
  const segs = segments(line);
  const words = [];
  for (let k = 0; k < segs.length; k++) {
    if (!segs[k].code) continue;
    const text = segs[k].text;
    WORD_RE.lastIndex = 0;
    let m, rest = '', last = 0;
    while ((m = WORD_RE.exec(text))) {
      rest += text.slice(last, m.index);
      last = m.index + m[0].length;
      words.push({ letter: m[1].toUpperCase(), value: parseFloat(m[2]), seg: k, start: m.index, end: last });
    }
    rest += text.slice(last);
    // Anything left that isn't a word: parameters (#1), expressions ([...]), O-word subprograms (o100 sub)
    if (rest.replace(/[\s%/]/g, '')) return { segs, words, bad: true };
  }
  return { segs, words, bad: false };
}

/** Convex hull of points [x0, y0, x1, y1, ...] -> [[x, y], ...] (monotone chain). */
function hull(flat) {
  const pts = [];
  for (let i = 0; i < flat.length; i += 2) pts.push([flat[i], flat[i + 1]]);
  if (pts.length < 3) return pts;
  pts.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [], upper = [];
  for (const p of pts) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop();
    lower.push(p);
  }
  for (let i = pts.length - 1; i >= 0; i--) {
    const p = pts[i];
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop();
    upper.push(p);
  }
  lower.pop();
  upper.pop();
  return lower.concat(upper);
}

/** Box around points turned by (c, s) and moved by (tx, ty). */
function box(pts, c = 1, s = 0, tx = 0, ty = 0) {
  if (!pts.length) return null;
  const b = { minX: Infinity, maxX: -Infinity, minY: Infinity, maxY: -Infinity };
  for (const [x, y] of pts) {
    const nx = c * x - s * y + tx, ny = s * x + c * y + ty;
    if (nx < b.minX) b.minX = nx;
    if (nx > b.maxX) b.maxX = nx;
    if (ny < b.minY) b.minY = ny;
    if (ny > b.maxY) b.maxY = ny;
  }
  return b;
}

/** An arc's points (mm) for the cut area: start to end around the centre, `turns` full turns. */
function sampleArc(from, to, center, cw, turns, push) {
  const [cx, cy] = center;
  const r = Math.hypot(from[0] - cx, from[1] - cy);
  const a0 = Math.atan2(from[1] - cy, from[0] - cx);
  const a1 = Math.atan2(to[1] - cy, to[0] - cx);
  let sweep = a1 - a0;
  if (cw) { if (sweep >= -1e-9) sweep -= 2 * Math.PI; } else if (sweep <= 1e-9) sweep += 2 * Math.PI;
  if (turns > 1) sweep += (cw ? -2 : 2) * Math.PI * (turns - 1);
  const step = r > ARC_SAG_MM ? 2 * Math.acos(1 - ARC_SAG_MM / r) : Math.PI;
  const n = Math.max(2, Math.min(720, Math.ceil(Math.abs(sweep) / step)));
  for (let k = 0; k <= n; k++) {
    const a = a0 + sweep * k / n;
    push(cx + r * Math.cos(a), cy + r * Math.sin(a));
  }
}

/** Centre of an R-form arc in the XY plane (as gcode_meta.py). */
function rCenter(from, to, r, cw) {
  const dx = to[0] - from[0], dy = to[1] - from[1];
  const d = Math.hypot(dx, dy);
  if (d === 0) return null;
  const h = Math.sqrt(Math.max(r * r - (d / 2) ** 2, 0));
  let sign = cw ? -1 : 1;
  if (r < 0) sign = -sign;
  return [from[0] + dx / 2 - sign * h * dy / d, from[1] + dy / 2 + sign * h * dx / d];
}

/** Our own header, from an earlier rotation: {angle, from, start, end} (line indexes), or null. */
function readHeader(lines) {
  const start = lines.slice(0, HEADER_START_LINES).findIndex((l) => l.trim() === HEADER_START);
  if (start < 0) return null;
  const end = lines.slice(start, start + HEADER_LENGTH_LINES).findIndex((l) => l.trim() === HEADER_END);
  if (end < 0) return null;
  let angle = 0, from = '';
  for (const l of lines.slice(start, start + end)) {
    const t = /Turned ([\d.]+) deg( counter-clockwise| clockwise)?/i.exec(l);
    if (t) angle = parseFloat(t[1]) * (/^ clockwise/i.test(t[2] || '') ? -1 : 1);
    const f = /^\(Original program: (.*)\)\s*$/.exec(l.trim());
    if (f) from = f[1].trim();
  }
  return { angle, from, start, end: start + end };
}

/**
 * Read a program for rotating.
 * @returns {{lines, eol, ops, problems: [{line, text, why}], cut, all, zMin, zMax, units, header, insertAt}}
 *   ops[i]: what line i does in the plane (moves, arcs, drilling), in mm; cut / all: hulls of the cutting
 *   moves and of every move, [[x, y]] mm; problems: why it can't be rotated (line numbers from 1).
 */
export function analyseProgram(text) {
  const eol = text.includes('\r\n') ? '\r\n' : '\n';
  const lines = text.replace(/\r?\n$/, '').split(/\r?\n/);
  const header = readHeader(lines);
  const ops = new Array(lines.length);
  const problems = [];
  const cutPts = [], allPts = [];
  let zMin = Infinity, zMax = -Infinity;
  let motion = -1, absolute = true, arcAbs = false, plane = 17, scale = 1, units = '';
  let cycleR = null, cycleZ = null;
  const pos = [null, null, null];   // mm, null: not known (before the first move, after G53/G28)

  const problem = (i, why) => { if (problems.length < MAX_PROBLEMS) problems.push({ line: i + 1, text: lines[i].trim(), why }); };
  const known = (p) => p[0] != null && p[1] != null;
  const zAt = (z) => { if (z != null) { if (z < zMin) zMin = z; if (z > zMax) zMax = z; } };

  for (let i = 0; i < lines.length; i++) {
    if (header && i >= header.start && i <= header.end) continue;
    const p = parseLine(lines[i]);
    if (p.bad) { problem(i, 'parameters, expressions or subprograms'); continue; }
    if (!p.words.length) continue;
    const w = {}, gs = [], ms = [];
    let bad = '';
    for (const word of p.words) {
      if (word.letter === 'G') gs.push(word.value);
      else if (word.letter === 'M') ms.push(word.value);
      else if (w[word.letter]) bad = `${word.letter} twice on one line`;
      else w[word.letter] = word;
    }
    let machine = false, home = false;
    for (const g of gs) {
      const gi = Math.round(g * 10);
      if (gi === 0 || gi === 10 || gi === 20 || gi === 30) motion = gi / 10;
      else if (gi === 800) motion = -1;
      else if (gi % 10 === 0 && CYCLES.has(gi / 10)) motion = gi / 10;
      else if (gi === 170 || gi === 180 || gi === 190) plane = gi / 10;
      else if (gi === 200) { scale = 25.4; units ||= 'in'; }
      else if (gi === 210) { scale = 1; units ||= 'mm'; }
      else if (gi === 900) absolute = true;
      else if (gi === 910) absolute = false;
      else if (gi === 901) arcAbs = true;
      else if (gi === 911) arcAbs = false;
      else if (gi === 530) machine = true;
      else if (gi === 280 || gi === 300) home = true;
      else if (gi === 100) { if (w.L && (w.L.value === 2 || w.L.value === 20)) bad = 'G10 L2/L20 changes the work offsets'; }
      else if ([520, 920, 921, 922, 923].includes(gi)) bad = `G${g} moves the work zero`;
      else if ([680, 681, 510, 511, 501].includes(gi)) bad = `G${g} rotates, scales or mirrors`;
      else if (gi === 650 || gi === 660 || gi === 661) bad = `G${g} calls a macro`;
      else if (gi >= 682 && gi <= 684) bad = `G${g} tilts the plane`;
      else if (gi === 160) bad = 'polar coordinates (G16)';
      else if (gi === 760) bad = 'threading cycle (G76)';
    }
    if (ms.some((m) => m === 97 || m === 98 || m === 99)) bad = 'subprograms (M97, M98, M99)';
    for (const a of 'ABCUVW') if (w[a]) bad = `the ${a} axis`;
    if (bad) { problem(i, bad); continue; }

    const hasX = !!w.X, hasY = !!w.Y, hasZ = !!w.Z;
    const s = scale;
    const zTo = hasZ ? (absolute ? w.Z.value * s : pos[2] != null ? pos[2] + w.Z.value * s : null) : pos[2];

    if (machine) {   // machine coordinates: kept as they are; afterwards the work position isn't known
      if (hasX || hasY) { ops[i] = { kind: 'machine' }; pos[0] = pos[1] = null; }
      if (hasZ) pos[2] = null;
      continue;
    }
    if (home) {      // G28 / G30: home, through a point given in work coordinates
      if ((hasX && (absolute || w.X.value !== 0)) || (hasY && (absolute || w.Y.value !== 0))) {
        problem(i, 'G28/G30 through an X/Y position');
        continue;
      }
      if (hasX || hasY || !hasZ) { ops[i] = { kind: 'machine' }; pos[0] = pos[1] = null; }
      if (hasZ || (!hasX && !hasY)) pos[2] = null;
      continue;
    }

    const target = () => [
      hasX ? (absolute ? w.X.value * s : pos[0] != null ? pos[0] + w.X.value * s : null) : pos[0],
      hasY ? (absolute ? w.Y.value * s : pos[1] != null ? pos[1] + w.Y.value * s : null) : pos[1],
    ];

    if (CYCLES.has(motion)) {
      if (w.R) cycleR = w.R.value * s;
      if (w.Z) cycleZ = w.Z.value * s;
      if (!hasX && !hasY) continue;
      const reps = w.L ? Math.max(1, Math.round(w.L.value)) : 1;
      const from = [pos[0], pos[1]];
      const to = target();
      const delta = [hasX ? w.X.value * s : 0, hasY ? w.Y.value * s : 0];
      ops[i] = { kind: 'cycle', abs: absolute, hasX, hasY, from, to, delta, reps, scale: s };
      let at = to;
      for (let k = 0; k < reps; k++) {
        if (k > 0) at = absolute ? at : [at[0] != null ? at[0] + delta[0] : null, at[1] != null ? at[1] + delta[1] : null];
        if (known(at)) { cutPts.push(at[0], at[1]); allPts.push(at[0], at[1]); }
      }
      if (absolute) { zAt(cycleZ); zAt(cycleR); }
      pos[0] = at[0];
      pos[1] = at[1];
      continue;
    }

    if (motion === 0 || motion === 1) {
      if (hasX || hasY) {
        const from = [pos[0], pos[1]];
        const to = target();
        ops[i] = { kind: 'move', abs: absolute, hasX, hasY, from, to,
                   delta: [hasX ? w.X.value * s : 0, hasY ? w.Y.value * s : 0], scale: s };
        if (known(to)) {
          allPts.push(to[0], to[1]);
          if (known(from)) {
            allPts.push(from[0], from[1]);
            if (motion === 1) cutPts.push(from[0], from[1], to[0], to[1]);
          }
        }
        pos[0] = to[0];
        pos[1] = to[1];
      }
      if (hasX || hasY || hasZ) { zAt(pos[2]); zAt(zTo); pos[2] = zTo; }
      continue;
    }

    if (motion === 2 || motion === 3) {
      const hasI = !!w.I, hasJ = !!w.J, hasR = !!w.R;
      if (!(hasX || hasY || hasI || hasJ || hasR || w.K)) { zAt(zTo); pos[2] = zTo; continue; }
      if (plane !== 17) { problem(i, `an arc in the ${plane === 18 ? 'XZ (G18)' : 'YZ (G19)'} plane`); continue; }
      const from = [pos[0], pos[1]];
      const to = target();
      const cw = motion === 2;
      let center = null;
      if (hasR) {
        if (known(from) && known(to)) center = rCenter(from, to, w.R.value * s, cw);
      } else {
        const ci = (hasI ? w.I.value : 0) * s, cj = (hasJ ? w.J.value : 0) * s;
        center = arcAbs ? [ci, cj] : known(from) ? [from[0] + ci, from[1] + cj] : null;
      }
      ops[i] = { kind: 'arc', abs: absolute, arcAbs, hasX, hasY, hasI, hasJ, hasR, from, to, center,
                 delta: [hasX ? w.X.value * s : 0, hasY ? w.Y.value * s : 0],
                 ij: [hasI ? w.I.value : 0, hasJ ? w.J.value : 0], scale: s };
      if (known(from) && known(to)) {
        if (center) {
          sampleArc(from, to, center, cw, w.P ? Math.round(w.P.value) : 1, (x, y) => { cutPts.push(x, y); allPts.push(x, y); });
        } else {
          cutPts.push(from[0], from[1], to[0], to[1]);
          allPts.push(from[0], from[1], to[0], to[1]);
        }
      }
      zAt(pos[2]);
      zAt(zTo);
      pos[0] = to[0];
      pos[1] = to[1];
      pos[2] = zTo;
      continue;
    }

    if (hasX || hasY) problem(i, 'a move with no G0, G1, G2 or G3 before it');
    else if (hasZ) { zAt(zTo); pos[2] = zTo; }
  }

  // Where the header goes: after a leading % and the program's name (the first comment), as CAM programs start
  let insertAt = header ? header.start : 0;
  if (!header) {
    while (insertAt < lines.length && /^\s*%?\s*$/.test(lines[insertAt])) insertAt++;
    if (insertAt < lines.length && /^\s*\([^)]*\)\s*$/.test(lines[insertAt])) insertAt++;
  }
  return {
    lines, eol, ops, problems, units: units || 'mm', header, insertAt,
    cut: hull(cutPts), all: hull(allPts),
    zMin: zMin === Infinity ? null : zMin, zMax: zMax === -Infinity ? null : zMax,
  };
}

/** Angle in (-180, 180], to 3 decimals. */
export function normAngle(deg) {
  let a = ((Number(deg) % 360) + 360) % 360;
  if (a > 180) a -= 360;
  a = Math.round(a * 1000) / 1000;
  return a === -180 ? 180 : Object.is(a, -0) ? 0 : a;
}

/** cos, sin of an angle in degrees, exact for quarter turns (no 6e-17 left over). */
function cosSin(deg) {
  const q = deg / 90;
  if (Number.isInteger(q)) return [[1, 0], [0, 1], [-1, 0], [0, -1]][((q % 4) + 4) % 4];
  const r = deg * Math.PI / 180;
  return [Math.cos(r), Math.sin(r)];
}

/**
 * Where the turned part goes, on one axis: the side of its cut area nearest the work zero stays where it was
 * (a zero at a corner of the stock keeps the part the same distance from it); when the zero is well inside
 * the part (a zero in the middle of the stock), the middle stays where it was.
 */
function anchorShift(lo, hi, nlo, nhi) {
  if (lo < 0 && hi > 0 && Math.min(-lo, hi) > 0.25 * (hi - lo)) return (lo + hi) / 2 - (nlo + nhi) / 2;
  return Math.abs(lo) <= Math.abs(hi) ? lo - nlo : hi - nhi;
}

const fmtAngle = (a) => String(Math.round(Math.abs(a) * 1000) / 1000);

/** A coordinate for the program: `dec` decimals at most, always with a point (X40. as CAM programs write). */
function fmtCoord(v, dec) {
  let s = (Math.round(v * 10 ** dec) / 10 ** dec).toFixed(dec).replace(/0+$/, '');
  if (Number(s) === 0) s = '0.';
  return s;
}

/** Replace or add words in a line's code: edits {X: '12.5', Y: '3.', ...}. Comments stay as they are. */
function editLine(line, edits) {
  const { segs, words } = parseLine(line);
  const code = segs.filter((g) => g.code).map((g) => g.text).join(' ');
  const sep = /[\d.]\s+[A-Za-z]/.test(code) || !/[\d.][A-Za-z]/.test(code) ? ' ' : '';
  const at = {};
  for (const word of words) at[word.letter] = word;
  const changes = [];   // [seg, start, end, text]
  for (const [letter, value] of Object.entries(edits)) {
    const word = at[letter];
    if (word) { changes.push([word.seg, word.start, word.end, letter + value]); continue; }
    // A missing word goes next to its partner: Y after X, X before Y (I and J the same)
    const partner = { X: 'Y', Y: 'X', I: 'J', J: 'I' }[letter];
    const p = at[partner];
    if (letter === 'X' || letter === 'I') changes.push([p.seg, p.start, p.start, letter + value + sep]);
    else changes.push([p.seg, p.end, p.end, sep + letter + value]);
  }
  // Right to left, so the positions of the earlier changes still hold
  changes.sort((a, b) => b[0] - a[0] || b[1] - a[1] || b[2] - a[2]);
  for (const [k, start, end, text] of changes) {
    const t = segs[k].text;
    segs[k] = { code: true, text: t.slice(0, start) + text + t.slice(end) };
  }
  return segs.map((g) => g.text).join('');
}

/**
 * The program turned by `deg` (counter-clockwise seen from above), moved so it keeps its place next to the
 * work zero. -> {text, name, angle (in all, since the original), before, after (cut areas, program units),
 * extents ({min: [x, y, z], max} of every move, program units, for the travel check), units}
 * or {error} when it can't be rotated.
 */
export function rotateProgram(a, deg, name = 'program.nc') {
  const angle = normAngle(deg);
  if (a.problems.length) {
    const p = a.problems[0];
    return { error: `Line ${p.line} (${p.text}): ${p.why}` + (a.problems.length > 1 ? ` – and ${a.problems.length - 1} more` : '') };
  }
  const pts = a.cut.length ? a.cut : a.all;
  if (!pts.length) return { error: 'The program has no moves in X and Y.' };
  const [c, s] = cosSin(angle);
  const k = a.units === 'in' ? 25.4 : 1;
  const b0 = box(pts);
  const b1 = box(pts, c, s);
  const tx = anchorShift(b0.minX, b0.maxX, b1.minX, b1.maxX);
  const ty = anchorShift(b0.minY, b0.maxY, b1.minY, b1.maxY);
  const T = (p) => [c * p[0] - s * p[1] + tx, s * p[0] + c * p[1] + ty];
  const R = (v) => [c * v[0] - s * v[1], s * v[0] + c * v[1]];

  const out = [];
  let outPos = null;   // where the rotated program is (mm, as written: rounded), null: not known
  for (let i = 0; i < a.lines.length; i++) {
    const op = a.ops[i];
    if (a.header && i >= a.header.start && i <= a.header.end) continue;
    if (!op) { out.push(a.lines[i]); continue; }
    if (op.kind === 'machine') { out.push(a.lines[i]); outPos = null; continue; }
    const sc = op.scale;
    const dec = sc === 1 ? 4 : 5;
    const round = (v) => Math.round(v / sc * 10 ** dec) / 10 ** dec;   // mm -> program units, as written
    const edits = {};
    let end = null;   // new position after this line (mm, rounded), null: not known
    if (op.hasX || op.hasY) {
      const toKnown = op.to[0] != null && op.to[1] != null;
      if (op.abs) {
        if (!toKnown) {
          return { error: `Line ${i + 1} (${a.lines[i].trim()}) gives only ${op.hasX ? 'X' : 'Y'}, `
            + `and the program never said where ${op.hasX ? 'Y' : 'X'} is.` };
        }
        const n = T(op.to);
        const u = [round(n[0]), round(n[1])];
        edits.X = fmtCoord(u[0], dec);
        edits.Y = fmtCoord(u[1], dec);
        end = [u[0] * sc, u[1] * sc];
      } else {
        // Incremental: the step turned; from a known place, the step to the exact turned target, so
        // rounding doesn't add up over many lines
        let d;
        if (toKnown && outPos && op.reps === undefined) {
          const n = T(op.to);
          d = [round(n[0]) - outPos[0] / sc, round(n[1]) - outPos[1] / sc];
        } else {
          const r = R(op.delta);
          d = [round(r[0]), round(r[1])];
        }
        d = d.map((v) => Math.round(v * 10 ** dec) / 10 ** dec);
        edits.X = fmtCoord(d[0], dec);
        edits.Y = fmtCoord(d[1], dec);
        const reps = op.reps || 1;
        end = outPos ? [outPos[0] + d[0] * sc * reps, outPos[1] + d[1] * sc * reps] : null;
      }
    } else if (op.kind === 'arc') {
      end = outPos;   // a full circle: back where it started
    }
    if (op.kind === 'arc' && !op.hasR && (op.hasI || op.hasJ)) {
      let ij;
      if (op.arcAbs) {
        const n = T(op.center);
        ij = [round(n[0]), round(n[1])];
      } else if (op.center && outPos) {
        // The centre where it really is, from where the rotated arc starts, so start and end stay on one circle
        const n = T(op.center);
        ij = [round(n[0] - outPos[0]), round(n[1] - outPos[1])];
      } else {
        const r = R(op.ij);
        ij = [Math.round(r[0] * 10 ** dec) / 10 ** dec, Math.round(r[1] * 10 ** dec) / 10 ** dec];
      }
      edits.I = fmtCoord(ij[0], dec);
      edits.J = fmtCoord(ij[1], dec);
    }
    outPos = end;
    out.push(Object.keys(edits).length ? editLine(a.lines[i], edits) : a.lines[i]);
  }

  // What was done, at the top: the angle since the original program, so turning it again adds up
  const total = normAngle((a.header?.angle || 0) + angle);
  const original = (a.header?.from || name).replace(/[()]/g, '');
  const after = box(pts, c, s, tx, ty);
  const u = (v) => fmtCoord(v / k, a.units === 'in' ? 3 : 2).replace(/\.$/, '');
  const area = (b) => `X${u(b.minX)} to ${u(b.maxX)}, Y${u(b.minY)} to ${u(b.maxY)}`;
  if (total !== 0) {
    out.splice(a.insertAt, 0,
      HEADER_START,
      `(Turned ${fmtAngle(total)} deg${Math.abs(total) === 180 ? '' : total > 0 ? ' counter-clockwise' : ' clockwise'} about Z, seen from above)`,
      `(Original program: ${original})`,
      `(Cut area: ${area(after)} ${a.units}, next to the same work zero)`,
      HEADER_END);
  }

  const stem = original.replace(/\.[^.\s]+$/, '');
  const ext = (/\.[^.\s]+$/.exec(original) || ['.nc'])[0];
  const outName = total === 0 ? original
    : `${stem} rotated ${fmtAngle(total)}${Math.abs(total) === 180 ? '' : total > 0 ? ' left' : ' right'}${ext}`;
  const all = box(a.all.length ? a.all : pts, c, s, tx, ty);
  const inUnits = (b) => ({ minX: b.minX / k, maxX: b.maxX / k, minY: b.minY / k, maxY: b.maxY / k });
  return {
    text: out.join(a.eol) + a.eol,
    name: outName,
    angle: total,
    units: a.units,
    before: inUnits(b0),
    after: inUnits(after),
    extents: a.zMin == null ? null : {
      min: [all.minX / k, all.minY / k, a.zMin / k],
      max: [all.maxX / k, all.maxY / k, a.zMax / k],
    },
  };
}

/**
 * rotate-worker.js runs these, so a big program doesn't freeze the page; `state` keeps the analysis between jobs.
 *   {op: 'analyse', text, name} -> {problem ('' = it can be rotated), header: {angle, from} | null}
 *   {op: 'rotate', angle, name} -> what rotateProgram returns
 *   {op: 'free'}                -> {}  (lets the analysis go)
 */
export function runRotateJob(state, job) {
  if (job.op === 'free') { state.a = null; return {}; }
  if (job.op === 'analyse') {
    state.a = null;
    const a = analyseProgram(job.text);
    state.a = a;
    return {
      problem: a.problems.length ? rotateProgram(a, 90, job.name).error : '',
      header: a.header ? { angle: a.header.angle, from: a.header.from } : null,
    };
  }
  if (job.op === 'rotate') {
    if (!state.a) return { error: 'The program is not read yet.' };
    return rotateProgram(state.a, job.angle, job.name);
  }
  return { error: `Unknown job ${job.op}` };
}
