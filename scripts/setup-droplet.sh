#!/usr/bin/env bash
# One-time setup, run ON THE DROPLET as the hermes user. Safe to run again.
# From your PC, inside this repo:   ssh hermes@143.198.141.230 bash -s < scripts/setup-droplet.sh
#
# 1. Makes a read-only deploy key (~/.ssh/reasoning_recall_deploy) and prints it. Add it at
#    https://github.com/nolanfu/hermes-recall-plugin/settings/keys (leave "Allow write access" off),
#    then run this again.
# 2. Clones the repo, and swaps it in for the current plain copy of the plugin. The old folder is
#    moved to ~/.hermes/plugin-backups/ (outside plugins/, so Hermes won't load it twice).
#    Nothing is restarted: the code is the same main you already run.
set -euo pipefail

repo="git@github.com:nolanfu/hermes-recall-plugin.git"
key="$HOME/.ssh/reasoning_recall_deploy"
plugins="$HOME/.hermes/plugins"
dest="$plugins/reasoning_recall"
ssh_cmd="ssh -i $key -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"

if [[ -d "$dest/.git" ]]; then
  echo "Already set up: $dest is a git clone. Deploy with scripts/deploy from your PC."
  exit 0
fi

if [[ ! -f "$key" ]]; then
  mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
  ssh-keygen -t ed25519 -N '' -C "hermes-droplet reasoning_recall deploy (read-only)" -f "$key" >/dev/null
  echo "Created deploy key $key"
fi

if ! GIT_SSH_COMMAND="$ssh_cmd" git ls-remote "$repo" HEAD >/dev/null 2>&1; then
  echo
  echo "GitHub doesn't accept the deploy key yet. Add this public key as a deploy key, read-only:"
  echo "  https://github.com/nolanfu/hermes-recall-plugin/settings/keys/new"
  echo
  cat "$key.pub"
  echo
  echo "Then run this script again."
  exit 2
fi

tmp="$plugins/.reasoning_recall.clone-$$"
GIT_SSH_COMMAND="$ssh_cmd" git clone --quiet "$repo" "$tmp"
git -C "$tmp" config core.sshCommand "$ssh_cmd"
git -C "$tmp" checkout --quiet --detach origin/main

if [[ -d "$dest" ]]; then
  echo "Differences between the current plugin folder and main (ignoring caches):"
  diff -rq -x .git -x __pycache__ -x .pytest_cache "$dest" "$tmp" || true
  backup="$HOME/.hermes/plugin-backups/reasoning_recall-$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "$(dirname "$backup")"
  mv "$dest" "$backup"
  echo "Moved the old folder to $backup"
fi
mv "$tmp" "$dest"
echo "Done: $dest is now a clone at $(git -C "$dest" log -1 --format='%h %s')."
echo "From now on, deploy from your PC with: scripts/deploy"
