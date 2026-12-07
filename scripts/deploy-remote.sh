#!/usr/bin/env bash
# Runs ON THE DROPLET, inside the plugin's git clone. Usually called by scripts/deploy from your PC.
#
#   deploy-remote.sh             deploy origin/main
#   deploy-remote.sh <ref>       deploy a branch, tag or commit (e.g. origin/some-branch, a1b2c3d)
#   deploy-remote.sh --rollback  undo the last deploy (run it twice and you are back where you were)
#   deploy-remote.sh --status    show the deployed commit, recent deploys and gateway state
#
# A deploy: fetch, check out the target (detached), run `hermes plugins doctor --ci`, restart
# the gateway, check it stays up, then ask Hermes to rebuild every session's system prompt on its
# next turn (`hermes sessions refresh-prompts`, history kept), so nobody needs to send /new. If
# doctor or the restart fails, it puts the previous commit back (and restarts again if it had
# already restarted) and exits non-zero.
#
# Env overrides: HERMES_BIN, HERMES_GATEWAY_UNIT (default hermes-gateway), DEPLOY_SETTLE_SECONDS (8).

# Everything lives in main(), called on the last line: bash then reads the whole file before
# running it, so the checkout below can change this script safely.
main() {
  set -euo pipefail

  local plugin_dir
  plugin_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  cd "$plugin_dir"

  # Non-interactive SSH sessions often lack these.
  export PATH="$HOME/.local/bin:$PATH"
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  local hermes="${HERMES_BIN:-$(command -v hermes || true)}"
  local unit="${HERMES_GATEWAY_UNIT:-hermes-gateway}"
  local settle="${DEPLOY_SETTLE_SECONDS:-8}"
  local history=".git/deploy-history"

  [[ -d .git ]] || die "$plugin_dir is not a git clone. Run scripts/setup-droplet.sh first."
  [[ -n "$hermes" ]] || die "hermes not found on PATH; set HERMES_BIN."

  case "${1:-}" in
    --status) status; return ;;
    -h|--help) sed -n '2,16p' "${BASH_SOURCE[0]}"; return ;;
  esac

  if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    git status --short --untracked-files=no
    die "the plugin folder has local edits (above). Commit them to the repo or discard them with 'git checkout -- .' first."
  fi

  local prev target label
  prev="$(git rev-parse HEAD)"
  if [[ "${1:-}" == "--rollback" ]]; then
    [[ -s "$history" ]] || die "no deploy history yet, nothing to roll back to."
    target="$(tail -n1 "$history" | awk '{print $2}')"
    label="rollback"
  else
    log "Fetching from GitHub"
    git fetch --quiet --prune --tags origin
    target="$(git rev-parse --verify --quiet "${1:-origin/main}^{commit}")" \
      || die "unknown ref '${1:-origin/main}'."
    label="deploy"
  fi

  if [[ "$target" == "$prev" ]]; then
    log "Already at $(short "$prev"). Restarting anyway so the gateway runs this code."
  else
    log "$label: $(short "$prev") -> $(short "$target")"
    git --no-pager log --oneline --no-decorate "$prev..$target" 2>/dev/null | sed 's/^/    + /' || true
    git --no-pager log --oneline --no-decorate "$target..$prev" 2>/dev/null | sed 's/^/    - /' || true
  fi
  git checkout --quiet --detach "$target"
  find . -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true

  log "Running hermes plugins doctor"
  if ! "$hermes" plugins doctor --ci "$plugin_dir"; then
    git checkout --quiet --detach "$prev"
    die "doctor failed; put $(short "$prev") back. The gateway was not restarted."
  fi

  if ! restart_and_check "$unit" "$settle"; then
    log "Gateway did not come back up. Rolling back to $(short "$prev")."
    git checkout --quiet --detach "$prev"
    restart_and_check "$unit" "$settle" || log "Gateway still down after rollback, check: journalctl --user -u $unit -n 100"
    die "$label failed and was rolled back."
  fi

  [[ "$target" == "$prev" ]] || printf '%s %s %s %s\n' "$(date -u +%FT%TZ)" "$prev" "$target" "$label" >> "$history"
  log "Requesting a system prompt refresh for every session"
  if ! "$hermes" sessions refresh-prompts; then
    echo "    Prompt refresh failed. Send /new in each Telegram group to pick up prompt changes."
  fi
  log "Done. Running $(git --no-pager log -1 --format='%h %s')"
}

restart_and_check() {
  local unit="$1" settle="$2" since
  since="$(date '+%Y-%m-%d %H:%M:%S')"
  log "Restarting $unit"
  systemctl --user restart "$unit" || return 1
  sleep "$settle"
  systemctl --user is-active --quiet "$unit" || return 1
  # Show what the gateway said about the plugin since the restart (errors included).
  journalctl --user -u "$unit" --since "$since" --no-pager 2>/dev/null \
    | grep -iE 'reasoning_recall|traceback|error' | tail -n 15 | sed 's/^/    /' || true
  return 0
}

status() {
  log "Deployed: $(git --no-pager log -1 --format='%h %s (%cr)')"
  local tags; tags="$(git tag --points-at HEAD 'release-*' | tr '\n' ' ')"
  [[ -z "$tags" ]] || echo "    release tag: $tags"
  git fetch --quiet origin 2>/dev/null && {
    local behind; behind="$(git rev-list --count HEAD..origin/main)"
    echo "    origin/main is $behind commit(s) ahead of the deployed commit"
  }
  if [[ -s .git/deploy-history ]]; then
    log "Recent deploys (time, from, to):"
    tail -n 5 .git/deploy-history | awk '{printf "    %s %s -> %s %s\n", $1, substr($2,1,7), substr($3,1,7), $4}'
  fi
  log "Gateway: $(systemctl --user is-active "${HERMES_GATEWAY_UNIT:-hermes-gateway}" || true)"
}

short() { git rev-parse --short "$1"; }
log() { printf '==> %s\n' "$*"; }
die() { printf 'deploy: %s\n' "$*" >&2; exit 1; }

main "$@"; exit $?
