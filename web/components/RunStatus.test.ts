import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { RunStatus } from "@/components/RunStatus";
import { FINISH_GAP_FAR_MS, PAGE_ROWS, type Heartbeat } from "@/lib/staleness";

// Every state the element has, rendered at fixed instants off rows shaped on the record's
// own runs (the fixture page renders the same states for the frames). The tests read the
// state attribute and the words a reader sees.

const H = 3_600_000;
const M = 60_000;
const T = (iso: string) => Date.parse(iso);
const row = (slotIso: string, lag: number, items = 5, conclusion = "success"): Heartbeat => {
  const slot = T(slotIso);
  return {
    slot: `17 ${new Date(slot).getUTCHours()} * * *`,
    startedAt: new Date(slot + lag).toISOString(),
    finishedAt: new Date(slot + lag + 11 * M).toISOString(),
    itemsWritten: items,
    conclusion,
  };
};
const html = (heartbeats: Heartbeat[], nowMs: number) =>
  renderToStaticMarkup(createElement(RunStatus, { heartbeats, nowMs })).replace(/<!-- -->/g, "");
const state = (out: string) => /data-run-status="([a-z]+)"/.exec(out)?.[1];
// The words a reader sees, tags dropped and whitespace runs collapsed.
const text = (out: string) => out.replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();

const STEADY = [row("2026-12-26T12:17:00Z", 5 * H + 22 * M, 47), row("2026-12-26T06:17:00Z", 6 * H + 37 * M),
  row("2026-12-26T00:17:00Z", 5 * H + 45 * M), row("2026-12-25T18:17:00Z", 4 * H + 31 * M)];
const NOW = T("2026-12-26T19:00:00Z");
const LAST = T(STEADY[0].finishedAt);   // 12-26 17:50Z
const NOTE = "A slot stays listed for about 15 days.";
const ONE_NOTE = "No heartbeat from it reached this record. The run may never have fired, or may " +
  "have been stopped before it could report. A slot stays listed for about 15 days.";
const MANY_NOTE = "No heartbeat from them reached this record. The runs may never have fired, or " +
  "may have been stopped before they could report. A slot stays listed for about 15 days.";
const STALL = "Scheduled runs normally report within 11h08m of each other.";

describe("RunStatus", () => {
  it("says collection is current, with what the last run wrote", () => {
    const out = html(STEADY, NOW);
    expect(state(out)).toBe("current");
    expect(out).toContain("Collection is current. The last run finished 17:50Z and wrote");
    expect(out).not.toContain(NOTE);
  });

  it("says a run that collected nothing is ordinary", () => {
    const out = html([{ ...STEADY[0], itemsWritten: 0 }, ...STEADY.slice(1)], NOW);
    expect(state(out)).toBe("quiet");
    expect(out).toContain("collected nothing new");
  });

  it("names a skipped slot with the note, and the last run's failure", () => {
    const out = html([{ ...STEADY[0], conclusion: "failure" }, STEADY[1], STEADY[3]], NOW);
    expect(state(out)).toBe("skipped");
    expect(out).toContain("(failure).");
    expect(text(out)).toContain("One scheduled slot has no run on record: 12-26 00:17Z. " + ONE_NOTE);
    expect(text(out)).not.toContain("them");
  });

  it("names December's four slots once the 12-03 06:17Z run has reported", () => {
    const dec = [row("2026-12-03T06:17:00Z", 47 * M + 43_000, 30), row("2026-12-02T00:17:00Z", 21 * H + 13 * M),
      row("2026-12-01T18:17:00Z", 20 * H + 49 * M), row("2026-12-01T12:17:00Z", 22 * H + 33 * M)];
    const out = html(dec, T("2026-12-03T08:00:00Z"));
    expect(text(out)).toContain("4 scheduled slots have no run on record: " +
      "12-02 06:17Z, 12-02 12:17Z, 12-02 18:17Z, 12-03 00:17Z. " + MANY_NOTE);
  });

  it("keeps the note's 15 days to the rows the page reads, four slots a day", () => {
    expect(PAGE_ROWS / 4).toBe(15);
  });

  it("names a stall past the edge, with the day, and no note without a skipped slot", () => {
    expect(state(html(STEADY, LAST + FINISH_GAP_FAR_MS - 1000))).toBe("current");
    const out = html(STEADY, LAST + FINISH_GAP_FAR_MS + 1000);
    expect(state(out)).toBe("stalled");
    expect(text(out)).toBe("No scheduled run has reported since 12-26 17:50Z. " + STALL);
    expect(out).not.toContain("Collection is current");
    expect(out).not.toContain(NOTE);
  });

  it("names a stall and the skipped slot behind it", () => {
    const out = html([STEADY[0], STEADY[1], STEADY[3]], LAST + FINISH_GAP_FAR_MS + 1000);
    expect(state(out)).toBe("stalled");
    expect(text(out)).toBe("No scheduled run has reported since 12-26 17:50Z. " + STALL +
      " One scheduled slot has no run on record: 12-26 00:17Z. " + ONE_NOTE);
  });

  it("keeps a stalled run's failure beside its stamp", () => {
    const out = html([{ ...STEADY[0], conclusion: "failure" }, STEADY[1], STEADY[3]], LAST + FINISH_GAP_FAR_MS + 1000);
    expect(state(out)).toBe("stalled");
    expect(text(out)).toContain("No scheduled run has reported since 12-26 17:50Z (failure). " + STALL);
  });

  it("says the state can't be read when the newest finish is stamped past the page's clock", () => {
    const out = html(STEADY, LAST - 2 * H);
    expect(state(out)).toBe("stalled");
    expect(out).toContain("Collection status can&#x27;t be read.");
    expect(out).toContain("12-26 17:50Z, is");
  });

  it("says the table is empty before its first scheduled run, a dispatch row or not", () => {
    for (const rows of [[], [{ ...STEADY[0], slot: "dispatch" }]]) {
      const out = html(rows, NOW);
      expect(state(out)).toBe("unknown");
      expect(out).toContain("No scheduled run has reported yet.");
    }
  });

  it("reads a failed run that wrote nothing as a failure, never as a quiet day", () => {
    const out = html([{ ...STEADY[0], itemsWritten: 0, conclusion: "failure" }, ...STEADY.slice(1)], NOW);
    expect(state(out)).toBe("current");
    expect(out).toContain("wrote");
    expect(out).toContain("0</span> items (failure).");
    expect(out).not.toContain("not a fault");
  });

  it("takes a stall's stamp and conclusion off one scheduled run, never a newer dispatch", () => {
    const dispatch = { ...row("2026-12-27T00:17:00Z", 9 * H, 3, "failure"), slot: "dispatch" };
    const out = html([dispatch, ...STEADY], LAST + FINISH_GAP_FAR_MS + 1000);
    expect(state(out)).toBe("stalled");
    expect(out).toContain("No scheduled run has reported since 12-26 17:50Z</span>.");
    expect(out).not.toContain("(failure)");
  });
});
