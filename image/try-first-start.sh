#!/usr/bin/env bash
# try-first-start.sh ROOT - starts the image twice in containers without a network, as two new boxes: one with a USB DAC and no answers,
# one with a sound card on the pins and passwords. Changes nothing in ROOT. No sound, no Wi-Fi: that needs a Pi.
set -euo pipefail
ROOT="${1:?the folder of the image}"
WORK="${WORK:-$PWD/try}"
SECONDS_AT_MOST=300

prepare() {
  local box="$WORK/$1"
  mkdir -p "$box"/{changes,overlay,root,boot}
  mount -t overlay overlay -o "lowerdir=$ROOT,upperdir=$box/changes,workdir=$box/overlay" "$box/root"
  cp -r "$ROOT/boot/firmware/." "$box/boot/"
  : > "$box/root/etc/fstab"  # there are no partitions
  for unit in rpi-resize userconfig systemd-networkd-wait-online NetworkManager-wait-online; do ln -sf /dev/null "$box/root/etc/systemd/system/$unit.service"; done
  mkdir -p "$box/root/var/log/journal" "$box/root/etc/systemd/journald.conf.d"
  printf '[Journal]\nStorage=persistent\n' > "$box/root/etc/systemd/journald.conf.d/99-try.conf"
}

run() {  # until the first start is done
  local box="$WORK/$1" pid end=$((SECONDS + SECONDS_AT_MOST)) result=1
  systemd-nspawn --quiet --boot --private-network --machine="try-$1" --directory="$box/root" --bind="$box/boot:/boot/firmware" \
    --console=read-only > "$box/console.txt" 2>&1 < /dev/null &
  pid=$!
  while [ "$SECONDS" -lt "$end" ] && kill -0 "$pid" 2>/dev/null; do
    if [ -e "$box/root/var/lib/spotify-dac-image/done" ] && [ ! -e "$box/boot/spotify-dac.conf" ]; then result=0; break; fi
    sleep 2
  done
  # the first asks the container to stop, the second stops it at once; with KILL only nspawn would end, and the container go on
  kill -TERM "$pid" 2>/dev/null || true
  sleep 2
  kill -TERM "$pid" 2>/dev/null || true
  timeout 60 tail --pid="$pid" -f /dev/null || { machinectl terminate "try-$1" || true; kill -KILL "$pid" || true; }
  wait "$pid" 2>/dev/null || true
  return "$result"
}

tell() {
  echo "---- $1: the end of its logs"
  tail -n 15 "$WORK/$1/console.txt" || true
  journalctl -D "$WORK/$1/root/var/log/journal" -u spotify-dac-first-start --no-pager -n 40 -o cat || true
  tail -n 40 "$WORK/$1/root/var/log/spotify-dac-install.log" || true
}

must() { if ! "${@:2}"; then echo "WRONG in $1: ${*:2}"; bad=1; fi; }
clean_up() { local name; for name in usb hat; do umount -l "$WORK/$name/root" 2>/dev/null || true; done; }
trap clean_up EXIT

prepare usb
prepare hat
printf 'DEVICE_NAME="Try"\nAUDIO_HAT_OVERLAY="iqaudio-dacplus"\nWEB_PASSWORD="try-password"\nHOTSPOT_PASSWORD="try-hotspot"\n' > "$WORK/hat/boot/spotify-dac.conf"
bad=0
run usb & usb=$!
run hat & hat=$!
wait "$usb" || { bad=1; tell usb; }
wait "$hat" || { bad=1; tell hat; }
if [ "$bad" = 0 ]; then
  for name in usb hat; do
    must "$name" test -s "$WORK/$name/root/etc/spotify-dac/web/key.pem"
    must "$name" test -L "$WORK/$name/root/opt/spotify-dac/current"
    must "$name" test ! -e "$WORK/$name/boot/spotify-dac.conf"
    must "$name" test ! -e "$WORK/$name/boot/spotify-dac-problem.txt"
    must "$name" test ! -e "$WORK/$name/root/usr/local/bin/soloist"
  done
  must usb cmp -s "$ROOT/boot/firmware/config.txt" "$WORK/usb/boot/config.txt"
  must hat grep -q '^dtoverlay=iqaudio-dacplus' "$WORK/hat/boot/config.txt"
  must hat grep -q '"use_password": true' "$WORK/hat/root/etc/spotify-dac/web.json"
  must hat grep -q '^DEVICE_NAME="Try"' "$WORK/hat/root/etc/spotify-dac/config"
  if cmp -s "$WORK"/{usb,hat}/root/etc/spotify-dac/web/key.pem; then echo "WRONG: both boxes have the same key"; bad=1; fi
fi
exit "$bad"
