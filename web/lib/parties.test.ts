import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { partiesOf } from "./parties";

describe("partiesOf: the parties line reads the caption the page shows", () => {
  it("splits at the first v., as split_caption does", () => {
    expect(partiesOf("DSCC v. Trump")).toEqual(["DSCC", "Trump"]);
    expect(partiesOf("A v B")).toEqual(["A", "B"]);
    expect(partiesOf("A v. B v. C")).toEqual(["A", "B v. C"]);
    expect(partiesOf("League of United Latin American Citizens v. Executive Office of the President (2026)"))
      .toEqual(["League of United Latin American Citizens", "Executive Office of the President (2026)"]);
  });

  it("is null with no split, or an empty side", () => {
    expect(partiesOf(null)).toBeNull();
    expect(partiesOf("In re Grand Jury")).toBeNull();
    expect(partiesOf("Vance")).toBeNull();
  });

  it("is what the case page renders, from the shown caption and not the stored columns", () => {
    const page = readFileSync(join(__dirname, "..", "app", "case", "[case_id]", "page.tsx"), "utf8");
    expect(page).toContain("partiesOf(c.caption)");
    expect(page).not.toMatch(/c\.plaintiff|c\.defendant/);
  });
});
