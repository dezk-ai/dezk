#!/bin/sh
# Host fencing can interrupt Chrome; hide its restart prompt without rewriting
# the persistent profile or claiming that the previous shutdown was clean.
/usr/bin/python3 /opt/browser-downloads.py verify || exit 1
# Debian's Chromium of the image, or the configured overlay browser.
browser=/usr/lib/chromium/chromium
[ -r /opt/desktop/browser-env.sh ] && . /opt/desktop/browser-env.sh
exec /usr/bin/python3 /opt/desktop/browser_ready.py "$browser" --ozone-platform=x11 --change-stack-guard-on-fork=disable --class=agent-browser --user-data-dir=/run/workspace/profile --no-first-run --hide-crash-restore-bubble --no-default-browser-check --disable-background-networking --disable-component-update --disable-sync --password-store=basic --disk-cache-size=1048576 --no-proxy-server --disable-gpu about:blank
