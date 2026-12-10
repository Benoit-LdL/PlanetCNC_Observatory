// The E-stop button and the status pill of the top bar, on every page: both follow the machine state
// (estopOnState) and are drawn into the placeholders topbar-boot.js builds.
//
// The E-stop is the only thing the dashboard can make the machine do. It only switches
// E-stop ON; releasing it and starting again always happen at the machine.
import { log } from './log.js';
import { tell } from './dialog.js';
import { saveTopbar } from './nav.js';
import { postJson } from './msg.js';
import { $ } from './util.js';

const ESTOP_PROTOCOL = 3;   // bridge version that accepts the E-stop (observatory/bridge.py ESTOP_PROTOCOL):
                            // used until the server says so itself (state.estop_ok)

let state = {};

let estopBusy = false;
let estopSentAt = 0;        // when the dashboard's E-stop was accepted: the popup stays while TNG catches up
const ESTOP_GRACE = 4000;   // ms
const ESTOP_WAIT = 12000;   // ms the E-stop request is waited for: the server gives up after 10 s (bridge.py COMMAND_WAIT) plus a margin

// The E-stop popup: shown while the E-stop is on (from this button, another screen or the
// machine itself), on every page, with a red and white hazard-stripe border. It closes by itself
// when the E-stop is released at the machine. "Hide" (or Esc) puts it away until the next E-stop.
let estopDlg = null;
let estopHidden = false;

function estopPopup() {
  const engaged = !!state.bridge_online && !!state.estop;
  const show = engaged || estopBusy || (estopSentAt && Date.now() - estopSentAt < ESTOP_GRACE);
  if (engaged) estopSentAt = 0;
  if (!show) {
    estopHidden = false;
    if (estopDlg) { const d = estopDlg; estopDlg = null; d.close(); d.remove(); }
    return;
  }
  if (estopHidden) return;
  if (!estopDlg) {
    const d = estopDlg = document.createElement('dialog');
    d.className = 'm3-dlg estop-dlg';
    d.setAttribute('aria-labelledby', 'estopDlgTitle');
    d.innerHTML = `
      <div class="estop-dlg-in">
        <div class="estop-dlg-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.2 2h7.6L22 8.2v7.6L15.8 22H8.2L2 15.8V8.2z"/><path d="M12 7.5v5.5M12 16.5v.01"/></svg></div>
        <h2 id="estopDlgTitle"></h2>
        <p class="estop-dlg-text">The machine is stopped. Release the E-stop on the machine's touchscreen, in PlanetCNC TNG: this message then closes by itself.</p>
        <p class="estop-dlg-wait" aria-live="polite"><span class="estop-dlg-dot"></span><span class="estop-dlg-state"></span></p>
        <div class="m3-dlg-foot"><button type="button" class="vbtn text">Hide</button></div>
      </div>`;
    const hide = () => { estopHidden = true; estopDlg = null; d.close(); d.remove(); };
    d.querySelector('button').addEventListener('click', hide);
    d.addEventListener('cancel', (e) => { e.preventDefault(); hide(); });   // Esc
    document.body.append(d);
    d.showModal();
  }
  estopDlg.querySelector('h2').textContent = engaged ? 'E-stop engaged' : 'E-stop sent';
  estopDlg.querySelector('.estop-dlg-state').textContent = engaged
    ? 'Waiting for the release at the machine…' : 'Waiting for TNG to confirm…';
}

let estopShown = '';   // what the E-stop buttons show now
function renderEstop() {
  const online = !!state.bridge_online;
  const proto = state.bridge_protocol || 0;
  let label = 'E-STOP', title = 'Emergency stop: TNG stops the machine at once. Release it at the machine.';
  let disabled = estopBusy;
  if (estopBusy) label = 'STOPPING…';
  else if (online && state.estop) [label, title, disabled] = ['ENGAGED', 'E-stop is active – release it at the machine', true];
  else if (!online) [title, disabled] = ['TNG is not connected – use the E-stop at the machine', true];
  else if (state.estop_ok === undefined ? proto < ESTOP_PROTOCOL : !state.estop_ok) [title, disabled] = ['The bridge in TNG is too old for this – see the System page', true];
  const on = online && !!state.estop;
  const shown = [label, title, disabled, on].join('\n');
  if (shown !== estopShown) {   // every state message gets here: the buttons are only touched when what they show changes
    estopShown = shown;
    for (const b of document.querySelectorAll('[data-estop]')) {
      b.querySelector('.estop-label').textContent = label;
      b.title = title;
      b.disabled = disabled;
      b.classList.toggle('on', on);
    }
  }
  if (!estopBusy) saveTopbar({ estop: { label, title, disabled, on } });
  estopPopup();
}

async function estop() {
  if (estopBusy) return;
  estopBusy = true;
  renderEstop();
  const res = await postJson('/api/estop', {}, ESTOP_WAIT);
  estopBusy = false;
  if (res.ok) {
    estopSentAt = Date.now();
    setTimeout(renderEstop, ESTOP_GRACE + 50);   // TNG never confirmed: close the popup
  }
  renderEstop();
  if (!res.ok) {
    log.error(`E-stop failed: ${res.message}`);
    tell({ title: 'E-stop failed', text: `${res.message || 'No answer'}.\n\nUse the E-stop at the machine!`, danger: true });
  }
}

// ---------------------------------------------------------------- status pill (top bar)

function renderStatus() {
  const el = $('status');
  if (!el) return;
  let st = 'offline', label = 'Offline';
  if (state.bridge_online) {
    if (state.estop) [st, label] = ['estop', 'E-stop'];
    else if (state.paused) [st, label] = ['paused', 'Paused'];
    else if (state.running) [st, label] = ['running', 'Running'];
    else [st, label] = ['idle', 'Idle'];
  }
  if (el.dataset.state !== st) el.dataset.state = st;
  if (el.textContent !== label) el.textContent = label;
  saveTopbar({ status: [st, label] });
}


/** The machine state changed (every page): the status pill and the E-stop button follow it. */
export function estopOnState(s) {
  state = s || {};
  renderStatus();
  renderEstop();
}

/** Every page with an E-stop button. Nothing is drawn until the first state arrives: until then the top bar
 * shows what the previous page last showed (topbar-boot.js), so it doesn't blink when moving between pages. */
export function initEstop() {
  for (const b of document.querySelectorAll('[data-estop]')) b.addEventListener('click', estop);
}
