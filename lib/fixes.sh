#!/bin/sh
# UCalgary corrections layer: runs every fix script once per login and logs ok/fail/off for the panel.
# System fixes live in /usr/share/vanta/fixes.d, your own in ~/.config/vanta/fixes.d.
log=$HOME/.cache/vanta/fixes.log off=$HOME/.config/vanta/fixes.disabled
mkdir -p "${log%/*}"; : > "$log"
for f in /usr/share/vanta/fixes.d/*.sh "$HOME"/.config/vanta/fixes.d/*.sh; do
  [ -x "$f" ] || continue; n=$(basename "$f" .sh)
  if grep -qx "$n" "$off" 2>/dev/null; then echo "$n off"
  elif "$f" >/dev/null 2>&1; then echo "$n ok"
  else echo "$n fail"; fi >> "$log"
done
