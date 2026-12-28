import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  AHEAD_MS,
  FINISH_GAP_FAR_MS,
  PAGE_ROWS,
  SLOT_HOURS,
  SLOT_MINUTE,
  assignInstances,
  cronHour,
  durationLabel,
  skippedSlots,
  slotInstance,
  slotLabel,
  stall,
  stampDayLabel,
  stampLabel,
  type Heartbeat,
} from "@/lib/staleness";

// EVERY TEST HERE PASSES `now` AS A NUMBER, which is the point of splitting the clock
// read into its own function: the arithmetic is exercised at fixed instants and nothing
// has to mock a clock. The one function that reads the clock has no arithmetic in it and
// so has nothing to test beyond the fence clock.test.ts puts around it.

const H = 3_600_000;
const M = 60_000;
const T = (iso: string) => Date.parse(iso);
const iso = (ms: number) => new Date(ms).toISOString();

/** A row whose run fired `lag` after `slotIso` and ran eleven minutes. */
const row = (slotIso: string, lag: number, extra: Partial<Heartbeat> = {}): Heartbeat => {
  const slot = T(slotIso);
  return {
    slot: `17 ${new Date(slot).getUTCHours()} * * *`,
    startedAt: iso(slot + lag),
    finishedAt: iso(slot + lag + 11 * M),
    itemsWritten: 5,
    conclusion: "success",
    ...extra,
  };
};
const named = (hbs: Heartbeat[]) => skippedSlots(hbs).map(slotLabel);
/** Steady rows for `n` consecutive slots back from 12-26 12:17Z, newest first. */
const steady = (n: number) =>
  Array.from({ length: n }, (_, i) => row(iso(T("2026-12-26T12:17:00Z") - i * 6 * H), 5 * H));
/** The newest PAGE_ROWS by finish, as getHeartbeats returns them. */
const page = (hbs: Heartbeat[]) =>
  [...hbs].sort((a, b) => T(b.finishedAt) - T(a.finishedAt)).slice(0, PAGE_ROWS);

describe("slotInstance", () => {
  it("places a run on the latest time its label names at or before its start", () => {
    expect(iso(slotInstance("17 6 * * *", T("2026-12-26T12:54:34Z"))!)).toBe("2026-12-26T06:17:00.000Z");
    // started before its hour that day, so its slot is the day before's
    expect(iso(slotInstance("17 12 * * *", T("2026-12-02T10:50:39Z"))!)).toBe("2026-12-01T12:17:00.000Z");
    expect(iso(slotInstance("17 0 * * *", T("2026-12-04T00:17:00Z"))!)).toBe("2026-12-04T00:17:00.000Z");
  });

  it("reads no slot off a dispatch or a line the cron table doesn't hold", () => {
    expect(cronHour("dispatch")).toBeNull();
    expect(cronHour("17 3 * * *")).toBeNull();
    expect(slotInstance("dispatch", T("2026-12-26T12:00:00Z"))).toBeNull();
  });
});

describe("skippedSlots", () => {
  it("names nothing while every slot between the oldest and newest rows holds one", () => {
    const steady = [row("2026-12-26T12:17:00Z", 5 * H), row("2026-12-26T06:17:00Z", 6 * H),
      row("2026-12-26T00:17:00Z", 5 * H), row("2026-12-25T18:17:00Z", 4 * H)];
    expect(named(steady)).toEqual([]);
  });

  it("names December's four slots once the 12-03 06:17Z run has reported, and not before", () => {
    // Late runs of earlier slots kept finishing through 12-02, so nothing later than the
    // empty slots had reported until 47054998476 did, at 07:14:25Z on 12-03.
    const late = [row("2026-12-02T00:17:00Z", 21 * H + 13 * M), row("2026-12-01T18:17:00Z", 20 * H + 49 * M),
      row("2026-12-01T12:17:00Z", 22 * H + 33 * M)];
    expect(named(late)).toEqual([]);
    expect(named([row("2026-12-03T06:17:00Z", 47 * M), ...late])).toEqual([
      "12-02 06:17Z", "12-02 12:17Z", "12-02 18:17Z", "12-03 00:17Z",
    ]);
  });

  it("names 10-05 12:17Z, whose run never got a runner, once 10-05 18:17Z's row lands", () => {
    const before = [row("2026-10-05T06:17:00Z", 7 * H)];
    expect(named(before)).toEqual([]);
    expect(named([row("2026-10-05T18:17:00Z", 5 * H), ...before])).toEqual(["10-05 12:17Z"]);
  });

  it("holds two days of one label as two instances", () => {
    const hbs = [row("2026-12-26T06:17:00Z", 6 * H), row("2026-12-26T00:17:00Z", 5 * H),
      row("2026-12-25T18:17:00Z", 4 * H), row("2026-12-25T12:17:00Z", 6 * H), row("2026-12-25T06:17:00Z", 7 * H)];
    const sixes = assignInstances(hbs).filter((a) => a.hb.slot === "17 6 * * *").map((a) => iso(a.instance)).sort();
    expect(sixes).toEqual(["2026-12-25T06:17:00.000Z", "2026-12-26T06:17:00.000Z"]);
    expect(named(hbs)).toEqual([]);
  });

  it("moves a run 25h late home once the next day's own run has reported", () => {
    // 12-25 06:17Z's run starts 12-26 07:17Z, after 12-26 06:17Z, so it first reads as
    // that day's. 12-26 06:17Z's own run then arrives and the guard sends the late one
    // back to its own empty day.
    const around = [row("2026-12-26T00:17:00Z", 5 * H), row("2026-12-25T18:17:00Z", 4 * H),
      row("2026-12-25T12:17:00Z", 6 * H), row("2026-12-25T00:17:00Z", 5 * H)];
    const late = row("2026-12-25T06:17:00Z", 25 * H);
    expect(named([late, ...around])).toEqual(["12-25 06:17Z"]);
    expect(named([row("2026-12-26T06:17:00Z", 6 * H), late, ...around])).toEqual([]);
  });

  it("moves a re-run a day late home once that day's own run arrives", () => {
    // Corey, 2026-12-26: the upsert carries the re-run's own start, so 12-25 06:17Z's
    // run, re-run at 12-26 08:00Z, lands on 12-26's instance and 12-25 06:17Z reads
    // skipped. 12-26 06:17Z's own run then arrives, and the guard moves the re-run back.
    const others = [row("2026-12-26T00:17:00Z", 5 * H), row("2026-12-25T18:17:00Z", 4 * H),
      row("2026-12-25T12:17:00Z", 6 * H), row("2026-12-25T00:17:00Z", 5 * H)];
    const rerun = { ...row("2026-12-25T06:17:00Z", 6 * H), startedAt: "2026-12-26T08:00:00.000Z",
      finishedAt: "2026-12-26T08:11:00.000Z" };
    expect(named([rerun, ...others])).toEqual(["12-25 06:17Z"]);
    const own = row("2026-12-26T06:17:00Z", 6 * H + 30 * M);
    expect(named([own, rerun, ...others])).toEqual([]);
    const placed = assignInstances([own, rerun, ...others]).find((a) => a.hb === rerun)!;
    expect(iso(placed.instance)).toBe("2026-12-25T06:17:00.000Z");
  });

  it("names nothing for a slot fired twice", () => {
    // A duplicate's day before holds its own run, so it stays put. A guard that moved
    // every older row back a day named six slots falsely on a planted duplicate.
    const hbs = [row("2026-12-26T06:17:00Z", 6 * H), row("2026-12-26T00:17:00Z", 5 * H),
      row("2026-12-25T18:17:00Z", 4 * H), row("2026-12-25T12:17:00Z", 6 * H), row("2026-12-25T06:17:00Z", 7 * H)];
    const twin = { ...hbs[0], startedAt: iso(T(hbs[0].startedAt) + 40 * M), finishedAt: iso(T(hbs[0].finishedAt) + 40 * M) };
    expect(named([twin, ...hbs])).toEqual([]);
  });

  it("moves one row into an empty day and never stacks a second there", () => {
    // Three rows of `17 6 * * *` on 12-26's instance and none on 12-25's: one moves back,
    // and the third stays where it was, so no day the guard filled takes two.
    const own = row("2026-12-26T06:17:00Z", 6 * H);
    const twin = { ...own, startedAt: iso(T(own.startedAt) + 40 * M), finishedAt: iso(T(own.finishedAt) + 40 * M) };
    const late = row("2026-12-25T06:17:00Z", 25 * H);
    const sixes = assignInstances([twin, own, late]).map((a) => iso(a.instance)).sort();
    expect(sixes).toEqual(["2026-12-25T06:17:00.000Z", "2026-12-26T06:17:00.000Z", "2026-12-26T06:17:00.000Z"]);
  });

  it("names nothing at the window's oldest end for a duplicate whose day before dropped out", () => {
    // Slot 56's two fires sit in the newest 60 and its day before, slot 60, doesn't, so
    // the guard moves the first fire into slot 60's day. The floor keeps the walk off
    // slot 59, whose row is just outside the 60.
    const rows = steady(70);
    const twin = { ...rows[56], startedAt: iso(T(rows[56].startedAt) + 40 * M), finishedAt: iso(T(rows[56].finishedAt) + 40 * M) };
    expect(named(page([twin, ...rows]))).toEqual([]);
  });

  it("names nothing at the window's oldest end for a run 25h late moved home", () => {
    // Slot 62's run fires 25h late, lands among the newest 60 beside slot 58's own run,
    // and moves home to slot 62's day, past the 60's oldest slot.
    const rows = steady(70);
    const late = row(iso(T(rows[62].startedAt) - 5 * H), 25 * H);
    expect(named(page([late, ...rows.filter((_, i) => i !== 62)]))).toEqual([]);
  });

  it("names nothing at the window's oldest end for a re-run a day late moved home", () => {
    const rows = steady(70);
    const rerun = { ...rows[62], startedAt: iso(T(rows[62].startedAt) + 25 * H), finishedAt: iso(T(rows[62].finishedAt) + 25 * H) };
    expect(named(page([rerun, ...rows.filter((_, i) => i !== 62)]))).toEqual([]);
  });

  it("names a slot that ran for two consecutive day-late runs, a known false name", () => {
    // The guard steps back once and never cascades: 12-25 06:17Z's late run stays on
    // 12-26's instance beside that day's own run, since its own day holds 12-24's late run.
    const others = [row("2026-12-26T12:17:00Z", 5 * H), row("2026-12-26T00:17:00Z", 5 * H),
      row("2026-12-25T18:17:00Z", 4 * H), row("2026-12-25T12:17:00Z", 6 * H), row("2026-12-25T00:17:00Z", 5 * H),
      row("2026-12-24T18:17:00Z", 4 * H), row("2026-12-24T12:17:00Z", 6 * H), row("2026-12-24T00:17:00Z", 5 * H)];
    const sixes = [row("2026-12-26T06:17:00Z", 5 * H), row("2026-12-25T06:17:00Z", 25 * H), row("2026-12-24T06:17:00Z", 25 * H)];
    expect(named([...sixes, ...others])).toEqual(["12-24 06:17Z"]);
  });

  it("names the earlier day for a run past 24h whose next day never ran", () => {
    // 12-25 06:17Z's run fires 25h late and 12-26 06:17Z fires nothing: the count is
    // right, and the date named is a day before the slot that really had no run.
    const hbs = [row("2026-12-26T12:17:00Z", 5 * H), row("2026-12-25T06:17:00Z", 25 * H),
      row("2026-12-26T00:17:00Z", 5 * H), row("2026-12-25T18:17:00Z", 4 * H), row("2026-12-25T12:17:00Z", 6 * H),
      row("2026-12-25T00:17:00Z", 5 * H)];
    expect(named(hbs)).toEqual(["12-25 06:17Z"]);
  });

  it("reads no dispatch row", () => {
    const hbs = [row("2026-12-26T12:17:00Z", 5 * H), { ...row("2026-12-26T06:17:00Z", 1 * H), slot: "dispatch" },
      row("2026-12-26T00:17:00Z", 5 * H)];
    expect(named(hbs)).toEqual(["12-26 06:17Z"]);
  });

  it("drops a skipped slot once it falls outside the 60 rows the page reads", () => {
    // 62 consecutive slots to 12-26 12:17Z with the 61st newest missing: all 61 rows name
    // it, and the newest 60, which is what getHeartbeats returns, don't.
    const newest = T("2026-12-26T12:17:00Z");
    const rows = Array.from({ length: 62 }, (_, i) => row(iso(newest - i * 6 * H), 5 * H)).filter((_, i) => i !== 60);
    expect(named(rows)).toEqual([slotLabel(new Date(newest - 60 * 6 * H))]);
    expect(named(rows.slice(0, 60))).toEqual([]);
  });

  it("names nothing on no rows", () => {
    expect(skippedSlots([])).toEqual([]);
  });

  it("takes no clock, and only clockNowMs reads one", () => {
    expect(skippedSlots.length).toBe(1);
    // The file's code, comments stripped, calls clockNowMs nowhere but its declaration.
    const code = readFileSync(new URL("./staleness.ts", import.meta.url), "utf8")
      .replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
    expect(code.match(/clockNowMs\(/g)).toHaveLength(1);
  });
});

describe("stall", () => {
  const last = row("2026-12-14T00:17:00Z", 14 * H + 2 * M);  // finishes 12-14 14:30Z
  const fin = T(last.finishedAt);

  it("holds 12-14's 11h08m38s gap quiet and names 11h08m40s", () => {
    expect(stall([last], fin + 11 * H + 8 * M + 38_000)).toBeNull();
    expect(stall([last], fin + 11 * H + 8 * M + 40_000)).toEqual({ since: last.finishedAt, ahead: false });
  });

  it("holds a gap of exactly the edge quiet: a stall is a gap past it", () => {
    expect(stall([last], fin + FINISH_GAP_FAR_MS)).toBeNull();
    expect(stall([last], fin + FINISH_GAP_FAR_MS + 1)).not.toBeNull();
  });

  it("reads the newest finish whatever the rows' order", () => {
    const newer = row("2026-12-14T06:17:00Z", 19 * H + 11 * M);   // finishes 12-15 01:39Z
    expect(stall([last, newer], T(newer.finishedAt) + H)).toBeNull();
    expect(stall([last, newer], T(newer.finishedAt) + 12 * H)).toEqual({ since: newer.finishedAt, ahead: false });
  });

  it("names a newest finish stamped more than an hour past now", () => {
    expect(stall([last], fin - AHEAD_MS - 1000)).toEqual({ since: last.finishedAt, ahead: true });
    expect(stall([last], fin - AHEAD_MS + 1000)).toBeNull();
  });

  it("reads the newest scheduled finish, never a dispatch's", () => {
    const dispatch = { ...row("2026-12-15T06:17:00Z", H), slot: "dispatch" };
    expect(stall([dispatch, last], fin + 12 * H)).toEqual({ since: last.finishedAt, ahead: false });
  });

  it("names nothing on no rows", () => {
    expect(stall([], fin)).toBeNull();
  });
});

describe("the constants", () => {
  it("finish_gap.far is 11h08m39s", () => {
    expect(FINISH_GAP_FAR_MS).toBe(40_119_000);
    expect(durationLabel(FINISH_GAP_FAR_MS)).toBe("11h08m");
  });

  it("ahead is one hour", () => {
    expect(AHEAD_MS).toBe(3_600_000);
  });

  it("the page reads PAGE_ROWS rows, the LIMIT getHeartbeats sends", () => {
    const db = readFileSync(new URL("./db.ts", import.meta.url), "utf8");
    const m = /FROM runs ORDER BY finished_at DESC LIMIT (\d+)/.exec(db);
    expect(m && Number(m[1])).toBe(PAGE_ROWS);
  });

  it("the slots are the cron's", () => {
    expect([...SLOT_HOURS]).toEqual([0, 6, 12, 18]);
    expect(SLOT_MINUTE).toBe(17);
  });
});

describe("labels", () => {
  it("stampLabel slices rather than parses, so no zone can enter", () => {
    expect(stampLabel("2026-09-17T08:42:03.518569+00:00")).toBe("08:42Z");
    expect(stampLabel("2026-01-01T00:00:00Z")).toBe("00:00Z");
    expect(stampLabel(null)).toBeNull();
    expect(stampLabel("not a date")).toBeNull();
  });

  it("stampDayLabel carries the day, since a stall can span days", () => {
    expect(stampDayLabel("2026-12-04T01:13:33.756000+00:00")).toBe("12-04 01:13Z");
    expect(stampDayLabel("short")).toBeNull();
  });

  it("durationLabel rounds to the minute, not the hour", () => {
    expect(durationLabel(6 * 3600_000)).toBe("6h");
    expect(durationLabel(3600_000 + 5 * 60_000)).toBe("1h05m");
  });

  it("slotLabel renders month-day and time in Z", () => {
    expect(slotLabel(new Date("2026-09-17T18:17:00Z"))).toBe("09-17 18:17Z");
  });
});
