#!/bin/sh
set -eu
# labwc is ready before it runs this script. Start the shared browser while
# the panel and display relay start, instead of waiting for the panel first.
/usr/bin/python3 /opt/browser-relay.py --controller > /run/user/1000/browser-controller.log 2>&1 &
controller=$!
cleanup() {
 kill "$controller" 2>/dev/null || :
 wait "$controller" 2>/dev/null || :
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
sfwbar -f /opt/desktop/sfwbar.config > /run/user/1000/sfwbar.log 2>&1 &
panel=$!
sleep .2
kill -0 "$panel"
# Interactive capture uses ext-image-copy-capture without cursor pixels.
# Automated sessions retain the cursor-inclusive capture path.
if [ "${BOT_SESSION:-}" = 1 ]; then
 /usr/bin/wayvnc --unix-socket --max-fps=20 -S /run/user/1000/wayvnc-main.ctl --render-cursor /run/user/1000/desktop.vnc > /run/user/1000/wayvnc.log 2>&1 &
else
 /opt/desktop-cursor/bin/wayvnc --unix-socket --max-fps=20 -S /run/user/1000/wayvnc-main.ctl /run/user/1000/desktop.vnc > /run/user/1000/wayvnc.log 2>&1 &
fi
if [ "${BOT_SESSION:-}" = 1 ]; then
 # The bot's screen: Hermes's console, tailed from the worker's output file.
 # The display relay serves the owner's view-only watch. One visible Chrome
 # controller owns the profile and debugging pipe for both control modes.
 # 42 rows: 46 overran the 1024x768 display under the title bar, so the newest
 # console lines were below the screen edge and the log seemed not to scroll.
 xterm -title 'Hermes' -geometry 128x42+0+0 -fa Monospace -fs 10 -bg black -fg white \
  -e sh -c 'printf "Hermes worker console\n"; tail -n 200 -F /run/hermes-console.log' > /run/user/1000/hermes-console.log 2>&1 &
 /usr/bin/python3 /opt/desktop/relay.py > /run/user/1000/relay.log 2>&1 &
 # ADR 0138: inbound app requests from the host edge, in either session.
 /usr/bin/python3 /opt/desktop/app_relay.py > /run/user/1000/app-relay.log 2>&1 &
 exec /usr/bin/python3 /opt/browser-relay.py --proxy
fi
/usr/bin/python3 /opt/browser-relay.py --proxy &
for application in $(/usr/bin/python3 /opt/desktop/session_state.py restore); do
 /opt/desktop/launch-or-focus.sh "$application" > "/run/user/1000/restore-$application.log" 2>&1 &
done
/usr/bin/python3 /opt/desktop/session_state.py watch > /run/user/1000/session-state.log 2>&1 &
/usr/bin/python3 /opt/desktop/app_relay.py > /run/user/1000/app-relay.log 2>&1 &
exec /usr/bin/python3 /opt/desktop/relay.py
