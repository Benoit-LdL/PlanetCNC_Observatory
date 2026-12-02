// The /history page: follows the machine state (status, E-stop button, the menu) and runs
// the jobs and statistics (history.js).
import { initSystem, systemOnState } from './system-ui.js';
import { followState } from './nav.js';
import { initHelp } from './help.js';
import { initHistory, historyOnState } from './history.js';

initSystem();
initHelp();   // the explanations behind "?", as on the other pages
initHistory(document.getElementById('histRoot'));
followState((s) => {
  systemOnState(s);
  historyOnState(s);
}, 'History');
