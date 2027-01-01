#!/bin/bash
# The console on a Mac: install (or update) its two per-user LaunchAgents, the service's and the Bot's, so
# that both start at every login. Run as yourself, not with sudo, from a logged-in desktop session, after
# `console_desktop.py setup` (console/DESKTOP.md):
#   deploy/console-desktop/install-agents.sh              install, or update and restart both
#   deploy/console-desktop/install-agents.sh --uninstall  stop both and remove their plists (the data stays)
# Written for the /bin/bash macOS ships (3.2) and BSD tools, as deploy/macos/install-agent.sh.
# WAND_CONSOLE_HOME=DIR  the console's instance directory (default ~/Library/Application Support/coding-wand-console)
# WAND_MACOS_DRY_RUN=1   print the two rendered plists and stop: no check, no launchctl, no ~/Library.
# (Both are still read under their old names, ZCB_….)
set -euo pipefail
shopt -u patsub_replacement 2>/dev/null || true   # bash >= 5.2: keep `&` literal in ${var//pat/rep}

PREFIX=io.github.berider.coding-wand-console
PREFIX_BEFORE=io.github.berider.zcb-console
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
TEMPLATE="$HERE/coding-wand-console.plist.in"
PROGRAM="$HERE/console_desktop.py"
PYTHON="$REPO/.venv/bin/python"
DRY_RUN="${WAND_MACOS_DRY_RUN:-${ZCB_MACOS_DRY_RUN:-}}"
AGENTS_DIR="$HOME/Library/LaunchAgents"
# A console from before the rename keeps its directory and its agents' names: they are updated or removed
# under those, never doubled (console_desktop.py default_instance).
INSTANCE="$HOME/Library/Application Support/coding-wand-console"
if [ -d "$HOME/Library/Application Support/zcb-console" ]; then INSTANCE="$HOME/Library/Application Support/zcb-console"; fi
INSTANCE="${WAND_CONSOLE_HOME:-${ZCB_CONSOLE_HOME:-$INSTANCE}}"
if [ -e "$AGENTS_DIR/$PREFIX_BEFORE-service.plist" ] || [ -e "$AGENTS_DIR/$PREFIX_BEFORE-bot.plist" ]; then
    if [ -e "$AGENTS_DIR/$PREFIX-service.plist" ] || [ -e "$AGENTS_DIR/$PREFIX-bot.plist" ]; then
        echo "agents under both names, $PREFIX_BEFORE-… and $PREFIX-…, are in $AGENTS_DIR: take the ones that are not used away (launchctl bootout gui/$(id -u)/LABEL, then the file), then run $0 again; nothing was changed" >&2
        exit 1
    fi
    PREFIX="$PREFIX_BEFORE"
fi
LOGS="$INSTANCE/logs"
PARTS="service bot"

uninstall=""
if [ $# -gt 0 ]; then
    if [ $# -ne 1 ] || [ "$1" != "--uninstall" ]; then
        echo "usage: $0 [--uninstall]" >&2
        exit 1
    fi
    uninstall=1
fi
if [ "$(id -u)" -eq 0 ]; then
    echo "run this as yourself, not as root or with sudo" >&2
    exit 1
fi
case "$HOME" in
    /*) ;;
    *) echo "HOME is not an absolute path: $HOME" >&2; exit 1 ;;
esac
case "$INSTANCE" in
    /*) ;;
    *) echo "WAND_CONSOLE_HOME is not an absolute path: $INSTANCE" >&2; exit 1 ;;
esac
DOMAIN="gui/$(id -u)"

# Wait until launchd no longer has the job: the Bot's supervisor may take up to its ExitTimeOut to stop.
wait_gone() {   # wait_gone SERVICE
    tries=0
    while launchctl print "$1" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -gt 200 ]; then
            echo "$1 is still loaded after 200 s; see: launchctl print $1" >&2
            return 1
        fi
        sleep 1
    done
}

if [ -n "$uninstall" ]; then
    for part in $PARTS; do
        plist="$AGENTS_DIR/$PREFIX-$part.plist"
        if [ -n "$DRY_RUN" ]; then
            echo "would run: launchctl bootout $DOMAIN/$PREFIX-$part; rm -f $plist"
            continue
        fi
        launchctl bootout "$DOMAIN/$PREFIX-$part" 2>/dev/null || true
        wait_gone "$DOMAIN/$PREFIX-$part" || true
        rm -f "$plist"
        echo "removed $plist"
    done
    echo "The console's data ($INSTANCE) is left as it was."
    exit 0
fi

if [ -z "$DRY_RUN" ]; then
    if [ ! -x "$PYTHON" ]; then
        echo "no virtual environment at $REPO/.venv (in $REPO: uv venv .venv && uv pip install -e .)" >&2
        exit 1
    fi
    # Exit 1 is "not set up" (status says how); 0 and 3 are a console that is there, running or not.
    code=0
    "$PYTHON" "$PROGRAM" --instance "$INSTANCE" status >/dev/null 2>&1 || code=$?
    if [ "$code" -ne 0 ] && [ "$code" -ne 3 ]; then
        echo "no console at $INSTANCE: run $PROGRAM setup first (console/DESKTOP.md)" >&2
        exit 1
    fi
fi

# launchd gives an agent a short system PATH: the plist carries one, built as deploy/macos/install-agent.sh
# builds the Bot's (the directories where claude, codex, agy, uv and git are found now, then the usual ones).
path=""
add_dir() {
    case "$1" in
        /*) ;;
        *) return 0 ;;
    esac
    case "$1" in
        *:*) return 0 ;;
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

amp='&amp;'; lt='&lt;'; gt='&gt;'
xml_escape() {
    escaped=$1
    escaped=${escaped//\&/$amp}
    escaped=${escaped//\</$lt}
    escaped=${escaped//\>/$gt}
    printf '%s' "$escaped"
}
render() {   # render PART
    label="$PREFIX-$1"
    if [ "$1" = bot ]; then timeout=180; else timeout=50; fi
    python_xml="$(xml_escape "$PYTHON")"; program_xml="$(xml_escape "$PROGRAM")"
    instance_xml="$(xml_escape "$INSTANCE")"; repo_xml="$(xml_escape "$REPO")"
    path_xml="$(xml_escape "$path")"; logs_xml="$(xml_escape "$LOGS")"
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line//@LABEL@/$label}"
        line="${line//@PART@/$1}"
        line="${line//@PYTHON@/$python_xml}"
        line="${line//@PROGRAM@/$program_xml}"
        line="${line//@INSTANCE@/$instance_xml}"
        line="${line//@REPO@/$repo_xml}"
        line="${line//@PATH@/$path_xml}"
        line="${line//@LOGS@/$logs_xml}"
        line="${line//@EXIT_TIMEOUT@/$timeout}"
        printf '%s\n' "$line"
    done < "$TEMPLATE"
}

if [ -n "$DRY_RUN" ]; then
    for part in $PARTS; do
        echo "==> $PREFIX-$part.plist"
        render "$part"
    done
    exit 0
fi

mkdir -p "$AGENTS_DIR" "$LOGS"
# A console started by hand (`console_desktop.py start`) is stopped first: the agents' supervisors would
# find it running and end at once.
"$PYTHON" "$PROGRAM" --instance "$INSTANCE" stop || true
for part in $PARTS; do
    plist="$AGENTS_DIR/$PREFIX-$part.plist"
    rendered="$plist.new.$$"
    render "$part" > "$rendered"
    if command -v plutil >/dev/null 2>&1 && ! plutil -lint -s "$rendered"; then
        rm -f "$rendered"
        echo "the rendered plist is not valid (above); nothing was installed or changed for the $part" >&2
        exit 1
    fi
    launchctl bootout "$DOMAIN/$PREFIX-$part" 2>/dev/null || true
    wait_gone "$DOMAIN/$PREFIX-$part"
    mv -f "$rendered" "$plist"
    if ! launchctl bootstrap "$DOMAIN" "$plist"; then
        echo "launchctl bootstrap failed for the $part; it needs a logged-in desktop session of this user" >&2
        exit 1
    fi
done

cat <<EOF
Installed $AGENTS_DIR/$PREFIX-service.plist and $PREFIX-bot.plist; both start now and at every login.
  status:   $PYTHON $PROGRAM status
  logs:     $LOGS
  stop:     $PYTHON $PROGRAM stop     (until the next login; or: launchctl bootout $DOMAIN/$PREFIX-bot, …-service)
  restart:  launchctl kickstart -k $DOMAIN/$PREFIX-service   (and …-bot)
  remove:   $0 --uninstall
EOF
