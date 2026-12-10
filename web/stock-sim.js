// The Surfacing page's stock and its simulation, DOM-free (the page gives it a Viewer and what to show): the stock as a
// height map the bit lowers as it passes (Stock), and createSimulation(): the moves played back with seek / play / stop.

import * as THREE from 'three';

// Surfaced: two close tones, one pass in each by turns, so the passes show apart but the
// finished top still looks like one colour. The colours are style.css's --stock-* tokens (the legend's
// swatches use them too); the literals are only a fallback.
const cssColor = (name, fallback) => new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback);
const COLORS = { rough: cssColor('--stock-rough', '#8a6a48'), side: cssColor('--stock-side', '#5e4630'),
                 surfaced: [cssColor('--stock-surfaced-1', '#e0c393'), cssColor('--stock-surfaced-2', '#c9a771')] };

const GRID_POINTS = 80000;       // the stock's height map has about this many points at most

export function duration(sec) {
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
}

// ---------------------------------------------------------------- the stock, as a height map

/** The stock's top as a grid of heights that the bit lowers as it passes, with walls down to the
 *  bottom, sizeX along X and sizeY along Y from the corner X0 Y0. The rough top is drawn flat, at `top`. */
export class Stock {
  constructor(sizeX, sizeY, top, bottom) {
    const dx0 = Math.max(Math.sqrt(sizeX * sizeY / GRID_POINTS), 0.25);   // GRID_POINTS at most
    const nx = this.nx = Math.max(2, Math.round(sizeX / dx0));
    const ny = this.ny = Math.max(2, Math.round(sizeY / dx0));
    this.dx = sizeX / nx;
    this.dy = sizeY / ny;
    this.top = top;
    const n = this.n = (nx + 1) * (ny + 1);
    const idx = (i, j) => j * (nx + 1) + i;

    this.h0 = new Float32Array(n).fill(top);
    this.h = new Float32Array(this.h0);

    // Perimeter, counter-clockwise from above; each top point gets a bottom point below it
    const perim = [];
    for (let i = 0; i < nx; i++) perim.push(idx(i, 0));
    for (let j = 0; j < ny; j++) perim.push(idx(nx, j));
    for (let i = nx; i > 0; i--) perim.push(idx(i, ny));
    for (let j = ny; j > 0; j--) perim.push(idx(0, j));
    const p = perim.length;

    this.pos = new Float32Array((n + p) * 3);
    this.col = new Float32Array((n + p) * 3);
    for (let j = 0; j <= ny; j++) {
      for (let i = 0; i <= nx; i++) {
        const k = idx(i, j);
        this.pos[k * 3] = i * this.dx;
        this.pos[k * 3 + 1] = j * this.dy;
      }
    }
    perim.forEach((k, m) => {
      const b = (n + m) * 3;
      this.pos[b] = this.pos[k * 3];
      this.pos[b + 1] = this.pos[k * 3 + 1];
      this.pos[b + 2] = bottom;
      this.col.set([COLORS.side.r, COLORS.side.g, COLORS.side.b], b);
    });

    const tris = new Uint32Array(nx * ny * 6 + p * 6);
    let t = 0;
    for (let j = 0; j < ny; j++) {
      for (let i = 0; i < nx; i++) {
        const a = idx(i, j), b = idx(i + 1, j), c = idx(i + 1, j + 1), d = idx(i, j + 1);
        tris.set([a, b, c, a, c, d], t);
        t += 6;
      }
    }
    for (let m = 0; m < p; m++) {
      const q = (m + 1) % p;
      tris.set([n + m, n + q, perim[q], n + m, perim[q], perim[m]], t);
      t += 6;
    }

    const geom = new THREE.BufferGeometry();
    this.posAttr = new THREE.BufferAttribute(this.pos, 3);
    this.colAttr = new THREE.BufferAttribute(this.col, 3);
    geom.setAttribute('position', this.posAttr);
    geom.setAttribute('color', this.colAttr);
    geom.setIndex(new THREE.BufferAttribute(tris, 1));
    this.mesh = new THREE.Mesh(geom, new THREE.MeshStandardMaterial({
      vertexColors: true, flatShading: true, roughness: 0.9, metalness: 0, side: THREE.DoubleSide,
      transparent: true, opacity: 0.88 }));
    this.mesh.frustumCulled = false;
    this.lo = Infinity; this.hi = -1; this.full = true;   // the points changed since the last upload
    this.reset();
  }

  reset() {
    this.h.set(this.h0);
    const { rough } = COLORS;
    for (let k = 0; k < this.n; k++) {
      this.pos[k * 3 + 2] = this.h0[k];
      this.col[k * 3] = rough.r; this.col[k * 3 + 1] = rough.g; this.col[k * 3 + 2] = rough.b;
    }
    this.dirty = true;
    this.full = true;   // everything changed: no partial upload
  }

  /** The bit (radius r, flat bottom) moving from a to b in a pass: everything under it drops to
   *  its height, in that pass's tone. */
  cut(a, b, r, pass = 1) {
    const z = Math.min(a[2], b[2]);
    if (z >= this.top) return;
    const i0 = Math.max(0, Math.ceil((Math.min(a[0], b[0]) - r) / this.dx));
    const i1 = Math.min(this.nx, Math.floor((Math.max(a[0], b[0]) + r) / this.dx));
    const j0 = Math.max(0, Math.ceil((Math.min(a[1], b[1]) - r) / this.dy));
    const j1 = Math.min(this.ny, Math.floor((Math.max(a[1], b[1]) + r) / this.dy));
    if (i0 > i1 || j0 > j1) return;
    const ex = b[0] - a[0], ey = b[1] - a[1];
    const len2 = ex * ex + ey * ey, r2 = r * r;
    const surfaced = COLORS.surfaced[(Math.max(pass, 1) - 1) % 2];
    for (let j = j0; j <= j1; j++) {
      const y = j * this.dy;
      for (let i = i0; i <= i1; i++) {
        const k = j * (this.nx + 1) + i;
        if (this.h[k] <= z) continue;
        const x = i * this.dx;
        let t = len2 ? ((x - a[0]) * ex + (y - a[1]) * ey) / len2 : 0;
        t = t < 0 ? 0 : t > 1 ? 1 : t;
        const qx = a[0] + t * ex - x, qy = a[1] + t * ey - y;
        if (qx * qx + qy * qy > r2) continue;
        this.h[k] = z;
        this.pos[k * 3 + 2] = z;
        this.col[k * 3] = surfaced.r; this.col[k * 3 + 1] = surfaced.g; this.col[k * 3 + 2] = surfaced.b;
        this.dirty = true;
        if (k < this.lo) this.lo = k;
        if (k > this.hi) this.hi = k;
      }
    }
  }

  /** Send the changes to the GPU; true if there were any. */
  commit() {
    if (!this.dirty) return false;
    this.dirty = false;
    // Only the points the bit changed go to the GPU (a rise from the first to the last one touched);
    // after a reset, or on the first upload, everything does
    for (const a of [this.posAttr, this.colAttr]) {
      a.clearUpdateRanges();
      if (!this.full && this.hi >= this.lo) a.addUpdateRange(this.lo * 3, (this.hi - this.lo + 1) * 3);
      a.needsUpdate = true;
    }
    this.full = false;
    this.lo = Infinity;
    this.hi = -1;
    return true;
  }

  dispose() {
    this.mesh.geometry.dispose();
    this.mesh.material.dispose();
  }
}

/** The 3D stock and the simulation of the cut, apart from the form and the page's buttons. `hooks` is what the page
 *  shows: {time(label, permille), playing(on), speed()}: the time text and the slider's place (0..1000), the Play /
 *  Pause button, and the playback speed now. */
export function createSimulation(viewer, hooks) {
  let heightMap = null;
  let stockKey = '';
  const sim = { segs: [], total: 0, t: 0, applied: 0, playing: false, last: 0, r: 0 };

  /** The stock drawn on the bed: sizeX by sizeY, from `bottom` up to `top`; the same one is kept while they stay. */
  function showStock(sizeX, sizeY, top, bottom) {
    const key = [sizeX, sizeY, top, bottom].join('|');
    if (key === stockKey) return;
    stockKey = key;
    if (heightMap) {
      viewer.scene.remove(heightMap.mesh);
      heightMap.dispose();
    }
    heightMap = new Stock(sizeX, sizeY, top, bottom);
    viewer.scene.add(heightMap.mesh);
    viewer.dirty = true;
  }

  /** The program's moves (planSurfacing's result) to play, with a bit of diameter `toolD`; back at 0:00. */
  function load(result, toolD) {
    const segs = [];
    let prev = result.info.start;
    for (const m of result.moves) {
      const b = [m.x, m.y, m.z];
      segs.push({ a: prev, b, t0: m.t0, t1: m.t1, pass: m.pass });
      prev = b;
    }
    Object.assign(sim, { segs, total: result.info.time, passes: result.info.passes, r: toolD / 2, start: result.info.start });
    stop();
    seek(0);
  }

  function segAt(t) {
    const s = sim.segs;
    let lo = 0, hi = s.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (s[mid].t1 < t) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  function pointIn(seg, t) {
    const d = seg.t1 - seg.t0;
    const f = d > 0 ? Math.min(1, Math.max(0, (t - seg.t0) / d)) : 1;
    return [0, 1, 2].map((k) => seg.a[k] + (seg.b[k] - seg.a[k]) * f);
  }

  /** Cut the stock along the path from time t0 to t1. */
  function cutBetween(t0, t1) {
    if (!heightMap || !sim.segs.length || t1 <= t0) return;
    for (let i = segAt(t0); i < sim.segs.length && sim.segs[i].t0 < t1; i++) {
      const seg = sim.segs[i];
      heightMap.cut(pointIn(seg, Math.max(t0, seg.t0)), pointIn(seg, Math.min(t1, seg.t1)), sim.r, seg.pass);
    }
  }

  function seek(t) {
    t = Math.min(Math.max(t, 0), sim.total);
    if (t < sim.applied) {   // going back: start again from the rough stock
      heightMap?.reset();
      sim.applied = 0;
    }
    cutBetween(sim.applied, t);
    sim.applied = sim.t = t;
    heightMap?.commit();
    const pos = sim.segs.length ? pointIn(sim.segs[segAt(t)], t) : sim.start || [0, 0, 0];
    viewer.setToolPosition(pos[0], pos[1], pos[2], false);
    viewer.dirty = true;
    const pass = sim.segs.length ? sim.segs[segAt(t)].pass : 0;
    hooks.time(`${pass ? `pass ${pass}/${sim.passes} · ` : ''}${duration(t)} / ${duration(sim.total)}`, sim.total ? Math.round(t / sim.total * 1000) : 0);
  }

  function frame(now) {
    if (!sim.playing) return;
    const dt = Math.min((now - sim.last) / 1000, 0.1);
    sim.last = now;
    seek(sim.t + dt * hooks.speed());
    if (sim.t >= sim.total) { stop(); return; }
    requestAnimationFrame(frame);
  }

  function play() {
    if (!sim.segs.length) return;
    if (sim.t >= sim.total) seek(0);
    sim.playing = true;
    sim.last = performance.now();
    hooks.playing(true);
    requestAnimationFrame(frame);
  }

  function stop() {
    sim.playing = false;
    hooks.playing(false);
  }

  return {
    showStock, load, seek, play, stop,
    toggle: () => (sim.playing ? stop() : play()),
    seekEnd: () => seek(sim.total),
    seekFraction: (f) => seek(f * sim.total),   // f: 0..1, the slider's place
  };
}
