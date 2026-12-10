# Putting the UI on the Pi — quick start

How to run this UI on the bench Pi Zero 2 W (`HUBSOperatorConsole`) for a
demo, with the reference backend standing in for the real one. Nothing here
changes the Pi's existing `~/operatorconsole` folder or the `hwtest` hardware
check.

**Before you start:** the Pi needs `cog` and `cage` installed (the bench Pi
already has them) and Python 3.7 or newer (any recent Raspberry Pi OS).

Below, `PI` stands for the Pi's address: `10.0.0.59` on the office network,
or the address it gets on a laptop's hotspot (such as `192.168.137.67`).

## 1 · Copy the package onto the Pi

Build the package on any computer with this repo (`./make-release.sh`), or use
the `hubs-audio-ui-<version>.tar.gz` you were sent. Then, from that computer
(PowerShell or a terminal, in the folder holding the file):

```sh
scp hubs-audio-ui-1.0.0.tar.gz hubs@PI:~
```

On the Pi, over SSH (`ssh hubs@PI`):

```sh
rm -rf ~/hubs-audio-ui-1.0.0
tar xzf hubs-audio-ui-1.0.0.tar.gz
cd ~/hubs-audio-ui-1.0.0 && sha256sum -c --quiet SHA256SUMS
```

This creates `~/hubs-audio-ui-1.0.0` (the `rm` clears an older copy first).
The checksum command prints nothing if the copy arrived intact.

## 2 · Start it at power-on (recommended)

One command sets the Pi to start the backend and show the UI full screen
every time it powers on:

```sh
cd ~/hubs-audio-ui-1.0.0
sudo ./deploy/autostart.sh install --demo-controls
sudo reboot
```

After the reboot the screen shows the HUBS Audio loading screen, then the
console. `--demo-controls` opens the demo controls (section 4) to other
devices on the network. Other options, which can be combined:

| Option | Effect |
| --- | --- |
| `--splash` | A navy HUBS Audio screen from the moment the Pi powers on until the console appears: no rainbow square, no boot text, no login prompt flashing up. The first time needs an internet connection (it installs Raspberry Pi OS's splash package) |
| `--screen 1024x600` | Only if the bottom or right of the UI is cut off (see section 5) |
| `--lean` | Turns off background services a console doesn't need (Windows file sharing, printing, modem manager), which free memory and keep the UI quick. `remove` turns them back on |
| `--hardware pi` | Uses the console's real hardware instead of pretend hardware (builds the hardware library during install). Only once the backend engineer's hardware code is ready; see HANDOFF.md |
| `--protect` | Makes the SD card read-only from the next boot, so a power cut can't corrupt it. See "Protecting the SD card" below before using it |

**Speed:** every install sets the browser to draw with the processor rather
than the Pi's graphics chip (on the bench Pi Zero 2 W the graphics chip took
0.5-1.3 s to paint each screen), and keeps the processor at full speed. Both
are in `/etc/default/hubs-kiosk` and the `hubs-cpu-speed` service; `remove`
undoes them. To see how quickly taps draw: use the screen for a minute, then
`curl -s http://127.0.0.1:8000/api/app-log | grep -o '"tap [^"]*"'`.

The mouse pointer is hidden on the kiosk. To show it (say, to demo with a
mouse), set `KIOSK_CURSOR=show` in `/etc/default/hubs-kiosk` and run
`kiosk restart`.

To update: copy and unpack the new package (section 1), then run the same
`install` command again. To undo all of it: `sudo ./deploy/autostart.sh remove`.

### Getting back to a command prompt

The UI never locks you out. Any of these works:

| Where you are | What to do |
| --- | --- |
| At the Pi, with a keyboard | **Ctrl+Alt+F2** shows a login prompt. **Ctrl+Alt+F7** goes back to the UI |
| Over SSH | `kiosk stop`: the UI closes and the login prompt shows, until the next boot |
| Over SSH | `kiosk off`: the UI stays off at every boot, until `kiosk on` |
| No keyboard, no network | Put the SD card in a computer and create an empty file named `no-kiosk` on its boot partition (the drive that opens on Windows). The next boot skips the UI. Delete the file to bring it back |

Other `kiosk` commands: `kiosk start`, `kiosk restart`, `kiosk status`, and
`kiosk log` (what the backend and UI last printed).

**If the screen ever freezes,** it fixes itself: a watchdog notices when the
UI stops talking to the backend for about 30 seconds and restarts it. You'll
see `the screen hasn't updated ... restarting it` in `kiosk log`.

### Protecting the SD card

With `--protect` (or `kiosk protect on` later), the Pi runs read-only: every
change made while it runs is kept in memory and thrown away at the next boot.
Pulling the power can't corrupt the card, which is what you want for a
console in a drive-thru. The catch: nothing you install or change sticks
either. To update or change settings:

```
kiosk protect off
sudo reboot
# ...update or change things...
kiosk protect on
sudo reboot
```

`kiosk protect` on its own says whether it's on. Turning it on the first time
needs an internet connection (Raspberry Pi OS installs a small package for
it).

Backend options for the autostart (such as `--lanes 4`, `--login-required` or
`--demo`) go in `/etc/default/hubs-backend`; run `kiosk restart` after
changing them.

## 3 · Or run it by hand

Stop the autostart first if it's installed (`kiosk stop`). Start the backend
(SSH is fine), and leave it running:

```sh
cd ~/hubs-audio-ui-1.0.0
python3 dev-server.py --host 0.0.0.0
```

You should see `HUBS Audio backend (API v2), mock hardware, on http://0.0.0.0:8000`.

**Don't use `python3 -m http.server` for this UI.** It serves the pages but
not the `/api` the UI needs, so the screen would show a red status light and
no lanes. `dev-server.py` serves both.

Options:

| Option | Effect |
| --- | --- |
| `--host 0.0.0.0` | Lets a laptop or phone open the demo controls (section 4) |
| `--lanes 4` | Number of lanes |
| `--consoles 2` | Number of consoles |
| `--login-required` | Start at the Locked screen |
| `--role operator` | Be an Operator console (no Settings or Engineering) |
| `--demo` | Lanes ring by themselves |

Then launch the kiosk **on the Pi itself** (its own screen and keyboard, not
SSH), clearing the browser cache first so Cog can't show an old copy:

```sh
rm -rf ~/.cache/cog ~/.cache/wpe* ~/.local/share/cog
cage -- cog http://127.0.0.1:8000
```

With the autostart installed, the same thing without a mouse pointer:
`XCURSOR_PATH=/usr/local/lib/hubs-audio-ui/cursors cage -- cog "http://127.0.0.1:8000/?cursor=none"`

**To stop:** press Ctrl+C where cage is running (or run `pkill cog` over SSH),
then press Ctrl+C in the backend's session.

## 4 · Demo controls: make a lane ring

There are no real lanes on the bench, so calls are made from a control page.
With the backend started with `--host 0.0.0.0` (or installed with
`--demo-controls`), open this on a laptop or phone on the same network:

```
http://PI:8000/demo
```

Tap **Ring** on a lane and the console shows it ringing; tap the lane on the
console to answer. The page also sets lanes busy (in a call on another
console), on hold, idle or faulty, and switches login on and off.

## 5 · If part of the UI is cut off

The UI sizes itself to the screen the browser reports. The loading screen
shows that size in small text under "Starting…" (for example
`Screen 1024 × 600`). The Waveshare 7" panel is **1024 × 600**.

- **It says 1024 × 600, but the bottom is still cut off:** tell the
  developer. That shouldn't happen.
- **It says something bigger, such as 1024 × 768 or 1280 × 720:** the Pi is
  sending the panel a bigger picture than it shows. The cleanest fix is to
  set the Pi's video mode to the panel's: add this, with a space before it,
  to the end of the single line in `/boot/firmware/cmdline.txt`, then reboot:

  ```
  video=HDMI-A-1:1024x600@60
  ```

  Or tell the UI the visible size instead. With the autostart, run
  `sudo ./deploy/autostart.sh install --screen 1024x600`. By hand, open
  `http://127.0.0.1:8000/?screen=1024x600` in Cog.

## Demo logins and codes

These all come from `dev-server.py`. They are placeholders, not real
credentials.

| What | Value |
| --- | --- |
| Login | Off by default: every console is the built-in **Hamilton Audio** owner |
| Teller | Alex Teller, PIN 1111 |
| Technician | Sam Tech, PIN 2222 |
| Admin | Pat Admin, PIN 3333 |
| Owner | Jo Owner, PIN 4444 |
| Developer password | 9999 (hold the "Troubleshooting" heading for 2 s on the Troubleshooting screen) |
| Engineering code | 2468 (Troubleshooting → Engineering) |

## Preview from your own computer (optional)

With the backend started with `--host 0.0.0.0`, open <http://PI:8000> in a
browser on your computer. Without it, forward the port over SSH first
(`ssh -L 8000:127.0.0.1:8000 hubs@PI`) and open <http://127.0.0.1:8000>. It
is the same UI and backend the Pi is running.

## The hardware smoke test is unchanged

`cd ~/operatorconsole && sudo ./hwtest`, as before. It and the demo UI are
independent: stop the UI (`kiosk stop`) before running whichever you're
testing. For the production deployment units, see `deploy/install.sh` and
HANDOFF.md.
