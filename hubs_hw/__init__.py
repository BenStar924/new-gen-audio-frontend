"""The console's hardware, as the backend sees it.

dev-server.py implements every rule of the API (API.md): calls, roles,
settings, engineering, carry-over. It never touches a pin or a bus itself.
Whenever something has to happen in the real world it calls the hardware
object, and the hardware reports what happened in the real world back
through poll(). That object is one of:

    mock   pretend hardware (mock.py): the demo, the tests, a laptop
    pi     the console's real hardware (pi.py), through the C layer in
           src/hardware (libhubshw.so)

Choose with  dev-server.py --hardware pi . To build the backend for real,
fill in pi.py: each method below says what it must do, and the methods still
to do are marked TODO there. Everything else already works and is checked by
contract-test.py, so the UI works the moment a method does.

Rules for implementations:
- Methods are called with the backend's lock held: keep them quick (well
  under 100 ms). Anything slow goes on a thread of your own.
- Return values are plain Python: dicts, lists, strings, numbers, booleans.
- Never raise for an ordinary failure. Report it: return False where a method
  returns a success flag, and put a code on the device (see poll()) so it
  shows on the Troubleshooting screen.
"""

import importlib


class Hardware:
    """The interface. Every method has a safe default, so an implementation
    can start empty and fill in one method at a time."""

    name = "base"

    # ---------------------------------------------------------------- lifecycle

    def start(self, site):
        """Called once, before the first request. `site` is the backend's view
        of the chain (see dev-server.py `Site`): read-only for the hardware
        except through poll()."""
        self.site = site

    def stop(self):
        """Called on shutdown: leave the amplifier muted and the mic off."""

    # ---------------------------------------------------------------- calls

    def connect_lane(self, lane_id, lane_number, volume, output, mic_live):
        """Start a call's audio: route this lane to this console, set the
        volume (0-100) and output ("speaker" or "headset"), then unmute the
        amplifier and set the mic. Return True if the audio path is up."""
        return True

    def disconnect(self, hold=False):
        """End the call: amplifier muted, mic off, and the lane released, or
        put on hold if `hold` (the lane then shows as held everywhere)."""

    def set_mic(self, live):
        """Mic on (True) or off (False) during a call."""

    def set_volume(self, percent):
        """Call volume, 0-100."""

    def set_output(self, output_id):
        """Switch the call to "speaker" or "headset"."""

    # ---------------------------------------------------------------- this console

    def outputs(self):
        """The outputs connected now, speaker first:
        [{"id": "speaker", "name": "Built-in speaker"}, {"id": "headset", ...}].
        Return None to let the backend keep its own list (the mock does)."""
        return None

    def heartbeats(self):
        """{"i2c": bool, "a2b": bool, "master_link": bool}: the links the
        status light watches (API.md, `console`). None: the backend keeps
        its own values (the mock does)."""
        return None

    def restart_lane_audio(self, lane_id, lane_number):
        """Restart one lane's audio (Troubleshooting, Master only). Return
        True if the restart started."""
        return True

    def restart_software(self):
        """Restart this console's software (Troubleshooting). Called after
        the reply has gone out."""

    def export_logs(self, filename, text):
        """Write the log to a USB drive. Return False if there is no drive."""
        return True

    def apply_engineering(self, console_id, param_id, value):
        """Apply one Engineering value (API.md, Engineering). console_id is
        None for a site-wide value. Called at start-up for every value too."""

    def set_brightness(self, percent):
        """Backlight, 0-100."""

    # ---------------------------------------------------------------- events

    def poll(self):
        """Called about ten times a second. Return what changed in the real
        world since the last call, as a list of events:

            ("lane", "lane-3", "ringing")   a lane's call state: idle,
                                            ringing, busy or held, as the
                                            Master Controller reports it
                                            (busy and held: other consoles)
            ("codes", "lane-3", [{"code": "MIC-FAIL", "severity": "error",
                                  "text": "Lane microphone not responding"}])
                                            a device's fault codes (replaces
                                            its list; [] clears it)

        The backend applies the rules (a call on a lane that stops existing
        ends, and so on). Return [] when nothing changed."""
        return []


def load(name, **options):
    """The hardware called `name` ("mock", "pi")."""
    try:
        module = importlib.import_module("hubs_hw." + name)
    except ImportError as exc:
        raise SystemExit("no hardware called %r (%s)" % (name, exc))
    return module.create(**options)
