#!/usr/bin/env python3
"""stills.py — render a shot list of stills through a running Maestro, one at a time.

    scripts/stills.py <shots.json> <out-dir> [--api http://127.0.0.1:7860] [--only ID,ID] [--dry-run]

Shot list (JSON):

    {
      "model_type": "flux_chroma",
      "resolution": "1536x864",
      "steps": 30,
      "style": "text appended to every prompt (the series look)",
      "negative": "text for the negative prompt",
      "params": {"guidance_scale": 3.0},
      "shots": [
        {"id": "s01", "prompt": "what we see", "seed": 1001},
        {"id": "s02", "prompt": "...", "seed": 1002, "resolution": "864x1536"}
      ]
    }

A list with "kind": "clip" (an image-to-video model, "image_start" in params) keeps each
result as <out-dir>/<id>.mp4 and writes no contact sheet.

Each still lands as <out-dir>/<id>.png, and the render is recorded in
<out-dir>/stills.json (id, prompt, seed, model, resolution, steps, job id, source
output name, sha256). A shot whose PNG already exists with the same prompt and
seed is skipped, so a run can be resumed. A contact sheet of all stills is
written as <out-dir>/contact-sheet.jpg.

Rules this keeps:
- one job at a time (one model resident on the card);
- the seed is recorded with every still, because a seed is part of a figure's identity;
- nothing is published; output stays in <out-dir>.
"""

import argparse
import hashlib
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DONE = {"completed", "complete", "done", "finished", "success"}
FAILED = {"failed", "error", "cancelled", "canceled"}


def call(api, method, path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(api + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def find_output(status, outputs_dir):
    """The finished job names its file; fall back to the newest image in outputs/."""
    for key in ("output_files", "output", "output_path", "output_file", "file", "result"):
        value = status.get(key)
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, dict):
            value = value.get("path") or value.get("name")
        if isinstance(value, str) and value:
            p = Path(value)
            if not p.is_absolute():
                p = outputs_dir / p.name
            if p.is_file():
                return p
    images = sorted((p for p in outputs_dir.glob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")),
                    key=lambda p: p.stat().st_mtime)
    return images[-1] if images else None


def contact_sheet(out_dir, records):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("stills: Pillow missing, no contact sheet", file=sys.stderr)
        return
    thumbs = []
    for r in records:
        p = out_dir / f"{r['id']}.png"
        if p.is_file():
            im = Image.open(p).convert("RGB")
            im.thumbnail((480, 480))
            thumbs.append((r["id"], r["seed"], im))
    if not thumbs:
        return
    cols = 4
    cell_w, cell_h = 480, max(t[2].height for t in thumbs) + 28
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (14, 12, 9))
    draw = ImageDraw.Draw(sheet)
    for i, (sid, seed, im) in enumerate(thumbs):
        x, y = (i % cols) * cell_w, (i // cols) * cell_h
        sheet.paste(im, (x + (cell_w - im.width) // 2, y))
        draw.text((x + 6, y + im.height + 6), f"{sid}  seed {seed}", fill=(207, 195, 169))
    sheet.save(out_dir / "contact-sheet.jpg", quality=88)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("shots", type=Path)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--api", default="http://127.0.0.1:7860")
    ap.add_argument("--outputs", type=Path, default=Path(__file__).resolve().parent.parent / "app" / "outputs")
    ap.add_argument("--only", default="")
    ap.add_argument("--dry-run", action="store_true", help="print the requests, render nothing")
    ap.add_argument("--by-model", action="store_true", help="render all shots of one model, then the next (fewer cold loads); order within a model is kept")
    ap.add_argument("--timeout-min", type=int, default=30, help="per still")
    args = ap.parse_args()

    spec = json.loads(args.shots.read_text(encoding="utf-8"))
    only = {s for s in args.only.split(",") if s}
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    record_path = out / "stills.json"
    records = {r["id"]: r for r in json.loads(record_path.read_text())} if record_path.exists() else {}

    style = spec.get("style", "").strip()
    failures = 0
    shots = spec["shots"]
    if args.by_model:
        default_model = spec.get("model_type", "flux_chroma")
        first = {}
        for sh in shots:
            first.setdefault(sh.get("model_type", default_model), len(first))
        shots = sorted(shots, key=lambda sh: first[sh.get("model_type", default_model)])
    for shot in shots:
        sid = shot["id"]
        if only and sid not in only:
            continue
        prompt = shot["prompt"].strip() + ((" " + style) if style else "")
        body = {
            "model_type": shot.get("model_type", spec.get("model_type", "flux_chroma")),
            "prompt": prompt,
            "negative_prompt": shot.get("negative", spec.get("negative", "")),
            "resolution": shot.get("resolution", spec.get("resolution", "1536x864")),
            "num_inference_steps": shot.get("steps", spec.get("steps", 30)),
            "seed": int(shot["seed"]),
        }
        # Any other engine parameter (guidance_scale, sampler, ...) passes through:
        # list-wide "params" first, then the shot's own.
        if spec.get("kind") != "clip":
            body.setdefault("image_mode", 1)  # a still list asks for a picture, not a one-frame video
        body.update(spec.get("params", {}))
        body.update(shot.get("params", {}))
        old = records.get(sid)
        # A clip list ("kind": "clip") keeps the engine's video; a still list keeps a PNG.
        ext = ".mp4" if spec.get("kind") == "clip" else ".png"
        target = out / f"{sid}{ext}"
        if old and target.is_file() and old.get("prompt") == prompt and old.get("seed") == body["seed"] \
                and old.get("sha256") == sha256(target):
            print(f"{sid}: up to date (seed {body['seed']})")
            continue
        if args.dry_run:
            print(json.dumps(body, ensure_ascii=False))
            continue
        try:
            job = call(args.api, "POST", "/api/v1/generate", body).get("job_id")
        except (urllib.error.URLError, OSError) as e:
            sys.exit(f"stills: Maestro is not answering at {args.api}: {e}")
        if not job:
            print(f"{sid}: submit refused", file=sys.stderr)
            failures += 1
            continue
        print(f"{sid}: job {job} (seed {body['seed']})", flush=True)
        deadline = time.time() + args.timeout_min * 60
        status = {}
        while time.time() < deadline:
            time.sleep(5)
            try:
                status = call(args.api, "GET", f"/api/v1/status/{job}", timeout=15)
            except (urllib.error.URLError, OSError):
                continue
            state = str(status.get("status", "")).lower()
            if state in DONE or state in FAILED:
                break
        state = str(status.get("status", "")).lower()
        if state not in DONE:
            print(f"{sid}: {state or 'timed out'} {str(status.get('error') or '')[:200]}", file=sys.stderr)
            failures += 1
            continue
        # Download the result through the API, so a Maestro on another machine
        # (reached through a tunnel) works the same as a local one.
        names = status.get("output_files") or []
        if isinstance(names, str):
            names = [names]
        name = Path(str(names[0])).name if names else ""
        src = None
        if name:
            tmp = out / f".{sid}.download{Path(name).suffix or '.png'}"
            try:
                url = args.api + "/api/v1/file/" + urllib.request.quote(name)
                with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
                    shutil.copyfileobj(r, f)
                src = tmp
            except (urllib.error.URLError, OSError) as e:
                print(f"{sid}: download of {name} failed: {e}", file=sys.stderr)
        if src is None:
            src = find_output(status, args.outputs)
        if not src:
            print(f"{sid}: finished but no output file found", file=sys.stderr)
            failures += 1
            continue
        if ext == ".mp4" or src.suffix.lower() == ".png":
            shutil.copy2(src, target)
        else:
            from PIL import Image
            Image.open(src).convert("RGB").save(target)
        if src.name.startswith(f".{sid}.download"):
            src.unlink(missing_ok=True)
        records[sid] = {**body, "id": sid, "job": job, "source_output": name or src.name, "api": args.api, "sha256": sha256(target),
                        "rendered": time.strftime("%Y-%m-%dT%H:%M:%S")}
        record_path.write_text(json.dumps(list(records.values()), indent=1, ensure_ascii=False) + "\n")
        print(f"{sid}: -> {target}", flush=True)

    if not args.dry_run and spec.get("kind") != "clip":
        contact_sheet(out, list(records.values()))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
