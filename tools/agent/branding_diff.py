#!/usr/bin/env python3
"""Compare two directories of screenshots pixel by pixel.

    python3 tools/agent/branding_diff.py <before-dir> <after-dir> [--diff-dir DIR]
                                         [--tolerance PERCENT]

Used by the organization-branding feedback loop to prove that a workspace
with no branding renders exactly as it did before the change: every file in
<before-dir> must exist in <after-dir> with identical pixels. Exits 1 when any
pair differs and, with --diff-dir, writes an image that marks where.

--tolerance is the share of pixels (in percent) that may differ before a pair
counts as changed. Two captures of the same build are not always identical:
activity dots and the dev-tools badge repaint between runs. Measure that noise
by capturing the same build twice, then set the tolerance just above it — a
colour or font regression moves far more pixels than that.
"""
import argparse
import pathlib
import sys

from PIL import Image, ImageChops


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--diff-dir")
    parser.add_argument("--tolerance", type=float, default=0.0)
    args = parser.parse_args()

    before, after = pathlib.Path(args.before), pathlib.Path(args.after)
    failed = 0
    names = sorted(p.name for p in before.glob("*.png"))
    if not names:
        print(f"no screenshots in {before}")
        return 1
    for name in names:
        other = after / name
        if not other.exists():
            print(f"MISSING  {name}")
            failed += 1
            continue
        a = Image.open(before / name).convert("RGB")
        b = Image.open(other).convert("RGB")
        if a.size != b.size:
            print(f"SIZE     {name}: {a.size} != {b.size}")
            failed += 1
            continue
        diff = ImageChops.difference(a, b)
        box = diff.getbbox()
        if box is None:
            print(f"same     {name}")
            continue
        mask = diff.convert("L").point(lambda v: 255 if v else 0)
        changed = mask.histogram()[255]
        share = changed / (a.size[0] * a.size[1])
        within = share * 100 <= args.tolerance
        print(f"{'noise   ' if within else 'DIFFERS '} {name}: {changed} px ({share:.4%}) in {box}")
        if within:
            continue
        failed += 1
        if args.diff_dir:
            out = pathlib.Path(args.diff_dir)
            out.mkdir(parents=True, exist_ok=True)
            marked = b.copy()
            marked.paste((255, 0, 255), mask=mask)
            marked.save(out / name)
    print(f"{len(names) - failed}/{len(names)} unchanged")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
