/**
 * CHECK 5'S CLASS, as predicates over a docket row (Corey, 2026-09-29, widened to the
 * related suits 2026-12-30). assert-gates.mjs imports them, and coverage-class.test.ts
 * holds them to the sets web/lib/stands.ts draws on the page, over one fixture.
 *
 * They are a copy of stands.ts's, and not an import of it, because stands.ts imports
 * through the `@/` path alias, which plain node in ci.yml can't resolve for
 * assert-gates.mjs. The test is what keeps the copy honest: it fails the day either side
 * changes alone.
 *
 * A ROW is anything carrying `category` and `plaintiff`: a held row of data/cases.json,
 * or a seed not yet held, read through `seedAsRow`.
 */

/** The `cases.category` value that marks an EO challenge (stands.ts EO_CHALLENGE). */
export const EO_CHALLENGE = "executive-order";

/** A docket the seed marks as an EO challenge (stands.ts isEoChallenge). */
export function isEoChallenge(row) {
  return row?.category === EO_CHALLENGE;
}

/** A suit the United States filed: its plaintiff starts "United States" (stands.ts
 *  isDojFiling). A null plaintiff is not DOJ's. */
export function isDojFiling(row) {
  return String(row?.plaintiff ?? "").startsWith("United States");
}

/** A related suit: neither an EO challenge nor a DOJ filing, the EO test first, since
 *  the plaintiff test is a prefix (stands.ts relatedSuits). A null plaintiff reads as
 *  related. */
export function isRelatedSuit(row) {
  return !isEoChallenge(row) && !isDojFiling(row);
}

/** Check 5's class: the EO challenges and the related suits. DOJ's own filings stay out:
 *  their page figures are derived gates, read from the record every render. */
export function inCoverageClass(row) {
  return isEoChallenge(row) || isRelatedSuit(row);
}

/** The plaintiff a seed's caption names, the text before " v. " (Corey, 2026-12-30). A
 *  caption with no " v. " is its own plaintiff, and an empty one gives null. */
export function captionPlaintiff(caption) {
  const c = String(caption ?? "").trim();
  if (!c) return null;
  const i = c.indexOf(" v. ");
  return i < 0 ? c : c.slice(0, i);
}

/** A seed read as a row. Its mark is the seed's own. Its plaintiff is the held row's,
 *  once one is held, and the caption's until then (Corey, 2026-12-30). */
export function seedAsRow(seed, heldRow) {
  return {
    category: seed?.category ?? null,
    plaintiff: heldRow ? heldRow.plaintiff ?? null : captionPlaintiff(seed?.caption),
  };
}
