// The /history page: follows the machine state (status, E-stop button, the menu) and runs its two parts:
// the jobs and statistics (history.js) and the maintenance reminders (maintenance.js).
import { initSystem, systemOnState } from './system-ui.js';
import { followState } from './nav.js';
import { initHelp } from './help.js';
import { initHistory, historyOnState } from './history.js';
import { initMaintenance, maintenanceOnState } from './maintenance.js';

initSystem();
initHelp();   // the explanations behind "?", as on the other pages
initHistory(document.getElementById('histBody'));   // fills #histMain and the top of #histSide
initMaintenance(document.getElementById('maintCard'));
followState((s) => {
  systemOnState(s);
  historyOnState(s);
  maintenanceOnState(s);
}, 'History');
