"""Komandrinda bez GUI.

    python -m wing_extractor.cli "/Volumes/NO NAME/X_LIVE" ~/Music/Live --names kanali.txt
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import core


def parse_selection(text: str) -> set[int]:
    """'1,3,5-8' -> {1, 3, 5, 6, 7, 8}"""
    out: set[int] = set()
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        lo, _, hi = part.partition("-")
        if not lo.isdigit() or (hi and not hi.isdigit()):
            raise argparse.ArgumentTypeError(f"bad channel selection: {part!r}")
        out.update(range(int(lo), int(hi or lo) + 1))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Split WING X-LIVE recordings into individual tracks.")
    ap.add_argument("source", type=Path, help="X_LIVE folder or a single recording folder")
    ap.add_argument("output", type=Path, help="destination folder")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--names", type=Path, help="track names: .txt (one per line) or a WING .snap")
    g.add_argument("--preset", type=Path, help="preset .json saved by the app")
    ap.add_argument("--channels", choices=("1-32", "33-64"), default="1-32",
                    help="channel numbers (and names) the recording's tracks map to")
    ap.add_argument("--only", nargs="+", metavar="RECORDING", help="only these recordings")
    ap.add_argument("-s", "--select", type=parse_selection, metavar="CHANNELS",
                    help="only these tracks of the recording, e.g. 1,3,5-8 (a stereo pair is "
                         "kept if either side is selected)")
    ap.add_argument("--drop-silent", action="store_true", help="skip silent tracks")
    ap.add_argument("--dry-run", action="store_true", help="show what would be extracted, write nothing")
    a = ap.parse_args(argv)

    layout = core.new_layout()
    if a.names and a.names.suffix.lower() == ".snap":
        layout = core.layout_from_snap(a.names)
    elif a.names:
        for ch, n in zip(layout, core.names_from_txt(a.names.read_text("utf-8"))):
            ch.name = n
        core.auto_stereo(layout)
    elif a.preset:
        layout = core.layout_from_dict(json.loads(a.preset.read_text("utf-8")))

    recs, errors = core.scan(a.source)
    for name, err in errors:
        print(f"! {name}: {err}", file=sys.stderr)
    if a.only:
        recs = [r for r in recs if r.name in a.only]
    if not recs:
        sys.exit("Nothing to extract.")

    offset = core.CARD_OFFSET if a.channels == "33-64" else 0
    plans = []
    for r in recs:
        tracks = core.plan_tracks(layout, r.channels, offset)
        if a.select:
            tracks = [t for t in tracks if any(c + 1 in a.select for c in t.columns)]
        plans.append((r, tracks))
    need, free = core.space_needed(plans, a.output)
    if need > free and not a.dry_run:
        sys.exit(f"Not enough free space: needs {need / 1e9:.1f} GB, {free / 1e9:.1f} GB free.")
    for r, tracks in plans:
        if a.dry_run:
            print(f"{r.name}  {r.channels} ch · {r.duration / 60:.1f} min · {len(r.files)} files"
                  f" → {core.output_dir(r, a.output)}")
            for t in tracks:
                print(f"  {t.filename}")
            continue

        def progress(n, r=r):
            print(f"\r{r.name}  {100 * n // r.frames:3d} %", end="", flush=True)

        res = core.extract(r, tracks, a.output, offset=offset, on_progress=progress, drop_silent=a.drop_silent)
        dropped = sum(not x.kept for x in res)
        print(f"\r{r.name}  ✓ {len(res) - dropped} tracks" + (f", {dropped} silent skipped" if dropped else "")
              + f" → {core.tracklist_path(r, a.output).name}")


if __name__ == "__main__":
    main()
