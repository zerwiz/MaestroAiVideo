#!/usr/bin/env bash
# fetch-verified.sh — download large model files with a resuming, parallel fetch,
# then prove each one by byte size and sha256 against Hugging Face's own record.
#
# Why: Maestro's built-in downloader opens one stream and does not resume, so
# multi-GB files died mid-stream and left the catalogue claiming they were ready.
#
# Usage:
#   scripts/fetch-verified.sh <manifest>            fetch every missing/partial file, then verify
#   scripts/fetch-verified.sh --verify <manifest>   verify only (no network)
#
# Manifest: one file per line, whitespace-separated, '#' comments allowed:
#   <hf-resolve-url> <dest-path-relative-to-app/> <size-bytes> <sha256>
# Size and sha256 come from the URL's `x-linked-size` / `x-linked-etag` headers;
# scripts/hf-manifest-line.sh prints a line for a URL.
#
# A file counts as ready only when it is on disk with the right size and hash.
# A verified file gets a `<file>.sha256` stamp (hash + size + mtime), so a later
# --verify skips re-hashing an unchanged file.
#
# Env: MAESTRO_DIR (default: this repo), FETCH_TRIES (default 30), FETCH_CONN (default 4).
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
root="${MAESTRO_DIR:-$here}"
app="${FETCH_ROOT:-$root/app}"   # FETCH_ROOT: put files under another tree (e.g. ComfyUI's models/)
tries="${FETCH_TRIES:-30}"
conn="${FETCH_CONN:-4}"

verify_only=0
if [[ "${1:-}" == "--verify" ]]; then verify_only=1; shift; fi
manifest="${1:?usage: fetch-verified.sh [--verify] <manifest>}"
[[ -f "$manifest" ]] || { echo "no manifest: $manifest" >&2; exit 2; }

command -v aria2c >/dev/null || [[ $verify_only == 1 ]] || { echo "aria2c is required" >&2; exit 2; }

stamp_ok() {  # $1 file $2 sha $3 size
  local f="$1" st="$1.sha256"
  [[ -f "$st" ]] || return 1
  local real; real="$(readlink -f "$f")"
  local line; line="$(cat "$st")"
  [[ "$line" == "$2 $3 $(stat -Lc %Y "$real")" ]]
}

verify_one() {  # $1 file $2 size $3 sha -> 0 ok
  local f="$1" size="$2" sha="$3"
  [[ -e "$f" ]] || { echo "missing  $f"; return 1; }
  local have; have="$(stat -Lc %s "$f")"
  [[ "$have" == "$size" ]] || { echo "size     $f  have $have want $size"; return 1; }
  [[ -e "$f.aria2" ]] && { echo "partial  $f  (.aria2 control file present)"; return 1; }
  if stamp_ok "$f" "$sha" "$size"; then echo "ok       $f  (stamp)"; return 0; fi
  local got; got="$(sha256sum "$(readlink -f "$f")" | cut -d' ' -f1)"
  if [[ "$got" == "$sha" ]]; then
    # The stamp sits beside the path Maestro uses. For a symlink into read-only
    # storage it still lives here, in the writable tree.
    echo "$sha $size $(stat -Lc %Y "$(readlink -f "$f")")" > "$f.sha256"
    echo "ok       $f"
    return 0
  fi
  echo "sha256   $f  have $got want $sha"
  return 1
}

fetch_one() {  # $1 url $2 file $3 size
  local url="$1" f="$2" size="$3" i
  mkdir -p "$(dirname "$f")"
  if [[ -L "$f" ]]; then echo "linked   $f -> $(readlink "$f") (not fetched)"; return 0; fi
  for ((i = 1; i <= tries; i++)); do
    if [[ -f "$f" && ! -e "$f.aria2" && "$(stat -c %s "$f")" == "$size" ]]; then return 0; fi
    echo "fetch    $f  attempt $i/$tries"
    aria2c --continue=true -x "$conn" -s "$conn" -k 64M \
      --max-tries=5 --retry-wait=10 --lowest-speed-limit=50K --timeout=60 \
      --file-allocation=none --console-log-level=warn --summary-interval=120 \
      -d "$(dirname "$f")" -o "$(basename "$f")" "$url" && continue
    sleep 15
  done
  [[ -f "$f" && ! -e "$f.aria2" && "$(stat -c %s "$f")" == "$size" ]]
}

fail=0
while read -r url rel size sha _; do
  [[ -z "${url:-}" || "$url" == \#* ]] && continue
  f="$app/$rel"
  if [[ $verify_only == 0 ]]; then
    fetch_one "$url" "$f" "$size" || { echo "gave up  $f"; fail=1; continue; }
  fi
  verify_one "$f" "$size" "$sha" || fail=1
done < "$manifest"

if [[ $fail == 0 ]]; then echo "READY: every file in $(basename "$manifest") is on disk with the right size and sha256"; fi
exit $fail
