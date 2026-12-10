// Interaction checks: the behaviour of taps and timers, run against
// dev-server.py in a real browser at the production panel size (1024x600).
//
//     npm run test:interactions
//
// - Hang up: repeated taps end the call once and never call the lane whose
//   key appears where Hang up was (the input guard, TIMERS.callEndGuardMs).
// - Calls open at the tap, and a call the backend refuses goes back to the
//   lanes with its message.
// - Ringing and held lanes show how long they have waited; the longest
//   ringing one is highlighted.
// - The screensaver logo moves, stays on screen, and the waking touch
//   presses nothing.
// - Navigation buttons act on the press, and the finger's lift presses
//   nothing on the screen that press opened.
// - No blurred shadows or filters on the main screens: on the Pi Zero 2 W
//   one under the lane keys cost 1.2 s per draw.
// - Taps that change the screen are timed into the application log.
//
// Chromium comes from Playwright; to use one already on the machine, set
// CHROMIUM_PATH to its executable.

import { spawn } from "node:child_process";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { chromium } from "playwright";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const W = 1024, H = 600;
let port = 8950;

async function startBackend(args = []) {
  const p = port++;
  const proc = spawn("python3", ["dev-server.py", String(p), "--lanes", "6", ...args],
                     { cwd: ROOT, stdio: "ignore" });
  const base = `http://127.0.0.1:${p}`;
  for (let i = 0; i < 50; i++) {
    try { if ((await fetch(base + "/api/status")).ok) return { proc, base }; } catch { /* starting */ }
    await sleep(100);
  }
  proc.kill();
  throw new Error("dev-server.py did not start");
}

const post = (base, url, body = {}) =>
  fetch(base + url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const status = async (base) => (await fetch(base + "/api/status")).json();
const view = (page) => page.evaluate(() => Alpine.$data(document.body).view);

async function tapAt(page, x, y) {
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.up();
}

async function centre(page, selector) {
  const box = await page.locator(selector).first().boundingBox();
  if (!box) throw new Error("not on screen: " + selector);
  return [box.x + box.width / 2, box.y + box.height / 2];
}

const checks = {
  async "Hang up: repeated taps end the call once and call no lane"(page, base) {
    // Lane 6's key sits where Hang up is at 6 lanes.
    await tapAt(page, ...(await centre(page, "[data-lane='6']")));
    await page.waitForSelector("main[data-view='call']", { state: "visible" });
    await sleep(800);
    const [x, y] = await centre(page, "[aria-label='Hang up']");
    // Three taps over ~0.3 s, inside the 0.5 s guard. The later ones matter:
    // by then lane 6 shows as idle again, so an unguarded tap would call it.
    for (let i = 0; i < 3; i++) { await tapAt(page, x, y); await sleep(150); }
    await sleep(1500);
    const s = await status(base);
    const active = s.devices.filter((d) => d.call && d.call.state === "active").map((d) => d.id);
    if (s.call) throw new Error("still in a call on " + s.call.lane);
    if (active.length) throw new Error("a lane was called: " + active.join(", "));
    if ((await view(page)) !== "main") throw new Error("not back on the lanes");
  },

  async "Calls open at the tap; a refused call goes back with its message"(page, base) {
    // Freeze the UI's picture of lane 2 as idle, then make it busy behind its back.
    await page.evaluate(() => { const d = Alpine.$data(document.body); d.realPoll = d.poll; d.poll = () => {}; });
    await post(base, "/api/sim/lane", { lane: "lane-2", state: "busy" });
    const seen = [];
    await page.exposeFunction("seenView", (v) => seen.push(v));
    await page.evaluate(() => {
      Alpine.effect(() => window.seenView(Alpine.$data(document.body).view));
      const d = Alpine.$data(document.body); d.poll = d.realPoll;
    });
    await tapAt(page, ...(await centre(page, "[data-lane='2']")));
    await sleep(2500);
    const notice = await page.evaluate(() => Alpine.$data(document.body).notice);
    if (seen.join(">") !== "main>call>main") throw new Error("screens seen: " + seen.join(" > "));
    if (!/another console/.test(notice)) throw new Error("message: " + JSON.stringify(notice));
    const toast = await page.locator("[data-testid='toast']");
    if (!(await toast.isVisible()) || !/another console/.test(await toast.innerText())) {
      throw new Error("the message isn't on screen");
    }
  },

  async "Ringing and held lanes show how long they have waited"(page, base) {
    await post(base, "/api/sim/lane", { lane: "lane-4", state: "ringing", ago: 12 });
    await post(base, "/api/sim/lane", { lane: "lane-2", state: "ringing", ago: 42 });
    await post(base, "/api/sim/lane", { lane: "lane-5", state: "held", ago: 95 });
    await sleep(1800);
    const waits = await page.evaluate(() =>
      [...document.querySelectorAll("[data-testid='lane-wait']")].filter((e) => e.offsetParent)
        .map((e) => e.closest("[data-lane]").dataset.lane + "=" + e.innerText.trim() +
                    (e.classList.contains("is-next") ? "*" : "")));
    const want = /^2=0:4[2-4]\*,4=0:1[2-4],5=1:3[5-7]$/;
    if (!want.test(waits.join(","))) throw new Error("timers: " + waits.join(", "));
  },

  async "Screensaver: the logo moves, stays on screen, and the wake tap presses nothing"(page, base) {
    await page.evaluate(() => { Alpine.$data(document.body).lastActivity = Date.now() - 6 * 60 * 1000; });
    await sleep(600);
    if (!(await page.isVisible("[data-testid='screensaver']"))) throw new Error("no screensaver");
    const spots = new Set();
    for (let i = 0; i < 12; i++) {
      await page.evaluate(() => { Alpine.$data(document.body).saverMovedAt = 0; });
      await sleep(350);
      const b = await page.locator("[data-testid='screensaver-logo']").boundingBox();
      if (b.x < 0 || b.y < 0 || b.x + b.width > W || b.y + b.height > H) throw new Error("logo off screen");
      spots.add(Math.round(b.x) + "," + Math.round(b.y));
    }
    if (spots.size < 10) throw new Error("logo only used " + spots.size + " spots in 12 moves");
    await tapAt(page, ...(await centre(page, "[data-lane='1']")));
    await sleep(800);
    const s = await status(base);
    if (await page.evaluate(() => Alpine.$data(document.body).screensaver)) throw new Error("did not wake");
    if (s.call) throw new Error("the wake tap called " + s.call.lane);
  },

  async "Navigation acts on the press, and the lift presses nothing on the new screen"(page, base) {
    // The H opens its menu on the press, and the icons slide out.
    const [hx, hy] = await centre(page, "[data-testid='menu-button']");
    await page.mouse.move(hx, hy);
    await page.mouse.down();
    await sleep(60);
    if (!(await page.isVisible("[data-testid='menu']"))) throw new Error("menu didn't open on the press");
    await page.mouse.up();
    await sleep(300);
    // Settings opens while the finger is still down; a slow lift does nothing there.
    const [gx, gy] = await centre(page, "[data-testid='menu'] [aria-label='Settings']");
    await page.mouse.move(gx, gy);
    await page.mouse.down();
    await sleep(120);
    if ((await view(page)) !== "settings") throw new Error("Settings didn't open on the press");
    await sleep(500);
    await page.mouse.up();
    await sleep(400);
    // Done goes back on the press; lifting over a lane key mustn't call it.
    const [dx, dy] = await centre(page, "[aria-label='Close settings']");
    await page.mouse.move(dx, dy);
    await page.mouse.down();
    await sleep(400);
    await page.mouse.up();
    await sleep(800);
    if ((await view(page)) !== "main") throw new Error("Done didn't go back to the lanes");
    if ((await status(base)).call) throw new Error("the lift after Done started a call");
  },

  async "No blurred shadows anywhere (each one costs the Pi about a second to draw)"(page, base) {
    const views = ["main", "troubleshooting", "settings"];
    const found = [];
    for (const v of views) {
      await page.evaluate((v) => Alpine.$data(document.body).go(v), v);
      await sleep(700);
      found.push(...await page.evaluate(() => [...document.querySelectorAll("*")].flatMap((el) => {
        const cs = getComputedStyle(el), out = [];
        // box-shadow: "color x y blur spread", several comma-separated
        for (const shadow of (cs.boxShadow === "none" ? [] : cs.boxShadow.split(/,(?![^(]*\))/))) {
          const px = shadow.match(/-?[\d.]+px/g) || [];
          if (px.length >= 3 && parseFloat(px[2]) > 0) out.push((el.className || el.tagName) + ": " + shadow.trim());
        }
        if (cs.filter !== "none" || cs.backdropFilter && cs.backdropFilter !== "none") out.push((el.className || el.tagName) + ": filter");
        return out;
      })));
    }
    if (found.length) throw new Error("blurred shadows or filters: " + [...new Set(found)].slice(0, 5).join(" | "));
  },

  async "Taps that change the screen are timed into the application log"(page, base) {
    await tapAt(page, ...(await centre(page, "[data-testid='menu-button']")));
    await sleep(400);
    await tapAt(page, ...(await centre(page, "[data-testid='menu'] [aria-label='Settings']")));
    await sleep(1500);
    const log = await (await fetch(base + "/api/app-log")).json();
    const line = log.entries.map((e) => e.message).find((m) => /^tap Settings \(main -> settings\): finger \d+ ms, app \d+ ms, draw \d+ ms/.test(m));
    if (!line) throw new Error("no timing line; log: " + JSON.stringify(log.entries.map((e) => e.message)));
  },
};

const browser = await chromium.launch(
  process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {});
let failed = 0;
for (const [name, check] of Object.entries(checks)) {
  const { proc, base } = await startBackend();
  const page = await browser.newPage({ viewport: { width: W, height: H } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    await page.goto(base + "/");
    await sleep(1500);
    await check(page, base);
    if (errors.length) throw new Error("page errors: " + errors.join("; "));
    console.log("ok    " + name);
  } catch (e) {
    failed++;
    console.log("FAIL  " + name + "\n      " + e.message);
  } finally {
    await page.close();
    proc.kill();
  }
}
await browser.close();
console.log(failed ? `\n${failed} failed` : "\nall interactions pass");
process.exit(failed ? 1 : 0);
