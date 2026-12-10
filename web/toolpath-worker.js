// Builds the toolpath off the main thread, so a big program doesn't freeze the dashboard. It also reads the
// program's tool comments (parseTools), which on the main thread cost about as much as the program's listing.
// Each job answers with up to two messages: {seq, cam, tools} (when a CAM program is given), then {seq, path}.
import { buildToolpath, parseTools } from './gcode.js';

self.onmessage = (e) => {
  const { seq, text, cam } = e.data;
  if (cam) {
    // The tools first: they take a fraction of the time the path does, and the tool in the 3D view waits for them
    try {
      const lines = text.replace(/\r?\n$/, '').split(/\r?\n/);   // the lines code-listing.js lists, so the row numbers agree
      self.postMessage({ seq, cam, tools: parseTools(lines, cam) });
    } catch (err) {
      console.error('tool comments failed', err);
    }
  }
  let path = null;
  try {
    path = buildToolpath(text);
  } catch (err) {
    console.error('toolpath failed', err);
  }
  self.postMessage({ seq, path }, path ? [path.positions.buffer, path.rapid.buffer] : []);
};
