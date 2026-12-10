// Settings > Home Assistant > MQTT: sends the machine and the Pi to Home Assistant through a broker.
import { ask } from './dialog.js';
import { fmtEvery, getAnchor, notTyping, onRender, secretPlaceholder, setHint, setMessage, settingsLoad, settingsSave } from './settings-core.js';
import { $, esc } from './util.js';

function renderMqtt(m) {
  if (!m) return [];
  $('mqttOn').checked = m.enabled;
  // Don't overwrite what is being typed (the settings are reloaded a moment after each save).
  if (notTyping('mqttForm')) {
    $('mqttHost').value = m.host || '';
    $('mqttPort').value = m.port || 1883;
    $('mqttUser').value = m.user || '';
    $('mqttPassword').value = '';
    $('mqttPrefix').value = m.prefix || 'homeassistant';
    $('mqttBase').value = m.base || '';
  }
  $('mqttPassword').placeholder = secretPlaceholder(m.password_set, 'the user\'s password');
  $('mqttPassClear').hidden = !m.password_set;
  $('mqttBase').placeholder = m.base_default;
  for (const [id, value] of [['mqttMachineEvery', m.machine_every], ['mqttSystemEvery', m.system_every]]) {
    $(id).innerHTML = m.every_choices.map((s) => `<option value="${esc(s)}">${esc(fmtEvery(s))}</option>`).join('');
    $(id).value = String(value);
  }
  const status = !m.enabled ? ['Off: "Send to Home Assistant" is not ticked.', '']
    : !m.host ? ['Off: no broker address.', '']
    : m.connected ? [`Connected to ${m.host}: ${m.entities} entities on the "${m.base || m.base_default}" topics.`, 'ok']
    : m.error ? [`Not connected: ${m.error}. Trying again…`, 'err']
    : [`Connecting to ${m.host}…`, ''];
  setHint('mqttStatus', ...status);
  $('mqttCheckBtn').disabled = !(m.enabled && m.host);
  $('mqttCheckBtn').title = !m.enabled ? 'Tick "Send to Home Assistant" first' : !m.host ? 'Save the broker\'s address first'
    : 'Show whether it is connected now';
  return status;
}

onRender((d) => { renderMqtt(d.mqtt); });

$('mqttOn').addEventListener('change', async (e) => {
  await settingsSave({ mqtt_enabled: e.target.checked });
  setTimeout(settingsLoad, 2500);   // show whether it connected
});
$('mqttForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const changes = {
    mqtt_host: $('mqttHost').value.trim(), mqtt_port: Number($('mqttPort').value) || 1883,
    mqtt_user: $('mqttUser').value.trim(), mqtt_prefix: $('mqttPrefix').value.trim(), mqtt_base: $('mqttBase').value.trim(),
  };
  const password = $('mqttPassword').value;
  // An empty password field keeps the saved password, unless the user name was cleared too.
  if (password || !changes.mqtt_user) changes.mqtt_password = password;
  if (changes.mqtt_host && !$('mqttOn').checked) changes.mqtt_enabled = true;   // saving a broker turns it on
  document.activeElement?.blur();
  const res = await settingsSave(changes, false);
  if (res.ok) setTimeout(settingsLoad, 2500);
});
$('mqttPassClear').addEventListener('click', async () => {
  if (await ask({ title: 'Remove the password?', text: 'The saved MQTT password is forgotten.', ok: 'Remove', danger: true })) {
    settingsSave({ mqtt_password: '' });
  }
});
$('mqttCheckBtn').addEventListener('click', async () => {
  const at = getAnchor();
  const d = await settingsLoad();
  if (!d?.mqtt) return;
  const [text, kind] = renderMqtt(d.mqtt);
  setMessage(text, kind || '', at);
});
