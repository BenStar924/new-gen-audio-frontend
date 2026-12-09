"""The Pi hardware layer against a fake Master Controller.

hubs_hw/pi.py talks to the Master Controller by I2C messages (protocol.py).
Here the C layer (libhubshw.so) is replaced by a fake that keeps the bus in
memory: what the console writes is recorded, and the test queues the
Master Controller's messages for it to read. Then the real backend
(dev-server.py) runs on top, so the whole path is checked: a lane rings at
the Master Controller, shows as ringing, is answered, held and hung up.

    python3 tests/pi_hardware_test.py
"""

import ctypes
import importlib.util
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hubs_hw import pi, protocol  # noqa: E402


class FakeBus:
    """libhubshw.so's functions, with the I2C bus and the Master Controller
    kept in memory."""

    def __init__(self, can_open=True):
        self.can_open = can_open
        self.sent = []              # outgoing message frames, decoded to (type, lane)
        self.inbox = []             # frames for the console to read
        self.reading = False
        self.opens = 0
        self.muted, self.mic = True, False

    # the console's own hardware
    def hw_init(self): return 0
    def hw_present(self): return True
    def hw_shutdown(self): pass
    def hw_set_mute(self, muted): self.muted = bool(muted); return 0
    def hw_set_mic(self, live): self.mic = bool(live); return 0
    def hw_set_led(self, on): return 0
    def hw_set_volume(self, percent): return 0
    def hw_set_brightness(self, percent): return 0
    def hw_i2c_probe(self, addr): return 1

    # the I2C bus
    def hw_i2c_open(self, addr):
        self.opens += 1
        return 3 if self.can_open else -1

    def hw_i2c_write(self, fd, data, n):
        data = bytes(data[:n])
        if data[0] == protocol.TX_REGISTER:
            frame = data[1:]
            self.sent.append((frame[0], frame[1]))
        elif data[0] == protocol.RX_REGISTER:
            self.reading = True
        return 0

    def hw_i2c_read(self, fd, buf, n):
        frame = self.inbox.pop(0) if self.reading and self.inbox else bytes(n)
        self.reading = False
        ctypes.memmove(buf, frame, n)
        return 0

    # the Master Controller's side
    def master_says_lane(self, lane, state_code):
        self.inbox.append(bytes([0x10, lane, state_code, 0]))

    def sent_kinds(self):
        names = {v: k for k, v in protocol.OUTGOING.items()}
        return [(names[t], lane) for t, lane in self.sent if names.get(t) != "ping"]


def load_backend():
    spec = importlib.util.spec_from_file_location("backend", os.path.join(ROOT, "dev-server.py"))
    backend = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backend)
    return backend


class Args:
    lanes, consoles, role = 6, 2, "master"
    login_required = demo = sim = False


class PiHardwareTest(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus()
        self.hw = pi.PiHardware(lib=self.bus)
        self.b = load_backend()
        self.b.ARGS = Args()
        self.b.HW = self.hw
        self.b.reset_site(Args())
        self.hw.start(self.b.Site())

    def lane(self, lane_id):
        return next(d for d in self.b.status_payload()["devices"] if d["id"] == lane_id)

    def test_protocol_round_trip(self):
        self.assertEqual(protocol.encode("call", "lane-3")[:2], bytes([0x01, 3]))
        self.assertEqual(protocol.decode(bytes([0x10, 2, 1, 0])),
                         ("lane_state", {"lane_id": "lane-2", "state": "ringing"}))
        self.assertIsNone(protocol.decode(bytes(4)))
        self.assertEqual(protocol.decode(bytes([0x7f, 0, 0, 0]))[0], "unknown")

    def test_a_lane_rings_is_answered_held_and_hung_up(self):
        self.bus.master_says_lane(2, 1)                     # lane-2 ringing
        self.b.apply_hardware()
        self.assertEqual(self.lane("lane-2")["call"]["state"], "ringing")

        self.b.cmd_call({"lane": "lane-2"})
        self.assertEqual(self.bus.sent_kinds()[-1], ("call", 2))
        self.assertFalse(self.bus.muted)
        self.assertTrue(self.bus.mic)
        self.assertEqual(self.b.status_payload()["call"]["lane"], "lane-2")

        self.b.dispatch("/api/call/hold", {})
        self.assertEqual(self.bus.sent_kinds()[-1], ("hold", 2))
        self.assertTrue(self.bus.muted)
        self.assertFalse(self.bus.mic)
        self.assertEqual(self.lane("lane-2")["call"]["state"], "held")

        self.b.cmd_call({"lane": "lane-2"})                 # back to the held lane
        self.b.dispatch("/api/call/hangup", {})
        self.assertEqual(self.bus.sent_kinds()[-2:], [("call", 2), ("hangup", 2)])
        self.assertEqual(self.lane("lane-2")["call"]["state"], "idle")

    def test_lanes_go_by_chain_place_not_display_number(self):
        lane3 = self.b.find_device("lane-3")
        lane3["number"] = 12                                # renumbered in Settings
        self.b.cmd_call({"lane": "lane-3"})
        self.assertEqual(self.bus.sent_kinds()[-1], ("call", 3))

    def test_other_consoles_calls_show_as_busy(self):
        self.bus.master_says_lane(4, 2)                     # busy elsewhere
        self.b.apply_hardware()
        self.assertEqual(self.lane("lane-4")["call"]["state"], "busy")
        with self.assertRaises(self.b.ApiError):
            self.b.cmd_call({"lane": "lane-4"})

    def test_restart_lane_audio_is_a_message(self):
        self.b.state["session_user"] = self.b.find_user("Jo Owner")
        self.b.dispatch("/api/lane/restart-audio", {"lane": "lane-5"})
        self.assertEqual(self.bus.sent_kinds()[-1], ("restart_audio", 5))

    def test_link_heartbeat_follows_messages(self):
        self.b.apply_hardware()
        status = self.b.status_payload()["console"]
        self.assertFalse(status["a2b"])                     # nothing heard yet
        self.bus.inbox.append(bytes([0x11, 0, 0, 0]))       # pong
        self.b.apply_hardware()
        self.assertTrue(self.b.status_payload()["console"]["a2b"])
        self.hw.link.last_heard = time.time() - pi.LINK_TIMEOUT - 1
        self.b.apply_hardware()
        self.assertFalse(self.b.status_payload()["console"]["a2b"])

    def test_quiet_link_is_pinged(self):
        self.hw.poll()
        self.assertIn(protocol.OUTGOING["ping"], [t for t, _ in self.bus.sent])

    def test_unknown_message_is_reported(self):
        self.bus.inbox.append(bytes([0x7f, 1, 2, 3]))
        self.b.apply_hardware()
        console = self.b.find_device(self.b.state["console_id"])
        self.assertIn("MC-MESSAGE", [c["code"] for c in console["codes"]])

    def test_no_bus_refuses_the_call_and_says_why(self):
        bus = FakeBus(can_open=False)
        self.hw = pi.PiHardware(lib=bus)
        self.b.HW = self.hw
        self.hw.start(self.b.Site())
        with self.assertRaises(self.b.ApiError):
            self.b.cmd_call({"lane": "lane-1"})
        self.b.apply_hardware()
        console = self.b.find_device(self.b.state["console_id"])
        self.assertIn("MC-SEND", [c["code"] for c in console["codes"]])
        self.assertTrue(bus.muted)
        for _ in range(20):                                 # retried every few seconds,
            self.b.apply_hardware()                         # not on every poll
        self.assertLessEqual(bus.opens, 2)


class RealLibraryTest(unittest.TestCase):
    """The compiled C layer loads, and has every function pi.py calls. Runs
    when libhubshw.so is built (CI builds it); skipped otherwise."""

    def test_real_library_loads(self):
        try:
            lib = pi.load_library()
        except SystemExit as exc:
            self.skipTest(str(exc))
        hw = pi.PiHardware(lib=lib)

        class Site:
            console_id = "console-1"
            state = {}

            def lanes(self):
                return []
        hw.start(Site())
        hw.poll()                                           # no bus here: nothing heard
        self.assertFalse(hw.heartbeats()["master_link"])
        hw.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
