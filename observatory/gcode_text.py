"""The patterns every Python reader of G-code text shares (gcode_meta.py: the Files tab, tuning.py: the
Feeds & steps operations, timelapse.py: the retract height), as web/gcode.js and web/tune.js read it."""

import re

WORD_SRC = r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))"    # a word: letter, number (upper-case text)
WORD_RE = re.compile(WORD_SRC.encode())               # for the bytes of a file (gcode_meta)
WORD_STR_RE = re.compile(WORD_SRC)                    # for text
# Autodesk Fusion tool comment: (T5 D=3. CR=0. TAPER=45deg - ZMIN=-10.2 - FLAT END MILL)
FUSION_TOOL_RE = re.compile(r"^\s*T(\d+)\s+D=([\d.]+)(.*)$", re.I)
