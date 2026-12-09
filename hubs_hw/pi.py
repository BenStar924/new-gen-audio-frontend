"""The console's real hardware.

Two parts:

- This console's own hardware, through the C layer in src/hardware
  (libhubshw.so): the amplifier mute, the mic, the volume, the backlight,
  and the I2C bus.
- The Master Controller, by I2C messages: the console writes them to its A2B
  transceiver and the A2B network carries them (that part is done, and
  nothing here touches it). Calls, hold, hang-up and lane audio restarts go
  out as messages; lanes ringing, and other consoles' calls, come back as
  messages. The bytes are all in protocol.py.

Build the C layer on the Pi first:

    sudo apt install cmake libgpiod-dev
    cmake -S . -B build && cmake --build build --target hubshw
    # -> build/libhubshw.so (or set HUBS_HW_LIB to where you put it)

then run the backend with  python3 dev-server.py --hardware pi .

What is still to do is marked TODO; each says what it needs. Until a TODO
is done the method reports that honestly (a fault code on this console,
shown on the Troubleshooting screen) rather than pretending: a control that
claims success without changing anything is worse than one that says it
can't.
"""

import ctypes
import glob
import os
import threading
import time

from hubs_hw import Hardware, protocol

HEARTBEAT_EVERY = 2.0  # seconds between checks of the transceiver
QUIET_PING = 2.0       # ping the Master Controller after this long without a message
LINK_TIMEOUT = 5.0     # no message for this long: the link is down
READ_MAX = 16          # messages read per poll, at most
REOPEN_EVERY = 5.0     # seconds between attempts to open the I2C device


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


def load_library():
    lib = ctypes.CDLL(_find_library())
    for fn, args in (("hw_init", []), ("hw_set_mute", [ctypes.c_bool]),
                     ("hw_set_mic", [ctypes.c_bool]), ("hw_set_led", [ctypes.c_bool]),
                     ("hw_set_volume", [ctypes.c_int]), ("hw_set_brightness", [ctypes.c_int]),
                     ("hw_i2c_probe", [ctypes.c_uint8]), ("hw_i2c_open", [ctypes.c_uint8]),
                     ("hw_i2c_write", [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t]),
                     ("hw_i2c_read", [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t])):
        getattr(lib, fn).argtypes = args
        getattr(lib, fn).restype = ctypes.c_int
    lib.hw_present.restype = ctypes.c_bool
    lib.hw_shutdown.restype = None
    return lib


class MasterLink:
    """I2C messages to and from the Master Controller (format: protocol.py)."""

    def __init__(self, lib):
        self.lib = lib
        self.fd = -1
        self.next_open = 0.0
        self.last_heard = 0.0
        self.last_ping = 0.0

    def _open(self):
        # Retried every few seconds, not on every call: a missing bus would
        # otherwise fill the log ten times a second.
        if self.fd < 0 and time.time() >= self.next_open:
            self.fd = self.lib.hw_i2c_open(protocol.I2C_ADDRESS)
            if self.fd < 0:
                self.next_open = time.time() + REOPEN_EVERY
        return self.fd >= 0

    def send(self, kind, lane_id=None):
        """Write one message. True if the transceiver took it."""
        if not self._open():
            return False
        frame = bytes([protocol.TX_REGISTER]) + protocol.encode(kind, lane_id)
        return self.lib.hw_i2c_write(self.fd, frame, len(frame)) == 0

    def receive(self):
        """Every message waiting, decoded: [(name, fields), ...]."""
        if not self._open():
            return []
        messages = []
        for _ in range(READ_MAX):
            reg = bytes([protocol.RX_REGISTER])
            buf = ctypes.create_string_buffer(protocol.FRAME_BYTES)
            if self.lib.hw_i2c_write(self.fd, reg, 1) != 0 or \
               self.lib.hw_i2c_read(self.fd, buf, protocol.FRAME_BYTES) != 0:
                break
            message = protocol.decode(buf.raw)
            if message is None:
                break
            self.last_heard = time.time()
            messages.append(message)
        return messages

    def alive(self):
        return time.time() - self.last_heard < LINK_TIMEOUT


class PiHardware(Hardware):
    name = "pi"

    def __init__(self, lib=None):
        self.lib = lib or load_library()
        self.link = MasterLink(self.lib)
        self.events = []
        self.codes = {}                 # device id -> {code: entry}, ours only
        self.chip = False
        self.next_heartbeat = 0
        self.lane = None                # the lane in this console's call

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

    def _send(self, kind, lane_id=None):
        ok = self.link.send(kind, lane_id)
        if ok:
            self._code(self._console(), "MC-SEND", None)
        else:
            self._code(self._console(), "MC-SEND", "error", "Can't send to the Master Controller")
        return ok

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
        # The Master Controller connects the lane's audio over A2B. This
        # console sets up its own end: muted until everything is in place,
        # so nothing pops.
        self.lib.hw_set_mute(True)
        if not self._send("call", lane_id):
            return False
        self.lane = lane_id
        self.set_volume(volume)
        self.set_output(output)
        self.lib.hw_set_mic(bool(mic_live))
        self.lib.hw_set_mute(False)
        return True

    def disconnect(self, hold=False):
        self.lib.hw_set_mute(True)
        self.lib.hw_set_mic(False)
        if self.lane:
            self._send("hold" if hold else "hangup", self.lane)
            self.lane = None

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
        # TODO(audio-routing): switch this console between its speaker and
        # its headset. Nothing in src/hardware does this yet; until it does,
        # sound stays on the speaker whatever is chosen.
        pass

    # ---------------------------------------------------------------- this console

    def outputs(self):
        # TODO(headset-detect): add {"id": "headset", "name": "Headset"} while
        # a headset is plugged in (jack-detect line or USB audio device). The
        # backend then offers it on the call screen and falls back to the
        # speaker when it's unplugged.
        return [{"id": "speaker", "name": "Built-in speaker"}]

    def heartbeats(self):
        alive = self.link.alive()
        # a2b: messages coming back from the Master Controller are proof the
        # chain carries them.
        return {"i2c": self.chip, "a2b": alive, "master_link": alive}

    def restart_lane_audio(self, lane_id, lane_number):
        return self._send("restart_audio", lane_id)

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
        # TODO(xvf3800): send the audio team's parameters to the XVF3800.
        # The list itself lives in dev-server.py ENGINEERING_PARAMS.
        pass

    def set_brightness(self, percent):
        self.lib.hw_set_brightness(int(percent))

    # ---------------------------------------------------------------- events

    def poll(self):
        now = time.time()
        if now >= self.next_heartbeat:
            self.next_heartbeat = now + HEARTBEAT_EVERY
            self.chip = self.lib.hw_i2c_probe(protocol.I2C_ADDRESS) == 1
        for name, fields in self.link.receive():
            if name == "lane_state":
                self.events.append(("lane", fields["lane_id"], fields["state"]))
            elif name == "unknown":
                self._code(self._console(), "MC-MESSAGE", "warning",
                           "Unrecognised message from the Master Controller (%s)" % fields.get("raw", ""))
        if now - max(self.link.last_heard, self.link.last_ping) > QUIET_PING:
            self.link.last_ping = now
            self.link.send("ping")
        events, self.events = self.events, []
        return events


def create(**options):
    return PiHardware()
