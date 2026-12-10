// Why a program can't be loaded into TNG right now, in one place (the dashboard: Files, Rotate, Trace outline;
// the Surfacing page). '' = it can.
// The server could send this itself (STATE `can_load` / `load_blocked`, next to OPEN_PROTOCOL in
// observatory/bridge.py); until it does, the protocol number is kept here.

/** The bridge protocol that has the "open a program" command (observatory/bridge.py OPEN_PROTOCOL). */
export const OPEN_PROTOCOL = 4;

/** @param s the STATE from /api/state (bridge_online, bridge_protocol, running) */
export function loadBlockReason(s) {
  return !s.bridge_online ? 'TNG is not connected'
    : (s.bridge_protocol || 1) < OPEN_PROTOCOL ? 'The bridge in TNG is too old to load programs: install the update, or restart TNG'
    : s.running ? 'The machine is running: load it when it has stopped'
    : '';
}
