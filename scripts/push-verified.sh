#!/usr/bin/env bash
# push-verified.sh — copy verified model files to another machine's Maestro, and
# replace a bad copy there only after the new one is proven.
#
#   scripts/push-verified.sh <ssh-host> <path-under-app/ckpts> [...]
#
# For each path:
#   1. the local file must carry a fetch-verified.sh stamp (<file>.sha256), so only
#      a file already proven against Hugging Face is ever sent;
#   2. it is sent with rsync (resumable) to <path>.incoming on the remote;
#   3. its sha256 is taken on arrival and must equal the stamp, or it is deleted;
#   4. only then is it renamed over the remote path. Every other remote path that
#      shared the old file's inode (a hard link) is re-linked to the new file, so
#      no path keeps the bad bytes.
#
# Env: MAESTRO_DIR (local repo, default: this repo), REMOTE_CKPTS (default
# CodeP/MaestroAiVideo/app/ckpts, relative to the remote home).
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
local_ckpts="${MAESTRO_DIR:-$here}/app/ckpts"
host="${1:?usage: push-verified.sh <ssh-host> <path> [...]}"; shift
remote="${REMOTE_CKPTS:-CodeP/MaestroAiVideo/app/ckpts}"
ssh_opts=(-o BatchMode=yes)
fail=0

for rel in "$@"; do
  src="$local_ckpts/$rel"
  stamp="$src.sha256"
  if [[ ! -f "$stamp" ]]; then echo "skip     $rel  (no verified stamp here)"; fail=1; continue; fi
  want="$(cut -d' ' -f1 "$stamp")"
  ssh "${ssh_opts[@]}" "$host" "mkdir -p \"$remote/$(dirname "$rel")\"" || { fail=1; continue; }
  # Room first: the file plus a reserve (PUSH_RESERVE_GB, default 20) must fit on the
  # receiving disk, less what a partial .incoming already holds. A push that fills the
  # remote disk stops every other service there (2026-11-26: a render host's /home at 100 %).
  need_kb=$(( ($(stat -L -c %s "$src") / 1024) + ${PUSH_RESERVE_GB:-20} * 1024 * 1024 ))
  read -r free_kb have_kb < <(ssh "${ssh_opts[@]}" "$host" \
    "df -Pk \"$remote/$(dirname "$rel")\" | awk 'NR==2{printf \"%s \", \$4}'; stat -c %s \"$remote/$rel.incoming\" 2>/dev/null | awk '{print int(\$1/1024)}' || echo 0")
  have_kb="${have_kb:-0}"
  if (( free_kb + have_kb < need_kb )); then
    echo "space    $rel  needs $((need_kb/1048576)) GB free on $host (incl. reserve), has $(((free_kb+have_kb)/1048576)) GB — not sent"
    fail=1; continue
  fi
  if ! rsync -a --partial -L -e "ssh ${ssh_opts[*]}" "$src" "$host:$remote/$rel.incoming"; then
    echo "rsync    $rel  failed"; fail=1; continue
  fi
  got="$(ssh "${ssh_opts[@]}" "$host" "sha256sum \"$remote/$rel.incoming\"" | cut -d' ' -f1)"
  if [[ "$got" != "$want" ]]; then
    echo "sha256   $rel  arrived as $got, want $want — removed"
    ssh "${ssh_opts[@]}" "$host" "rm -f \"$remote/$rel.incoming\""
    fail=1; continue
  fi
  # Swap in, and re-link every other path that shared the old inode.
  ssh "${ssh_opts[@]}" "$host" bash -s -- "$remote" "$rel" <<'REMOTE'
set -euo pipefail
root="$1"; rel="$2"; cd "$root"
others=()
if [[ -e "$rel" && ! -L "$rel" ]]; then
  ino=$(stat -c %i "$rel"); links=$(stat -c %h "$rel")
  if (( links > 1 )); then
    # Search the whole app/ folder: some links sit beside ckpts/ (e.g. app/Qwen3-VL-32B-Instruct/).
    while IFS= read -r p; do [[ "$p" != "../ckpts/$rel" ]] && others+=("$p"); done \
      < <(find .. -xdev -inum "$ino" 2>/dev/null)
  fi
fi
mv -f "$rel.incoming" "$rel"
for p in "${others[@]}"; do ln -f "$rel" "$p"; echo "relinked $p"; done
REMOTE
  echo "ok       $rel  ($want) on $host"
done
exit $fail
