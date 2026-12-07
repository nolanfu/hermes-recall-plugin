#!/usr/bin/env bash
# One-time setup, run ON THE DROPLET as the user Hermes runs as (the one in your .deploy-target).
# Lets the "Release and deploy" GitHub Actions workflow deploy here. Needs setup-droplet.sh done
# first (the plugin folder is a git clone). Paste this into the droplet's console:
#
#   cd ~/.hermes/plugins/reasoning_recall && git fetch -q origin && git show origin/main:scripts/setup-actions-deploy.sh | bash
#
# It:
# 1. installs a copy of scripts/deploy-gate.sh as ~/.local/bin/reasoning-recall-deploy-gate,
# 2. makes a new SSH key and authorizes it in ~/.ssh/authorized_keys ONLY to run that gate
#    (restrict: no shell, no port forwarding, no terminal),
# 3. prints the three values to add as GitHub secrets, then deletes the private key from here.
#
# Running it again installs the current gate and replaces the key (the old one stops working).
set -euo pipefail

plugin_dir="$HOME/${HERMES_PLUGIN_DIR:-.hermes/plugins/reasoning_recall}"
ref="${SETUP_REF:-origin/main}"
gate="$HOME/.local/bin/reasoning-recall-deploy-gate"
auth="$HOME/.ssh/authorized_keys"
marker="reasoning-recall-github-actions-deploy"

[[ -d "$plugin_dir/.git" ]] || { echo "$plugin_dir is not a git clone. Run scripts/deploy --setup first." >&2; exit 1; }

# 1. The gate: a copy, so later commits can't change what the key may do.
mkdir -p "$(dirname "$gate")"
git -C "$plugin_dir" show "$ref:scripts/deploy-gate.sh" > "$gate.tmp"
chmod 755 "$gate.tmp" && mv "$gate.tmp" "$gate"
echo "Installed the deploy gate at $gate (from $ref)."

# 2. The key, authorized only for the gate.
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
ssh-keygen -q -t ed25519 -N '' -C "$marker" -f "$tmp/key"
mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
touch "$auth" && chmod 600 "$auth"
{ grep -v -- " $marker\$" "$auth" || true; echo "restrict,command=\"$gate\" $(cat "$tmp/key.pub")"; } > "$auth.tmp"
mv "$auth.tmp" "$auth"
echo "Authorized the new key in $auth for the gate only (any older Actions key was removed)."

# 3. What GitHub needs.
host_key="$(awk '{print $1" "$2}' /etc/ssh/ssh_host_ed25519_key.pub 2>/dev/null || true)"
ip="$(curl -fsS --max-time 3 http://169.254.169.254/metadata/v1/interfaces/public/0/ipv4/address 2>/dev/null \
      || hostname -I 2>/dev/null | awk '{print $1}')"

cat <<MSG

Add these three secrets at
  https://github.com/nolanfu/hermes-recall-plugin/settings/secrets/actions/new

DEPLOY_TARGET   (if you reach the droplet by a DNS name instead, use that)
$(whoami)@$ip

DEPLOY_HOST_KEY   (the droplet's SSH host key, so the workflow can't be pointed at another host)
${host_key:-"(not found: paste the line from /etc/ssh/ssh_host_ed25519_key.pub without the trailing comment)"}

DEPLOY_SSH_KEY   (copy everything from BEGIN to END, both lines included)
$(cat "$tmp/key")

The private key above is not kept on the droplet. If you lose it, run this setup again.
MSG
