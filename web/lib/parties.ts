// The parties line under a case page's heading.
//
// It reads the caption the page SHOWS -- the display caption where a seed sets one
// (display captions, built 2026-10-05) -- never the stored `plaintiff`/`defendant`
// columns. Those split CourtListener's caption and serve classification
// (stands.ts isDojFiling); shown, they put CourtListener's capitals back under a heading
// that had replaced them ("DSCC v. TRUMP" beneath "DSCC v. Trump"). One source of display
// truth for captions, with the override as its only exception.

/** "A v. B" -> ["A", "B"], split at the first " v. " or " v ", as
 *  collectors/litigation.py's split_caption splits; null when there is no such split. */
export function partiesOf(caption: string | null): [string, string] | null {
  if (!caption) return null;
  const m = /\s+v\.?\s+/.exec(caption);
  if (!m) return null;
  const plaintiff = caption.slice(0, m.index).trim();
  const defendant = caption.slice(m.index + m[0].length).trim();
  return plaintiff && defendant ? [plaintiff, defendant] : null;
}
