# Putting the UI on the Pi — quick start

How to run this UI on the bench Pi Zero 2 W (`HUBSOperatorConsole`) for a
demo, with the reference backend standing in for the real one. Nothing here
changes the Pi's existing `~/operatorconsole` folder or the `hwtest` hardware
check.

**Before you start:** the Pi needs `cog` and `cage` installed (the bench Pi
already has them) and Python 3.7 or newer (any recent Raspberry Pi OS).

## 1 · Copy the package onto the Pi

Build the package on any computer with this repo (`./make-release.sh`), or use
the `hubs-audio-ui-<version>.tar.gz` you were sent. Then, from that computer:

```sh
scp hubs-audio-ui-1.0.0.tar.gz hubs@10.0.0.59:~
```

On the Pi, over SSH (`ssh hubs@10.0.0.59`):

```sh
tar xzf hubs-audio-ui-1.0.0.tar.gz
cd ~/hubs-audio-ui-1.0.0 && sha256sum -c --quiet SHA256SUMS
```

This creates `~/hubs-audio-ui-1.0.0`. The checksum command prints nothing if
the copy arrived intact.

## 2 · Start the backend (SSH is fine), and leave it running

```sh
cd ~/hubs-audio-ui-1.0.0
python3 dev-server.py
```

You should see `HUBS Audio mock backend (API v2) on http://127.0.0.1:8000`.

**Don't use `python3 -m http.server` for this UI.** It serves the pages but
not the `/api` the UI needs, so the screen would show a red status light and
no lanes. `dev-server.py` serves both.

Options:

| Option | Effect |
| --- | --- |
| `--lanes 4` | Number of lanes |
| `--consoles 2` | Number of consoles |
| `--login-required` | Start at the Locked screen |
| `--role operator` | Be an Operator console (no Settings or Engineering) |
| `--demo` | Lanes ring by themselves |

## 3 · Launch the kiosk on the Pi itself (its own screen and keyboard, not SSH)

Clear the browser cache first. Otherwise Cog can keep showing the old UI.

```sh
rm -rf ~/.cache/cog ~/.cache/wpe* ~/.local/share/cog
cage -- cog http://127.0.0.1:8000
```

`cage` is for the bench, so a mouse cursor is visible; production runs bare
`cog`. The UI scales itself to the panel (1.25× on the Waveshare 7"
1024×600).

**To stop:** press Ctrl+C where cage is running (or run `pkill cog` over SSH),
then press Ctrl+C in the backend's session.

**If the page is blank or unstyled:** the WPE cache is stale.

```sh
pkill cog ; rm -rf ~/.cache/cog ~/.cache/wpe* ~/.local/share/cog
```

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
| Developer password | 9999 (long-press the logo on Troubleshooting) |
| Engineering code | 2468 (Troubleshooting → Engineering) |

## Preview from your own computer (optional)

While step 2 is running, forward the port over SSH:

```sh
ssh -L 8000:127.0.0.1:8000 hubs@10.0.0.59
```

Then open <http://127.0.0.1:8000> in a browser on your computer. It is the
same UI and backend the Pi is running.

## The hardware smoke test is unchanged

`cd ~/operatorconsole && sudo ./hwtest`, as before. It and the demo UI are
independent: run whichever you're testing. Neither starts at boot. For
autostart, see `deploy/install.sh` and HANDOFF.md.
