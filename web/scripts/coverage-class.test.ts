// CHECK 5'S CLASS AND THE PAGE'S SETS ARE ONE SET (Corey, 2026-12-30). assert-gates.mjs
// reads the related suits through scripts/coverage-class.mjs, a copy of the two tests
// web/lib/stands.ts applies, since stands.ts imports through the `@/` path alias, which
// plain node in ci.yml can't resolve. This runs both over one fixture, so the copy fails
// the day either side changes alone.
import { describe, expect, it } from "vitest";
import { captionPlaintiff, inCoverageClass, isDojFiling, isEoChallenge, isRelatedSuit, seedAsRow }
  from "./coverage-class.mjs";
import { dojFilings, eoChallenges, relatedSuits, type DocketLike } from "../lib/stands";

type Row = DocketLike & { id: string };
const row = (id: string, plaintiff: string | null, category: string | null = "voter-data"): Row =>
  ({ id, court: "D.D.C.", status: "pending", superseded_by: null, plaintiff, category });

// Every shape the two tests tell apart: both DOJ spellings, a civil-society plaintiff, a
// null and an empty one, a null mark, and EO-marked rows, one of them captioned with a
// plaintiff the prefix test would call DOJ's.
const FIXTURE: Row[] = [
  row("doj", "United States"),
  row("doj-usa", "United States of America"),
  row("lwv", "League of Women Voters"),
  row("cc", "Common Cause"),
  row("null", null),
  row("empty", ""),
  row("no-mark", "Common Cause", null),
  row("eo-usps", "United States Postal Service", "executive-order"),
  row("eo", "DSCC", "executive-order"),
];
const ids = (rows: Row[]) => rows.map((r) => r.id);

describe("check 5's class against web/lib/stands.ts", () => {
  it("picks the related suits relatedSuits picks", () => {
    expect(ids(FIXTURE.filter(isRelatedSuit))).toEqual(ids(relatedSuits(FIXTURE)));
    expect(ids(FIXTURE.filter(isRelatedSuit))).toEqual(["lwv", "cc", "null", "empty", "no-mark"]);
  });

  it("tells the EO challenges and DOJ's filings apart as the page does", () => {
    expect(ids(FIXTURE.filter(isEoChallenge))).toEqual(ids(eoChallenges(FIXTURE)));
    expect(ids(FIXTURE.filter((r) => !isEoChallenge(r) && isDojFiling(r)))).toEqual(ids(dojFilings(FIXTURE)));
  });

  it("is the EO challenges and the related suits, and leaves DOJ's filings out", () => {
    const inClass = ids(FIXTURE.filter(inCoverageClass));
    expect(inClass).toEqual(ids(FIXTURE.filter((r) => !dojFilings(FIXTURE).includes(r))));
    expect(inClass).not.toContain("doj");
    expect(inClass).not.toContain("doj-usa");
    expect(inClass).toContain("eo-usps");
  });
});

describe("a seed's plaintiff", () => {
  it("is the caption's text before \" v. \"", () => {
    expect(captionPlaintiff("Common Cause v. U.S. Department of Justice (D.C. Cir.)")).toBe("Common Cause");
    expect(captionPlaintiff("United States of America v. Weber, et al. (C.D. Cal.)")).toBe("United States of America");
  });
  it("is the whole of a caption with no \" v. \", and null for an empty one", () => {
    expect(captionPlaintiff("In re Planted")).toBe("In re Planted");
    expect(captionPlaintiff("")).toBeNull();
    expect(captionPlaintiff(undefined)).toBeNull();
  });
  it("is the caption's until the row is held, and the row's from then on", () => {
    const seed = { category: "voter-data", caption: "United States v. Planted" };
    expect(isRelatedSuit(seedAsRow(seed, null))).toBe(false);
    expect(isRelatedSuit(seedAsRow(seed, { plaintiff: "Planted League" }))).toBe(true);
    expect(seedAsRow({ category: "executive-order", caption: "United States v. X" }, null).category)
      .toBe("executive-order");
  });
});
