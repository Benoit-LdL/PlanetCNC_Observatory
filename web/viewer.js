import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

const css = (name) => new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue(name).trim());
// The 3D view's colours for the day / night theme (style.css: --view-*, --path-*, --rapid, --trace)
const themeColors = () => ({
  bg: css('--view-bg'), grid: css('--view-grid'), travel: css('--view-travel'), job: css('--view-job'),
  top: css('--path-top'), deep: css('--path-deep'), rapid: css('--rapid'), trace: css('--trace'),
});
// The tool: a gold (TiN-coated) cutter on a steel shank, in a darker steel holder
const TOOL = { cutter: 0xe0b040, shank: 0xb4bcc2, holder: 0x8c959c };
const MAX_TRACE_POINTS = 200000;

export class Viewer {
  constructor(container) {
    this.container = container;
    this.colors = themeColors();

    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    container.appendChild(this.renderer.domElement);

    this.scene = new THREE.Scene();
    this.scene.background = this.colors.bg.clone();

    this.persp = new THREE.PerspectiveCamera(45, 1, 0.1, 100000);
    this.ortho = new THREE.OrthographicCamera(-1, 1, 1, -1, -100000, 100000);
    for (const c of [this.persp, this.ortho]) c.up.set(0, 0, 1);
    this.camera = this.persp;
    this.view = '3d';

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.screenSpacePanning = true;
    // Draw only when something changed: a big toolpath redrawn 60 times a second makes laptops crawl.
    this.dirty = true;
    this.controls.addEventListener('change', () => { this.dirty = true; });
    this._twoFingers();

    this.scene.add(new THREE.AmbientLight(0xffffff, 0.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.2);
    sun.position.set(1, -1, 2);
    this.scene.add(sun);

    this.world = new THREE.Group();   // grid, axes - rebuilt per program
    this.scene.add(this.world);
    this.hasProgram = false;
    this.path = null;
    this.bounds = { min: [0, 0, 0], max: [100, 100, 10] };
    this.bed = null;     // machine travel in work coordinates, from TNG's motor limits

    this.tool = this._makeTool();
    this.scene.add(this.tool);
    this._buildWorld();

    const traceGeom = new THREE.BufferGeometry();
    // Written to often (a point per update): _addTrace uploads only the new points
    traceGeom.setAttribute('position',
      new THREE.BufferAttribute(new Float32Array(MAX_TRACE_POINTS * 3), 3).setUsage(THREE.DynamicDrawUsage));
    traceGeom.setDrawRange(0, 0);
    this.trace = new THREE.Line(traceGeom, new THREE.LineBasicMaterial({ color: this.colors.trace }));
    this.trace.frustumCulled = false;
    this.traceCount = 0;
    this.scene.add(this.trace);

    this.follow = false;
    document.addEventListener('themechange', () => this.applyTheme());
    new ResizeObserver(() => this._resize()).observe(container);
    this._resize();
    this.setView('3d');
    this.renderer.setAnimationLoop(() => this._render());
  }

  /** Touch screens: one finger scrolls the page, two fingers move the view, so a view as wide as a phone
   *  doesn't catch the page's scrolling. The browser scrolls vertically (touch-action: pan-y) unless two
   *  fingers are down; one finger dragging sideways (trying to turn the view) shows a short hint. The
   *  mouse is unchanged. */
  _twoFingers() {
    const el = this.renderer.domElement;
    this.controls.touches.ONE = null;          // nothing: the page scrolls
    el.style.touchAction = 'pan-y';            // OrbitControls sets 'none'
    let start = null, hinted = false;
    el.addEventListener('touchstart', (e) => {
      start = e.touches.length === 1 ? [e.touches[0].clientX, e.touches[0].clientY] : null;
      hinted = false;
    }, { passive: true });
    el.addEventListener('touchmove', (e) => {
      if (e.touches.length >= 2) {             // the view's gesture, not a scroll
        if (e.cancelable) e.preventDefault();
        start = null;
        return;
      }
      if (!start || hinted) return;
      const dx = e.touches[0].clientX - start[0], dy = e.touches[0].clientY - start[1];
      if (Math.abs(dx) > 24 && Math.abs(dx) > 1.5 * Math.abs(dy)) {
        hinted = true;
        this._hint('Use two fingers to move the view');
      }
    }, { passive: false });
  }

  _hint(text) {
    if (!this.hintEl) {
      this.hintEl = document.createElement('div');
      this.hintEl.className = 'view-hint';
      this.hintEl.setAttribute('role', 'status');
      this.container.appendChild(this.hintEl);
    }
    this.hintEl.textContent = text;
    this.hintEl.classList.add('show');
    clearTimeout(this.hintTimer);
    this.hintTimer = setTimeout(() => this.hintEl.classList.remove('show'), 1800);
  }

  // ---------------- scene setup ----------------

  /** The tool, with its tip at the group's origin. Without known dimensions it's a generic
   *  bit sized to the grid; with them (setToolShape) the cutter is drawn at its real size, with
   *  a small see-through holder above it. */
  _makeTool() {
    const g = new THREE.Group();
    // Little metalness: without an environment to reflect, metal renders nearly black
    this.metal = new THREE.MeshStandardMaterial({ color: TOOL.cutter, metalness: 0.25, roughness: 0.35, side: THREE.DoubleSide });
    this.steel = new THREE.MeshStandardMaterial({ color: TOOL.shank, metalness: 0.2, roughness: 0.4 });
    this.generic = new THREE.Group();
    const tip = new THREE.Mesh(new THREE.ConeGeometry(1, 2, 24), this.metal);
    tip.rotation.x = -Math.PI / 2;   // point down -Z
    tip.position.z = 1;
    const flutes = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 2, 24), this.metal);
    flutes.rotation.x = Math.PI / 2;
    flutes.position.z = 3;
    const shank = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 4, 24), this.steel);
    shank.rotation.x = Math.PI / 2;
    shank.position.z = 6;
    this.generic.add(tip, flutes, shank);
    // A real cutter's shank: a unit cylinder from z 0 to 1, sized in _layoutTool
    this.shank = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 1, 32), this.steel);
    this.shank.geometry.rotateX(Math.PI / 2);
    this.shank.geometry.translate(0, 0, 0.5);
    this.shank.visible = false;
    this.holder = new THREE.Mesh(new THREE.CylinderGeometry(2.2, 2.2, 4, 24),
      new THREE.MeshStandardMaterial({ color: TOOL.holder, metalness: 0.2, roughness: 0.5 }));
    this.holder.geometry.rotateX(Math.PI / 2);
    this.holder.geometry.translate(0, 0, 2);   // bottom face at local z = 0
    this.cutter = null;
    this.cutterLength = 0;
    this.cutterRadius = 0;
    this.markerScale = 1;
    this.toolKey = '';
    g.add(this.generic, this.shank, this.holder);
    return g;
  }

  _layoutTool() {
    const s = this.markerScale;
    this.generic.scale.setScalar(s);
    // With a real tool the holder belongs to it: a collet a bit wider than the cutter. (Sized to
    // the grid it was ~70 mm wide on a big machine, dwarfing a 6 mm bit.)
    const shankR = Math.min(this.cutterRadius, 6);   // big surfacing bits have a 12 mm shank
    this.holder.scale.setScalar(this.cutter ? Math.max(shankR * 1.6, shankR + 1.5) / 2.2 : s);
    // ...and see-through, always (the dashboard's generic bit as the surfacing page's real one),
    // so the cutter is what catches the eye.
    const m = this.holder.material;
    m.transparent = true;
    m.opacity = 0.25;
    m.depthWrite = false;
    m.needsUpdate = true;
    this.generic.visible = !this.cutter;
    // A real cutter sits on a steel shank, with the holder above it
    const shankL = this.cutter ? Math.max(shankR * 5, 12) : 0;
    this.shank.visible = !!this.cutter;
    if (this.cutter) {
      this.shank.scale.set(shankR, shankR, shankL);
      this.shank.position.z = this.cutterLength;
    }
    this.holder.position.z = this.cutter ? this.cutterLength + shankL : 8 * s;
    this._placeMachine?.();   // the spindle sits on top of what is drawn of the tool
    this.dirty = true;
  }

  /** Draw the tool at its real size: {d: diameter, cr: corner radius, tipAngle: point angle in
   *  degrees (V-bits, chamfer mills, drills), kind, length: cutting length (optional, else 3x the
   *  diameter)}, in program units. null = generic marker. */
  setToolShape(shape) {
    const key = shape ? `${shape.d}|${shape.cr}|${shape.tipAngle}|${shape.length || 0}` : '';
    if (key === this.toolKey) return;
    this.toolKey = key;
    if (this.cutter) {
      this.tool.remove(this.cutter);
      this.cutter.geometry.dispose();
      this.cutter = null;
    }
    if (shape) {
      const r = shape.d / 2;
      const pts = [new THREE.Vector2(0, 0)];
      let flute = shape.length > 0 ? shape.length : Math.max(shape.d * 3, 3);
      if (shape.tipAngle > 0 && shape.tipAngle < 179) {
        // Pointed: V-bit, chamfer mill, drill
        const h = r / Math.tan((shape.tipAngle / 2) * Math.PI / 180);
        pts.push(new THREE.Vector2(r, h));
        flute = Math.max(flute, h + shape.d);
      } else if (shape.cr > 0) {
        // Ball (corner radius = radius) or bull nose
        const cr = Math.min(shape.cr, r);
        for (let i = 0; i <= 8; i++) {
          const a = (i / 8) * Math.PI / 2;
          pts.push(new THREE.Vector2(r - cr + cr * Math.sin(a), cr - cr * Math.cos(a)));
        }
      } else {
        pts.push(new THREE.Vector2(r, 0));   // flat end mill
      }
      let geom;
      if (pts.length === 2) {
        // Flat end mill: a cylinder, whose caps keep their own normals (a lathe smooths the
        // bottom edge, and a wide, short bit like a surfacing bit then looks like a ball)
        geom = new THREE.CylinderGeometry(r, r, flute, 32);
        geom.rotateX(Math.PI / 2);   // axis Y -> machine Z
        geom.translate(0, 0, flute / 2);
      } else {
        pts.push(new THREE.Vector2(r, flute), new THREE.Vector2(0, flute));
        geom = new THREE.LatheGeometry(pts, 32);
        geom.rotateX(Math.PI / 2);   // lathe axis Y -> machine Z
      }
      this.cutter = new THREE.Mesh(geom, this.metal);
      this.cutterLength = flute;
      this.cutterRadius = r;
      this.tool.add(this.cutter);
    }
    this._layoutTool();
  }

  _buildWorld() {
    for (const c of [...this.world.children]) {
      this.world.remove(c);
      c.geometry?.dispose();
      c.material?.dispose();
    }
    const { min, max } = this.bounds;
    const bed = this.bed;
    let x0, y0, x1, y1, gz, step;
    if (bed) {
      // Grid covers the machine's whole travel, at the bottom of the Z travel (like TNG's table).
      step = niceStep(Math.max(bed.max[0] - bed.min[0], bed.max[1] - bed.min[1]) / 10);
      [x0, y0, x1, y1, gz] = [bed.min[0], bed.min[1], bed.max[0], bed.max[1], bed.min[2]];
    } else {
      step = niceStep(Math.max(max[0] - min[0], max[1] - min[1], 10) / 10);
      x0 = Math.floor(Math.min(min[0], 0) / step) * step;
      y0 = Math.floor(Math.min(min[1], 0) / step) * step;
      x1 = Math.ceil(Math.max(max[0], 0) / step) * step;
      y1 = Math.ceil(Math.max(max[1], 0) / step) * step;
      gz = 0;
    }

    // Grid lines on round work-coordinate values, plus the edges
    const pts = [];
    const lines = (lo, hi) => {
      const v = [lo];
      for (let t = Math.ceil(lo / step) * step; t < hi - 1e-6; t += step) if (t > lo + 1e-6) v.push(t);
      return v.concat(hi);
    };
    for (const x of lines(x0, x1)) pts.push(x, y0, gz, x, y1, gz);
    for (const y of lines(y0, y1)) pts.push(x0, y, gz, x1, y, gz);
    const grid = new THREE.LineSegments(
      new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(pts, 3)),
      new THREE.LineBasicMaterial({ color: this.colors.grid }));
    this.world.add(grid);

    // Machine travel volume
    if (bed) {
      const box = new THREE.Box3(new THREE.Vector3(...bed.min), new THREE.Vector3(...bed.max));
      this.world.add(new THREE.Box3Helper(box, this.colors.travel));
    }

    // Work zero axes (X red, Y green, Z blue) like the PlanetCNC origin marker
    const a = step * 1.5;
    const axes = new THREE.LineSegments(
      new THREE.BufferGeometry()
        .setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0, a, 0, 0, 0, 0, 0, 0, a, 0, 0, 0, 0, 0, 0, a], 3))
        .setAttribute('color', new THREE.Float32BufferAttribute([1, .3, .3, 1, .3, .3, .3, 1, .3, .3, 1, .3, .3, .5, 1, .3, .5, 1], 3)),
      new THREE.LineBasicMaterial({ vertexColors: true }));
    this.world.add(axes);

    // Box around everything the program moves through
    if (this.hasProgram) {
      const box = new THREE.Box3(new THREE.Vector3(...min), new THREE.Vector3(...max));
      const helper = new THREE.Box3Helper(box, this.colors.job);
      this.world.add(helper);
    }

    this.markerScale = Math.max(step / 6, 0.5);
    this._layoutTool();
    this.dirty = true;
  }

  /** Machine travel in work coordinates ({min, max} or null); redraws only when it really changed. */
  setBed(bed) {
    const same = (a, b) => (!a && !b) || (a && b && [0, 1, 2].every((k) =>
      Math.abs(a.min[k] - b.min[k]) < 0.01 && Math.abs(a.max[k] - b.max[k]) < 0.01));
    if (same(bed, this.bed)) return;
    const first = !this.bed && bed;
    this.bed = bed;
    this._buildWorld();
    this._placeMachine();
    if (first) this.fit();
  }

  // ---------------- the machine itself ----------------

  /** Load the machine (web/machine/*.glb, made by tools/machine_model.py): a still frame, and the
   *  gantry, the X carriage and the Z axis that follow the tool. Millimetres, Z up, the frame's
   *  middle at X0 Y0 and its top at Z0; scene.userData.nose is where the tool comes out,
   *  scene.userData.bed_top the spoilboards' top above the frame. */
  loadMachine(url) {
    new GLTFLoader().load(url, (gltf) => {
      const mat = new THREE.MeshStandardMaterial({ vertexColors: true, flatShading: true, metalness: 0.15, roughness: 0.65 });
      const info = gltf.scene.userData;
      const m = { group: new THREE.Group(), nose: new THREE.Vector3(...(info.nose || [0, 0, 0])), bedTop: info.bed_top || 0 };
      for (const name of ['frame', 'gantry', 'carriage', 'zaxis']) {
        const node = gltf.scene.getObjectByName(name);
        const part = new THREE.Group();
        if (node?.isMesh) part.add(new THREE.Mesh(node.geometry, mat));
        else node?.traverse((o) => { if (o.isMesh) part.add(new THREE.Mesh(o.geometry, mat)); });
        m[name] = part;
        m.group.add(part);
      }
      m.group.visible = this.machineWanted !== false;
      this.machine = m;
      this.scene.add(m.group);
      this._placeMachine();
      if (m.group.visible) this.fit();
    }, undefined, (err) => console.warn('machine model not loaded:', err?.message || err));
  }

  /** Load the machine and let a toggle button show or hide it. Every page with a 3D view shares
   *  the choice, which each browser remembers. */
  machineButton(btn, url = 'machine/evo-m.glb') {
    let shown = true;
    try { shown = localStorage.getItem('obs.viewMachine') !== '0'; } catch { /* storage unavailable */ }
    btn.classList.toggle('active', shown);
    btn.setAttribute('aria-pressed', String(shown));
    this.setMachineVisible(shown);
    this.loadMachine(url);
    btn.addEventListener('click', () => {
      shown = !shown;
      btn.classList.toggle('active', shown);
      btn.setAttribute('aria-pressed', String(shown));
      try { localStorage.setItem('obs.viewMachine', shown ? '1' : '0'); } catch { /* not remembered */ }
      this.setMachineVisible(shown);
    });
  }

  setMachineVisible(v) {
    this.machineWanted = v;
    if (this.machine) this.machine.group.visible = v && !!this.bed;
    this._layoutTool();
    this._placeMachine();
    if (this.machine) this.fit();
  }

  /** Put the frame under the machine's travel (centred on it, the spoilboards' top - or the
   *  frame's, without them - at the lowest Z the tool reaches) and the moving parts so that the spindle's nose is just above the tool. Without
   *  TNG's limits there is no place for it: hidden. */
  _placeMachine() {
    const m = this.machine;
    if (!m) return;
    const show = this.machineWanted !== false && !!this.bed;
    // Only a real change asks for a redraw: this runs with every state update
    let changed = m.group.visible !== show || this.holder.visible === show;
    m.group.visible = show;
    this.holder.visible = !show;   // the spindle's own nose is drawn instead
    if (!show) {
      if (changed) this.dirty = true;
      return;
    }
    const put = (v, x, y, z) => {
      if (v.x === x && v.y === y && v.z === z) return;
      v.set(x, y, z);
      changed = true;
    };
    const unit = this.programInches ? 1 / 25.4 : 1;   // the model is in mm, the scene in the program's units
    const { min, max } = this.bed;
    put(m.group.scale, unit, unit, unit);
    put(m.group.position, (min[0] + max[0]) / 2, (min[1] + max[1]) / 2, min[2] - (m.bedTop + 0.5) * unit);
    // Where the nose has to be, in the model's millimetres: above the tool, at the top of what is
    // drawn of it (the cutter and its shank)
    const t = this.tool.position;
    const nx = (t.x - m.group.position.x) / unit, ny = (t.y - m.group.position.y) / unit;
    const nz = (t.z + this.holder.position.z - m.group.position.z) / unit;
    const dx = nx - m.nose.x, dy = ny - m.nose.y, dz = nz - m.nose.z;
    put(m.gantry.position, 0, dy, 0);
    put(m.carriage.position, dx, dy, 0);
    put(m.zaxis.position, dx, dy, dz);
    if (changed) this.dirty = true;
  }

  /** What Fit shows: the program and the machine bed together, and the machine when it is shown. */
  _fitBounds() {
    const b = this.hasProgram || !this.bed ? this.bounds : this.bed;
    if (!this.bed) return b;
    const out = {
      min: [0, 1, 2].map((k) => Math.min(b.min[k], this.bed.min[k])),
      max: [0, 1, 2].map((k) => Math.max(b.max[k], this.bed.max[k])),
    };
    if (this.machine?.group.visible) {
      const box = new THREE.Box3().setFromObject(this.machine.group);
      for (const k of [0, 1, 2]) {
        out.min[k] = Math.min(out.min[k], box.min.getComponent(k));
        out.max[k] = Math.max(out.max[k], box.max.getComponent(k));
      }
    }
    return out;
  }

  // ---------------- program ----------------

  /** Show a program's toolpath (from buildToolpath in gcode.js), or nothing for null.
   *  Feed moves are shaded by depth (light at the top, dark at the deepest cut).
   *  keepView: leave the camera where it is (the path changes while the user looks at it). */
  setProgram(path, keepView = false) {
    if (this.path) {
      this.scene.remove(this.path);
      this.path.geometry.dispose();
      this.path.material.dispose();
      this.path = null;
    }
    this.hasProgram = !!path;
    this.programInches = !!path?.inches;   // the scene is in the program's units
    this.pathData = path?.count ? path : null;
    if (path?.count) {
      const geom = new THREE.BufferGeometry();
      geom.setAttribute('position', new THREE.BufferAttribute(path.positions, 3));
      geom.setAttribute('color', new THREE.BufferAttribute(this._pathColors(path), 3));
      this.path = new THREE.LineSegments(geom, new THREE.LineBasicMaterial({ vertexColors: true }));
      this.path.frustumCulled = false;
      this.scene.add(this.path);
    }
    this.bounds = path ? path.bounds : { min: [0, 0, 0], max: [100, 100, 10] };
    this._buildWorld();
    this.clearTrace();
    if (!keepView) this.fit();
  }

  /** Feed moves shaded by depth (light at the top, dark at the deepest cut), rapids apart. */
  _pathColors(path) {
    const pos = path.positions;
    const col = new Float32Array(pos.length);
    const [zTop, zLow] = path.cutZ;
    const range = zTop - zLow;
    const { top, deep, rapid } = this.colors;
    for (let v = 0; v < pos.length / 3; v++) {
      const o = v * 3;
      if (path.rapid[v >> 1]) {
        col[o] = rapid.r; col[o + 1] = rapid.g; col[o + 2] = rapid.b;
      } else {
        const t = range > 1e-9 ? Math.min(1, Math.max(0, (zTop - pos[o + 2]) / range)) : 0;
        col[o] = top.r + (deep.r - top.r) * t;
        col[o + 1] = top.g + (deep.g - top.g) * t;
        col[o + 2] = top.b + (deep.b - top.b) * t;
      }
    }
    return col;
  }

  /** Day / night changed (topbar-boot.js): take the new colours, keep the view. */
  applyTheme() {
    this.colors = themeColors();
    this.scene.background = this.colors.bg.clone();
    this.trace.material.color.copy(this.colors.trace);
    if (this.path && this.pathData) {
      const attr = this.path.geometry.getAttribute('color');
      attr.array.set(this._pathColors(this.pathData));   // same size: update in place, no new GPU buffer
      attr.needsUpdate = true;
    }
    this._buildWorld();
    this.onTheme?.();   // a page's own additions (the surfacing stock)
  }

  // ---------------- tool + trace ----------------

  setToolPosition(x, y, z, recordTrace) {
    const p = this.tool.position;
    if (p.x !== x || p.y !== y || p.z !== z) {
      p.set(x, y, z);
      this.dirty = true;
      this._placeMachine();   // (everything else it depends on calls it when it changes)
    }
    if (recordTrace) this._addTrace(x, y, z);
    if (this.follow) this._centerOn(this.tool.position);
  }

  _addTrace(x, y, z) {
    const attr = this.trace.geometry.attributes.position;
    if (this.traceCount > 0) {
      const o = (this.traceCount - 1) * 3;
      const a = attr.array;
      if (Math.abs(a[o] - x) + Math.abs(a[o + 1] - y) + Math.abs(a[o + 2] - z) < 1e-4) return;
    }
    let moved = false;
    if (this.traceCount >= MAX_TRACE_POINTS) {
      // Drop the oldest half
      const half = MAX_TRACE_POINTS / 2;
      attr.array.copyWithin(0, half * 3);
      this.traceCount = half;
      moved = true;
    }
    const from = this.traceCount * 3;
    attr.array.set([x, y, z], from);
    this.traceCount++;
    this.trace.geometry.setDrawRange(0, this.traceCount);
    // Upload only what changed, not the whole 2.4 MB buffer (the renderer empties the ranges once it has
    // uploaded them). The new points join one range; after the halving, the whole used part moved.
    const ranges = attr.updateRanges, last = ranges[ranges.length - 1];
    if (moved) { attr.clearUpdateRanges(); attr.addUpdateRange(0, from + 3); }
    else if (last && last.start + last.count >= from) last.count = Math.max(last.count, from + 3 - last.start);
    else attr.addUpdateRange(from, 3);
    attr.needsUpdate = true;
    this.dirty = true;
  }

  clearTrace() {
    this.traceCount = 0;
    this.trace.geometry.attributes.position.clearUpdateRanges();   // old points are not drawn: nothing to upload
    this.trace.geometry.setDrawRange(0, 0);
    this.dirty = true;
  }

  setTraceVisible(v) { this.trace.visible = v; this.dirty = true; }
  setFollow(v) { this.follow = v; if (v) this._centerOn(this.tool.position); }

  // ---------------- camera ----------------

  setView(view) {
    this.view = view;
    const useOrtho = view !== '3d';
    const cam = useOrtho ? this.ortho : this.persp;
    if (cam !== this.camera) {
      this.camera = cam;
      this.controls.object = cam;
    }
    this.controls.enableRotate = !useOrtho;
    // Two fingers on a touch screen (one scrolls the page): pinch zooms; dragging turns the 3D view, and
    // moves the flat views (Top, Front, Right), which don't turn
    this.controls.touches.TWO = useOrtho ? THREE.TOUCH.DOLLY_PAN : THREE.TOUCH.DOLLY_ROTATE;
    this._resize();
    this.fit();
  }

  fit() {
    const { min, max } = this._fitBounds();
    const center = new THREE.Vector3((min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2);
    const size = new THREE.Vector3(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
    const radius = Math.max(size.length() / 2, 5);
    const dir = {
      '3d': new THREE.Vector3(-0.6, -1.2, 1.0),
      top: new THREE.Vector3(0, 0, 1),
      front: new THREE.Vector3(0, -1, 0),
      right: new THREE.Vector3(1, 0, 0),
    }[this.view].normalize();

    // Looking straight down needs a non-parallel up vector
    this.camera.up.set(0, this.view === 'top' ? 1 : 0, this.view === 'top' ? 0 : 1);

    this.controls.target.copy(center);
    if (this.camera.isPerspectiveCamera) {
      const dist = radius / Math.sin((this.persp.fov * Math.PI) / 360) * 1.05;
      this.camera.position.copy(center).addScaledVector(dir, dist);
    } else {
      this.camera.position.copy(center).addScaledVector(dir, radius * 10);
      const aspect = this._aspect();
      const w = this.view === 'top' ? size.x : this.view === 'front' ? size.x : size.y;
      const h = this.view === 'top' ? size.y : size.z;
      const half = Math.max(w / 2 / aspect, h / 2, 5) * 1.15;
      this.ortho.zoom = 1;
      this._orthoHalf = half;
      this._applyOrtho();
    }
    this.camera.lookAt(center);
    this.controls.update();
    this.dirty = true;
  }

  _centerOn(p) {
    const d = p.clone().sub(this.controls.target);
    this.controls.target.add(d);
    this.camera.position.add(d);
  }

  _aspect() {
    const r = this.container.getBoundingClientRect();
    return Math.max(r.width, 1) / Math.max(r.height, 1);
  }

  _applyOrtho() {
    const half = this._orthoHalf ?? 100;
    const aspect = this._aspect();
    Object.assign(this.ortho, { left: -half * aspect, right: half * aspect, top: half, bottom: -half });
    this.ortho.updateProjectionMatrix();
  }

  _resize() {
    const r = this.container.getBoundingClientRect();
    const w = Math.max(r.width, 1), h = Math.max(r.height, 1);
    this.renderer.setSize(w, h, false);
    this.persp.aspect = w / h;
    this.persp.updateProjectionMatrix();
    this._applyOrtho();
    this.dirty = true;
  }

  _render() {
    this.controls.update();   // fires 'change' while the view still glides (damping)
    if (!this.dirty) return;
    this.dirty = false;
    this.renderer.render(this.scene, this.camera);
  }
}

function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const n = raw / p;
  return (n < 1.5 ? 1 : n < 3.5 ? 2 : n < 7.5 ? 5 : 10) * p;
}
