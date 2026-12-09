# HUBS Audio console — backend handoff

**Front end: UI v1.0.0 · API contract v2.**

The front end is done, and so is most of the backend: `dev-server.py`
implements every rule of the API and passes the whole contract test. What is
left is the hardware. The contract itself, field by field, is [API.md](API.md).

## Start here: fill in the hardware

The backend never touches a pin or a bus. Whenever something must happen in
the real world it calls a **hardware object** (`hubs_hw/`), and the hardware
reports what happened through `poll()`:

| File | What it is |
| --- | --- |
| `hubs_hw/__init__.py` | The interface: every method, what it must do, and the rules (be quick, never raise for an ordinary failure, report faults as codes) |
| `hubs_hw/mock.py` | Pretend hardware: the demo, the tests, a laptop. Records every call; `GET /api/sim/hardware` shows them |
| `hubs_hw/pi.py` | The real console: its own hardware (amplifier mute, mic, volume, backlight) through the C layer in `src/hardware`, built as `libhubshw.so`, and the Master Controller by I2C messages. What's left is marked `TODO(...)` |
| `hubs_hw/protocol.py` | **The message format.** The only file that knows the bytes |

**How the console talks to the Master Controller:** the backend writes an I2C
message to the console's A2B transceiver, and the A2B network (already done;
nothing here touches it) carries it to the Master Controller. The Master
Controller's messages come back the same way. So:

| Console sends | When |
| --- | --- |
| `call` (lane) | A lane is tapped: answer it if it's ringing, otherwise call it |
| `hold` / `hangup` (lane) | Hold or Hang up during a call |
| `restart_audio` (lane) | Troubleshooting → Restart lane audio (Master Console) |
| `ping` | Nothing heard for 2 s: "are you there?" |

| Console receives | Effect |
| --- | --- |
| `lane_state` (lane, idle / ringing / busy / held) | The lane key's light; busy and held are other consoles' calls |
| anything (or `pong`) | The link is up: the status light's `a2b` and `master_link` stay green; 5 s of silence turns them red |

Lanes are named by their place on the chain (`lane-3` → 3), not the number a
site shows (Settings can renumber them). The lane mux in `src/hardware`
(`hw_select_lane`) isn't used: the Master Controller connects lane audio.

The TODOs, roughly in order of value:

1. **`TODO(protocol)`** in `protocol.py`: the real message format (I2C address, registers, bytes). The layout there now is a placeholder. Once it's right, calls, hold, hang-up, lanes ringing, other consoles' calls and lane audio restarts all work; nothing else needs to change.
2. **`TODO(xvf3800)`**: the volume register (`hw_set_volume` in `src/hardware/i2c.c`) and the Engineering parameters.
3. **`TODO(audio-routing)`** and **`TODO(headset-detect)`**: speaker/headset switching, and offering the headset only while it's plugged in.
4. **`TODO(usb)`**: mounting a USB drive for the log export.

Each unfinished one reports itself honestly, as a fault code on the
Troubleshooting screen, rather than pretending to work.
`tests/pi_hardware_test.py` checks all of it against a fake Master Controller
(the bus kept in memory); add a case there when you change the protocol.

**The loop:**

```sh
# on the Pi
sudo apt install cmake libgpiod-dev
cmake -S . -B build && cmake --build build --target hubshw
python3 tests/pi_hardware_test.py           # the message path, against a fake Master Controller
python3 dev-server.py --hardware pi          # add --sim to still drive lanes from /demo
python3 contract-test.py --bench --dev-password 9999 --engineering-code 2468   # needs the Master Controller up
```

On a laptop, `python3 dev-server.py` runs the same backend on the mock, and
`tools/build-libgpiod.sh` builds libgpiod v2 where the distribution has only
v1. CI builds the C layer and runs `tests/pi_hardware_test.py` against it.

To put it on the console at boot: `sudo ./deploy/autostart.sh install --hardware pi`
(it builds `libhubshw.so` itself). PI-QUICKSTART.md has the rest.

**Still the backend's job, beyond hardware:** keeping users, settings and
Engineering values on disk (they're in memory now and reset on restart),
and the real engineering code.

## Writing your own backend instead

If the team needs a different language or server, everything below still
applies: it's the contract, in the order to build it. `api-examples/` has
real request/reply pairs to compare against, the contract test prints your
progress in this build order, and `autostart.sh install --backend "<command>"`
runs your program in place of `dev-server.py`.

## The boundary

```
Cog (fullscreen, tty1)  ──HTTP──▶  127.0.0.1:8000  ──▶  your backend
                                    ├── /            static files from www/
                                    └── /api/...     JSON, see API.md
```

One process serves **both** the static UI (`www/`) and `/api` on the same
origin. The UI uses relative URLs, so that isn't optional. Bind to loopback
only.

`www/` needs no build step on the device. The CSS is prebuilt, so the files in
`www/` go on the device exactly as they are.

## "Done" means the contract test passes

```sh
python3 contract-test.py                                  # read-only: safe on any unit
python3 contract-test.py --bench --dev-password <pw>      # bench system ONLY
python3 contract-test.py --bench --user "<admin>" --pin <pin>   # when login is required
```

`--bench` **places a real call** on an idle lane and changes settings (and puts
them back). Never run it on a site in service. It never creates users, restores
a backup, restarts lane audio, or reboots.

`dev-server.py` passes all of it in every mode: Master and Operator, locked,
teller and technician sessions, and 15 lanes. When yours passes, the UI works
against it.

## Build order

Each step makes more of the UI work, and you can watch it happen on the screen.

1. **Serve `www/`** with `Cache-Control: no-store`. The page loads, and the
   status light is red ("No response from the console backend").
2. **`GET /api/status`** with `"api": 2`, `console`, and `devices`, and
   `session.login_required: false` plus the built-in user. The lane grid
   renders.
3. **Calls**: `/api/call`, `/hangup`, `/hold`, `/mic`, `/volume`, `/output`.
   One-touch connect, the Active Call screen, and the LED states.
4. **Troubleshooting**: `codes` and `health` on devices, the heartbeats in
   `console`, `/api/logs/export`, `/api/help` with page images,
   `/api/reboot`, and `/api/lane/restart-audio`.
5. **Developer**: `/api/auth`, and `POST`/`GET /api/app-log`.
6. **Engineering (Master only)**: `/api/auth` with scope `engineering`,
   `GET /api/engineering`, and `/api/engineering/param`, `/defaults` and
   `/lock`. Start with the placeholder parameter list, then swap in the
   audio team's.
7. **Settings (Master only)**: `GET /api/settings`, then the `/api/settings/*`,
   `/api/users*`, and `/api/config/*` commands, plus `status.sync`.
8. **Login**: `login_required: true` (switched by the Engineering parameter
   `login_required`, never from Settings), `/api/login/check`, `/api/login`,
   and `/api/lock`.
9. **Master Controller integration**: roles, the other consoles' lanes as
   `busy`/`held`, and ringing on every console.

## Rules API.md states that are easy to miss

1. **The backend enforces every permission.** The UI hides what a user can't
   use, but a hidden button isn't security. Enforce the capability table in
   API.md.
2. **States are from this console's point of view.** A lane in a call on
   another console is `busy` here and `active` there. Never tell the UI *which*
   console has it.
3. **Hold hangs up.** `POST /api/call/hold` ends this console's audio and leaves
   the lane `held` on every console, until anyone calls it again.
4. **No call means no audio path.** Boot with nothing routed, and never restore
   a call across a restart.
5. **A call suppresses the lock.** Refuse `/api/lock` and `/api/reboot` with
   `409` while a call is up.
6. **Don't let login lock everybody out.** Refuse to turn on `login_required`
   (`409`) until a non-built-in admin or owner account exists.
7. **Status codes:** `400` malformed (reject; never clamp), `403` not allowed,
   `404` unknown, `409` not possible right now. Every error body is
   `{"error": "..."}` and **the UI shows that text to the operator**, so write
   it for a teller.
8. **PINs never leave the backend**: store them hashed, and don't put them in
   `/api/settings`. The same goes for the developer password and the
   engineering code.
9. **`/api/status` is polled every second.** Keep it cheap, and never block on
   hardware inside it.
10. **The UI uses `now`** for timers and the clock, so send the Master
    Controller's time.

## Reference implementations

- **`dev-server.py`** + **`hubs_hw/`**: all of API v2 in one Python file, on
  pretend or real hardware. It's the easiest place to read what each endpoint
  does, including every guard and error message.
- **`api-examples/`**: real exchanges with it, request and reply, recorded by
  `tools/record-api-examples.py`.
- **`src/`** (C, libmicrohttpd + libgpiod v2): implements the **old API v1**.
  Use it for the hardware side only: pin map, mute-first ordering, atomic
  config writes, and a traversal-safe static server. See README.

## Deploying on the device

**Bench demos** use `deploy/autostart.sh` (see PI-QUICKSTART.md): the
reference backend plus the kiosk, with a freeze watchdog, an optional lean
mode and optional read-only SD card. Two things for the real backend:

- **`GET /api/health`** (API.md, Kiosk watchdog) is what the watchdog reads.
  It's optional, but without it a frozen screen stays frozen.
- **With the SD card protected** (read-only, overlay file system), anything
  the backend writes to disk is gone at the next boot. Settings, users and
  logs that must survive need a writable place, such as a separate data
  partition, or protection left off.

**Production units:**

```sh
sudo ./deploy/install.sh                       # UI + kiosk unit
sudo ./deploy/install.sh --with-backend-unit   # also the backend unit template
sudo reboot
```

- **`operatorconsole-kiosk.service`** runs Cog fullscreen on tty1 with no login
  prompt. It waits for port 8000 and doesn't name the backend's unit, so yours
  can be called anything.
- **`operatorconsole.service`** is a template. Point its `ExecStart` at your
  backend.
- **After updating `www/`,** run `install.sh` again. It clears Cog's caches.
- To stage files without a device: `./deploy/install.sh --destdir /tmp/stage`.

## Display requirements

- **Panel:** landscape, **800×480 or larger**. Production is the Waveshare 7"
  HDMI LCD (C) at 1024×600. The UI scales itself to fill the panel. Portrait
  and smaller panels are not supported (the Active Call screen does not fit).
- **Per-device scaling:** for a panel that isn't 7-inch, set
  `CONSOLE_PANEL_INCHES` (its diagonal) in the kiosk unit; `CONSOLE_SCALE`
  sets an exact factor, and `CONSOLE_SCREEN=1024x600` fits the UI into that
  box if a panel cuts off the bottom or right edge. All are read by `kiosk.sh` and passed to the UI in
  its URL; the backend is not involved.
- **Supported sizes:** listed in README → Display. CI checks every screen at
  each of them, with `npm run test:screens`.
- **Mounting rotated:** rotate the display (Cog DRM `rotation` parameter) and
  the touch input (libinput calibration matrix) at the OS level, never in the
  UI. Steps are in README → Display.

## Open items (need a decision; the UI has a placeholder)

| Item | UI today |
| --- | --- |
| Full permission matrix | Provisional `CAPABILITIES` table (API.md) |
| Hamilton's 16 lane LED colours | 16 placeholder colours in `LANE_COLORS` (`app.js`) and `LANE_COLORS` (`dev-server.py`) |
| Master Console cue (subtle, non-text) | Tiny lavender dot in the corner of the logo plate |
| Answering from Locked without a PIN | Behind `features.answer_without_pin` (off); gives a restricted call |
| Manual lock / switch user | Not provided. Auto-lock only |
| Log export and config backup transport (USB? A2B SPI?) | `409` with a reason when there's nowhere to write |
| Audio tuning parameters (Tier 1 and any chip settings) | The Engineering screen draws whatever list the backend sends; the reference backend ships 8 placeholders (API.md, Engineering) |
| Engineering code | Placeholder `2468` in `dev-server.py`; set the real one at install, and never send it to the UI |
| Terminal on the Developer screen | Explains that the backend must provide it |
| Timer lengths (idle, auto-lock, developer) | `TIMERS` in `app.js`, inside the stated ranges |
| Nightly restart / resync | Backend job; not in the UI |
| Customer branding | Built but behind `features.customer_branding` (off) |

## Changing the contract

Change `api` in the backend and `API_VERSION` in `www/app.js` **together**, and
update API.md and `contract-test.py` in the same change. If the two sides
disagree, the UI's status line says "Backend API vN, this UI needs vM".
