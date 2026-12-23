#!/bin/sh
set -eu
# Reject missing or conflicting host selection before changing session state.
boot_mode=$(/usr/bin/python3 /opt/desktop/boot_mode.py)
[ -r /opt/desktop/start-overlay.sh ] && /bin/sh /opt/desktop/start-overlay.sh
/usr/bin/mountpoint -q /run/workspace
test -d /run/workspace/home -a -d /run/workspace/profile
/usr/bin/python3 /opt/browser-home.py
mkdir -p /run/user/1000
chown 1000:1000 /run/workspace/home /run/workspace/profile /run/user/1000
chmod 700 /run/user/1000
# An internal issue, ADR 0240: trim the data drive 10 minutes after each start, then daily, so deleted data frees host space.
# /var/lib/systemd is a tmpfs, so Ubuntu's weekly fstrim.timer forgets its last run at each boot,
# and a computer that sleeps when idle seldom reaches the weekly time. A restarted session keeps the first timer.
/usr/bin/systemd-run --quiet --unit=workspace-trim --on-active=10min --on-unit-active=1d \
 --timer-property=RandomizedDelaySec=2min /usr/sbin/fstrim /run/workspace || true
# Chrome reserves a large sparse V8 code range that exceeds the guest's
# zero-swap heuristic commit limit without consuming that much physical RAM.
printf '1\n' > /proc/sys/vm/overcommit_memory
ip link set eth0 up
ip addr add 10.77.0.2/24 dev eth0
# Only the host hostname gateway owns this synthetic destination range.
# This route grants no uplink; the host still checks policy and window expiry.
ip route add 198.18.0.0/15 via 10.77.0.1 dev eth0
ip -6 addr add fd77::2/64 dev eth0
printf 'nameserver 10.77.0.53\n' > /run/desktop-resolv.conf
mount --bind /run/desktop-resolv.conf /etc/resolv.conf
if [ "$boot_mode" = automated ]; then
 # A bot generation: the desktop compositor and display relay start so the
 # owner can watch the bot's screen and visible browser. The guest-local
 # controller starts the shared browser; host window admission gates tools.
 exec setpriv --reuid=1000 --regid=1000 --clear-groups env HOME=/run/workspace/home XDG_RUNTIME_DIR=/run/user/1000 WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 BOT_SESSION=1 /usr/bin/dbus-run-session /opt/desktop-cursor/bin/labwc --config-dir /opt/desktop/labwc
fi
exec setpriv --reuid=1000 --regid=1000 --clear-groups env HOME=/run/workspace/home XDG_RUNTIME_DIR=/run/user/1000 WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 /usr/bin/dbus-run-session /opt/desktop-cursor/bin/labwc --config-dir /opt/desktop/labwc
