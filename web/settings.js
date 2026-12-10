// The /settings page: the machine name, camera, Files folder, tool in the 3D view, logs, Telegram,
// timelapse, and Home Assistant (its address and token, the air quality, the shop devices, MQTT).
// Everything is saved on the Pi (/api/settings) and applies to everyone. One module per card:
// settings-machine, -cameras, -files, -telegram, -ha, -mqtt, -shop (and -icons for it), -logs; what they
// share (messages, loading and saving, the helpers of the forms) is in settings-core.js. A module draws its
// card with onRender() and saves with settingsSave(); the order of the imports below is the order of drawing
// (the shop devices need to know whether Home Assistant is set up, so they come after it).
import { initHelp } from './help.js';
import { followState } from './nav.js';
import { initSystem, systemOnState } from './system-ui.js';
import { bindSettings, initFolds, settingsLoad, settingsOnRev } from './settings-core.js';
import { $ } from './util.js';
import './settings-machine.js';
import './settings-cameras.js';
import './settings-files.js';
import './settings-telegram.js';
import './settings-mqtt.js';
import './settings-ha.js';
import './settings-shop.js';
import { logsLoad } from './settings-logs.js';

/** Another browser saved something (the state's settings_rev moved on): show it here. */
function settingsOnState(s) {
  systemOnState(s);
  settingsOnRev(s);
}

bindSettings();   // the simple controls (data-setting in settings.html)
initHelp($('settings'));
initFolds();
initSystem();
followState(settingsOnState, 'Settings');   // status, E-stop and the menu, as on the other pages
settingsLoad();
logsLoad();
