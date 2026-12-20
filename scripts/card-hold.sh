#!/usr/bin/env bash
# card-hold.sh — give the GPU to Maestro only while it renders, then hand it back.
#
# A 16 GB card cannot hold a model server, a voice server and a video model at
# once. This script announces, lowers the named services, runs the render, and
# raises them again — always, even when the render fails or is interrupted.
#
#   scripts/card-hold.sh status                 what holds the card now (changes nothing)
#   scripts/card-hold.sh lower --go             announce, then lower the services
#   scripts/card-hold.sh raise                  raise what `lower` stopped, then announce
#   scripts/card-hold.sh run --go -- <cmd...>   lower, run <cmd>, raise (trap on exit)
#
# Nothing is lowered without --go. Pass it only when whoever owns those
# services has agreed: other machines may be using the model server, and a
# voice server may be in the middle of a recording.
#
# Configuration (env, or the file named by MAESTRO_CARD_ENV, default
# ~/.config/maestro/card.env). All are optional; with none set, the script
# lowers nothing and only reports.
#   MAESTRO_CARD_SYSTEM_UNITS   system units to stop (e.g. a model-server unit)
#   MAESTRO_CARD_USER_UNITS     user units to stop; transient (systemd-run) units
#                               are recorded first and recreated on raise
#   MAESTRO_CARD_ANNOUNCE       a command that receives one line of text as its
#                               last argument (e.g. a chat or notify command)
#   MAESTRO_CARD_BUSY_CMD       a command that prints something when the machine
#                               must not be touched (e.g. a call in progress)
#   MAESTRO_CARD_MIN_FREE_MIB   free VRAM needed before `run` starts (default 12000)
set -uo pipefail

env_file="${MAESTRO_CARD_ENV:-$HOME/.config/maestro/card.env}"
# shellcheck disable=SC1090
[[ -f "$env_file" ]] && source "$env_file"

state="${XDG_STATE_HOME:-$HOME/.local/state}/maestro/card-hold"
mkdir -p "$state"
held="$state/held"
read -r -a system_units <<<"${MAESTRO_CARD_SYSTEM_UNITS:-}"
read -r -a user_units <<<"${MAESTRO_CARD_USER_UNITS:-}"
min_free="${MAESTRO_CARD_MIN_FREE_MIB:-12000}"

say() { echo "card-hold: $*"; }

announce() {
  say "$1"
  if [[ -n "${MAESTRO_CARD_ANNOUNCE:-}" ]]; then
    # shellcheck disable=SC2086
    ${MAESTRO_CARD_ANNOUNCE} "$1" >/dev/null 2>&1 || say "(announce command failed)"
  fi
}

free_mib() { nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' '; }

busy() {
  [[ -n "${MAESTRO_CARD_BUSY_CMD:-}" ]] || return 1
  local out
  # shellcheck disable=SC2086
  out="$(${MAESTRO_CARD_BUSY_CMD} 2>/dev/null)"
  [[ -n "$out" ]] && { say "busy: $out"; return 0; }
  return 1
}

status() {
  echo "free VRAM: $(free_mib) MiB (render needs $min_free)"
  nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader 2>/dev/null | sed 's/^/  gpu: /'
  local u
  for u in "${system_units[@]}"; do echo "  system $u: $(systemctl is-active "$u" 2>/dev/null)"; done
  for u in "${user_units[@]}"; do echo "  user   $u: $(systemctl --user is-active "$u" 2>/dev/null)"; done
  [[ -f "$held" ]] && echo "  HELD since $(cat "$held") — run 'raise' when the render is done"
  busy && echo "  the machine reports busy" || true
}

record_user_unit() {  # save what is needed to recreate a transient user unit
  local u="$1" f="$state/$1.unit"
  local exec_line env_line restart wd
  exec_line="$(systemctl --user show "$u" -p ExecStart --value | sed -n 's/.*argv\[\]=\(.*\) ; ignore_errors.*/\1/p' | head -1)"
  env_line="$(systemctl --user show "$u" -p Environment --value)"
  restart="$(systemctl --user show "$u" -p Restart --value)"
  wd="$(systemctl --user show "$u" -p WorkingDirectory --value | sed 's/^!//')"
  local transient
  transient="$(systemctl --user show "$u" -p Transient --value)"
  {
    printf 'TRANSIENT=%q\n' "$transient"
    printf 'EXEC=%q\n' "$exec_line"
    printf 'ENVS=%q\n' "$env_line"
    printf 'RESTART=%q\n' "${restart:-no}"
    printf 'WD=%q\n' "${wd:-$HOME}"
  } > "$f"
}

raise_user_unit() {
  local u="$1" f="$state/$1.unit"
  if [[ -f "$f" ]]; then
    # shellcheck disable=SC1090
    source "$f"
    if [[ "$TRANSIENT" == "yes" && -n "$EXEC" ]]; then
      local args=(--user --unit="$u" --working-directory="$WD" -p "Restart=$RESTART")
      local kv
      for kv in $ENVS; do args+=(--setenv="$kv"); done
      # shellcheck disable=SC2086
      systemd-run "${args[@]}" $EXEC >/dev/null && { rm -f "$f"; return 0; }
      return 1
    fi
  fi
  systemctl --user start "$u" && rm -f "$f"
}

lower() {
  [[ "${1:-}" == "--go" ]] || { say "refusing: lowering needs --go (only when the owner of the services has agreed)"; status; return 3; }
  busy && { say "refusing: the machine is busy"; return 4; }
  [[ -f "$held" ]] && { say "already held since $(cat "$held")"; return 0; }
  announce "lowering ${system_units[*]} ${user_units[*]} for a Maestro render; they come back when it ends"
  date -Is > "$held"
  local u
  for u in "${user_units[@]}"; do
    if [[ "$(systemctl --user is-active "$u")" == "active" ]]; then
      record_user_unit "$u"
      systemctl --user stop "$u" && say "stopped user $u" || { say "could not stop user $u"; raise; return 5; }
    fi
  done
  for u in "${system_units[@]}"; do
    if [[ "$(systemctl is-active "$u")" == "active" ]]; then
      echo "$u" >> "$state/system-stopped"
      if ! systemctl --no-ask-password stop "$u" 2>/dev/null; then
        sed -i "/^$u\$/d" "$state/system-stopped"
        say "could not stop system $u without a password. Grant it (a polkit rule for this user and unit) or run: sudo systemctl stop $u"
        raise
        return 5
      fi
      say "stopped system $u"
    fi
  done
  sleep 3
  say "free VRAM now $(free_mib) MiB"
}

raise() {
  local u fail=0
  if [[ -f "$state/system-stopped" ]]; then
    while read -r u; do
      [[ -z "$u" ]] && continue
      systemctl --no-ask-password start "$u" 2>/dev/null && say "raised system $u" || { say "could not raise system $u: run sudo systemctl start $u"; fail=1; }
    done < "$state/system-stopped"
    [[ $fail == 0 ]] && rm -f "$state/system-stopped"
  fi
  for u in "${user_units[@]}"; do
    [[ -f "$state/$u.unit" ]] || continue
    raise_user_unit "$u" && say "raised user $u" || { say "could not raise user $u (recipe kept in $state/$u.unit)"; fail=1; }
  done
  if [[ $fail == 0 ]]; then
    rm -f "$held"
    announce "the render is done; ${system_units[*]} ${user_units[*]} are back"
  else
    announce "the render is done, but something did not come back: check card-hold.sh status"
  fi
  return $fail
}

run() {
  local go="${1:-}"; shift || true
  [[ "${1:-}" == "--" ]] && shift
  (( $# )) || { say "usage: run --go -- <cmd...>"; return 2; }
  lower "$go" || return $?
  trap 'raise' EXIT INT TERM
  local free; free="$(free_mib)"
  if [[ -n "$free" && "$free" -lt "$min_free" ]]; then
    say "only $free MiB free after lowering (need $min_free); not rendering"
    return 6
  fi
  "$@"
}

case "${1:-status}" in
  status) status ;;
  lower) shift; lower "$@" ;;
  raise) raise ;;
  run) shift; run "$@" ;;
  *) sed -n '2,30p' "$0"; exit 2 ;;
esac
