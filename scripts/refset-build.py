#!/usr/bin/env python3
"""refset-build.py — turn approved character stills into ordered reference sets.

A reference set is the input of an H3 reference pack (for example a RefPack's
"Encode H3 Image Refpack" step): one folder per figure, holding the views in
the order they should be presented, plus a manifest that records where every
view came from. Building a set runs no model; it only copies and crops.

    scripts/refset-build.py <spec.json> <out-dir>

Spec (paths are relative to the spec file):

    {
      "source_dir": "../stills",
      "figures": {
        "ada": {
          "name": "Ada",
          "role": "character",
          "views": [
            {"src": "ada-head.approved.png", "label": "head"},
            {"src": "ada-full.approved.png", "label": "full"},
            {"src": "ada-full.approved.png", "label": "head-crop", "crop": [360, 20, 744, 404]}
          ]
        }
      }
    }

A crop is [left, top, right, bottom] in source pixels and is never upscaled:
an upscaled crop adds no detail. Every crop is marked "derived" in the
manifest, so nobody mistakes it for an approved still. Sources are checked by
sha256, and the build refuses to overwrite a set whose sources have changed
unless --force is given.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    sys.exit("refset-build: Pillow is required (pip install pillow)")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "view"


def build(spec_path: Path, out_dir: Path, force: bool) -> int:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = spec_path.parent
    source_dir = (base / spec.get("source_dir", ".")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    problems = 0
    for key, figure in spec["figures"].items():
        fig_dir = out_dir / key
        manifest_path = fig_dir / "manifest.json"
        views = figure.get("views", [])
        if not views:
            print(f"{key}: no views", file=sys.stderr)
            problems += 1
            continue
        if not 1 <= len(views) <= 9:
            print(f"{key}: H3 takes at most 9 reference images; this set has {len(views)}", file=sys.stderr)
            problems += 1
            continue
        if manifest_path.exists() and not force:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            changed = [v["source"] for v in old.get("views", [])
                       if (source_dir / v["source"]).exists() and sha256(source_dir / v["source"]) != v["source_sha256"]]
            if changed:
                print(f"{key}: sources changed since the last build ({', '.join(changed)}); rerun with --force", file=sys.stderr)
                problems += 1
                continue
        fig_dir.mkdir(parents=True, exist_ok=True)
        for stale in fig_dir.glob("*.png"):
            stale.unlink()
        records = []
        for index, view in enumerate(views, 1):
            src = source_dir / view["src"]
            if not src.is_file():
                print(f"{key}: missing source {src}", file=sys.stderr)
                problems += 1
                break
            image = Image.open(src)
            image.load()
            crop = view.get("crop")
            if crop:
                left, top, right, bottom = (int(v) for v in crop)
                if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
                    print(f"{key}: crop {crop} falls outside {image.width}x{image.height}", file=sys.stderr)
                    problems += 1
                    break
                image = image.crop((left, top, right, bottom))
            name = f"{index:02d}-{slug(view.get('label', src.stem))}.png"
            target = fig_dir / name
            image.convert("RGB").save(target, format="PNG")
            records.append({
                "order": index,
                "file": name,
                "label": view.get("label", ""),
                "source": view["src"],
                "source_sha256": sha256(src),
                "derived": bool(crop),
                "crop": crop,
                "size": [image.width, image.height],
                "sha256": sha256(target),
            })
        else:
            manifest = {
                "figure": key,
                "name": figure.get("name", key),
                "role": figure.get("role", "character"),
                "notes": figure.get("notes", ""),
                "views": records,
            }
            manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"{key}: {len(records)} views -> {fig_dir}")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("spec", type=Path)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--force", action="store_true", help="rebuild even if sources changed")
    args = parser.parse_args()
    return build(args.spec.resolve(), args.out_dir.resolve(), args.force)


if __name__ == "__main__":
    sys.exit(main())
