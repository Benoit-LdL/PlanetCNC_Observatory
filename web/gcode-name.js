// The G-code file name rule, in one place: a program's name ends in a G-code extension, and .nc is added when it
// does not. The list is GCODE_EXTS in observatory/util.py (the server and the bridge accept the same ones).
export const GCODE_RE = /\.(nc|ngc|gcode|gc|tap|cnc|txt)$/i;

/** 'oak 1.5' -> 'oak 1.5.nc'; 'part.gcode' stays. */
export const withGcodeExt = (name) => GCODE_RE.test(name) ? name : name + '.nc';

/** 'part.nc' -> 'part'; a name without a G-code extension stays as it is. */
export const stripGcodeExt = (name) => name.replace(GCODE_RE, '');
