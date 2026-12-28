import { RunStatus } from "@/components/RunStatus";
import { FINISH_GAP_FAR_MS, type Heartbeat } from "@/lib/staleness";

/**
 * A VISUAL CHECKPOINT FOR AN ELEMENT WHOSE INTERESTING STATES ARE RARE.
 *
 * `RunStatus` has six states and the live page shows one at a time, almost always
 * "current". A skipped slot has happened five times since 10-05, and a stall at today's
 * edge would have shown once, 12-04 12:22Z to 14:57Z, so every state is rendered here at
 * a FIXED instant, off fabricated heartbeats shaped on the record's own runs, and
 * screenshotted before the commit.
 *
 * THE INSTANT IS A CONSTANT, not a clock read: `clock.test.ts` bans a bare wall-clock
 * read in this layer and grants exactly one exemption, to `lib/staleness.ts`. A fixture
 * that reached for the clock would spend the layer's only exemption on a screenshot.
 *
 * BEHIND A BUILD FLAG, AND ENFORCED RATHER THAN NAMED. The first draft lived under
 * `app/_fixture/`, and a private folder is excluded from routing entirely, so it 404ed.
 * Its guard then read `NODE_ENV === "production"`, which kept it off the deployed site
 * and off every production build with it, and the checkpoint's frames come from a
 * production build (`tools/checkpoint_frames.mjs`). So it renders only in a build made
 * with `PSEPHOS_FIXTURES=1`, which no Vercel deploy sets. `tests/test_heartbeat.py`
 * asserts the guard.
 */
import { notFound } from "next/navigation";

export const dynamic = "force-static";

const H = 3_600_000;
const M = 60_000;
const T = (iso: string) => Date.parse(iso);

/** One row, as `getHeartbeats` returns it: its run started `lag` after `slotIso` and
 *  finished `run` after that. */
const row = (slotIso: string, lag: number, items: number, conclusion = "success", run = 11 * M): Heartbeat => {
  const slot = T(slotIso);
  const hour = new Date(slot).getUTCHours();
  return {
    slot: `17 ${hour} * * *`,
    startedAt: new Date(slot + lag).toISOString(),
    finishedAt: new Date(slot + lag + run).toISOString(),
    itemsWritten: items,
    conclusion,
  };
};

// Newest first, as the page reads them. The 12-25 and 12-26 runs carry their real lags.
const STEADY = [
  row("2026-12-26T12:17:00Z", 5 * H + 22 * M, 47),
  row("2026-12-26T06:17:00Z", 6 * H + 37 * M, 12),
  row("2026-12-26T00:17:00Z", 5 * H + 45 * M, 9),
  row("2026-12-25T18:17:00Z", 4 * H + 31 * M, 21),
];
const NOW = T("2026-12-26T19:00:00Z");
const quiet = [{ ...STEADY[0], itemsWritten: 0 }, ...STEADY.slice(1)];
const failedEmpty = [{ ...STEADY[0], itemsWritten: 0, conclusion: "failure" }, ...STEADY.slice(1)];
const oneSkipped = [{ ...STEADY[0], conclusion: "failure" }, STEADY[1], STEADY[3]];
// The December outage as the first reading has it: late runs of 12-01 12:17Z, 18:17Z
// and 12-02 00:17Z finished through 12-02, four slots fired nothing, and the 12-03
// 06:17Z run fired 47m43s late.
const december = [
  row("2026-12-03T06:17:00Z", 47 * M + 43_000, 30),
  row("2026-12-02T00:17:00Z", 21 * H + 13 * M, 6),
  row("2026-12-01T18:17:00Z", 20 * H + 49 * M, 4),
  row("2026-12-01T12:17:00Z", 22 * H + 33 * M + 39_000, 18),
];
const stalledAt = T(STEADY[0].finishedAt) + FINISH_GAP_FAR_MS + 40 * M;

const CASES: { id: string; name: string; heartbeats: Heartbeat[]; nowMs: number }[] = [
  { id: "current", name: "current — the state the live page shows almost always", heartbeats: STEADY, nowMs: NOW },
  { id: "quiet", name: "quiet — ran, nothing new", heartbeats: quiet, nowMs: NOW },
  { id: "failed-empty", name: "current — the last run failed and wrote nothing", heartbeats: failedEmpty, nowMs: NOW },
  { id: "skipped-one", name: "one slot skipped, the last run failed", heartbeats: oneSkipped, nowMs: NOW },
  {
    id: "skipped-four",
    name: "four slots skipped — December, named once the 12-03 06:17Z run reported",
    heartbeats: december,
    nowMs: T("2026-12-03T08:00:00Z"),
  },
  { id: "stalled", name: "stalled — the newest run finished longer ago than the edge", heartbeats: STEADY, nowMs: stalledAt },
  { id: "stalled-skipped", name: "stalled, with a skipped slot behind it", heartbeats: oneSkipped, nowMs: stalledAt },
  {
    id: "ahead",
    name: "the newest finish stamped more than an hour past the page's clock",
    heartbeats: STEADY,
    nowMs: T(STEADY[0].finishedAt) - 2 * H,
  },
  { id: "unknown", name: "no scheduled heartbeat — the table before its first run", heartbeats: [], nowMs: NOW },
];

export default function Fixture() {
  if (process.env.PSEPHOS_FIXTURES !== "1") notFound();
  return (
    <main className="mx-auto max-w-5xl px-4 py-10 sm:px-6">
      <h1 className="text-2xl font-semibold tracking-tight">RunStatus — every state</h1>
      <p className="mt-2 text-sm text-neutral-400">
        Each case renders at its own fixed instant, off fabricated heartbeats. Not a route
        anyone links to.
      </p>
      <div className="mt-8 space-y-8">
        {CASES.map((c) => (
          <section key={c.id} data-fixture-case={c.id} className="border-t border-neutral-800 pt-4">
            <h2 className="text-xs uppercase tracking-wide text-neutral-500">{c.name}</h2>
            <p className="mt-1 text-[11px] text-neutral-600 tabular-nums">
              at {new Date(c.nowMs).toISOString()}
            </p>
            <RunStatus heartbeats={c.heartbeats} nowMs={c.nowMs} />
          </section>
        ))}
      </div>
    </main>
  );
}
