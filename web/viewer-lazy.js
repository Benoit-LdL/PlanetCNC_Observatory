// The 3D view needs three.js, which comes from a CDN (the import map in index.html). viewer.js is imported
// here, once the page is running, and not with a static import at the top of the dashboard: a static import that
// fails (a workshop Wi-Fi without internet, a CDN outage) stops the whole module graph from loading, and
// the dashboard would show no position, no program and no E-stop. This way only the 3D view is missing,
// and it says so.
//
// lazyViewer() returns an object with the methods the dashboard uses (view3d.js). Until the real Viewer has loaded, the
// latest call of each setter is kept and handed to it then; if it never loads, they are dropped.

import { log } from './log.js';

// The setters, in the order they are replayed (the view first, then what it shows)
const KEPT = ['machineButton', 'setView', 'setFollow', 'setTraceVisible', 'setProgram', 'setToolShape', 'setBed',
  'setToolPosition'];

export function lazyViewer(container) {
  let real = null;
  let failed = false;
  let inches = false;       // the program's units, which view3d.js reads for the tool's size
  const kept = new Map();   // setter -> its latest arguments

  const viewer = {
    get programInches() { return real ? real.programInches : inches; },
    fit() { real?.fit(); },
    clearTrace() { real?.clearTrace(); },
  };
  for (const name of KEPT) {
    viewer[name] = (...args) => {
      if (name === 'setProgram') inches = !!args[0]?.inches;
      if (real) real[name](...args);
      else if (!failed) kept.set(name, name === 'setToolPosition' ? [args[0], args[1], args[2], false] : args);
    };
  }

  function fail(text, err) {
    failed = true;
    kept.clear();   // (the toolpath can be big)
    log.warn(`3D view unavailable: ${err?.message || err}`);
    const note = document.createElement('div');
    note.className = 'viewport-note';
    note.setAttribute('role', 'status');
    note.textContent = text;
    container.append(note);
  }

  (async () => {
    let Viewer;
    try {
      ({ Viewer } = await import('./viewer.js'));
    } catch (err) {
      fail('The 3D view is unavailable: it needs the three.js library from cdn.jsdelivr.net, which this device '
        + "can't reach (is it online?). Everything else on this page works. Reload the page when the device is online.", err);
      return;
    }
    try {
      real = new Viewer(container);
    } catch (err) {
      fail(`The 3D view could not start in this browser (${err?.message || err}). Everything else on this page works.`, err);
      return;
    }
    for (const name of KEPT) {
      if (!kept.has(name)) continue;
      try { real[name](...kept.get(name)); } catch (err) { log.error(`3D view: ${name} failed:`, err); }
    }
    kept.clear();
  })();

  return viewer;
}
