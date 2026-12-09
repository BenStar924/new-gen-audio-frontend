# API examples

Real exchanges with the working backend (`dev-server.py`), recorded by
`tools/record-api-examples.py`. API.md is the contract; these show it
concretely. Times, salts and timestamps differ from run to run.

| File | What | Request | Status |
| --- | --- | --- | --- |
| [01-status-idle](01-status-idle.json) | Status with nothing happening | `GET /api/status` | 200 |
| [02-status-ringing](02-status-ringing.json) | Status with lane 2 ringing and lane 3 in a call on another console | `GET /api/status` | 200 |
| [03-call](03-call.json) | Answer the ringing lane | `POST /api/call` | 200 |
| [04-status-in-call](04-status-in-call.json) | Status during that call | `GET /api/status` | 200 |
| [05-call-volume](05-call-volume.json) | Change the call volume | `POST /api/call/volume` | 200 |
| [06-call-volume-bad](06-call-volume-bad.json) | A volume out of range is refused, never clamped | `POST /api/call/volume` | 400 |
| [07-call-busy-lane](07-call-busy-lane.json) | Calling while already in a call | `POST /api/call` | 409 |
| [08-hangup](08-hangup.json) | Hang up | `POST /api/call/hangup` | 200 |
| [09-help](09-help.json) | The help manuals | `GET /api/help` | 200 |
| [10-health](10-health.json) | The kiosk watchdog's view (optional endpoint) | `GET /api/health` | 200 |
| [11-auth-developer](11-auth-developer.json) | Developer password | `POST /api/auth` | 200 |
| [12-auth-engineering](12-auth-engineering.json) | Engineering code | `POST /api/auth` | 200 |
| [13-engineering](13-engineering.json) | The Engineering parameters | `GET /api/engineering` | 200 |
| [14-settings](14-settings.json) | Settings (Master only) | `GET /api/settings` | 200 |
| [15-settings-lane-name](15-settings-lane-name.json) | Name a lane | `POST /api/settings/lane` | 200 |
| [16-login-locked](16-login-locked.json) | Log in | `POST /api/login` | 200 |
| [17-login-wrong-pin](17-login-wrong-pin.json) | A wrong PIN | `POST /api/login` | 403 |
