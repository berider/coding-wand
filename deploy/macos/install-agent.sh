#!/bin/bash
# Install or update Wand's Bot as a per-user LaunchAgent on macOS. Run as yourself, not
# with sudo, from a logged-in desktop session:
#   deploy/macos/install-agent.sh              install, or update and restart
#   deploy/macos/install-agent.sh --uninstall  stop it and remove the agent's plist
# The plist is rendered from deploy/macos/coding-wand.plist with this repository, your home
# and a PATH found now. `check` must pass with that PATH and an empty environment first.
# Written for the /bin/bash macOS ships (3.2) and BSD tools: no bash 4 features, no GNU options.
# WAND_MACOS_REPO=DIR  use DIR as the repository instead of the one this script is in.
# WAND_MACOS_DRY_RUN=1 print the rendered plist and stop: no check, no launchctl, no ~/Library.
# (Their old names, ZCB_…, still work.)
set -euo pipefail
shopt -u patsub_replacement 2>/dev/null || true   # bash >= 5.2: keep `&` literal in ${var//pat/rep}

LABEL=io.github.berider.coding-wand
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${WAND_MACOS_REPO:-${ZCB_MACOS_REPO:-$(cd "$HERE/../.." && pwd)}}"
TEMPLATE="$HERE/coding-wand.plist"
DRY_RUN="${WAND_MACOS_DRY_RUN:-${ZCB_MACOS_DRY_RUN:-}}"
AGENTS_DIR="$HOME/Library/LaunchAgents"
AGENT_PLIST="$AGENTS_DIR/$LABEL.plist"
# Its directories, where the Bot itself looks for them (config.own_directory).
own_dir() {   # own_dir PARENT
    printf '%s' "$1/coding-wand"
}
LOG_DIR="$(own_dir "$HOME/Library/Logs")"
CONFIG="$(own_dir "$HOME/.config")/config.env"

uninstall=""
if [ $# -gt 0 ]; then
    if [ $# -ne 1 ] || [ "$1" != "--uninstall" ]; then
        echo "usage: $0 [--uninstall]" >&2
        exit 1
    fi
    uninstall=1
fi
if [ "$(id -u)" -eq 0 ]; then
    echo "Run this as the user the Bot runs as, not as root and not with sudo." >&2
    exit 1
fi
case "$HOME" in
    /*) ;;
    *) echo "HOME isn't an absolute path: $HOME" >&2; exit 1 ;;
esac
UID_NOW="$(id -u)"
DOMAIN="gui/$UID_NOW"
SERVICE="$DOMAIN/$LABEL"

# Wait until launchd no longer has the job: the Bot may take up to ExitTimeOut (150 s) to stop.
wait_gone() {
    tries=0
    while launchctl print "$SERVICE" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -gt 160 ]; then
            echo "$LABEL is still loaded after 160 seconds. To see its state: launchctl print $SERVICE" >&2
            return 1
        fi
        sleep 1
    done
}

if [ -n "$uninstall" ]; then
    if [ -n "$DRY_RUN" ]; then
        echo "would run: launchctl bootout $SERVICE; rm -f $AGENT_PLIST"
        exit 0
    fi
    launchctl bootout "$SERVICE" 2>/dev/null || true
    wait_gone || true
    rm -f "$AGENT_PLIST"
    echo "Removed $AGENT_PLIST. The logs in $LOG_DIR and the Bot's configuration and data weren't touched."
    exit 0
fi

if [ ! -f "$CONFIG" ]; then
    echo "There's no $CONFIG. Copy deploy/config.env.example there and fill it in first." >&2
    exit 1
fi
if [ ! -x "$REPO/.venv/bin/python" ]; then
    echo "There's no virtual environment at $REPO/.venv. Make it in $REPO: uv venv .venv && uv pip install -e ." >&2
    exit 1
fi

# launchd gives an agent a short system PATH, not the one your shell builds (launchd.plist(5)
# names no default beyond _PATH_STDPATH). So the plist brings its own: first the directories where
# claude, codex, agy, uv and git are now, then the usual places (~/.local/bin, where the CLI installers
# put them, Homebrew on Apple silicon and on Intel, the system's).
path=""
add_dir() {
    case "$1" in
        /*) ;;
        *) return 0 ;;   # an alias or a function, not a file
    esac
    case "$1" in
        *:*) return 0 ;;   # cannot be one entry of PATH
    esac
    case ":$path:" in
        *":$1:"*) ;;
        *) if [ -z "$path" ]; then path="$1"; else path="$path:$1"; fi ;;
    esac
}
for cmd in claude codex agy uv git; do
    found="$(command -v "$cmd" 2>/dev/null || true)"
    case "$found" in
        /*) add_dir "$(dirname "$found")" ;;
    esac
done
for dir in "$HOME/.local/bin" /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do
    add_dir "$dir"
done

if [ -z "$DRY_RUN" ]; then
    # The agent's PATH and nothing else from this shell. A configuration error shows here, and not later
    # as a restart every 10 seconds.
    if ! env -i HOME="$HOME" PATH="$path" PYTHONPATH="$REPO/src" PYTHONUTF8=1 \
            "$REPO/.venv/bin/python" -m coding_wand --env-file "$CONFIG" check; then
        echo "The check failed (see above). Fix $CONFIG, then run $0 again. The agent wasn't installed or changed." >&2
        exit 1
    fi
fi

# The values go into XML text.
amp='&amp;'; lt='&lt;'; gt='&gt;'
xml_escape() {
    escaped=$1
    escaped=${escaped//\&/$amp}
    escaped=${escaped//\</$lt}
    escaped=${escaped//\>/$gt}
    printf '%s' "$escaped"
}
repo_xml="$(xml_escape "$REPO")"
home_xml="$(xml_escape "$HOME")"
path_xml="$(xml_escape "$path")"
config_xml="$(xml_escape "$CONFIG")"
logs_xml="$(xml_escape "$LOG_DIR")"
render() {
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line//@REPO@/$repo_xml}"
        line="${line//@HOME@/$home_xml}"
        line="${line//@PATH@/$path_xml}"
        line="${line//@LABEL@/$LABEL}"
        line="${line//@CONFIG@/$config_xml}"
        line="${line//@LOGS@/$logs_xml}"
        printf '%s\n' "$line"
    done < "$TEMPLATE"
}

if [ -n "$DRY_RUN" ]; then
    render
    exit 0
fi

mkdir -p "$AGENTS_DIR" "$LOG_DIR"
rendered="$AGENT_PLIST.new.$$"
render > "$rendered"
if command -v plutil >/dev/null 2>&1 && ! plutil -lint -s "$rendered"; then
    rm -f "$rendered"
    echo "The rendered plist isn't valid (see above). The agent wasn't installed or changed." >&2
    exit 1
fi
# A job already loaded keeps its old definition until it is booted out.
launchctl bootout "$SERVICE" 2>/dev/null || true
wait_gone
mv -f "$rendered" "$AGENT_PLIST"
if ! launchctl bootstrap "$DOMAIN" "$AGENT_PLIST"; then
    echo "launchctl bootstrap failed. It needs a logged-in desktop session of this user." >&2
    exit 1
fi

cat <<EOF
Installed $AGENT_PLIST. The Bot starts now and at every login.
  status:   launchctl print $SERVICE
  log:      $LOG_DIR/bot.log   (start-up errors: $LOG_DIR/launchd.log)
  stop:     launchctl bootout $SERVICE
  restart:  launchctl kickstart -k $SERVICE
  start again after a stop: launchctl bootstrap $DOMAIN $AGENT_PLIST   (or run this script)
EOF
