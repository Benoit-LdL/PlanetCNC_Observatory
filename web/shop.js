// Shop devices: switches, lights and fans in Home Assistant (a smart plug for the dust extraction, the
// lights, an air filter), chosen in Settings > Home Assistant and switched from the top bar on every page
// (shop-bar.js draws and runs them; ShopDevices in observatory/shop.py reads and switches them). This file
// has the icons the top bar and Settings draw, and a guess for a new device's icon.

/** The icons a device can have (observatory/shop.py SHOP_ICONS): {key: {label, svg}}. An icon Home Assistant names
 *  ("mdi:saw-blade") is added here when it comes with its path (shop-bar.js, settings-icons.js). */
export const SHOP_ICONS = {
  plug: {
    label: 'Plug',
    svg: '<path d="M9 3v5M15 3v5"/><path d="M6 8h12v3a6 6 0 0 1-12 0z"/><path d="M12 17v4"/>',
  },
  fan: { label: 'Fan', svg: '<g class="shop-spin"><circle cx="12" cy="12" r="1.5"/>'
    + [0, 120, 240].map((a) => '<path transform="rotate(' + a + ' 12 12)" '
      + 'd="M12 10.2C8.6 8.6 8 3.2 12.5 2.6c4.2-.5 4.6 5-.5 7.6"/>').join('')
    + '</g>' },
  light: {
    label: 'Light',
    svg: '<path d="M9 18h6M10 21h4"/>'
      + '<path d="M12 3a6 6 0 0 0-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0 0 12 3z"/>',
  },
  air: { label: 'Air filter', svg: '<path d="M3 8h11a3 3 0 1 0-3-3"/><path d="M3 12h15a3 3 0 1 1-3 3"/><path d="M3 16h7"/>' },
  vacuum: {
    label: 'Dust extraction',
    svg: '<rect x="3" y="11" width="10" height="8" rx="3"/><path d="M5 11V9h6v2"/>'
      + '<path d="M8 9V6a2 2 0 0 1 2-2h7a3 3 0 0 1 3 3v14"/><path d="M17 21h5"/><path d="M5 21h.01M11 21h.01"/>',
  },
};

/** An icon's SVG, as the top bar draws it. */
export function shopIcon(key) { return '<svg viewBox="0 0 24 24" aria-hidden="true">' + (SHOP_ICONS[key] || SHOP_ICONS.plug).svg + '</svg>'; }

/** An icon for a newly added device, from its entity id and name. */
export function guessIcon(entity, name = '') {
  const t = `${entity} ${name}`.toLowerCase();
  if (/filter|purif|air_?clean/.test(t)) return 'air';
  if (/vac|extract|dust|cyclone|suction/.test(t)) return 'vacuum';
  if (entity.startsWith('light.') || /light|lamp|led/.test(t)) return 'light';
  if (entity.startsWith('fan.') || /fan|vent/.test(t)) return 'fan';
  return 'plug';
}
