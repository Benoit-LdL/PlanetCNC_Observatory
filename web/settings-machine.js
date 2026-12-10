// Settings > Machine (its name) and Tool in the 3D view. The tool's switch and CAM program are plain
// settings (data-setting in settings.html); here is the name, and the CAM programs to choose from.
import { limit, onRender, settingsSave } from './settings-core.js';
import { $, esc } from './util.js';

onRender((d) => {
  $('nameInput').maxLength = limit('name', 40);
  if (d.name) {
    $('machineName').textContent = d.name;
    document.title = `Settings – ${d.name}`;
    if (document.activeElement !== $('nameInput')) $('nameInput').value = d.name;
  }
  const cams = $('toolCamSelect');
  cams.innerHTML = (d.tool_cams || []).map((c) => `<option value="${esc(c.id)}">${esc(c.label)}</option>`).join('');
  cams.value = d.tool_cam;
  cams.disabled = !d.tool_shape;
});

$('nameForm').addEventListener('submit', (e) => {
  e.preventDefault();
  settingsSave({ name: $('nameInput').value }, false);
});
