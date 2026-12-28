/**
 * Is the record still moving? — the one place in this layer allowed to read the clock.
 *
 * THE INVARIANT'S EXEMPTION CLAUSE FINALLY HAS A MECHANISM. Every figure a reader sees
 * is anchored to the record's own clock, never to the machine rendering it, and
 * `clock.test.ts` enforces that by banning a bare wall-clock read outright. This file is
 * the single exemption, and the test names it: one function, in one file, asserted to be
 * the ONLY one, so a second exemption anywhere fails the suite rather than joining it.
 *
 * WHY AN EXEMPTION IS NECESSARY HERE AND NOWHERE ELSE. The rule exists because a figure
 * computed against the viewer's clock drifts away from the record and says something
 * false about the data. "Has collection stopped" is not a figure about the data at all —
 * it is a question about the SCHEDULE, whose answer changes with real time whether or
 * not anything was collected, and there is no value in the record that can stand in for
 * now. The anchor certainly cannot: `MAX(fetched_at)` is the record's own maximum stamp,
 * and a run that collected nothing leaves it exactly where a run that never happened
 * would (measured 2026-09-17 — three of 51 scheduled runs since `58c6aca` committed
 * nothing at all).
 *
 * THE FENCE, which is what makes the exemption narrow rather than a hole: the clock is
 * read ONCE, by `clockNowMs`, and the value is compared only against `runs.finished_at`,
 * in `stall`. It never touches `items`, `occurred_at`, `fetched_at`, or anything a reader
 * sees as a date, and the page renders no figure computed from it. Every other function
 * here is pure and takes the number as an argument, so the arithmetic is testable
 * without mocking a clock — and the test asserts that this file holds exactly one clock
 * read and that it sits inside that function.
 *
 * TWO TESTS IN PLACE OF ONE CUTOFF (the cron-lag plan, Corey, 2026-12-26). Until then a
 * slot was named once 6h10m19s (`heartbeat_far`) had passed it with no row finished
 * since. The first finish after a slot cleared it whatever slot that row's run named, so
 * it was a finish-gap test that never asked whether the slot's own run came, and with
 * runs firing up to 22h33m39s late it named a live run's slot 37 times in 38 from 10-05
 * to 12-26. Now:
 *   - `skippedSlots` reads no clock. A slot instance is skipped once a row of a later
 *     instance has finished and no row holds it. It named all five no-run slots of the
 *     replay, the four of December only once the cron came back, and none falsely.
 *   - `stall` fires once the newest scheduled finish is older than `finish_gap.far`, the
 *     longest gap between two runs the record holds with no slot missing between them on
 *     either reading of the four December runs a label can't place on a day.
 *     It is the only test that sees a cron that has stopped, since no later run ever
 *     finishes to name the skipped slots.
 */

/**
 * `finish_gap.far` — the stall test's edge, 11h08m39s.
 *
 * DECLARED IN `docs/bands.yaml`, measured on consecutive `runs.finished_at` values, and
 * carried here as a literal because no route reads YAML. `tests/test_bands_agreement.py`
 * joins this number to that file and fails when the edge moves. It is the longest gap
 * with no slot missing inside it on either reading of the four December runs a label
 * can't place: 49307559890 to 49438428346, 12-14 to 12-15, 11h08m38.902s rounded up. On
 * one reading 12-04's 13h44m19s gap was healthy too, and Corey accepted the one flag
 * this edge raises there (2026-12-26).
 */
export const FINISH_GAP_FAR_MS = (11 * 3600 + 8 * 60 + 39) * 1000; // 11h08m39s

/** A newest finish stamped more than this past now reads as a stall: a runner clock
 *  stamping ahead would otherwise hold the stall test silent until now caught up.
 *  coverage_audit §8 guards its own freshness read the same way. */
export const AHEAD_MS = 3_600_000;

/** The cron's slots, `17 0,6,12,18 * * *`. Joined to tools/window_table.py by a test. */
export const SLOT_HOURS = [0, 6, 12, 18] as const;
export const SLOT_MINUTE = 17;

/** The rows the page reads, `getHeartbeats`' LIMIT. A test joins the two. */
export const PAGE_ROWS = 60;

const DAY_MS = 86_400_000;
const SLOT_MS = 6 * 3_600_000;

export type Heartbeat = {
  slot: string;
  startedAt: string;
  finishedAt: string;
  itemsWritten: number;
  conclusion: string;
};

/**
 * THE ONE EXEMPT SITE. Reads the machine's clock, once, and returns milliseconds.
 *
 * Everything downstream takes this as an argument, so nothing else in the layer needs
 * the clock and the exemption cannot spread by accident. Compared only against
 * `runs.finished_at` — never against record data.
 */
export function clockNowMs(): number {
  return Date.now();
}

/** `17 6 * * *` -> 6. A dispatch, or any line the cron table doesn't hold, -> null. */
export function cronHour(label: string): number | null {
  const m = /^17 (\d{1,2}) \* \* \*$/.exec(label.trim());
  if (!m) return null;
  const h = Number(m[1]);
  return (SLOT_HOURS as readonly number[]).includes(h) ? h : null;
}

/**
 * The slot instance a row's run belongs to: the latest time its label's cron names at
 * or before its start.
 *
 * THE LABEL NAMES AN HOUR AND NEVER A DAY, so `17 6 * * *` repeats every day and this
 * rule is what places it on one. It reads every run as under 24h late, which 403 of the
 * 407 labelled runs from 09-15 to 12-26 bear out on their own (docs/status.md, *The
 * cron-lag plan*); the four after the December gap read either way. A run 24h or more
 * late lands a day after its own slot, which `assignInstances` repairs once the next
 * day's own run arrives, for a lone late row only (see there).
 */
export function slotInstance(label: string, startedAtMs: number): number | null {
  const h = cronHour(label);
  if (h === null || !Number.isFinite(startedAtMs)) return null;
  const d = new Date(startedAtMs);
  const t = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), h, SLOT_MINUTE);
  return t <= startedAtMs ? t : t - DAY_MS;
}

/**
 * Every scheduled row with the instance it holds, after the collision guard.
 *
 * THE GUARD. Two rows of one label on one instance mean one of two things: a run 24h or
 * more late beside the next day's own run, or a slot fired twice. Walking each label's
 * rows newest start first, a row whose instance a later-started row already holds moves
 * back a day only into an instance of its label that holds no row, and it never
 * cascades. A late run's own day holds none, so it moves home. A duplicate's day before
 * holds its own run, so it stays put and names nothing. A manual re-run a day late is the
 * late case: its upsert carries the re-run's start, so it sits on the next day's instance
 * until that day's own run arrives, and then moves back to its own empty day. A first
 * draft moved every older row back a day on a duplicate, which named six slots falsely.
 *
 * WHAT IT CAN'T REPAIR. One step back, never a cascade, since a cascade can't tell a run
 * of two late days from a duplicate. So two consecutive day-late runs of one label, or a
 * re-run two days on, leave the second row stacked on its next day's instance, and the
 * slot before it reads skipped while it sits in the rows read. A run 24h or more late
 * reads skipped until the next day's own run arrives. None has happened in the record.
 */
export function assignInstances(heartbeats: Heartbeat[]): { hb: Heartbeat; instance: number }[] {
  const byLabel = new Map<number, { hb: Heartbeat; start: number; instance: number }[]>();
  for (const hb of heartbeats) {
    const h = cronHour(hb.slot);
    const start = Date.parse(hb.startedAt);
    const instance = h === null ? null : slotInstance(hb.slot, start);
    if (h === null || instance === null) continue;
    const rows = byLabel.get(h) ?? [];
    rows.push({ hb, start, instance });
    byLabel.set(h, rows);
  }
  const out: { hb: Heartbeat; instance: number }[] = [];
  for (const rows of byLabel.values()) {
    const natural = new Set(rows.map((r) => r.instance));
    rows.sort((a, b) => b.start - a.start);
    const held = new Set<number>();
    for (const r of rows) {
      const before = r.instance - DAY_MS;
      if (held.has(r.instance) && !held.has(before) && !natural.has(before)) r.instance = before;
      held.add(r.instance);
      out.push({ hb: r.hb, instance: r.instance });
    }
  }
  return out;
}

/**
 * The slot instances between the oldest and the newest the rows hold that no row holds,
 * oldest first. Reads no clock: a slot is skipped once a later slot's run has finished,
 * since a row exists only once its run has finished, and the rows are the ones the page
 * reads (`getHeartbeats`, the newest 60, about fifteen days), so a skipped slot stays
 * named that long.
 *
 * THE WINDOW'S FLOOR. When the rows fill the page's 60, naming starts at the first slot
 * at or after the oldest finish they hold. A slot's run starts at or after the slot and
 * finishes later still, so every slot from that floor on has its row among the 60, and
 * a slot before it may have one just outside. Without the floor, a row moved home by
 * the guard at the window's oldest end, or any row older than one that finished before
 * it, pulled the walk back past slots that ran and named up to three of them.
 */
export function skippedSlots(heartbeats: Heartbeat[]): Date[] {
  const instances = assignInstances(heartbeats).map((a) => a.instance);
  if (instances.length === 0) return [];
  const held = new Set(instances);
  let lo = Math.min(...instances);
  if (heartbeats.length >= PAGE_ROWS) {
    const floor = Math.min(...heartbeats.map((h) => Date.parse(h.finishedAt)).filter(Number.isFinite));
    while (lo < floor) lo += SLOT_MS;
  }
  const hi = Math.max(...instances);
  const out: Date[] = [];
  for (let t = lo; t < hi; t += SLOT_MS) if (!held.has(t)) out.push(new Date(t));
  return out;
}

/** The scheduled row that finished last, or null. A dispatch row says nothing about the
 *  cron, so the element reads its line and its stall off this row alone. */
export function newestScheduled(heartbeats: Heartbeat[]): Heartbeat | null {
  let newest: Heartbeat | null = null;
  let newestMs = -Infinity;
  for (const hb of heartbeats) {
    if (cronHour(hb.slot) === null) continue;
    const t = Date.parse(hb.finishedAt);
    if (Number.isFinite(t) && t > newestMs) {
      newestMs = t;
      newest = hb;
    }
  }
  return newest;
}

export type Stall = { since: string; ahead: boolean };

/**
 * A stall, or null. The newest scheduled row's `finishedAt` older than `finish_gap.far`
 * is a stall, and so is one stamped more than an hour past now. No scheduled row at all
 * is no stall, and the element says no scheduled run has reported.
 */
export function stall(heartbeats: Heartbeat[], nowMs: number): Stall | null {
  const newest = newestScheduled(heartbeats);
  if (newest === null || !Number.isFinite(nowMs)) return null;
  const newestMs = Date.parse(newest.finishedAt);
  if (newestMs - nowMs > AHEAD_MS) return { since: newest.finishedAt, ahead: true };
  if (nowMs - newestMs > FINISH_GAP_FAR_MS) return { since: newest.finishedAt, ahead: false };
  return null;
}

/** `2026-09-17T08:42:03+00:00` -> `08:42Z`. Slices, never parses: the string is the value. */
export function stampLabel(iso: string | null | undefined): string | null {
  if (!iso || iso.length < 16) return null;
  const m = /^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2})/.exec(iso);
  return m ? `${m[1]}Z` : null;
}

/** `2026-12-04T01:13:33+00:00` -> `12-04 01:13Z`, by slice: a stall can span days. */
export function stampDayLabel(iso: string | null | undefined): string | null {
  if (!iso || iso.length < 16) return null;
  const m = /^\d{4}-(\d{2}-\d{2})T(\d{2}:\d{2})/.exec(iso);
  return m ? `${m[1]} ${m[2]}Z` : null;
}

/**
 * `40119000` -> `11h08m`. Used to state the edge where it is applied.
 *
 * ROUNDS TO THE MINUTE AND NOT TO THE HOUR. A first draft of the old element rendered
 * `Math.round(ms / 3_600_000)`, which turned 6h10m19s into "6h" -- a figure on the page
 * that disagreed with the constant behind it.
 */
export function durationLabel(ms: number): string {
  const total = Math.round(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  return m ? `${h}h${String(m).padStart(2, "0")}m` : `${h}h`;
}

/** `2026-09-17T18:17:00.000Z` -> `09-17 18:17Z`, in the record's zone, by slice. */
export function slotLabel(slot: Date): string {
  const iso = slot.toISOString();
  return `${iso.slice(5, 10)} ${iso.slice(11, 16)}Z`;
}
