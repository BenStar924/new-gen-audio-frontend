#!/usr/bin/env python3
"""Record example requests and replies from dev-server.py into api-examples/.

Each file is one exchange, exactly as the working backend answers it: the
request (method, path, body) and the reply (status, body). They sit next to
API.md as concrete examples to compare a backend's answers with. Times and
salts differ from run to run; everything else is what the UI expects.

    python3 tools/record-api-examples.py        # rewrites api-examples/
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "api-examples")
PORT = 8977
BASE = "http://127.0.0.1:%d" % PORT


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def main():
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "dev-server.py"), str(PORT),
                             "--lanes", "4", "--consoles", "2"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                call("GET", "/api/status")
                break
            except OSError:
                time.sleep(0.1)
        shutil.rmtree(OUT, ignore_errors=True)
        os.makedirs(OUT)
        index = []

        def record(name, what, method, path, body=None, setup=None):
            if setup:
                for args in setup:
                    call(*args)
            status, reply = call(method, path, body)
            example = {"what": what, "request": {"method": method, "path": path}, "reply": {"status": status, "body": reply}}
            if body is not None:
                example["request"]["body"] = body
            with open(os.path.join(OUT, name + ".json"), "w") as f:
                json.dump(example, f, indent=2)
                f.write("\n")
            index.append((name, what, method, path, status))

        sim = lambda name, body: ("POST", "/api/sim/" + name, body)
        record("01-status-idle", "Status with nothing happening", "GET", "/api/status")
        record("02-status-ringing", "Status with lane 2 ringing and lane 3 in a call on another console",
               "GET", "/api/status",
               setup=[sim("lane", {"lane": "lane-2", "state": "ringing", "ago": 12}),
                      sim("lane", {"lane": "lane-3", "state": "busy", "ago": 40})])
        record("03-call", "Answer the ringing lane", "POST", "/api/call", {"lane": "lane-2"})
        record("04-status-in-call", "Status during that call", "GET", "/api/status")
        record("05-call-volume", "Change the call volume", "POST", "/api/call/volume", {"value": 75})
        record("06-call-volume-bad", "A volume out of range is refused, never clamped",
               "POST", "/api/call/volume", {"value": 140})
        record("07-call-busy-lane", "Calling while already in a call", "POST", "/api/call", {"lane": "lane-1"})
        record("08-hangup", "Hang up", "POST", "/api/call/hangup", {})
        record("09-help", "The help manuals", "GET", "/api/help")
        record("10-health", "The kiosk watchdog's view (optional endpoint)", "GET", "/api/health")
        record("11-auth-developer", "Developer password", "POST", "/api/auth",
               {"scope": "developer", "password": "9999"})
        record("12-auth-engineering", "Engineering code", "POST", "/api/auth",
               {"scope": "engineering", "password": "2468"})
        record("13-engineering", "The Engineering parameters", "GET", "/api/engineering")
        record("14-settings", "Settings (Master only)", "GET", "/api/settings")
        record("15-settings-lane-name", "Name a lane", "POST", "/api/settings/lane",
               {"lane": "lane-1", "name": "Drive Up Pharmacy"})
        record("16-login-locked", "Log in", "POST", "/api/login", {"username": "Pat Admin", "pin": "3333"},
               setup=[sim("login", {"required": True, "user": None})])
        record("17-login-wrong-pin", "A wrong PIN", "POST", "/api/login", {"username": "Pat Admin", "pin": "0000"})

        with open(os.path.join(OUT, "README.md"), "w") as f:
            f.write("# API examples\n\n"
                    "Real exchanges with the working backend (`dev-server.py`), recorded by\n"
                    "`tools/record-api-examples.py`. API.md is the contract; these show it\n"
                    "concretely. Times, salts and timestamps differ from run to run.\n\n"
                    "| File | What | Request | Status |\n| --- | --- | --- | --- |\n")
            for name, what, method, path, status in index:
                f.write("| [%s](%s.json) | %s | `%s %s` | %d |\n" % (name, name, what, method, path, status))
        print("wrote %d examples to %s" % (len(index), os.path.relpath(OUT, ROOT)))
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
