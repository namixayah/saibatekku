#!/bin/sh
# UCalgary: create the eduroam Wi-Fi profile (PEAP/MSCHAPv2) for the UCID saved in the UCalgary page.
# The password is asked for on first connect and kept in the keyring, never in this file.
# Check UCalgary IT's eduroam page and set DOMAIN to their RADIUS server name to pin the certificate.
DOMAIN=""
id=$(cat "$HOME/.config/vanta/ucid" 2>/dev/null) || exit 0
[ -n "$id" ] || exit 0
nmcli -t -f NAME con show | grep -qx eduroam && exit 0
case $id in *@*) ;; *) id="$id@ucalgary.ca" ;; esac
nmcli con add type wifi con-name eduroam ssid eduroam \
  wifi-sec.key-mgmt wpa-eap 802-1x.eap peap 802-1x.phase2-auth mschapv2 \
  802-1x.identity "$id" 802-1x.ca-cert /etc/ssl/certs/ca-certificates.crt \
  ${DOMAIN:+802-1x.domain-suffix-match "$DOMAIN"} 802-1x.password-flags 1
