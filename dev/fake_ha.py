"""A stand-in for Home Assistant, for dev mode (dev/run.py): the REST API the app uses (states and the
turn_on / turn_off services, and a fan's set_preset_mode), with a SEN55 air-quality sensor and a few shop devices, and a page to change them:

    python dev/fake_ha.py [port]        (dev/run.py starts it on the dashboard's port + 1)

Open http://localhost:<port>/ to set the air readings (Clean / Raised / High in one click), switch the devices,
make one unavailable or remove it, stop the sensor reporting, or take the whole of Home Assistant offline.
Python standard library only; it listens on this computer only (127.0.0.1).
"""
import json
import random
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "dev.fake.home.assistant.token"   # the token dev/run.py writes into the dev settings
SWITCH_DELAY = 0.6                        # a real plug takes a moment: the new state shows after this

# entity id -> state and attributes, as Home Assistant has them
SEN = "sensor.smart_sen55_"
STATES = {
    SEN + "pm_1_0um_weight_concentration": {"state": "2.1", "attributes": {"unit_of_measurement": "µg/m³", "friendly_name": "PM <1µm"}},
    SEN + "pm_2_5um_weight_concentration": {"state": "4.2", "attributes": {"unit_of_measurement": "µg/m³", "friendly_name": "PM <2.5µm"}},
    SEN + "pm_4_0um_weight_concentration": {"state": "5.0", "attributes": {"unit_of_measurement": "µg/m³", "friendly_name": "PM <4µm"}},
    SEN + "pm_10_0um_weight_concentration": {"state": "6.0", "attributes": {"unit_of_measurement": "µg/m³", "friendly_name": "PM <10µm"}},
    SEN + "temperature": {"state": "21.3", "attributes": {"unit_of_measurement": "°C", "friendly_name": "Temperature"}},
    SEN + "humidity": {"state": "47", "attributes": {"unit_of_measurement": "%", "friendly_name": "Humidity"}},
    SEN + "voc": {"state": "98", "attributes": {"friendly_name": "VOC"}},
    SEN + "nox": {"state": "1", "attributes": {"friendly_name": "NOx"}},
    "fan.air_filter": {"state": "off", "attributes": {"friendly_name": "Air filter", "percentage": 0, "icon": "mdi:air-filter",
                                                      "preset_modes": ["Auto", "Sleep", "Turbo"], "preset_mode": None}},
    "switch.dust_extractor_plug": {"state": "off", "attributes": {"friendly_name": "Dust extractor plug", "icon": "mdi:vacuum"}},
    "light.shop_ceiling": {"state": "on", "attributes": {"friendly_name": "Shop ceiling"}},
    "switch.compressor": {"state": "unavailable", "attributes": {"friendly_name": "Compressor", "icon": "mdi:air-compressor"}},
    "switch.radio": {"state": "off", "attributes": {"friendly_name": "Workshop radio"}},
    "input_boolean.guest_mode": {"state": "off", "attributes": {"friendly_name": "Guest mode"}},
}
# One click on the page: (PM1, PM2.5, PM4, PM10, VOC, NOx)
AIR_PRESETS = {"clean": (2.1, 4.2, 5.0, 6.0, 98, 1), "raised": (14, 22, 30, 52, 170, 30),
               "high": (48, 75, 95, 130, 280, 180)}
AIR_KEYS = ("pm_1_0um_weight_concentration", "pm_2_5um_weight_concentration", "pm_4_0um_weight_concentration",
            "pm_10_0um_weight_concentration", "voc", "nox")
LOCK = threading.Lock()
OPTIONS = {"offline": False, "jitter": True, "stuck": False}   # offline: every API call fails (HTTP 503); jitter:
                                                              # readings wobble; stuck: the sensor stops reporting
STUCK_AT = [0.0]                               # when the sensor stopped reporting (stuck)
REPORT_EVERY = 10                              # the SEN55 reports every 10 s
REMOVED = {}                                   # entity id -> its state, taken out of Home Assistant on the page
CALLS = []                                     # the services called, newest last (shown on the page)


def reading(eid, st):
    """A sensor's state as read now: with a little wobble so the rings move, like a real sensor, and when it
    last reported (last_reported, last_updated: the start of the current 10 s, or when it got stuck)."""
    if not eid.startswith(SEN):
        return st
    at = STUCK_AT[0] if OPTIONS["stuck"] else time.time() // REPORT_EVERY * REPORT_EVERY
    iso = datetime.fromtimestamp(at, timezone.utc).isoformat()
    st = dict(st, last_reported=iso, last_updated=iso)
    if not OPTIONS["jitter"] or OPTIONS["stuck"]:
        return st
    try:
        v = float(st["state"])
    except ValueError:
        return st
    v = max(0.0, v * (1 + random.uniform(-0.03, 0.03)))
    return dict(st, state=("%.1f" % v) if "pm_" in eid or "temp" in eid else str(round(v)))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _api_ok(self):
        if OPTIONS["offline"]:
            self._send(503, {"message": "Home Assistant is offline (dev page)"})
            return False
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            self._send(401, {"message": "Invalid token"})
            return False
        return True

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path == "/dev/state":
            with LOCK:
                self._send(200, {"states": STATES, "removed": sorted(REMOVED), "options": OPTIONS, "calls": CALLS[-12:]})
        elif self.path == "/api/":
            if self._api_ok():
                self._send(200, {"message": "API running."})
        elif self.path == "/api/states":
            if self._api_ok():
                with LOCK:
                    self._send(200, [dict(reading(k, v), entity_id=k) for k, v in STATES.items()])
        elif self.path.startswith("/api/states/"):
            if self._api_ok():
                eid = self.path[len("/api/states/"):]
                with LOCK:
                    st = STATES.get(eid)
                    if st:
                        self._send(200, dict(reading(eid, st), entity_id=eid))
                    else:
                        self._send(404, {"message": "Entity not found."})
        else:
            self._send(404, {"message": "not found"})

    def do_POST(self):
        parts = self.path.strip("/").split("/")
        if parts[:2] == ["api", "services"] and len(parts) == 4:
            if not self._api_ok():
                return
            body = self._body()
            domain, service, eid = parts[2], parts[3], body.get("entity_id")
            with LOCK:
                CALLS.append({"t": time.strftime("%H:%M:%S"), "call": "%s.%s" % (domain, service),
                              "entity": eid + (" (%s)" % body["preset_mode"] if body.get("preset_mode") else "")})
                st = STATES.get(eid)
                if not st or not eid.startswith(domain + "."):
                    self._send(400, {"message": "unknown entity %s" % eid})
                    return
                if st["state"] == "unavailable":
                    self._send(500, {"message": "%s is unavailable" % eid})
                    return
                preset = body.get("preset_mode")
                if preset is not None and preset not in (st["attributes"].get("preset_modes") or []):
                    self._send(400, {"message": "%s has no preset mode %s" % (eid, preset)})
                    return
            on = service in ("turn_on", "set_preset_mode") or (service == "toggle" and st["state"] == "off")

            def later():
                time.sleep(SWITCH_DELAY)
                with LOCK:
                    if STATES.get(eid, {}).get("state") in ("on", "off"):
                        STATES[eid]["state"] = "on" if on else "off"
                        if eid.startswith("fan."):
                            STATES[eid]["attributes"]["percentage"] = 66 if on else 0
                            if preset is not None:
                                STATES[eid]["attributes"]["preset_mode"] = preset
            threading.Thread(target=later, daemon=True).start()
            self._send(200, [])
        elif self.path == "/dev/set":   # from the page
            d = self._body()
            with LOCK:
                if "air" in d and d["air"] in AIR_PRESETS:
                    for key, v in zip(AIR_KEYS, AIR_PRESETS[d["air"]]):
                        STATES[SEN + key]["state"] = str(v)
                if "entity" in d and "state" in d and d["entity"] in STATES:
                    STATES[d["entity"]]["state"] = str(d["state"])
                    if d["entity"].startswith("fan."):
                        STATES[d["entity"]]["attributes"]["percentage"] = 66 if d["state"] == "on" else 0
                if "remove" in d and d["remove"] in STATES:
                    REMOVED[d["remove"]] = STATES.pop(d["remove"])
                if "restore" in d and d["restore"] in REMOVED:
                    STATES[d["restore"]] = REMOVED.pop(d["restore"])
                if d.get("stuck") and not OPTIONS["stuck"]:
                    STUCK_AT[0] = time.time() // REPORT_EVERY * REPORT_EVERY
                for k in ("offline", "jitter", "stuck"):
                    if k in d:
                        OPTIONS[k] = bool(d[k])
            self._send(200, {"ok": True})
        else:
            self._send(404, {"message": "not found"})


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fake Home Assistant</title>
<style>
  :root { color-scheme: light dark; --bg: #f4f6fa; --card: #fff; --line: #d5dbe5; --text: #1b2330; --muted: #5d6878; --accent: #0b6bcb; }
  @media (prefers-color-scheme: dark) { :root { --bg: #11151c; --card: #1a2029; --line: #2c3542; --text: #e4e9f0; --muted: #98a3b3; --accent: #5aa9ff; } }
  body { margin: 0; padding: 16px; background: var(--bg); color: var(--text); font: 14px/1.4 system-ui, sans-serif; }
  h1 { font-size: 20px; margin: 0 0 4px; } h2 { font-size: 15px; margin: 0 0 10px; }
  p.note { color: var(--muted); margin: 0 0 16px; max-width: 760px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(330px, 1fr)); gap: 16px; max-width: 1100px; }
  section { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
  table { width: 100%; border-collapse: collapse; } td { padding: 4px 6px; border-top: 1px solid var(--line); }
  td:first-child { color: var(--muted); } input[type=number] { width: 80px; }
  button { font: inherit; padding: 4px 10px; border-radius: 6px; border: 1px solid var(--line); background: transparent; color: var(--text); cursor: pointer; }
  button:hover { border-color: var(--accent); } button.on { background: var(--accent); color: #fff; border-color: var(--accent); }
  .row { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-bottom: 10px; }
  code { font-size: 12px; color: var(--muted); } .state { font-weight: 600; } .unavailable { color: #d33; }
  ul { margin: 0; padding-left: 18px; color: var(--muted); font-size: 13px; }
</style></head><body>
<h1>Fake Home Assistant</h1>
<p class="note">Dev mode's stand-in for Home Assistant (dev/fake_ha.py). The dashboard reads these values and switches these
devices as it would with the real one. Changes here show in the dashboard within about 10 s (air) or 5 s (devices).</p>
<div class="grid">
<section><h2>Air quality (SEN55)</h2>
  <div class="row">Set all: <button data-air="clean">Clean</button><button data-air="raised">Raised</button><button data-air="high">High</button></div>
  <table id="air"></table>
  <div class="row" style="margin-top:10px"><label><input type="checkbox" id="jitter"> Readings wobble a little (like a real sensor)</label></div>
  <div class="row"><label><input type="checkbox" id="stuck"> Sensor stops reporting (its readings keep their time and get old)</label></div>
</section>
<section><h2>Devices</h2><table id="dev"></table>
  <p class="note" style="margin:10px 0 0">Unavailable: the plug is unplugged. Remove: the entity is deleted in Home Assistant.</p></section>
<section><h2>Home Assistant</h2>
  <div class="row"><label><input type="checkbox" id="offline"> Offline: every call fails (HTTP 503)</label></div>
  <h2 style="margin-top:12px">Services called</h2><ul id="calls"></ul></section>
</div>
<script>
const SEN = 'sensor.smart_sen55_';
const NAMES = { pm_1_0um_weight_concentration: 'PM1', pm_2_5um_weight_concentration: 'PM2.5', pm_4_0um_weight_concentration: 'PM4',
  pm_10_0um_weight_concentration: 'PM10', temperature: 'Temperature', humidity: 'Humidity', voc: 'VOC index', nox: 'NOx index' };
const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const set = (d) => fetch('/dev/set', { method: 'POST', body: JSON.stringify(d) }).then(load);
let editing = null;
async function load() {
  const d = await (await fetch('/dev/state')).json();
  if (!document.activeElement || document.activeElement.tagName !== 'INPUT' || document.activeElement.type !== 'number') {
    document.getElementById('air').innerHTML = Object.keys(NAMES).map((k) => { const st = d.states[SEN + k];
      return `<tr><td>${NAMES[k]}</td><td><input type="number" step="any" data-sensor="${SEN + k}" value="${esc(st.state)}"> ${esc(st.attributes.unit_of_measurement || '')}</td></tr>`; }).join('');
  }
  const devs = Object.entries(d.states).filter(([k]) => !k.startsWith('sensor.'));
  document.getElementById('dev').innerHTML = devs.map(([k, st]) => `<tr><td>${esc(st.attributes.friendly_name || k)}<br><code>${esc(k)}</code></td>`
    + `<td class="state ${st.state}">${esc(st.state)}${st.attributes.preset_mode ? ' · ' + esc(st.attributes.preset_mode) : ''}${st.attributes.percentage ? ' · ' + st.attributes.percentage + ' %' : ''}</td></tr>`
    + `<tr><td colspan="2" style="border-top:0"><div class="row" style="margin:0 0 4px">`
    + ['on', 'off', 'unavailable'].map((s) => `<button data-entity="${esc(k)}" data-state="${s}" class="${st.state === s ? 'on' : ''}">${s}</button>`).join('')
    + `<button data-remove="${esc(k)}">remove</button></div></td></tr>`).join('')
    + d.removed.map((k) => `<tr><td><s>${esc(k)}</s></td><td>removed <button data-restore="${esc(k)}">put back</button></td></tr>`).join('');
  document.getElementById('offline').checked = d.options.offline;
  document.getElementById('jitter').checked = d.options.jitter;
  document.getElementById('stuck').checked = d.options.stuck;
  document.getElementById('calls').innerHTML = d.calls.slice().reverse().map((c) => `<li>${c.t} ${esc(c.call)} ${esc(c.entity)}</li>`).join('') || '<li>none yet</li>';
}
document.addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.air) set({ air: b.dataset.air });
  else if (b.dataset.entity) set({ entity: b.dataset.entity, state: b.dataset.state });
  else if (b.dataset.remove) set({ remove: b.dataset.remove });
  else if (b.dataset.restore) set({ restore: b.dataset.restore });
});
document.addEventListener('change', (e) => {
  if (e.target.dataset.sensor) { set({ entity: e.target.dataset.sensor, state: e.target.value }); e.target.blur(); }
  if (['offline', 'jitter', 'stuck'].includes(e.target.id)) set({ [e.target.id]: e.target.checked });
});
load(); setInterval(load, 1500);
</script></body></html>"""


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8091
    print("Fake Home Assistant on http://localhost:%d" % port, flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
