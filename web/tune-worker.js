// Feeds & steps: reads the program and builds the new one (tune.js) away from the page, which a big
// program would freeze for a second or more. Holds the analysis for the window that is open; the page
// ends this worker when the window closes, which frees all of it.
import { session } from './tune.js';

const s = session();
const commands = new Map([['analyze', s.analyze], ['apply', s.apply]]);

self.onmessage = (e) => {
  const { id, cmd, args } = e.data;
  try {
    if (!commands.has(cmd)) throw new Error(`unknown command ${cmd}`);
    self.postMessage({ id, result: commands.get(cmd)(...args) });
  } catch (err) {
    self.postMessage({ id, error: String(err?.message || err) });
  }
};
