#!/usr/bin/env bash
# hf-manifest-line.sh <hf-resolve-url> <dest-path-relative-to-app/>
# Prints one fetch-verified.sh manifest line, reading size and sha256 from
# Hugging Face's x-linked-size / x-linked-etag headers (the LFS object record).
set -euo pipefail
url="${1:?url}"; rel="${2:?dest path relative to app/}"
h="$(curl -sfI "$url" | tr -d '\r')"
size="$(grep -i '^x-linked-size:' <<<"$h" | awk '{print $2}')"
sha="$(grep -i '^x-linked-etag:' <<<"$h" | awk '{print $2}' | tr -d '"')"
[[ -n "$size" && ${#sha} == 64 ]] || { echo "no LFS size/sha256 for $url" >&2; exit 1; }
echo "$url $rel $size $sha"
