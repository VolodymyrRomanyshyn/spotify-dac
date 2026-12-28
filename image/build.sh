#!/usr/bin/env bash
# build.sh - makes the image: the official Raspberry Pi OS Lite, with our packages, the project and its first start.
#
#   sudo image/build.sh          on Linux with an ARM processor (64 bit), as in .github/workflows/image.yml
#
# Optional: WORK, OUT (folders), PROJECT_BRANCH (the branch that the box gets its updates from).
# The installer does not run here, but on the box (image/first-start): so no key and no password can be in the image.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/base-image.sh"
WORK="${WORK:-$PWD/image-work}"
OUT="${OUT:-$PWD/image-out}"
PROJECT_URL="https://github.com/VolodymyrRomanyshyn/spotify-dac.git"
PROJECT_BRANCH="${PROJECT_BRANCH:-main}"
MORE_MB=1500     # room for our packages, and for the first start
ROOT="$WORK/root"
IMAGE="$WORK/image.img"
SOURCE="$ROOT/usr/local/src/spotify-dac"
LOOP=""

say() { printf '\n==== %s\n' "$*"; }

let_go() {
  local place
  for place in dev/pts dev proc sys run boot/firmware ""; do
    if mountpoint -q "$ROOT/$place"; then umount "$ROOT/$place" || umount -l "$ROOT/$place"; fi
  done
  if [ -n "$LOOP" ]; then losetup -d "$LOOP"; LOOP=""; fi
}
trap let_go EXIT

in_image() { chroot "$ROOT" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive "$@"; }
project() { (cd "$SOURCE" && python3 -B -c "$@"); }

[ "$(id -u)" -eq 0 ] || { echo "Run it with sudo" >&2; exit 1; }
[ "$(uname -m)" = aarch64 ] || { echo "This needs a 64-bit ARM processor" >&2; exit 1; }
mkdir -p "$ROOT" "$OUT"

say "Download Raspberry Pi OS Lite"
curl -fsSL --retry 3 -o "$WORK/base.img.xz" "$BASE_URL"
echo "$BASE_SHA256  $WORK/base.img.xz" | sha256sum -c -
xz -dc -T0 "$WORK/base.img.xz" > "$IMAGE"
rm "${WORK:?}/base.img.xz"

say "Make room"
truncate -s "+${MORE_MB}M" "$IMAGE"
echo ", +" | sfdisk --quiet -N 2 "$IMAGE"
LOOP="$(losetup --show -fP "$IMAGE")"
udevadm settle || true
for _ in 1 2 3 4 5 6 7 8 9 10; do [ -b "${LOOP}p2" ] && break; sleep 1; done
fsck_code=0; e2fsck -fy "${LOOP}p2" || fsck_code=$?
[ "$fsck_code" -le 1 ]  # 1: it has repaired something
resize2fs "${LOOP}p2"
mount "${LOOP}p2" "$ROOT"
mount "${LOOP}p1" "$ROOT/boot/firmware"

say "Get the project ($PROJECT_BRANCH)"
git clone -q --branch "$PROJECT_BRANCH" --single-branch "$PROJECT_URL" "$SOURCE"
git -C "$SOURCE" log -1 --format='%h %s'

say "Install the packages"
mount -t proc proc "$ROOT/proc"
mount -t sysfs -o ro sysfs "$ROOT/sys"
mount --bind /dev "$ROOT/dev"
mount --bind /dev/pts "$ROOT/dev/pts"
mount -t tmpfs tmpfs "$ROOT/run"
printf '#!/bin/sh\nexit 101\n' > "$ROOT/usr/sbin/policy-rc.d"  # no service starts here
chmod 755 "$ROOT/usr/sbin/policy-rc.d"
if [ -e "$ROOT/etc/resolv.conf" ] || [ -L "$ROOT/etc/resolv.conf" ]; then mv "$ROOT/etc/resolv.conf" "$ROOT/etc/resolv.conf.image"; fi
cat /etc/resolv.conf > "$ROOT/etc/resolv.conf"
# the same list as in the installer, so that it finds nothing missing
names="$(project 'from dac.setup.steps import Packages; print(*Packages.list({"RADIO_ENABLED": "yes", "AIRPLAY_ENABLED": "yes"}))')"
read -r -a packages <<< "$names"
in_image apt-get update -q
in_image apt-get install -y -q "${packages[@]}"
in_image systemctl disable shairport-sync.service  # ours is spotify-dac-airplay

say "Add the first start"
for name in first-start box.answers; do install -D -m 644 "$HERE/$name" "$ROOT/usr/local/lib/spotify-dac-image/$name"; done
for name in service timer; do install -m 644 "$HERE/spotify-dac-first-start.$name" "$ROOT/etc/systemd/system/"; done
in_image systemctl enable spotify-dac-first-start.timer
cp "$HERE/card.answers" "$ROOT/boot/firmware/spotify-dac.conf"
cp "$HERE/open-me.txt" "$ROOT/boot/firmware/OPEN-ME.txt"
# the boot settings for a USB DAC are there from the start: then the first start needs no restart
SPOTIFY_DAC_ROOT="$ROOT" project '
from types import SimpleNamespace
from dac.setup.steps import BootConfig
BootConfig.write(BootConfig().wanted(SimpleNamespace(values={"AUDIO_OUTPUT": "usb"})))'

say "Clean up"
# ${ROOT:?}: stop when it is empty, and never clean the computer that builds
in_image apt-get clean
rm -rf "${ROOT:?}"/var/lib/apt/lists/* "${ROOT:?}/root/.cache" "${ROOT:?}/root/.bash_history" "${ROOT:?}"/tmp/* "${ROOT:?}"/var/tmp/*
rm -f "${ROOT:?}/usr/sbin/policy-rc.d" "${ROOT:?}/etc/resolv.conf"
if [ -e "$ROOT/etc/resolv.conf.image" ] || [ -L "$ROOT/etc/resolv.conf.image" ]; then mv "$ROOT/etc/resolv.conf.image" "$ROOT/etc/resolv.conf"; fi
rm -f "${ROOT:?}"/etc/ssh/ssh_host_*_key* "${ROOT:?}/var/lib/systemd/random-seed" "${ROOT:?}/var/lib/NetworkManager/secret_key"
echo uninitialized > "$ROOT/etc/machine-id"
if [ ! -L "$ROOT/var/lib/dbus/machine-id" ]; then rm -f "${ROOT:?}/var/lib/dbus/machine-id"; fi
find "${ROOT:?}/var/log" -type f -exec truncate -s 0 {} +
for place in dev/pts dev proc sys run; do umount "$ROOT/$place"; done

say "Look for what must not be in the image"
clean=yes; bash "$HERE/check.sh" "$ROOT" || clean=no  # it stops after the trial: so one build tells everything

say "Try the first start in a container"
if WORK="$WORK/try" bash "$HERE/try-first-start.sh" "$ROOT" > "$WORK/try.log" 2>&1; then
  cat "$WORK/try.log"
  echo "::notice title=First start in a container::It worked, with a USB DAC and with a sound card on the pins."
else
  cat "$WORK/try.log"
  text="$(tail -n 90 "$WORK/try.log" | cut -c1-250 | sed 's/%/%25/g' | tr -d '\r' | awk '{printf "%s%%0A", $0}')"
  echo "::warning title=First start in a container::It did not work. The image was made all the same.%0A$text"
fi
[ "$clean" = yes ] || exit 1

say "Pack"
name="dac-image-$(date -u +%Y%m%d)-$(git -C "$SOURCE" rev-parse --short=7 HEAD)"
in_image dpkg-query -W -f '${Package} ${Version} ${source:Package} ${source:Version}\n' > "$OUT/$name.packages.txt"
fstrim -v "$ROOT"  # empty blocks become zeros
let_go
for _ in $(seq 60); do [ -z "$(losetup -j "$IMAGE")" ] && break; sleep 1; done
[ -z "$(losetup -j "$IMAGE")" ] || { echo "The image is still in use" >&2; exit 1; }
xz -T0 -6 -c "$IMAGE" > "$OUT/$name.img.xz"
xz -dc -T0 "$OUT/$name.img.xz" | sha256sum > "$WORK/image.sha256"  # of what is really in the file: Imager compares it with the card
python3 -B "$HERE/make_list.py" facts --image "$OUT/$name.img.xz" --extract-size "$(stat -c %s "$IMAGE")" \
  --extract-sha256 "$(cut -d' ' -f1 "$WORK/image.sha256")" --base "$(basename "$BASE_URL")" > "$OUT/$name.json"
cat "$OUT/$name.json"
ls -l "$OUT"
