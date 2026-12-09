"""The console's real hardware, through the C layer in src/hardware.

Build the C layer as a shared library on the Pi first:

    sudo apt install cmake libgpiod-dev
    cmake -S . -B build && cmake --build build --target hubshw
    # -> build/libhubshw.so (or set HUBS_HW_LIB to where you put it)

then run the backend with  python3 dev-server.py --hardware pi .

What already works, through src/hardware: the amplifier mute, the mic, the
lane mux (lanes 1-4), the backlight, and the I2C heartbeat. What is still to
do is marked TODO below; each one says what it needs. Until a TODO is done,
the method reports that honestly (a fault code on this console, shown on the
Troubleshooting screen) rather than pretending: a control that claims success
without changing anything is worse than one that says it can't.
"""

import ctypes
import glob
import os
import threading
import time

from hubs_hw import Hardware

AD2437_BASE = 0x68     # the A2B transceiver's own registers (hw.h)
AD2437_BUS = 0x69      # answers only when this transceiver is the main node
MUX_LANES = 4          # HW_MUX_LANES: two select lines address four lanes
HEARTBEAT_EVERY = 2.0  # seconds between I2C probes


def _find_library():
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [os.environ.get("HUBS_HW_LIB", "")] + [
        os.path.join(here, "..", "build", "libhubshw.so"),
        os.path.join(here, "..", "libhubshw.so"),
        "/usr/local/lib/libhubshw.so",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return os.path.abspath(path)
    raise SystemExit("libhubshw.so not found: build it (see hubs_hw/pi.py) or set HUBS_HW_LIB")


class PiHardware(Hardware):
    name = "pi"

    def __init__(self):
        lib = ctypes.CDLL(_find_library())
        for fn, args in (("hw_init", []), ("hw_set_mute", [ctypes.c_bool]),
                         ("hw_set_mic", [ctypes.c_bool]), ("hw_set_led", [ctypes.c_bool]),
                         ("hw_select_lane", [ctypes.c_int]), ("hw_set_volume", [ctypes.c_int]),
                         ("hw_set_brightness", [ctypes.c_int]), ("hw_i2c_probe", [ctypes.c_uint8])):
            getattr(lib, fn).argtypes = args
            getattr(lib, fn).restype = ctypes.c_int
        lib.hw_present.restype = ctypes.c_bool
        lib.hw_shutdown.restype = None
        self.lib = lib
        self.events = []
        self.codes = {}                 # device id -> {code: entry}, ours only
        self.links = {}
        self.next_heartbeat = 0

    # ---------------------------------------------------------------- helpers

    def _code(self, device_id, code, severity=None, text=""):
        """Raise (severity set) or clear (None) one of our fault codes."""
        mine = self.codes.setdefault(device_id, {})
        if severity is None:
            if code not in mine:
                return
            del mine[code]
        else:
            entry = {"code": code, "severity": severity, "text": text}
            if mine.get(code) == entry:
                return
            mine[code] = entry
        self.events.append(("codes", device_id, list(mine.values())))

    def _console(self):
        return self.site.console_id

    # ---------------------------------------------------------------- lifecycle

    def start(self, site):
        Hardware.start(self, site)
        if self.lib.hw_init() != 0:
            self._code(self._console(), "HW-INIT", "error", "Hardware didn't start (see the backend log)")
        if not self.lib.hw_present():
            self._code(self._console(), "HW-ABSENT", "error",
                       "No console hardware found: is this the console's Pi?")

    def stop(self):
        self.lib.hw_set_mute(True)
        self.lib.hw_set_mic(False)
        self.lib.hw_shutdown()

    # ---------------------------------------------------------------- calls

    def connect_lane(self, lane_id, lane_number, volume, output, mic_live):
        # Muted while the path changes: switching the mux live pops.
        self.lib.hw_set_mute(True)
        if self.lib.hw_select_lane(lane_number) != 0:
            # TODO(a2b): lanes beyond the two-line mux go over the A2B chain
            # (AD2437 at AD2437_BUS): select the lane's subordinate node there.
            self._code(lane_id, "ROUTE", "error",
                       "Can't route audio to lane %d yet (the mux reaches lanes 1-%d)" % (lane_number, MUX_LANES))
            return False
        self._code(lane_id, "ROUTE", None)
        self.set_volume(volume)
        self.set_output(output)
        self.lib.hw_set_mic(bool(mic_live))
        self.lib.hw_set_mute(False)
        return True

    def disconnect(self):
        self.lib.hw_set_mute(True)
        self.lib.hw_set_mic(False)

    def set_mic(self, live):
        self.lib.hw_set_mic(bool(live))

    def set_volume(self, percent):
        if self.lib.hw_set_volume(int(percent)) != 0:
            # TODO(xvf3800): hw_set_volume in src/hardware/i2c.c needs the
            # gain register write; it returns -1 until then.
            self._code(self._console(), "VOLUME", "warning", "Volume isn't applied to the amplifier yet")
        else:
            self._code(self._console(), "VOLUME", None)

    def set_output(self, output_id):
        # TODO(audio-routing): switch between the speaker and the headset.
        # Nothing in src/hardware does this yet; until it does, sound stays
        # on the speaker whatever is chosen.
        pass

    # ---------------------------------------------------------------- this console

    def outputs(self):
        # TODO(headset-detect): add {"id": "headset", "name": "Headset"} while
        # a headset is plugged in (jack-detect line or USB audio device). The
        # backend then offers it on the call screen and falls back to the
        # speaker when it's unplugged.
        return [{"id": "speaker", "name": "Built-in speaker"}]

    def heartbeats(self):
        # master_link is left to the backend until the Master Controller link
        # exists (TODO(master-link): report whether it's answering).
        return dict(self.links)

    def restart_lane_audio(self, lane_id, lane_number):
        # TODO(a2b): re-initialise the lane's A2B subordinate node.
        return False

    def restart_software(self):
        # systemd (Restart=always) starts the backend again.
        threading.Timer(0.5, lambda: os._exit(0)).start()

    def export_logs(self, filename, text):
        # Raspberry Pi OS Lite doesn't mount USB drives by itself.
        # TODO(usb): mount the stick on insert (udev rule or udisks2) so it
        # appears under /media or /mnt; until then this finds nothing.
        for mount in sorted(glob.glob("/media/*/*") + glob.glob("/media/*") + glob.glob("/mnt/*")):
            if os.path.ismount(mount) and os.access(mount, os.W_OK):
                with open(os.path.join(mount, filename), "w") as f:
                    f.write(text)
                return True
        return False

    def apply_engineering(self, console_id, param_id, value):
        # TODO(xvf3800): send the audio team's parameters to the XVF3800 over
        # I2C/SPI. The list itself lives in dev-server.py ENGINEERING_PARAMS.
        pass

    def set_brightness(self, percent):
        self.lib.hw_set_brightness(int(percent))

    # ---------------------------------------------------------------- events

    def poll(self):
        now = time.time()
        if now >= self.next_heartbeat:
            self.next_heartbeat = now + HEARTBEAT_EVERY
            i2c = self.lib.hw_i2c_probe(AD2437_BASE) == 1
            # The bus address answers only on the main node: a working chain.
            a2b = i2c and self.lib.hw_i2c_probe(AD2437_BUS) == 1
            self.links = {"i2c": i2c, "a2b": a2b}
        # TODO(lanes): report lanes ringing and going quiet, e.g.
        #   self.events.append(("lane", "lane-3", "ringing"))
        # from the lane call buttons / vehicle detection over A2B, and other
        # consoles' calls ("busy", "held") from the Master Controller.
        events, self.events = self.events, []
        return events


def create(**options):
    return PiHardware()
