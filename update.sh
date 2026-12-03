#!/bin/bash
# Update Vanta: pull the latest code, then reinstall (rebuilds the compositor). Re-runnable.
#   sudo ./update.sh        (or: sudo /opt/vanta/update.sh)
# Changes take effect at the next login; reboot if the boot theme or audio fixes changed.
set -e
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
cd "$(dirname "$(readlink -f "$0")")"
echo ">> pulling the latest Vanta"
git -c safe.directory="$PWD" pull --ff-only
exec ./install.sh "$@"
