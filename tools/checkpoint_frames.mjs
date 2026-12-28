/**
 * The pixel checkpoint's frames, shot against a running production build.
 *
 *   node tools/checkpoint_frames.mjs <outdir> [--set captions|where|runstatus] [--base http://localhost:3001] [--case ID ...]
 *
 * Three sets, each shot at 1440x900 and then 390x844.
 *   --set captions (the default), the 2026-12-10 display-captions checkpoint:
 *   - the homepage's case rail with its "The other N dockets" list opened, in
 *     viewport-height frames from the rail's heading to its foot, the last frame
 *     bottom-aligned so nothing is cut between two frames;
 *   - each case page named by --case as one full-page frame. The default is the five
 *     display-caption seeds the 2026-12-10 checkpoint shot.
 *   --set where, the gate checkpoints (first shot 2026-12-11 for the session-open D0's
 *     rulings): the homepage's "Where this stands" section, each tab clicked in turn and
 *     the whole section shot as one frame, so every gated sentence and recheck chip on
 *     the tab is in view.
 *   --set runstatus, the staleness element's checkpoint (first shot 2026-12-26 for the
 *     cron-lag plan): each case of /fixture/run-status shot as one frame, then the
 *     homepage's live element. The fixture renders only in a build made with
 *     PSEPHOS_FIXTURES=1 (`PSEPHOS_FIXTURES=1 pnpm build`), which no Vercel deploy sets.
 * Writes the PNGs and a manifest.json (frame number, file, url, width, what it shows,
 * and whether the page scrolls sideways), and prints the manifest. Exit 1 on any error.
 * tools/checkpoint_frames_pdf.py binds the frames into one PDF.
 *
 * WHY IT IS COMMITTED. The 2026-10-05 checkpoint's frame script lived in a session
 * scratchpad and did not survive, so the 2026-12-10 re-shoot rebuilt the set from the
 * status entry's prose and came out at 23 frames against the entry's 28. A checkpoint
 * that is re-shot has to shoot the same frames, so the script is in the repo.
 *
 * SHOOT A PRODUCTION BUILD (`pnpm build` then `pnpm start`, pinned to 3001), never the
 * dev server. A build run while any server is up clobbers it, and `pnpm start` then serves
 * an unstyled 200 whose CSS 404s.
 *
 * playwright-core is deliberately not a dependency of the web app. Install the
 * dom-checks.yml pin outside the repo and point NODE_PATH at it, as the DOM lanes do.
 * The browser comes from CHROMIUM_PATH, defaulting to the Windows path the DOM lane
 * scripts in web/scripts default to.
 */

import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright-core");

const DEFAULT_CASES = ["73131864", "73143746", "73134260", "73141063", "73568304"];
const SIZES = [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
];
const EXE =
  process.env.CHROMIUM_PATH ??
  "C:/Users/meh/AppData/Local/ms-playwright/chromium-1228/chrome-win64/chrome.exe";

const args = process.argv.slice(2);
let out = null;
let base = "http://localhost:3001";
let set = "captions";
const cases = [];
for (let i = 0; i < args.length; i++) {
  if (args[i] === "--base") base = args[++i];
  else if (args[i] === "--set") set = args[++i];
  else if (args[i] === "--case") cases.push(args[++i]);
  else if (out === null) out = args[i];
  else throw new Error(`unexpected argument ${args[i]}`);
}
if (!out) throw new Error("usage: node tools/checkpoint_frames.mjs <outdir> [--set captions|where|runstatus] [--base URL] [--case ID ...]");
if (!["captions", "where", "runstatus"].includes(set)) throw new Error(`unknown --set ${set}`);
const CASES = cases.length ? cases : DEFAULT_CASES;
base = base.replace(/\/+$/, "");

fs.mkdirSync(out, { recursive: true });
const browser = await chromium.launch({ executablePath: EXE });
const manifest = [];
let n = 0;
try {
  for (const vp of SIZES) {
    const page = await browser.newPage({ viewport: vp, deviceScaleFactor: 1 });
    if (set === "runstatus") {
      await page.goto(base + "/fixture/run-status", { waitUntil: "networkidle" });
      const ids = await page.$$eval("section[data-fixture-case]", (els) => els.map((e) => e.dataset.fixtureCase));
      if (ids.length === 0) throw new Error("/fixture/run-status shows no case: build it with PSEPHOS_FIXTURES=1");
      for (const id of ids) {
        const section = page.locator(`section[data-fixture-case="${id}"]`);
        const { name, state } = await section.evaluate((el) => ({
          name: el.querySelector("h2").innerText.trim(),
          state: el.querySelector("[data-run-status]").dataset.runStatus,
        }));
        const sw = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
        n += 1;
        const file = `${String(n).padStart(2, "0")}-runstatus-${id}-${vp.width}.png`;
        await section.screenshot({ path: path.join(out, file) });
        // No colon in `what`: checkpoint_frames_pdf.py cuts a narrow frame's caption at
        // its first colon, and a case's heading carries a time.
        manifest.push({ n, file, url: "/fixture/run-status", width: vp.width,
          what: `${id} [${state}] ${name.replace(/:/g, "")}`, sideways: sw });
      }
      await page.goto(base + "/", { waitUntil: "networkidle" });
      const live = page.locator("[data-run-status]").first();
      const state = await live.evaluate((el) => el.dataset.runStatus);
      const sw = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
      n += 1;
      const file = `${String(n).padStart(2, "0")}-runstatus-home-${vp.width}.png`;
      await live.screenshot({ path: path.join(out, file) });
      manifest.push({ n, file, url: "/", width: vp.width, what: `the homepage's live element [${state}]`, sideways: sw });
      await page.close();
      continue;
    }
    await page.goto(base + "/", { waitUntil: "networkidle" });
    if (set === "where") {
      const section = page.locator('section[data-section="where-this-stands"]');
      const tabs = section.locator('[role="tab"]');
      const count = await tabs.count();
      for (let t = 0; t < count; t++) {
        await tabs.nth(t).click();
        await page.waitForTimeout(250);
        // The tab's count sits flush against its label in a span of its own, so read them apart.
        const { label, k } = await tabs.nth(t).evaluate((b) => ({
          label: (b.firstChild?.textContent ?? "").trim(),
          k: (b.querySelector(".k")?.textContent ?? "").trim(),
        }));
        const sw = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
        n += 1;
        const file = `${String(n).padStart(2, "0")}-where-tab${t + 1}-${vp.width}.png`;
        await section.screenshot({ path: path.join(out, file) });
        manifest.push({ n, file, url: "/", width: vp.width, what: `Where this stands, tab "${label}" (${k})`, sideways: sw });
      }
      await page.close();
      continue;
    }
    const span = await page.evaluate(() => {
      const el = document.querySelector('[data-recency-list="cases-rail"]');
      const details = el.querySelector("details");
      // The closed label names the list ("The other 55 dockets"); opened, it reads "Hide ...".
      const summary = details.querySelector("summary").innerText.replace(/\s+/g, " ").replace(/[←↑→↓]/g, "").trim();
      details.open = true;
      const h3 = el.parentElement.querySelector("h3");
      const top = Math.floor(h3.getBoundingClientRect().top + scrollY) - 12;
      const bottom = Math.ceil(el.getBoundingClientRect().bottom + scrollY) + 12;
      return { top, bottom, summary, sw: document.documentElement.scrollWidth, iw: innerWidth };
    });
    const stops = [];
    for (let y = span.top; y < span.bottom; y += vp.height) stops.push(Math.min(y, span.bottom - vp.height));
    for (const y of stops) {
      await page.evaluate((y) => window.scrollTo(0, y), y);
      await page.waitForTimeout(150);
      const sy = await page.evaluate(() => scrollY);
      n += 1;
      const file = `${String(n).padStart(2, "0")}-home-rail-${vp.width}-y${sy}.png`;
      await page.screenshot({ path: path.join(out, file) });
      manifest.push({ n, file, url: "/", width: vp.width,
        what: `case rail, "${span.summary}" opened, scrolled to ${sy}px`, sideways: span.sw > span.iw });
    }
    for (const id of CASES) {
      await page.goto(`${base}/case/${id}`, { waitUntil: "networkidle" });
      const m = await page.evaluate(() => ({
        h1: document.querySelector("h1").innerText.trim(),
        sw: document.documentElement.scrollWidth,
        iw: innerWidth,
        docH: document.documentElement.scrollHeight,
      }));
      n += 1;
      const file = `${String(n).padStart(2, "0")}-case-${id}-${vp.width}.png`;
      await page.screenshot({ path: path.join(out, file), fullPage: true });
      manifest.push({ n, file, url: `/case/${id}`, width: vp.width,
        what: `full page, ${m.docH}px: ${m.h1}`, sideways: m.sw > m.iw });
    }
    await page.close();
  }
} finally {
  await browser.close();
}
fs.writeFileSync(path.join(out, "manifest.json"), JSON.stringify(manifest, null, 1) + "\n");
console.log(`${manifest.length} frames; sideways scroll on ${manifest.filter((f) => f.sideways).length}`);
for (const f of manifest) console.log(f.n, f.width, f.url, f.what);
