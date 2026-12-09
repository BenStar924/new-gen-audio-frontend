"""Pretend hardware: the demo, the tests, and any machine without the
console's buses. Nothing happens in the real world; every call is recorded
(newest last), and GET /api/sim/hardware shows the list, so you can watch
which hardware calls each tap on the UI makes.

The simulated world (lanes ringing, faults, heartbeats, a headset plugged in)
is driven through the /api/sim/* endpoints and the /demo page instead of
poll(), which is why outputs() and heartbeats() return None here: the backend
keeps its own values and the simulator changes them."""

import time

from hubs_hw import Hardware


class MockHardware(Hardware):
    name = "mock"

    def __init__(self):
        self.calls = []

    def _record(self, method, **args):
        self.calls.append({"t": round(time.time(), 3), "call": method, "args": args})
        del self.calls[:-200]

    def connect_lane(self, lane_id, lane_number, volume, output, mic_live):
        self._record("connect_lane", lane_id=lane_id, lane_number=lane_number,
                     volume=volume, output=output, mic_live=mic_live)
        return True

    def disconnect(self, hold=False):
        self._record("disconnect", hold=hold)

    def set_mic(self, live):
        self._record("set_mic", live=live)

    def set_volume(self, percent):
        self._record("set_volume", percent=percent)

    def set_output(self, output_id):
        self._record("set_output", output_id=output_id)

    def restart_lane_audio(self, lane_id, lane_number):
        self._record("restart_lane_audio", lane_id=lane_id, lane_number=lane_number)
        return True

    def restart_software(self):
        self._record("restart_software")

    def export_logs(self, filename, text):
        present = bool(self.site.state.get("usb", True))
        self._record("export_logs", filename=filename, written=present)
        return present

    def apply_engineering(self, console_id, param_id, value):
        self._record("apply_engineering", console_id=console_id, param_id=param_id, value=value)

    def set_brightness(self, percent):
        self._record("set_brightness", percent=percent)


def create(**options):
    return MockHardware()
