#!/bin/sh
# Let the dashboard's System page upgrade Raspberry Pi OS packages and reboot or
# shut down the Pi. Run once on the Pi, as the user that runs server.py:
#
#   ~/PlanetCNC_Observatory/tools/setup-sudo.sh           allow it
#   ~/PlanetCNC_Observatory/tools/setup-sudo.sh remove    take it away again
#   ~/PlanetCNC_Observatory/tools/setup-sudo.sh USER      allow it for another user (not root)
#
# Run it as that user, not with sudo: it asks for sudo itself where it needs it.
#
# It writes /etc/sudoers.d/planetcnc-web, which allows exactly these commands as
# root without a password, and nothing else:
#   apt-get update, apt-get upgrade (with fixed options), systemctl reboot, systemctl poweroff
# The server refuses all of them while a program runs. The file is checked with
# visudo before it is installed, so a mistake can't lock you out of sudo.
set -eu
TARGET=/etc/sudoers.d/planetcnc-web

if [ "${1:-}" = "remove" ]; then
    sudo rm -f "$TARGET"
    echo "Removed $TARGET: the dashboard can no longer upgrade packages or reboot the Pi."
    exit 0
fi

USER_NAME="${1:-${SUDO_USER:-$(id -un)}}"
case "$USER_NAME" in
    ""|*[!a-z0-9_-]*|[!a-z_]*) echo "Not a valid user name: $USER_NAME" >&2; exit 1 ;;
esac
if [ "$USER_NAME" = "root" ] || ! id -u "$USER_NAME" >/dev/null 2>&1; then
    echo "Run this as the user that runs server.py (not root), or give that user's name: setup-sudo.sh USER" >&2
    exit 1
fi
TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT
# In sudoers, ':' and '=' in arguments must be escaped with a backslash.
cat > "$TMP" <<'EOF'
# Written by PlanetCNC_Observatory/tools/setup-sudo.sh: what Observatory's System page may run as root.
# Remove with: PlanetCNC_Observatory/tools/setup-sudo.sh remove
__USER__ ALL=(root) NOPASSWD: /usr/bin/apt-get update, \
    /usr/bin/apt-get -y -o Dpkg\:\:Options\:\:\=--force-confdef -o Dpkg\:\:Options\:\:\=--force-confold upgrade, \
    /usr/bin/systemctl reboot, /usr/bin/systemctl poweroff
EOF
sed -i "s/__USER__/$USER_NAME/" "$TMP"

sudo visudo -cf "$TMP" >/dev/null
sudo install -m 0440 -o root -g root "$TMP" "$TARGET"
echo "Installed $TARGET for user $USER_NAME."
if sudo -u "$USER_NAME" sudo -n -l /usr/bin/systemctl reboot >/dev/null 2>&1; then
    echo "Check OK. Open the System page in the dashboard."
else
    echo "Warning: the check failed - is $USER_NAME the user that runs server.py?"
fi
