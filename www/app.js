/* HUBS Audio console, UI.
 *
 * One Alpine component drives every screen; the screen shown is derived from
 * backend state (see `view`), never stored separately, so the UI cannot drift
 * from what the backend says: a call always takes the whole screen, a locked
 * console always shows the Locked screen.
 *
 * Built from the HUBS Audio UI/UX Design KPI. The API it talks to is API.md
 * (contract v2). Two rules from that document shape this file:
 *
 *   - Role gating goes through ONE check. Nothing here says `if master`;
 *     every screen and control asks can(capability), and the matrix lives in
 *     CAPABILITIES below.
 *   - Device status has ONE source. The lane grid, the status light, the A2B
 *     chain diagram and "this console's errors" all derive from `devices`.
 *
 * Loaded before vendor/alpine.min.js (both deferred, so document order is
 * execution order) and registers the component on alpine:init.
 */

/* ---------- application error capture ----------
 *
 * Feeds the Developer screen's application log. Uncaught errors, unhandled
 * promise rejections and the app's own console.error / console.warn calls are
 * batched to the local backend (there is no internet for a cloud tracker).
 * Failures to send are swallowed silently: reporting them would log another
 * error, which would try to send, and so on. */
(function () {
  var queue = [];
  var timer = null;
  var MAX_QUEUE = 50;

  function iso() { return new Date().toISOString(); }

  function push(entry) {
    if (queue.length >= MAX_QUEUE) return;          /* an error storm must not flood the Pi */
    entry.t = entry.t || iso();
    queue.push(entry);
    if (!timer) timer = setTimeout(flush, 1000);
  }

  function flush() {
    timer = null;
    if (!queue.length) return;
    var batch = queue.splice(0, queue.length);
    try {
      fetch("/api/app-log", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ entries: batch })
      }).catch(function () {});
    } catch (e) { /* nowhere to report it */ }
  }

  /* For the app's own notes, such as tap timings (level "info"). */
  window.HUBS_LOG = function (level, message) {
    push({ level: level, message: message, source: "", line: 0, column: 0, stack: "" });
  };

  window.addEventListener("error", function (e) {
    push({ level: "error", message: String(e.message || "Error"), source: e.filename || "",
           line: e.lineno || 0, column: e.colno || 0, stack: (e.error && e.error.stack) || "" });
  });

  window.addEventListener("unhandledrejection", function (e) {
    var r = e.reason;
    push({ level: "error", message: "Unhandled rejection: " + (r && r.message ? r.message : String(r)),
           source: "", line: 0, column: 0, stack: (r && r.stack) || "" });
  });

  ["error", "warn"].forEach(function (level) {
    var original = console[level];
    console[level] = function () {
      try {
        var text = Array.prototype.map.call(arguments, function (a) {
          return typeof a === "string" ? a : (a && a.message) || JSON.stringify(a);
        }).join(" ");
        push({ level: level, message: text, source: "", line: 0, column: 0,
               stack: (new Error().stack || "").split("\n").slice(2).join("\n") });
      } catch (e) { /* never let capture break logging */ }
      return original.apply(console, arguments);
    };
  });
})();

/* ---------- tap timing ----------
 *
 * Every tap that changes the screen is timed in three parts, on the device
 * itself, and written to the application log (Developer screen, or
 * GET /api/app-log):
 *   finger  touch down to touch up, as the touchscreen reports it
 *   app     touch up to the new screen being chosen
 *   draw    from then until the new screen has been painted
 * Registered before the input guard, so a tap the guard drops is logged as
 * ignored rather than missing. */
var TAP = { down: 0, up: 0, label: "" };

window.addEventListener("pointerdown", function (event) {
  var el = event.target && event.target.closest && event.target.closest("button,[data-lane]");
  TAP.down = performance.now(); TAP.up = 0;
  TAP.label = el ? (el.getAttribute("aria-label") || el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 24) : "screen";
}, { capture: true, passive: true });
window.addEventListener("pointerup", function () { TAP.up = performance.now(); },
                        { capture: true, passive: true });

function traceScreenChange(from, to) {
  var chosen = performance.now();
  /* A button that acts on the press has no release yet: finger is 0. */
  var start = TAP.up || TAP.down;
  if (!start || chosen - start > 3000) return;       /* not caused by a tap */
  var tap = { label: TAP.label, finger: TAP.up ? TAP.up - TAP.down : 0, app: chosen - start };
  TAP.up = 0; TAP.down = 0;
  requestAnimationFrame(function () {
    requestAnimationFrame(function () {
      var draw = performance.now() - chosen;
      var line = "tap " + (tap.label || "?") + " (" + from + " -> " + to + "): finger " +
                 Math.round(tap.finger) + " ms, app " + Math.round(tap.app) + " ms, draw " +
                 Math.round(draw) + " ms, total " + Math.round(tap.finger + tap.app + draw) + " ms";
      if (window.HUBS_LOG) window.HUBS_LOG("info", line);
    });
  });
}

/* ---------- fit to the panel ----------
 *
 * The layout is designed at 800x480 on a 7-inch panel. It is scaled with CSS
 * zoom (which WebKit has long supported), set before Alpine paints so there
 * is no visible jump. Three modes, chosen per device from the page URL that
 * the kiosk opens (kiosk.sh builds it from CONSOLE_PANEL_INCHES and
 * CONSOLE_SCALE in the kiosk unit):
 *
 *   (default)       fit: as large as the panel allows. Right for 7-inch
 *                   panels of any resolution, such as the production
 *                   Waveshare 7" 1024x600 (scale 1.25).
 *   ?panel=10.1     physical: the panel's diagonal in inches. Controls keep
 *                   the physical size they were designed at (a 64px touch
 *                   target stays about 15mm), so a bigger panel shows more
 *                   room instead of bigger buttons.
 *   ?scale=1.4      exact: a fixed factor, for tuning by eye.
 *
 * And, with any of them, ?screen=1024x600 (CONSOLE_SCREEN) fits the UI into
 * that box at the top left of the window: for a panel that shows less of
 * the picture than the video mode the Pi sends it.
 *
 * Whatever the mode, the scale never exceeds what fits: the 800x480 layout
 * must always be on screen. The result is kept in window.HUBS_DISPLAY and
 * shown on the Developer screen. */
var DESIGN_WIDTH = 800, DESIGN_HEIGHT = 480, DESIGN_INCHES = 7;

function displayScale(width, height, query) {
  var params = new URLSearchParams(query || "");
  /* ?screen=1024x600: lay out in that box (top left) instead of the whole
     window, for a panel that shows less than the video mode it is sent. */
  var box = /^(\d{3,4})x(\d{3,4})$/.exec(params.get("screen") || "");
  var boxed = false;
  if (box && +box[1] >= 320 && +box[2] >= 240) {
    width = Math.min(width, +box[1]); height = Math.min(height, +box[2]); boxed = true;
  }
  var fit = Math.min(width / DESIGN_WIDTH, height / DESIGN_HEIGHT);
  var scale = fit, mode = "fit";
  var exact = parseFloat(params.get("scale"));
  var inches = parseFloat(params.get("panel"));
  if (exact >= 0.5 && exact <= 4) {
    scale = exact; mode = "scale";
  } else if (inches >= 3 && inches <= 32) {
    var designPpi = Math.sqrt(DESIGN_WIDTH * DESIGN_WIDTH + DESIGN_HEIGHT * DESIGN_HEIGHT) / DESIGN_INCHES;
    var panelPpi = Math.sqrt(width * width + height * height) / inches;
    scale = panelPpi / designPpi; mode = "panel";
  }
  var clamped = scale > fit;
  if (clamped) scale = fit;
  return { width: width, height: height, mode: mode, clamped: clamped, boxed: boxed,
           scale: Math.floor(scale * 100) / 100 };
}

/* The page is given an exact size in pixels rather than "100% of the
   window": how percentages and viewport units interact with zoom differs
   between browser engines (Chromium on a laptop, WebKit in Cog on the
   device), and a size in px scales the same way in every one of them. */
(function () {
  function apply() {
    var d = displayScale(window.innerWidth, window.innerHeight, window.location.search);
    /* ?cursor=none (set by the kiosk): no mouse pointer over the UI. */
    if (/(^|[?&])cursor=none(&|$)/.test(window.location.search)) document.documentElement.classList.add("no-cursor");
    window.HUBS_DISPLAY = d;
    document.documentElement.style.zoom = d.scale === 1 ? "" : String(d.scale);
    var body = document.body;
    if (body) {
      body.style.width = d.width / d.scale + "px";
      body.style.height = d.height / d.scale + "px";
      /* In a ?screen box, full-screen overlays fill the box, not the window. */
      body.style.contain = d.boxed ? "layout" : "";
    }
  }
  if (document.body) apply(); else document.addEventListener("DOMContentLoaded", apply);
  window.addEventListener("resize", apply);
})();

/* ---------- constants ---------- */

var API_VERSION = 2;
var BUILTIN_USER = "Hamilton Audio";

/* Every UI-side timer, together. Values marked (open) in the design doc are
   placeholders inside its stated ranges. */
var TIMERS = {
  screensaverMs:          5 * 60 * 1000,   /* fixed */
  screensaverMoveMs:      8 * 1000,        /* the logo jumps somewhere new, against burn-in */
  settingsIdleMs:        10 * 60 * 1000,   /* open: 5-20 min */
  troubleshootingIdleMs: 10 * 60 * 1000,   /* open: 5-20 min */
  developerIdleMs:        3 * 60 * 1000,   /* open: 2-5 min */
  engineeringIdleMs:     10 * 60 * 1000,   /* open; the backend unlock lapses too */
  longPressMs:            2000,            /* hidden Developer entry */
  pollMs:                 1000,
  requestTimeoutMs:       3000,
  noticeMs:               4000,
  /* Taps are ignored for a moment after the screen changes, so taps meant
     for the old screen can't land on the new one: after a call ends the
     lane keys appear where Hang up was, and a second tap on Hang up would
     otherwise call a lane. Kept short now that a screen draws in about
     0.1 s on the Pi: long enough to swallow a double or triple tap on
     Hang up, short enough not to eat the next deliberate tap. */
  callEndGuardMs:          500,
  screenChangeGuardMs:     150
};

/* The provisional capability matrix. The design doc defers the full
   permission matrix, so this is the single place it changes, and the backend
   must enforce the same table (API.md). `console: null` means any console. */
var USER_ROLES = ["user", "technician", "admin", "owner"];
var CAPABILITIES = {
  troubleshooting:    { console: null,     roles: USER_ROLES },
  settings:           { console: "master", roles: ["technician", "admin", "owner"] },
  manage_users:       { console: "master", roles: ["admin", "owner"] },
  chain_diagram:      { console: "master", roles: USER_ROLES },
  restart_lane_audio: { console: "master", roles: ["technician", "admin", "owner"] }
};

var ROLE_LABELS = {
  user: "Teller", technician: "Technician", admin: "Admin", owner: "Owner", disabled: "Disabled"
};

/* PLACEHOLDERS for Hamilton's 16 pneumatic lane LED colours, which have not
   been supplied. A site has at most 16 devices, so every lane can have its own
   colour. These are identity, not theme: they match physical LEDs and do not
   follow the runtime palette. */
var LANE_COLORS = {
  red: "#E0302A", orange: "#F07A1A", amber: "#F5A300", yellow: "#F2D21B",
  lime: "#9BD62A", green: "#25A244", teal: "#12A08E", cyan: "#1BC3E0",
  sky: "#3B9BF0", blue: "#2257D6", indigo: "#4B3FC4", violet: "#7B4BD8",
  purple: "#9C3FB8", magenta: "#D62F9E", pink: "#F27AB0", white: "#F4F4F4"
};
var LANE_COLOR_ORDER = Object.keys(LANE_COLORS);

/* ---------- colour helpers ---------- */

function hexToRgb(hex) {
  if (typeof hex !== "string") return null;
  var m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return null;
  var n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function rgbToHex(rgb) {
  return "#" + rgb.map(function (c) {
    var v = Math.max(0, Math.min(255, Math.round(c))).toString(16);
    return v.length === 1 ? "0" + v : v;
  }).join("");
}

function relLum(rgb) {
  var a = rgb.map(function (c) {
    c /= 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2];
}

function contrast(a, b) {
  var la = relLum(a), lb = relLum(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

function mix(a, b, t) {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
}

var WHITE = [255, 255, 255], BLACK = [0, 0, 0];

/* CSS variables for one lane's call light, which is in the lane's colour:
   the colour itself; a "ring" shade of it dark enough to read on white
   (outline and icon of an unlit light, which is how the lane stays
   identifiable when idle); a pale "soft" tint (dim: in a call on another
   console); and an ink for the icon on the full colour (lit). Computed here
   rather than with color-mix(), which older WPE builds lack. */
function laneVars(colorId) {
  var hex = LANE_COLORS[colorId] || LANE_COLORS.white;
  var rgb = hexToRgb(hex);
  var ink = contrast(rgb, BLACK) >= contrast(rgb, WHITE) ? "#111111" : "#FFFFFF";
  var ring = rgb, guard = 0;
  while (contrast(ring, WHITE) < 3 && guard < 40) { ring = mix(ring, BLACK, 0.06); guard++; }
  return "--lane:" + hex + ";--lane-ink:" + ink +
         ";--lane-ring:" + rgbToHex(ring) +
         ";--lane-soft:" + rgbToHex(mix(rgb, WHITE, 0.72));
}

/* ---- customer branding (later version; behind features.customer_branding) ----
   Kept so the capability is ready: the installer picks a hue and a shade and
   the palette is derived with legibility guaranteed. v1 ships Hamilton only. */

function darkenForWhite(rgb) {
  var r = rgb, guard = 0;
  while (contrast(r, WHITE) < 4.5 && guard < 40) { r = mix(r, BLACK, 0.06); guard++; }
  return r;
}

function inkFor(chrome) {
  var ink = mix(chrome, BLACK, 0.82);
  if (contrast(ink, chrome) < 4.5) ink = [17, 17, 17];
  return ink;
}

function deriveBrandTheme(baseHex, shade) {
  var rgb = hexToRgb(baseHex);
  if (!rgb) return {};
  var chrome, onDark, self;
  if (shade === "light") {
    chrome = mix(rgb, WHITE, 0.78);
    onDark = true;
    self = darkenForWhite(rgb);
  } else {
    chrome = darkenForWhite(rgb);
    if (shade === "dark") chrome = mix(chrome, BLACK, 0.28);
    onDark = false;
    self = chrome;
  }
  return {
    navy: rgbToHex(chrome),
    "navy-d": rgbToHex(mix(chrome, BLACK, 0.35)),
    "navy-tint": onDark ? rgbToHex(mix(rgb, BLACK, 0.2)) : rgbToHex(mix(chrome, WHITE, 0.6)),
    onchrome: onDark ? rgbToHex(inkFor(chrome)) : "#FFFFFF",
    ink: rgbToHex(self)
  };
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

/* True when two JSON-shaped values differ. */
function differs(a, b) { return JSON.stringify(a) !== JSON.stringify(b); }

function pad2(n) { return (n < 10 ? "0" : "") + n; }

/* ---------- the component ---------- */

document.addEventListener("alpine:init", function () {
  Alpine.data("hubsConsole", function () {
    return {
      uiVersion: "1.0.0",

      /* Display size and scale, for the Developer screen. */
      get screenSizeText() {
        return "Screen " + window.innerWidth + " × " + window.innerHeight;
      },
      get displayText() {
        var d = window.HUBS_DISPLAY;
        if (!d) return "";
        return d.width + "x" + d.height + " · scale " + d.scale + " (" + d.mode +
               (d.clamped ? ", limited to fit" : "") + ")";
      },
      apiVersion: API_VERSION,
      backendApi: null,
      builtinUser: BUILTIN_USER,
      roleLabels: ROLE_LABELS,
      laneColorOrder: LANE_COLOR_ORDER,

      /* ---- mirrored from GET /api/status ---- */
      connected: false,
      consoleInfo: { id: "", role: "operator", i2c: true, a2b: true, master_link: true },
      devices: [],
      call: null,
      outputs: [],
      session: { user: null, login_required: false, last_user: "", pin_length: 4, autolock_minutes: 150 },
      sync: { pending: 0, total: 0 },
      servicePanel: false,
      features: { answer_without_pin: false, customer_branding: false },
      branding: { title: "", theme: {}, brand: { base: "", shade: "base" } },
      message: "",

      /* Backend clock: the Master Controller pushes time to every console, so
         timers and the date use it rather than the browser's own clock. */
      serverOffset: 0,
      nowS: Date.now() / 1000,

      /* ---- local UI state ---- */
      screen: "main",              /* main | settings | troubleshooting | help | engineering */
      pendingLane: "",             /* a tap in flight */
      hangingUp: false,            /* a hang-up in flight */
      statusEpoch: 0,              /* bumped by each optimistic change */
      actionsInFlight: 0,          /* optimistic changes awaiting the backend */
      settingsFetched: false,
      benchSeen: null,
      benching: false,
      hangUpTimer: null,
      notice: "",
      noticeUntil: 0,
      lastActivity: Date.now(),
      screensaver: false,
      menuOpen: false,             /* the H menu in the rail */
      saverPos: { x: 50, y: 45 },  /* screensaver logo, % of the screen */
      saverMovedAt: 0,
      restarting: false,

      /* Loading screen: shown from first paint until the backend first
         answers, so the operator never sees an empty, half-working console
         while the device boots. */
      booted: false,
      bootStartS: Date.now() / 1000,

      dev: { unlocked: false, mode: null, returnTo: "troubleshooting", log: [] },

      /* Engineering: code-locked fine audio tuning, Master only. `data` is
         GET /api/engineering; `target` is "site" or a console id. */
      eng: { unlocked: false, data: null, target: "" },
      help: { docs: [], doc: null, page: 0 },
      login: { username: "", valid: false, pin: "", error: "", checking: false },
      confirmBox: { open: false, title: "", body: "", okLabel: "", danger: false, action: null },
      picker: { open: false, title: "", options: [], value: "", commit: null },
      chainSelected: "",

      settings: null,
      settingsTab: "lanes",
      settingsConsole: "",
      settingsResult: "",

      themeSig: "",
      themeKeys: [],
      longPressTimer: null,

      kb: { open: false, mode: "number", label: "", value: "", secret: false, commit: null, max: 32,
            caps: false, capsLock: false },

      /* ================= derived ================= */

      get user() { return this.session.user; },

      get lanes() {
        return this.devices
          .filter(function (d) { return d.kind === "lane"; })
          .sort(function (a, b) { return a.number - b.number; });
      },

      get chain() {
        return this.devices.slice().sort(function (a, b) { return a.position - b.position; });
      },

      get me() {
        var id = this.consoleInfo.id;
        return this.devices.find(function (d) { return d.id === id; }) || null;
      },

      get isMaster() { return this.consoleInfo.role === "master"; },

      get locked() {
        return this.session.login_required && !this.session.user;
      },

      get ringingLanes() {
        return this.lanes.filter(function (l) { return l.call && l.call.state === "ringing"; });
      },

      /* The ringing lane that has waited longest: its wait timer is the
         highlighted one. */
      get nextLane() {
        var best = null;
        this.ringingLanes.forEach(function (l) {
          if (l.health === "error") return;
          var since = l.call.since || Infinity;
          if (!best || since < (best.call.since || Infinity)) best = l;
        });
        return best;
      },

      get callLane() {
        if (!this.call) return null;
        var id = this.call.lane;
        return this.devices.find(function (d) { return d.id === id; }) || null;
      },

      /* What is on screen, in priority order. A call always wins: the design
         doc makes the in-call screen the only thing usable during a call. */
      get view() {
        if (this.restarting) return "restarting";
        if (this.call) return "call";
        if (this.dev.unlocked) return "developer";
        if (this.locked) return "locked";
        if (this.screen === "engineering" && !this.eng.unlocked) return "troubleshooting";
        return this.screen;
      },

      /* The status light, one rule for every screen: red for any error
         anywhere or a failed heartbeat; yellow for warnings only; else green. */
      get statusLevel() {
        var c = this.consoleInfo;
        if (!this.connected || !c.i2c || !c.a2b || !c.master_link) return "error";
        var worst = "ok";
        this.devices.forEach(function (d) {
          if (d.health === "error") worst = "error";
          else if (d.health === "warning" && worst !== "error") worst = "warning";
        });
        return worst;
      },

      get statusLabel() {
        return { ok: "System OK", warning: "Warning", error: "Error" }[this.statusLevel];
      },

      get apiMismatch() {
        return this.backendApi !== null && this.backendApi !== this.apiVersion;
      },

      get statusLine() {
        if (this.apiMismatch) {
          return "Backend API v" + this.backendApi + ", this UI needs v" + this.apiVersion +
                 ", so update one side";
        }
        if (!this.connected) return "No response from the console backend";
        if (this.notice && Date.now() < this.noticeUntil) return this.notice;
        return this.message;
      },

      get title() {
        return (this.features.customer_branding && this.branding.title) || "HUBS Audio";
      },

      get laneCols() {
        var n = this.lanes.length;
        return n <= 8 ? Math.max(n, 1) : Math.ceil(n / 2);
      },

      /* After 20 s without an answer the loading screen says what it is
         waiting for, so a stuck boot doesn't look like a frozen screen. */
      get bootSlow() {
        /* nowS first: it ticks every 250 ms, and reading it is what makes
           Alpine re-check this. (Before the backend answers, nowS is the
           browser's own clock.) */
        var elapsed = this.nowS - this.bootStartS;
        return !this.booted && elapsed > 20;
      },

      get laneRows() { return this.lanes.length <= 8 ? 1 : 2; },

      /* Pixel sizes for the identity graphic and LED button. Fixed steps
         rather than percentages: the LED must stay round whichever of the
         tile's width or height is the tighter one. */
      /* Pixel sizes of the number and the call light on a lane button. */
      /* Lane key sizes in px: the "LANE" label, the number, the call
         light, and its ring. */
      get laneSize() {
        if (this.laneRows === 2) return { label: 13, num: 34, light: 44, ring: 3 };
        if (this.laneCols <= 4) return { label: 20, num: 64, light: 76, ring: 5 };
        return { label: 16, num: 46, light: 58, ring: 4 };
      },

      get otherLanes() {
        var id = this.call && this.call.lane;
        return this.lanes.filter(function (l) { return l.id !== id; });
      },

      get settingsTabs() {
        var tabs = [
          { id: "lanes", label: "Lanes" },
          { id: "consoles", label: "Consoles" }
        ];
        if (this.can("manage_users")) tabs.push({ id: "users", label: "Users" });
        tabs.push({ id: "site", label: "Site" }, { id: "backup", label: "Backup" });
        if (this.features.customer_branding) tabs.push({ id: "branding", label: "Branding" });
        return tabs;
      },

      get clockText() {
        var d = new Date(this.nowS * 1000);
        var days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
        var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
        var h = d.getHours(), ampm = h >= 12 ? "PM" : "AM";
        h = h % 12 || 12;
        return days[d.getDay()] + " " + d.getDate() + " " + months[d.getMonth()] +
               "  ·  " + h + ":" + pad2(d.getMinutes()) + " " + ampm;
      },

      get syncText() {
        if (!this.sync.total) return "";
        if (!this.sync.pending) return "All consoles up to date";
        return "Updating " + this.sync.pending + " of " + this.sync.total + " consoles…";
      },

      /* ================= role gating: the ONE check ================= */

      can: function (capability) {
        var rule = CAPABILITIES[capability];
        var user = this.session.user;
        if (!rule || !user || user.role === "disabled") return false;
        if (this.call && this.call.restricted) return false;
        if (rule.console && rule.console !== this.consoleInfo.role) return false;
        return rule.roles.indexOf(user.role) !== -1;
      },

      /* ================= lifecycle ================= */

      init: function () {
        var self = this;
        this.$watch("view", function (now, before) {
          self.menuOpen = false;
          traceScreenChange(before, now);
          guardInput(before === "call" ? TIMERS.callEndGuardMs : TIMERS.screenChangeGuardMs);
          if (before === "call") self.hangingUp = false;
        });
        /* Alpine is up: the in-page loading screen takes over from the
           static one painted before any script ran (html.booting). */
        document.documentElement.classList.remove("booting");
        this.poll();
        setInterval(function () { self.poll(); }, TIMERS.pollMs);
        setInterval(function () { self.tick(); }, 250);

        /* Any touch is activity; it also dismisses the screensaver (the
           overlay swallows that touch so it cannot press what is under it). */
        document.addEventListener("pointerdown", function () {
          self.lastActivity = Date.now();
        }, true);
      },

      tick: function () {
        this.nowS = Date.now() / 1000 + this.serverOffset;
        var idle = Date.now() - this.lastActivity;
        var view = this.view;

        /* An incoming ring always clears the screensaver. */
        if (this.screensaver && this.ringingLanes.length) this.screensaver = false;
        if (!this.screensaver && idle > TIMERS.screensaverMs && !this.call &&
            !this.ringingLanes.length && view !== "developer" && !this.kb.open) {
          this.screensaver = true;
          this.moveSaver();
        }
        if (this.screensaver && Date.now() - this.saverMovedAt > TIMERS.screensaverMoveMs) {
          this.moveSaver();
        }

        if ((view === "settings" && idle > TIMERS.settingsIdleMs) ||
            ((view === "troubleshooting" || view === "help") && idle > TIMERS.troubleshootingIdleMs)) {
          this.screen = "main";
        }
        if (view === "developer" && idle > TIMERS.developerIdleMs) {
          this.exitDeveloper();
        }
        if (view === "engineering" && idle > TIMERS.engineeringIdleMs) {
          this.exitEngineering("Engineering locked after 10 minutes without activity");
        }

        /* Auto-lock. Suppressed by an active call: a long quiet call must not
           time the operator out mid-call. */
        if (this.session.login_required && this.session.user && !this.call &&
            idle > this.session.autolock_minutes * 60 * 1000 && !this.lockSent) {
          this.lockSent = true;
          var self = this;
          this.post("/api/lock", {}).then(function () { self.screen = "main"; self.poll(); })
            .catch(function () {}).then(function () { self.lockSent = false; });
        }
      },

      /* A new spot for the screensaver logo: anywhere it fits on screen, and
         well away from the last one, so no pixel stays lit for long. It
         jumps rather than glides, so the Pi does no work between moves. */
      moveSaver: function () {
        var last = this.saverPos, next, tries = 0;
        do {
          next = { x: 12 + Math.random() * 76, y: 15 + Math.random() * 65 };
          tries++;
        } while (tries < 20 && Math.abs(next.x - last.x) + Math.abs(next.y - last.y) < 35);
        this.saverPos = { x: Math.round(next.x), y: Math.round(next.y) };
        this.saverMovedAt = Date.now();
      },

      /* The drawing test, run on the device itself: how long the lanes screen
         takes to appear (from Troubleshooting) with one part of it switched
         off at a time, so the costly part shows up by its absence. Each
         result goes to the application log as a "bench ..." line. It drives
         the screen for about a minute and a half; it waits for an idle lanes
         screen. */
      runBench: function () {
        var self = this;
        if (this.benching || this.view !== "main") {
          if (window.HUBS_LOG) window.HUBS_LOG("info", "bench skipped: the console isn't idle on the lanes screen");
          return;
        }
        this.benching = true;
        var variants = [
          ["as it is", ""],
          ["no key shadows", ".lane-key-big{box-shadow:none!important}"],
          ["no rounded corners", ".lane-key-big{border-radius:0!important}"],
          ["no LANE text or numbers", ".lane-key-title{visibility:hidden!important}"],
          ["no phone circles", ".call-light{visibility:hidden!important}"],
          ["no H strip", "[data-testid=rail]{visibility:hidden!important}"],
          ["plain white keys", ".lane-key-big{box-shadow:none!important;border-radius:0!important}.lane-key-title,.call-light{visibility:hidden!important}"],
          ["nothing on the lanes screen", "main[data-view=main],[data-testid=rail]{visibility:hidden!important}"]
        ];
        var style = document.createElement("style");
        document.head.appendChild(style);
        function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
        function painted() {
          return new Promise(function (r) { requestAnimationFrame(function () { requestAnimationFrame(r); }); });
        }
        function median(a) { var s = a.slice().sort(function (x, y) { return x - y; }); return s[Math.floor(s.length / 2)]; }
        function log(text) { if (window.HUBS_LOG) window.HUBS_LOG("info", "bench " + text); }
        log("started: " + window.innerWidth + "x" + window.innerHeight + ", " + self.lanes.length + " lanes");
        (async function () {
          try {
            for (var v = 0; v < variants.length; v++) {
              style.textContent = variants[v][1];
              await wait(600);
              var open = [], back = [];
              for (var round = 0; round < 3; round++) {
                if (self.view !== "main" && self.view !== "troubleshooting") throw new Error("interrupted");
                var t0 = performance.now();
                self.go("troubleshooting");
                await painted();
                open.push(performance.now() - t0);
                await wait(1200);
                t0 = performance.now();
                self.go("main");
                await painted();
                back.push(performance.now() - t0);
                await wait(1200);
              }
              log(variants[v][0] + ": lanes appear in " + Math.round(median(back)) + " ms (" +
                  back.map(Math.round).join(", ") + "); Troubleshooting opens in " + Math.round(median(open)) + " ms");
            }
            log("done");
          } catch (e) {
            log("stopped: " + e.message);
          } finally {
            style.remove();
            self.benching = false;
            self.go("main");
          }
        })();
      },

      wake: function () {
        this.screensaver = false;
        this.lastActivity = Date.now();
      },

      /* ================= backend ================= */

      request: function (path, options) {
        var controller = new AbortController();
        var timer = setTimeout(function () { controller.abort(); }, TIMERS.requestTimeoutMs);
        var init = Object.assign({ signal: controller.signal }, options || {});
        return fetch(path, init)
          .then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (body) {
              if (!response.ok) {
                var error = new Error(body.error || path + " -> " + response.status);
                error.status = response.status;
                throw error;
              }
              return body;
            });
          })
          .finally(function () { clearTimeout(timer); });
      },

      /* POST a command. A refusal's reason comes from the backend, written for
         the operator, and is shown in the status line. */
      post: function (path, body) {
        var self = this;
        return this.request(path, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body || {})
        }).catch(function (error) {
          self.say(error.message || "That didn't work");
          throw error;
        });
      },

      say: function (text) {
        this.notice = text;
        this.noticeUntil = Date.now() + TIMERS.noticeMs;
      },

      /* A status reply is dropped while an optimistic change is waiting for
         the backend, or if one was made after the reply was requested: it
         describes the moment before the tap, and applying it would flick the
         screen back for a second. */
      poll: function () {
        var self = this;
        var epoch = this.statusEpoch;
        this.request("/api/status")
          .then(function (data) {
            self.connected = true;
            if (epoch === self.statusEpoch && !self.actionsInFlight) self.applyStatus(data);
          })
          .catch(function () { self.connected = false; });
      },

      /* Show the result of a tap at once, then send it. When the request
         settles, a fresh status reply confirms the change or puts it right. */
      optimistic: function (change, request) {
        var self = this;
        this.statusEpoch++;
        this.actionsInFlight++;
        change.call(this);
        function settle() { self.actionsInFlight--; self.poll(); }
        return request.then(function (res) { settle(); return res; },
                            function (err) { settle(); throw err; });
      },

      applyStatus: function (data) {
        if (!data || typeof data !== "object") return;
        this.booted = true;
        if (typeof data.api === "number") this.backendApi = data.api;
        if (typeof data.now === "number") {
          /* Clock offset: only a real drift is worth a re-render. */
          var offset = data.now - Date.now() / 1000;
          if (Math.abs(offset - this.serverOffset) > 0.5) this.serverOffset = offset;
        }
        /* Each field is replaced only when it changed. A fresh object every
           second would make Alpine re-run every binding on the screen once a
           second, which the Pi Zero feels as stutter and slow taps. Compared
           with what is on screen (not the last reply), so an optimistic local
           change the backend didn't take is put right. */
        var self = this;
        function take(field, value) { if (differs(self[field], value)) self[field] = value; }
        if (data.console && typeof data.console === "object") take("consoleInfo", data.console);
        if (Array.isArray(data.devices)) take("devices", data.devices);
        if ("call" in data) take("call", data.call);
        if (Array.isArray(data.outputs)) take("outputs", data.outputs);
        if (data.session && typeof data.session === "object" && differs(this.session, data.session)) {
          var wasLocked = this.locked;
          this.session = data.session;
          if (!wasLocked && this.locked) this.onLocked();
        }
        if (data.sync) take("sync", data.sync);
        if (typeof data.service_panel === "boolean") take("servicePanel", data.service_panel);
        if (data.features) take("features", data.features);
        if (data.branding) take("branding", data.branding);
        /* A drawing test requested from the device (POST /api/sim/bench):
           a request already there when the page loads is not re-run. */
        var bench = data.bench || 0;
        if (this.benchSeen === null) this.benchSeen = bench;     /* first status */
        else if (bench && bench !== this.benchSeen) {
          this.benchSeen = bench;
          this.runBench();
        }
        if (typeof data.message === "string") take("message", data.message);

        /* v1 is Hamilton-branded only; a customer theme applies only once the
           backend turns customer branding on. */
        this.applyTheme(this.features.customer_branding ? (this.branding.theme || {}) : {});

        if (this.pendingLane && (this.call || !this.pendingLaneAlive())) this.pendingLane = "";
        if (this.hangingUp && !this.call) this.hangingUp = false;
        if (!this.settingsFetched && this.can("settings")) {
          this.settingsFetched = true;
          this.loadSettings(true);
        }
      },

      pendingLaneAlive: function () {
        return Date.now() - this.pendingAt < TIMERS.requestTimeoutMs;
      },

      /* Sets what the theme sets and removes what it no longer sets, so
         returning to the default restores the compiled colours. */
      applyTheme: function (tokens) {
        if (!tokens || typeof tokens !== "object") return;
        var sig = JSON.stringify(tokens);
        if (sig === this.themeSig) return;
        this.themeSig = sig;
        var root = document.documentElement.style;
        var applied = [];
        Object.keys(tokens).forEach(function (name) {
          var value = tokens[name];
          if (typeof value === "string" && /^[#a-zA-Z0-9(),.\s%-]+$/.test(value)) {
            root.setProperty("--color-" + name, value);
            applied.push(name);
          }
        });
        this.themeKeys.forEach(function (name) {
          if (applied.indexOf(name) === -1) root.removeProperty("--color-" + name);
        });
        this.themeKeys = applied;
      },

      /* ================= lanes ================= */

      laneVars: function (lane) { return laneVars(lane && lane.color); },

      laneState: function (lane) {
        return (lane && lane.call && lane.call.state) || "idle";
      },

      /* Call-light behaviour only (on/off/blink speed/brightness), never
         colour, so it reads the same for colour-blind operators. */
      ledClass: function (lane) {
        if (lane.health === "error") return "led-fault";
        if (lane.id === this.pendingLane) return "led-pending";
        return {
          idle: "led-off", ringing: "led-fast", active: "led-on",
          busy: "led-dim", held: "led-slow"
        }[this.laneState(lane)] || "led-off";
      },

      /* A lane's display name: whatever the site called it in Settings, or
         "Lane N" (its number) by default. The number is always shown with it
         on the lane key, so a renamed lane is still identifiable. */
      laneName: function (lane) {
        if (!lane) return "";
        var custom = typeof lane.name === "string" ? lane.name.trim() : "";
        return custom || "Lane " + lane.number;
      },

      ledLabel: function (lane) {
        var name = this.laneName(lane);
        if (lane.health === "error") return name + ", out of service";
        return name + ", " + ({
          idle: "no call. Tap to call",
          ringing: "ringing. Tap to answer",
          active: "in your call",
          busy: "in a call on another console",
          held: "on hold. Tap to call back"
        }[this.laneState(lane)] || "");
      },

      /* How long a ringing or held lane has been waiting ("0:42"), for the
         timer on its key; "" for any other lane. */
      laneWait: function (lane) {
        var st = this.laneState(lane);
        if ((st !== "ringing" && st !== "held") || !lane.call.since) return "";
        return this.elapsed(lane.call.since);
      },

      /* One touch: answer if ringing, otherwise place a call. Rejoining a held
         lane is simply a new call. A busy lane does nothing but say why. */
      tapLane: function (lane) {
        var self = this;
        var st = this.laneState(lane);
        if (lane.health === "error") return this.say(this.laneName(lane) + " is out of service");
        if (st === "busy") return this.say(this.laneName(lane) + " is in a call on another console");
        if (st === "active" || this.pendingLane) return;
        this.pendingLane = lane.id;
        this.pendingAt = Date.now();
        /* Open the call screen now, with the values the backend says the
           next call starts with, when the tap is one it will accept. */
        var next = this.consoleInfo && this.consoleInfo.next_call;
        var mayAnswer = !this.locked || (st === "ringing" && this.features.answer_without_pin);
        var send = function () { return self.post("/api/call", { lane: lane.id }); };
        var done = next && mayAnswer && !this.call
          ? this.optimistic(function () {
              this.call = { lane: lane.id, since: this.nowS, mic_muted: false,
                            volume: next.volume, output: next.output, restricted: this.locked };
            }, send())
          : send().then(function () { self.poll(); });
        done.catch(function () { self.pendingLane = ""; });
      },

      elapsed: function (since) {
        if (!since) return "";
        var s = Math.max(0, Math.floor(this.nowS - since));
        var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
        return (h ? h + ":" + pad2(m) : m) + ":" + pad2(s % 60);
      },

      /* ================= active call ================= */

      /* One hang-up at a time: the button shows "Ending…" and ignores taps
         until the call is gone (or the request fails or times out). */
      hangUp: function () {
        var self = this;
        if (this.hangingUp) return;
        this.hangingUp = true;
        clearTimeout(this.hangUpTimer);
        this.hangUpTimer = setTimeout(function () { self.hangingUp = false; }, TIMERS.requestTimeoutMs + 2000);
        /* Back to the lanes at once; the input guard covers the change. */
        this.optimistic(function () { this.call = null; }, this.post("/api/call/hangup", {}))
          .catch(function () { self.hangingUp = false; });
      },

      holdCall: function () {
        var self = this;
        this.post("/api/call/hold", {}).then(function () { self.poll(); }).catch(function () {});
      },

      toggleMic: function () {
        if (!this.call) return;
        this.call.mic_muted = !this.call.mic_muted;
        this.post("/api/call/mic", { muted: this.call.mic_muted }).catch(function () {});
      },

      nudgeVolume: function (delta) {
        if (!this.call) return;
        this.call.volume = clamp(this.call.volume + delta, 0, 100);
        this.post("/api/call/volume", { value: this.call.volume }).catch(function () {});
      },

      setOutput: function (id) {
        if (!this.call || this.call.output === id) return;
        this.call.output = id;
        this.post("/api/call/output", { id: id }).catch(function () {});
      },

      outputName: function (id) {
        var o = this.outputs.find(function (x) { return x.id === id; });
        return o ? o.name : id;
      },

      /* ================= locked screen ================= */

      onLocked: function () {
        this.screen = "main";
        var last = this.session.last_user;
        this.login = { username: last && last !== BUILTIN_USER ? last : "", valid: false,
                       pin: "", error: "", checking: false };
        if (this.login.username) this.checkUser(this.login.username);
      },

      editUsername: function () {
        var self = this;
        this.promptKeyboard({
          mode: "text", label: "Your name", value: this.login.username, max: 32,
          commit: function (value) { self.checkUser(value); }
        });
      },

      /* An unknown name is flagged at once, checked against the Master's list. */
      checkUser: function (name) {
        var self = this;
        name = (name || "").trim();
        this.login.username = name;
        this.login.valid = false;
        this.login.pin = "";
        this.login.error = "";
        if (!name) return;
        this.login.checking = true;
        this.post("/api/login/check", { username: name })
          .then(function (res) {
            self.login.valid = !!res.valid;
            if (!res.valid) self.login.error = "No active user named “" + name + "”";
          })
          .catch(function () {})
          .then(function () { self.login.checking = false; });
      },

      pinKey: function (digit) {
        if (!this.login.valid || this.login.pin.length >= this.session.pin_length) return;
        this.login.error = "";
        this.login.pin += digit;
        if (this.login.pin.length === this.session.pin_length) this.submitLogin();
      },

      pinBack: function () { this.login.pin = this.login.pin.slice(0, -1); },

      /* Unlimited attempts, no lockout; a wrong PIN just clears the dots. */
      submitLogin: function () {
        var self = this;
        this.request("/api/login", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username: this.login.username, pin: this.login.pin })
        }).then(function () {
          self.login.pin = "";
          self.screen = "main";
          self.poll();
        }).catch(function (e) {
          self.login.pin = "";
          self.login.error = e.message || "Incorrect PIN";
        });
      },

      /* ================= navigation ================= */

      go: function (screen) {
        if (screen === "settings" && !this.can("settings")) return;
        this.screen = screen;
        this.lastActivity = Date.now();
        if (screen === "settings") this.loadSettings();
        if (screen === "help") this.loadHelp();
        if (screen === "troubleshooting") this.chainSelected = "";
      },

      /* Hidden Developer entry: hold the Troubleshooting screen's heading
         for 2 s (the logo that used to carry it is on the lanes screen only
         now). */
      logoPressStart: function () {
        var self = this;
        if (this.view !== "troubleshooting") return;
        clearTimeout(this.longPressTimer);
        this.longPressTimer = setTimeout(function () { self.enterDeveloper(); }, TIMERS.longPressMs);
      },

      logoPressEnd: function () { clearTimeout(this.longPressTimer); },

      confirm: function (options) {
        this.confirmBox = {
          open: true, title: options.title, body: options.body || "",
          okLabel: options.okLabel || "OK", danger: !!options.danger, action: options.action
        };
      },

      confirmOk: function () {
        var action = this.confirmBox.action;
        this.confirmBox.open = false;
        if (action) action();
      },

      /* Restarts the UI/software only; the audio system is untouched. */
      askReboot: function () {
        var self = this;
        if (this.call) return this.say("Hang up before restarting");
        this.confirm({
          title: "Restart this console's software?",
          body: "The screen restarts. Calls and the audio system are not affected.",
          okLabel: "Restart", danger: true,
          action: function () {
            self.post("/api/reboot", {}).then(function () {
              self.restarting = true;
              setTimeout(function () { window.location.reload(); }, 4000);
            }).catch(function () {});
          }
        });
      },

      /* ================= troubleshooting ================= */

      healthIcon: function (health) {
        return { ok: "✓", warning: "!", error: "✕" }[health] || "?";
      },

      /* Where a chain problem starts: the first device in chain order that is
         in error. Everything after it may be failing only because of it. */
      get chainOrigin() {
        var first = this.chain.find(function (d) { return d.health === "error"; });
        return first ? first.id : "";
      },

      get chainSelectedDevice() {
        var id = this.chainSelected;
        return this.devices.find(function (d) { return d.id === id; }) || null;
      },

      deviceName: function (d) {
        if (!d) return "";
        if (d.kind === "lane") return this.laneName(d);
        var n = d.id.replace(/^\D+/, "");
        return "Console " + n + (d.role === "master" ? " (Master)" : "") +
               (d.id === this.consoleInfo.id ? " · this one" : "");
      },

      exportLog: function () {
        var self = this;
        this.post("/api/logs/export", {}).then(function (res) {
          self.say("Log saved: " + (res.file || "done"));
        }).catch(function () {});
      },

      restartLaneAudio: function (lane) {
        var self = this;
        this.confirm({
          title: "Restart audio on " + this.laneName(lane) + "?",
          body: "Restarts that lane's audio hardware over the A2B chain. Any call on it is dropped.",
          okLabel: "Restart lane audio", danger: true,
          action: function () {
            self.post("/api/lane/restart-audio", { lane: lane.id })
              .then(function () { self.say("Restarting audio on " + self.laneName(lane)); self.poll(); })
              .catch(function () {});
          }
        });
      },

      loadHelp: function () {
        var self = this;
        this.help.doc = null;
        this.help.page = 0;
        this.request("/api/help").then(function (res) { self.help.docs = res.docs || []; })
          .catch(function () { self.help.docs = []; });
      },

      openHelp: function (doc) { this.help.doc = doc; this.help.page = 0; },

      /* ================= developer ================= */

      enterDeveloper: function () {
        var self = this;
        var from = this.view;
        this.promptKeyboard({
          mode: "text", label: "Developer password", secret: true, max: 32,
          commit: function (value) {
            self.request("/api/auth", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ scope: "developer", password: value })
            }).then(function () {
              self.dev = { unlocked: true, mode: null, returnTo: from, log: [] };
              self.lastActivity = Date.now();
            }).catch(function () { self.say("Incorrect developer password"); });
          }
        });
      },

      /* One destination per visit: switching means leaving and re-entering
         the password, on purpose. */
      chooseDev: function (mode) {
        this.dev.mode = mode;
        if (mode === "applog") this.pollAppLog();
      },

      pollAppLog: function () {
        var self = this;
        if (!this.dev.unlocked || this.dev.mode !== "applog") return;
        this.request("/api/app-log").then(function (res) {
          self.dev.log = res.entries || [];
          self.$nextTick(function () {
            var box = self.$refs.applog;
            if (box) box.scrollTop = box.scrollHeight;
          });
        }).catch(function () {});
        setTimeout(function () { self.pollAppLog(); }, 2000);
      },

      exitDeveloper: function () {
        var back = this.dev.returnTo === "troubleshooting" ? "troubleshooting" : "main";
        this.dev = { unlocked: false, mode: null, returnTo: "troubleshooting", log: [] };
        this.screen = back;
      },

      /* ================= engineering (Master only, code-locked) ================= */

      /* The code is checked by the backend, which keeps the unlock alive
         only while engineering requests keep coming (API.md, Engineering). */
      enterEngineering: function () {
        var self = this;
        this.promptKeyboard({
          mode: "number", label: "Engineering code", secret: true, max: 12,
          commit: function (value) {
            self.request("/api/auth", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ scope: "engineering", password: value })
            }).then(function () {
              self.eng = { unlocked: true, data: null, target: self.consoleInfo.id || "site" };
              self.screen = "engineering";
              self.lastActivity = Date.now();
              self.loadEngineering();
            }).catch(function (e) { self.say(e.message || "Incorrect engineering code"); });
          }
        });
      },

      loadEngineering: function () {
        var self = this;
        return this.request("/api/engineering").then(function (res) {
          self.eng.data = res;
          var ids = (res.consoles || []).map(function (c) { return c.id; });
          if (self.eng.target !== "site" && ids.indexOf(self.eng.target) === -1) {
            self.eng.target = ids[0] || "site";
          }
        }).catch(function (e) {
          self.exitEngineering(e.status === 403 ? e.message : "Couldn't load engineering settings");
        });
      },

      exitEngineering: function (notice) {
        var wasOpen = this.eng.unlocked;
        this.eng = { unlocked: false, data: null, target: "" };
        if (this.screen === "engineering") this.screen = "troubleshooting";
        if (wasOpen) this.post("/api/engineering/lock", {}).catch(function () {});
        if (notice) this.say(notice);
      },

      get engTargets() {
        var me = this.consoleInfo.id;
        var list = [{ id: "site", label: "Whole site", sub: "Every console" }];
        ((this.eng.data && this.eng.data.consoles) || []).forEach(function (c) {
          var notes = [];
          if (c.role === "master") notes.push("Master");
          if (c.id === me) notes.push("this console");
          list.push({ id: c.id, label: "Console " + c.id.replace(/^\D+/, ""), sub: notes.join(" · ") });
        });
        return list;
      },

      get engTargetLabel() {
        var id = this.eng.target;
        var t = this.engTargets.find(function (x) { return x.id === id; });
        return t ? t.label : "";
      },

      /* Parameters that apply to the selected target, by group. */
      engParams: function (groupId) {
        var wanted = this.eng.target === "site" ? "site" : "console";
        return ((this.eng.data && this.eng.data.params) || []).filter(function (p) {
          return p.group === groupId && p.scope === wanted;
        });
      },

      get engGroups() {
        var self = this;
        return ((this.eng.data && this.eng.data.groups) || []).filter(function (g) {
          return self.engParams(g.id).length > 0;
        });
      },

      get engInfo() {
        return (this.eng.data && this.eng.data.info && this.eng.data.info[this.eng.target]) || [];
      },

      engValue: function (param) {
        var key = param.scope === "site" ? "site" : this.eng.target;
        var values = (this.eng.data && this.eng.data.values && this.eng.data.values[key]) || {};
        return values[param.id];
      },

      engFormat: function (param, value) {
        if (param.type === "bool") return value ? "On" : "Off";
        if (param.type === "enum") {
          var o = (param.options || []).find(function (x) { return x.id === value; });
          return o ? o.label : String(value);
        }
        return value + (param.unit ? " " + param.unit : "");
      },

      /* Optimistic, then reconciled with what the backend reports: a refused
         value comes back as the previous one and the reason is shown. */
      setEng: function (param, value) {
        var self = this;
        /* Login is switched on here and only here: ask first, as it changes
           every console. */
        if (param.id === "login_required" && value === true && !this.engConfirmed) {
          return this.confirm({
            title: "Require login on every console?",
            body: "Tellers will sign in with their name and a 4-digit PIN. Consoles lock after " +
                  this.autolockText(this.session.autolock_minutes) + " without activity.",
            okLabel: "Require login",
            action: function () { self.engConfirmed = true; self.setEng(param, value); self.engConfirmed = false; }
          });
        }
        var key = param.scope === "site" ? "site" : this.eng.target;
        if (this.eng.data && this.eng.data.values[key]) this.eng.data.values[key][param.id] = value;
        var body = { param: param.id, value: value };
        if (param.scope === "console") body.console = this.eng.target;
        this.post("/api/engineering/param", body)
          .catch(function () {})
          .then(function () { if (self.eng.unlocked) self.loadEngineering(); });
      },

      nudgeEng: function (param, direction) {
        var next = this.engValue(param) + direction * param.step;
        if (next < param.min || next > param.max) return;
        this.setEng(param, next);
      },

      restoreEngDefaults: function () {
        var self = this;
        var target = this.eng.target;
        this.confirm({
          title: "Restore defaults for " + this.engTargetLabel + "?",
          body: "Every engineering value " + (target === "site" ? "for the whole site" : "on this console") +
                " goes back to its default.",
          okLabel: "Restore defaults", danger: true,
          action: function () {
            self.post("/api/engineering/defaults", target === "site" ? {} : { console: target })
              .catch(function () {})
              .then(function () { if (self.eng.unlocked) self.loadEngineering(); });
          }
        });
      },

      /* ================= settings (Master only) ================= */

      /* quiet: a background fetch (at start-up, so Settings opens with its
         data already there); a failure is left for the next open to report. */
      loadSettings: function (quiet) {
        var self = this;
        if (!quiet) this.settingsResult = "";
        this.request("/api/settings").then(function (res) {
          self.settings = res;
          if (!self.settingsConsole && res.consoles && res.consoles.length) {
            self.settingsConsole = res.consoles[0].id;
          }
          if (self.settingsTab === "users" && !self.can("manage_users")) self.settingsTab = "lanes";
        }).catch(function (e) {
          if (quiet) return;
          self.say(e.message); self.screen = "main";
        });
      },

      saveSetting: function (path, body, done) {
        var self = this;
        return this.post(path, body).then(function (res) {
          self.loadSettings();
          self.poll();
          if (done) done(res);
        }).catch(function () {});
      },

      get settingsConsoleObj() {
        var id = this.settingsConsole;
        return (this.settings && this.settings.consoles || []).find(function (c) { return c.id === id; }) || null;
      },

      editLaneNumber: function (lane) {
        var self = this;
        this.promptKeyboard({
          mode: "number", label: "Number for this lane (1-16)", value: String(lane.number), max: 2,
          commit: function (value) {
            var n = parseInt(value, 10);
            if (!(n >= 1 && n <= 16)) return self.say("Lane numbers are 1 to 16");
            self.saveSetting("/api/settings/lane", { lane: lane.id, number: n });
          }
        });
      },

      /* Any name up to 24 characters; blank goes back to "Lane N". */
      editLaneName: function (lane) {
        var self = this;
        this.promptKeyboard({
          mode: "text", label: "Name for lane " + lane.number + " (leave blank for \"Lane " + lane.number + "\")",
          value: lane.name || "", max: 24,
          commit: function (value) {
            self.saveSetting("/api/settings/lane", { lane: lane.id, name: value.trim() });
          }
        });
      },

      pickLaneColor: function (lane) {
        var self = this;
        this.picker = {
          open: true, kind: "color", title: "Colour for " + this.laneName(lane), value: lane.color,
          options: LANE_COLOR_ORDER.map(function (id) {
            var users = (self.settings.lanes || []).filter(function (l) { return l.color === id && l.id !== lane.id; })
              .map(function (l) { return self.laneName(l); });
            return { id: id, label: id, hint: users.join(", ") };
          }),
          commit: function (id) { self.saveSetting("/api/settings/lane", { lane: lane.id, color: id }); }
        };
      },

      pickerChoose: function (id) {
        var commit = this.picker.commit;
        this.picker.open = false;
        if (commit) commit(id);
      },

      setConsoleDefault: function (field, value) {
        var body = { console: this.settingsConsole };
        body[field] = value;
        this.saveSetting("/api/settings/console", body);
      },

      autolockText: function (mins) {
        var h = Math.floor(mins / 60), m = mins % 60;
        return (h ? h + " h" : "") + (h && m ? " " : "") + (m ? m + " min" : "");
      },

      nudgeAutolock: function (delta) {
        var v = clamp(this.settings.site.autolock_minutes + delta, 15, 480);
        this.saveSetting("/api/settings/site", { autolock_minutes: v });
      },


      pickRole: function (title, current, includeDisabled, commit) {
        var roles = USER_ROLES.slice().reverse();
        if (includeDisabled) roles.push("disabled");
        this.picker = {
          open: true, kind: "role", title: title, value: current,
          options: roles.map(function (r) {
            return { id: r, label: ROLE_LABELS[r],
                     hint: r === "disabled" ? "No access to anything; the record is kept" : "" };
          }),
          commit: commit
        };
      },

      /* New user: name, then a 4-digit PIN, then a role. Admin/Owner only. */
      addUser: function () {
        var self = this;
        this.promptKeyboard({
          mode: "text", label: "New user's name", max: 32,
          commit: function (name) {
            name = (name || "").trim();
            if (!name) return;
            self.promptKeyboard({
              mode: "pin", label: "4-digit PIN for " + name, secret: true, max: 4,
              commit: function (pin) {
                if (!/^\d{4}$/.test(pin)) return self.say("A PIN is exactly 4 digits");
                self.pickRole("Role for " + name, "user", false, function (role) {
                  self.saveSetting("/api/users", { name: name, pin: pin, role: role }, function () {
                    self.say(name + " added as " + ROLE_LABELS[role]);
                  });
                });
              }
            });
          }
        });
      },

      /* Accounts are never deleted: removing access means Disabled. */
      changeRole: function (u) {
        var self = this;
        this.pickRole("Role for " + u.name, u.role, true, function (role) {
          self.saveSetting("/api/users/update", { name: u.name, role: role });
        });
      },

      resetPin: function (u) {
        var self = this;
        this.promptKeyboard({
          mode: "pin", label: "New 4-digit PIN for " + u.name, secret: true, max: 4,
          commit: function (pin) {
            if (!/^\d{4}$/.test(pin)) return self.say("A PIN is exactly 4 digits");
            self.saveSetting("/api/users/update", { name: u.name, pin: pin }, function () {
              self.say("PIN reset for " + u.name);
            });
          }
        });
      },

      saveConfig: function () {
        var self = this;
        this.saveSetting("/api/config/save", {}, function (res) {
          self.settingsResult = "Saved: " + (res.file || "configuration backed up");
        });
      },

      restoreConfig: function () {
        var self = this;
        this.confirm({
          title: "Restore the saved configuration?",
          body: "Lanes, console defaults, users and site settings are replaced with the backup and sent to every console.",
          okLabel: "Restore", danger: true,
          action: function () {
            self.saveSetting("/api/config/restore", {}, function () {
              self.settingsResult = "Configuration restored";
            });
          }
        });
      },

      /* ---- customer branding tab (later version) ---- */
      brandHues: [
        { name: "Navy", hex: "#2B2A5E" }, { name: "Royal", hex: "#1A4F9C" },
        { name: "Sky", hex: "#0E6FB2" }, { name: "Teal", hex: "#0E7A88" },
        { name: "Green", hex: "#1F8A4C" }, { name: "Forest", hex: "#14562E" },
        { name: "Burgundy", hex: "#7A1F3D" }, { name: "Red", hex: "#C0392B" },
        { name: "Orange", hex: "#C15A12" }, { name: "Bronze", hex: "#8A6D2A" },
        { name: "Purple", hex: "#5B3E9B" }, { name: "Graphite", hex: "#33343A" }
      ],
      brandShades: [{ id: "light", label: "Light" }, { id: "base", label: "Base" }, { id: "dark", label: "Dark" }],

      setBrand: function (baseHex, shade) {
        var theme = deriveBrandTheme(baseHex, shade);
        if (!Object.keys(theme).length) return;
        this.saveSetting("/api/brand", { base: baseHex, shade: shade, theme: theme });
      },

      shadeSwatch: function (baseHex, shade) { return deriveBrandTheme(baseHex, shade).navy || baseHex; },

      editTitle: function () {
        var self = this;
        this.promptKeyboard({
          mode: "text", label: "Screen title", value: this.branding.title, max: 31,
          commit: function (value) { self.saveSetting("/api/title", { text: value }); }
        });
      },

      /* ================= on-screen keyboard ================= */

      promptKeyboard: function (options) {
        var value = options.value || "";
        this.kb = {
          open: true, mode: options.mode || "number", label: options.label || "",
          value: value, secret: !!options.secret,
          commit: options.commit || null, max: options.max || 32,
          /* Text starts each word with a capital, like a phone keyboard;
             secrets don't, so a password is typed exactly as it is. */
          caps: !options.secret && (value === "" || value.slice(-1) === " "), capsLock: false
        };
      },

      kbKey: function (key) {
        if (this.kb.value.length >= this.kb.max) return;
        var isLetter = /^[A-Z]$/.test(key);
        if (this.kb.mode === "text" && isLetter && !this.kb.caps) key = key.toLowerCase();
        this.kb.value += key;
        if (this.kb.mode !== "text" || this.kb.capsLock) return;
        if (isLetter) this.kb.caps = false;
        if (key === " " && !this.kb.secret) this.kb.caps = true;
      },

      /* Shift: one tap capitalises the next letter, a second tap locks caps,
         a third turns it off. */
      kbShift: function () {
        if (this.kb.capsLock) { this.kb.capsLock = false; this.kb.caps = false; }
        else if (this.kb.caps) { this.kb.capsLock = true; }
        else { this.kb.caps = true; }
      },

      kbKeyLabel: function (key) {
        if (key === " ") return "SPACE";
        if (this.kb.mode === "text" && /^[A-Z]$/.test(key) && !this.kb.caps) return key.toLowerCase();
        return key;
      },

      kbBackspace: function () { this.kb.value = this.kb.value.slice(0, -1); },

      kbCancel: function () { this.kb.open = false; this.kb.commit = null; },

      kbAccept: function () {
        var commit = this.kb.commit, value = this.kb.value;
        this.kb.open = false;
        this.kb.commit = null;
        if (commit) commit(value);
      },

      get kbDisplay() {
        return this.kb.secret ? "•".repeat(this.kb.value.length) : this.kb.value;
      },

      kbRows: function () {
        if (this.kb.mode === "number" || this.kb.mode === "pin") {
          return [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"], ["0"]];
        }
        if (this.kb.mode === "hex") {
          return [["0", "1", "2", "3", "4", "5", "6", "7"], ["8", "9", "A", "B", "C", "D", "E", "F"]];
        }
        return [
          ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"],
          ["Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P"],
          ["A", "S", "D", "F", "G", "H", "J", "K", "L", "'"],
          ["Z", "X", "C", "V", "B", "N", "M", "-", ".", " "]
        ];
      }
    };
  });
});

/* Held-down feedback, delegated once for every button on the page. Not
 * :active, which sticks on some touch panels when a press is cancelled
 * mid-gesture. Taps bind to pointerup in the markup (click is unreliable under
 * WPE), with Alpine's .throttle modifier as the duplicate-event guard. */
/* The input guard (see TIMERS.callEndGuardMs). Every touch and click is
   checked here first, in the capture phase, before any button sees it. A
   press that began while input was guarded stays ignored through its
   release, even if the guard has run out by then. */
var inputGuardUntil = 0;
var guardedPresses = {};
var activePresses = {};

/* Called when the screen changes. Fingers still on the glass belong to the
   old screen: their release is ignored too. That is what lets navigation
   buttons act on the press (pointerdown) without the lift pressing whatever
   is under the finger on the new screen. */
function guardInput(ms) {
  inputGuardUntil = Math.max(inputGuardUntil, Date.now() + ms);
  Object.keys(activePresses).forEach(function (id) { guardedPresses[id] = true; });
}

function inputGuarded(event) {
  var id = event.type.indexOf("touch") === 0 ? "touch" : "pointer" + event.pointerId;
  var starts = event.type === "pointerdown" || event.type === "touchstart";
  var blocked = Date.now() < inputGuardUntil || (!starts && guardedPresses[id]);
  if (starts) { guardedPresses[id] = blocked; activePresses[id] = true; }
  else if (event.type !== "click") { delete guardedPresses[id]; delete activePresses[id]; }
  return blocked;
}

/* Passive: the browser never waits on this before handling a touch. Taps
   are bound to pointer events, so stopping the event is enough. */
["pointerdown", "pointerup", "touchstart", "touchend", "click"].forEach(function (name) {
  window.addEventListener(name, function (event) {
    if (!inputGuarded(event)) return;
    if (event.type === "pointerup") TAP.up = 0;          /* not a tap that did anything */
    event.stopImmediatePropagation();
  }, { capture: true, passive: true });
});

/* Shown for at least PRESS_MIN_MS, so a quick tap on the touchscreen still
   visibly greys the button. touchstart as well as pointerdown: on some WPE
   builds the pointer events for a touch arrive late. */
var PRESS_MIN_MS = 110;

function pressedButton(event) {
  var button = event.target && event.target.closest && event.target.closest("button");
  return button && !button.disabled ? button : null;
}

function pressStart(event) {
  var button = pressedButton(event);
  if (!button) return;
  button.classList.add("is-pressed");
  button.hubsPressedAt = Date.now();
}

function pressEnd(event) {
  var button = pressedButton(event);
  if (!button) return;
  var left = PRESS_MIN_MS - (Date.now() - (button.hubsPressedAt || 0));
  if (left <= 0) return button.classList.remove("is-pressed");
  setTimeout(function () { button.classList.remove("is-pressed"); }, left);
}

document.addEventListener("pointerdown", pressStart, { passive: true });
document.addEventListener("touchstart", pressStart, { passive: true });
["pointerup", "pointercancel", "pointerleave", "touchend", "touchcancel"].forEach(function (name) {
  document.addEventListener(name, pressEnd, { passive: true });
});
