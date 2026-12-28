#!/usr/bin/env bash
# check.sh ROOT - stops the build when something is in the image that each box must have of its own, or that is not ours to give away.
set -euo pipefail
ROOT="${1:?the folder of the image}"
bad=0
wrong() { echo "::error title=The image is not clean::$*"; bad=1; }

for path in etc/spotify-dac opt/spotify-dac var/lib/spotify-dac var/lib/spotify-dac-setup var/lib/soloist usr/local/bin/soloist etc/resolv.conf.image \
            usr/sbin/policy-rc.d var/lib/NetworkManager/secret_key var/lib/systemd/random-seed var/lib/systemd/credential.secret \
            var/lib/spotify-dac-image root/.bash_history root/.git-credentials root/.gitconfig; do
  if [ -e "$ROOT/$path" ] || [ -L "$ROOT/$path" ]; then wrong "/$path is there"; fi
done
# an empty /root/.ssh does no harm, a key in it does
found="$(find "$ROOT/etc/ssh" -name 'ssh_host_*'; find "$ROOT/root/.ssh" ! -type d 2>/dev/null || true
         find "$ROOT/etc/NetworkManager/system-connections" -type f 2>/dev/null || true
         find "$ROOT" -xdev \( -type f -o -type l \) ! -path "$ROOT/usr/local/src/spotify-dac/tests/fakebox/bin/soloist" \( -name soloist -o -name 'soloist_release*' \))"
[ -z "$found" ] || wrong "$(echo "$found" | tr '\n' ' ')"
# keys of any kind: packages like ssl-cert make one while they are installed
found="$(grep -rlIE -e '-----BEGIN ([A-Z]+ )*PRIVATE KEY-----' "$ROOT"/{etc,root,home,var/lib,usr/local,boot} 2>/dev/null || true)"
[ -z "$found" ] || wrong "a private key: $(echo "$found" | tr '\n' ' ')"
case "$(cat "$ROOT/etc/machine-id")" in ""|uninitialized) ;; *) wrong "it has a machine id" ;; esac
if grep -q '^soloist:' "$ROOT/etc/passwd"; then wrong "the user soloist is there already"; fi
if grep -q '@' "$ROOT/usr/local/src/spotify-dac/.git/config"; then wrong "the address of the project has a sign-in"; fi

# and what must be there
for path in etc/systemd/system/timers.target.wants/spotify-dac-first-start.timer usr/local/lib/spotify-dac-image/first-start \
            usr/local/lib/spotify-dac-image/box.answers boot/firmware/spotify-dac.conf boot/firmware/OPEN-ME.txt \
            usr/local/src/spotify-dac/install.sh usr/local/src/spotify-dac/dac/console.py usr/bin/mpv usr/bin/shairport-sync usr/bin/wireplumber; do
  if [ ! -e "$ROOT/$path" ] && [ ! -L "$ROOT/$path" ]; then wrong "/$path is missing"; fi
done
grep -q '^dtparam=audio=off' "$ROOT/boot/firmware/config.txt" || wrong "the boot settings are not ours"
if [ -e "$ROOT/etc/systemd/system/multi-user.target.wants/shairport-sync.service" ]; then wrong "shairport-sync starts with the box"; fi
[ "$bad" = 0 ] && echo "The image is clean."
