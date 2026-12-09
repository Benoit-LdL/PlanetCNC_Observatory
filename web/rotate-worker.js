// Rotate: reads the program and turns it (rotate.js) away from the page, which a big program would freeze
// for a second or two at every change of the angle. The analysis stays here between the messages.
import { runRotateJob } from './rotate.js';

const state = { a: null };

self.onmessage = (e) => {
  const { id, job } = e.data;
  try {
    self.postMessage({ id, res: runRotateJob(state, job) });
  } catch (err) {
    self.postMessage({ id, fail: String(err?.message || err) });
  }
};
