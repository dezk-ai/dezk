#!/bin/sh
# Open a link from the terminal or a program in a new tab of the computer's shared Chrome.
# It is also the terminal's xdg-open and BROWSER. The browser relay checks the link
# again and opens only http and https URLs; other selections and targets open nothing.
set -u
[ "$#" -eq 1 ] || exit 1
case "$1" in
 http://*|https://*) ;;
 *) exit 3 ;;
esac
/usr/bin/python3 /opt/browser-relay.py --open-url "$1" > /dev/null 2>&1 || exit 4
# The new tab is active in Chrome; raise Chrome only when libwayland can reach the display socket.
case "${WAYLAND_DISPLAY:-}" in
 /*) _wayland_sock="$WAYLAND_DISPLAY" ;;
 ?*) _wayland_sock="${XDG_RUNTIME_DIR:+${XDG_RUNTIME_DIR}/${WAYLAND_DISPLAY}}" ;;
 *) _wayland_sock="" ;;
esac
if [ -n "$_wayland_sock" ] && [ -S "$_wayland_sock" ]; then
 exec /opt/desktop/launch-or-focus.sh browser > /dev/null 2>&1
fi
exit 0
