#!/bin/sh
set -eu
attempt=0
until mountpoint -q /run/workspace; do
 attempt=$((attempt + 1))
 if [ "$attempt" -ge 300 ]; then
  exit 1
 fi
 sleep .1
done
install -d -m 0700 -o 1000 -g 1000 /run/workspace/hermes
# ADR 0157 item 3: the host puts agent_platform.packages=off on the kernel
# command line for a generation whose owner's company profile restricts. Only
# that host-set line is read, never workspace storage. Any package argument,
# or an unreadable line, turns the durable target off. The target is a
# convenience, not a control; host egress still decides what can be fetched.
packages=on
cmdline=$(cat /proc/cmdline 2>/dev/null) || cmdline=agent_platform.packages=unreadable
set -f
for argument in $cmdline; do
 case "$argument" in
  agent_platform.packages*) packages=off ;;
 esac
done
set +f
pythonpath=/opt/agent-platform:/opt/hermes-agent:/opt/hermes-runtime/site-packages
packagebin=
set --
if [ "$packages" = on ]; then
 # ADR 0090: the worker runs from the image's virtual environment, whose
 # interpreter has pip, and Hermes installs into the workspace's own durable
 # directory rather than the image or the pinned runtime. The environment's bin
 # directory leads PATH, so the agent's own `pip install` reaches the store too
 # and a later turn imports it.
 # ADR 0231: one folder per Python version, because compiled packages built for
 # one version do not load on another. Python 3.12 keeps the original name; the
 # folder of an earlier version stays on the disk but is not imported.
 version=$(/opt/hermes-venv/bin/python -c 'import sys; print("%d.%d" % sys.version_info[:2])')
 if [ "$version" = 3.12 ]; then
  target=/run/workspace/hermes/site-packages
 else
  target=/run/workspace/hermes/site-packages-$version
 fi
 # The agent's own `pip install` uses a prefix, whose bin folder holds the commands of
 # every package. With PIP_TARGET, pip kept the first package's bin folder and dropped the
 # commands of each later package. Hermes's own installs and earlier packages stay in the
 # target folder, which stays importable. Both folders come after the sealed runtime, and
 # both bin folders are last in PATH, so a package cannot replace a command of the image.
 prefix=/run/workspace/hermes/packages-$version
 install -d -m 0700 -o 1000 -g 1000 "$target" "$prefix"
 set -- HERMES_LAZY_INSTALL_TARGET="$target" PIP_PREFIX="$prefix"
 pythonpath="$pythonpath:$prefix/lib/python$version/site-packages:$target"
 # The image has node and corepack but no npm. These npm and npx commands run the
 # image's corepack, which fetches the npm version it pins by hash (10.2.5, which supports
 # this node) once into the durable folder. They are in /run, a tmpfs, so a generation with
 # packages off has no npm. `npm install -g` uses its own durable prefix, last in PATH.
 npmbin=/run/agent-platform/npm-bin
 npmprefix=/run/workspace/hermes/npm
 install -d -m 0755 /run/agent-platform "$npmbin"
 install -d -m 0700 -o 1000 -g 1000 "$npmprefix" /run/workspace/hermes/corepack
 for command in npm npx; do
  printf '#!/bin/sh\nexec /usr/bin/node /usr/share/nodejs/corepack/dist/%s.js "$@"\n' "$command" > "$npmbin/$command"
  chmod 0755 "$npmbin/$command"
 done
 set -- "$@" COREPACK_HOME=/run/workspace/hermes/corepack COREPACK_DEFAULT_TO_LATEST=0 \
  COREPACK_ENABLE_DOWNLOAD_PROMPT=0 COREPACK_ENABLE_STRICT=0 NPM_CONFIG_PREFIX="$npmprefix" \
  NPM_CONFIG_UPDATE_NOTIFIER=false
 packagebin=":$npmbin:$prefix/bin:$target/bin:$npmprefix/bin"
fi
# A process started without PYTHONPATH, such as the server that an MCP client starts with
# its default environment, imports the same folders from this file. It comes after the image's
# own packages. The overlay keeps it across boots, so a generation with packages off removes it.
pth=/opt/hermes-venv/lib/python$(/opt/hermes-venv/bin/python -c 'import sys; print("%d.%d" % sys.version_info[:2])')/site-packages/zz-workspace-packages.pth
if [ "$packages" = on ]; then
 printf '%s\n' "$prefix/lib/python$version/site-packages" "$target" > "$pth"
 chmod 0644 "$pth"
else
 rm -f "$pth"
fi
if [ -r /opt/agent-platform/guest/hermes/start-overlay.sh ]; then
 . /opt/agent-platform/guest/hermes/start-overlay.sh
fi
exec /usr/bin/python3 /opt/agent-platform/guest/hermes/console_launcher.py setpriv --reuid=1000 --regid=1000 --clear-groups env \
 HOME=/run/workspace/home \
 HERMES_HOME=/run/workspace/hermes \
 HERMES_DISABLE_LAZY_INSTALLS=1 \
 "$@" \
 PATH="/opt/hermes-venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin$packagebin" \
 NODE_PATH=/opt/agent-platform/docx-runtime/node_modules \
 PIP_DISABLE_PIP_VERSION_CHECK=1 \
 UV_EXCLUDE_NEWER='14 days' \
 PYTHONUNBUFFERED=1 \
 TERMINAL_ENV=local \
 PYTHONPATH="$pythonpath" \
 /opt/hermes-venv/bin/python -m guest.hermes.worker
