"""Bind the pixel checkpoint's frames into one PDF, one page per frame, each headed with
what it shows.

    python -m tools.checkpoint_frames_pdf <frames dir> <out.pdf> --label "<what was shot, on what, when>"

Reads the manifest.json that tools/checkpoint_frames.mjs writes. The label goes on every
wide page's first line (for example "display-captions at <sha>, on origin/main <sha>, shot
2026-12-10"); a 390px page is too narrow for it and carries the frame, width and url alone.

Read-only on the repo: it writes the PDF where it is told and nothing else, hence `tools/`.
PyMuPDF (`fitz`) is the repo environment's PDF library, the one the court-PDF reads use.
"""
import argparse
import json
from pathlib import Path

HEAD = 44  # points of header above each frame


def main(argv=None) -> int:
    import fitz  # PyMuPDF

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("frames", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--label", required=True)
    a = ap.parse_args(argv)

    manifest = json.loads((a.frames / "manifest.json").read_text(encoding="utf-8"))
    doc = fitz.open()
    for f in manifest:
        img = fitz.open(a.frames / f["file"])
        w, h = img[0].rect.width, img[0].rect.height
        page = doc.new_page(width=w, height=h + HEAD)
        page.draw_rect(fitz.Rect(0, 0, w, HEAD), color=None, fill=(1, 1, 1))
        narrow = w < 600
        what = f["what"]
        if narrow:
            line1 = f"Frame {f['n']}/{len(manifest)} · {f['width']}px · {f['url']}"
            # The case pages' "what" ends in the page heading, which at 390 runs past the edge.
            line2 = what.split(":")[0] if f["url"] != "/" else what.replace("case rail, ", "rail, ")
        else:
            line1 = f"Frame {f['n']} of {len(manifest)}  ·  {f['width']}px  ·  {f['url']}  ·  {a.label}"
            line2 = what
        page.insert_text((8, 17), line1, fontsize=8 if narrow else 10, color=(0, 0, 0))
        page.insert_text((8, 34), line2, fontsize=8 if narrow else 10, color=(0.25, 0.25, 0.25))
        page.insert_image(fitz.Rect(0, HEAD, w, HEAD + h), filename=str(a.frames / f["file"]))
    doc.save(str(a.out), deflate=True)
    print(a.out, doc.page_count, "pages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
