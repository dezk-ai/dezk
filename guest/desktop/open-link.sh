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
# The new tab is active in Chrome; raise Chrome only when running inside a Wayland desktop session.
if [ -n "${WAYLAND_DISPLAY:-}" ] && { [ -S "${WAYLAND_DISPLAY}" ] || [ -S "${XDG_RUNTIME_DIR:-/run/user/1000}/${WAYLAND_DISPLAY}" ]; }; then
 exec /opt/desktop/launch-or-focus.sh browser > /dev/null 2>&1
fi
exit 0
