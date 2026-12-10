# Dev mode

The whole app without TNG or a machine, on any computer with Python 3.8+. Use it to
try the interface, or a change to it, before it goes to the Pi.

```
python dev/run.py
```

Then open:

| Page | Address | What it is |
|---|---|---|
| Dashboard | http://localhost:8090 | The app, with a simulated machine running a job in a loop. |
| The machine | http://localhost:8090/dev | What you'd do at the machine: start a program loaded from the dashboard, stop it, set Z again. |
| Fake Home Assistant | http://localhost:8091 | The air-quality sensor and the shop devices the app reads and switches. |
| Fake Telegram | http://localhost:8092 | The bot's chat: its messages, photos and buttons. |

Ctrl+C stops everything. To try it on a phone, open the dashboard at this
computer's network address on port 8090 (the server prints it; the fake pages
stay on this computer).

## What you get

- **The machine:** `server.py --demo` runs a job in a loop: the position, the
  G-code line, progress, the Console, the E-stop (it holds for a few seconds,
  as if someone released it at the machine). It acts as TNG for loading
  programs: **Load into machine** (Surfacing, Surface more, Rotate, Trace outline, the Files tab)
  shows the program and the machine waits with it, as TNG does. Its page
  (`/dev`) has what you'd do at the machine:
  - **Start the loaded program** (it runs once, then waits again);
  - **Stop and wait** (the machine idle, to load something);
  - **Demo part, in a loop** (back to the start);
  - **Move the Z zero** by some mm, as if Z were touched off again: Surface
    more must then refuse to continue.
- **Camera:** when ffmpeg is installed, its test picture stands in for a
  webcam: the camera panel, the Telegram photos and the job timelapse all work.
  Without ffmpeg (or with `--no-camera`) there is no camera. With
  `--two-cameras` a second test picture (another pattern) is camera 2, to try
  the camera switch on the dashboard and `/camera`, `/photo` with two photos,
  and the camera for photos in Settings.
- **Home Assistant:** `dev/fake_ha.py` with a SEN55 sensor (PM1, PM2.5, PM4,
  PM10, VOC, NOx, temperature, humidity) and devices: an air filter (a fan, with
  a speed), a dust extractor plug, the ceiling light, a compressor that is
  unavailable, a radio and an on/off helper that are not set up in the app yet
  (to try adding them in Settings). Its page sets:
  - the air readings: **Clean**, **Raised** or **High** in one click, or one
    value at a time (the air alert, the rings' colours, the "Air quality high"
    Telegram message);
  - a device on, off or **unavailable**, or **remove** it (deleted in Home
    Assistant: "Not found");
  - **Offline**: every call fails, as when Home Assistant is down.
- **Telegram:** `dev/fake_telegram.py`. The bot's messages appear in its chat
  page: job started and finished, progress, the timelapse, the air alert. Type
  `/status`, `/photo`, `/devices` or `/help` (or press them under the text
  field), and press the buttons of the `/devices` message.
- **MQTT** stays off: set it up in Settings if you have a broker to try.

## Your real setup is safe

- Everything dev mode saves goes in `dev/data` (not part of git): settings,
  presets, the Feeds log, timelapses, the logs, and the Files folder (with a
  sample program). The `settings.json` next to `server.py` is never read or
  written.
- The app folder is your working copy, so in dev mode the System page doesn't
  update it (no `update.sh`, no rollback), and doesn't reboot or shut down the
  computer.
- The fakes listen on this computer only (127.0.0.1) and never reach the real
  Home Assistant or Telegram.

## Options

| Option | What it does |
|---|---|
| `--reset` | Start again from fresh dev settings: deletes `dev/data` first. |
| `--idle` | The machine waits instead of cutting its demo part (start it from `/dev`). |
| `--port 8190` | Another port for the dashboard; the fakes take the next two (8191, 8192). |
| `--data DIR` | Keep what it saves in DIR instead of `dev/data`: a second dev mode next to the first, or tests. |
| `--no-camera` | No test-picture camera. |
| `--two-cameras` | A second test-picture camera (camera 2). |

Dev mode won't start twice on the same data folder, and `--reset` won't delete
it while dev mode runs on it: stop that one first (Ctrl+C in its window).

The first start writes the dev settings: the machine named "Dev machine",
Home Assistant and Telegram pointed at the fakes, four shop devices, a
timelapse photo every 2 s. What you then change in Settings is kept until
`--reset`.

## How it works

`run.py` starts the two fakes and `server.py --demo` with:

| Variable | Value | Effect |
|---|---|---|
| `PCNC_DEV=1` | | Dev mode: no updates, no reboot or shut down. |
| `PCNC_DATA_DIR` | `dev/data` | Where the server keeps what it saves (default: next to `server.py`). |
| `PCNC_TELEGRAM_API` | `http://127.0.0.1:8092` | Where the bot's messages go (default: Telegram). |
| `PCNC_DEMO_IDLE=1` | with `--idle` | The demo machine starts waiting. |

and `--log-dir dev/data/logs --files-dir dev/data/files`, plus
`--camera-cmd "ffmpeg … testsrc2 …"` for the camera (and with `--two-cameras`
`--more-camera-cmd "ffmpeg … testsrc …"` for camera 2). Each fake also runs on
its own (`python dev/fake_ha.py 8091`), for example next to a server started
by hand.
