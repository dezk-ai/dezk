#!/bin/sh
set -eu
case "${1:-}" in
 browser)
  # The window of the image's Chromium, or of the configured overlay browser.
  match='app_id:chromium-browser (/run/workspace/profile)'
  [ -r /opt/desktop/browser-env.sh ] && . /opt/desktop/browser-env.sh
  match=${browser_app_id:-$match}
  shift
  # The session controller owns Chrome and its profile. Reopen through that
  # controller if the member closed the last window.
  if ! wlrctl toplevel find "$match"; then
   /usr/bin/python3 /opt/browser-relay.py --open-window
  fi
  attempt=0
  while ! wlrctl toplevel find "$match"; do
   attempt=$((attempt + 1))
   [ "$attempt" -lt 75 ] || exit 1
   sleep .2
  done
  exec wlrctl toplevel focus "$match"
  ;;
 files)
  match='app_id:pcmanfm'
  shift
  set -- pcmanfm /run/workspace/home
  ;;
 terminal)
  match='app_id:AgentTerminal'
  shift
  # A double-click selects a whole link, and the end of a selection that is one link opens it in
  # the computer's browser. A multi-click (2) translation stopped all mouse selection.
  # Programs in the terminal open links there through BROWSER or xdg-open; /usr/bin/xdg-open is open-link.sh too.
  mkdir -p /run/user/1000/link-bin
  ln -sf /opt/desktop/open-link.sh /run/user/1000/link-bin/xdg-open
  export BROWSER=/opt/desktop/open-link.sh PATH="/run/user/1000/link-bin:$PATH"
  set -- xterm -name AgentTerminal -class AgentTerminal \
   -xrm 'AgentTerminal*charClass: 33:48,35-38:48,42-47:48,58-59:48,61:48,63-64:48,95:48,126:48' \
   -xrm 'AgentTerminal*VT100.translations: #override <Btn1Up>: select-end(SELECT, CUT_BUFFER0) exec-formatted("/opt/desktop/open-link.sh %s", PRIMARY)'
  ;;
 *)
  exit 64
  ;;
esac
if wlrctl toplevel find "$match"; then
 exec wlrctl toplevel focus "$match"
fi
# Fuzzel uses a closed XDG directory to limit its M2 application list, but
# selected applications need the ordinary guest data directories at runtime.
unset XDG_DATA_HOME XDG_DATA_DIRS
exec "$@"
