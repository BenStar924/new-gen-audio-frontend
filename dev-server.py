#!/usr/bin/env python3
"""HUBS Audio console backend, API v2.

It serves www/ and implements the whole /api contract (API.md): every rule
the UI relies on, checked by contract-test.py. It never touches the hardware
itself: it calls a hardware object (hubs_hw/), chosen with --hardware:

    mock (default)  pretend hardware, for the demo, the tests and a laptop
    pi              the console's real hardware, through src/hardware

To build the real backend, fill in hubs_hw/pi.py; nothing in this file needs
to change.

    python3 dev-server.py                          # http://127.0.0.1:8000
    python3 dev-server.py 8000 --lanes 12          # up to 16 devices in total
    python3 dev-server.py --role operator          # this console is an Operator
    python3 dev-server.py --login-required         # start at the Locked screen
    python3 dev-server.py --demo                   # lanes ring on their own
    python3 dev-server.py --hardware pi            # on the console, real hardware

A site is only fully observable with several consoles, a Master Controller and
customers pressing call buttons. The /api/sim/* endpoints produce those states
on demand: ringing, another console's call, faults, role changes, a missing USB
drive, and so on. They exist only with the mock hardware (or with --sim), and
contract-test.py does not need them.

Mock credentials: developer password 9999. Users (name / PIN / role):
Alex Teller / 1111 / user, Sam Tech / 2222 / technician,
Pat Admin / 3333 / admin, Jo Owner / 4444 / owner,
Former Teller / 5555 / disabled.

Kept in memory for now: users, settings and engineering values reset when
the backend restarts. Saving them to disk is part of the real backend's work
(see HANDOFF.md).
"""

import argparse
import copy
import hashlib
import json
import os
import random
import signal
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import hubs_hw

WWW_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "www")

API_VERSION = 2
MAX_DEVICES = 16                  # lanes + consoles combined, a hard limit

# Placeholders for Hamilton's 16 pneumatic LED colours (not yet supplied).
LANE_COLORS = ["red", "orange", "amber", "yellow", "lime", "green", "teal", "cyan",
               "sky", "blue", "indigo", "violet", "purple", "magenta", "pink", "white"]

USER_ROLES = ["user", "technician", "admin", "owner"]
ALL_ROLES = USER_ROLES + ["disabled"]
BUILTIN_USER = "Hamilton Audio"   # the MVP auto-login account
DEV_PASSWORD = "9999"
ENGINEERING_CODE = "2468"         # placeholder; the real one is set at install
ENGINEERING_WINDOW = 600          # seconds an unlock lasts without activity

# Engineering parameters. PLACEHOLDERS for the audio team's list (Tier 1 and
# any chip settings they choose to expose): the UI renders whatever this list
# says, so changing it needs no UI release. `scope` "console" means one value
# per console, "site" one value for the whole site.
ENGINEERING_GROUPS = [
    {"id": "processing", "label": "Voice processing"},
    {"id": "levels", "label": "Levels"},
    {"id": "chip", "label": "Audio chip"},
    {"id": "access", "label": "Login"},
]
ENGINEERING_PARAMS = [
    {"id": "noise_cancellation", "group": "processing", "scope": "console", "type": "bool",
     "label": "Noise cancellation", "default": True,
     "help": "Removes steady background noise (engines, wind) from the lane microphone."},
    {"id": "noise_suppression", "group": "processing", "scope": "console", "type": "enum",
     "label": "Noise suppression strength", "default": "medium",
     "options": [{"id": "low", "label": "Low"}, {"id": "medium", "label": "Medium"},
                 {"id": "high", "label": "High"}],
     "help": "Higher removes more noise but can make voices sound thin."},
    {"id": "echo_cancellation", "group": "processing", "scope": "console", "type": "bool",
     "label": "Echo cancellation", "default": True,
     "help": "Stops the customer hearing themselves back through the lane speaker."},
    {"id": "auto_gain", "group": "processing", "scope": "console", "type": "bool",
     "label": "Automatic gain", "default": True,
     "help": "Evens out quiet and loud voices."},
    {"id": "mic_gain", "group": "levels", "scope": "console", "type": "int",
     "label": "Microphone gain", "default": 0, "min": -12, "max": 12, "step": 1, "unit": "dB",
     "help": "Applied before processing."},
    {"id": "volume_limit", "group": "levels", "scope": "console", "type": "int",
     "label": "Call volume limit", "default": 100, "min": 50, "max": 100, "step": 5, "unit": "%",
     "help": "The highest call volume a teller can set on this console."},
    {"id": "ring_volume", "group": "levels", "scope": "site", "type": "int",
     "label": "Ring volume", "default": 70, "min": 10, "max": 100, "step": 5, "unit": "%",
     "help": "How loud an incoming call rings, on every console."},
    {"id": "beam_mode", "group": "chip", "scope": "console", "type": "enum",
     "label": "Microphone beam", "default": "adaptive",
     "options": [{"id": "fixed", "label": "Fixed"}, {"id": "adaptive", "label": "Adaptive"}],
     "help": "Adaptive follows the speaker; fixed points straight ahead."},
    # Login is switched on and off here, and only here (not in Settings).
    {"id": "login_required", "group": "access", "scope": "site", "type": "bool",
     "label": "Require login", "default": False,
     "help": "Name and 4-digit PIN on every console. Needs an admin or owner account first."},
]
ENGINEERING_BY_ID = {p["id"]: p for p in ENGINEERING_PARAMS}


def engineering_defaults(scope):
    return {p["id"]: p["default"] for p in ENGINEERING_PARAMS if p["scope"] == scope}

# The provisional capability matrix. It must match CAPABILITIES in app.js.
CAPABILITIES = {
    "troubleshooting":    (None,     USER_ROLES),
    "settings":           ("master", ["technician", "admin", "owner"]),
    "manage_users":       ("master", ["admin", "owner"]),
    "chain_diagram":      ("master", USER_ROLES),
    "restart_lane_audio": ("master", ["technician", "admin", "owner"]),
}

LOCK = threading.RLock()


# ---------------------------------------------------------------- errors

class ApiError(Exception):
    status = 400

    def __init__(self, text):
        super().__init__(text)
        self.text = text


class BadRequest(ApiError):
    status = 400


class Forbidden(ApiError):
    status = 403


class Conflict(ApiError):
    status = 409


def need(body, key, kind):
    """The field if present and of the right JSON type, else 400. bool is not
    an int here: JSON `true` is not a number."""
    if key not in body:
        raise BadRequest("%s is required" % key)
    value = body[key]
    ok = {"int": type(value) is int, "bool": type(value) is bool,
          "str": isinstance(value, str), "dict": isinstance(value, dict),
          "list": isinstance(value, list)}[kind]
    if not ok:
        raise BadRequest("%s has the wrong type" % key)
    return value


def need_pct(body, key):
    value = need(body, key, "int")
    if not 0 <= value <= 100:
        raise BadRequest("%s must be 0-100" % key)
    return value


def need_pin(body, key="pin"):
    pin = need(body, key, "str")
    if len(pin) != 4 or not pin.isdigit():
        raise BadRequest("PIN must be exactly 4 digits")
    return pin


# ---------------------------------------------------------------- state

state = {}
users = []
app_log = []
ops_log = []
backup = {"snapshot": None}


def hash_pin(pin, salt):
    return hashlib.sha256((salt + pin).encode("utf-8")).hexdigest()


def make_user(name, pin, role, builtin=False):
    salt = os.urandom(8).hex()
    return {"name": name, "role": role, "builtin": builtin,
            "salt": salt, "pin_hash": hash_pin(pin, salt) if pin else None}


def find_user(name):
    name = (name or "").strip().lower()
    for u in users:
        if u["name"].lower() == name:
            return u
    return None


def log(text, level="info"):
    ops_log.append({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "level": level,
                    "device": state.get("console_id"), "text": text})
    del ops_log[:-1000]


def build_site(lanes, consoles, role):
    """Lay devices out along an A2B chain: the Master Console sits closest to
    the Master Controller (position 0), then lanes, with the other consoles
    spread between them."""
    lanes = max(1, min(lanes, MAX_DEVICES - consoles))
    devices = []
    console_devs = []
    for i in range(consoles):
        console_devs.append({
            "id": "console-%d" % (i + 1), "kind": "console",
            "role": "master" if i == 0 else "operator",
            "health": "ok", "codes": [],
            "outputs": [{"id": "speaker", "name": "Built-in speaker"}],
            "default_output": "speaker", "default_volume": 60,
            # What this console's last call used. The next call starts from
            # these; a restart (and a change in Settings) resets them to the
            # defaults above.
            "call_volume": 60, "call_output": "speaker",
            "engineering": engineering_defaults("console"),
        })
    lane_devs = [{
        "id": "lane-%d" % (i + 1), "kind": "lane", "number": i + 1,
        "color": LANE_COLORS[i % len(LANE_COLORS)],
        "health": "ok", "codes": [], "call": {"state": "idle", "since": None},
        "restarting_until": None,
        "name": "",
    } for i in range(lanes)]

    devices.append(console_devs[0])
    others = console_devs[1:]
    step = max(1, len(lane_devs) // (len(others) + 1)) if others else len(lane_devs)
    for i, lane in enumerate(lane_devs):
        devices.append(lane)
        if others and (i + 1) % step == 0:
            devices.append(others.pop(0))
    devices.extend(others)
    for pos, d in enumerate(devices):
        d["position"] = pos

    # A headset on this console, so the output switch has something to switch.
    me_index = 0 if role == "master" else 1 if consoles > 1 else 0
    me = console_devs[me_index]
    me["outputs"].append({"id": "headset", "name": "Headset"})
    if role == "operator" and consoles > 1:
        # This console is an operator; console-1 stays the Master.
        pass
    return devices, me["id"]


def reset_site(args):
    global users
    devices, me_id = build_site(args.lanes, args.consoles, args.role)
    state.clear()
    state.update({
        "devices": devices,
        "console_id": me_id,
        "i2c": True, "a2b": True, "master_link": True,
        "call": None,
        "login_required": bool(args.login_required),
        "autolock_minutes": 150,
        "session_user": None,
        "last_user": BUILTIN_USER,
        "features": {"answer_without_pin": False, "customer_branding": False},
        "branding": {"title": "", "theme": {}, "brand": {"base": "", "shade": "base"}},
        "service_panel": False,
        "usb": True,
        "engineering_until": 0,
        "engineering_site": engineering_defaults("site"),
        "sync_changed": None,
        "message": "",
    })
    state["engineering_site"]["login_required"] = state["login_required"]
    if args.role == "operator" and args.consoles < 2:
        # An operator implies a Master somewhere else on the chain.
        me = find_device(me_id)
        me["role"] = "operator"
    users = [
        make_user(BUILTIN_USER, None, "owner", builtin=True),
        make_user("Alex Teller", "1111", "user"),
        make_user("Sam Tech", "2222", "technician"),
        make_user("Pat Admin", "3333", "admin"),
        make_user("Jo Owner", "4444", "owner"),
        make_user("Former Teller", "5555", "disabled"),
    ]
    if not state["login_required"]:
        state["session_user"] = find_user(BUILTIN_USER)
    del app_log[:]
    del ops_log[:]
    backup["snapshot"] = None
    log("Console started")


def find_device(dev_id):
    for d in state["devices"]:
        if d["id"] == dev_id:
            return d
    return None


def me():
    return find_device(state["console_id"])


def lanes():
    return [d for d in state["devices"] if d["kind"] == "lane"]


def consoles():
    return [d for d in state["devices"] if d["kind"] == "console"]


MAX_LANE_NAME = 24


def lane_label(lane):
    """A lane's display name: its custom name, or "Lane N" by default."""
    return lane["name"] or "Lane %d" % lane["number"]


def can(capability):
    device_role, roles = CAPABILITIES[capability]
    user = state["session_user"]
    if user is None or user["role"] == "disabled":
        return False
    if device_role and me()["role"] != device_role:
        return False
    return user["role"] in roles


def mark_sync():
    state["sync_changed"] = time.time()


def sync_status():
    total = max(0, len(consoles()) - 1)        # every console but the Master
    changed = state["sync_changed"]
    if changed is None or total == 0:
        return {"pending": 0, "total": total}
    acked = int((time.time() - changed) / 0.8)  # one acknowledgment per 0.8 s
    return {"pending": max(0, total - acked), "total": total}


def tick():
    """Advance time-based simulation: lane audio restarts finishing."""
    now = time.time()
    for lane in lanes():
        until = lane.get("restarting_until")
        if until and now >= until:
            lane["restarting_until"] = None
            lane["codes"] = [c for c in lane["codes"] if c["code"] != "AUDIO-RESTART"]
            lane["health"] = worst(lane["codes"])


def worst(codes):
    sev = [c.get("severity") for c in codes]
    return "error" if "error" in sev else "warning" if "warning" in sev else "ok"


# ---------------------------------------------------------------- hardware

HW = None          # the hubs_hw object, set in main()


class Site:
    """What the hardware may read of the backend's state (hubs_hw.Hardware)."""

    @property
    def state(self):
        return state

    @property
    def console_id(self):
        return state["console_id"]

    def lanes(self):
        return [{"id": l["id"], "number": l["number"]} for l in lanes()]


def set_device_codes(device, codes, source):
    """Replace the codes `source` ("hardware") last put on a device, keeping
    the rest (such as a lane audio restart in progress)."""
    key = "codes_from_" + source
    previous = set(device.get(key, []))
    device["codes"] = [c for c in device["codes"] if c.get("code") not in previous] + list(codes)
    device[key] = [c.get("code") for c in codes]
    device["health"] = worst(device["codes"])


def sync_outputs(outputs):
    """This console's connected outputs changed (a headset plugged in or
    out). A call on an output that's gone falls back to the speaker."""
    mine = me()
    speaker = {"id": "speaker", "name": "Built-in speaker"}
    outs = [speaker] + [o for o in outputs if isinstance(o, dict) and o.get("id") not in (None, "speaker")]
    if outs == mine["outputs"]:
        return
    mine["outputs"] = outs
    ids = [o["id"] for o in outs]
    if state["call"] and state["call"]["output"] not in ids:
        state["call"]["output"] = "speaker"
        HW.set_output("speaker")
    if mine["default_output"] not in ids:
        mine["default_output"] = "speaker"


def apply_hardware():
    """Take in what the hardware reports: events, outputs, heartbeats."""
    for event in HW.poll() or []:
        kind = event[0]
        if kind == "lane":
            _, lane_id, st = event
            lane = find_device(lane_id)
            if not lane or lane["kind"] != "lane" or st not in ("idle", "ringing", "busy", "held"):
                log("Hardware sent a bad lane event: %r" % (event,), "warn")
                continue
            if state["call"] and state["call"]["lane"] == lane_id:
                continue                    # our own call: we know its state
            if lane["call"]["state"] != st:
                lane["call"] = {"state": st, "since": time.time() if st != "idle" else None}
        elif kind == "codes":
            _, device_id, codes = event
            device = find_device(device_id)
            if device and isinstance(codes, list):
                set_device_codes(device, codes, "hardware")
        else:
            log("Hardware sent an unknown event: %r" % (event,), "warn")
    outs = HW.outputs()
    if outs is not None:
        sync_outputs(outs)
    links = HW.heartbeats()
    for key in ("i2c", "a2b", "master_link"):
        if links and isinstance(links.get(key), bool):
            state[key] = links[key]


def hardware_loop():
    while True:
        time.sleep(0.1)
        with LOCK:
            try:
                apply_hardware()
            except Exception as exc:        # a hardware bug must not stop the backend
                log("Hardware poll failed: %s" % exc, "error")


def apply_all_engineering():
    for c in consoles():
        for pid, value in c["engineering"].items():
            HW.apply_engineering(c["id"], pid, value)
    for pid, value in state["engineering_site"].items():
        HW.apply_engineering(None, pid, value)


def status_payload():
    tick()
    now = time.time()
    user = state["session_user"]
    out_devices = []
    for d in state["devices"]:
        item = {"id": d["id"], "kind": d["kind"], "position": d["position"],
                "health": d["health"], "codes": d["codes"]}
        if d["kind"] == "lane":
            item.update({"number": d["number"], "name": d["name"], "color": d["color"],
                         "call": dict(d["call"])})
        else:
            item["role"] = d["role"]
        out_devices.append(item)
    out_devices.sort(key=lambda x: x["position"])
    mine = me()
    return {
        "api": API_VERSION,
        "now": now,
        "console": {"id": mine["id"], "role": mine["role"], "i2c": state["i2c"],
                    "a2b": state["a2b"],
                    "master_link": True if mine["role"] == "master" else state["master_link"],
                    "next_call": {"volume": mine["call_volume"], "output": start_output(mine)}},
        "devices": out_devices,
        "call": dict(state["call"]) if state["call"] else None,
        "outputs": [dict(o) for o in mine["outputs"]],
        "session": {"user": {"name": user["name"], "role": user["role"]} if user else None,
                    "login_required": state["login_required"],
                    "last_user": state["last_user"], "pin_length": 4,
                    "autolock_minutes": state["autolock_minutes"]},
        "sync": sync_status(),
        "service_panel": state["service_panel"],
        "features": dict(state["features"]),
        "branding": copy.deepcopy(state["branding"]),
        "message": state["message"],
        **({"bench": state["bench"]} if state.get("bench") and sim_enabled() else {}),
    }


def settings_payload():
    data = {
        "lanes": [{"id": l["id"], "number": l["number"], "name": l["name"], "color": l["color"]}
                  for l in sorted(lanes(), key=lambda l: l["number"])],
        "consoles": [{"id": c["id"], "position": c["position"], "role": c["role"],
                      "outputs": [dict(o) for o in c["outputs"]],
                      "default_output": c["default_output"],
                      "default_volume": c["default_volume"]}
                     for c in sorted(consoles(), key=lambda c: c["position"])],
        "site": {"autolock_minutes": state["autolock_minutes"], "pin_length": 4},
        "lane_colors": list(LANE_COLORS),
    }
    if can("manage_users"):
        data["users"] = [{"name": u["name"], "role": u["role"], "builtin": u["builtin"]}
                         for u in users]
    return data


# ---------------------------------------------------------------- commands

def start_output(console):
    """The output a new call starts on: the one the last call used if it is
    still connected, else the console's default if connected, else the
    built-in speaker."""
    connected = [o["id"] for o in console["outputs"]]
    for choice in (console["call_output"], console["default_output"]):
        if choice in connected:
            return choice
    return "speaker"


def require_call():
    if not state["call"]:
        raise Conflict("No call in progress")
    return state["call"]


def require_engineering():
    """Engineering is Master-only and needs a recent unlock with the
    engineering code; any engineering request keeps the unlock alive."""
    if me()["role"] != "master":
        raise Forbidden("Engineering is only available on the Master Console")
    if time.time() > state["engineering_until"]:
        raise Forbidden("Engineering is locked. Enter the engineering code.")
    state["engineering_until"] = time.time() + ENGINEERING_WINDOW


def engineering_value(param, body):
    """The new value for `param` from body["value"], or 400. Never clamped."""
    if param["type"] == "bool":
        return need(body, "value", "bool")
    if param["type"] == "int":
        v = need(body, "value", "int")
        if not param["min"] <= v <= param["max"] or (v - param["min"]) % param["step"]:
            raise BadRequest("%s must be %d to %d in steps of %d" %
                             (param["label"], param["min"], param["max"], param["step"]))
        return v
    v = need(body, "value", "str")
    if v not in [o["id"] for o in param["options"]]:
        raise BadRequest("%s can't be %r" % (param["label"], v))
    return v


def engineering_payload():
    out_consoles = sorted(consoles(), key=lambda c: c["position"])
    return {
        "expires_in": max(0, int(state["engineering_until"] - time.time())),
        "groups": copy.deepcopy(ENGINEERING_GROUPS),
        "params": copy.deepcopy(ENGINEERING_PARAMS),
        "consoles": [{"id": c["id"], "role": c["role"], "position": c["position"]}
                     for c in out_consoles],
        "values": dict({"site": dict(state["engineering_site"])},
                       **{c["id"]: dict(c["engineering"]) for c in out_consoles}),
        # Read-only facts per console. PLACEHOLDERS for what the backend can
        # actually report.
        "info": {c["id"]: [
            {"label": "Audio chip", "value": "XVF3800 (placeholder)"},
            {"label": "Chip firmware", "value": "v0.0.0 (placeholder)"},
            {"label": "A2B node", "value": str(c["position"])},
            {"label": "I2C link", "value": "OK" if state["i2c"] else "FAILED"},
        ] for c in out_consoles},
    }


def set_login_required(on):
    """Login on or off for the whole site (Engineering only)."""
    if on and not state["login_required"] and \
            not any(u["role"] in ("admin", "owner") and not u["builtin"] for u in users):
        # Otherwise turning login on locks every console with no way back in.
        raise Conflict("Create an admin or owner account before requiring login")
    state["login_required"] = on
    state["engineering_site"]["login_required"] = on
    if not on:
        state["session_user"] = find_user(BUILTIN_USER)
    log("Login %s for the site" % ("required" if on else "turned off"))


def require_settings(capability="settings"):
    if me()["role"] != "master":
        raise Forbidden("Settings are only available on the Master Console")
    if not can(capability):
        raise Forbidden("Your account can't change this")


def end_call(new_state):
    call = state["call"]
    HW.disconnect(hold=new_state == "held")
    lane = find_device(call["lane"])
    if lane:
        lane["call"] = {"state": new_state, "since": time.time() if new_state == "held" else None}
    state["call"] = None


def cmd_call(body):
    lane_id = need(body, "lane", "str")
    lane = find_device(lane_id)
    if not lane or lane["kind"] != "lane":
        raise Conflict("That lane is no longer on the system")
    if state["call"]:
        raise Conflict("Already in a call")
    st = lane["call"]["state"]
    restricted = False
    if state["session_user"] is None:
        if state["features"]["answer_without_pin"] and st == "ringing":
            restricted = True
        else:
            raise Forbidden("Log in to take calls")
    if lane["health"] == "error":
        raise Conflict("%s is out of service" % lane_label(lane))
    if st == "busy":
        raise Conflict("%s is in a call on another console" % lane_label(lane))
    if st == "active":
        raise Conflict("Already in a call")
    mine = me()
    volume, output = mine["call_volume"], start_output(mine)
    if not HW.connect_lane(lane["id"], lane["number"], volume, output, True):
        HW.disconnect()
        raise Conflict("Couldn't connect the audio to %s" % lane_label(lane))
    lane["call"] = {"state": "active", "since": time.time()}
    state["call"] = {"lane": lane["id"], "since": time.time(), "mic_muted": False,
                     "volume": volume, "output": output, "restricted": restricted}
    log("%s %s" % ("Answered" if st == "ringing" else "Called", lane_label(lane)))
    return {}


def dispatch(path, body):
    # ---- calls
    if path == "/api/call":
        return cmd_call(body)
    if path == "/api/call/hangup":
        require_call()
        lane = find_device(state["call"]["lane"])
        end_call("idle")
        log("Hung up %s" % (lane_label(lane) if lane else "call"))
        return {}
    if path == "/api/call/hold":
        call = require_call()
        if call["restricted"]:
            raise Forbidden("Log in to put a call on hold")
        lane = find_device(call["lane"])
        end_call("held")
        log("%s on hold" % (lane_label(lane) if lane else "Call"))
        return {}
    if path == "/api/call/mic":
        muted = need(body, "muted", "bool")
        require_call()["mic_muted"] = muted
        HW.set_mic(not muted)
        return {}
    if path == "/api/call/volume":
        value = need_pct(body, "value")
        require_call()["volume"] = value
        me()["call_volume"] = value         # carried into the next call
        HW.set_volume(value)
        return {}
    if path == "/api/call/output":
        out = need(body, "id", "str")
        call = require_call()
        if out not in [o["id"] for o in me()["outputs"]]:
            raise BadRequest("That audio output isn't connected")
        call["output"] = out
        me()["call_output"] = out           # carried into the next call
        HW.set_output(out)
        return {}

    # ---- session
    if path == "/api/login/check":
        u = find_user(need(body, "username", "str"))
        return {"valid": bool(u and u["role"] != "disabled" and not u["builtin"])}
    if path == "/api/login":
        name = need(body, "username", "str")
        pin = need_pin(body)
        u = find_user(name)
        if not u or u["builtin"] or u["role"] == "disabled" or u["pin_hash"] != hash_pin(pin, u["salt"]):
            log("Failed login for %r" % name, "warn")
            raise Forbidden("Incorrect username or PIN")
        state["session_user"] = u
        state["last_user"] = u["name"]
        log("%s logged in" % u["name"])
        return {"user": {"name": u["name"], "role": u["role"]}}
    if path == "/api/lock":
        if state["call"]:
            raise Conflict("Can't lock during a call")
        if state["login_required"] and state["session_user"]:
            log("%s locked (auto-lock)" % state["session_user"]["name"])
            state["session_user"] = None
        return {}

    # ---- this console
    if path == "/api/reboot":
        if state["call"]:
            raise Conflict("Hang up before restarting")
        log("Software restart requested")
        # Restarting this console forgets its carried-over call volume and output.
        mine = me()
        mine["call_volume"], mine["call_output"] = mine["default_volume"], mine["default_output"]
        return {}
    if path == "/api/logs/export":
        name = "hubs-%s-log-%s.txt" % (state["console_id"], time.strftime("%Y%m%d-%H%M%S"))
        text = "".join("%s %-5s %s %s\n" % (e["t"], e["level"], e["device"], e["text"]) for e in ops_log)
        if not HW.export_logs(name, text):
            raise Conflict("No USB drive found. Insert one and try again.")
        log("Log exported to %s" % name)
        return {"file": name}

    # ---- master only
    if path == "/api/lane/restart-audio":
        lane = find_device(need(body, "lane", "str"))
        if me()["role"] != "master":
            raise Forbidden("Only the Master Console can restart lane audio")
        if not can("restart_lane_audio"):
            raise Forbidden("Your account can't restart lane audio")
        if not lane or lane["kind"] != "lane":
            raise BadRequest("no such lane")
        if state["call"] and state["call"]["lane"] == lane["id"]:
            end_call("idle")
        if not HW.restart_lane_audio(lane["id"], lane["number"]):
            raise Conflict("Couldn't restart audio on %s" % lane_label(lane))
        lane["call"] = {"state": "idle", "since": None}
        lane["codes"] = [c for c in lane["codes"] if c["code"] != "AUDIO-RESTART"] + [
            {"code": "AUDIO-RESTART", "severity": "warning", "text": "Audio restarting"}]
        lane["health"] = worst(lane["codes"])
        lane["restarting_until"] = time.time() + 5
        log("Restarted audio on %s" % lane_label(lane))
        return {}

    # ---- developer
    if path == "/api/auth":
        scope = need(body, "scope", "str")
        password = need(body, "password", "str")
        if scope == "engineering":
            if me()["role"] != "master":
                raise Forbidden("Engineering is only available on the Master Console")
            if password != ENGINEERING_CODE:
                log("Failed engineering unlock", "warn")
                raise Forbidden("Incorrect engineering code")
            state["engineering_until"] = time.time() + ENGINEERING_WINDOW
            log("Engineering unlocked")
            return {"expires_in": ENGINEERING_WINDOW}
        if scope != "developer":
            raise BadRequest("unknown scope")
        if password != DEV_PASSWORD:
            log("Failed developer unlock", "warn")
            raise Forbidden("Incorrect password")
        log("Developer screen unlocked")
        return {}

    # ---- engineering (Master only, behind the engineering code)
    if path == "/api/engineering/lock":
        state["engineering_until"] = 0
        return {}
    if path == "/api/engineering/param":
        require_engineering()
        param = ENGINEERING_BY_ID.get(need(body, "param", "str"))
        if not param:
            raise BadRequest("unknown parameter")
        value = engineering_value(param, body)
        if param["scope"] == "console":
            c = find_device(need(body, "console", "str"))
            if not c or c["kind"] != "console":
                raise BadRequest("no such console")
            c["engineering"][param["id"]] = value
            HW.apply_engineering(c["id"], param["id"], value)
            log("Engineering: %s on %s set to %r" % (param["id"], c["id"], value))
        else:
            if param["id"] == "login_required":
                set_login_required(value)
            state["engineering_site"][param["id"]] = value
            HW.apply_engineering(None, param["id"], value)
            log("Engineering: %s set to %r for the site" % (param["id"], value))
        mark_sync()
        return {}
    if path == "/api/engineering/defaults":
        require_engineering()
        if "console" in body:
            c = find_device(need(body, "console", "str"))
            if not c or c["kind"] != "console":
                raise BadRequest("no such console")
            c["engineering"] = engineering_defaults("console")
            for pid, value in c["engineering"].items():
                HW.apply_engineering(c["id"], pid, value)
            log("Engineering: %s restored to defaults" % c["id"])
        else:
            state["engineering_site"] = engineering_defaults("site")
            set_login_required(state["engineering_site"]["login_required"])
            for pid, value in state["engineering_site"].items():
                HW.apply_engineering(None, pid, value)
            log("Engineering: site values restored to defaults")
        mark_sync()
        return {}
    if path == "/api/app-log":
        entries = need(body, "entries", "list")
        for e in entries[:50]:
            if not isinstance(e, dict) or not isinstance(e.get("message"), str):
                raise BadRequest("each entry needs a message")
            app_log.append({k: e.get(k) for k in
                            ("t", "level", "message", "source", "line", "column", "stack")})
        del app_log[:-500]
        return {}

    # ---- settings (master only)
    if path == "/api/settings/lane":
        require_settings()
        lane = find_device(need(body, "lane", "str"))
        if not lane or lane["kind"] != "lane":
            raise BadRequest("no such lane")
        number = need(body, "number", "int") if "number" in body else None
        color = need(body, "color", "str") if "color" in body else None
        name = need(body, "name", "str").strip() if "name" in body else None
        if state["service_panel"] and (number is not None or color is not None):
            # Names are always the site's own; numbers and colours are not.
            raise Conflict("Lane numbers and colours come from the Service Panel")
        if name is not None:
            if len(name) > MAX_LANE_NAME:
                raise BadRequest("Lane names are at most %d characters" % MAX_LANE_NAME)
            if any(ord(ch) < 32 for ch in name):
                raise BadRequest("Lane names can't contain control characters")
        if number is not None:
            if not 1 <= number <= 16:
                raise BadRequest("Lane numbers are 1 to 16")
            if any(l is not lane and l["number"] == number for l in lanes()):
                raise BadRequest("Lane %d is already used" % number)
        if color is not None and color not in LANE_COLORS:
            raise BadRequest("unknown lane colour")
        if number is not None:
            lane["number"] = number
        if color is not None:
            lane["color"] = color
        if name is not None:
            lane["name"] = name     # "" puts it back to "Lane N"
        mark_sync()
        return {}
    if path == "/api/settings/console":
        require_settings()
        c = find_device(need(body, "console", "str"))
        if not c or c["kind"] != "console":
            raise BadRequest("no such console")
        out = need(body, "default_output", "str") if "default_output" in body else None
        vol = need_pct(body, "default_volume") if "default_volume" in body else None
        if out is not None and out not in [o["id"] for o in c["outputs"]]:
            raise BadRequest("That output isn't connected to this console")
        if out is not None:
            c["default_output"] = c["call_output"] = out
        if vol is not None:
            c["default_volume"] = c["call_volume"] = vol
        mark_sync()
        return {}
    if path == "/api/settings/site":
        require_settings()
        if "login_required" in body:
            raise BadRequest("Login is turned on and off on the Engineering screen")
        mins = need(body, "autolock_minutes", "int") if "autolock_minutes" in body else None
        if mins is not None and not 15 <= mins <= 480:
            raise BadRequest("Auto-lock is 15 to 480 minutes")
        if mins is not None:
            state["autolock_minutes"] = mins
        mark_sync()
        return {}
    if path == "/api/users":
        require_settings("manage_users")
        name = need(body, "name", "str").strip()
        pin = need_pin(body)
        role = need(body, "role", "str")
        if not 1 <= len(name) <= 32:
            raise BadRequest("Names are 1 to 32 characters")
        if role not in USER_ROLES:
            raise BadRequest("unknown role")
        if find_user(name):
            raise Conflict("%s already exists" % name)
        users.append(make_user(name, pin, role))
        log("User %s created (%s)" % (name, role))
        mark_sync()
        return {}
    if path == "/api/users/update":
        require_settings("manage_users")
        u = find_user(need(body, "name", "str"))
        role = need(body, "role", "str") if "role" in body else None
        pin = need_pin(body) if "pin" in body else None
        if not u:
            raise BadRequest("no such user")
        if u["builtin"]:
            raise Conflict("The built-in account can't be changed")
        if role is not None and role not in ALL_ROLES:
            raise BadRequest("unknown role")
        if role is not None:
            u["role"] = role
            log("User %s is now %s" % (u["name"], role))
        if pin is not None:
            u["salt"] = os.urandom(8).hex()
            u["pin_hash"] = hash_pin(pin, u["salt"])
            log("PIN reset for %s" % u["name"])
        mark_sync()
        return {}
    if path == "/api/config/save":
        require_settings()
        backup["snapshot"] = {
            "lanes": [(l["id"], l["number"], l["color"], l["name"]) for l in lanes()],
            "consoles": [(c["id"], c["default_output"], c["default_volume"],
                          dict(c["engineering"])) for c in consoles()],
            "engineering_site": dict(state["engineering_site"]),
            "users": copy.deepcopy(users),
            "site": (state["login_required"], state["autolock_minutes"]),
        }
        name = "hubs-config-%s.json" % time.strftime("%Y%m%d-%H%M%S")
        log("Configuration saved to %s" % name)
        return {"file": name}
    if path == "/api/config/restore":
        require_settings()
        snap = backup["snapshot"]
        if not snap:
            raise Conflict("No saved configuration found")
        for lid, number, color, name in snap["lanes"]:
            l = find_device(lid)
            if l:
                l["number"], l["color"], l["name"] = number, color, name
        for cid, out, vol, eng in snap["consoles"]:
            c = find_device(cid)
            if c:
                c["default_output"], c["default_volume"] = out, vol
                c["call_output"], c["call_volume"] = out, vol
                c["engineering"] = dict(eng)
        state["engineering_site"] = dict(snap["engineering_site"])
        apply_all_engineering()
        users[:] = copy.deepcopy(snap["users"])
        state["login_required"], state["autolock_minutes"] = snap["site"]
        state["engineering_site"]["login_required"] = state["login_required"]
        log("Configuration restored")
        mark_sync()
        return {}

    # ---- customer branding (later version; behind features.customer_branding)
    if path == "/api/title":
        state["branding"]["title"] = need(body, "text", "str")[:31]
        return {}
    if path == "/api/brand":
        shade = need(body, "shade", "str")
        if shade not in ("light", "base", "dark"):
            raise BadRequest("bad shade")
        theme = need(body, "theme", "dict")
        base = body.get("base", "")
        if not isinstance(base, str):
            raise BadRequest("base must be a string")
        state["branding"]["theme"] = theme
        state["branding"]["brand"] = {"base": base[:7], "shade": shade}
        return {}

    # ---- simulation (development only; not part of the contract)
    if path.startswith("/api/sim/") and sim_enabled():
        return dispatch_sim(path[len("/api/sim/"):], body)

    return None


def sim_enabled():
    """The simulator drives pretend hardware. With real hardware it would
    fake lanes ringing, so it's off unless asked for (--sim, bench only)."""
    return HW.name == "mock" or ARGS.sim


def dispatch_sim(name, body):
    if name == "lane":
        lane = find_device(need(body, "lane", "str"))
        if not lane or lane["kind"] != "lane":
            raise BadRequest("no such lane")
        if "state" in body:
            st = need(body, "state", "str")
            if st not in ("idle", "ringing", "busy", "held"):
                raise BadRequest("bad state")
            if state["call"] and state["call"]["lane"] == lane["id"]:
                HW.disconnect()
                state["call"] = None
            lane["call"] = {"state": st, "since": time.time() - body.get("ago", 0) if st != "idle" else None}
        if "codes" in body:
            set_device_codes(lane, need(body, "codes", "list"), "sim")
        return {}
    if name == "device":
        d = find_device(need(body, "device", "str"))
        if not d:
            raise BadRequest("no such device")
        set_device_codes(d, need(body, "codes", "list"), "sim")
        return {}
    if name == "console":
        for key in ("i2c", "a2b", "master_link"):
            if key in body:
                state[key] = need(body, key, "bool")
        if "role" in body:
            role = need(body, "role", "str")
            if role not in ("master", "operator"):
                raise BadRequest("bad role")
            mine = me()
            if role == "operator":
                others = [c for c in consoles() if c is not mine]
                if not others:
                    raise BadRequest("an operator needs another console to be the Master")
                for c in consoles():
                    c["role"] = "operator"
                others[0]["role"] = "master"
            else:
                for c in consoles():
                    c["role"] = "operator"
                mine["role"] = "master"
        return {}
    if name == "outputs":
        sync_outputs(need(body, "outputs", "list"))
        return {}
    if name == "features":
        for key in ("answer_without_pin", "customer_branding"):
            if key in body:
                state["features"][key] = need(body, key, "bool")
        return {}
    if name == "usb":
        state["usb"] = need(body, "present", "bool")
        return {}
    if name == "service-panel":
        state["service_panel"] = need(body, "on", "bool")
        return {}
    if name == "bench":
        # Ask the screen to run its drawing test (www/app.js runBench); the
        # results land in the application log as "bench ..." lines.
        state["bench"] = round(time.time(), 3)
        return {}
    if name == "sync":
        mark_sync()
        return {}
    if name == "theme":
        state["branding"]["theme"] = body.get("theme") or {}
        return {}
    if name == "login":
        # Put the console in a given session state without a PIN, for screenshots.
        if "required" in body:
            state["login_required"] = need(body, "required", "bool")
            state["engineering_site"]["login_required"] = state["login_required"]
        if "user" in body:
            u = find_user(body["user"]) if body["user"] else None
            state["session_user"] = u
            if u:
                state["last_user"] = u["name"]
        return {}
    if name == "reset":
        if state.get("call"):
            HW.disconnect()
        reset_site(ARGS)
        apply_all_engineering()
        return {}
    raise BadRequest("unknown simulation")


# ---------------------------------------------------------------- help pages

HELP_DOCS = [
    {"id": "quick-start", "title": "Quick start", "pages": 2},
    {"id": "troubleshooting", "title": "Troubleshooting guide", "pages": 3},
]


def help_index():
    return {"docs": [{"id": d["id"], "title": d["title"],
                      "pages": ["/help/%s-%d.svg" % (d["id"], n + 1) for n in range(d["pages"])]}
                     for d in HELP_DOCS]}


def help_page_svg(doc_id, page):
    doc = next((d for d in HELP_DOCS if d["id"] == doc_id), None)
    if not doc or not 1 <= page <= doc["pages"]:
        return None
    lines = "".join(
        '<rect x="70" y="%d" width="%d" height="10" rx="3" fill="#D5D9E6"/>' % (190 + i * 26, 460 - (i * 37) % 140)
        for i in range(9))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 800" width="600" height="800">'
            '<rect width="600" height="800" fill="#fff"/>'
            '<rect x="70" y="70" width="44" height="44" rx="9" fill="#2B2A5E"/>'
            '<path d="M82 80h7v10h7V80h7v24h-7V96h-7v8h-7z" fill="#fff"/>'
            '<text x="130" y="100" font-family="sans-serif" font-size="26" font-weight="700" fill="#16162E">%s</text>'
            '<text x="70" y="160" font-family="sans-serif" font-size="16" fill="#6B6E8C">'
            'Placeholder page %d of %d. Real help is rendered from the PDF at install.</text>'
            '%s</svg>') % (doc["title"], page, doc["pages"], lines)


# ---------------------------------------------------------------- demo

def demo_loop():
    """Lanes ring on their own: roughly every 25 s an idle lane rings, and an
    unanswered ring gives up after 45 s. Lets someone watch the LEDs without
    driving the simulator by hand."""
    while True:
        time.sleep(1)
        with LOCK:
            now = time.time()
            for lane in lanes():
                c = lane["call"]
                if c["state"] == "ringing" and c["since"] and now - c["since"] > 45:
                    lane["call"] = {"state": "idle", "since": None}
                    log("Missed call on %s" % lane_label(lane), "warn")
            if random.random() < 1 / 25.0:
                idle = [l for l in lanes() if l["call"]["state"] == "idle" and l["health"] != "error"]
                if idle:
                    lane = random.choice(idle)
                    lane["call"] = {"state": "ringing", "since": now}


# ---------------------------------------------------------------- http

class ConsoleHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=WWW_ROOT, **kwargs)

    def do_GET(self):
        path = self.path.split("?")[0]
        with LOCK:
            if path == "/api/status":
                # The kiosk watchdog's heartbeat: only the device's own screen
                # counts, not a laptop or phone looking at the same backend.
                if self.client_address[0] in ("127.0.0.1", "::1"):
                    state["ui_seen"] = time.time()
                return self.send_json(status_payload())
            if path == "/api/health":
                seen = state.get("ui_seen")
                return self.send_json({"ui_seen_ago": round(time.time() - seen, 1) if seen else None})
            if path in ("/demo", "/demo/"):
                return self.send_bytes(DEMO_PAGE.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api/settings":
                try:
                    require_settings()
                except ApiError as exc:
                    return self.send_json({"error": exc.text}, status=exc.status)
                return self.send_json(settings_payload())
            if path == "/api/engineering":
                try:
                    require_engineering()
                except ApiError as exc:
                    return self.send_json({"error": exc.text}, status=exc.status)
                return self.send_json(engineering_payload())
            if path == "/api/app-log":
                return self.send_json({"entries": list(app_log)})
            if path == "/api/sim/hardware" and sim_enabled():
                # The hardware calls each tap made (mock hardware only).
                return self.send_json({"hardware": HW.name, "calls": list(getattr(HW, "calls", []))})
            if path == "/api/help":
                return self.send_json(help_index())
            if path.startswith("/help/") and path.endswith(".svg"):
                stem = path[len("/help/"):-len(".svg")]
                doc_id, _, page = stem.rpartition("-")
                svg = help_page_svg(doc_id, int(page)) if page.isdigit() else None
                if svg is None:
                    return self.send_json({"error": "not found"}, status=404)
                return self.send_bytes(svg.encode("utf-8"), "image/svg+xml")
            if path.startswith("/api/"):
                return self.send_json({"error": "unknown endpoint"}, status=404)
        return super().do_GET()

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self.send_json({"error": "malformed body"}, status=400)
        if not isinstance(body, dict):
            return self.send_json({"error": "body must be a JSON object"}, status=400)

        with LOCK:
            try:
                result = dispatch(path, body)
            except ApiError as exc:
                return self.send_json({"error": exc.text}, status=exc.status)
        if result is None:
            return self.send_json({"error": "unknown endpoint"}, status=404)
        reply = {"ok": True}
        reply.update(result)
        self.send_json(reply)
        if path == "/api/reboot":
            HW.restart_software()

    def send_json(self, payload, status=200):
        self.send_bytes(json.dumps(payload).encode("utf-8"), "application/json", status)

    def send_bytes(self, data, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self):
        if not self.path.startswith("/api/") and not self.path.startswith("/help/"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/status") or self.path.startswith("/api/app-log"):
            return
        super().log_message(fmt, *args)


# ---------------------------------------------------------------- demo panel

# A control page for running a demo: open http://<pi>:8000/demo on a laptop or
# phone (start with --host 0.0.0.0) and make lanes ring, go busy or on hold on
# cue. It drives the /api/sim endpoints, so it is part of this mock only and
# never of the real backend.
DEMO_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>HUBS Audio demo controls</title>
<style>
  :root { --navy:#2B2A5E; --line:#C9CDE0; --bg:#EDEFF5; --dim:#6B6E8C; }
  * { box-sizing:border-box; }
  body { margin:0; font:15px system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:#16162E; }
  header { background:var(--navy); color:#fff; padding:12px 16px; display:flex; justify-content:space-between; align-items:center; }
  header b { letter-spacing:.08em; }
  main { padding:12px 16px 32px; max-width:760px; margin:0 auto; }
  h2 { font-size:11px; letter-spacing:.14em; text-transform:uppercase; color:var(--dim); margin:18px 0 8px; }
  .card { background:#fff; border:1px solid var(--line); border-radius:10px; padding:10px 12px; }
  .lane { display:flex; flex-wrap:wrap; align-items:center; gap:8px; padding:8px 0; border-bottom:1px solid #E2E5EF; }
  .lane:last-child { border-bottom:0; }
  .dot { width:14px; height:14px; border-radius:50%; flex:none; }
  .name { font-weight:700; min-width:140px; flex:1; }
  .state { font-size:12px; color:var(--dim); min-width:90px; }
  button { font:inherit; font-weight:600; border:1px solid var(--line); background:#F5F6FA; color:var(--navy);
           border-radius:8px; padding:9px 12px; cursor:pointer; }
  button.primary { background:var(--navy); color:#fff; border-color:var(--navy); }
  button.on { background:var(--navy); color:#fff; }
  .row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  #msg { font-size:13px; color:var(--dim); min-height:18px; margin-top:8px; }
</style></head>
<body>
<header><b>HUBS AUDIO &middot; DEMO CONTROLS</b><span id="conn">&hellip;</span></header>
<main>
  <div class="row">
    <button class="primary" onclick="ringRandom()">Ring a random lane</button>
    <button onclick="allIdle()">All lanes idle</button>
    <button onclick="sim('reset', {})">Reset everything</button>
  </div>
  <div id="msg"></div>

  <h2>Lanes</h2>
  <div class="card" id="lanes">Loading&hellip;</div>

  <h2>Console</h2>
  <div class="card">
    <div class="row" style="padding:6px 0">
      <span style="flex:1">Login required (Locked screen)</span>
      <button id="login-on" onclick="sim('login', {required:true, user:null})">On</button>
      <button id="login-off" onclick="sim('login', {required:false, user:'Hamilton Audio'})">Off</button>
    </div>
    <div class="row" style="padding:6px 0">
      <span style="flex:1">Answer a ringing lane without a PIN</span>
      <button id="awp-on" onclick="sim('features', {answer_without_pin:true})">On</button>
      <button id="awp-off" onclick="sim('features', {answer_without_pin:false})">Off</button>
    </div>
    <div class="row" style="padding:6px 0">
      <span style="flex:1">Audio chain link (status light)</span>
      <button id="a2b-on" onclick="sim('console', {a2b:true})">OK</button>
      <button id="a2b-off" onclick="sim('console', {a2b:false})">Failed</button>
    </div>
  </div>
  <p style="font-size:12px;color:var(--dim)">Ringing: the lane rings on the console until someone answers it there.
  Busy: in a call on another console. Hold: the on-hold reminder. Fault: out of service.</p>
</main>
<script>
var COLORS = {red:"#E0302A",orange:"#F07A1A",amber:"#F5A300",yellow:"#F2D21B",lime:"#9BD62A",green:"#25A244",
  teal:"#12A08E",cyan:"#1BC3E0",sky:"#3B9BF0",blue:"#2257D6",indigo:"#4B3FC4",violet:"#7B4BD8",purple:"#9C3FB8",
  magenta:"#D62F9E",pink:"#F27AB0",white:"#DDDDDD"};
var STATE = {idle:"No call", ringing:"Ringing", active:"In a call (here)", busy:"Busy (other console)", held:"On hold"};
var last = null;
function say(t) { document.getElementById("msg").textContent = t; }
function sim(name, body) {
  return fetch("/api/sim/" + name, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)})
    .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); }); })
    .then(poll).catch(function (e) { say("Didn't work: " + e.message); });
}
function laneState(id, state) { return sim("lane", {lane:id, state:state}); }
function fault(id, on) {
  return sim("lane", {lane:id, codes: on ? [{code:"DEMO-FAULT", severity:"error", text:"Out of service (demo)"}] : []});
}
function lanes() { return (last ? last.devices : []).filter(function (d) { return d.kind === "lane"; })
  .sort(function (a, b) { return a.number - b.number; }); }
function ringRandom() {
  var idle = lanes().filter(function (l) { return l.call.state === "idle" && l.health !== "error"; });
  if (!idle.length) return say("No idle lane to ring.");
  var l = idle[Math.floor(Math.random() * idle.length)];
  laneState(l.id, "ringing"); say((l.name || "Lane " + l.number) + " is ringing.");
}
function allIdle() {
  var busy = lanes().filter(function (l) { return l.call.state !== "idle" && l.call.state !== "active"; });
  Promise.all(busy.map(function (l) { return laneState(l.id, "idle"); })).then(poll);
}
function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]; }); }
function render() {
  var html = lanes().map(function (l) {
    var name = l.name || ("Lane " + l.number), st = l.call.state, bad = l.health === "error";
    return '<div class="lane"><span class="dot" style="background:' + (COLORS[l.color] || "#ccc") + '"></span>' +
      '<span class="name">' + esc(name) + (l.name ? ' <span style="color:#94A0BB">(' + l.number + ')</span>' : '') + '</span>' +
      '<span class="state">' + (bad ? "Out of service" : (STATE[st] || st)) + '</span>' +
      '<button class="' + (st === "ringing" ? "on" : "") + '" onclick="laneState(\'' + l.id + '\',\'ringing\')">Ring</button>' +
      '<button class="' + (st === "busy" ? "on" : "") + '" onclick="laneState(\'' + l.id + '\',\'busy\')">Busy</button>' +
      '<button class="' + (st === "held" ? "on" : "") + '" onclick="laneState(\'' + l.id + '\',\'held\')">Hold</button>' +
      '<button onclick="laneState(\'' + l.id + '\',\'idle\')">Idle</button>' +
      '<button class="' + (bad ? "on" : "") + '" onclick="fault(\'' + l.id + '\',' + !bad + ')">Fault</button></div>';
  }).join("");
  document.getElementById("lanes").innerHTML = html || "No lanes.";
  function on(id, yes) { document.getElementById(id).className = yes ? "on" : ""; }
  on("login-on", last.session.login_required); on("login-off", !last.session.login_required);
  on("awp-on", last.features.answer_without_pin); on("awp-off", !last.features.answer_without_pin);
  on("a2b-on", last.console.a2b); on("a2b-off", !last.console.a2b);
}
function poll() {
  return fetch("/api/status").then(function (r) { return r.json(); }).then(function (j) {
    last = j; document.getElementById("conn").textContent = "connected"; render();
  }).catch(function () { document.getElementById("conn").textContent = "no backend"; });
}
poll(); setInterval(poll, 1000);
</script>
</body></html>
"""


ARGS = None


def main():
    global ARGS
    ap = argparse.ArgumentParser(description="HUBS Audio console mock backend (API v%d)" % API_VERSION)
    ap.add_argument("port", nargs="?", type=int, default=8000)
    ap.add_argument("--lanes", type=int, default=3, help="lanes on the chain (default 3)")
    ap.add_argument("--consoles", type=int, default=3, help="consoles on the chain (default 3)")
    ap.add_argument("--role", choices=["master", "operator"], default="master",
                    help="this console's role (default master)")
    ap.add_argument("--login-required", action="store_true", help="start at the Locked screen")
    ap.add_argument("--demo", action="store_true", help="lanes ring on their own")
    ap.add_argument("--hardware", default="mock",
                    help="the hardware: mock (default; pretend) or pi (the console's own, "
                         "through src/hardware; see hubs_hw/pi.py)")
    ap.add_argument("--sim", action="store_true",
                    help="keep the /api/sim simulator (and /demo) with real hardware; bench only")
    ap.add_argument("--host", default="127.0.0.1",
                    help="address to listen on (default 127.0.0.1; 0.0.0.0 lets a laptop or phone "
                         "on the same network open the demo controls at /demo)")
    ARGS = ap.parse_args()
    if ARGS.lanes + ARGS.consoles > MAX_DEVICES:
        raise SystemExit("at most %d devices per site (lanes + consoles)" % MAX_DEVICES)
    if ARGS.consoles < 1 or ARGS.lanes < 1:
        raise SystemExit("need at least one lane and one console")

    global HW
    HW = hubs_hw.load(ARGS.hardware)
    reset_site(ARGS)
    HW.start(Site())
    apply_all_engineering()
    threading.Thread(target=hardware_loop, daemon=True).start()
    if ARGS.demo:
        threading.Thread(target=demo_loop, daemon=True).start()

    # One thread per request (state is guarded by LOCK), so a slow client,
    # such as a phone on the demo page, never holds up the console's own
    # requests.
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer((ARGS.host, ARGS.port), ConsoleHandler)
    print("HUBS Audio backend (API v%d), %s hardware, on http://%s:%d" % (
        API_VERSION, HW.name, ARGS.host, ARGS.port))
    print("  %d lanes, %d consoles, this console is the %s%s%s" % (
        len(lanes()), len(consoles()), me()["role"],
        ", login required" if ARGS.login_required else "",
        ", demo ringing on" if ARGS.demo else ""))
    print("  developer password %s; engineering code %s; users: Alex Teller 1111, "
          "Sam Tech 2222, Pat Admin 3333, Jo Owner 4444" % (DEV_PASSWORD, ENGINEERING_CODE))
    if ARGS.host == "127.0.0.1":
        print("  demo controls: http://127.0.0.1:%d/demo (start with --host 0.0.0.0 to open "
              "them from a laptop or phone)" % ARGS.port)
    else:
        print("  demo controls: http://<this device's address>:%d/demo" % ARGS.port)
    # systemd stops the service with SIGTERM: leave the hardware safe
    # (amplifier muted, mic off) on that as well as on Ctrl+C.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        with LOCK:
            HW.stop()


if __name__ == "__main__":
    main()
