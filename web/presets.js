// What the Surfacing page and the Stock & Bit page share about the named values kept on the Pi
// (/api/surfacing/presets and /api/surfacing/bits): which values a stock holds, and the small client.

import { fetchJson } from './msg.js';

// What a stock stores, its cutting values: [key, label, unit]. The server's SurfacingPresets keys are the same.
export const STOCK_KEYS = [['rpm', 'Spindle speed', 'rpm'], ['feed', 'Feed', 'mm/min'], ['plunge', 'Plunge feed', 'mm/min'],
                           ['stepdown', 'Step-down', 'mm/pass'], ['stepover', 'Stepover', '% of Ø']];

const writeHeaders = { 'X-CNC-Control': '1', 'Content-Type': 'application/json' };

/** The client of one list (api: its URL): list() and call(body) throw when the server cannot be reached or refuses. */
export function presetsApi(api) {
  return {
    /** All the entries: {name: values}. */
    async list() {
      return (await (await fetch(api, { cache: 'no-store' })).json()).presets || {};
    },
    /** One POST ({action: 'save' | 'import' | 'delete', ...}); the answer holds the list after it as `presets`. */
    async call(body) {
      const res = await fetchJson(api, { method: 'POST', headers: writeHeaders, body: JSON.stringify(body) });
      if (!res.ok) throw new Error(res.message || 'failed');
      return res;
    },
  };
}

/** The saved name that `name` would replace (the same name in any case), other than `except`; undefined if none. */
export function findClash(items, name, except) {
  return Object.keys(items).find((n) => n !== except && n.toLowerCase() === name.toLowerCase());
}
