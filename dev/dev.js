// Shared by dev/fake_ha.html and dev/fake_telegram.html (served at /dev.js by _fakehttp.py)
const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
