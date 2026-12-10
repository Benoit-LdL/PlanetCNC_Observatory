// Settings > Home Assistant: its address and token, and the air quality sensors it knows. (MQTT and the shop
// devices are the cards' other parts: settings-mqtt.js, settings-shop.js.)
import { ask } from './dialog.js';
import { sentence, postJson } from './msg.js';
import { getAnchor, notTyping, onRender, renderSettings, secretPlaceholder, setHint, setMessage, settingsSave } from './settings-core.js';
import { $, esc } from './util.js';

const AIR_NAMES = { pm1: 'PM1', pm25: 'PM2.5', pm4: 'PM4', pm10: 'PM10', temp: 'Temperature', hum: 'Humidity', voc: 'VOC', nox: 'NOx' };

/** Are the address and the token saved? (read by the shop devices, which need Home Assistant; a live binding) */
export let haOn = false;

const connectedHooks = [];
/** fn() is called when an address and a token have just been saved (the shop devices look for Home Assistant's devices then). */
export function onHaConnected(fn) { connectedHooks.push(fn); }

onRender((d) => {
  const a = d.air;
  if (!a) return;
  // Don't overwrite what is being typed.
  if (notTyping('haForm')) {
    $('haUrl').value = a.url || '';
    $('haToken').value = '';
  }
  if (notTyping('airForm')) $('airPrefix').value = a.prefix || '';
  $('haToken').placeholder = secretPlaceholder(a.token_set, 'long-lived access token');
  $('airPrefix').placeholder = a.default_prefix;
  $('haClearBtn').hidden = !a.token_set;
  const on = haOn = !!(a.url && a.token_set);
  $('airCheckBtn').disabled = !on;
  $('airCheckBtn').title = !a.url ? 'Save the Home Assistant address first' : !a.token_set ? 'Save a token first' : 'Read the sensors now';
  // The sensors found: folded behind their count (opened or closed, it stays so while the page is open)
  const showEnts = on && !(a.error && !Object.keys(a.entities).length);
  $('airEntsBox').hidden = !showEnts;
  const found = a.keys.filter((k) => a.entities[k]).length;
  $('airEntsSum').textContent = `${found} of ${a.keys.length} sensors found`;
  $('airEntities').innerHTML = !showEnts ? ''
    : a.keys.map((k) => `<li><span>${esc(AIR_NAMES[k] || k)}</span>` + (a.entities[k]
      ? `<code>${esc(a.entities[k])}</code><b>found</b>`
      : '<code>–</code><span class="muted">not found</span>') + '</li>').join('');
  const [text, kind] = !a.url ? ['Off: no Home Assistant address.', '']
    : !a.token_set ? ['Off: no token.', '']
    : a.error ? [sentence(`Not reading the sensors: ${a.error}`), 'err']
    : a.ok ? [`Reading ${Object.keys(a.entities).length} sensors from ${a.url}.`, 'ok']
    : ['Connecting to Home Assistant…', ''];
  setHint('airStatus', text, kind);
});

async function airCheck(at = getAnchor()) {
  $('airCheckBtn').disabled = true;
  setMessage('Reading the sensors…', '', at);
  const res = await postJson('/api/air/check');
  if (res.ok) renderSettings(res);
  setMessage(res.message || (res.ok ? 'Done.' : 'Failed.'), res.ok && !res.air?.error ? 'ok' : 'err', at);
  $('airCheckBtn').disabled = false;
}

$('haForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const changes = { ha_url: $('haUrl').value.trim() };
  const token = $('haToken').value.trim();
  if (token) changes.ha_token = token;   // empty: keep the saved token
  const at = getAnchor();
  document.activeElement?.blur();
  const res = await settingsSave(changes, false);
  if (res.ok && res.air?.url && res.air?.token_set) {
    for (const fn of connectedHooks) fn();
    airCheck(at);
  }
});
$('haClearBtn').addEventListener('click', async () => {
  if (await ask({ title: 'Remove the token?', text: 'The Home Assistant token is forgotten: the air quality disappears from the menu and the shop devices from the dashboard.', ok: 'Remove', danger: true })) {
    settingsSave({ ha_token: '' });
  }
});
$('airForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const at = getAnchor();
  document.activeElement?.blur();
  const res = await settingsSave({ air_prefix: $('airPrefix').value.trim() }, false);
  if (res.ok && res.air?.url && res.air?.token_set) airCheck(at);
});
$('airCheckBtn').addEventListener('click', () => airCheck());
$('airEntsBtn').addEventListener('click', () => {
  const list = $('airEntities');
  list.hidden = !list.hidden;
  $('airEntsBtn').setAttribute('aria-expanded', String(!list.hidden));
});
