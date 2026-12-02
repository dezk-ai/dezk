#!/bin/sh
set -eu
mkdir -p /run/workspace
mount /dev/vdb /run/workspace
chown 1000:1000 /run/workspace
# The member's home and runtime directory, as the desktop session has them.
/usr/bin/python3 /opt/browser-home.py --standalone
# Keep the relay available to report a refusal without starting Chrome.
/usr/bin/python3 /opt/browser-downloads.py prepare || echo "Browser download storage unavailable." >&2
mkdir -p /run/user/1000
# -h: a link the guest user left in the workspace is never followed as root.
chown -h 1000:1000 /run/user/1000
chmod 700 /run/user/1000
ip link set eth0 up
ip addr add 10.77.0.2/24 dev eth0
ip -6 addr add fd77::2/64 dev eth0
printf 'nameserver 10.77.0.53\n' > /run/browser-resolv.conf
mount --bind /run/browser-resolv.conf /etc/resolv.conf
# A closed environment: nothing from root's environment reaches the relay.
exec setpriv --reuid=1000 --regid=1000 --clear-groups env -i PATH=/usr/bin:/bin HOME=/run/workspace/home XDG_RUNTIME_DIR=/run/user/1000 LANG=C.UTF-8 /usr/bin/python3 /opt/browser-relay.py
