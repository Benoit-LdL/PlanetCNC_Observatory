#!/bin/sh
# Update Observatory from GitHub and install the bridge into TNG.
#
#   ./update.sh            get the latest version
#   ./update.sh rollback   go back to the version before the last update
#
# The dashboard's update button runs this same script. Afterwards the server
# must restart (the dashboard does that itself when running as the systemd
# service); the bridge inside TNG reloads itself when its file changes.
#
# PCNC_PROFILE overrides the TNG profile folder (default: ~/PlanetCNC/Profiles/Default).
set -eu
if [ "$(id -u)" -eq 0 ]; then
    echo "Run this as the user that runs server.py, not as root (root would own files in .git)." >&2
    exit 1
fi
cd "$(dirname "$0")"
PROFILE="${PCNC_PROFILE:-$HOME/PlanetCNC/Profiles/Default}"
PREV_FILE=".git/pcnc_previous"

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Files in $(pwd) were changed locally - not touching them:"
    git status --short --untracked-files=no
    echo "Undo those changes (git checkout -- <file>) or move them elsewhere, then try again."
    exit 1
fi

case "${1:-update}" in
    update)
        git fetch --quiet origin
        old=$(git rev-parse HEAD)
        git merge --ff-only --quiet '@{u}'
        if [ "$old" = "$(git rev-parse HEAD)" ]; then
            echo "Already up to date: $(git log -1 --format='%h %s')"
        else
            echo "$old" > "$PREV_FILE"
            echo "Updated $(git log -1 --format=%h "$old") -> $(git log -1 --format='%h %s')"
        fi
        ;;
    rollback)
        if [ ! -f "$PREV_FILE" ]; then
            echo "No earlier version recorded - nothing to roll back to." >&2
            exit 1
        fi
        git reset --quiet --hard "$(cat "$PREV_FILE")"
        rm -f "$PREV_FILE"
        echo "Rolled back to $(git log -1 --format='%h %s')"
        ;;
    *)
        echo "usage: $0 [update|rollback]" >&2
        exit 2
        ;;
esac

# Copy the bridge files into TNG's profile. Copy to a temporary name and rename,
# so the running bridge never sees half a file when it checks for a new version.
# A file that is already identical is left alone: the running bridge reloads itself when
# the modification time of its files changes. Changed files are listed in $changed.
changed=""
place() {   # place TEMPFILE DESTINATION
    if [ -f "$2" ] && cmp -s "$1" "$2"; then
        rm -f "$1"
    else
        mv "$1" "$2"
        changed="$changed $(basename "$2")"
    fi
}
install_file() {
    mkdir -p "$2"
    cp "$1" "$2/.$(basename "$1").new"
    place "$2/.$(basename "$1").new" "$2/$(basename "$1")"
}
# The copy of Expr_WebMonitor.txt names this install's profile (the file in the repo names the default one).
install_expr() {
    mkdir -p "$2"
    escaped=$(printf '%s' "$PROFILE" | sed 's/[\\&|]/\\&/g')
    sed "s|/home/mekanika/PlanetCNC/Profiles/Default|$escaped|g" "$1" > "$2/.$(basename "$1").new"
    place "$2/.$(basename "$1").new" "$2/$(basename "$1")"
}
# Settings of this install (SERVER_URL, TOKEN) belong in Scripts/observatory_bridge.json, which this script never
# overwrites. Older versions had them edited in the installed copy of the bridge, which the copy below replaces:
# save such edits to the settings file first (only when there is no settings file yet).
keep_old_bridge_settings() {
    old="$PROFILE/Scripts/planetcnc_bridge.py"
    conf="$PROFILE/Scripts/observatory_bridge.json"
    [ -f "$old" ] && [ ! -e "$conf" ] || return 0
    url=$(sed -n 's/^SERVER_URL = "\([^"]*\)".*/\1/p' "$old" | head -n 1)
    token=$(sed -n 's/^TOKEN = "\([^"]*\)".*/\1/p' "$old" | head -n 1)
    url="${url:-http://127.0.0.1:8080}"
    if [ "$url" = "http://127.0.0.1:8080" ] && [ -z "$token" ]; then
        return 0
    fi
    case "$url$token" in
        *\\*) echo "SERVER_URL/TOKEN edited in $old could not be kept (it has a backslash): put them in $conf"; return 0 ;;
    esac
    printf '{"server_url": "%s", "token": "%s"}\n' "$url" "$token" > "$conf"
    echo "Kept the SERVER_URL/TOKEN edited in $old in $conf"
}
if [ -d "$PROFILE" ]; then
    keep_old_bridge_settings
    install_file bridge/planetcnc_bridge.py "$PROFILE/Scripts"
    install_file bridge/bridge_autostart.py "$PROFILE/Scripts"
    install_expr bridge/Expr_WebMonitor.txt "$PROFILE/Expr"
    echo "Bridge installed in $PROFILE"
    case "$changed" in
        *bridge_autostart.py*|*Expr_WebMonitor.txt*) echo "bridge_autostart.py or the Expr file changed: restart TNG to load it." ;;
    esac
else
    echo "TNG profile $PROFILE not found - bridge files not installed" >&2
fi
