#!/usr/bin/env bash
# Install or update the system unit of Wand's Bot. Run as root (sudo) from the repository:
#   sudo deploy/install.sh [--user NAME]
# The unit is rendered from deploy/coding-wand.service for the given user (default: the
# user who ran sudo), this repository and that user's config.env; the writable paths are the
# user's home, the repository and every workspace root named in config.env. `check` must pass
# as that user first. Paths must not contain spaces, commas or colons (the unit's path list is
# space separated).
set -euo pipefail
shopt -u patsub_replacement 2>/dev/null || true   # keep `&` literal in ${var//pat/rep}

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"
UNIT_DIR=/etc/systemd/system
UNIT=coding-wand.service
RUN_USER="${SUDO_USER:-}"
if [[ $# -gt 0 ]]; then
    if [[ $# -ne 2 || "$1" != "--user" || -z "$2" ]]; then
        echo "usage: sudo $0 [--user NAME]" >&2
        exit 1
    fi
    RUN_USER="$2"
fi

if [[ $EUID -ne 0 ]]; then
    echo "Run this as root: sudo $0" >&2
    exit 1
fi
if [[ -z "$RUN_USER" || "$RUN_USER" == "root" ]]; then
    echo "Say which user runs the Bot (not root): sudo $0 --user NAME" >&2
    exit 1
fi
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6 || true)"
if [[ -z "$RUN_HOME" ]]; then
    echo "no such user: $RUN_USER" >&2
    exit 1
fi
RUN_GROUP="$(id -gn "$RUN_USER")"
# The Bot's directory, where the Bot itself looks for it (config.own_directory).
CONFIG="$RUN_HOME/.config/coding-wand/config.env"
if [[ ! -f "$CONFIG" ]]; then
    echo "There's no $CONFIG. Copy deploy/config.env.example there and fill it in first." >&2
    exit 1
fi
if [[ ! -x "$REPO/.venv/bin/python" ]]; then
    echo "There's no virtual environment at $REPO/.venv. Make it in $REPO: uv venv .venv && uv pip install -e ." >&2
    exit 1
fi

# Workspace roots from config.env: KEY=VALUE, optional `export`, optional quotes, commas or
# colons between several paths. The new name, WAND_…, wins over the old one, ZCB_…, as it does in the Bot.
roots_line=""
for prefix in WAND ZCB; do
    roots_line="$(grep -E "^[[:space:]]*(export[[:space:]]+)?${prefix}_WORKSPACE_ROOTS=" "$CONFIG" | tail -1 || true)"
    [[ -z "$roots_line" ]] || break
done
roots_line="${roots_line%$'\r'}"   # a config.env saved with CRLF line endings
roots="${roots_line#*=}"
roots="${roots%\"}"; roots="${roots#\"}"; roots="${roots%\'}"; roots="${roots#\'}"
roots="${roots//,/ }"; roots="${roots//:/ }"
if [[ -z "${roots// /}" ]]; then
    echo "warning: $CONFIG doesn't set WAND_WORKSPACE_ROOTS. Only the home directory and the repository will be writable." >&2
    roots=""
fi
RW_PATHS="$RUN_HOME $REPO /tmp /var/tmp"
for path in $RW_PATHS $roots; do
    if [[ "$path" != /* ]]; then
        echo "Not an absolute path: $path. Check WAND_WORKSPACE_ROOTS in $CONFIG." >&2
        exit 1
    fi
done
# A workspace root that does not exist (yet) must not stop the unit from starting: `-` makes
# systemd skip it instead of failing with a namespace error.
for path in $roots; do
    RW_PATHS="$RW_PATHS -$path"
done
# The PATH the unit gives the Bot (and every command its agents run); the login shell's PATH
# is not there, so `check` below runs with this one too.
SERVICE_PATH="$RUN_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

# The configuration must pass `check` as the service's user, with the service's PATH, before the
# unit is enabled. Otherwise the Bot would exit with 2 and be started again every 10 seconds.
if ! runuser -u "$RUN_USER" -- env -i HOME="$RUN_HOME" USER="$RUN_USER" LOGNAME="$RUN_USER" \
        PATH="$SERVICE_PATH" PYTHONPATH="$REPO/src" \
        "$REPO/.venv/bin/python" -m coding_wand --env-file "$CONFIG" check; then
    echo "The check failed (see above). Fix $CONFIG, then run $0 again. The unit wasn't installed or changed." >&2
    exit 1
fi

rendered="$(mktemp)"
while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line//@USER@/$RUN_USER}"
    line="${line//@HOME@/$RUN_HOME}"
    line="${line//@GROUP@/$RUN_GROUP}"
    line="${line//@REPO@/$REPO}"
    line="${line//@CONFIG@/$CONFIG}"
    line="${line//@UNIT@/$UNIT}"
    line="${line//@RWPATHS@/$RW_PATHS}"
    printf '%s\n' "$line"
done < "$HERE/coding-wand.service" > "$rendered"
install -m 0644 "$rendered" "$UNIT_DIR/$UNIT"
rm -f "$rendered"
systemctl daemon-reload
systemctl enable --now "$UNIT"
systemctl restart "$UNIT"
sleep 3
systemctl --no-pager --lines=5 status "$UNIT" || true
