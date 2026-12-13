// Trace outline: the outer edge of everything a program cuts, and a short program that follows it in the
// air, spindle off, so the machine shows where the job will cut before the stock is touched (is the
// leftover sheet big enough, does the part miss the screws and clamps).
//
//   analyseCut(text, opts)     slow (outline-worker.js runs it): the area the bits sweep, from every feed move
//                              and the diameter of the bit at that line, on a grid. What it encloses (the parts
//                              themselves, their pockets and holes) is filled in, and every cell gets its signed
//                              distance to the edge of that area.
//   outlineLoops(cut, opts)    quick: the closed loops the centre of a bit follows so that its edge runs along
//                              that edge, plus a margin: one per separate part, one hull around them all, or a box.
//   outlineGcode(trace, opts)  the program that follows them (the curves as arcs, smoothed: see fitPath).
//
// Lengths are in the program's units (mm, or inches after G20) unless a name ends in Mm.
// Accuracy: about a grid cell (shown in the dialog; 0.2 mm for most jobs, up to about 0.4 mm for a full sheet).

import { parseTools, walkGcode } from './gcode.js';

const MAX_CELLS = 4e6;            // grid cells at most: about 16 MB per field
const MIN_CELL_MM = 0.2;          // finer than this adds nothing for a trace
export const MAX_MARGIN_MM = 20;  // the grid has this much room around the cut, so a margin can't be larger
const BIG = 1e20;                 // "no feature here" for the distance transform
const SLOT_KEEP = 1.5;            // cells: how far outside a slot's centre line the trace stays at least (outlineLoops)
const SMOOTH_PASSES = 3;          // averaging passes over the traced edge (smoothLoop)
const ARC_MAX_R_MM = 500;         // a flatter curve is followed with lines
const ARC_MIN_SWEEP = 0.25;       // radians (about 15°): a shorter "arc" is a straight stretch with a wobble
const ARC_TOL = 0.5;              // arcs fit closer than lines (of tol), so they meet the straight stretches in line

/**
 * The area a program cuts, seen from above.
 *
 * @param {string} text the program
 * @param {{cam?: string, fallbackDMm?: number}} opts cam: whose tool comments to read (as Settings → Tool);
 *   fallbackDMm: the bit's diameter where the program doesn't say (TNG's tool, or a guess)
 * @returns {null | {
 *   W: number, H: number, cell: number, x0: number, y0: number,  grid: cell (i, j) is centred on x0 + i·cell, y0 + j·cell
 *   sd: Float32Array,      signed distance to the edge of the filled area (negative inside), program units
 *   area: Uint8Array,      0 outside, 1 enclosed but not cut (the parts), 2 swept by a bit
 *   inches: boolean, cutTop: number, cutLow: number, safeZ: number,
 *   bounds: {min: number[], max: number[]},   of the swept area (bit included)
 *   tools: Array<{t: number|null, d: number, known: boolean}>,
 *   edgeD: number,         diameter of the bit that cuts most of the outer edge
 *   wcs: string, moves: number}}
 *   null when the program has no feed move.
 */
export function analyseCut(text, opts = {}) {
  const lines = text.split(/\r?\n/);
  const { tools, changes } = parseTools(lines, opts.cam || 'fusion');

  // ---- 1. Walk the program: the feed moves (x, y, which bit), its heights, its setup words
  let xy = new Float64Array(1 << 17);
  let grp = new Uint8Array(1 << 16);     // group (bit) of the point
  let brk = new Uint8Array(1 << 16);     // 1: the point starts a run (no segment from the point before)
  let n = 0;
  let lx = NaN, ly = NaN, lg = -1;
  const groupOf = new Map();             // tool number (or null: before any T) -> group index
  const groupTool = [];
  let ci = 0;
  let tool = changes.length ? changes[0][1] : null;   // before the first T: the bit it's about to use
  let g = -1;
  let safeZ = -Infinity, cutTop = -Infinity, cutLow = Infinity, moves = 0;

  const push = (x, y, start) => {
    if (n === grp.length) {
      const a = new Float64Array(xy.length * 2); a.set(xy); xy = a;
      const b = new Uint8Array(grp.length * 2); b.set(grp); grp = b;
      const c = new Uint8Array(brk.length * 2); c.set(brk); brk = c;
    }
    xy[2 * n] = x; xy[2 * n + 1] = y;
    grp[n] = g;
    brk[n++] = start ? 1 : 0;
    lx = x; ly = y; lg = g;
  };

  const inches = walkGcode(lines, (a, b, rapid, row) => {
    if (a[2] > safeZ) safeZ = a[2];
    if (b[2] > safeZ) safeZ = b[2];
    if (rapid) return;
    while (ci < changes.length && changes[ci][0] <= row + 1) tool = changes[ci++][1];
    if (!groupOf.has(tool)) {
      if (groupOf.size >= 255) throw new Error('too many tools');
      groupOf.set(tool, groupOf.size);
      groupTool.push(tool);
    }
    g = groupOf.get(tool);
    moves++;
    if (a[0] !== b[0] || a[1] !== b[1]) {
      cutTop = Math.max(cutTop, a[2], b[2]);
      cutLow = Math.min(cutLow, a[2], b[2]);
    }
    if (a[0] !== lx || a[1] !== ly || g !== lg) push(a[0], a[1], true);   // a new run
    if (b[0] !== lx || b[1] !== ly) push(b[0], b[1], false);
  });
  if (!n) return null;
  if (cutTop === -Infinity) { cutTop = safeZ; cutLow = safeZ; }   // plunges only (drilling)

  const unit = inches ? 1 / 25.4 : 1;
  const fallbackD = (opts.fallbackDMm > 0 ? opts.fallbackDMm : 6) * unit;
  const groupD = groupTool.map((t) => (t != null && tools[t]?.d > 0 ? tools[t].d : fallbackD));
  const maxR = Math.max(...groupD) / 2;

  // ---- 2. The grid: the swept area, with room for the largest margin around it
  const min = [Infinity, Infinity], max = [-Infinity, -Infinity];
  for (let k = 0; k < n; k++) {
    const x = xy[2 * k], y = xy[2 * k + 1];
    if (x < min[0]) min[0] = x;
    if (x > max[0]) max[0] = x;
    if (y < min[1]) min[1] = y;
    if (y > max[1]) max[1] = y;
  }
  const pad = maxR + MAX_MARGIN_MM * unit;
  const spanX = max[0] - min[0] + 2 * pad, spanY = max[1] - min[1] + 2 * pad;
  const cell = Math.max(MIN_CELL_MM * unit, Math.sqrt((spanX * spanY) / MAX_CELLS), Math.max(spanX, spanY) / 8000);
  const x0 = min[0] - pad - 3 * cell, y0 = min[1] - pad - 3 * cell;
  const W = Math.ceil((spanX + 6 * cell) / cell) + 1, H = Math.ceil((spanY + 6 * cell) / cell) + 1;
  const N = W * H;

  // ---- 3. Each bit's lines on the grid, widened to the bit (distance transform)
  // Bits of one diameter share a pass, and a pass only covers the box around its lines plus the bit's radius:
  // no cell further away can be swept. The box borrows the memory of `field`, which isn't used until step 5.
  const classD = [];                 // the distinct diameters, in order of first use
  const classOf = groupD.map((d) => {
    let c = classD.indexOf(d);
    if (c < 0) { c = classD.length; classD.push(d); }
    return c;
  });
  const field = new Float32Array(N);
  const area = new Uint8Array(N);
  let owner = new Uint8Array(N);     // which diameter swept a cell first (+1): who cuts the outer edge
  for (let dc = 0; dc < classD.length; dc++) {
    const rc = classD[dc] / 2 / cell;
    const r2 = rc * rc + 0.25;
    const pad = Math.ceil(rc) + 2;
    let imin = Infinity, imax = -Infinity, jmin = Infinity, jmax = -Infinity;
    for (let k = 0; k < n; k++) {
      if (classOf[grp[k]] !== dc) continue;
      const i = Math.round((xy[2 * k] - x0) / cell), j = Math.round((xy[2 * k + 1] - y0) / cell);
      if (i < imin) imin = i;
      if (i > imax) imax = i;
      if (j < jmin) jmin = j;
      if (j > jmax) jmax = j;
    }
    if (imin === Infinity) continue;
    const ilo = Math.max(0, imin - pad), jlo = Math.max(0, jmin - pad);
    const w = Math.min(W - 1, imax + pad) - ilo + 1, h = Math.min(H - 1, jmax + pad) - jlo + 1;
    const box = field.subarray(0, w * h);
    box.fill(BIG);
    for (let k = 0; k < n; k++) {
      if (classOf[grp[k]] !== dc) continue;
      const p = brk[k] ? k : k - 1;   // a run's first point alone (a plunge has nothing else), then segments
      markSegment(box, w, x0, y0, cell, ilo, jlo, xy[2 * p], xy[2 * p + 1], xy[2 * k], xy[2 * k + 1]);
    }
    edt(box, w, h);
    for (let j = 0; j < h; j++) {
      for (let i = 0; i < w; i++) {
        if (box[j * w + i] > r2) continue;
        const c = (jlo + j) * W + ilo + i;
        area[c] = 2;
        if (!owner[c]) owner[c] = dc + 1;
      }
    }
  }

  // ---- 4. Fill what the swept area encloses: flood the outside from the border
  const queue = new Int32Array(N);
  const outside = new Uint8Array(N);
  let qh = 0, qt = 0;
  const seed = (i) => { if (!area[i] && !outside[i]) { outside[i] = 1; queue[qt++] = i; } };
  for (let i = 0; i < W; i++) { seed(i); seed(N - W + i); }
  for (let j = 0; j < H; j++) { seed(j * W); seed(j * W + W - 1); }
  while (qh < qt) {
    const i = queue[qh++];
    const x = i % W;
    if (x > 0) seed(i - 1);
    if (x < W - 1) seed(i + 1);
    if (i >= W) seed(i - W);
    if (i < N - W) seed(i + W);
  }
  for (let i = 0; i < N; i++) if (!area[i] && !outside[i]) area[i] = 1;

  // Which bit cuts the outer edge: the one owning most cells next to the outside
  const edgeCount = new Array(classD.length).fill(0);
  for (let i = W; i < N - W; i++) {
    if (area[i] !== 2) continue;
    if (outside[i - 1] || outside[i + 1] || outside[i - W] || outside[i + W]) edgeCount[owner[i] - 1]++;
  }
  const edgeClass = edgeCount.indexOf(Math.max(...edgeCount));
  owner = null;

  // ---- 5. Signed distance to the edge of the filled area (cell centres; the edge lies halfway between)
  const inside = new Float32Array(queue.buffer);   // the flood fill's queue is done with
  for (let i = 0; i < N; i++) {
    field[i] = outside[i] ? BIG : 0;   // distance to the nearest filled cell, for the outside
    inside[i] = outside[i] ? 0 : BIG;  // distance to the nearest outside cell, for the inside
  }
  edt(field, W, H);
  edt(inside, W, H);
  for (let i = 0; i < N; i++) {
    field[i] = (outside[i] ? Math.sqrt(field[i]) - 0.5 : 0.5 - Math.sqrt(inside[i])) * cell;
  }

  // The swept area's extents
  const bmin = [Infinity, Infinity], bmax = [-Infinity, -Infinity];
  for (let j = 0; j < H; j++) {
    for (let i = 0; i < W; i++) {
      if (area[j * W + i] !== 2) continue;
      const x = x0 + i * cell, y = y0 + j * cell;
      if (x < bmin[0]) bmin[0] = x;
      if (x > bmax[0]) bmax[0] = x;
      if (y < bmin[1]) bmin[1] = y;
      if (y > bmax[1]) bmax[1] = y;
    }
  }

  return {
    W, H, cell, x0, y0, sd: field, area, inches, cutTop, cutLow, safeZ, moves,
    bounds: { min: bmin, max: bmax },
    tools: groupTool.map((t, i) => ({ t, d: groupD[i], known: t != null && tools[t]?.d > 0 })),
    edgeD: classD[Math.max(0, edgeClass)],
    ...setupWords(lines),
  };
}

/** The coordinate system (G54...) the program sets first, to set it too: the trace's X and Y are the job's. */
function setupWords(lines) {
  for (const raw of lines) {
    const line = raw.replace(/\([^)]*\)/g, ' ').replace(/;.*$/, '').toUpperCase();
    const m = /G\s*0*(5[4-9](?:\.\d)?)(?![\d.])/.exec(line);
    if (m) return { wcs: 'G' + m[1] };
  }
  return { wcs: '' };
}

/** Mark the cells a segment passes through (zero: a feature) in half-cell steps; the grid starts at cell (ilo, jlo). */
function markSegment(field, W, x0, y0, cell, ilo, jlo, ax, ay, bx, by) {
  const fx0 = (ax - x0) / cell - ilo, fy0 = (ay - y0) / cell - jlo;
  const dx = (bx - ax) / cell, dy = (by - ay) / cell;
  const steps = Math.ceil(Math.max(Math.abs(dx), Math.abs(dy)) * 2);
  for (let s = 0; s <= steps; s++) {
    const t = steps ? s / steps : 0;
    field[Math.round(fy0 + dy * t) * W + Math.round(fx0 + dx * t)] = 0;
  }
}

/**
 * Squared Euclidean distance transform, in place: each cell gets the squared distance (in cells) to the
 * nearest cell holding 0. Felzenszwalb & Huttenlocher: one pass down the columns, one along the rows.
 */
function edt(grid, W, H) {
  const len = Math.max(W, H);
  const f = new Float64Array(len), d = new Float64Array(len), v = new Int32Array(len), z = new Float64Array(len + 1);
  for (let x = 0; x < W; x++) {
    for (let y = 0; y < H; y++) f[y] = grid[y * W + x];
    edt1d(f, H, d, v, z);
    for (let y = 0; y < H; y++) grid[y * W + x] = d[y];
  }
  for (let y = 0; y < H; y++) {
    const o = y * W;
    for (let x = 0; x < W; x++) f[x] = grid[o + x];
    edt1d(f, W, d, v, z);
    for (let x = 0; x < W; x++) grid[o + x] = d[x];
  }
}

function edt1d(f, n, d, v, z) {
  let k = 0;
  v[0] = 0;
  z[0] = -Infinity;
  z[1] = Infinity;
  for (let q = 1; q < n; q++) {
    const fq = f[q] + q * q;
    let s;
    for (;;) {   // z[0] is -Infinity, so this stops at k = 0 at the latest
      const p = v[k];
      s = (fq - (f[p] + p * p)) / (2 * (q - p));
      if (s > z[k]) break;
      k--;
    }
    k++;
    v[k] = q;
    z[k] = s;
    z[k + 1] = Infinity;
  }
  k = 0;
  for (let q = 0; q < n; q++) {
    while (z[k + 1] < q) k++;
    const p = v[k];
    d[q] = (q - p) * (q - p) + f[p];
  }
}

// ---------------------------------------------------------------- the loops

/**
 * The loops the bit's centre follows.
 *
 * @param cut what analyseCut returned
 * @param {{traceD: number, margin: number, shape: 'outline'|'hull'|'box'}} opts traceD: diameter of the bit
 *   whose edge follows the cut's edge (0: its centre does); margin: that much further out
 * @returns {{loops: number[][][], parts: number, length: number, bounds: {min: number[], max: number[]} | null}}
 *   loops: closed ([x, y] points, the first not repeated at the end), counter-clockwise, in the order to
 *   follow them; parts: separate areas found (the outline's loops, before a hull or box joins them)
 */
export function outlineLoops(cut, { traceD = 0, margin = 0, shape = 'outline' } = {}) {
  const unit = cut.inches ? 1 / 25.4 : 1;
  // Inside the cut's edge by the bit's radius, a slot cut by a bit of that size narrows to its centre line, which has
  // no area: the trace would lose it (a job of single slots kept only what they enclose). So the trace stays a
  // little outside that line: within about a cell and a half of where the bit's edge would touch the slot's.
  const minR = Math.min(...cut.tools.map((t) => t.d)) / 2;
  const iso = Math.max(Math.min(margin, MAX_MARGIN_MM * unit) - Math.max(0, traceD) / 2, -minR + SLOT_KEEP * cut.cell);
  let dense = contours(cut, iso);
  const minArea = 4 * cut.cell * cut.cell;
  dense = dense.filter((l) => loopArea(l) > minArea);   // outer edges only (holes run the other way), no specks
  const parts = dense.length;
  const tol = Math.max(cut.cell, 0.1 * unit);   // the grid's steps smoothed away; still within about a cell
  dense = dense.map((l) => smoothLoop(l, SMOOTH_PASSES));
  if (dense.length && shape === 'hull') {
    dense = [convexHull(dense.flat())];
  } else if (dense.length && shape === 'box') {
    const b = boundsOf(dense);
    dense = [[[b.min[0], b.min[1]], [b.max[0], b.min[1]], [b.max[0], b.max[1]], [b.min[0], b.max[1]]]];
  }
  dense = orderLoops(dense);
  // `loops` are drawn; `paths` are what the program follows: the same edge, its curves as arcs (G2/G3), which the
  // machine runs at an even speed where hundreds of short lines at small angles make it slow down at each one.
  let loops = [], paths = [];
  for (const l of dense) {
    const s = simplifyLoop(l, tol);
    if (s.length < 3) continue;
    loops.push(s);
    paths.push(fitPath(l, tol, ARC_MAX_R_MM * unit));
  }
  let length = 0;
  for (const l of loops) for (let i = 0; i < l.length; i++) {
    const a = l[i], b = l[(i + 1) % l.length];
    length += Math.hypot(b[0] - a[0], b[1] - a[1]);
  }
  return { loops, paths, parts, length, bounds: loops.length ? boundsOf(loops) : null };
}

/** A closed loop with the grid's staircase averaged away: each pass moves every point a quarter of the way to
 *  the middle of its neighbours. Points lie a cell or less apart, so a curve moves inwards by far less than a cell. */
function smoothLoop(l, passes) {
  if (l.length < 5) return l;
  let a = l;
  for (let p = 0; p < passes; p++) {
    const n = a.length;
    a = a.map((q, i) => {
      const b = a[(i + n - 1) % n], c = a[(i + 1) % n];
      return [(b[0] + 2 * q[0] + c[0]) / 4, (b[1] + 2 * q[1] + c[1]) / 4];
    });
  }
  return a;
}

/**
 * A closed loop as lines and arcs, within `tol` of its points: from each point the longest arc that fits is taken
 * (if it turns far enough to be a curve and not a straight stretch), else the point joins a straight run, which is
 * simplified to as few lines as stay within `tol`.
 *
 * @returns {{start: number[], segs: Array<{to: number[], c?: number[], ccw?: boolean}>}} back to `start` at the end;
 *   a segment with `c` is an arc around that centre (counter-clockwise if `ccw`), else a line
 */
function fitPath(l, tol, rMax) {
  const P = l.concat([l[0]]);
  const n = l.length;
  const segs = [];
  let run = [P[0]];
  const flush = () => {
    if (run.length > 1) for (const q of dp(run, tol).slice(1)) segs.push({ to: q });
  };
  let i = 0;
  while (i < n) {
    const arc = n >= 8 ? longestArc(P, i, tol * ARC_TOL, rMax) : null;
    if (arc && arc.sweep >= ARC_MIN_SWEEP) {
      flush();
      segs.push({ to: P[arc.j], c: arc.c, ccw: arc.ccw });
      i = arc.j;
      run = [P[i]];
    } else {
      run.push(P[++i]);
    }
  }
  flush();
  return { start: P[0], segs };
}

/** The longest arc from P[i] that stays within `tol` of every point it passes (at least 5 points), or null.
 *  Grows the span by doubling, then narrows down where the fit is lost. */
function longestArc(P, i, tol, rMax) {
  const last = P.length - 1;
  if (i + 4 > last) return null;
  let good = arcThrough(P, i, i + 4, tol, rMax);
  if (!good) return null;
  let bad = 0;
  for (let step = 8; ; step *= 2) {
    const j = Math.min(i + step, last);
    const a = arcThrough(P, i, j, tol, rMax);
    if (!a) { bad = j; break; }
    good = a;
    if (j === last) return good;
  }
  while (bad - good.j > 1) {
    const m = (good.j + bad) >> 1;
    const a = arcThrough(P, i, m, tol, rMax);
    if (a) good = a; else bad = m;
  }
  return good;
}

/** The arc from P[i] to P[j] through the point halfway, if every point between lies within `tol` of it, in order
 *  along it, and it is neither nearly straight (radius over rMax) nor nearly a full circle. */
function arcThrough(P, i, j, tol, rMax) {
  const A = P[i], B = P[(i + j) >> 1], C = P[j];
  const d = 2 * (A[0] * (B[1] - C[1]) + B[0] * (C[1] - A[1]) + C[0] * (A[1] - B[1]));
  if (Math.abs(d) < 1e-12) return null;
  const a2 = A[0] * A[0] + A[1] * A[1], b2 = B[0] * B[0] + B[1] * B[1], c2 = C[0] * C[0] + C[1] * C[1];
  const cx = (a2 * (B[1] - C[1]) + b2 * (C[1] - A[1]) + c2 * (A[1] - B[1])) / d;
  const cy = (a2 * (C[0] - B[0]) + b2 * (A[0] - C[0]) + c2 * (B[0] - A[0])) / d;
  const r = Math.hypot(A[0] - cx, A[1] - cy);
  if (!(r <= rMax)) return null;
  const ccw = d > 0;
  const back = -tol / r;   // a point may fall back this far (in radians) on a noisy edge
  let sweep = 0;
  for (let k = i + 1; k <= j; k++) {
    const px = P[k][0] - cx, py = P[k][1] - cy;
    if (Math.abs(Math.hypot(px, py) - r) > tol) return null;
    const qx = P[k - 1][0] - cx, qy = P[k - 1][1] - cy;
    const step = Math.atan2(qx * py - qy * px, qx * px + qy * py) * (ccw ? 1 : -1);
    if (step < back) return null;
    sweep += step;
  }
  if (sweep > 1.9 * Math.PI) return null;
  return { j, c: [cx, cy], ccw, sweep };
}

/** Marching squares on sd - iso (inside where < 0): closed loops, inside on the left. */
function contours(cut, iso) {
  const { W, H, cell, x0, y0, sd } = cut;
  const val = (i, j) => sd[j * W + i] - iso;
  // Edge ids: 2·(j·W + i) the edge from corner (i, j) to (i+1, j); +1 the one from (i, j) to (i, j+1)
  const point = (id) => {
    const k = id >> 1, i = k % W, j = (k - i) / W;
    const a = val(i, j);
    if (id & 1) {
      const b = val(i, j + 1);
      return [x0 + i * cell, y0 + (j + a / (a - b)) * cell];
    }
    const b = val(i + 1, j);
    return [x0 + (i + a / (a - b)) * cell, y0 + j * cell];
  };
  const from = [], to = [];
  const startAt = new Map();
  const seg = (a, b) => { startAt.set(a, from.length); from.push(a); to.push(b); };
  for (let j = 0; j < H - 1; j++) {
    for (let i = 0; i < W - 1; i++) {
      const va = val(i, j), vb = val(i + 1, j), vc = val(i + 1, j + 1), vd = val(i, j + 1);
      const c = (va < 0 ? 1 : 0) | (vb < 0 ? 2 : 0) | (vc < 0 ? 4 : 0) | (vd < 0 ? 8 : 0);
      if (c === 0 || c === 15) continue;
      const e0 = 2 * (j * W + i), e1 = 2 * (j * W + i + 1) + 1, e2 = 2 * ((j + 1) * W + i), e3 = e0 + 1;
      switch (c) {
        case 1: seg(e0, e3); break;
        case 2: seg(e1, e0); break;
        case 3: seg(e1, e3); break;
        case 4: seg(e2, e1); break;
        case 6: seg(e2, e0); break;
        case 7: seg(e2, e3); break;
        case 8: seg(e3, e2); break;
        case 9: seg(e0, e2); break;
        case 11: seg(e1, e2); break;
        case 12: seg(e3, e1); break;
        case 13: seg(e0, e1); break;
        case 14: seg(e3, e0); break;
        case 5:
          if (va + vb + vc + vd < 0) { seg(e0, e1); seg(e2, e3); } else { seg(e0, e3); seg(e2, e1); }
          break;
        case 10:
          if (va + vb + vc + vd < 0) { seg(e3, e0); seg(e1, e2); } else { seg(e1, e0); seg(e3, e2); }
          break;
      }
    }
  }
  const used = new Uint8Array(from.length);
  const loops = [];
  for (let s = 0; s < from.length; s++) {
    if (used[s]) continue;
    const loop = [];
    let c = s;
    while (c !== undefined && !used[c]) {
      used[c] = 1;
      loop.push(point(from[c]));
      c = startAt.get(to[c]);
    }
    if (loop.length >= 3) loops.push(loop);
  }
  return loops;
}

/** Signed area: positive for a counter-clockwise loop. */
function loopArea(l) {
  let a = 0;
  for (let i = 0, j = l.length - 1; i < l.length; j = i++) a += l[j][0] * l[i][1] - l[i][0] * l[j][1];
  return a / 2;
}

/** Douglas-Peucker on a closed loop: split at the point farthest from the first, simplify both halves. */
function simplifyLoop(l, tol) {
  if (l.length < 8) return l;
  let far = 0, best = -1;
  for (let i = 1; i < l.length; i++) {
    const d = (l[i][0] - l[0][0]) ** 2 + (l[i][1] - l[0][1]) ** 2;
    if (d > best) { best = d; far = i; }
  }
  const a = dp(l.slice(0, far + 1), tol), b = dp(l.slice(far).concat([l[0]]), tol);
  return a.slice(0, -1).concat(b.slice(0, -1));
}

function dp(pts, tol) {
  const keep = new Uint8Array(pts.length);
  keep[0] = keep[pts.length - 1] = 1;
  const stack = [[0, pts.length - 1]];
  const tol2 = tol * tol;
  while (stack.length) {
    const [s, e] = stack.pop();
    const [ax, ay] = pts[s], [bx, by] = pts[e];
    const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy;
    let worst = -1, worstD = tol2;
    for (let k = s + 1; k < e; k++) {
      const px = pts[k][0] - ax, py = pts[k][1] - ay;
      let t = len2 ? (px * dx + py * dy) / len2 : 0;
      t = t < 0 ? 0 : t > 1 ? 1 : t;
      const d = (px - t * dx) ** 2 + (py - t * dy) ** 2;
      if (d > worstD) { worstD = d; worst = k; }
    }
    if (worst >= 0) {
      keep[worst] = 1;
      stack.push([s, worst], [worst, e]);
    }
  }
  return pts.filter((_, i) => keep[i]);
}

/** Andrew's monotone chain: the convex hull, counter-clockwise. */
function convexHull(pts) {
  const p = pts.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [], upper = [];
  for (const q of p) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], q) <= 0) lower.pop();
    lower.push(q);
  }
  for (let i = p.length - 1; i >= 0; i--) {
    const q = p[i];
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], q) <= 0) upper.pop();
    upper.push(q);
  }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}

function boundsOf(loops) {
  const min = [Infinity, Infinity], max = [-Infinity, -Infinity];
  for (const l of loops) for (const [x, y] of l) {
    if (x < min[0]) min[0] = x;
    if (x > max[0]) max[0] = x;
    if (y < min[1]) min[1] = y;
    if (y > max[1]) max[1] = y;
  }
  return { min, max };
}

/** Nearest loop next, each starting at its point nearest to where the last one ended (from the origin). */
function orderLoops(loops) {
  const left = loops.slice(), out = [];
  let at = [0, 0];
  while (left.length) {
    let bi = 0, bk = 0, bd = Infinity;
    left.forEach((l, i) => l.forEach((p, k) => {
      const d = (p[0] - at[0]) ** 2 + (p[1] - at[1]) ** 2;
      if (d < bd) { bd = d; bi = i; bk = k; }
    }));
    const l = left.splice(bi, 1)[0];
    const r = l.slice(bk).concat(l.slice(0, bk));
    out.push(r);
    at = r[0];
  }
  return out;
}

// ---------------------------------------------------------------- the program

/**
 * The trace program: XY only, at the height the machine is at when it starts (no Z word at all, and no tool
 * length offset, which could move Z). Every move is a feed move, also to the first loop and between loops:
 * nothing rushes across the stock at that height. No spindle, no tool change.
 *
 * @param {{loops: number[][][], paths?: object[]}} trace what outlineLoops returned (its paths, else its loops as lines)
 * @param {{name: string, feed: number, inches: boolean, wcs?: string, about?: string[]}} o about: comment lines
 */
export function outlineGcode(trace, o) {
  const dec = o.inches ? 4 : 3;
  const f = (v) => {
    const s = (Math.abs(v) < 0.5 * 10 ** -dec ? 0 : v).toFixed(dec).replace(/\.?0+$/, '');
    return s === '-0' ? '0' : s;
  };
  const clean = (t) => String(t).replace(/[()]/g, '').replace(/[\r\n]+/g, ' ');
  const out = [
    // A banner, for TNG's G-code view on the machine's screen: this is the trace, not the job
    '(################################################)',
    '(###                                          ###)',
    '(###     OUTLINE TRACE  -  NOT THE JOB        ###)',
    '(###     spindle off, XY only, no Z moves     ###)',
    '(###                                          ###)',
    '(################################################)',
    `(Trace outline of ${clean(o.name)})`,
    '(Not a cutting program: it follows the outer edge of the cut in XY, spindle off. No Z moves:)',
    '(it stays at the height the machine is at when started - set that height before you start it.)',
    ...(o.about || []).map((t) => `(${clean(t)})`),
    'G90 G94 G17',
    o.inches ? 'G20' : 'G21',
  ];
  if (o.wcs) out.push(o.wcs);
  out.push('M5', `F${f(o.feed)}`);
  // Arcs: I and J from the start as written (rounded), so start and end lie on the same circle for the controller
  const paths = trace.paths || trace.loops.map((l) => ({ start: l[0], segs: l.slice(1).concat([l[0]]).map((to) => ({ to })) }));
  paths.forEach((p, i) => {
    if (paths.length > 1) out.push(`(Part ${i + 1} of ${paths.length})`);
    let at = [+f(p.start[0]), +f(p.start[1])];
    let mode = 'G1';
    out.push(`G1 X${f(at[0])} Y${f(at[1])}`);
    for (const s of p.segs) {
      const to = [+f(s.to[0]), +f(s.to[1])];
      if (to[0] === at[0] && to[1] === at[1]) continue;   // nothing to move (and an arc to its start is a full circle)
      const g = s.c ? (s.ccw ? 'G3' : 'G2') : 'G1';
      const xy = `X${f(to[0])} Y${f(to[1])}`;
      if (s.c) out.push(`${g} ${xy} I${f(s.c[0] - at[0])} J${f(s.c[1] - at[1])}`);
      else out.push(g === mode ? xy : `G1 ${xy}`);
      mode = g;
      at = to;
    }
  });
  out.push('M30', '');
  return out.join('\n');
}
