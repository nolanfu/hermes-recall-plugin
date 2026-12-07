#!/usr/bin/env bash
# Forced command for the GitHub Actions deploy key. Runs ON THE DROPLET; sshd runs it instead of
# whatever the client asked for, and passes the request in $SSH_ORIGINAL_COMMAND.
#
# setup-actions-deploy.sh installs a COPY of this file to ~/.local/bin/reasoning-recall-deploy-gate,
# outside the plugin's clone, so a merged PR can't change what the key is allowed to do. To change
# the gate, run the setup again.
#
# Accepted requests, nothing else:
#   status                     what's deployed, recent deploys, gateway state
#   rollback                   undo the last deploy
#   deploy <tag>               deploy a release tag (release-YYYY-MM-DD.N) whose commit is on origin/main
set -euo pipefail

plugin_dir="$HOME/${HERMES_PLUGIN_DIR:-.hermes/plugins/reasoning_recall}"
remote="$plugin_dir/scripts/deploy-remote.sh"
tag_re='^release-[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]+$'

refuse() { printf 'deploy-gate: %s\n' "$*" >&2; exit 64; }

# deploy-remote.sh requests a prompt refresh itself, but it is the copy from the commit that was
# deployed BEFORE this one, which may predate that. Asking again is harmless: a session rebuilds
# its prompt once however many requests are pending.
run_remote() {
  bash "$remote" "$@" || exit $?
  export PATH="$HOME/.local/bin:$PATH"
  "${HERMES_BIN:-hermes}" sessions refresh-prompts \
    || echo "deploy-gate: prompt refresh failed; send /new in each group to pick up prompt changes." >&2
}

# Split on whitespace only. Nothing here is ever evaluated by a shell.
read -r -a req <<< "${SSH_ORIGINAL_COMMAND:-}"
[[ -d "$plugin_dir/.git" ]] || refuse "$plugin_dir is not a git clone."

case "${req[0]:-}:${#req[@]}" in
  status:1)   exec bash "$remote" --status ;;
  rollback:1) run_remote --rollback ;;
  deploy:2)
    tag="${req[1]}"
    [[ "$tag" =~ $tag_re ]] || refuse "'$tag' is not a release tag (release-YYYY-MM-DD.N)."
    cd "$plugin_dir"
    git fetch --quiet --prune --tags origin
    commit="$(git rev-parse --verify --quiet "refs/tags/$tag^{commit}")" || refuse "no tag '$tag' on GitHub."
    git merge-base --is-ancestor "$commit" origin/main || refuse "$tag ($commit) is not on main."
    echo "==> Release $tag = $(git --no-pager log -1 --format='%h %s' "$commit")"
    run_remote "$commit"
    ;;
  *) refuse "allowed: 'status', 'rollback', 'deploy <release tag>'." ;;
esac
