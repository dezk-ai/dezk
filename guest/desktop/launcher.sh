#!/bin/sh
set -eu
exec env XDG_DATA_HOME=/opt/desktop/empty-xdg XDG_DATA_DIRS=/opt/desktop/xdg fuzzel --config=/opt/desktop/fuzzel.ini
