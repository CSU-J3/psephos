import {
  FINISH_GAP_FAR_MS,
  durationLabel,
  newestScheduled,
  skippedSlots,
  slotLabel,
  stall,
  stampDayLabel,
  stampLabel,
  type Heartbeat,
} from "@/lib/staleness";

/**
 * Is collection still running? — the one element on this page that asks about the
 * SCHEDULE rather than about the record.
 *
 * WHY IT CANNOT BE DERIVED FROM THE RECORD. Everything else here is anchored to
 * `MAX(fetched_at)`, and that anchor cannot answer this: `fetched_at` is written once on
 * first insert and never updated, so a run that collected nothing leaves it exactly
 * where a run that never fired would. Three of 51 scheduled runs since `58c6aca`
 * committed nothing at all. The `runs` table is written by the workflow's last step
 * under `if: always()`, so a row means the run happened whatever it collected, and an
 * absent row for a slot means it did not.
 *
 * TWO TESTS, AND THEY SPLIT THE WORK (the cron-lag plan, Corey, 2026-12-26). A skipped
 * slot is named once a later slot's run has reported and none reported for it, which
 * reads the rows alone. A stall is named once the newest scheduled run finished longer
 * ago than the longest wait between two runs the record holds with no slot missing
 * between them on either reading of December's late runs. The first can't see a cron that
 * has stopped, since nothing later reports, and the second is the only test that does.
 * A run that finished having written nothing says so in those words, because "nothing
 * collected" is an ordinary day here and reading it as a fault is the mistake the
 * element exists to prevent.
 *
 * `nowMs` IS PASSED IN, never read here. The one clock read in this layer lives in
 * `lib/staleness.ts`'s `clockNowMs`, which `clock.test.ts` asserts is the only one; this
 * component takes the number so it stays pure and so its states can be rendered at a
 * fixed instant for a visual check. It renders no figure computed from it.
 */
export function RunStatus({
  heartbeats,
  nowMs,
}: {
  heartbeats: Heartbeat[];
  nowMs: number;
}) {
  // The line reads the newest SCHEDULED row: a dispatch says nothing about the cron, and
  // the stall reads the same row, so its stamp and its conclusion never come from two runs.
  const latest = newestScheduled(heartbeats);

  // No scheduled heartbeat at all: the table before its first run. Saying "every slot is
  // missing" would be this element's own first defect, so it says what is true instead.
  if (!latest) {
    return (
      <p
        data-run-status="unknown"
        className="mt-[9px] text-[13px] leading-[18px] text-neutral-500"
      >
        No scheduled run has reported yet. Collection status is unknown until the next
        scheduled run writes its first heartbeat.
      </p>
    );
  }

  const skipped = skippedSlots(heartbeats);
  const stuck = stall(heartbeats, nowMs);
  const stamp = stampLabel(latest.finishedAt);
  // A failed run that wrote nothing is no ordinary quiet day, so it reads as a run that
  // wrote 0 items, with its failure.
  const quiet = latest.itemsWritten === 0 && latest.conclusion === "success";
  const failed = latest.conclusion !== "success" ? ` (${latest.conclusion})` : "";
  const state = stuck ? "stalled" : skipped.length ? "skipped" : quiet ? "quiet" : "current";
  const one = skipped.length === 1;

  return (
    <p
      data-run-status={state}
      className="mt-[9px] text-[13px] leading-[18px] text-neutral-400"
    >
      {stuck && stuck.ahead ? (
        <>
          <span className="text-neutral-200">Collection status can&apos;t be read.</span>{" "}
          The newest run&apos;s finish, {stampDayLabel(stuck.since) ?? "unreadable"}, is
          stamped more than an hour past this page&apos;s clock.
        </>
      ) : stuck ? (
        // "Normally within" is the edge (Corey, 2026-12-28): the longest wait the record
        // holds between two runs with no slot missing between them on either reading of
        // December's late runs. It renders from FINISH_GAP_FAR_MS, never typed.
        <>
          <span className="text-neutral-200">
            No scheduled run has reported since {stampDayLabel(stuck.since) ?? "the record's edge"}
          </span>
          {failed}. Scheduled runs normally report within {durationLabel(FINISH_GAP_FAR_MS)} of
          each other.
        </>
      ) : quiet ? (
        <>
          Collection is current. The last run finished {stamp ?? "at the record's edge"}{" "}
          and <span className="text-neutral-200">collected nothing new</span> — an
          ordinary result, not a fault.
        </>
      ) : (
        <>
          Collection is current. The last run finished {stamp ?? "at the record's edge"}{" "}
          and wrote{" "}
          <span className="text-neutral-200 tabular-nums">
            {latest.itemsWritten.toLocaleString()}
          </span>{" "}
          {latest.itemsWritten === 1 ? "item" : "items"}
          {failed}.
        </>
      )}
      {skipped.length > 0 ? (
        <>
          {" "}
          <span className="text-neutral-200">
            {one ? "One scheduled slot" : `${skipped.length} scheduled slots`}
          </span>{" "}
          {one ? "has" : "have"} no run on record:{" "}
          <span className="tabular-nums">{skipped.map(slotLabel).join(", ")}</span>.
        </>
      ) : null}
      {/* WHAT A NAMED SLOT IS EVIDENCE OF, AND WHAT IT IS NOT -- the same move the
          campaign grid makes for an unfilled cell ("no suit in this record, not that the
          state complied"). The table distinguishes STOPPED from QUIET, which is what it
          was built for. It does not distinguish DROPPED from KILLED: `if: always()` runs
          on cancellation but GitHub can hard-kill a job past the grace period, so a
          cancelled run leaves no row and reads exactly like a slot that never fired. The
          note says both in a reader's words (Corey, 2026-12-28): "may never have fired" is
          the drop, and "stopped before it could report" is the kill.

          The edges sit here too, where they are applied. A slot is named once a later
          slot's run has reported and none reported for it, so a run under 24h late is
          named only while a later slot's run has finished before it, and one 24h or more
          late is named until the next day's own run reports. It stays named while it sits
          inside the PAGE_ROWS runs this page reads, four slots a day, so "about 15 days";
          a dispatch row among them shortens that, which is the "about".
          RunStatus.test.ts holds the figure to PAGE_ROWS. A stall's edge is the longest
          wait the record holds with no slot missing between the two runs on either
          reading, a LOWER bound on the true one, so its error runs toward naming a stall
          a very late run could still end, never toward missing one. */}
      {skipped.length > 0 ? (
        <span className="text-neutral-600">
          {" "}
          <span className="text-neutral-500">
            {one
              ? "No heartbeat from it reached this record."
              : "No heartbeat from them reached this record."}
          </span>{" "}
          {one
            ? "The run may never have fired, or may have been stopped before it could report."
            : "The runs may never have fired, or may have been stopped before they could report."}{" "}
          A slot stays listed for about 15 days.
        </span>
      ) : null}
    </p>
  );
}
