#!/usr/bin/env bash
# Checks on a running Spotify DAC. Runs on the Pi as root: sudo bash rpi_checks.sh
# Parameters (environment variables, all optional):
#   DAC_API     web address on the Pi      (default https://127.0.0.1:8443)
#   DAC_CONFIG  config file                (default /etc/spotify-dac/config)
#   DAC_OPT     installed versions         (default /opt/spotify-dac)
# Changes the device name and the default volume only briefly, and puts them back.
set -u
API="${DAC_API:-https://127.0.0.1:8443}"
CFG="${DAC_CONFIG:-/etc/spotify-dac/config}"
OPT="${DAC_OPT:-/opt/spotify-dac}"
UNIT=/etc/systemd/system/soloist.service
pass=0; fail=0
ok()  { echo "PASS: $1"; pass=$((pass + 1)); }
bad() { echo "FAIL: $1"; fail=$((fail + 1)); }
post() { curl -sk -X POST -H "Content-Type: application/json" -d "$1" "$API$2"; }
setting() { grep "^$1=" "$CFG" | cut -d'"' -f2; }

name=$(setting DEVICE_NAME)
volume=$(setting DEFAULT_VOLUME)

echo "== 1. a failed Soloist restart is reported, not shown as success"
if [ -e "$UNIT" ]; then
  boot_setting=$(systemctl is-enabled soloist.service 2>/dev/null)   # masking clears it: put it back afterwards
  mv "$UNIT" "$UNIT.keep"             # systemd only masks a unit when no unit file of that name is in the way
  systemctl mask soloist.service >/dev/null 2>&1
  out=$(post "{\"DEVICE_NAME\":\"$name\"}" /api/config)
  echo "   answer: $out"
  echo "$out" | grep -q "Spotify restart failed" && ok "failure text shown" || bad "failure text not shown"
  systemctl unmask soloist.service >/dev/null 2>&1
  mv "$UNIT.keep" "$UNIT"
  systemctl daemon-reload
  [ "$boot_setting" = enabled ] && systemctl enable soloist.service >/dev/null 2>&1
  systemctl restart soloist.service; sleep 3
  systemctl is-active soloist.service | grep -q "^active$" && ok "Soloist running again" || bad "Soloist not running after restore"
  [ "$(systemctl is-enabled soloist.service 2>/dev/null)" = "$boot_setting" ] \
    && ok "Soloist start at boot restored ($boot_setting)" || bad "Soloist start at boot not restored"
else
  bad "unit file $UNIT not found: test 1 skipped"
fi

echo "== 2. the version in use is complete, and the setup has nothing to do"
[ -f "$OPT/current/version.json" ] && [ -f "$OPT/current/system.json" ] && ok "version $(basename "$(readlink "$OPT/current")")" || bad "no complete version in $OPT/current"
[ ! -e /var/lib/spotify-dac-setup/switching.json ] && ok "no unfinished switch" || bad "an unfinished switch"
broken=$(find /usr/local/sbin -xtype l)
[ -z "$broken" ] && ok "every program is there" || bad "links that lead nowhere: $broken"

echo "== 3. overlapping saves do not lose other settings"
keys_before=$(cut -d= -f1 "$CFG" | sort)
for i in $(seq 1 20); do
  post "{\"DEFAULT_VOLUME\":\"$((25 + i % 2))\"}" /api/config >/dev/null &
done
wait
keys_after=$(cut -d= -f1 "$CFG" | sort)
[ "$keys_before" = "$keys_after" ] && ok "every setting still in the config file" || bad "a setting was lost"
[ "$(grep -c '^DEFAULT_VOLUME=' "$CFG")" = 1 ] && ok "one DEFAULT_VOLUME line" || bad "DEFAULT_VOLUME written twice"
[ -e "$CFG.lock" ] && ok "lock file used" || bad "lock file missing"
post "{\"DEFAULT_VOLUME\":\"$volume\"}" /api/config >/dev/null

echo "== 4. the short address, and the text for a connected screen"
box=$(hostname | tr '[:upper:]' '[:lower:]'); port=$(setting WEB_PORT)
leads() { curl -s --max-time 5 -o /dev/null -w '%{redirect_url}' -H "Host: $1" "http://127.0.0.1$2"; }
[ "$(leads "$box.local" /)" = "https://$box.local:$port/" ] && ok "http://$box.local leads to the app" || bad "http://$box.local leads to: $(leads "$box.local" /)"
[ "$(leads bad.example /)" = "https://127.0.0.1:$port/" ] && ok "a foreign name leads nowhere else" || bad "a foreign name leads to: $(leads bad.example /)"
[ "$(leads "$box.local" /api/network)" = "https://$box.local:$port/" ] && ok "no Wi-Fi route without a login" || bad "port 80 answers a Wi-Fi route"
[ "$(ss -Hltn 'sport = :80' | awk '{print $4}' | sort | tr '\n' ' ')" = "0.0.0.0:80 10.42.0.1:80 " ] \
  && ok "both servers of port 80 listen" || bad "port 80: $(ss -Hltn 'sport = :80')"
if ! ip -4 address show | grep -q 'inet 10\.42\.0\.1/'; then  # the hotspot is off: the box gets its address for a moment, seen by nobody else
  trap 'ip address del 10.42.0.1/32 dev lo 2>/dev/null' EXIT  # also when somebody stops this script
  trap 'exit 1' INT TERM HUP
  ip address add 10.42.0.1/32 dev lo
  [ "$(curl -s --max-time 5 -o /dev/null -w '%{redirect_url}' http://10.42.0.1/)" = "http://10.42.0.1/network.html" ] \
    && ok "the hotspot's address has its own server" || bad "the hotspot's address does not lead to the setup page"
  [ "$(leads "$box.local" /network.html)" = "https://$box.local:$port/" ] && ok "the setup page is only there" || bad "the setup page is at other addresses too"
  ip address del 10.42.0.1/32 dev lo
else
  echo "   the hotspot is on: which server answers at its address was not checked"
fi
grep -q ': ready$' /run/issue.d/spotify-dac.issue && grep -qi "https://$box.local:$port" /run/issue.d/spotify-dac.issue \
  && ok "a connected screen shows the address" || bad "the text for a screen: $(cat /run/issue.d/spotify-dac.issue 2>&1)"

echo
echo "RESULT: $pass passed, $fail failed"
[ "$fail" = 0 ]
