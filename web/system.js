// The /system page: follows the machine state (status, E-stop button, update dot in the menu)
// and runs the System panel from system-ui.js.
import { initSystem, systemOnState } from './system-ui.js';
import { followState } from './nav.js';
import { initHelp } from './help.js';

initSystem();
initHelp();   // the explanations behind "?", as on the other pages
followState((s) => {
  systemOnState(s);
  if (s.viewers) {   // the Viewers card, drawn as in the top bar's list (topbar-boot.js)
    const n = s.viewers.length;
    document.getElementById('viewersCount').textContent = `${n} browser${n === 1 ? '' : 's'}`;
    document.getElementById('viewerList').innerHTML = window.viewerRows({ list: s.viewers, now: s.server_time });
  }
}, 'System');
