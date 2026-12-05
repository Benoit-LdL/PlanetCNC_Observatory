// Trace outline: reads the program and works out the area it cuts (outline.js analyseCut) away from the page,
// which a big program would freeze for a second or two.
import { analyseCut } from './outline.js';

self.onmessage = (e) => {
  const { seq, text, opts } = e.data;
  try {
    const cut = analyseCut(text, opts);
    self.postMessage({ seq, cut }, cut ? [cut.sd.buffer, cut.area.buffer] : []);
  } catch (err) {
    self.postMessage({ seq, error: String(err?.message || err) });
  }
};
