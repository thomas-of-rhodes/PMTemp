#!/usr/bin/env bash
# One-time setup so the "Get Latest Software" button can reach GitHub.
# The robot network has no internet, so git goes to GitHub through the robot PC
# (an SSH hop via 2.2.2.2 to ssh.github.com on port 443). Run as the normal user
# (not sudo) on the Pi:
#   bash setup-updates.sh key        # 1. make the Pi's key and SSH config, print the public key
#                                    #    (use "key direct" on a Pi that has its own internet:
#                                    #     no robot PC hop, and skip step 2)
#   bash setup-updates.sh robot      # 2. put the key on the robot PC (asks for its password once)
#   bash setup-updates.sh test       # 3. after the key is added on GitHub, check the route works
#   bash setup-updates.sh convert    # 4. turn ~/PMTemp into a git checkout of GitHub's main branch
set -euo pipefail
ROBOT="${ROBOT:-leap@2.2.2.2}"
REPO="${REPO:-thomas-of-rhodes/PMTemp}"
KEY="$HOME/.ssh/pmtemp_key"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

case "${1:-}" in
  key)
    mkdir -p ~/.ssh && chmod 700 ~/.ssh
    [[ -f "$KEY" ]] || ssh-keygen -q -t ed25519 -N "" -C "pmtemp@$(hostname)" -f "$KEY"
    touch ~/.ssh/config && chmod 600 ~/.ssh/config
    if [[ "${2:-}" == "direct" ]] && ! grep -q "Host github-pmtemp" ~/.ssh/config; then
      cat >> ~/.ssh/config <<EOF

# --- PMTemp: direct route to GitHub ---
Host github-pmtemp
  HostName ssh.github.com
  Port 443
  User git
  IdentityFile $KEY
  IdentitiesOnly yes
  StrictHostKeyChecking accept-new
# --- end PMTemp ---
EOF
    elif ! grep -q "Host github-pmtemp" ~/.ssh/config; then
      cat >> ~/.ssh/config <<EOF

# --- PMTemp: route to GitHub through the robot PC ---
Host pmtemp-robotpc
  HostName ${ROBOT#*@}
  User ${ROBOT%@*}
  IdentityFile $KEY
  IdentitiesOnly yes
  StrictHostKeyChecking accept-new
  ConnectTimeout 10

Host github-pmtemp
  HostName ssh.github.com
  Port 443
  User git
  IdentityFile $KEY
  IdentitiesOnly yes
  StrictHostKeyChecking accept-new
  ProxyJump pmtemp-robotpc
# --- end PMTemp ---
EOF
    fi
    echo "Public key:"
    cat "$KEY.pub"
    ;;
  robot)
    echo "Adding this Pi's key to $ROBOT. Type the ROBOT PC password when asked."
    ssh-copy-id -i "$KEY.pub" -o StrictHostKeyChecking=accept-new "$ROBOT"
    ssh pmtemp-robotpc "echo ROBOT-PC-KEY-OK"
    ;;
  test)
    git ls-remote "git@github-pmtemp:$REPO.git" main
    ;;
  convert)
    cd "$APP_DIR"
    [[ -d .git ]] || git init -q -b main
    git remote remove origin 2>/dev/null || true
    git remote add origin "git@github-pmtemp:$REPO.git"
    git fetch -q origin main
    git reset -q --hard origin/main
    git branch -q --set-upstream-to=origin/main main
    rm -f VERSION
    echo "Now on: $(git log -1 --format='%h %s')"
    ;;
  *)
    sed -n '2,10p' "$0"
    exit 1
    ;;
esac
