# What to check on the Pi (and TNG) after updating

None of the audit fixes was tested on a real Pi or TNG. Do these in order. **Check 1 before you update.**

## 1. Before updating (otherwise the server may not start)

- [ ] The service file does not contain `--viewer-password`: `systemctl cat planetcnc-web | grep -i viewer`. The option was removed; with it the server stops at start with "unrecognized arguments". If it is there: remove it, `sudo systemctl daemon-reload`.

## 2. After the update (server + dashboard)

- [ ] `journalctl -u planetcnc-web -n 50` (or server.log): started, no traceback, "protocol 4" when the bridge connects.
- [ ] Settings: the machine name is what you expect (a name still saved as "CNC Monitor" now stays "CNC Monitor": rename it if you want).
- [ ] Settings > Telegram/notifications: the per-message choices are what you set (older `notify_pi`/`notify_system` keys are no longer read; `notify_events` is what counts).
- [ ] Settings > Cameras: camera 1 and its "view" switch are still set (a settings.json that only had `camera`/`camera_view` is no longer converted; look in settings.json for `cameras`).
- [ ] Surfacing: your materials and bits are still listed; `ls <data folder>` shows no `planing_*.json` (if there is one, rename it to `surfacing_presets.json` / `surfacing_bits.json`).
- [ ] `/planing` now gives 404 (expected). `/surfacing` works.
- [ ] A browser that never opened Surfacing since 26 Nov: the saved form (`planing.form`) is gone, the page starts with defaults (expected).

## 3. The bridge in TNG

- [ ] Run update.sh, then reload the bridge in TNG (restart TNG or the bridge script). System page: "Bridge in TNG" shows version 4, "up to date"; the dashboard shows Idle, positions move when you jog.
- [ ] The bridge's reads were reduced (fallbacks, limits every 5 s): check the work/machine position, speed, spindle, tool, units, G54 and the travel limits (the 3D view's box) still show the right values while a program runs.
- [ ] A TNG tool whose diameter is in the tool table: the diameter shows in the log line "tool changed: ... (diameter from TNG: ...)".
- [ ] E-stop from the dashboard stops the machine; the popup shows "ENGAGED" and closes after you release it at the machine; the status pill shows E-stop.
- [ ] Open a program from Files while idle: it loads in TNG, the dashboard shows it. While running: it is refused.
- [ ] Stop and start `planetcnc-web` while TNG runs: the bridge reconnects by itself and the program is sent again (program name still shown).

## 4. Power and System page

- [ ] `cat /sys/devices/platform/soc/soc:firmware/get_throttled` gives hex like `0` or `50005`, and `vcgencmd get_throttled` gives the same value (`throttled=0x...`).
- [ ] System page: power shows "Power OK" (or the real warning); unplug-test is not needed. Telegram "under-voltage" warning still works if you can provoke one safely.
- [ ] `ps` (or `top`) shows no `vcgencmd` started every 10 s: `watch -n1 'pgrep -c vcgencmd'` stays 0 (the fallback only runs if the sysfs file is missing).
- [ ] System page > OS packages: run Check, then (if there is something) Upgrade: the output scrolls live, the text stays selectable after it finished, and it shows "finished" or "FAILED" at the end. Reload the page after an upgrade: the old output is shown once.
- [ ] Reboot and shut down buttons still ask first; after a reboot the page reloads itself.

## 5. Timelapse (camera needed)

- [ ] Start a job with timelapse on: during it `ls /dev/shm` shows `planetcnc-frames-*` with photos, and `<data folder>/timelapses/` has no `.frames-*` folder. `free -m` shows about 100 MB more "shared"/used while it runs.
- [ ] When the job ends: the video is made in `timelapses/` and sent to Telegram; `/dev/shm/planetcnc-frames-*` is gone afterwards.
- [ ] Kill the server during a job (`sudo systemctl kill -s KILL planetcnc-web`), start it again: the `/dev/shm/planetcnc-frames-*` folder is removed.
- [ ] On a Pi with little free memory (under 400 MB available) the photos go to the SD card as before (`.frames-*` in `timelapses/`).
- [ ] The video list does not grow past 20 videos or about 500 MB.

## 6. Everything else

- [ ] Open each page (Dashboard, Files, Surfacing, Stock & Bit, History, System, Settings, Camera) on a phone and a PC: no error toast, top bar (menu, status, E-stop) the same on each. After a server update the page offers "New version" when a job is running and reloads itself when idle.
- [ ] 3D view: the three.js model loads (the pages now have a Content-Security-Policy and integrity hashes for three.js: if the 3D view is blank offline, the Pi has no internet for cdn.jsdelivr.net: that was already the case).
- [ ] Home Assistant / MQTT (if used): entities still appear and update; the "date" attributes (last update check) are ISO dates.

## 7. The top bar (split of topbar-boot.js)

- [ ] Move between pages on a phone and a PC: the bar (name, status, E-stop, air button, shop chips/button, viewers) and the menu's rings stay where they are and do not blink or jump when the new page opens.
- [ ] Phone: the air button opens its panel with the rings; the plug button opens the shop list; a tap on a ring or "Air" shows its popup; the air alert frame appears when a value is raised.
- [ ] Shop devices: a chip switches its device (Home Assistant), the "+N" chip folds the ones that do not fit; viewers button lists the browsers (this one marked).
- [ ] A hard reload (Ctrl+F5) shows the bar plainly until the first update (that is expected), then everything.

## 8. The dashboard (split of app.js)

- [ ] Dashboard: axes, status, G-code list (follows the running line), 3D view, job times, tool name; switch between G-code, Console, Files and Feeds tabs (the last tab used is remembered).
- [ ] Files tab: list, folders, thumbnails and facts appear, details dialog, Preview, Send to machine, Feeds & steps, rename a folder, move a file (the "Move" button and by dragging it onto a folder), delete.
- [ ] Upload by the button and by dragging a file onto the right panel (top half uploads, bottom half uploads and loads it in TNG); the "replace?" question when the name exists.
- [ ] Rotate, Trace outline (machine idle) and Feeds & steps open; Rotate's preview shows and Cancel brings TNG's program back.
- [ ] Camera panel (a camera connected): picture, camera pick with two cameras, Hide/Show, full screen; it stops while the live connection is lost and comes back.
- [ ] Unplug the network cable / Wi-Fi of the PC for ten seconds: the job's "Updated" field says "bridge offline", and everything recovers when it is back. Leave the tab hidden for over a minute and come back: it reconnects at once.

