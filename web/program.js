// The program shown in the dashboard: TNG's (fetched from the server when its id changes), or a file previewed
// from the computer or the Files tab, which replaces it until it is closed.
import { log } from './log.js';
import { $ } from './util.js';
import { dash } from './dash-state.js';
import { renderCode, setActiveLine, setCodeLoading, setLines, clearLines, restartActive } from './code-listing.js';
import { setProgramPath } from './view3d.js';

let programId = null;
let programLoading = null;    // the request, while TNG's program is being fetched
let programRetry = null;      // { id, until }: a failed load of this program id is not retried before then
let programBackoff = 5000;    // ms; doubles with each failure (up to 60 s)
let preview = null;           // {name, text} of a local file shown instead of TNG's program

export const getPreview = () => preview;
export const getProgramId = () => programId;
export const isProgramLoading = () => !!programLoading;

/** Show a program's lines and toolpath. */
export function showProgram(text) {
  setLines(text);
  setProgramPath(text);
  restartActive();
}

async function loadProgram(id) {
  programId = id;
  const started = performance.now();
  const req = (programLoading = fetch('/api/program', { cache: 'no-cache' }).then((r) => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }));
  setCodeLoading(true);
  clearLines();
  renderCode(true);
  try {
    const prog = await req;
    if (programLoading !== req || preview) return;  // a newer program arrived, or a preview took over
    log.info(`program loaded: ${prog.name || '(none)'}, ${Math.round((prog.text || '').length / 1024)} KB ` +
      `in ${Math.round(performance.now() - started)} ms`);
    showProgram(prog.text);
    programBackoff = 5000;
    setActiveLine(dash.state.line || 0);
    if (programId !== prog.id) programId = null;  // server changed in between: refetch next update
  } catch (e) {
    log.error('program load failed:', e);
    programId = null;
    programRetry = { id, until: performance.now() + programBackoff };   // onState waits before trying again
    programBackoff = Math.min(programBackoff * 2, 60000);
  } finally {
    if (programLoading === req) { programLoading = null; setCodeLoading(false); }
    renderCode(true);
  }
}

/** A state update: fetch TNG's program when it changed (while a file is previewed, the live program waits; it is
 *  reloaded when the preview closes), and follow the line TNG is at. */
export function programSync(s) {
  if (!preview) {
    if (s.program_id && s.program_id !== programId && !programLoading
        && !(programRetry?.id === s.program_id && performance.now() < programRetry.until)) loadProgram(s.program_id);
    if (!s.program_id && programId) {
      programId = null;
      showProgram('');
      renderCode(true);
    }
  }
  if (!programLoading && !preview) setActiveLine(s.line || 0);
}

/** Show a file instead of TNG's program, without the preview bar (Rotate's bar says what is shown). */
export function showPreviewQuiet(name, text) {
  preview = { name, text };
  programLoading = null;
  setCodeLoading(false);
  showProgram(text);
  renderCode(true);
  $('previewBar').hidden = true;
}

export function openPreview(name, text) {
  showPreviewQuiet(name, text);
  $('previewName').textContent = name;
  $('previewBar').hidden = false;
}

export function closePreview() {
  preview = null;
  $('previewBar').hidden = true;
  programId = null;   // makes the next update reload TNG's program
  showProgram('');
  renderCode(true);
}

/** The Open button (a file from this computer) and the preview bar's Close. */
export function initProgram() {
  $('openBtn').addEventListener('click', () => $('fileInput').click());
  $('fileInput').addEventListener('change', async (e) => {
    const file = e.target.files[0];
    e.target.value = '';  // allow re-opening the same file after editing it
    if (file) openPreview(file.name, await file.text());
  });
  $('closePreviewBtn').addEventListener('click', closePreview);
}
