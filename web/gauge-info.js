// What the top bar's gauges tell, in words: the popup on an air ring (what the value means, its bands), on "Air"
// and the age (the summary), on the Raspberry Pi's power sign, and the temperature and humidity. Pure text and
// HTML: gauges.js shows them.
import { esc } from './util.js';

// How old the readings are: "5 s ago", and the time itself ("Last update 14:16:43 (5 s ago)")
export function airAgo(air) {
  let s = Math.max(0, (Date.now() - air.at) / 1000);
  return s < 60 ? Math.round(s) + ' s ago' : s < 3600 ? Math.round(s / 60) + ' min ago'
    : s < 86400 ? Math.floor(s / 3600) + ' h ' + Math.round(s % 3600 / 60) + ' min ago' : Math.floor(s / 86400) + ' d ago';
}
export function airUpdated(air) {
  if (air.at == null) return '';
  return 'Last update ' + airClock(air) + ' (' + airAgo(air) + ')';
}
export function airClock(air) {
  return new Date(air.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

// ---- What an air-quality value means, in a popup on the ring (hover, focus, or a tap on a phone).
// VOC and NOx are Sensirion indexes: they compare the air with the room's own recent past (VOC 100 =
// the average of the last 24 h, NOx 1 = clean air), so they show events, not health limits; the band
// edges are a rule of thumb (the same as the rings' amber and red). Dust is measured (µg/m³), so it
// has health guidelines: WHO 2021, which are 24-hour and yearly averages, not limits for one reading.
const LEARN = 'A rule of thumb, not a health limit. Learns the room in about a day after a first start.';
export const AIR_INFO = {
  voc: {
    name: 'VOC index', unit: '',
    text: 'Compared with this room\'s last 24 hours (= 100). Rises with finishes, glue, paint, solvents or cooking.',
    bands: [[1, 'Normal or better than usual'], [101, 'Slightly raised'], [150, 'Clearly raised: ventilate'],
            [250, 'High'], [400, 'Very high: ventilate now and find the source']],
    warn: 2, err: 3,
    foot: LEARN, source: 'Sensirion VOC index',
  },
  nox: {
    name: 'NOx index', unit: '',
    text: '1 is clean air. Rises with a gas stove, a fire or candle, or traffic fumes.',
    bands: [[1, 'Normal'], [20, 'Noticeable: ventilate'], [150, 'High'], [300, 'Very high']],
    warn: 1, err: 2,
    foot: LEARN, source: 'Sensirion NOx index',
  },
  pm25: {
    name: 'PM2.5', unit: 'µg/m³',
    text: 'Fine dust from sanding and cutting; it goes deep into the lungs.',
    // From the WHO 2021 guidelines (5 a year, 15 a day) and the ring's red (50): measured values, with decimals
    bands: [[0, 'Clean: below the WHO yearly guideline'], [5, 'Fine: below the WHO 24-hour guideline'],
            [15, 'Raised: run the dust extraction, ventilate'], [50, 'High: dust extraction and a mask']],
    warn: 2, err: 3, measured: true, who: [15, 5],
  },
  pm10: {
    name: 'PM10', unit: 'µg/m³',
    text: 'Coarser dust from sawing and routing (PM2.5 included).',
    bands: [[0, 'Clean: below the WHO yearly guideline'], [15, 'Fine: below the WHO 24-hour guideline'],
            [45, 'Raised: run the dust extraction, ventilate'], [100, 'High: dust extraction and a mask']],
    warn: 2, err: 3, measured: true, who: [45, 15],
  },
  // No WHO guideline of their own: no table, and no colour on the ring (PM2.5 and PM10 include them)
  pm1: {
    name: 'PM1', unit: 'µg/m³',
    text: 'The finest dust, up to 1 µm: smoke and the finest sanding dust. It reaches deepest into the lungs.',
    foot: 'No WHO guideline of its own: it is part of PM2.5, whose ring turns amber and red.',
  },
  pm4: {
    name: 'PM4', unit: 'µg/m³',
    text: 'Dust up to 4 µm, between PM2.5 and PM10 (PM2.5 included).',
    foot: 'No WHO guideline of its own: it is part of PM10, whose ring turns amber and red.',
  },
};


// bands: [first value, meaning]. The indexes (VOC, NOx) are whole numbers up to 500, shown as 1–100, 101–149...;
// dust is measured with decimals, shown as 0–5, 5–15... (a value on the edge is in the higher range, as for the rings)
// warn and err (in AIR_INFO) name the bands that start at the ring's amber and red edge: those two starts come
// from the server (air.limits, as g.warnAt and g.errAt), the rest are written here.
function bandStarts(info, g) {
  return info.bands.map(function (b, i) {
    return i === info.warn && g.warnAt != null ? g.warnAt : i === info.err && g.errAt != null ? g.errAt : b[0];
  });
}
function bandOf(info, starts, v) {
  let i = starts.length - 1;
  while (i > 0 && (info.measured ? v : Math.round(v)) < starts[i]) i--;
  return i;
}
export function gaugePopHtml(g) {
  let info = AIR_INFO[g.key], v = g.v, starts = info.bands && bandStarts(info, g);
  let num = function (x) { return x == null ? '–' : x < 10 && info.unit ? x.toFixed(1) : String(Math.round(x)); };
  let level = function (from) { return g.errAt != null && from >= g.errAt ? 'err' : g.warnAt != null && from >= g.warnAt ? 'warn' : ''; };
  let h = '<b class="gp-head">' + esc(info.name) + ' <span>' + (v == null ? 'no value' : esc(num(v)) + (info.unit ? ' ' + info.unit : ''))
    + '</span></b>';
  // The table first, under the title: where the value is, at a glance; the explanation after it
  if (info.bands) {
    let on = v == null ? -1 : bandOf(info, starts, v);
    h += '<table class="gp-bands">';
    for (let i = 0; i < info.bands.length; i++) {
      let from = starts[i], next = i + 1 < starts.length ? starts[i + 1] : null;
      let range = info.measured ? from + (next == null ? '+' : '–' + next) : from + '–' + (next == null ? 500 : next - 1);
      h += '<tr class="' + (i === on ? 'on ' : '') + level(from) + '"><td>' + range + '</td><td>' + esc(info.bands[i][1]) + '</td></tr>';
    }
    h += '</table>';
  }
  h += '<p>' + esc(info.text) + '</p>';
  // One footnote: the caveat, and the source last
  let foot = info.who ? 'Short peaks while sanding are normal: the guidelines are averages.'
    + ' Source: WHO 2021 guidelines, ' + info.who[0] + ' ' + info.unit + ' over 24 h, ' + info.who[1] + ' over a year.'
    : info.foot + (info.source ? ' Source: ' + info.source + '.' : '');
  h += '<p class="gp-foot">' + esc(foot) + '</p>';
  return h;
}
// The summary, on "Air", the temperature and humidity, and (phone) the age next to the panel's title:
// the status with its dot (as on "Air"), when the sensor last reported, the temperature and humidity
export function airSummaryHtml(air) {
  let rows = [];
  if (air.at != null) rows.push(['Last update', airClock(air) + ' · ' + airAgo(air)]);
  if (air.temp) rows.push(['Temperature', air.temp + 'C']);
  if (air.hum) rows.push(['Humidity', air.hum]);
  return '<b class="gp-head">Air quality</b>'
    + '<span class="gp-status" data-level="' + esc(air.status.level) + '"><i></i>' + esc(air.status.text) + '</span>'
    + (rows.length ? '<table class="gp-facts">' + rows.map(function (r) {
      return '<tr><td>' + esc(r[0]) + '</td><td>' + esc(r[1]) + '</td></tr>';
    }).join('') + '</table>' : '');
}
// ---- The Raspberry Pi's summary, in the same popup, on the power sign (a power problem); the rings
// themselves have none. Their names in it:
const PI_INFO = { cpu: { name: 'CPU' }, mem: { name: 'Memory' }, temp: { name: 'Temperature' }, disk: { name: 'Disk' } };
// What a power problem means (vcgencmd get_throttled), by the server's stable power code
// (pi.py power_status); the display text is the fallback key for an older server
const PI_POWER = {
  undervolt: 'The power supply gives too little right now: use a good 5 V supply and a short, thick cable.',
  throttled: 'The Pi runs slower to protect itself (power or heat).',
  temp_limit: 'The Pi is at its temperature limit and slows down: check its cooling.',
  undervolt_boot: 'The power dipped at some point since the Pi started: check the supply and its cable.',
  throttled_boot: 'The Pi ran slower at some point since it started (power or heat).',
};
const PI_POWER_BY_TEXT = { 'Under-voltage!': 'undervolt', 'Throttled': 'throttled', 'Temperature limit': 'temp_limit',
  'Under-voltage since boot': 'undervolt_boot', 'Throttled since boot': 'throttled_boot' };
export function piSummaryHtml(pi) {
  let rows = [];
  if (pi.up) rows.push(['Running for', pi.up.replace(/^Up /, '')]);
  pi.gauges.forEach(function (g) {
    if (!PI_INFO[g.key]) return;
    let v = g.value + ' ' + (g.unit === '°' ? '°C' : g.unit);
    rows.push([PI_INFO[g.key].name, /GB/.test(g.detail || '') ? v + ' · ' + g.detail.replace(/^\S+ /, '') : v]);
  });
  let h = '<b class="gp-head">Raspberry Pi</b>';
  if (pi.power) h += '<span class="gp-status" data-level="' + esc(pi.power.level) + '"><i></i>' + esc(pi.power.text) + '</span>';
  if (rows.length) {
    h += '<table class="gp-facts">' + rows.map(function (r) { return '<tr><td>' + esc(r[0]) + '</td><td>' + esc(r[1]) + '</td></tr>'; }).join('') + '</table>';
  }
  let why = pi.power && PI_POWER[pi.power.code || PI_POWER_BY_TEXT[pi.power.text]];
  if (why) h += '<p>' + esc(why) + '</p>';
  if (pi.throttled != null) h += '<p class="gp-foot">vcgencmd get_throttled = 0x' + pi.throttled.toString(16) + '</p>';
  return h;
}

// The temperature and humidity, each after its icon (a thermometer, a drop), joined by `sep`
// (a line break in the narrow menu).
const CLIMATE_ICON = {
  temp: '<path d="M14 14.76V3.5a2.5 2.5 0 0 0-5 0v11.26a4.5 4.5 0 1 0 5 0z"/>',
  hum: '<path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/>',
};
export function climateHtml(air, sep) {
  return ['temp', 'hum'].filter(function (k) { return air[k]; }).map(function (k) {
    return '<span class="clim"><svg viewBox="0 0 24 24" aria-hidden="true">' + CLIMATE_ICON[k] + '</svg>' + esc(air[k]) + '</span>';
  }).join(esc(sep));
}
