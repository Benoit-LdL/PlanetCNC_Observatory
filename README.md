<p align="center"><img src="media/icon_moon.png" alt="Observatory logo" width="160"></p>

# PlanetCNC Observatory

A fully <b>vibe-coded</b> web dashboard for a CNC machine running PlanetCNC TNG on a Raspberry Pi.
Open it from any device on the home network to watch the machine and the job.

![The dashboard during a job](media/webapp.gif)

What it does:

- Live position, feed, spindle, tool, job progress and time left.
- 3D view of the machine travel, toolpath, real tool shape and the tool's trace.
- G-code with the current line, a console of events, and a file manager for a folder on the Pi.
- G-code details in the file manager: a thumbnail of the toolpath, size, tools, dimensions, depth,
  an estimated time, and whether it fits the machine's travel.
- Live USB cameras (one or more), each also as its own page and as MJPEG/JPEG URLs.
- Telegram bot: job messages with photos, a timelapse per job, `/status`, `/photo`, `/devices`.
- Home Assistant: machine and Pi sensors over MQTT, SEN55 air quality and shop switches over the REST API.
- Feeds & steps: rewrite feeds, speeds, peck and step-down of a program per operation (experimental).
- Rotate: turn the loaded program on the stock by any angle (about Z), see it in the 3D view, and load
  it into the machine. The part keeps its place next to the work zero; the original file stays as it is.
- Surfacing: generate, simulate and load a program to flatten rough stock.
- Stock & Bit page: your stock materials and bits, used by Surfacing.
- Trace outline: one button on the Job card loads a short program that follows the outer edge of the
  loaded job in X and Y at the machine's current height, spindle off, using the bit sizes from the CAM
  program: see where it will cut on leftover stock before cutting. "Back to the job" loads the job again.
- System page: one-click app updates with rollback, OS package upgrades, reboot.
- Software E-stop.
- Viewer count next to the status, with the list of browsers on the System page.
- History page: every job with how it ended, its spindle RPM, spindle load and feed charts, the
  timelapse and a note; statistics per week and month.
- Maintenance reminders on the History page (lubrication, dust collector, spindle, hours per bit),
  also sent to Telegram.
- A warning when the Pi's disk fills up, in the console and on Telegram.

Deliberately left out:

- **No machine control** beyond switching E-stop on and loading a file
  (never while running). Starting, moving and releasing E-stop happen at the
  machine. The bridge inside TNG enforces this, not just the UI.
- **No password.** Anyone on the LAN can use it. Don't expose it to the internet.
- The dashboard E-stop goes through the network and TNG. It doesn't replace
  the machine's hardware E-stop.

## Screenshots

From dev mode (`python dev/run.py`): the demo with a fake Home Assistant, Telegram and shop devices, on a throwaway data folder.

![Desktop, night mode](media/screenshots/desktop.png)

| | |
|---|---|
| ![Day mode](media/screenshots/desktop-day.png) | ![Surfacing](media/screenshots/desktop-surfacing.png) |
| ![Settings](media/screenshots/desktop-settings.png) | ![System](media/screenshots/desktop-system.png) |

<table><tr>
<td width="25%"><img src="media/screenshots/mobile.png" alt="Phone"></td>
<td width="25%"><img src="media/screenshots/mobile-3d.png" alt="Phone, 3D"></td>
<td width="25%"><img src="media/screenshots/mobile-console.png" alt="Phone, console"></td>
<td width="25%"><img src="media/screenshots/mobile-settings.png" alt="Phone, settings"></td>
</tr></table>

Regenerate with `tools/screenshots.py` (on a PC with Chrome or Edge; its first lines say how to start dev mode for it).

## How it works

<details>
<summary>Diagram</summary>

```
Raspberry Pi
  PlanetCNC TNG
    └─ bridge/planetcnc_bridge.py   reads TNG state 5x/s
          │  ▲  (E-stop on, open file)
          ▼  │
  server.py  ◄── USB camera (ffmpeg)
          │
          ▼  http://<pi-address>:8080
  browsers on the LAN
```

</details>

- **Bridge** – runs inside TNG (only place with the `planetcnc` module). It
  reads what the server asks for, and refuses anything except reads, E-stop on
  and opening a G-code file while idle. It reloads itself when its file changes.
- **Server** – `server.py` + `observatory/`, Python standard library only.
- **Page** – `web/`. three.js comes from a CDN, so the viewing device needs
  internet for the 3D view; the Pi doesn't. Without it the dashboard works as
  usual and its 3D view says it is unavailable (the Surfacing page loads
  three.js up front and needs it to open). Browsers from 2020 on work (Safari 14,
  Chrome 80, Firefox 74); the dashboard and Surfacing need an import map (Safari 16.4,
  Chrome 89, Firefox 108).

Runtime files (not in git): `settings.json` (includes tokens/passwords,
mode 600), `logs/`, `timelapses/`, `tuning.json`, `surfacing_*.json`, `sent/`, `history/`, `maintenance.json`,
`outline/`, `outline_last.json`, `gcode_cache/`, `demo-data/` (what `--demo` saves).

For development without a machine: `python dev/run.py` (fake TNG, Home
Assistant and Telegram), see [dev/README.md](dev/README.md).

### Conventions

- Python standard library only (3.8+), and no build step: `web/` is served as it is.
- Never truncate UI text (no `text-overflow: ellipsis`): let it wrap.
- No `title=` tooltips for hover information: use the styled `.help-pop` popup
  (`web/tooltip.js` turns `title` attributes into it).
- Test with `python dev/run.py --data <a new scratch folder>`, and never with the real data or `dev/data`.
- Pages carry a Content-Security-Policy (`observatory/handler.py`): no inline scripts except the import map (allowed by its hash), no other script hosts. three.js is pinned (0.160.0) with `integrity` hashes in the import maps of `web/index.html` and `web/surfacing.html`: after changing the version, regenerate the four hashes (sha384 of each file from jsDelivr).

## Installation

Assumes user `mekanika`, app in `~/PlanetCNC_Observatory`, TNG profile in
`~/PlanetCNC/Profiles/Default`. Adjust if yours differ. Needs Python 3.8+,
git, and ffmpeg for the camera.

**1. Install and try the demo**

<details>
<summary>Commands</summary>

```bash
sudo apt install git ffmpeg
git clone --filter=blob:none https://github.com/Benoit-LdL/PlanetCNC_Observatory ~/PlanetCNC_Observatory
cd ~/PlanetCNC_Observatory
python3 server.py --demo      # prints the address to open; Ctrl+C to stop; saves in demo-data/, not in your real files
```

</details>

Keep it a git clone and don't edit files in it: updates depend on that. `--filter=blob:none` skips the old screenshots in the history (about 10 MB less to download and keep on the SD card); git fetches what a checkout needs when it needs it.

**2. Enable Python in TNG**

Find the library with `ls /usr/local/lib/libpython3* /usr/lib/*/libpython3*`
(install `libpython3-dev` if none). Enter its full path in TNG under
**Settings → Python Library**, press **Check**, restart TNG.

**3. Install the bridge**

<details>
<summary>Command</summary>

```bash
~/PlanetCNC_Observatory/update.sh
```

</details>

Copies `planetcnc_bridge.py` and `bridge_autostart.py` to `Profiles/Default/Scripts/`
and `Expr_WebMonitor.txt` to `Profiles/Default/Expr/`, which starts the bridge
when TNG starts. For another profile, set `PCNC_PROFILE=/path`: `update.sh`
writes that profile's path into the copy of `Expr_WebMonitor.txt`, and
`bridge_autostart.py` finds the bridge next to itself.

**4. Run the server as a service**

`/etc/systemd/system/planetcnc-web.service`:

<details>
<summary>planetcnc-web.service</summary>

```ini
[Unit]
Description=PlanetCNC Observatory
After=network-online.target
Wants=network-online.target

[Service]
User=mekanika
EnvironmentFile=-/etc/planetcnc-web.env
WorkingDirectory=/home/mekanika/PlanetCNC_Observatory
ExecStart=/usr/bin/python3 /home/mekanika/PlanetCNC_Observatory/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

</details>

<details>
<summary>Enable the service</summary>

```bash
sudo usermod -aG video mekanika
sudo systemctl daemon-reload
sudo systemctl enable --now planetcnc-web
```

</details>

`Restart=always` is required: the server exits after an update.

**5. Optional: OS upgrades and reboot from the System page**

<details>
<summary>Command</summary>

```bash
~/PlanetCNC_Observatory/tools/setup-sudo.sh          # or: setup-sudo.sh remove
```

</details>

Adds a sudoers rule for `apt-get update/upgrade` and `systemctl reboot/poweroff` only.

**6. Check**

Restart TNG. TNG's output window should say
`PlanetCNC web bridge: connected to http://127.0.0.1:8080`, and the dashboard
should show **Idle**, not **Offline**. Press the dashboard E-stop once while
idle to confirm it reaches TNG.

## Telegram

1. Create a bot with **@BotFather** (`/newbot`) and copy the token.
2. **Settings → Telegram**: paste the token, **Save**.
3. Send `/start` to the bot, then **Refresh** and **Use** your chat. For a
   group, add the bot to it and do the same there.
4. **Send test message**.

Messages are configurable per type (send / silent): job start, progress (by %
and/or time, replacing the previous one), pause, resume, E-stop, end, TNG lost,
Pi warnings, air quality high, Pi start/update/shutdown. A timelapse (~20 s
MP4) comes with the end message; the last 20 are kept in `timelapses/`.

Timelapse photos are due every 2 s by default (1 s to 1 min, under **Settings →
Telegram → Timelapse**). A due photo waits for the tool to be lifted above the
work (Z at the program's retract height, the lowest Z of its sideways G0
rapids), or is taken anyway after one more interval. Programs without G0
rapids or with G91 moves get photos on time only. The video averages each
photo with its neighbours, so the moving tool fades and the cut stays sharp.
Long jobs drop every other photo at 600, so disk use stays bounded.

The bot can't control the machine. `/devices` can switch the shop devices.
The Pi only makes outgoing connections; no port forwarding needed.

## Home Assistant

All under **Settings → Home Assistant**.

**MQTT (machine → HA).** Enter the broker (e.g. the Mosquitto add-on) address,
port and login, **Save**. The machine appears as a device via discovery:
status, job running, program, operation, progress, time left, tool, spindle,
feed, Pi health, network, and app version. Read-only. Plain MQTT, no TLS.

**REST API (HA → dashboard).** Enter the HA URL and a long-lived access token. Then:

- **Air quality:** the SEN55 entity prefix (e.g. `sensor.smart_sen55`). Shows
  PM, VOC, NOx rings in the menu, with alerts.
- **Shop devices:** pick up to 12 switches, lights or fans to toggle from the top bar. A fan with presets in Home Assistant (an air purifier's Auto, Sleep, Turbo...) also gets its presets there.

**Camera.** Add an **MJPEG IP Camera** integration with
`http://<pi-address>:8080/api/camera.mjpg` and `/api/camera.jpg` as still image
(add `?cam=2` for camera 2).

**More cameras.** Settings → Camera → add a camera. Each has its own device, size and frame rate;
the dashboard switches between them and `/camera?cam=2` shows one on its own. Two USB cameras on
a Pi share its USB bandwidth: use a lower size or frame rate if one stops.

## Updating

From the **System** page (**Update** / **Roll back**; refused while a job
runs), or over SSH:

<details>
<summary>Commands</summary>

```bash
~/PlanetCNC_Observatory/update.sh            # or: update.sh rollback
sudo systemctl restart planetcnc-web
```

</details>

Use `update.sh`, not `git pull`: it also copies the bridge into TNG. The
bridge reloads itself; restart TNG only if `bridge_autostart.py` changed.

## Server options

Pass on the `ExecStart` line, or as variables in `/etc/planetcnc-web.env`
where listed. Settings made in the page take precedence.

| Option | Env | Default | |
|---|---|---|---|
| `--port` | | 8080 | |
| `--host` | | 0.0.0.0 | |
| `--token` | `PCNC_TOKEN` | – | Shared secret with the bridge (`token` in `observatory_bridge.json`). Only for a remote bridge. |
| `--camera` | `PCNC_CAMERA` | auto | Device, `auto` or `none`. |
| `--camera-size` | | 1280x720 | |
| `--camera-fps` | | 15 | |
| `--camera-cmd` | `PCNC_CAMERA_CMD` | – | Command writing MJPEG to stdout, e.g. `rpicam-vid -t 0 -n --codec mjpeg -o -`. |
| `--more-camera-cmd` | | – | The same for camera 2 (then 3...); may be given several times. |
| `--files-dir` | `PCNC_FILES_DIR` | auto (Desktop, else the home folder) | `none` hides the Files tab. Settings can move it to a folder below your home folder or on a USB drive (never the home folder itself, a hidden folder, or the app's or TNG's profile folder): anyone on the network can read and replace what is in it. Any other folder is chosen here. |
| `--allow-host` | | – | Another DNS name you open the page by (a name from your router, Tailscale...); may be given several times. IP numbers, names without a dot (`pi`, `localhost`, the Pi's name) and private names (`*.local`, `*.lan`, `*.home.arpa`, `*.ts.net`...) always work; any other name gets a 421 that says so. |
| `--line-offset` | | 0 | Fix a G-code highlight that's always off by one. |
| `--log-dir` | `PCNC_LOG_DIR` | logs/ | `none` logs to the journal only. |
| `--log-max-mb` | | 50 | |
| `--log-keep-days` | | 30 | |
| `--debug` | | off | Detailed logging. |
| `--demo` | | off | Simulated machine. |
| | `PCNC_DATA_DIR` | app folder | Environment only: where settings, history and the other runtime files are kept. |
| | `PCNC_PROFILE` | `~/PlanetCNC/Profiles/Default` | Environment only: the TNG profile folder (`update.sh` and the server). |

Bridge settings (another server address, a token) go in
`Profiles/Default/Scripts/observatory_bridge.json`, next to the bridge script,
which `update.sh` never overwrites (the bridge picks up a change within a few
seconds):

```json
{"server_url": "http://192.168.1.20:8080", "token": "same as --token"}
```

Don't edit `planetcnc_bridge.py` in the profile: every update replaces it.
An edit of `SERVER_URL` or `TOKEN` made there earlier is moved into this file
by the next `update.sh`.

## Running the tests

Standard library only, offline, about a second:

```
python -m unittest discover -s tests -v
```

They compile every module, check that no syntax newer than Python 3.8 is used, and start the server in
dev mode on a free port in 19380-19399 (temporary data folder, no camera) to check `/api/state`, a
settings round trip, HEAD refusal on `/api/events`, the bridge's token and path containment. GitHub
Actions (`.github/workflows/ci.yml`) runs them on Python 3.8 and the current 3.x, plus `flake8` with the
`.flake8` config (errors only for now).

## Logs

**Settings → Logs** in the page, `logs/server.log` on the Pi, or
`journalctl -u planetcnc-web -f`. A status line is written every 5 minutes.
Rotation and cleanup are automatic.

## Troubleshooting

| Symptom | Check |
|---|---|
| **Offline** everywhere | TNG's output window: no bridge line → Python Library not set; "rejected" → token mismatch; "cannot reach" → server not running. |
| **Offline** on one device / tab won't load | Browsers allow 6 connections per server; a dashboard tab uses 2. Close some tabs. |
| Page doesn't open | `systemctl status planetcnc-web`, `journalctl -u planetcnc-web -n 50`. |
| 3D view says it is unavailable | Viewing device has no internet (three.js CDN); the rest of the dashboard works. Reload once it is online. |
| Only a small grid | Set TNG motor limits (Settings → Motors → Limits). |
| No camera | `ls /dev/video*`, `pcnc.camera` lines in the log, **Rescan** in Settings. |
| Update blocked | Files edited in the repo: `git status`, `git checkout -- <file>`. |
| "not allowed" on upgrade/reboot | Run `tools/setup-sudo.sh`. |
| Random Pi issues | Look for `under-voltage`: use a better power supply. |
| Telegram "Unauthorized" / "Conflict" | Token wrong or revoked / same token used by another program. |
| MQTT connected but no device | HA MQTT integration needs discovery on, same prefix. |

## Uninstalling

<details>
<summary>Commands</summary>

```bash
sudo systemctl disable --now planetcnc-web
sudo rm /etc/systemd/system/planetcnc-web.service /etc/sudoers.d/planetcnc-web
rm ~/PlanetCNC/Profiles/Default/Expr/Expr_WebMonitor.txt
rm -f ~/PlanetCNC/Profiles/Default/Scripts/{planetcnc_bridge.py,bridge_autostart.py,observatory_bridge.json}
rm -rf ~/PlanetCNC_Observatory
```

</details>

Then restart TNG.

## License

MIT, see [LICENSE](LICENSE). The bundled fonts keep their own licenses (see `web/fonts/`).
