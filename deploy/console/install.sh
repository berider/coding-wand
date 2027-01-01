#!/bin/bash
# Wand's console: install it on your server, or bring an installed one to another version.
# The first time, run it from a checkout of the repository. After that, it's run from root's own copy of the
# installed version (release.sh beside this file does that, for the page and for `console-admin install`).
# docs/CONSOLE.md says what the console is and how to install and use it.
# Of this file as it lies there, root runs only the first lines. They fetch this directory of the version you
# name, checked against its hash, into a directory of root's own, and the install.sh in there does the rest.
#
#   sudo bash deploy/console/install.sh --host NAME               everything, the nginx site last
#   sudo bash deploy/console/install.sh --host NAME --no-site     everything but the certificate and the nginx
#                                                                 site: the console answers on this machine only
#   sudo bash deploy/console/install.sh --host NAME --site-only   only the certificate and the nginx site
#        bash deploy/console/install.sh --host NAME --check       change nothing: run every check, list the steps
#        bash deploy/console/install.sh --host NAME --render DIR  change nothing: write into DIR the units, the
#                                                                 site, the rule and the Bot's settings as they
#                                                                 would be installed
#   --host NAME            the console's host name (console.example.org). Its DNS record must point here
#   --only-bot             make the console's Bot this user's only Bot on this machine, when the existing one is
#                          stopped for good. It then takes over that Bot's unit watcher and its number of turns at
#                          once. Without this word the console's Bot is a trial beside the existing one: it
#                          watches no units and runs two turns at once. Each run sets what its own words say, so
#                          once the console's Bot is the only one, give this word every time. Refused while the
#                          existing Bot runs
#   --machines             let Bots on other machines in (docs/CONSOLE.md, "Another computer in the same
#                          page"): the service gets a third port with its own rule, and the nginx site gets
#                          /api/v1/. This word is recorded like the others. A run without it closes that way in
#                          again, so give it every time (with --site-only too)
#   --no-bot               the console alone, with no Bot and no CLI on this machine: every Bot joins from another
#                          one. The installer then asks for, reads, installs and starts nothing of a Bot here, and
#                          it lets Bots on other machines in (this word includes --machines). It's recorded like
#                          the others, so give it every time (with --site-only too). You can't turn one kind of
#                          installation into the other: this word is refused where the console has a Bot, and
#                          needed where it was installed with it. It doesn't go with the words that are about a Bot
#                          here (--only-bot, --bot-user, --bot-config, --workspace-root, --venv). git runs as the
#                          owner of the repository, or as nobody if the repository is root's (it must then lie
#                          where every user can read it, not under /root)
#   --bot-user USER        who runs the Bot and owns the CLI logins (default: the user who ran sudo)
#   --bot-config FILE      the existing Bot's config.env (default: ~USER/.config/coding-wand/config.env, where
#                          that Bot looks for it itself)
#   --workspace-root DIR   on a machine without that file: a directory the agents work in (give it once for each).
#                          The settings of the console's Bot are then written from these alone, and everything else
#                          is the Bot's default. It doesn't go with --bot-config
#   --language en|zh       the language of the page, the login and the service's texts, set when the instance is
#                          made (default: English). To change it later, change the "language" field of the
#                          instance's config.json and restart the service (sudo systemctl restart
#                          coding-wand-console). The console's own Bot speaks the page's language, unless the
#                          settings it shares with an existing Bot name one (WAND_DEFAULT_LANGUAGE); every run of
#                          this installer writes that again, so after such a change run it once more
#   --hide DIR             a directory the console service must not see, on top of the ones its unit hides anyway
#                          (another service's data on this machine, say). Give it once for each, 16 at most. It's
#                          recorded like the others: a run without it shows the directory again
#   --acme-webroot DIR     the directory that port 80 of this machine already serves /.well-known/acme-challenge/
#                          from, for every host name (default: the one layout.sh names, on a machine that has it).
#                          Without either, the site gets a port-80 server of its own for the host name. It
#                          serves the certificate check from /var/lib/coding-wand-console/acme and sends everything else to https
#   --no-http2             the site without HTTP/2. Before nginx 1.25.1, this site's `listen` lines switch HTTP/2 on
#                          for every site on port 443, so give this word when the others don't use it
#                          (nginx -T | grep -c 'listen.*http2' says 0). It's recorded like the others: give it to
#                          every run, --site-only too
#   --repo DIR             the repository the version is taken from (default: the checkout this script is in)
#   --version SHA          the version: a commit of the repository, by the 40 digits of its name. It takes the
#                          place of this script's COMMIT= line, and --repo must be given with it. Without it,
#                          root's own copy of the installed version installs that version again (--repo too)
#   --venv DIR             the Bot's virtual environment, which is copied (default: .venv in the repository)
#   --nginx-user USER      the user nginx's workers run as. Besides root, only that user may connect to the page's
#                          port (default: nginx is asked, which only root can do)
#   --public-address ADDR  a public address of this machine that is on none of its interfaces (give it once for
#                          each). A cloud server's IPv4 address is usually translated before it reaches the machine.
#                          The DNS check says when you need this. ADDR is the address in the name's DNS record
#
# Everything is checked before anything is changed, and a second run changes only what differs. The script prints
# no key, no secret and no value it read from a settings file. To remove the console: deploy/console/uninstall.sh.
set -euo pipefail
# Root's own PATH, whatever the caller's was: the directories in Ubuntu's secure_path, all of them root's.
# Some machines have a sudo that keeps the caller's PATH. Without this line, the tools named below would
# there be looked up wherever the caller says.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin"
# A run can be ended from outside: the release unit is stopped or times out, a terminal is closed, somebody
# presses Ctrl-C. bash runs no exit trap for a signal it doesn't catch, so these lines catch them. Otherwise the
# copies under /run, the rendered settings in root's temporary directory and the half-made program would stay
# behind, and a run ended between the two moves of step 2 would leave no program at all (`finish` below puts
# the previous one back).
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# ---- This version ---------------------------------------------------------------------------------------------
# The reviewed commit that is installed. Forty zeros mean that no version was released with this script yet.
COMMIT="0000000000000000000000000000000000000000"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
die()  { printf 'Stopped: %s\n' "$*" >&2; exit 1; }
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }
is_root() { [ "$(id -u)" = 0 ]; }

# ---- Root runs the version's own installer, not the checkout's ----------------------------------------------
# The Bot's user can write to the checkout, and so can every agent, and git can be made to show nothing of a
# change there. So when root runs this script, only the lines from here to the `fi` below run. They take this
# directory (deploy/console) of the named commit out of the repository and into a directory of root's own.
# pinned_tree.py checks every object against its hash on the way, as it does for the program. Then they hand
# over to the install.sh in that directory. Everything after that (layout.sh, the checks, the unit templates,
# the rule, the site, the admin command) comes from the commit and not from the checkout. Root still takes two
# things from the checkout: these lines and pinned_tree.py. Without root (--check or --render as the Bot's
# user) nothing can be changed, and the script runs as it lies in the checkout.
# That is the first installation. Every later one starts from root's own copy of these lines and of
# pinned_tree.py, taken from the installed version: the copy in $INSTALLED, or the one release.sh makes of it.
# The version is then the one given with --version SHA. The copy in $INSTALLED also runs without that word and
# then installs its own version again. Either way root runs nothing from the checkout.
# The copy is made under /run, where only root can write, so nobody can put another directory in its place.
PINNED_UNDER="/run"
# Where root's own copy of the installed version is. It's $OPT/app of layout.sh, which these lines don't read
# (in a checkout, that file is the checkout's). test_deploy_console.py checks that the two agree.
INSTALLED="/opt/coding-wand-console/app"
# An installation from before the rename keeps its old place (layout.sh, "The old names").
if [ -d "${INSTALLED%/*/*}/zcb-console" ]; then INSTALLED="${INSTALLED%/*/*}/zcb-console/app"; fi
CHECKOUT=""; STAGE=""
if [ "${1:-}" = --pinned ] && [ $# -ge 4 ]; then
    # This is the copy that the lines below hand over to. It gets the version, its own directory, and the
    # checkout it was taken for (empty when root didn't start from a checkout's COMMIT= line).
    COMMIT="$2"; STAGE="$3"; CHECKOUT="$4"; shift 4
    [ "$HERE" = "$STAGE/tree/deploy/console" ] || die "--pinned is only for this script itself, for the copy it makes. Nothing was changed."
    trap 'rm -rf -- "$STAGE"' EXIT
elif is_root; then
    for word in "$@"; do case "$word" in -h|--help) usage; exit 0 ;; esac; done
    # Which version it is, who owns the repository and where it is. The arguments are read again further down.
    # (-P: where this script really is, whatever links led to it.)
    OWNER="${SUDO_USER:-}"; CHECKOUT="$(cd -P "$HERE/../.." && pwd)"; ASKED=""; NAMED=""; ALONE=no; OPEN=(); WORDS=("$@")
    for index in "${!WORDS[@]}"; do
        case "${WORDS[$index]}" in
            --bot-user) OWNER="${WORDS[$((index + 1))]:-}" ;;
            --repo) ASKED="${WORDS[$((index + 1))]:-}" ;;
            --version) NAMED="${WORDS[$((index + 1))]:-}" ;;
            --no-bot) ALONE=yes ;;
        esac
    done
    # The version is the one given with --version. Without that word, root's own copy of the installed version
    # takes that version again, and a checkout takes its COMMIT= line. WHERE says which of the first two it was.
    WHERE=""
    if [ -n "$NAMED" ]; then COMMIT="$NAMED"; WHERE="--version"
    elif [ "$CHECKOUT" -ef "$INSTALLED" ]; then COMMIT="$(cat "$INSTALLED/VERSION" 2>/dev/null || true)"; WHERE="$INSTALLED/VERSION"; fi
    if ! [[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || [ "$COMMIT" = 0000000000000000000000000000000000000000 ]; then
        [ -z "$WHERE" ] || die "$WHERE doesn't name a version (the 40 digits of a commit's name). Nothing was changed."
        die "this script doesn't name a version yet (its COMMIT= line), and root runs only the installer of a version. Name one: --version SHA --repo DIR. Nothing was changed."
    fi
    # The repository is the checkout these lines are in, when the version is its COMMIT= line. Otherwise it
    # must be named with --repo, and no checkout is handed on: root's own copy isn't in a repository, and a
    # version given with --version isn't taken from wherever the script happens to be.
    if [ -z "$WHERE" ]; then ASKED="${ASKED:-$CHECKOUT}"; else CHECKOUT=""; fi
    [ -n "$ASKED" ] || die "say which repository to take the version ${COMMIT:0:12} from: --repo DIR. Nothing was changed."
    # With --no-bot, no word names a user, so the owner of the directory that the path leads to is looked up.
    # Somebody who can change what's there (a link, a directory above it) must not get a program run as somebody
    # else. A repository's settings can name programs, and git starts them to fetch an object that's missing. So
    # git fetches nothing here (GIT_ALLOW_PROTOCOL) and takes no repository from above the directory. If the
    # repository is root's (somebody works as root on this server), the user `nobody` reads it, never git as
    # root. That user is let into this one directory, and only when its .git is root's as well.
    [ "$ALONE" = no ] || { REAL="$(realpath -e -- "$ASKED" 2>/dev/null)" && OWNER="$(stat -c %U -- "$REAL" 2>/dev/null)" && ASKED="$REAL"; } || die "there's no repository $ASKED (--repo). Nothing was changed."
    [ "$ALONE" = no ] || OPEN=(GIT_ALLOW_PROTOCOL=none GIT_CEILING_DIRECTORIES="${ASKED%/*}/")
    [ "$ALONE$OWNER" != yesroot ] || { OWNER=nobody; OPEN+=(GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$ASKED"); [ "$(stat -c %U -- "$ASKED/.git" 2>/dev/null)" = root ]; } || die "$ASKED (--repo) belongs to root, but there's no .git in it that belongs to root. Nothing was changed."
    OWNER_HOME="$(getent passwd "$OWNER" 2>/dev/null | cut -d: -f6 || true)"
    [ "$ALONE" = no ] || [ -n "$OWNER_HOME" ] || die "the repository $ASKED (--repo) doesn't belong to a user of this machine. Give it to one (chown -R), or clone it as yourself. Nothing was changed."
    [ -n "$OWNER" ] && [ "$OWNER" != root ] && [ -n "$OWNER_HOME" ] || die "say who owns the repository and runs the Bot: --bot-user USER (not root). Nothing was changed."
    [[ "$ASKED" == /* ]] || die "--repo needs an absolute path, not $ASKED. Nothing was changed."
    cd /   # a directory that the repository's owner may enter too
    STAGE="$(mktemp -d "$PINNED_UNDER/zcb-console-installer.XXXXXX")"
    trap 'rm -rf -- "$STAGE"' EXIT   # until the copy takes over (exec runs no exit trap, and the copy sets its own)
    # git runs as the repository's owner and only hands out objects (see the comment at pinned_tree below).
    if ! SAID="$(/usr/bin/python3 -I "$HERE/pinned_tree.py" "$COMMIT" --into "$STAGE/tree" \
            --need deploy/console/install.sh --need deploy/console/layout.sh deploy/console \
            -- runuser -u "$OWNER" -- env -i HOME="$OWNER_HOME" USER="$OWNER" LOGNAME="$OWNER" \
               PATH="$OWNER_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin" LANG=C.UTF-8 "${OPEN[@]}" \
               GIT_NO_REPLACE_OBJECTS=1 git -C "$ASKED" cat-file --batch 2>&1)"; then
        rm -rf -- "$STAGE"
        die "the installer of the version ${COMMIT:0:12} can't be taken from the repository $ASKED: $SAID. Nothing was changed."
    fi
    # A version from before the rename knows only the old names. It wouldn't see a console with the new ones,
    # and would make a second one beside it.
    PLACE="${INSTALLED%/app}"
    [ ! -d "$PLACE" ] || grep -qF -- "${PLACE##*/}" "$STAGE/tree/deploy/console/layout.sh" || die "the version ${COMMIT:0:12} is from before the console got the names it has now. It wouldn't see the installation in $PLACE and would make a second one. Nothing was changed."
    exec /bin/bash "$STAGE/tree/deploy/console/install.sh" --pinned "$COMMIT" "$STAGE" "$CHECKOUT" "$@"
fi
# shellcheck source=deploy/console/layout.sh
. "$HERE/layout.sh"
say() { printf '%s\n' "$*"; }
shopt -u patsub_replacement 2>/dev/null || true   # keep `&` literal in ${var//pattern/replacement}
# What is installed of the version: the program, and this directory (the installer, the uninstaller and the
# admin command, which root later runs from there).
# MUST_HAVE: what the commit must have in it as well (the page, the Bot's end of the link).
# tools/audit_cli.py is the one file the Bot's `/upgrade <cli>` runs from beside its code: the check that the new
# CLI still has every parameter the Bot uses. Without it that check was skipped on an installed console.
TREE_PATHS=(src tools/audit_cli.py console/zcb_console console/zcb_auth deploy/console)
MUST_HAVE=(src/coding_wand/__main__.py src/coding_wand/console_link.py console/zcb_console/__main__.py
           console/zcb_console/static console/zcb_auth/__main__.py)
BROUGHT=(layout.sh resolves_here.py pinned_tree.py console-admin coding-wand-console.service.in
         coding-wand-console-bot.service.in coding-wand-console-firewall.service.in firewall.nft.in nginx-site.conf.in
         release.sh release_files.py coding-wand-console-release.service.in coding-wand-console-release.path.in)
# With --no-bot: the program without the Bot's.
ALONE_PATHS=(console/zcb_console console/zcb_auth deploy/console)
ALONE_NEEDS=(console/zcb_console/__main__.py console/zcb_console/static console/zcb_auth/__main__.py)
# The lines of the existing Bot's config.env that the console's Bot shares: the Bot's settings, except the ones
# this instance sets itself, and the two for Antigravity's API key. (A setting is called WAND_…, or ZCB_… from
# before the rename. The Bot reads both, so every pattern here knows both.) A line is copied as it is and never
# shown.
ASSIGNMENT='^[[:space:]]*(export[[:space:]]+)?((WAND|ZCB)_[A-Z0-9_]+|GEMINI_API_KEY|GOOGLE_GEMINI_BASE_URL)='
# Some of these are about the existing Bot's chat server, so they're left out, and nothing is written in
# their place:
#   WAND_OWNER_USER_ID     an id of that server. The console's Bot allows the console's people only, so with this
#                          line nobody would be the owner, and `agent-tell` and the workers would be refused to
#                          everybody. Without it, the owner is the lowest id allowed: the first person added.
#   WAND_WORKER_STREAM_ID  the channel for new workers there. The console has one channel for all its sessions.
#   WAND_BOARD_STREAM_ID   the channel of the boards there. The console's own is the Bot's default.
# (They belong to a chat server, not to the machine. So they aren't among MACHINE_KEYS and are left out with
# --only-bot too.)
OWN_KEYS='^[[:space:]]*(export[[:space:]]+)?(WAND|ZCB)_(KEYFILE|ALLOWED_USER_IDS|ALLOWED_STREAM_IDS|STATE_DIR|DATA_DIR|NATIVE_SLASH|CONSOLE_LINK|CONSOLE_REPO|MAX_UPLOAD_MB|OWNER_USER_ID|WORKER_STREAM_ID|BOARD_STREAM_ID|BUILTIN_CLIENT)='
# The settings for what only one Bot on a machine should do. In a trial, the console's Bot runs beside the
# existing one, and these lines stay with that one. With --only-bot, the console's Bot gets them:
#   WAND_WATCH_UNITS           the unit watcher: two Bots would both announce the same failed backup
#   WAND_MAX_CONCURRENT_TURNS  how many turns at once share the machine's memory
# There's no setting for the Bot's other news about the machine (a CLI has changed version, a login is about to
# expire). In a trial both Bots post those, each in its own place.
MACHINE_KEYS='^[[:space:]]*(export[[:space:]]+)?(WAND|ZCB)_(WATCH_UNITS|MAX_CONCURRENT_TURNS)='
# Which lines of that file the patterns above get to see: only the ones that are UTF-8 and hold no control
# character and neither of the separators U+2028 and U+2029. The Bot's user can write that file, and so can every
# agent. To the patterns, a line is what stands between two line feeds. The Bot reads its settings with Python's
# str.splitlines, which also breaks a line at U+000B, U+000C, U+000D, U+001C to U+001E, U+0085, U+2028 and
# U+2029. So a line with one of those in it would be one setting here and several to the Bot, and could smuggle a
# WAND_OWNER_USER_ID or a workspace root past OWN_KEYS and past read_roots.
# Root's own Python judges the file by its bytes, so that no locale decides what a character is. The file comes
# on standard input. The lines that pass go into the file that is named (without a carriage return at the end),
# and the number of those that don't is printed. For a file longer than 64 KiB, "long" is printed and nothing
# else is done. (A file of any length could become unit lines that systemd refuses, over 1 MiB, and that would
# only show once the Bot was stopped.)
PLAIN_LINES='
import io, sys

data = sys.stdin.buffer.read(65537)
if len(data) > 65536:
    print("long")
    sys.exit(0)
left_out = 0
with open(sys.argv[1], "wb") as kept:
    for line in io.BytesIO(data):
        line = line.removesuffix(b"\n").removesuffix(b"\r")
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            left_out += 1
            continue
        if any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or c in "\u2028\u2029" for c in text):
            left_out += 1
            continue
        kept.write(line + b"\n")
print(left_out)
'
# A path that goes into a list in a unit file, where spaces separate the names. It may hold nothing that a unit
# file reads as more than a name, and no "@", which could make a placeholder of the templates (render, below).
SAFE_PATH='^/[A-Za-z0-9._/+-]*$'
# What a virtual environment must be able to import to run the Bot: the packages pyproject.toml names (as Python
# imports them). `pip install -e .` in the repository puts them there.
BOT_NEEDS="PIL, pygments"
# A path with a part that is "." or "..": systemd resolves it, but the comparisons in read_roots don't.
DOTTED='(^|/)\.\.?(/|$)'

bad_usage() { printf 'install.sh: %s\n\n' "$1" >&2; usage >&2; exit 2; }

# ---- Arguments ------------------------------------------------------------------------------------------------
HOST=""; MODE=install; SITE=yes; RENDER_DIR=""; ONLY_BOT=no; MACHINES=no; LOCAL_BOT=yes; ABOUT_A_BOT=""; HTTP2=yes
BOT_USER="${SUDO_USER:-}"; BOT_CONFIG=""; REPO=""; VENV=""; PUBLIC_ADDRESSES=(); NGINX_USER=""; VERSION=""
WORKSPACE_ROOTS=(); ACME_GIVEN=""; HIDE=(); LANGUAGE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --host|--render|--bot-user|--bot-config|--repo|--venv|--public-address|--nginx-user|--version|--workspace-root|--acme-webroot|--hide|--language)
            [ $# -ge 2 ] && [ -n "$2" ] || bad_usage "$1 needs a value"
            case "$1" in --bot-user|--bot-config|--workspace-root|--venv) ABOUT_A_BOT="$1" ;; esac
            case "$1" in
                --host) HOST="$2" ;;
                --render) MODE=render; RENDER_DIR="$2" ;;
                --bot-user) BOT_USER="$2" ;;
                --bot-config) BOT_CONFIG="$2" ;;
                --repo) REPO="$2" ;;
                --venv) VENV="$2" ;;
                --nginx-user) NGINX_USER="$2" ;;
                --public-address) PUBLIC_ADDRESSES+=("$2") ;;
                --version) VERSION="$2" ;;
                --workspace-root) WORKSPACE_ROOTS+=("$2") ;;
                --acme-webroot) ACME_GIVEN="$2" ;;
                --hide) HIDE+=("$2") ;;
                --language) LANGUAGE="$2" ;;
            esac
            shift 2 ;;
        --no-site) [ "$SITE" = yes ] || bad_usage "--no-site and --site-only don't go together: give one of them"; SITE=no; shift ;;
        --site-only) [ "$SITE" = yes ] || bad_usage "--no-site and --site-only don't go together: give one of them"; SITE=only; shift ;;
        --only-bot) ONLY_BOT=yes; ABOUT_A_BOT="$1"; shift ;;
        --no-bot) LOCAL_BOT=no; MACHINES=yes; shift ;;
        --machines) MACHINES=yes; shift ;;
        --no-http2) HTTP2=no; shift ;;
        --check) MODE=check; shift ;;
        -h|--help) usage; exit 0 ;;
        *) bad_usage "unknown argument: $1" ;;
    esac
done
[ -n "$HOST" ] || bad_usage "say which host name the console gets: --host NAME"
[ "$LOCAL_BOT" = yes ] || [ -z "$ABOUT_A_BOT" ] \
    || bad_usage "$ABOUT_A_BOT is about a Bot on this machine, but --no-bot installs the console without one. Leave one of the two out"
# On a machine without an existing Bot's settings, these are the workspace roots. They become the line
# WAND_WORKSPACE_ROOTS of the Bot's settings (write_bot_env), and read_roots checks that line like any other.
# Each must match SAFE_PATH here already: no white space, no line feed (it would start a line of its own in
# bot.env), and no comma or colon (the Bot would split the path there).
if [ "${#WORKSPACE_ROOTS[@]}" -gt 0 ]; then
    [ -z "$BOT_CONFIG" ] || bad_usage "--workspace-root and --bot-config don't go together: the workspace roots come from one of the two"
    for path in "${WORKSPACE_ROOTS[@]}"; do
        # SAFE_PATH: a unit file reads it as one name, and there's no "," or ":", where the Bot would split it.
        [[ "$path" =~ $SAFE_PATH ]] || bad_usage "--workspace-root needs an absolute path made of letters, digits and ._/+- only, not $path"
    done
fi
[ -z "$ACME_GIVEN" ] || [[ "$ACME_GIVEN" =~ $SAFE_PATH ]] || bad_usage "--acme-webroot needs an absolute path made of letters, digits and ._/+- only, not $ACME_GIVEN"
# What the service's unit hides on top of its own list (InaccessiblePaths=; with "-" in front, a path that isn't
# there is skipped). It must be a plain path, written as it resolves, and it mustn't hold anything the service
# needs to run, or the service wouldn't start.
[ -z "$LANGUAGE" ] || [ "$LANGUAGE" = en ] || [ "$LANGUAGE" = zh ] || bad_usage "--language takes en or zh"
[ "${#HIDE[@]}" -le 16 ] || bad_usage "you can give --hide 16 times at most"
for path in "${HIDE[@]}"; do
    [[ "$path" =~ $SAFE_PATH ]] && ! [[ "$path" =~ $DOTTED ]] && [[ "$path" != *//* ]] && [ "$path" != / ] \
        || bad_usage "--hide needs an absolute path made of letters, digits and ._/+- only, with no '.', '..' or '//' in it, not $path"
    for needed in "$OPT" "$VAR" /usr /etc /bin /sbin /lib /lib64 /run /dev /proc /sys; do
        case "$needed/" in "${path%/}"/*) bad_usage "--hide $path would hide $needed, which the service needs" ;; esac
    done
    # And it mustn't lie inside one of these. /etc and /var aren't in this list, because another service's
    # directory under them is just what you'd want to hide.
    for needed in "$OPT" "$VAR" /usr /bin /sbin /lib /lib64 /run /dev /proc /sys; do
        case "${path%/}/" in "$needed"/*) bad_usage "--hide $path lies inside $needed, which the service needs" ;; esac
    done
done
# The service's ports: the phone listener, the bot listener, and with --machines the way in for Bots elsewhere.
# (The messages call them the page's port, the Bot's port and the port for Bots on other machines.)
# They are all below 1024 (layout.sh). The kernel lets only root and a process with CAP_NET_BIND_SERVICE listen
# there, and the service's unit has that capability and no other. So no other account of the machine can take a
# port while the service doesn't hold it. A machine can be set to let everybody listen from a lower port up. That
# setting is read here, and the checks say so when it reaches down to these ports.
UNPRIVILEGED_FROM="/proc/sys/net/ipv4/ip_unprivileged_port_start"
PORTS=("$PHONE_PORT" "$BOT_PORT"); PORT_WORDS="$PHONE_PORT and $BOT_PORT"
if [ "$MACHINES" = yes ]; then PORTS+=("$REMOTE_PORT"); PORT_WORDS="$PHONE_PORT, $BOT_PORT and $REMOTE_PORT"; fi
# The units, in the order they're stopped (the Bot first) and in the order they're enabled. With --no-bot there's
# only the service. There's no bot listener then, and no watch for an update asked for in the page: the page of
# such a console doesn't offer one, because there's no Bot to say what is new. Only a service gone wrong could
# leave a request.
STOP_UNITS=("$BOT_UNIT" "$SERVICE_UNIT"); ENABLE_UNITS=("$SERVICE_UNIT" "$BOT_UNIT" "$RELEASE_PATH_UNIT")
if [ "$LOCAL_BOT" = no ]; then
    PORTS=("$PHONE_PORT" "$REMOTE_PORT"); PORT_WORDS="$PHONE_PORT and $REMOTE_PORT"
    STOP_UNITS=("$SERVICE_UNIT"); ENABLE_UNITS=("$SERVICE_UNIT")
    TREE_PATHS=("${ALONE_PATHS[@]}"); MUST_HAVE=("${ALONE_NEEDS[@]}")
fi
# --site-only doesn't write the Bot's settings. If it took this word, it would look as if it had.
[ "$ONLY_BOT" = no ] || [ "$SITE" != only ] || bad_usage "--only-bot changes the Bot's settings, and --site-only doesn't write those. Leave one of the two out"
# Lower case, with dots, letters, digits and hyphens. It goes into the nginx site, the certificate and the origin.
if ! [[ "$HOST" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$ ]] || [ "${#HOST}" -gt 253 ]; then
    bad_usage "--host needs a host name in lower case, like console.example.org, not $HOST"
fi
if [ "$MODE" = install ] && ! is_root; then
    die "run this as root: sudo bash $0 ... Or add --check to see what it would do. Nothing was changed."
fi
# The version (see "Root runs the version's own installer" above). The first lines took root's copy for one
# version. If --version names another one here, that's refused, so what is installed is always the version whose
# installer this is. Without root nothing is installed, and this only decides which version is checked: the one
# given with --version, or, in root's own copy of the installed version, that one.
if [ -n "$STAGE" ]; then
    [ -z "$VERSION" ] || [ "$VERSION" = "$COMMIT" ] \
        || die "--version names another version, but this is the installer of ${COMMIT:0:12}. Nothing was changed."
elif [ -n "$VERSION" ]; then
    [[ "$VERSION" =~ ^[0-9a-f]{40}$ ]] || bad_usage "--version needs the 40 digits of a commit's name"
    COMMIT="$VERSION"
elif [ "$HERE" -ef "$OPT/app/deploy/console" ]; then
    COMMIT="$(cat "$OPT/app/VERSION" 2>/dev/null || true)"
fi
# The Bot's user: the one named with --bot-user, else the one who ran sudo. Without root (--check, --render), the
# user who runs this.
[ -n "$BOT_USER" ] || BOT_USER="$(id -un)"
BOT_HOME="$(getent passwd "$BOT_USER" | cut -d: -f6 || true)"
BOT_GROUP="$(id -gn "$BOT_USER" 2>/dev/null || true)"
if [ "$LOCAL_BOT" = no ]; then BOT_USER=""; BOT_HOME=""; BOT_GROUP=""; fi
BOT_PATH="$BOT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
CONFIG_GIVEN="$BOT_CONFIG"
[ -n "$BOT_CONFIG" ] || BOT_CONFIG="$BOT_HOME/.config/coding-wand/config.env"
# The repository is the checkout this was started from. When root runs the version's own copy, that's handed over.
[ -n "$REPO" ] || REPO="${CHECKOUT:-$(cd "$HERE/../.." && pwd)}"
# The command that runs this script again (the copy root runs from is gone when it ends). If root started in a
# checkout, it's the checkout's script. If root started somewhere else (in its own copy of the installed version,
# or in the one release.sh made of that), it's root's own copy. That one isn't in a repository, so --repo says
# where one is.
if [ -n "$CHECKOUT" ]; then AGAIN="$CHECKOUT/deploy/console/install.sh --host $HOST"
elif [ -n "$STAGE" ]; then AGAIN="$OPT/app/deploy/console/install.sh --host $HOST --repo $REPO"
else AGAIN="$HERE/install.sh --host $HOST"; fi
if [ "$LOCAL_BOT" = no ]; then AGAIN="$AGAIN --no-bot"; fi
# The words of this run that a later run with --site-only needs as well. Without one of them that run is refused,
# or can't see that the host name leads here.
SITE_AGAIN=""
if [ "$MACHINES" = yes ] && [ "$LOCAL_BOT" = yes ]; then SITE_AGAIN="$SITE_AGAIN --machines"; fi
if [ "$HTTP2" = no ]; then SITE_AGAIN="$SITE_AGAIN --no-http2"; fi
for path in "${PUBLIC_ADDRESSES[@]}"; do SITE_AGAIN="$SITE_AGAIN --public-address $path"; done
if [ -n "$ACME_GIVEN" ]; then SITE_AGAIN="$SITE_AGAIN --acme-webroot $ACME_GIVEN"; fi
[ -n "$VENV" ] || VENV="$REPO/.venv"
for path in "$BOT_CONFIG" "$REPO" "$VENV"; do
    [[ "$path" == /* ]] || bad_usage "this must be an absolute path: $path"
done
CERT_DIR="/etc/letsencrypt/live/$HOST"
# The directory that the certificate check is answered from (ACME_WEBROOT in layout.sh). It's the one named with
# --acme-webroot, else another server's that layout.sh names. Where layout.sh names none, or that server isn't on
# this machine, it's the console's own directory, and the site gets a port-80 server of its own that serves it for
# this host name (the lines marked @OWN_ACME@ in nginx-site.conf.in). Whether the other server is there is seen by
# the directory above its own: that one itself may be closed to whoever runs --check.
ACME_OWN=no
if [ -n "$ACME_GIVEN" ]; then ACME_WEBROOT="$ACME_GIVEN"
elif [ "$ACME_WEBROOT" = "$VAR/acme" ] || [ ! -e "$(dirname "$ACME_WEBROOT")" ]; then ACME_OWN=yes; ACME_WEBROOT="$VAR/acme"; fi
# Does a unit run? Every state but stopped counts: a unit that is starting, stopping, or waiting for its next
# automatic restart will run again by itself. (`is-active --quiet` says no to those. A service that fails and is
# started again every few seconds is "activating" most of the time.)
unit_runs() {   # unit_runs UNIT
    case "$(systemctl is-active "$1" 2>/dev/null || true)" in
        active|reloading|refreshing|activating|deactivating) return 0 ;;
        *) return 1 ;;
    esac
}
# Is there an existing Bot at all? If its unit isn't installed (systemd says "not-found"), the console's Bot is
# this user's only Bot, as if --only-bot had been given. systemd is only asked here. --render doesn't ask it: it
# renders what its words say. --site-only doesn't either: it writes nothing of the Bot's.
# Where layout.sh gives the unit a second name, it has one of the two, and the Bot's installer never leaves both. If
# both are there all the same, the one that runs counts.
NO_EXISTING=no
if [ "$MODE" != render ] && [ "$SITE" != only ] && [ "$LOCAL_BOT" = yes ]; then
    FOUND_UNIT=""
    for unit in "$EXISTING_UNIT" ${EXISTING_UNIT_BEFORE:+"$EXISTING_UNIT_BEFORE"}; do
        [ "$(systemctl show -p LoadState --value "$unit" 2>/dev/null || true)" != not-found ] || continue
        if [ -z "$FOUND_UNIT" ] || { unit_runs "$unit" && ! unit_runs "$FOUND_UNIT"; }; then FOUND_UNIT="$unit"; fi
    done
    if [ -n "$FOUND_UNIT" ]; then EXISTING_UNIT="$FOUND_UNIT"; else NO_EXISTING=yes; ONLY_BOT=yes; fi
fi
# The user nginx's workers run as. They connect to the phone listener, and the rule lets only them and root do
# that (firewall.nft.in). It's the one named with --nginx-user, or the one in the `user` line of nginx's
# configuration as nginx itself prints it, which only root can ask for (www-data on Ubuntu, another one where
# another program set nginx up). When it isn't known (no nginx, not root, no such line), this stays empty, the rule for the
# phone listener is left out, and the checks say so.
# The name goes into the rule file between quotes, so it's a plain user name or nothing.
PLAIN_USER='^[a-z_][a-z0-9_-]{0,31}$'
[ -z "$NGINX_USER" ] || [[ "$NGINX_USER" =~ $PLAIN_USER ]] || bad_usage "--nginx-user needs the name of a user, not $NGINX_USER"
NGINX_GIVEN="$NGINX_USER"   # as the argument named it, for the record that later runs use (at the end)
NGINX_ASKED=no
if [ -z "$NGINX_USER" ] && is_root && command -v nginx >/dev/null 2>&1; then
    NGINX_ASKED=yes
    NGINX_USER="$(nginx -T 2>/dev/null | awk '$1 == "user" { sub(/;.*$/, "", $2); print $2; exit }' || true)"
    if ! [[ "$NGINX_USER" =~ $PLAIN_USER ]] || ! id -u "$NGINX_USER" >/dev/null 2>&1; then NGINX_USER=""; fi
fi
# Commands that read the files of the Bot's user run as that user. Without root, that works only for that user.
if is_root || [ "$(id -un)" = "$BOT_USER" ]; then CAN_BE_BOT=yes; else CAN_BE_BOT=no; fi
cd /   # a directory that every user below may enter

# Commands as the service's user or the Bot's get an empty environment (the service's home is root's and empty)
# and not descriptor 9, the installer's lock (below). A program of another user that kept it open would hold the
# lock against every later run. (What pinned_tree.py starts doesn't get it either: Python closes everything but
# the three standard descriptors for the programs it starts.)
as_service() {
    runuser -u "$SERVICE_USER" -- env -i HOME="$OPT/empty-home" PATH=/usr/bin:/bin LANG=C.UTF-8 \
        PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 "$@" 9>&-
}
# What stands before a command to run it as the Bot's user (a list, so that it can also be handed to a program
# that starts the command itself). There are two of them, because that user's PATH begins with ~/.local/bin, where
# every agent can write:
#   BOT_RUN, as_bot     with that user's PATH, as the Bot's unit has it. Only for a program that is meant to be
#                       that user's own: git in the repository, and the Bot itself (the environment's python,
#                       which looks for the CLIs on that PATH).
#   BOT_TOOL, bot_tool  with the system's directories alone. For the system's tools that must read or write as
#                       that user (test, cat, find, tar, install). An agent could put a program with one of those
#                       names on the user's PATH. It must not run in the installer's steps, where it could make a
#                       step fail once the running program is stopped, for the new version and the old one alike.
BOT_AS=()
if is_root; then BOT_AS=(runuser -u "$BOT_USER" --); fi
BOT_ENV=(env -i HOME="$BOT_HOME" USER="$BOT_USER" LOGNAME="$BOT_USER" LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1)
BOT_RUN=("${BOT_AS[@]}" "${BOT_ENV[@]}" PATH="$BOT_PATH")
BOT_TOOL=("${BOT_AS[@]}" "${BOT_ENV[@]}" PATH=/usr/bin:/bin)
# Both end in `env …`, so a NAME=VALUE right after them is one more variable of that environment. A second `env`
# would, with BOT_RUN, be looked up on that user's PATH like any other name. Only git is looked up there. The
# environment's python is called by its path.
as_bot() { "${BOT_RUN[@]}" "$@" 9>&-; }
bot_tool() { "${BOT_TOOL[@]}" "$@" 9>&-; }
# git runs in the repository as the Bot's user. With --no-bot there's no such user, and nothing but git uses
# BOT_RUN or BOT_TOOL. BOT_RUN then stands for the repository's owner.
GIT_USER="$BOT_USER"; CAN_ASK_GIT="$CAN_BE_BOT"
if [ "$LOCAL_BOT" = no ]; then
    # The same as in the first lines, which say why: the real path, no repository from above it, nothing fetched.
    # If it's root's, the user `nobody` reads it, and only when its .git is root's too. The record gets the real path.
    REPO="$(realpath -e -- "$REPO" 2>/dev/null || printf '%s' "$REPO")"
    GIT_USER="$(stat -c %U -- "$REPO" 2>/dev/null || true)"; GIT_AS="$GIT_USER"; NO_GIT_USER="there's no repository $REPO (--repo)"
    GIT_OPEN=(GIT_ALLOW_PROTOCOL=none GIT_CEILING_DIRECTORIES="${REPO%/*}/")
    if [ "$GIT_USER" = root ]; then
        GIT_AS=nobody; GIT_OPEN+=(GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$REPO")
        if [ "$(stat -c %U -- "$REPO/.git" 2>/dev/null || true)" != root ]; then GIT_AS=""; NO_GIT_USER="$REPO (--repo) belongs to root, but there's no .git in it that belongs to root"; fi
    fi
    GIT_HOME="$(getent passwd "$GIT_AS" 2>/dev/null | cut -d: -f6 || true)"
    if [ -n "$GIT_AS" ] && [ -z "$GIT_HOME" ]; then NO_GIT_USER="the repository $REPO (--repo) doesn't belong to a user of this machine. Give it to one (chown -R), or clone it as yourself"; fi
    if [ -z "$GIT_HOME" ]; then GIT_USER=""; fi   # nobody to run it as: a problem of the checks
    BOT_RUN=(env -i HOME="$GIT_HOME" USER="$GIT_AS" LOGNAME="$GIT_AS" LANG=C.UTF-8 \
        PATH="$GIT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin" "${GIT_OPEN[@]}")
    if is_root; then BOT_RUN=(runuser -u "$GIT_AS" -- "${BOT_RUN[@]}"); fi
    if is_root || [ "$(id -un)" = "$GIT_AS" ]; then CAN_ASK_GIT=yes; else CAN_ASK_GIT=no; fi
fi
# Which listening sockets of a port count: the ones that could take or share 127.0.0.1:PORT, where the service
# listens. They're bound to 127.0.0.1, to 0.0.0.0, to 127.0.0.1 as an IPv6 socket sees it ([::ffff:127.0.0.1]), or
# to the IPv6 wildcard ([::], or * as ss writes one that takes IPv4 too; ss doesn't mark the ones that don't, so
# they count as well). A socket on [::1] or on another address of the machine neither takes the service's address
# nor gets its traffic. If it counted, step 5 would give up, the run that goes back would refuse, and nothing would
# run. The address is read from ss's fourth column (ADDRESS[%INTERFACE]:PORT) and not given in ss's filter:
# versions of ss differ in how a filter matches a wildcard or a mapped address, but not in the column.
counted() {
    awk '{ address = $4; sub(/:[0-9]+$/, "", address); sub(/%.*$/, "", address)
           if (address == "127.0.0.1" || address == "0.0.0.0" || address == "[::]" || address == "*" \
               || address == "[::ffff:127.0.0.1]") print }'
}
# grep -c and not -q, because it reads to the end: with -q, a command before it could end on a broken pipe, which
# pipefail would report as a failure.
listening() { ss -ltnH "sport = :$1" 2>/dev/null | counted | grep -c . >/dev/null; }
# Which processes hold the listening sockets of a port: what ss names to root, "pid=N" a line, each once.
listeners() { ss -ltnpH "sport = :$1" 2>/dev/null | counted | grep -o 'pid=[0-9]*' | sort -u || true; }

# Temporary files are removed whatever happens. A run that stops halfway says how far it got.
TEMP_FILES=()
if [ -n "$STAGE" ]; then TEMP_FILES+=("$STAGE"); fi   # the copy this script lies in, when root runs it
STEPS=(); STEPS_DONE=0; ACTING=no
# What step 2 moved aside (app, venv), whether step 5 gave up and stopped both units, and whether both units were
# seen running. Until they were, a run that stops puts back what it moved aside (finish, below).
MOVED=(); GIVEN_UP=no; UNITS_UP=no
# Whether step 3 moved the instance's ports to this version's ("The ports of an installation", below), and changed
# the Bot's keyfile with them. If such a run stops before both units were seen running, it writes the old ones back.
PORTS_MOVED=no; KEYFILE_MOVED=no
# put_back NAME: give the previous one ($OPT/NAME.old) its name again. The new one is renamed to NAME.new, which is
# in the list of temporary files, and is removed with them. These are two renames in one directory: nothing is copied.
put_back() {
    if [ -e "$OPT/$1" ] || [ -L "$OPT/$1" ]; then
        rm -rf -- "$OPT/$1.new"
        mv -T "$OPT/$1" "$OPT/$1.new" || return 1
    fi
    mv -T "$OPT/$1.old" "$OPT/$1"
}
# For the first certificate, the port-80 server is put in place alone (the certificate step). ACME_UNDO is "site"
# while it's there and no certificate has been issued yet. acme_undo puts back what was under the site's name
# before. finish calls it too, for a run that ends there in another way (a signal while certbot runs).
ACME_UNDO=""; ACME_HAD_LINK=no; ACME_OLD_SITE=""
acme_undo() {
    ACME_UNDO=""
    if [ -n "$ACME_OLD_SITE" ]; then put_file "$ACME_OLD_SITE" "$NGINX_SITE" 644; else rm -f "$NGINX_SITE"; fi
    if [ "$ACME_HAD_LINK" != yes ]; then rm -f "$NGINX_LINK"; fi
    if nginx -t; then systemctl reload nginx || true; fi
}
finish() {
    local code=$? index name back=()
    if [ "$code" -ne 0 ] && [ "$ACTING" = yes ] && [ -n "$ACME_UNDO" ]; then
        acme_undo || true
        printf '\nThe port-80 server for the certificate check was removed again.\n' >&2
    fi
    # A run that changed the program or the environment, and stops before both units were seen running, stops both
    # units and puts back what it moved aside. The run that goes back to the previous version then finds its program
    # and environment in place, and only has to write its settings and units and start them. Otherwise the new
    # program would stay. The run that goes back would then fetch the old one again (a third copy on the disk) and
    # keep the new environment.
    # The same goes for a run that ends between the two moves of step 2, when the previous one is moved aside and
    # the new one isn't in its place yet. That's the case when there's a `.old` and nothing under the name itself.
    if [ "$code" -ne 0 ] && [ "$ACTING" = yes ] && [ "$UNITS_UP" != yes ]; then
        for name in app venv; do
            if [[ " ${MOVED[*]} " == *" $name "* ]] \
                    || { [ ! -e "$OPT/$name" ] && [ ! -L "$OPT/$name" ] && [ -d "$OPT/$name.old" ]; }; then
                back+=("$name")
            fi
        done
        if [ "${#back[@]}" -gt 0 ] && [ "$GIVEN_UP" != yes ]; then
            systemctl stop "${STOP_UNITS[@]}" 2>/dev/null || true
        fi
        for name in "${back[@]}"; do
            if put_back "$name"; then
                printf '\nThe run stopped after the previous %s was moved aside for the new one. It was put back.\n' \
                    "$OPT/$name" >&2
                # The units didn't stay up with the new environment. venv.tried makes the run that goes back keep
                # the copy that is in place, though the Bot's environment ($VENV) is still the new one (step 2).
                # It's written only in this case. A run that something else ended (a signal, the time limit,
                # another step) says nothing against the environment, and with a venv.tried from it, a later run of
                # the new version would stay on the old copy.
                if [ "$name" = venv ] && [ "$GIVEN_UP" = yes ]; then
                    put_line "$VENV_PRINT" "$OPT/venv.tried" || true
                fi
            else
                printf '\nThe previous %s could not be put back. It is still there as %s.\n' "$OPT/$name" "$OPT/$name.old" >&2
            fi
        done
    fi
    # If this run moved the ports, they go back with the program. The previous version doesn't write the ports of an
    # instance that exists, and its unit lets the service listen on its own ports alone. The units are stopped by
    # now (by step 2 for the new program, and again by step 5 when it gave up). If this run put this version's site
    # in place, that stays: it names ports that only root and the service's unit can listen on, and the previous
    # version's installer puts its own site back as its last step.
    if [ "$code" -ne 0 ] && [ "$ACTING" = yes ] && [ "$UNITS_UP" != yes ] && [ "$PORTS_MOVED" = yes ]; then
        if as_service /usr/bin/python3 -I -c "$PORTS_PY" "$INSTANCE/config.json" "$WAS_PHONE" "$WAS_BOT" "$WAS_REMOTE" >/dev/null 2>&1 \
                && { [ "$KEYFILE_MOVED" != yes ] || keyfile_names "$WAS_BOT"; }; then
            printf '\nThe run stopped after the ports were moved. The console has its old ports again (%s).\n' "$WAS_WORDS" >&2
        else
            printf '\nThe old ports of the console (%s) could not be written back (config.json in %s%s).\n' \
                "$WAS_WORDS" "$INSTANCE" "$([ "$KEYFILE_MOVED" != yes ] || echo ", the Bot's keyfile")" >&2
        fi
        # If step 5 was reached, this version's units are in place, and they let the service listen on this
        # version's ports alone. With the old ports in the settings, the service would never come up at the next
        # boot. The Bot would start all the same (Requires= doesn't stop it when the service fails later) and would
        # show its key at the old port, where any account can listen. So the units are stopped and disabled until
        # an installer has run. Every run, of this version or the previous one, enables them again.
        systemctl stop "${STOP_UNITS[@]}" 2>/dev/null || true
        systemctl disable "${STOP_UNITS[@]}" >/dev/null 2>&1 || true
        # On a first update from before the rename, only the command's old name is there until step 6 has run.
        name="${ADMIN##*/}"
        if [ ! -e "$ADMIN" ] && [ -e "$ADMIN_BEFORE" ]; then name="${ADMIN_BEFORE##*/}"; fi
        printf 'The console is stopped, and it will not start at boot either (%s: disabled) until an installer has run. Run the previous one: sudo %s install. Or put right what stopped this one and run it again.\n' "${STOP_UNITS[*]}" "$name" >&2
    fi
    if [ "${#TEMP_FILES[@]}" -gt 0 ]; then rm -rf -- "${TEMP_FILES[@]}"; fi
    if [ "$code" -ne 0 ] && [ "$ACTING" = yes ]; then
        printf '\nThe installer stopped before the end. This is how far it got:\n' >&2
        for index in "${!STEPS[@]}"; do
            if [ "$index" -lt "$STEPS_DONE" ]; then printf '  done      %s\n' "${STEPS[$index]}" >&2
            elif [ "$index" -eq "$STEPS_DONE" ]; then printf '  stopped   %s\n' "${STEPS[$index]}" >&2
            else printf '  not done  %s\n' "${STEPS[$index]}" >&2; fi
        done
        printf 'Run it again: it starts from the top and changes only what differs.\n' >&2
    fi
}
trap finish EXIT
# The name comes back in MADE. In a command substitution, the list above wouldn't learn of it.
MADE=""
temp_file() { MADE="$(mktemp)"; TEMP_FILES+=("$MADE"); }
temp_dir()  { MADE="$(mktemp -d)"; TEMP_FILES+=("$MADE"); }
# Every file this script writes is first written under a new name beside its place and then moved there. A file or
# a link with that name is replaced and never written through, and nobody can read half a file, or one whose mode
# isn't set yet. new_beside makes the file under its new name (0600), and into_place moves it (if there's a
# directory in the way, the run stops).
new_beside() { MADE="$(mktemp "$1.XXXXXX")"; TEMP_FILES+=("$MADE"); }
into_place() { mv -fT "$1" "$2"; }

# ---- The console Bot's settings --------------------------------------------------------------------------------
# The existing Bot's config.env is among its user's own files. That user reads it, and root opens nothing there (a
# path among somebody's own files can be made to lead anywhere).
existing_readable() { [ "$CAN_BE_BOT" = yes ] && bot_tool test -f "$BOT_CONFIG" && bot_tool test -r "$BOT_CONFIG"; }
# LEFT_OUT then says how many lines of that file PLAIN_LINES (above) didn't let through.
LEFT_OUT=0
left_out_said() {
    printf '%s' "lines of the existing Bot's settings that are not copied to the console's Bot: $LEFT_OUT. Each of them holds a control character (a tab is one), a line separator or bytes that aren't UTF-8, and one program could read it as one line and another as several. They aren't shown here. Look at $BOT_CONFIG, and type every setting among them again as a plain line"
}
# The language the page speaks: the instance's own once there is one (config.json `language`; a file without the
# line is a Chinese instance from before the setting, as the service reads it), and --language doesn't change it
# then. Before there's an instance: the one this run was given, or English, which is what `init` makes without it.
# Somebody who can't read the instance's file (a --check or --render without root) gets the second answer.
page_language() {
    local found
    found="$(as_service /usr/bin/python3 -I -c \
        'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("language", "zh"))' \
        "$INSTANCE/config.json" 2>/dev/null || true)"
    case "$found" in
        en|zh) printf '%s' "$found" ;;
        *) printf '%s' "${LANGUAGE:-en}" ;;
    esac
}
write_bot_env() {   # write_bot_env FILE
    local lines
    # The lines that passed, in a file of root's own (0600). It's removed at the end of this function.
    lines="$(mktemp)"; TEMP_FILES+=("$lines")
    LEFT_OUT=0
    if [ "${#WORKSPACE_ROOTS[@]}" -eq 0 ] && existing_readable; then
        if ! LEFT_OUT="$(bot_tool cat "$BOT_CONFIG" | /usr/bin/python3 -I -c "$PLAIN_LINES" "$lines")" \
                || ! [[ "$LEFT_OUT" =~ ^[0-9]+$ ]]; then
            [ "$LEFT_OUT" != long ] \
                || die "the existing Bot's settings are longer than 64 KiB ($BOT_CONFIG), so they aren't used. Nothing that runs was touched."
            die "the existing Bot's settings couldn't be read to the end ($BOT_CONFIG). Nothing that runs was touched."
        fi
    fi
    {
        say "# The settings of the console's own Bot. deploy/console/install.sh writes this file, and every run writes it again."
        if [ "${#WORKSPACE_ROOTS[@]}" -gt 0 ]; then
            # There are no settings of an existing Bot. The roots are the ones named with --workspace-root, and
            # everything else is the Bot's default. (With --only-bot that goes for WAND_WATCH_UNITS and
            # WAND_MAX_CONCURRENT_TURNS too.)
            if [ "$ONLY_BOT" = yes ]; then
                say "# State: this user's only Bot on this machine."
            else
                say "# State: a trial beside another Bot of this user (install.sh without --only-bot)."
            fi
            say "# First the workspace roots given to install.sh (--workspace-root), then this Bot's own settings."
            say "WAND_WORKSPACE_ROOTS=$(IFS=,; printf '%s' "${WORKSPACE_ROOTS[*]}")"
        elif [ "$ONLY_BOT" = yes ]; then
            say "# State: this user's only Bot on this machine (install.sh --only-bot)."
        else
            say "# State: a trial beside the existing Bot (install.sh without --only-bot)."
        fi
        if [ "${#WORKSPACE_ROOTS[@]}" -eq 0 ]; then
            say "# First what it shares with the existing Bot (copied from that Bot's config.env), then its own"
            say "# settings. If a name is there twice, the later line wins."
        fi
        # LC_ALL=C: a byte is a character, and white space is what it is in ASCII, whoever started this run. (A
        # terminal has its user's locale, an update from the page has none.)
        if [ "$ONLY_BOT" = yes ]; then
            LC_ALL=C grep -E "$ASSIGNMENT" "$lines" | LC_ALL=C grep -Ev "$OWN_KEYS" || true
        else
            LC_ALL=C grep -E "$ASSIGNMENT" "$lines" | LC_ALL=C grep -Ev "$OWN_KEYS" \
                | LC_ALL=C grep -Ev "$MACHINE_KEYS" || true
        fi
        say "# This Bot's own settings."
        say "WAND_KEYFILE=$ETC/keyfile"
        say "WAND_ALLOWED_STREAM_IDS=1"
        say "WAND_ALLOWED_USER_IDS=$(seq -s, "$PEOPLE_FIRST" "$PEOPLE_LAST")"
        say "WAND_STATE_DIR=$BOT_DIR/state"
        say "WAND_DATA_DIR=$BOT_DIR/data"
        # Each CLI keeps its own slash commands. The Bot's are /bot ….
        say "WAND_NATIVE_SLASH=1"
        # The Bot answers the service's questions about the CLIs' records.
        say "WAND_CONSOLE_LINK=1"
        # The repository the versions are taken from. The Bot reads there what is new, for the row "Version" in
        # the page. It only reads: root takes a version by its name alone and checks the hashes.
        say "WAND_CONSOLE_REPO=$REPO"
        # The files the Bot sends go through the service, which takes 50 MB a file (nginx-site.conf.in).
        say "WAND_MAX_UPLOAD_MB=50"
        # The Bot beside the page speaks the page's language (2027-01-01: --language zh gave a Chinese page with a
        # Bot that went on in English until told in each chat). Only when its user's own lines above set none:
        # a line WAND_DEFAULT_LANGUAGE there is that user's choice, and it stays. A chat that was told its
        # language with /language keeps it either way.
        if ! LC_ALL=C grep -Eq '^[[:space:]]*(export[[:space:]]+)?(WAND|ZCB)_DEFAULT_LANGUAGE=' "$lines"; then
            say "WAND_DEFAULT_LANGUAGE=$(page_language)"
        fi
        if [ "$ONLY_BOT" != yes ]; then
            # A trial. Only the existing Bot announces failed units.
            say "WAND_WATCH_UNITS="
            # Two turns at once: this Bot runs beside the existing one, and the memory limits of the two units
            # together are already more than a small server has.
            say "WAND_MAX_CONCURRENT_TURNS=2"
        fi
    } > "$1"
    rm -f -- "$lines"
}
# The line of a settings file that counts for a setting, as the Bot reads the file (config.new_names): the last one
# with the name WAND_NAME, or, if there's none, the last one with the old name, ZCB_NAME.
setting() {   # setting NAME FILE
    local prefix found=""
    for prefix in WAND ZCB; do
        found="$(grep -E "^[[:space:]]*(export[[:space:]]+)?${prefix}_$1=" "$2" | tail -n 1 || true)"
        [ -z "$found" ] || break
    done
    printf '%s' "$found"
}
# How many units the console's Bot will watch: the WAND_WATCH_UNITS line of its settings, split as the Bot
# splits it. The checks show the number and no name.
watched_units() {   # watched_units FILE
    local line value units=()
    line="$(setting WATCH_UNITS "$1")"
    value="${line#*=}"
    value="${value%\"}"; value="${value#\"}"; value="${value%\'}"; value="${value#\'}"
    read -r -a units <<< "${value//,/ }" || true
    printf '%s\n' "${#units[@]}"
}
# systemd is only asked about the existing Bot's unit. Nothing is done to it.
existing_runs() { unit_runs "$EXISTING_UNIT"; }
existing_starts_at_boot() {
    case "$(systemctl is-enabled "$EXISTING_UNIT" 2>/dev/null || true)" in
        enabled|enabled-runtime|linked|linked-runtime|alias) return 0 ;;
        *) return 1 ;;
    esac
}

# The workspace roots the Bot will use: the WAND_WORKSPACE_ROOTS line of its settings, split as the Bot splits it.
# The Bot's unit makes them writable, and the service's unit hides them.
ROOTS=(); ROOTS_PROBLEM=""; WATCHED=""
# Whose roots the problems below are about: the existing Bot's, or the ones given with --workspace-root.
ROOTS_OF="of the existing Bot"; ROOTS_MANY=""
if [ "${#WORKSPACE_ROOTS[@]}" -gt 0 ]; then ROOTS_OF="given with --workspace-root"; ROOTS_MANY="--workspace-root names"; fi
read_roots() {   # read_roots FILE
    local line value root needed OPT_RESOLVED VAR_RESOLVED
    OPT_RESOLVED="$(realpath -m -- "$OPT" 2>/dev/null || printf '%s' "$OPT")"
    VAR_RESOLVED="$(realpath -m -- "$VAR" 2>/dev/null || printf '%s' "$VAR")"
    line="$(setting WORKSPACE_ROOTS "$1")"
    # The value as the Bot reads it (config.load_env_file): without the white space around it, then without one
    # pair of quotes, the same at both ends. (The only white space here is spaces: PLAIN_LINES lets no other in.)
    value="${line#*=}"
    value="${value#"${value%%[! ]*}"}"; value="${value%"${value##*[! ]}"}"
    if [ "${#value}" -ge 2 ] && [ "${value:0:1}" = "${value: -1}" ] && [[ "${value:0:1}" == [\"\'] ]]; then
        value="${value:1:${#value}-2}"
    fi
    # Split as the Bot splits it (config._workspace_roots): only at "," and ":", without the white space around a
    # piece and without empty pieces. A space inside a piece stays in it, and SAFE_PATH below refuses it. If spaces
    # split it here too, "/srv/a /var/www" would be two roots here and one to the Bot.
    local pieces=() piece
    IFS=',:' read -r -a pieces <<< "$value" || true
    ROOTS=()
    for piece in "${pieces[@]}"; do
        piece="${piece#"${piece%%[! ]*}"}"; piece="${piece%"${piece##*[! ]}"}"
        [ -z "$piece" ] || ROOTS+=("$piece")
    done
    # The Bot refuses a line that names no root. And there's a limit to how many a unit file can hold: systemd
    # refuses a line over 1 MiB, which would only show after the stop, and for the previous version as well.
    if [ -n "$line" ] && [ "${#ROOTS[@]}" -eq 0 ]; then
        ROOTS_PROBLEM="the existing Bot's WAND_WORKSPACE_ROOTS doesn't name a directory, and the Bot refuses that"
    elif [ "${#ROOTS[@]}" -gt 64 ]; then
        ROOTS_PROBLEM="${ROOTS_MANY:-the existing Bot has} more than 64 workspace roots"
    fi
    for root in "${ROOTS[@]}"; do
        if [ "${#root}" -gt 512 ]; then
            ROOTS_PROBLEM="a workspace root $ROOTS_OF is longer than 512 characters"
            continue
        fi
        if ! [[ "$root" =~ $SAFE_PATH ]]; then
            ROOTS_PROBLEM="a workspace root $ROOTS_OF isn't an absolute path made of letters, digits and ._/+- only, and a unit file can't hold it"
        fi
        # The path must be the real one: resolved as the Bot's user, it must come out as it was written. If there's
        # a link on the way, systemd makes the place it leads to writable to the Bot and hides it from the service,
        # whatever the text says.
        # A part that doesn't exist yet is taken as it's written (realpath -m), and the Bot's own check says
        # whether the root must exist. No check here can stop somebody from putting a link there after the
        # installation (agents and Bot are one user). (This comes first because the checks of the text below say
        # more, where they apply.)
        if [ "$CAN_BE_BOT" = yes ] && [[ "$root" =~ $SAFE_PATH ]] \
                && [ "$(bot_tool realpath -m -- "$root" 2>/dev/null || true)" != "${root%/}" ]; then
            ROOTS_PROBLEM="a workspace root $ROOTS_OF leads somewhere else: there's a link in its path, and systemd would follow it. Name the real path"
        fi
        # The comparisons below look at the text, but systemd resolves the path. So a root must be written the way
        # it resolves, without ".", ".." or two slashes in a row. The text /tmp/../opt/coding-wand-console doesn't begin
        # with /opt/coding-wand-console, and yet the unit would make that directory writable to the Bot and hide it from
        # the service. One slash at the end changes nothing and is taken off below.
        if [ "$root" = / ] || [[ "$root" == *//* ]] || [[ "$root" =~ $DOTTED ]]; then
            ROOTS_PROBLEM="a workspace root $ROOTS_OF is \"/\", or its path has a \".\", a \"..\" or two slashes in a row in it. systemd would resolve that to another path than the one the checks see. Write the path without them"
        fi
        # A root that holds one of these places would hide it from the service, which needs it. A root inside one of
        # them would hide a part of it (the service's own directory, say; or, with /bin, which is a link to
        # /usr/bin, the service's interpreter). The unit then wouldn't start, for this version and the previous one
        # alike. It would also let the Bot write in a place that is root's.
        # /var isn't in the list, because people do work in /var/www and the like. /srv, /home, /mnt, /media and
        # /tmp are allowed.
        # $OPT and $VAR are there a second time as they resolve. They can be links to another disk, and a root that
        # holds that place, or lies inside it, hides the directories just the same.
        for needed in "$OPT" "$VAR" "$OPT_RESOLVED" "$VAR_RESOLVED" \
                /bin /sbin /lib /lib64 /usr /etc /dev /proc /sys /boot /root /run /opt; do
            case "$needed/" in "${root%/}"/*) ROOTS_PROBLEM="a workspace root $ROOTS_OF has $needed in it. Choose another directory" ;; esac
            case "${root%/}/" in "$needed"/*) ROOTS_PROBLEM="a workspace root $ROOTS_OF is inside $needed. Choose another directory" ;; esac
        done
    done
}

# ---- Rendering --------------------------------------------------------------------------------------------------
RWPATHS=""; HIDDEN=""; ACME_ONLY=no; HIDE_PATHS=""
render() {   # render TEMPLATE FILE: fill in the @NAME@ placeholders
    local line new value
    # If a value held a placeholder itself, a later replacement of this loop would fill it in. A workspace root
    # /srv/work/@LISTEN4@ would become /srv/work/443 in the service's InaccessiblePaths=, and the directory that
    # should be hidden wouldn't be. SAFE_PATH keeps "@" out of the paths. This checks every value, wherever it's from.
    for value in "$NGINX_USER" "$SERVICE_USER" "$SERVICE_UNIT" "$BOT_UNIT" "$NFT_TABLE" "$BOT_USER" "$BOT_GROUP" \
            "$BOT_HOME" "$OPT" "$INSTANCE" "$ETC" "$BOT_DIR" "$RWPATHS" "$HIDDEN" "$HOST" "$PHONE_HOST" \
            "$PHONE_PORT" "$BOT_HOST" "$BOT_PORT" "$CERT_DIR" "$RELEASE_UNIT" "$RELEASE_PATH_UNIT" "$NGINX_LOG" "$REQUEST" "$REMOTE_PORT" "$ACME_WEBROOT" "$HIDE_PATHS"; do
        if [[ "$value" =~ @[A-Z0-9_]+@ ]]; then
            die "a value that goes into the units or the site has a placeholder (@NAME@) in it"
        fi
    done
    new_beside "$2"; new="$MADE"
    while IFS= read -r line || [ -n "$line" ]; do
        # Lines with @OWN_ACME@ in front are the site's own port-80 server. They're there only on a machine where no
        # other server answers the certificate check. With ACME_ONLY=yes there's nothing else: that's the site while
        # the first certificate is asked for, because the rest names files that aren't there yet.
        if [[ "$line" == @OWN_ACME@* ]]; then
            [ "$ACME_OWN" = yes ] || continue
            line="${line#@OWN_ACME@}"
        elif [ "$ACME_ONLY" = yes ]; then
            continue
        fi
        # --no-http2 takes `http2` out of the `listen` lines, and takes out the one setting that is only for HTTP/2.
        if [ "$HTTP2" = no ]; then
            line="${line/% ssl http2;/ ssl;}"
            if [[ "$line" == "    http2_"* ]]; then line="    # (Left out: this site was installed without HTTP/2, install.sh --no-http2.)"; fi
        fi
        # @HIDE@ in front: the directories named with --hide. There only when there are any.
        if [[ "$line" == @HIDE@* ]]; then
            [ -n "$HIDE_PATHS" ] || continue
            line="${line#@HIDE@}"
        fi
        # @BOT@ in front: there only when the Bot is on this machine. @NO_BOT@: only with --no-bot. These come
        # before the marks for --machines, because a line can have one of each.
        if [[ "$line" == @BOT@* ]]; then
            [ "$LOCAL_BOT" = yes ] || continue
            line="${line//@BOT@/}"
        elif [[ "$line" == @NO_BOT@* ]]; then
            [ "$LOCAL_BOT" = no ] || continue
            line="${line//@NO_BOT@/}"
        fi
        # @MACHINES@ in front: there only with --machines. @NO_MACHINES@: only without it. So without that word,
        # nothing about other machines is in any file.
        if [[ "$line" == @MACHINES@* ]]; then
            [ "$MACHINES" = yes ] || continue
            line="${line#@MACHINES@}"
        elif [[ "$line" == @NO_MACHINES@* ]]; then
            [ "$MACHINES" = no ] || continue
            line="${line#@NO_MACHINES@}"
        fi
        # Lines with @NGINX_USER@ in them (the rules for the phone listener and the way in for Bots elsewhere) are
        # there only when nginx's user is known.
        if [[ "$line" == *@NGINX_USER@* ]]; then
            [ -n "$NGINX_USER" ] || continue
            line="${line//@NGINX_USER@/$NGINX_USER}"
        fi
        line="${line//@SERVICE_USER@/$SERVICE_USER}"; line="${line//@SERVICE_UNIT@/$SERVICE_UNIT}"
        line="${line//@BOT_UNIT@/$BOT_UNIT}";         line="${line//@NFT_TABLE@/$NFT_TABLE}"
        line="${line//@BOT_USER@/$BOT_USER}";         line="${line//@BOT_GROUP@/$BOT_GROUP}"
        line="${line//@BOT_HOME@/$BOT_HOME}";         line="${line//@OPT@/$OPT}"
        line="${line//@INSTANCE@/$INSTANCE}";         line="${line//@ETC@/$ETC}"
        line="${line//@BOT_DIR@/$BOT_DIR}";           line="${line//@RWPATHS@/$RWPATHS}"
        line="${line//@HIDDEN@/$HIDDEN}";             line="${line//@HOST@/$HOST}"
        line="${line//@PHONE_HOST@/$PHONE_HOST}";     line="${line//@PHONE_PORT@/$PHONE_PORT}"
        line="${line//@BOT_HOST@/$BOT_HOST}";         line="${line//@BOT_PORT@/$BOT_PORT}"
        line="${line//@CERT_DIR@/$CERT_DIR}";         line="${line//@REQUEST@/$REQUEST}"
        line="${line//@REMOTE_PORT@/$REMOTE_PORT}";   line="${line//@ACME_ROOT@/$ACME_WEBROOT}"
        line="${line//@HIDE_PATHS@/$HIDE_PATHS}";     line="${line//@NGINX_LOG@/$NGINX_LOG}"
        line="${line//@RELEASE_UNIT@/$RELEASE_UNIT}"; line="${line//@RELEASE_PATH_UNIT@/$RELEASE_PATH_UNIT}"
        line="${line//@LISTEN4@/443}";                line="${line//@LISTEN6@/[::]:443}"
        printf '%s\n' "$line"
    done < "$1" > "$new"
    into_place "$new" "$2"
}
# What render_all writes, except for the Bot's settings.
RENDERS=("$SERVICE_UNIT" "$BOT_UNIT" "$FIREWALL_UNIT" "$RELEASE_UNIT" "$RELEASE_PATH_UNIT" firewall.nft nginx-site.conf)
if [ "$LOCAL_BOT" = no ]; then RENDERS=("$SERVICE_UNIT" "$FIREWALL_UNIT" firewall.nft nginx-site.conf); fi
render_settings() {   # render_settings DIR: the Bot's settings, and what the units take from them
    local dir="$1" root new
    # 0600 from the moment it's made, and under a new name (new_beside). It holds lines of the existing Bot, keys
    # among them, and --render writes into a directory that others may be able to enter, where somebody may have
    # put a link with this name.
    new_beside "$dir/bot.env"; new="$MADE"
    write_bot_env "$new"
    into_place "$new" "$dir/bot.env"
    read_roots "$dir/bot.env"
    [ -z "$ROOTS_PROBLEM" ] || die "$ROOTS_PROBLEM"
    RWPATHS="$BOT_HOME /tmp /var/tmp $BOT_DIR"; HIDDEN=""
    # "-": a root that doesn't exist (yet) must not stop a unit from starting.
    for root in "${ROOTS[@]}"; do RWPATHS="$RWPATHS -$root"; HIDDEN="$HIDDEN -$root"; done
    HIDDEN="${HIDDEN# }"
}
render_all() {   # render_all DIR: every file the installer writes from a template, and the Bot's settings
    local dir="$1" root name
    if [ "$LOCAL_BOT" = yes ]; then render_settings "$dir"; fi
    HIDE_PATHS=""
    for root in "${HIDE[@]}"; do HIDE_PATHS="$HIDE_PATHS -$root"; done
    HIDE_PATHS="${HIDE_PATHS# }"
    # The unit templates have the new names, whatever this installation's units are called.
    for name in "${RENDERS[@]}"; do render "$HERE/${name/#"$UNITS_ARE"/coding-wand-console}.in" "$dir/$name"; done
    if (cd "$dir" && grep -lE '@[A-Z0-9_]+@' "${RENDERS[@]}") >/dev/null; then
        die "a template has a placeholder that this script doesn't fill in"
    fi
}

# ---- Checks: everything that can be known before anything is changed --------------------------------------------
PROBLEMS=0
NOTES=()   # what doesn't stop a run but you should read: printed with the checks, and again at the end
ok()      { printf '  ok       %s\n' "$*"; }
bad()     { printf '  PROBLEM  %s\n' "$*"; PROBLEMS=$((PROBLEMS + 1)); }
note()    { printf '  NOTE     %s\n' "$*"; NOTES+=("$*"); }
skipped() { printf '  skipped  %s\n' "$*"; }
# Root checks the version itself. git runs as the repository's owner and only hands out objects. pinned_tree.py,
# which root runs, hashes every commit, tree and file it gets, from COMMIT down, and takes one only if the hash is
# the name it asked for. So it doesn't matter which program answers as git, what the repository's attributes say or
# what is in its object files: other bytes have another name.
# GIT_NO_REPLACE_OBJECTS: after a `git replace`, git would hand out the replacement, which would then be refused.
# With this it hands out the object itself. (Grafts need no such setting. They change a commit's parents, and
# nothing here reads those.)
# pinned_tree [--into DIR]: check the version's paths, and with --into build them in DIR (which must not exist)
# from the bytes that were hashed. PINNED then says how much was checked, or why the version was refused.
PINNED=""
pinned_tree() {
    local path need=()
    for path in "${MUST_HAVE[@]}"; do need+=(--need "$path"); done
    PINNED="$(/usr/bin/python3 -I "$HERE/pinned_tree.py" "$COMMIT" "$@" "${need[@]}" "${TREE_PATHS[@]}" \
        -- "${BOT_RUN[@]}" GIT_NO_REPLACE_OBJECTS=1 git -C "$REPO" cat-file --batch 2>&1)"
}
instance_origin() {
    as_service /usr/bin/python3 -I -c \
        'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("public_origin", ""))' \
        "$INSTANCE/config.json" 2>/dev/null || true
}
# The way in for Bots elsewhere, as it is in the instance's config.json: its port, or 0 (no such setting).
instance_remote() {
    as_service /usr/bin/python3 -I -c \
        'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("remote_bot_port", 0))' \
        "$INSTANCE/config.json" 2>/dev/null || true
}
# ---- The ports of an installation ------------------------------------------------------------------------------
# An instance keeps the ports it was made with in its config.json (phone_port, bot_port, remote_bot_port), and the
# Bot has the bot listener's port in its keyfile (site=). If an installation was made by a version with other ports
# in its layout.sh (as the first versions had), one run of this version moves it, in this order:
#   - The checks. A run that would leave the site and the service on different ports is refused (--site-only, and
#     --no-site where the site is in place). No other process may hold the new ports. The old ones aren't looked
#     at: the running service has them.
#   - Before anything is stopped (step 2): the nginx site of this version, which names the new ports, if the site is
#     in place. From then on nginx hands nothing to a port that any account could take.
#   - Then the service is stopped. The old ports are free now, and nothing leads to them. Step 3 writes the new
#     ports into config.json and the keyfile. Step 5 writes the unit, loads the rules for the new ports, starts the
#     service and looks for it on the new ports only.
# If the run stops before both units were seen running, it writes the old ports back (finish). The previous
# version's installer doesn't write the ports of an instance that exists, so it must find a service that listens
# where its unit, its rules and its site say. To go back by hand later to a version with other ports, first write its
# ports back into config.json and the keyfile.
# instance_ports: "PHONE BOT REMOTE" as they are in the instance's config.json, 0 for one that isn't there.
instance_ports() {
    as_service /usr/bin/python3 -I -c '
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
print(*(value if type(value) is int and value > 0 else 0
        for value in (data.get(name) for name in ("phone_port", "bot_port", "remote_bot_port"))))' \
        "$INSTANCE/config.json" 2>/dev/null || true
}
# read_ports sets WAS_PHONE, WAS_BOT and WAS_REMOTE (0: not there, or not read), and MOVE=yes if one of them isn't
# this version's port.
WAS_PHONE=0; WAS_BOT=0; WAS_REMOTE=0; MOVE=no; WAS_WORDS=""
NO_CERT_SAID="this version uses other ports. The site is linked ($NGINX_LINK), but its certificate is gone ($CERT_DIR/fullchain.pem). So the site can't be moved before the service, and nginx would go on using the old ports, where any account can listen. Remove the link and reload nginx (sudo rm $NGINX_LINK; sudo systemctl reload nginx), or put the certificate back. Then run this again."
read_ports() {
    local said
    WAS_PHONE=0; WAS_BOT=0; WAS_REMOTE=0; MOVE=no; WAS_WORDS=""
    said="$(instance_ports)"
    [[ "$said" =~ ^[0-9]+\ [0-9]+\ [0-9]+$ ]] || return 0
    read -r WAS_PHONE WAS_BOT WAS_REMOTE <<< "$said"
    if [ "$LOCAL_BOT" = no ]; then WAS_BOT=0; fi
    if [ "$WAS_PHONE" != 0 ] && [ "$WAS_PHONE" != "$PHONE_PORT" ]; then MOVE=yes; fi
    if [ "$WAS_BOT" != 0 ] && [ "$WAS_BOT" != "$BOT_PORT" ]; then MOVE=yes; fi
    if [ "$WAS_REMOTE" != 0 ] && [ "$WAS_REMOTE" != "$REMOTE_PORT" ]; then MOVE=yes; fi
    for said in "$WAS_PHONE" "$WAS_BOT" "$WAS_REMOTE"; do
        [ "$said" = 0 ] || WAS_WORDS="$WAS_WORDS${WAS_WORDS:+, }$said"
    done
}
# Does the instance have a Bot of its own beside it? yes (also when its config.json doesn't say) or no.
instance_local_bot() {
    as_service /usr/bin/python3 -I -c \
        'import json, sys; print("no" if json.load(open(sys.argv[1], encoding="utf-8")).get("local_bot", True) is False else "yes")' \
        "$INSTANCE/config.json" 2>/dev/null || true
}
preflight() {
    local path tool mode dropins=() tools=(python3 getent)
    say "Checks (these change nothing):"
    for path in "${BROUGHT[@]}"; do
        [ -f "$HERE/$path" ] || bad "$path is missing beside this script"
    done
    if [ "$SITE" != only ]; then tools+=(systemctl runuser useradd git tar ss install flock cp find sha256sum seq realpath timeout); fi
    if [ "$SITE" != no ]; then tools+=(systemctl nginx openssl curl); fi
    for tool in "${tools[@]}"; do
        command -v "$tool" >/dev/null 2>&1 || bad "$tool isn't installed on this system"
    done
    if /usr/bin/python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
        ok "the system's Python is 3.12 or newer (the service runs on it)"
    else
        bad "/usr/bin/python3 is missing or older than 3.12, and the service needs that version or a newer one"
    fi

    if [ "$SITE" != only ] && [ "$LOCAL_BOT" = no ]; then
        # The console in a container uses the same names for its data, its firewall unit and its admin command. (Its
        # setup refuses a machine with this installation, too.)
        [ ! -e "$VAR/compose.yaml" ] || bad "a console in a container is set up here ($VAR/compose.yaml; deploy/console/container/README.md). Its firewall unit and its admin command have the same names as this one's. Remove it first, and move $VAR away"
        ok "--no-bot: the console alone. Nothing of a Bot is looked at, installed or started here. Bots on other machines come in through https://$HOST/api/v1/ to the service's port $REMOTE_PORT, and only nginx's user and root may connect to that port (--no-bot includes --machines)"
        temp_dir
        if path="$( (render_all "$MADE") 2>&1 >/dev/null )"; then
            ok "the units, the rule and the site can be written, with every placeholder filled in"
        else
            bad "${path#Stopped: }"
        fi
    elif [ "$SITE" != only ]; then
        # The Bot's user. Nobody else may get into that user's home: the CLIs' logins and records are there.
        if [ -z "$BOT_HOME" ] || [ -z "$BOT_GROUP" ]; then
            bad "there's no user $BOT_USER (--bot-user)"
        elif [ "$BOT_USER" = root ] || [ "$BOT_USER" = "$SERVICE_USER" ]; then
            bad "the Bot can't run as $BOT_USER. Name the user who owns the CLI logins: --bot-user USER"
        elif ! [[ "$BOT_HOME" =~ $SAFE_PATH ]]; then
            bad "the home directory of $BOT_USER isn't an absolute path made of letters, digits and ._/+- only, and a unit file can't hold it"
        else
            ok "the Bot runs as $BOT_USER"
            mode="$(stat -c %a "$BOT_HOME" 2>/dev/null || true)"
            if [ -z "$mode" ]; then
                bad "the home directory of $BOT_USER doesn't exist"
            elif [ $(( 8#$mode & 7 )) -ne 0 ]; then
                bad "other users can enter the home directory of $BOT_USER (mode $mode), and so could the service's user. Close it: chmod o-rwx $BOT_HOME"
            else
                ok "no other user can enter the home directory of $BOT_USER"
            fi
        fi
        if [ "${#WORKSPACE_ROOTS[@]}" -gt 0 ]; then
            # You gave these roots yourself, so they may be shown. The Bot's user must be able to enter each of
            # them, or the Bot's own check of its settings would stop the first run at step 4.
            ok "the settings of the console's Bot are written from --workspace-root. No existing Bot's settings are read"
            for path in "${WORKSPACE_ROOTS[@]}"; do
                if [ "$CAN_BE_BOT" != yes ]; then
                    skipped "is $path a directory? Only root or $BOT_USER can look"
                elif ! bot_tool test -d "$path" || ! bot_tool test -x "$path"; then
                    bad "$BOT_USER can't enter $path, or it isn't a directory (--workspace-root). Make it first, as $BOT_USER"
                fi
            done
        fi
        if [ "${#WORKSPACE_ROOTS[@]}" -gt 0 ] || existing_readable; then
            if [ "${#WORKSPACE_ROOTS[@]}" -eq 0 ]; then
                ok "the existing Bot's settings can be read (no value is shown)"
            fi
            temp_file
            write_bot_env "$MADE"
            if [ "$LEFT_OUT" -gt 0 ]; then note "$(left_out_said)"; fi
            read_roots "$MADE"
            if [ -n "$ROOTS_PROBLEM" ]; then bad "$ROOTS_PROBLEM"; else ok "workspace roots named there: ${#ROOTS[@]}"; fi
            WATCHED="$(watched_units "$MADE")"
            # A run writes its files into a directory of root's before anything is stopped. The checks do the same
            # and remove them again, so what would stop a run there shows here already.
            if [ -z "$ROOTS_PROBLEM" ]; then
                temp_dir
                if path="$( (render_all "$MADE") 2>&1 >/dev/null )"; then
                    ok "the units, the rule and the site can be written, with every placeholder filled in"
                else
                    bad "${path#Stopped: }"
                fi
            fi
        elif [ "$CAN_BE_BOT" = yes ]; then
            bad "the existing Bot's settings aren't at $BOT_CONFIG. Say where they are: --bot-config FILE. If there's no other Bot on this machine, name the directories the agents work in instead: --workspace-root DIR, once for each"
        else
            skipped "the existing Bot's settings: only root or $BOT_USER can read them"
        fi

        # The two states (see MACHINE_KEYS above). Exactly one Bot of this user should have the machine's duties.
        # Two would both announce a failed backup, and would together run more turns than the memory allows. With
        # none, nobody would hear of a failed backup.
        if [ "$NO_EXISTING" = yes ]; then
            ok "no other Bot is installed here ($EXISTING_UNIT). The console's Bot is this user's only Bot, as with --only-bot"
        elif [ "$ONLY_BOT" = yes ]; then
            if existing_runs; then
                bad "you gave --only-bot, but the existing Bot ($EXISTING_UNIT) is running. Both would have the machine's duties (the unit watcher, the full number of turns at once), and both would drive the sessions that were moved. Stop and disable it first (sudo systemctl disable --now $EXISTING_UNIT), or leave --only-bot out"
            else
                ok "the existing Bot ($EXISTING_UNIT) isn't running. The console's Bot is the only one, with that Bot's number of turns at once${WATCHED:+ and its unit watcher (units: $WATCHED)}"
                if existing_starts_at_boot; then
                    note "$EXISTING_UNIT is stopped but still enabled. At the next boot it would start again beside the console's Bot, and both would have the machine's duties and the moved sessions. Disable it: sudo systemctl disable $EXISTING_UNIT. If you go back later, enable it again"
                fi
            fi
        elif existing_runs; then
            ok "a trial: the console's Bot runs beside the existing Bot ($EXISTING_UNIT), which keeps the machine's duties. The console's Bot runs two turns at once"
        else
            note "the existing Bot ($EXISTING_UNIT) isn't running, and you didn't give --only-bot. So the console's Bot is set up as a trial: no Bot watches the units, and only two turns run at once. If the console's Bot is the only one now, run this again with --only-bot"
        fi
        # A drop-in of the existing unit can set something too (an Environment= line, say). That isn't in the
        # settings file, so it isn't carried over. The files are counted here and not read.
        if [ "$NO_EXISTING" != yes ]; then
            read -r -a dropins <<< "$(systemctl show -p DropInPaths --value "$EXISTING_UNIT" 2>/dev/null || true)" || true
        fi
        if [ "${#dropins[@]}" -gt 0 ]; then
            note "$EXISTING_UNIT has drop-in files (${#dropins[@]}). What they set doesn't reach the console's Bot. Read them (systemctl cat $EXISTING_UNIT) and see whether its unit needs the same"
        fi
    fi
    if [ "$SITE" != only ]; then
        # The version.
        if [[ "$COMMIT" =~ ^[0-9a-f]{64}$ ]]; then
            bad "this script's COMMIT= line has a name of 64 digits (SHA-256), but a version is named by its SHA-1 name of 40 digits"
        elif ! [[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || [ "$COMMIT" = 0000000000000000000000000000000000000000 ]; then
            bad "this script doesn't name a version yet (its COMMIT= line). Name one: --version SHA --repo DIR"
        elif [ -z "$GIT_USER" ]; then
            bad "$NO_GIT_USER"
        elif [ "$CAN_ASK_GIT" != yes ]; then
            skipped "the version ${COMMIT:0:12}: only $([ "$GIT_USER" = root ] || echo "root or ")$GIT_USER can ask the repository"
        elif pinned_tree; then
            ok "the repository has the version ${COMMIT:0:12}: $PINNED"
        else
            bad "the version ${COMMIT:0:12} can't be taken from the repository $REPO (--repo): $PINNED"
        fi
        # The repository's path becomes a line of the Bot's settings (WAND_CONSOLE_REPO).
        [[ "$REPO" =~ $SAFE_PATH ]] || [ "$LOCAL_BOT" = no ] || bad "the repository's path (--repo) must be an absolute path made of letters, digits and ._/+- only, because it goes into the Bot's settings as one line"
        # The environment is among the files of the Bot's user, so that user looks at it, as at everything there.
        # Root would follow any link, and what it found would end up in the status, which everybody may read.
        if [ "$LOCAL_BOT" = no ]; then
            :   # the service runs on the system's Python alone
        elif [ "$CAN_BE_BOT" != yes ]; then
            skipped "the virtual environment: only root or $BOT_USER can try it"
        elif ! bot_tool test -x "$VENV/bin/python"; then
            bad "there's no virtual environment at $VENV. Make it (python3 -m venv .venv && .venv/bin/pip install -e . in the repository, as $BOT_USER), or say where it is: --venv DIR"
        elif as_bot "$VENV/bin/python" -c "import sys, $BOT_NEEDS; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1; then
            ok "the virtual environment can run the Bot (Python 3.12 or newer, with the Bot's packages)"
        else
            bad "the virtual environment at $VENV can't run the Bot. It needs Python 3.12 or newer and the Bot's packages (pip install -e . in the repository puts them there)"
        fi

        # The ports must be free, or this service must have them already. They count as its own in every state in
        # which the unit will run again by itself: a service that doesn't stay up holds its ports on and off, and
        # the run that goes back to the previous version must not take it for another program.
        # While it runs, root looks at who holds the ports before anything is stopped, as step 5 does later. If
        # another process held one as well, step 5 would give up after the stop, the run that goes back would
        # refuse, and nothing would run. Found here, the run stops while the old version still runs. A port that
        # nobody holds is fine: the unit may be between two starts. Without root, ss doesn't name the processes.
        # If the instance has other ports than this version ("The ports of an installation", above), the running
        # service holds those, and this version's ports are checked in the same way.
        if is_root && id "$SERVICE_USER" >/dev/null 2>&1 && as_service test -e "$INSTANCE/config.json"; then read_ports; fi
        if [ "$MOVE" = yes ]; then
            ok "the installed console has the ports of an earlier version ($WAS_WORDS). This run moves it to $PORT_WORDS, where only root and the service's unit can listen (first the site, if it's in place, then the service, its rules and the Bot's keyfile)"
        fi
        if unit_runs "$SERVICE_UNIT" && ! is_root; then
            skipped "the console service is running. Only root can see which process holds ports $PORT_WORDS"
        elif unit_runs "$SERVICE_UNIT"; then
            HELD_BY="$(systemctl show -p MainPID --value "$SERVICE_UNIT" 2>/dev/null || true)"
            SHARED=no
            for path in "${PORTS[@]}"; do
                if [ -n "$(listeners "$path" | grep -vxF "pid=$HELD_BY" || true)" ]; then
                    SHARED=yes
                    bad "another process holds port $path beside the console service (sudo ss -ltnp 'sport = :$path' names it). The new version couldn't listen there once the service is stopped. Stop that process first. Nothing was stopped"
                fi
            done
            if [ "$SHARED" = no ] && [ "$MOVE" = yes ]; then ok "the console service is running on its old ports, and no other process holds ports $PORT_WORDS"
            elif [ "$SHARED" = no ]; then ok "the console service is running, and ports $PORT_WORDS are its own"; fi
        else
            for path in "${PORTS[@]}"; do
                if listening "$path"; then bad "another program has port $path (sudo ss -ltnp 'sport = :$path' names it). Stop it first"; else ok "port $path is free"; fi
            done
        fi
        # Who may listen on them? By default the kernel lets everybody listen from 1024 up. A machine can be set
        # lower (for containers without root, say), and then these ports are like any other. That isn't refused, but
        # the checks say so, as they do for a machine without nft.
        START="$(cat "$UNPRIVILEGED_FROM" 2>/dev/null || true)"
        if [[ "$START" =~ ^[0-9]+$ ]]; then
            LOW=""
            for path in "${PORTS[@]}"; do
                if [ "$START" -le "$path" ]; then LOW="$LOW${LOW:+, }$path"; fi
            done
            if [ -n "$LOW" ]; then
                note "this machine lets every account listen on the ports from $START up (net.ipv4.ip_unprivileged_port_start; the kernel's own setting is 1024). That includes these ports of the service: $LOW. Whenever the service isn't listening there (an update, a restart, a boot), any local account can, and nginx then hands that account's process what is meant for the service: people's session cookies, the digits of a login and a Bot's key. Set it back to 1024 (sudo sysctl -w net.ipv4.ip_unprivileged_port_start=1024, and in /etc/sysctl.d), or keep accounts you don't trust off this machine"
            else
                ok "only root and the service's unit can listen on ports $PORT_WORDS (other accounts can listen only from port $START up)"
            fi
        fi
        if ! command -v nft >/dev/null 2>&1 && [ "$LOCAL_BOT" = no ]; then
            skipped "nft isn't installed on this system, so every local user can connect to the service's two ports"
        elif ! command -v nft >/dev/null 2>&1; then
            skipped "nft isn't installed on this system. Only the Bot's key guards the Bot's port, and every local user can connect to the page's port"
        else
            if [ "$LOCAL_BOT" = yes ]; then ok "nft is there: only $BOT_USER will be able to connect to the Bot's port"; else ok "nft is there"; fi
            if [ -n "$NGINX_USER" ] && ! id -u "$NGINX_USER" >/dev/null 2>&1; then
                bad "there's no user $NGINX_USER (--nginx-user)"
            elif [ -n "$NGINX_USER" ]; then
                ok "nginx's workers run as $NGINX_USER: only $NGINX_USER and root will be able to connect to the page's port"
            elif [ "$NGINX_ASKED" = yes ]; then
                note "nginx doesn't say who its workers run as (there's no user line in what nginx -T prints), so every local user of this machine will be able to connect to the page's port. Name the user: --nginx-user USER"
            elif is_root; then
                skipped "nginx isn't installed on this system. Nothing is in front of the page's port, and no rule is made for it"
            else
                skipped "who do nginx's workers run as? Only root can ask nginx. The rule for the page's port is made when root runs this (or name the user: --nginx-user USER)"
            fi
        fi
        if [ -n "$LANGUAGE" ]; then
            ok "--language: a new instance is made in $LANGUAGE (one that is there already keeps the language in its config.json)"
        fi
        if [ "${#HIDE[@]}" -gt 0 ]; then
            ok "--hide: the console service won't see ${HIDE[*]}"
        fi
        if [ "$MACHINES" = yes ] && [ "$LOCAL_BOT" = yes ]; then
            ok "--machines: Bots on other machines come in through https://$HOST/api/v1/ to the service's port $REMOTE_PORT, and only nginx's user and root may connect to that port (docs/CONSOLE.md, \"Another computer in the same page\")"
        fi
    fi

    # An instance that exists keeps the host name it was set up with, and the site is for that name. The instance
    # belongs to the service's user, so that user looks at it.
    if ! is_root; then
        skipped "is there an instance already, and for which host name? Only root can look"
    elif id "$SERVICE_USER" >/dev/null 2>&1 && as_service test -e "$INSTANCE/config.json"; then
        if [ "$(instance_origin)" = "https://$HOST" ]; then
            ok "the instance in $INSTANCE was set up for this host name"
        else
            bad "the instance in $INSTANCE was set up for another host name. Give that one with --host (it's public_origin in its config.json)"
        fi
        # An instance keeps the kind it was made as, with a Bot or without (local_bot in its config.json).
        KIND="$(instance_local_bot)"
        if [ "$LOCAL_BOT" = no ] && [ "$KIND" = yes ]; then
            bad "the console installed here has a Bot of its own beside it, and you can't turn one kind of installation into the other. Run this without --no-bot"
        elif [ "$LOCAL_BOT" = yes ] && [ "$KIND" = no ]; then
            bad "the console installed here was made without a Bot, and you can't turn one kind of installation into the other. Run this with --no-bot"
        # This version has other ports. A run for the site alone would put a site for the new ports in front of a
        # service on the old ones. A run that leaves the site alone would put a service on the new ports behind a
        # site that names the old ones, where any account can listen.
        elif [ "$SITE" = only ] && { read_ports; [ "$MOVE" = yes ]; }; then
            bad "the installed console has the ports of an earlier version ($WAS_WORDS), and --site-only would leave the service on them. Run this once without --site-only"
        elif [ "$SITE" = no ] && [ "$MOVE" = yes ] && [ -L "$NGINX_LINK" ]; then
            bad "the installed console has the ports of an earlier version ($WAS_WORDS), and its site is in place. With --no-site, the site would go on using those ports after the service has left them, and any account of this machine could listen there. Run this without --no-site"
        # A run for the site alone doesn't write the service's settings, so its words must match what is in them.
        elif [ "$SITE" = only ]; then
            REMOTE_NOW="$(instance_remote)"; REMOTE_NOW="${REMOTE_NOW:-0}"
            if [ "$MACHINES" = yes ] && [ "$REMOTE_NOW" != "$REMOTE_PORT" ]; then
                bad "you gave --machines with --site-only, but the service has no port for Bots on other machines yet. Run this without --site-only"
            elif [ "$MACHINES" = no ] && [ "$REMOTE_NOW" != 0 ]; then
                bad "the service lets Bots on other machines in, and this site would shut them out. Give --machines"
            fi
        fi
    fi

    if [ "$SITE" != no ]; then
        for path in "$(dirname "$NGINX_SITE")" "$(dirname "$NGINX_LINK")"; do
            [ -d "$path" ] || bad "there's no $path, where nginx should have its sites"
        done
        if [ "$SITE" = only ] && [ ! -f "$UNIT_DIR/$SERVICE_UNIT" ]; then
            bad "the console isn't installed yet. Run this without --site-only first"
        fi
        # A run for the site alone records nothing, and the next version is installed with the recorded words. If this
        # one said something else, that installation would switch HTTP/2 on (or off) for the other sites unasked.
        if [ "$SITE" = only ] && is_root && [ -f "$INSTALL_ARGS" ]; then
            if tr '\0' '\n' < "$INSTALL_ARGS" | grep -cxF -e --no-http2 >/dev/null; then HTTP2_RECORDED=no; else HTTP2_RECORDED=yes; fi
            if [ "$HTTP2" = no ] && [ "$HTTP2_RECORDED" = yes ]; then
                bad "you gave --no-http2 with --site-only, but the installation was made without --no-http2, so the next update would bring HTTP/2 back. Run this once with --no-http2 and without --site-only"
            elif [ "$HTTP2" = yes ] && [ "$HTTP2_RECORDED" = no ]; then
                bad "the installation was made with --no-http2, and this run would switch HTTP/2 on for the other sites on port 443. Give --no-http2"
            fi
        fi
        # The first site of ours here. Nothing is recorded yet, and before nginx 1.25.1 this site's `listen` lines
        # decide for every site on port 443 whether it speaks HTTP/2. So this looks at the other sites in nginx's
        # whole configuration as nginx prints it, which only root can ask for: their `listen` lines for port 443, and
        # whether those say http2 (or a server says `http2 on;`, the newer way). They're counted and not shown.
        if [ ! -e "$NGINX_SITE" ] && [ ! -L "$NGINX_LINK" ] && command -v nginx >/dev/null 2>&1; then
            if ! is_root; then
                skipped "do the other sites on port 443 use HTTP/2 (--no-http2)? Only root can ask nginx"
            else
                # The comments are taken out and the lines joined, then split again into one directive a line. So a
                # server written on one line is read, and so is a `listen` written over two. Four things are counted:
                # the `listen` lines whose address ends in port 443, the ones of those with `http2`, the ones without
                # `ssl` (a stream server, or a site that isn't an https site, which this isn't about), and every
                # `http2 on;` (it belongs to a server, whatever port that server listens on).
                OTHERS="$(nginx -T 2>/dev/null | sed 's/#.*$//' | tr '\n' ' ' | tr '{};' '\n\n\n' | awk '
                    $1 == "listen" && $2 ~ /(^|:)443$/ {
                        sites++; found = 0; secure = 0
                        for (i = 3; i <= NF; i++) { if ($i == "http2") found = 1; if ($i == "ssl") secure = 1 }
                        with += found; if (!found && !secure) plain++
                    }
                    $1 == "http2" && $2 == "on" { on++ }
                    END { print sites + 0, with + 0, plain + 0, on + 0 }' || true)"
                OTHER_SITES=0; OTHER_HTTP2=0; OTHER_PLAIN=0; OTHER_ON=0
                if [[ "$OTHERS" =~ ^[0-9]+\ [0-9]+\ [0-9]+\ [0-9]+$ ]]; then read -r OTHER_SITES OTHER_HTTP2 OTHER_PLAIN OTHER_ON <<< "$OTHERS"; fi
                if [ "$OTHER_SITES" = 0 ]; then
                    :   # no other site on port 443 (or nginx didn't print its configuration): nothing to match
                elif [ "$OTHER_HTTP2" = "$OTHER_SITES" ]; then
                    # Every line has http2: the other sites use it.
                    if [ "$HTTP2" = no ]; then
                        bad "the other sites on port 443 use HTTP/2 (listen lines: $OTHER_SITES, all with http2). This site would use it too, whatever its own lines say, so --no-http2 would do nothing. Leave it out"
                    else
                        ok "the other sites on port 443 use HTTP/2, as this one will"
                    fi
                elif [ "$OTHER_HTTP2" = 0 ] && [ "$OTHER_PLAIN" = 0 ] && [ "$OTHER_ON" = 0 ]; then
                    # No line has http2, all of them are https sites, and no server switches it on for itself: the
                    # other sites don't use it.
                    if [ "$HTTP2" = yes ]; then
                        bad "the other sites on port 443 don't use HTTP/2 (listen lines: $OTHER_SITES, none with http2). Before nginx 1.25.1, this site would switch it on for all of them. Give --no-http2"
                    else
                        ok "the other sites on port 443 don't use HTTP/2, and neither will this one (--no-http2)"
                    fi
                else
                    # The answer isn't clear: some lines have http2 and some don't, one isn't an https site's, or
                    # there's an `http2 on;` somewhere, perhaps for a server on another port. The checks say so with
                    # the numbers, and the run goes by what you gave.
                    note "nginx's other sites on port 443 don't all do the same about HTTP/2. Listen lines for the port: $OTHER_SITES. With http2: $OTHER_HTTP2. Without ssl: $OTHER_PLAIN. \`http2 on;\` in the whole configuration: $OTHER_ON. Before nginx 1.25.1, a listen line with http2 switches it on for every site on its address and port. This run goes by what you gave ($([ "$HTTP2" = no ] && echo "--no-http2, so this site's lines are without http2" || echo "no --no-http2, so this site's lines have http2")). Look at the lines yourself (sudo nginx -T | grep -nE 'listen|http2'), then give --no-http2 or leave it out"
                fi
            fi
        fi
        # The ports move and the site is linked, but its certificate is gone (deleted, or issued again under another
        # name, while nginx still runs with the site it loaded). The site then can't go in before the service is
        # stopped. Until the certificate and the site follow at the end of the run, nginx would name the old ports,
        # where any account can listen.
        if is_root && [ "$MOVE" = yes ] && [ -L "$NGINX_LINK" ] && [ ! -e "$CERT_DIR/fullchain.pem" ]; then
            bad "$NO_CERT_SAID"
        fi
        if is_root && [ -e "$CERT_DIR/fullchain.pem" ]; then
            ok "a certificate for $HOST is there"
        else
            # A certificate will be asked for. (Without root, this can't see whether there's one already.)
            command -v certbot >/dev/null 2>&1 || bad "certbot isn't installed on this system"
            if [ "$ACME_OWN" = yes ]; then
                ok "no other server here answers the certificate check. The site gets a port-80 server of its own for $HOST, which serves it from $ACME_WEBROOT"
            elif [ -n "$ACME_GIVEN" ]; then
                [ -d "$ACME_WEBROOT" ] || bad "there's no directory $ACME_WEBROOT (--acme-webroot)"
            else
                [ -d "$ACME_WEBROOT" ] || bad "there's no directory $ACME_WEBROOT, where port 80 of this machine should answer the certificate check from. If it's another one, name it: --acme-webroot DIR"
            fi
            if path="$(/usr/bin/python3 -I "$HERE/resolves_here.py" "$HOST" "${PUBLIC_ADDRESSES[@]}" 2>&1)"; then
                ok "DNS: $path"
            else
                bad "DNS: $path"
            fi
        fi
    fi
}

# Writes the ports into the service's config.json (step 3; finish uses it too, to write the old ones back).
# Arguments: PATH PHONE BOT REMOTE. For PHONE and BOT, 0 leaves what is there (with --no-bot there's no bot
# listener). For REMOTE, 0 means none: the setting is taken out, because a version from before there were other
# machines refuses a setting it doesn't know. It prints two words: same or moved for the two listeners, and same,
# set or removed for the way in for Bots elsewhere. A file that is right already isn't written.
PORTS_PY='
import json, os, sys

path, phone, bot, remote = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
with open(path, encoding="utf-8") as handle:
    data = json.load(handle)
if not isinstance(data, dict):
    sys.exit("not a JSON object")
before = json.dumps(data, sort_keys=True)
listeners = "same"
for name, port in (("phone_port", phone), ("bot_port", bot)):
    if port and data.get(name) != port:
        data[name] = port
        listeners = "moved"
way_in = "same"
if remote and data.get("remote_bot_port") != remote:
    data["remote_bot_port"] = remote
    way_in = "set"
elif not remote and "remote_bot_port" in data:
    del data["remote_bot_port"]
    way_in = "removed"
if json.dumps(data, sort_keys=True) != before:
    new = path + ".ports.tmp"
    if os.path.lexists(new):
        os.unlink(new)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        out.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(new, path)
print(listeners, way_in)
'
# Writes the bot listener's address into the Bot's keyfile. Arguments: FILE NEW LINE. The file belongs to the
# Bot's user, lies in a directory of root's and holds the Bot's key. So root follows no link when it reads it,
# reads 64 KiB at most and prints nothing of it. If its line site=http://127.…:PORT isn't LINE, LINE takes its
# place, and the whole file is written to NEW (a file of root's own, which put_file then installs for the Bot's
# user). It prints set, same, or none (no such line: somebody wrote this keyfile by hand, and it's left alone).
KEYFILE_PY='
import os, re, sys

path, new, line = sys.argv[1], sys.argv[2], sys.argv[3].encode()
with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
    data = handle.read(65537)
if len(data) > 65536:
    sys.exit("too long")
lines = data.split(b"\n")
found = changed = False
for index, text in enumerate(lines):
    if re.fullmatch(rb"\s*site\s*=\s*http://127\.\d+\.\d+\.\d+:\d+/?\s*", text):
        found = True
        if text != line:
            lines[index] = line
            changed = True
if changed:
    with open(new, "wb") as out:
        out.write(b"\n".join(lines))
print("set" if changed else "same" if found else "none")
'
# keyfile_names PORT: make the Bot's keyfile name the bot listener on that port. SITE_SAID: set, same or none.
SITE_SAID=""
keyfile_names() {
    local new
    SITE_SAID=""
    temp_file; new="$MADE"
    SITE_SAID="$(/usr/bin/python3 -I -c "$KEYFILE_PY" "$ETC/keyfile" "$new" "site=http://$BOT_HOST:$1" 2>/dev/null)" || return 1
    if [ "$SITE_SAID" = set ]; then put_file "$new" "$ETC/keyfile" 600 "$BOT_USER:$BOT_GROUP"; fi
    rm -f -- "$new"
}

# ---- The steps, by name: what --check lists and what a run that stops reports ---------------------------------
if [ "$ONLY_BOT" = yes ]; then STATE="this user's only Bot on this machine"; else STATE="a trial beside the existing Bot"; fi
if [ "$SITE" != only ] && [ "$LOCAL_BOT" = no ]; then
    STEPS+=("the system user $SERVICE_USER (no login, no home)"
            "the program in $OPT: version ${COMMIT:0:12} of ${TREE_PATHS[*]} (the last is this installer's own directory, and the uninstaller is run from there)"
            "the service's instance in $INSTANCE (made with init, without a Bot of its own), with the port for Bots on other machines in its config.json (remote_bot_port $REMOTE_PORT)"
            "the unit $SERVICE_UNIT in $UNIT_DIR: enabled and started"
            "the admin command $ADMIN"
            "the rules that let only nginx's user and root connect to the page's port $PHONE_HOST:$PHONE_PORT and to $PHONE_HOST:$REMOTE_PORT, the port for Bots on other machines (nft table inet $NFT_TABLE, $FIREWALL_UNIT)")
elif [ "$SITE" != only ]; then
    STEPS+=("the system user $SERVICE_USER (no login, no home)"
            "the program in $OPT: version ${COMMIT:0:12} of ${TREE_PATHS[*]} (the last is this installer's own directory, and the uninstaller is run from there), and a copy of the virtual environment (root's, read-only)"
            "the data directories under $VAR, the service's instance (made with init) and the Bot's own keyfile"
            "the settings of the console's Bot, $ETC/bot.env (the existing Bot's lines, then its own), for $STATE, and links beside them to that Bot's price table and the key of its extra tool server, if it has them"
            "the units $SERVICE_UNIT and $BOT_UNIT in $UNIT_DIR: enabled and started, the service first. With them $RELEASE_PATH_UNIT and $RELEASE_UNIT, which install an update asked for in the page"
            "the admin command $ADMIN"
            "the rules that let only $BOT_USER connect to the Bot's port $BOT_HOST:$BOT_PORT, and only nginx's user and root to the page's port $PHONE_HOST:$PHONE_PORT (nft table inet $NFT_TABLE, $FIREWALL_UNIT)")
    if [ "${#WORKSPACE_ROOTS[@]}" -gt 0 ]; then
        STEPS[3]="the settings of the console's Bot, $ETC/bot.env (the workspace roots given with --workspace-root, then its own), for $STATE"
    fi
    if [ "$MACHINES" = yes ]; then
        STEPS[2]="${STEPS[2]}, with the port for Bots on other machines in the instance's config.json (remote_bot_port $REMOTE_PORT)"
        STEPS[6]="${STEPS[6]}, and the same for $PHONE_HOST:$REMOTE_PORT, the port for Bots on other machines: only nginx's user and root"
    fi
fi
if [ "$SITE" != no ]; then
    if [ "$ACME_OWN" = yes ]; then
        STEPS+=("a certificate for $HOST unless there is one (certbot, through $ACME_WEBROOT; the site's own port-80 server for $HOST serves that directory, and goes in first and alone for this)")
    else
        STEPS+=("a certificate for $HOST (certbot, through $ACME_WEBROOT) unless there is one")
    fi
    STEPS+=("the nginx site $NGINX_SITE, enabled as $NGINX_LINK. nginx is checked and reloaded, and the default site must still be the one it was")
    if [ "$MACHINES" = yes ]; then
        STEPS[${#STEPS[@]}-1]="${STEPS[${#STEPS[@]}-1]}. The site sends /api/v1/ (and a Bot's /user_uploads/) to the port for Bots on other machines"
    fi
fi
step() { printf '\n== %s\n' "${STEPS[$STEPS_DONE]}"; }
done_step() { STEPS_DONE=$((STEPS_DONE + 1)); }

if [ "$MODE" = render ]; then
    [ "$LOCAL_BOT" = no ] || { [ -n "$BOT_HOME" ] && [ -n "$BOT_GROUP" ]; } || die "there's no user $BOT_USER (--bot-user)"
    mkdir -p "$RENDER_DIR"
    render_all "$RENDER_DIR"
    say "Written into $RENDER_DIR: ${RENDERS[*]}$([ "$LOCAL_BOT" = no ] || echo " bot.env"). Nothing else was changed."
    if [ "$LEFT_OUT" -gt 0 ]; then say "Note: $(left_out_said)"; fi
    exit 0
fi

preflight
if [ "$MODE" = check ]; then
    say ""
    say "A real run would do this, in this order (each step changes only what differs from what is in place):"
    for index in "${!STEPS[@]}"; do printf '  %d. %s\n' "$((index + 1))" "${STEPS[$index]}"; done
    if [ "$LOCAL_BOT" = no ]; then
        say "It would NOT touch any other service (or any Bot), any other nginx site or any other nft table."
    elif [ "$NO_EXISTING" = yes ]; then
        say "It would NOT touch any other nginx site or any other nft table."
    else
        say "It would NOT touch the existing Bot and its files (it only reads its config.env and only asks whether its unit"
        say "runs), any other service, any other nginx site or any other nft table."
    fi
    if [ "${#NOTES[@]}" -gt 0 ]; then
        say ""
        say "Notes: ${#NOTES[@]} (see above). They don't stop a run, but read them first."
    fi
    if [ "$PROBLEMS" -gt 0 ]; then
        say ""
        say "Problems found: $PROBLEMS (see above). A real run would stop there, before changing anything."
        exit 1
    fi
    exit 0
fi
if [ "$PROBLEMS" -gt 0 ]; then
    die "problems found: $PROBLEMS (see above). Put them right, then run this again. Nothing was changed."
fi

# ---- From here on things change ---------------------------------------------------------------------------------
# One run at a time. release.sh holds this lock for its whole run, on descriptor 9, and hands that descriptor to
# this installer. If 9 is this very file already, the lock is taken on it. A caller can't cheat with that: if its
# descriptor holds the lock, it gets it again at once, and if not, it has to wait for the lock like everybody else.
# The file is root's alone, 0600 from the moment it's made (and set back to that if it's found otherwise). A user
# who could open it could hold the lock against the installer, the uninstaller and every update.
if ! [ /dev/fd/9 -ef "$LOCK" ]; then UMASK_WAS="$(umask)"; umask 077; exec 9> "$LOCK"; umask "$UMASK_WAS"; fi
chmod 600 -- "$LOCK"
flock -n 9 || die "another run of this installer (or the uninstaller) is at work. Wait until it has ended. Nothing was changed."
ACTING=yes
SERVICE_CHANGED=no; BOT_CHANGED=no
temp_dir; RENDERED="$MADE"

# put_file SOURCE TARGET MODE [OWNER:GROUP]: install the file if it differs from what is there. PUT then says
# whether it did ("new") or not ("same"). Never call it in a condition: only without one does a failure inside it
# stop the run.
PUT=""
put_file() {
    local owner="${4:-root:root}" new
    # Only a file counts as "same", never a link that leads to one.
    if [ -f "$2" ] && [ ! -L "$2" ] && cmp -s "$1" "$2" && [ "$(stat -c '%a %U:%G' "$2")" = "$3 $owner" ]; then
        PUT=same; return 0
    fi
    new_beside "$2"; new="$MADE"
    cat "$1" > "$new"
    chown "$owner" "$new"
    chmod "$3" "$new"
    into_place "$new" "$2"
    PUT=new
}
put_line() {   # put_line TEXT TARGET: write a file of root's that everybody may read, with this one line
    local new
    new_beside "$2"; new="$MADE"
    printf '%s\n' "$1" > "$new"
    chmod 644 "$new"
    into_place "$new" "$2"
}
# A tar stream that another user wrote is listed before anything is extracted from it. Root's tar makes whatever a
# stream names, even a device node, and a look at the result afterwards would come too late. The stream is in a
# file of root's by then, so what is listed is also what is extracted. It passes if tar's own listing shows only
# directories, symbolic links and regular files without a set-user-ID, set-group-ID or sticky bit, and every name
# is under "./" and has no ".." in it. If it doesn't pass, STREAM_SAID says what was found.
STREAM_SAID=""
stream_is_plain() {   # stream_is_plain FILE
    local kinds names found
    if ! kinds="$(LC_ALL=C tar -t -v --quoting-style=escape -f "$1" 2>/dev/null | cut -c1-10 | sort -u)" \
            || ! names="$(LC_ALL=C tar -t --quoting-style=escape -f "$1" 2>/dev/null)" || [ -z "$names" ]; then
        STREAM_SAID="something that tar can't list to the end"
        return 1
    fi
    found="$(grep -Ev '^(-[rwx-]{9}|[dl].{9})$' <<< "$kinds" | head -n 1 || true)"
    case "$found" in
        "") ;;
        b*) STREAM_SAID="a block device"; return 1 ;;
        c*) STREAM_SAID="a character device"; return 1 ;;
        p*) STREAM_SAID="a pipe"; return 1 ;;
        h*) STREAM_SAID="a hard link"; return 1 ;;
        -*) STREAM_SAID="a file with a set-user-ID, set-group-ID or sticky bit"; return 1 ;;
        *) STREAM_SAID="something that isn't a file, a directory or a symbolic link"; return 1 ;;
    esac
    if grep -Evq '^\./' <<< "$names"; then
        STREAM_SAID="a name outside the directory that was copied"
        return 1
    fi
    if grep -Eq '(^|/)\.\.(/|$)' <<< "$names"; then
        STREAM_SAID="a name with \"..\" in it"
        return 1
    fi
}
# How the Bot's virtual environment is recognised: a hash of its configuration and of its packages' versions. The
# environment is among the files of the Bot's user, so that user reads it, not root.
venv_print() {
    { bot_tool cat "$1/pyvenv.cfg" 2>/dev/null || true
      { bot_tool find "$1/lib" -maxdepth 4 -name '*.dist-info' -printf '%f\n' 2>/dev/null || true; } | sort; } | sha256sum | cut -d' ' -f1
}
# Two files the Bot looks for beside its keyfile. If the existing Bot has one beside its config.env, it's linked
# here under the same name and never opened. If there's a real file with that name here, somebody put it there for
# the console, and it stays.
link_shared() {   # link_shared NAME
    local source
    source="$(dirname "$BOT_CONFIG")/$1"
    # Look at the link itself first. Testing what it leads to would have root look into the files of the Bot's
    # user.
    if [ ! -L "$ETC/$1" ] && [ -e "$ETC/$1" ]; then return 0; fi
    # With --workspace-root, nothing of an existing Bot is used: no link is made, and one from an earlier run goes.
    if [ "${#WORKSPACE_ROOTS[@]}" -eq 0 ] && bot_tool test -f "$source"; then
        if [ "$(readlink "$ETC/$1" 2>/dev/null || true)" != "$source" ]; then
            ln -sfn "$source" "$ETC/$1"
            BOT_CHANGED=yes
        fi
    elif [ -L "$ETC/$1" ]; then
        rm -f "$ETC/$1"
        BOT_CHANGED=yes
    fi
}
shared_links() {   # shared_links SRC VENV: the program that says what the second file is called
    local key_name
    # The price table. With it, the Bot shows what a turn cost at your own prices, and without it, the CLI's
    # figures. (If the existing Bot has a WAND_PRICES_FILE line, that names another place and is copied like every
    # other line.)
    link_shared prices.json
    # The key file of the extra tool server. The Bot offers that server when the file is there.
    key_name="$(as_bot PYTHONPATH="$1" "$2/bin/python" -c \
        'from coding_wand import extra_mcp; found = extra_mcp.provider(); print(found.key_file_name if found else "")' \
        2>/dev/null | head -c 256 || true)"
    if [[ "$key_name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] && [ "$key_name" != keyfile ] && [ "$key_name" != bot.env ] \
            && [ "$key_name" != bot.env.check ] && [ "$key_name" != prices.json ]; then
        link_shared "$key_name"
    fi
}
# The Bot's own check of its settings, as its user, with the unit's PATH. A unit that doesn't pass it would start
# and exit every ten seconds. The check prints paths from the settings, so its output isn't shown.
settings_pass() {   # settings_pass FILE SRC VENV
    as_bot PYTHONPATH="$2" "$3/bin/python" -m coding_wand --env-file "$1" check >/dev/null 2>&1
}
# This call may not get an answer, so it has a time limit. A service that sends its answer a byte at a time would
# otherwise hold this step up for ever, before the Bot is started and before the way back. urllib's own timeout is
# for each read alone, so `timeout` ends the whole call. The function then says "none".
http_status() {   # http_status URL: the status of a GET on the loopback address, without any proxy
    timeout -k 5 20 /usr/bin/python3 -I -c '
import sys, urllib.error, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    print(opener.open(sys.argv[1], timeout=10).status)
except urllib.error.HTTPError as error:
    print(error.code)
except OSError:
    print("none")' "$1" || echo none
}

# Puts the nginx site in place. The site step does this, and when the ports move, so does step 2, before the service
# is stopped. A site that is already as this version writes it is left alone.
place_site() {
    if [ ! -f "$RENDERED/nginx-site.conf" ]; then render "$HERE/nginx-site.conf.in" "$RENDERED/nginx-site.conf"; fi
    # This comes before anything is asked of nginx. In a run that moved the ports, the site went in before the stop,
    # and when the site step gets here again both units are running: nothing here may stop the run then. (The default
    # site's certificate is looked at only when the site is about to change.)
    if [ -f "$NGINX_SITE" ] && cmp -s "$RENDERED/nginx-site.conf" "$NGINX_SITE" && [ -L "$NGINX_LINK" ]; then
        say "The site is already the one of this version."
        return 0
    fi
    # Which certificate does the default site show now? (This asks for a name that nobody has.) It must be the same
    # one afterwards, or this site has taken the default site's place. A default site can also refuse such a name
    # (nginx: ssl_reject_handshake on). That's an answer too: the server sends a TLS alert in place of a
    # certificate, and openssl names it ("SSL alert number 112"). This site never refuses a name, so in the default
    # site's place it would show its certificate. Without a certificate or an alert (a time-out, a connection that
    # was closed, no TLS), nothing is printed: the answer can't be told.
    default_cert() {
        local answer
        answer="$(echo | timeout -k 5 15 openssl s_client -connect 127.0.0.1:443 -servername default-site-check.invalid 2>&1)" || true
        openssl x509 -noout -fingerprint -sha256 <<< "$answer" 2>/dev/null \
            || grep -o -m 1 'SSL alert number [0-9]*' <<< "$answer" || true
    }
    BEFORE="$(default_cert)"
    # If nothing listens on port 443 yet, there's no default site to keep, and the comparison after the reload is
    # skipped. If something does listen and its certificate can't be read, the site isn't installed.
    if [ -z "$BEFORE" ] && ! listening 443; then
        BEFORE=none
        say "There was no https site before, so there's no default site to keep and nothing to compare."
    fi
    [ -n "$BEFORE" ] || die "the default site's certificate on port 443 can't be read, so this script can't make sure that your other sites stay as they are. The site was not installed."
    OLD_SITE=""
    if [ -e "$NGINX_SITE" ]; then temp_file; OLD_SITE="$MADE"; cp -a "$NGINX_SITE" "$OLD_SITE"; fi
    HAD_LINK=no
    if [ -L "$NGINX_LINK" ]; then HAD_LINK=yes; fi
    undo_site() {
        if [ -n "$OLD_SITE" ]; then put_file "$OLD_SITE" "$NGINX_SITE" 644; else rm -f "$NGINX_SITE"; fi
        if [ "$HAD_LINK" != yes ]; then rm -f "$NGINX_LINK"; fi
    }
    put_file "$RENDERED/nginx-site.conf" "$NGINX_SITE" 644
    ln -sfn "$NGINX_SITE" "$NGINX_LINK"
    if ! nginx -t; then
        undo_site
        die "nginx doesn't accept the site (see nginx's message above). The site was removed again, and nginx was not reloaded."
    fi
    if ! systemctl reload nginx; then
        undo_site
        if nginx -t; then systemctl reload nginx || true; fi
        die "nginx did not reload. The site was removed again. Check right away that your other sites still answer."
    fi
    sleep 2
    if [ "$BEFORE" != none ] && [ "$(default_cert)" != "$BEFORE" ]; then
        undo_site
        if nginx -t; then systemctl reload nginx || true; fi
        die "after the reload, the default site didn't answer with the same certificate or the same refusal as before, so this site had taken its place. The site was removed again and nginx was reloaded."
    fi
    if [ "$BEFORE" = none ]; then
        say "The site is in place."
    else
        say "The site is in place, and the default site is still the one it was."
    fi
}

if [ "$SITE" != only ]; then
    # -- 1. the system user
    step
    if id "$SERVICE_USER" >/dev/null 2>&1; then
        say "The user $SERVICE_USER is there already."
    else
        useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
        say "The user $SERVICE_USER was created."
    fi
    # The check above looked at the mode. This asks the system itself (groups, ACLs).
    if [ "$LOCAL_BOT" = no ]; then
        :   # no user here has CLI logins, and the unit shows the service no home directory (ProtectHome=)
    elif runuser -u "$SERVICE_USER" -- test -r "$BOT_HOME" 9>&- || runuser -u "$SERVICE_USER" -- test -x "$BOT_HOME" 9>&-; then
        die "$SERVICE_USER can get into $BOT_HOME, so the service could reach the CLIs' logins. Close that directory to other users (its mode, its groups, its ACLs), then run this again."
    fi
    done_step

    # -- 2. the program
    step
    install -d -o root -g root -m 755 "$OPT" "$OPT/empty-home"
    NEW_APP=no; NEW_VENV=no
    APP="$OPT/app"; VENV_COPY="$OPT/venv"
    if [ ! -f "$OPT/app/VERSION" ] || [ "$(cat "$OPT/app/VERSION")" != "$COMMIT" ]; then
        NEW_APP=yes; APP="$OPT/app.new"
        rm -rf "$OPT/app.new"
        # Root's own program builds the tree from the objects it hashed (pinned_tree above). No archive from the
        # other user is extracted, so only files and directories are ever made here, all of them root's, with the
        # mode the commit gives them. A run that stops before the tree has its name removes it again.
        TEMP_FILES+=("$OPT/app.new")
        pinned_tree --into "$OPT/app.new" \
            || die "the version ${COMMIT:0:12} can't be taken from the repository $REPO: $PINNED. Nothing was put in place."
        put_line "$COMMIT" "$OPT/app.new/VERSION"
    fi
    VENV_PRINT=""
    if [ "$LOCAL_BOT" = yes ]; then VENV_PRINT="$(venv_print "$VENV")"; fi
    # The environment is copied again when the Bot's one isn't the one that the copy was made from (venv.print says
    # which that was; it's written at the end of a complete run). There's one exception: an earlier run tried this
    # environment and put the old copy back because the units didn't stay up with it (that run wrote venv.tried).
    # The run that goes back to the previous version then keeps the copy in place and doesn't copy the one that
    # just failed. The next run that ends well removes venv.tried.
    if [ "$LOCAL_BOT" = no ]; then
        :   # no environment is needed: the service runs on the system's Python
    elif [ -x "$OPT/venv/bin/python" ] && [ -f "$OPT/venv.print" ] && [ "$(cat "$OPT/venv.print")" = "$VENV_PRINT" ]; then
        :
    elif [ -x "$OPT/venv/bin/python" ] && [ -f "$OPT/venv.tried" ] && [ "$(cat "$OPT/venv.tried")" = "$VENV_PRINT" ]; then
        say "In an earlier run, the units didn't stay up with the virtual environment $VENV as it is now. So the copy in place is kept."
    else
        NEW_VENV=yes; VENV_COPY="$OPT/venv.new"
        rm -rf "$OPT/venv.new" "$OPT/venv.stage"
        # A run that stops before the copy has its name removes what it made so far.
        TEMP_FILES+=("$OPT/venv.stage" "$OPT/venv.new")
        # The Bot's user reads the environment, and root writes the copy. Root opens nothing among that user's
        # files: while a copy runs, a directory there can be swapped for a link, and root would follow it to any
        # file of the machine. So the Bot's user runs tar, and its output goes into a file of root's first and is
        # listed (stream_is_plain above). Only a stream of plain files, directories and links is extracted. Root's
        # tar does that and keeps every name inside its target directory. That directory is closed to everybody
        # until the copy is root's and has lost every set-user-ID and set-group-ID bit. Only then does the copy get
        # its name.
        # --hard-dereference: a file with two names is written as two files, so the stream of a normal environment
        # never has a hard link in it.
        install -d -o root -g root -m 700 "$OPT/venv.stage"
        install -d -o root -g root -m 755 "$OPT/venv.stage/venv"
        bot_tool tar -c --hard-dereference -C "$VENV" . > "$OPT/venv.stage/stream"
        if ! stream_is_plain "$OPT/venv.stage/stream"; then
            rm -rf "$OPT/venv.stage"
            die "the copy of the virtual environment has $STREAM_SAID in it. It wasn't extracted, and nothing was put in place."
        fi
        tar -x -f "$OPT/venv.stage/stream" -C "$OPT/venv.stage/venv" --no-same-owner --no-same-permissions
        rm -f "$OPT/venv.stage/stream"
        # A virtual environment has symbolic links in it (bin/python to the interpreter, lib64 to lib). That's safe:
        # whoever follows a link reads with their own rights, and root follows none here. (The Bot's user tries and
        # runs the program. chown below doesn't follow links, and chmod skips them.)
        # One more look at what was extracted: it must be nothing but files, directories and links.
        if [ -n "$(find "$OPT/venv.stage/venv" ! -type f ! -type d ! -type l -print -quit)" ]; then
            rm -rf "$OPT/venv.stage"
            die "the virtual environment has something in it that isn't a file, a directory or a link. Nothing was put in place."
        fi
        chown -R -h root:root "$OPT/venv.stage/venv"
        chmod -R u=rwX,go=rX,ug-s "$OPT/venv.stage/venv"
        mv "$OPT/venv.stage/venv" "$OPT/venv.new"
        rmdir "$OPT/venv.stage"
    fi
    # Does it run, as the users who will run it? This is tried before anything that runs now is stopped or replaced.
    # What they print is thrown away. A .pth file of that environment could print without end and fill up /run, where
    # an update keeps the output.
    as_service env PYTHONPATH="$APP/console" /usr/bin/python3 -c "import zcb_console.server, zcb_auth" >/dev/null 2>&1 \
        || die "the new version of the service doesn't start (its modules can't be imported), so nothing that runs was touched."
    [ "$LOCAL_BOT" = no ] \
        || as_bot PYTHONPATH="$APP/src" "$VENV_COPY/bin/python" -c "import coding_wand.console_link, $BOT_NEEDS" >/dev/null 2>&1 \
        || die "the new version of the Bot doesn't start (its modules can't be imported), so nothing that runs was touched."
    # Whatever would stop steps 3 to 5 is checked now as well. A check that fails after the program was stopped and
    # replaced would fail for the previous version too. The run that goes back would then end where this one did, and
    # nothing would run.
    # First the settings and the units, as steps 4 and 5 will write them, from the existing Bot's config.env as it is
    # now. (If a workspace root has become a problem since the checks, the run stops here.)
    render_all "$RENDERED"
    # Then the Bot's own check of those settings, with the new program and the new environment. This works only once
    # the Bot has its key, so not on the first installation (step 4 does it there). The check reads a copy beside
    # bot.env that is root's and that the Bot's group may read, like bot.env itself, because the rendered file is in a
    # directory that only root can enter. The links are made first, because the check reads through them. If one turns
    # out not to be needed, it does no harm: the Bot passes over a price table it can't read, and a later run makes
    # the same link.
    # Before that, the key file gets the owner and the mode that step 3 gives it. It belongs to the Bot's user, who
    # could otherwise switch this check off with a chmod. Settings that the Bot refuses would then stop the run after
    # the stop, and the previous version's as well. chown and chmod don't follow a link here: the name isn't a link
    # (that's tested), and $ETC is root's, so nobody else can put something else there in between.
    SETTINGS_ASKED=no
    if [ "$LOCAL_BOT" = yes ] && [ -f "$ETC/keyfile" ] && [ ! -L "$ETC/keyfile" ]; then
        if [ "$(stat -c '%a %U:%G' "$ETC/keyfile")" != "600 $BOT_USER:$BOT_GROUP" ]; then
            chown "$BOT_USER:$BOT_GROUP" "$ETC/keyfile"
            chmod 600 "$ETC/keyfile"
            BOT_CHANGED=yes
        fi
        shared_links "$APP/src" "$VENV_COPY"
        TEMP_FILES+=("$ETC/bot.env.check")
        put_file "$RENDERED/bot.env" "$ETC/bot.env.check" 640 "root:$BOT_GROUP"
        settings_pass "$ETC/bot.env.check" "$APP/src" "$VENV_COPY" \
            || die "the settings this run would write for the console's Bot don't pass the Bot's own check, so nothing that runs was touched. The check prints paths from the settings, so its output isn't shown here. To see it, run install.sh with --render DIR, then the Bot's own check on DIR/bot.env as $BOT_USER."
        rm -f "$ETC/bot.env.check"
        SETTINGS_ASKED=yes
    fi
    # And the Bot's two directories, if its own directory is there already (on a first installation, step 3 makes
    # them). Something else with one of these names would stop step 3.
    if [ "$LOCAL_BOT" = yes ] && [ -d "$BOT_DIR" ]; then
        bot_tool install -d -m 700 "$BOT_DIR/state" "$BOT_DIR/data" \
            || die "$BOT_USER can't make the directories state and data in $BOT_DIR (see the message of install above), so nothing that runs was touched."
    fi
    # If the ports move ("The ports of an installation") and the site is in place, this version's site goes in first,
    # so that nginx no longer names the old ports when the service leaves them. This is the last thing before the
    # stop: a run that stopped above has changed nothing, and if nginx refuses the site here, the old one is put back.
    # Until the service is up again (step 5), the page answers 502.
    read_ports
    # (The checks said the same: a site that is linked without its certificate can't go in first, and nginx would
    # name the old ports until the end of the run.)
    [ "$MOVE" != yes ] || [ "$SITE" = no ] || [ ! -L "$NGINX_LINK" ] || [ -e "$CERT_DIR/fullchain.pem" ] \
        || die "$NO_CERT_SAID Nothing that runs was touched."
    if [ "$MOVE" = yes ] && [ "$SITE" != no ] && [ -L "$NGINX_LINK" ]; then
        say "The ports move from $WAS_WORDS to $PORT_WORDS. The nginx site goes first, so that nothing leads to the old ports once the service has left them."
        place_site
    fi
    if [ "$NEW_APP" = yes ] || [ "$NEW_VENV" = yes ]; then
        # unit_runs and not `is-active --quiet`: a unit that is waiting for its next automatic restart would start
        # the program in the middle of the change.
        if { [ "$LOCAL_BOT" = yes ] && unit_runs "$BOT_UNIT"; } || unit_runs "$SERVICE_UNIT"; then
            if [ "$LOCAL_BOT" = yes ]; then say "Stopping the console to change the program (running turns are interrupted)."
            else say "Stopping the console to change the program."; fi
            systemctl stop "${STOP_UNITS[@]}"
        fi
        # The old tree stays beside the new one until the end of the run, and is put back if the run stops before both
        # units are running (finish). venv.print is written at the end.
        if [ "$NEW_APP" = yes ]; then
            rm -rf "$OPT/app.old"
            if [ -e "$OPT/app" ]; then mv "$OPT/app" "$OPT/app.old"; MOVED+=(app); fi
            mv "$OPT/app.new" "$OPT/app"
        fi
        if [ "$NEW_VENV" = yes ]; then
            rm -rf "$OPT/venv.old"
            if [ -e "$OPT/venv" ]; then mv "$OPT/venv" "$OPT/venv.old"; MOVED+=(venv); fi
            mv "$OPT/venv.new" "$OPT/venv"
        fi
        SERVICE_CHANGED=yes; BOT_CHANGED=yes
        say "The program is now version ${COMMIT:0:12}."
    else
        say "The program is already this version."
    fi
    done_step

    # -- 3. the data directories, the instance, the Bot's keyfile
    step
    # $VAR and the names directly in it are root's, so no service user can put something else there.
    install -d -o root -g root -m 755 "$VAR"
    install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 700 "$INSTANCE"
    if [ "$LOCAL_BOT" = yes ]; then
        install -d -o root -g "$BOT_GROUP" -m 750 "$ETC"
        install -d -o "$BOT_USER" -g "$BOT_GROUP" -m 700 "$BOT_DIR"
        # Below that, the user who owns the directory makes what goes into it. Root doesn't write there.
        bot_tool install -d -m 700 "$BOT_DIR/state" "$BOT_DIR/data"
    fi
    if ! as_service test -e "$INSTANCE/config.json"; then
        # The language only if it was given. Without it, the service's own default applies.
        LANGUAGE_WORDS=()
        if [ -n "$LANGUAGE" ]; then LANGUAGE_WORDS=(--language "$LANGUAGE"); fi
        BOT_WORDS=(--bot-port "$BOT_PORT" --bot-host "$BOT_HOST")
        if [ "$LOCAL_BOT" = no ]; then BOT_WORDS=(--no-local-bot); fi
        as_service env PYTHONPATH="$OPT/app/console" /usr/bin/python3 -m zcb_console init --dir "$INSTANCE" \
            --public-origin "https://$HOST" --phone-port "$PHONE_PORT" "${BOT_WORDS[@]}" \
            "${LANGUAGE_WORDS[@]}" >/dev/null
        say "The instance is set up for https://$HOST."
        SERVICE_CHANGED=yes
    fi
    # The ports in the service's config.json. The two listeners get this version's ports (an instance from a version
    # with other ports is moved: "The ports of an installation"). The way in for Bots elsewhere is remote_bot_port
    # with --machines, and no such setting without it (a version from before there were other machines refuses a
    # setting it doesn't know). The service's user writes the file, which is its own, under a new name and moves it
    # into place. A file that is right already isn't written.
    read_ports
    PORTS_SAID="$(as_service /usr/bin/python3 -I -c "$PORTS_PY" "$INSTANCE/config.json" "$PHONE_PORT" \
        "$([ "$LOCAL_BOT" = yes ] && echo "$BOT_PORT" || echo 0)" "$([ "$MACHINES" = yes ] && echo "$REMOTE_PORT" || echo 0)")" \
        || die "the ports in the service's config.json could not be read or written."
    case "$PORTS_SAID" in
        "same "*) ;;
        "moved "*)
            SERVICE_CHANGED=yes
            # Only an instance that had other ports was moved (and a run that stops moves it back).
            if [ "$MOVE" = yes ]; then PORTS_MOVED=yes; say "The service's ports are now $PORT_WORDS (they were $WAS_WORDS)."; fi ;;
        *) die "the ports in the service's config.json could not be read or written." ;;
    esac
    case "$PORTS_SAID" in
        *" same") ;;
        *" set") say "The service now lets Bots on other machines in (port $REMOTE_PORT)."; SERVICE_CHANGED=yes ;;
        *" removed") say "The service no longer lets Bots on other machines in. To let them in, run this again with --machines."; SERVICE_CHANGED=yes ;;
        *) die "the ports in the service's config.json could not be read or written." ;;
    esac
    # The keyfile that `init` wrote belongs to the service's user. The Bot starts only with one that belongs to its
    # own user and is 0600, so it's handed over once: the service's user reads it, it's installed for the Bot's user,
    # and the original is removed. $ETC is root's, so the Bot's user owns the file but can't put another one in its
    # place. The file is never shown.
    if [ "$LOCAL_BOT" = no ]; then
        :   # init didn't write one
    elif [ ! -e "$ETC/keyfile" ]; then
        if ! as_service test -f "$INSTANCE/keyfile" || as_service test -L "$INSTANCE/keyfile"; then
            die "the Bot has no keyfile yet, and there's none in the instance to give it ($INSTANCE/keyfile)."
        fi
        temp_file; HANDED="$MADE"
        as_service cat "$INSTANCE/keyfile" > "$HANDED"
        [ -s "$HANDED" ] || die "the keyfile that the service wrote is empty."
        put_file "$HANDED" "$ETC/keyfile" 600 "$BOT_USER:$BOT_GROUP"
        as_service rm -f "$INSTANCE/keyfile"
        BOT_CHANGED=yes
        say "The Bot has its keyfile now (it isn't shown)."
    elif [ "$(stat -c '%a %U:%G' "$ETC/keyfile")" != "600 $BOT_USER:$BOT_GROUP" ]; then
        chown "$BOT_USER:$BOT_GROUP" "$ETC/keyfile"
        chmod 600 "$ETC/keyfile"
        BOT_CHANGED=yes
    fi
    # And the port in the Bot's keyfile, where it finds the bot listener (init wrote the one it was given).
    if [ "$LOCAL_BOT" = yes ] && [ -f "$ETC/keyfile" ] && [ ! -L "$ETC/keyfile" ]; then
        keyfile_names "$BOT_PORT" || die "the Bot's keyfile ($ETC/keyfile) could not be read."
        case "$SITE_SAID" in
            set) BOT_CHANGED=yes; if [ "$WAS_BOT" != 0 ]; then KEYFILE_MOVED="$PORTS_MOVED"; fi; say "The Bot's keyfile now names the Bot's port $BOT_PORT. Nothing else in it was changed, and nothing is shown." ;;
            none) say "Note: the Bot's keyfile has no line site=http://127.…:PORT, so it wasn't changed. Make sure it leads the Bot to http://$BOT_HOST:$BOT_PORT." ;;
        esac
    fi
    done_step

    # -- 4. the Bot's settings
    if [ "$LOCAL_BOT" = yes ]; then
        step
        # The settings as they were written before anything was stopped (step 2).
        put_file "$RENDERED/bot.env" "$ETC/bot.env" 640 "root:$BOT_GROUP"
        if [ "$PUT" = new ]; then BOT_CHANGED=yes; fi
        # On a first installation the Bot got its key only a moment ago (step 3). So the links and the check, which
        # every other run does before anything is stopped, are done here. Nothing of the console ran before.
        if [ "$SETTINGS_ASKED" != yes ]; then
            shared_links "$OPT/app/src" "$OPT/venv"
            if ! settings_pass "$ETC/bot.env" "$OPT/app/src" "$OPT/venv"; then
                die "the settings of the console's Bot don't pass the Bot's own check. To see why (it prints paths from the settings), run: sudo -u $BOT_USER env PYTHONPATH=$OPT/app/src $OPT/venv/bin/python -m coding_wand --env-file $ETC/bot.env check"
            fi
        fi
        say "The settings are in place and pass the Bot's own check (no value is shown)."
        done_step
    fi

    # -- 5. the units
    step
    put_file "$RENDERED/$SERVICE_UNIT" "$UNIT_DIR/$SERVICE_UNIT" 644
    if [ "$PUT" = new ]; then SERVICE_CHANGED=yes; fi
    if [ "$LOCAL_BOT" = yes ]; then
        put_file "$RENDERED/$BOT_UNIT" "$UNIT_DIR/$BOT_UNIT" 644
        if [ "$PUT" = new ]; then BOT_CHANGED=yes; fi
        put_file "$RENDERED/$RELEASE_UNIT" "$UNIT_DIR/$RELEASE_UNIT" 644
        put_file "$RENDERED/$RELEASE_PATH_UNIT" "$UNIT_DIR/$RELEASE_PATH_UNIT" 644
        WATCH_CHANGED="$PUT"
    fi
    # If a unit started here isn't as it should be, both units are stopped before this run gives up. systemd would
    # start a failing service again every few seconds (Restart=on-failure). The next run, which goes back to the
    # previous version, must not meet a program that starts by itself or a port that is taken on and off.
    # What this run moved aside in step 2 is put back when it ends (finish).
    STOPPED="Both units were stopped. Nothing starts again by itself, and the ports are free."
    if [ "$LOCAL_BOT" = no ]; then STOPPED="The unit was stopped. Nothing starts again by itself, and the ports are free."; fi
    give_up() {   # give_up SENTENCE
        systemctl stop "${STOP_UNITS[@]}" 2>/dev/null || true
        GIVEN_UP=yes
        die "$1
$STOPPED"
    }
    # A unit that can't be started is treated like one that doesn't stay up. With `set -e` alone the run would end at
    # once and leave the service running without its Bot, or the new program in place with nothing running.
    systemctl daemon-reload || give_up "systemd did not reload the units (see the message of systemctl daemon-reload above)."
    systemctl enable "${ENABLE_UNITS[@]}" >/dev/null \
        || give_up "the units could not be enabled (see the message of systemctl above)."
    # If the ports moved and there were rules for the old ones, the rules for the new ones are loaded before the
    # service listens there. (Step 7 puts the file in place and tests it, as always.)
    if [ "$PORTS_MOVED" = yes ] && [ -e "$UNIT_DIR/$FIREWALL_UNIT" ] && command -v nft >/dev/null 2>&1; then
        nft -f "$RENDERED/firewall.nft" 2>/dev/null || true
    fi
    if [ "$SERVICE_CHANGED" = yes ] || ! systemctl is-active --quiet "$SERVICE_UNIT"; then
        # takes the Bot along when it runs (Requires=)
        systemctl restart "$SERVICE_UNIT" \
            || give_up "the console service could not be started. See its log: journalctl -u ${SERVICE_UNIT%.service} -n 50"
        BOT_CHANGED=yes
    fi
    all_listening() {
        local port
        for port in "${PORTS[@]}"; do listening "$port" || return 1; done
    }
    for _ in $(seq 1 40); do
        if all_listening; then break; fi
        sleep 0.5
    done
    if ! all_listening; then
        give_up "the console service did not come up. See its log: journalctl -u ${SERVICE_UNIT%.service} -n 50"
    fi
    # Something listens now, but is it the service? The ports were free from the stop until this start. They're below
    # 1024, where only root and the service's unit may listen. But a machine can be set to let everybody listen from a
    # lower port up (the checks said so then), and a program can have been given the capability. If such a process
    # answered 401 here, it would pass this step, the service couldn't start, and nginx would hand that process your
    # cookie and codes.
    # So the unit's main process must hold each port, and nothing else may. The service is that one process
    # (Type=simple, and it starts no other). systemd knows its pid, and ss tells root the process of every listening
    # socket (-p).
    MAIN_PID="$(systemctl show -p MainPID --value "$SERVICE_UNIT" 2>/dev/null || true)"
    for port in "${PORTS[@]}"; do
        if ! [[ "$MAIN_PID" =~ ^[1-9][0-9]*$ ]] || [ "$(listeners "$port")" != "pid=$MAIN_PID" ]; then
            give_up "another process holds port $port, so the console service can't listen there (sudo ss -ltnp 'sport = :$port' names it)."
        fi
    done
    systemctl is-active --quiet "$SERVICE_UNIT" \
        || give_up "the console service is not running. See its log: journalctl -u ${SERVICE_UNIT%.service} -n 50"
    STATUS="$(http_status "http://$PHONE_HOST:$PHONE_PORT/c/me")"
    [ "$STATUS" = 401 ] || give_up "the console service answers $STATUS to /c/me without a session. It should answer 401."
    if [ "$MACHINES" = yes ]; then
        STATUS="$(http_status "http://$PHONE_HOST:$REMOTE_PORT/api/v1/users/me")"
        [ "$STATUS" = 401 ] || give_up "the port for Bots on other machines answers $STATUS to /api/v1/users/me without a key. It should answer 401."
    fi
    if [ "$LOCAL_BOT" = no ]; then
        UNITS_UP=yes
        say "The unit is running."
    else
        if [ "$BOT_CHANGED" = yes ] || ! systemctl is-active --quiet "$BOT_UNIT"; then
            systemctl restart "$BOT_UNIT" \
                || give_up "the console's Bot could not be started. See its log: journalctl -u ${BOT_UNIT%.service} -n 50"
            sleep 6
        fi
        systemctl is-active --quiet "$BOT_UNIT" \
            || give_up "the console's Bot did not stay up. See its log: journalctl -u ${BOT_UNIT%.service} -n 50"
        UNITS_UP=yes
        say "Both units are running."
        # The watch for an update asked for in the page. It's started if it isn't running, and restarted if its file
        # changed. $RELEASE_UNIT, which it starts, is never started, stopped or restarted here: when an update comes
        # from the page, this very run is inside that unit.
        if [ "$WATCH_CHANGED" = new ] || ! systemctl is-active --quiet "$RELEASE_PATH_UNIT"; then
            systemctl restart "$RELEASE_PATH_UNIT"
        fi
    fi
    done_step

    # -- 6. the admin command
    step
    put_file "$HERE/console-admin" "$ADMIN" 755
    # And its old name, a second name for the same file.
    if [ "$(readlink "$ADMIN_BEFORE" 2>/dev/null || true)" != "${ADMIN##*/}" ]; then ln -sfn "${ADMIN##*/}" "$ADMIN_BEFORE"; fi
    done_step

    # -- 7. who may connect to the two listeners. This is one more layer on top of the Bot's key and the login. If it
    #       can't be put in place or doesn't do what it should, it's removed again, and everything else stays.
    step
    firewall_off() {
        nft delete table inet "$NFT_TABLE" 2>/dev/null || true
        systemctl disable --now "$FIREWALL_UNIT" 2>/dev/null || true
        rm -f "$UNIT_DIR/$FIREWALL_UNIT" "$OPT/firewall.nft"
        systemctl daemon-reload
    }
    can_connect() {   # can_connect USER [HOST PORT]: may this user open a connection to the bot listener (or there)?
        runuser -u "$1" -- env -i PATH=/usr/bin:/bin /usr/bin/python3 -I -c \
            'import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 4).close()' \
            "${2:-$BOT_HOST}" "${3:-$BOT_PORT}" 2>/dev/null 9>&-
    }
    # What is left when this layer isn't there.
    LEFT="only the Bot's key guards the Bot's port"
    if [ "$LOCAL_BOT" = no ]; then LEFT="every local user can connect to the service's two ports"; fi
    if ! command -v nft >/dev/null 2>&1 && [ "$LOCAL_BOT" = no ]; then
        say "nft isn't installed on this system, so there are no firewall rules: $LEFT."
    elif [ "$LOCAL_BOT" = no ] && [ -z "$NGINX_USER" ]; then
        # Every rule there would be names nginx's user. If that isn't known, there's nothing to load.
        if [ -e "$UNIT_DIR/$FIREWALL_UNIT" ]; then firewall_off; fi
        say "No firewall rule was made, because it isn't known who nginx's workers run as (name the user: --nginx-user USER). So $LEFT."
    elif ! command -v nft >/dev/null 2>&1; then
        say "nft isn't installed on this system, so there are no firewall rules. The Bot's port still asks every request for the Bot's key."
    else
        put_file "$RENDERED/firewall.nft" "$OPT/firewall.nft" 644
        put_file "$RENDERED/$FIREWALL_UNIT" "$UNIT_DIR/$FIREWALL_UNIT" 644
        systemctl daemon-reload
        # The file replaces its table in one transaction (firewall.nft.in), so it's loaded directly. A restart of the
        # unit would first delete the table (ExecStop=) and then load it again, and on every run the ports would be
        # open to every local user in between. The unit is there to load the file at boot. So it's enabled, and
        # started only if it isn't active (systemd then knows that there's a table to remove when the unit is
        # stopped).
        if ! nft -c -f "$OPT/firewall.nft" || ! systemctl enable "$FIREWALL_UNIT" >/dev/null 2>&1 \
                || ! nft -f "$OPT/firewall.nft" \
                || ! { systemctl is-active --quiet "$FIREWALL_UNIT" || systemctl start "$FIREWALL_UNIT"; } \
                || ! nft list table inet "$NFT_TABLE" >/dev/null 2>&1; then
            firewall_off
            say "Note: the firewall rules could not be loaded (see the message of nft above) and were removed again."
            say "Everything else is installed and running, but $LEFT."
        else
            WRONG=""; OTHERS=("$SERVICE_USER" nobody)
            if [ "$LOCAL_BOT" = yes ]; then
                OTHERS=("$SERVICE_USER" "$BOT_USER" nobody)
                can_connect "$BOT_USER" || WRONG="$WRONG $BOT_USER cannot connect;"
                if can_connect "$SERVICE_USER"; then WRONG="$WRONG $SERVICE_USER can connect;"; fi
                if id nobody >/dev/null 2>&1 && can_connect nobody; then WRONG="$WRONG nobody can connect;"; fi
            fi
            # The phone listener: root can always connect (this script looks at the service that way). With the
            # rule, nginx's user can too, and nobody else.
            if [ "$(http_status "http://$PHONE_HOST:$PHONE_PORT/c/me")" != 401 ]; then WRONG="$WRONG the page's port stopped answering;"; fi
            if [ -n "$NGINX_USER" ]; then
                can_connect "$NGINX_USER" "$PHONE_HOST" "$PHONE_PORT" || WRONG="$WRONG $NGINX_USER cannot connect to the page's port;"
                for other in "${OTHERS[@]}"; do
                    if [ "$other" != "$NGINX_USER" ] && id "$other" >/dev/null 2>&1 && can_connect "$other" "$PHONE_HOST" "$PHONE_PORT"; then
                        WRONG="$WRONG $other can connect to the page's port;"
                    fi
                done
                if [ "$MACHINES" = yes ]; then
                    can_connect "$NGINX_USER" "$PHONE_HOST" "$REMOTE_PORT" || WRONG="$WRONG $NGINX_USER cannot connect to the port for Bots on other machines;"
                    for other in "${OTHERS[@]}"; do
                        if [ "$other" != "$NGINX_USER" ] && id "$other" >/dev/null 2>&1 && can_connect "$other" "$PHONE_HOST" "$REMOTE_PORT"; then
                            WRONG="$WRONG $other can connect to the port for Bots on other machines;"
                        fi
                    done
                fi
            fi
            if [ -n "$WRONG" ]; then
                firewall_off
                say "Note: the firewall rules were loaded, but a test of them failed ($WRONG). They were removed again."
                say "Everything else is installed and running, but $LEFT."
            elif [ "$LOCAL_BOT" = no ]; then
                say "The firewall rules are loaded and tested. $NGINX_USER and root can connect to the service's two ports. Other users can't."
            elif [ -n "$NGINX_USER" ]; then
                say "The firewall rules are loaded and tested. $BOT_USER can connect to the Bot's port, and $NGINX_USER and"
                say "root can connect to the page's port. Other users can't connect to either."
            else
                say "The firewall rule is loaded and tested. $BOT_USER can connect to the Bot's port. Other users can't."
                say "No rule was made for the page's port, because it isn't known who nginx's workers run as (name the user: --nginx-user USER)."
            fi
        fi
    fi
    done_step
fi

if [ "$SITE" != no ]; then
    # -- the certificate
    step
    # The site's own port-80 server serves the check from this directory, for the first certificate and for every
    # renewal. It's made even if there's a certificate already. One that is left from a removed installation would
    # otherwise be renewed through a directory that is gone.
    if [ "$ACME_OWN" = yes ]; then install -d -o root -g root -m 755 "$ACME_WEBROOT"; fi
    if [ -e "$CERT_DIR/fullchain.pem" ]; then
        say "There's a certificate already."
    else
        CERTBOT_OWN=()
        if [ "$ACME_OWN" = yes ]; then
            # No other server answers the check on port 80. So the site's own port-80 server for this host goes in
            # first and alone: the rest of the site names the certificate's files, and nginx -t would fail without
            # them. Later it stays in the whole site, for the renewals. If no certificate is issued, what was under
            # the site's name before is put back.
            ACME_ONLY=yes; render "$HERE/nginx-site.conf.in" "$RENDERED/nginx-acme.conf"; ACME_ONLY=no
            ACME_HAD_LINK=no; ACME_OLD_SITE=""
            if [ -e "$NGINX_SITE" ]; then temp_file; ACME_OLD_SITE="$MADE"; cp -a "$NGINX_SITE" "$ACME_OLD_SITE"; fi
            if [ -L "$NGINX_LINK" ]; then ACME_HAD_LINK=yes; fi
            ACME_UNDO=site
            put_file "$RENDERED/nginx-acme.conf" "$NGINX_SITE" 644
            ln -sfn "$NGINX_SITE" "$NGINX_LINK"
            if ! nginx -t || ! systemctl reload nginx; then
                acme_undo
                die "nginx doesn't accept the port-80 server for the certificate check (see nginx's message above). It was removed again, and no certificate was asked for."
            fi
            say "Port 80 now answers the certificate check for $HOST from $ACME_WEBROOT."
            # Nothing else here reloads nginx after a renewal, so this certificate gets a hook that does.
            CERTBOT_OWN=(--deploy-hook "systemctl reload nginx")
        fi
        # The same goes for a machine where another server answers the check (--acme-webroot).
        if [ -n "$ACME_GIVEN" ]; then CERTBOT_OWN=(--deploy-hook "systemctl reload nginx"); fi
        # If certbot has no account yet, it makes one without an e-mail address. Otherwise it would want to ask for
        # one, and it can't (--non-interactive). If there's an account already, the word changes nothing.
        if ! timeout -k 30 5m certbot certonly --webroot -w "$ACME_WEBROOT" -d "$HOST" --non-interactive --agree-tos \
                --keep-until-expiring --register-unsafely-without-email "${CERTBOT_OWN[@]}"; then
            if [ -n "$ACME_UNDO" ]; then acme_undo; fi
            die "no certificate was issued (see certbot's message above). The console can't be reached from outside yet."
        fi
        ACME_UNDO=""
        say "The certificate is issued. The system's certbot will renew it."
    fi
    done_step

    # -- the nginx site
    step
    place_site
    UNVERIFIED=""   # what the site answered, if that's not what it should: said again at the end
    CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 --resolve "$HOST:443:127.0.0.1" "https://$HOST/c/me" || true)"
    API="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/v1/server_settings" || true)"
    if [ "$MACHINES" = yes ]; then
        # With --machines, the API is there for Bots elsewhere, and it asks for a machine's key.
        if [ "$CODE" = 401 ] && [ "$API" = 401 ]; then
            say "Checked through nginx: /c/me answers 401 without a session, and the API for Bots on other machines answers 401 without a key, as they should."
        else
            UNVERIFIED="through nginx, /c/me answers \"$CODE\" (it should be 401) and /api/v1/server_settings answers \"$API\" (with --machines it should be 401)."
            say "Note: $UNVERIFIED"
        fi
    elif [ "$CODE" = 401 ] && [ "$API" = 404 ]; then
        say "Checked through nginx: /c/me answers 401 without a session, and the Bot's API isn't there (404), as it should be."
    else
        UNVERIFIED="through nginx, /c/me answers \"$CODE\" (it should be 401) and /api/v1/server_settings answers \"$API\" (it should be 404)."
        say "Note: $UNVERIFIED"
    fi
    done_step
fi

# The words of this run are recorded for the next one. release.sh hands them to the installer of the version it
# installs, so that an update from the page, or one with `console-admin install`, is installed as this one was. They
# are written as they were resolved, with a NUL after each. --only-bot comes first if it was given, so that no value
# can be taken for it. The words that are only for one run aren't recorded (the site's two, --check, --render,
# --version). A run for the site alone records nothing: it wasn't given the words about the Bot.
if [ "$SITE" != only ]; then
    RECORD=(--host "$HOST" --bot-user "$BOT_USER" --repo "$REPO" --venv "$VENV")
    # If roots were given, they take the place of the settings file (the two don't go together). With --no-bot there
    # are none of these: that word comes first, like --only-bot, and includes --machines (below).
    if [ "$LOCAL_BOT" = no ]; then
        RECORD=(--no-bot --host "$HOST" --repo "$REPO")
    elif [ "${#WORKSPACE_ROOTS[@]}" -gt 0 ]; then
        for path in "${WORKSPACE_ROOTS[@]}"; do RECORD+=(--workspace-root "$path"); done
    else
        RECORD+=(--bot-config "$BOT_CONFIG")
    fi
    if [ "$ONLY_BOT" = yes ]; then RECORD=(--only-bot "${RECORD[@]}"); fi
    if [ -n "$NGINX_GIVEN" ]; then RECORD+=(--nginx-user "$NGINX_GIVEN"); fi
    for address in "${PUBLIC_ADDRESSES[@]}"; do RECORD+=(--public-address "$address"); done
    if [ -n "$ACME_GIVEN" ]; then RECORD+=(--acme-webroot "$ACME_GIVEN"); fi
    for path in "${HIDE[@]}"; do RECORD+=(--hide "$path"); done
    if [ -n "$LANGUAGE" ]; then RECORD+=(--language "$LANGUAGE"); fi
    if [ "$HTTP2" = no ]; then RECORD+=(--no-http2); fi
    if [ "$MACHINES" = yes ] && [ "$LOCAL_BOT" = yes ]; then RECORD+=(--machines); fi
    new_beside "$INSTALL_ARGS"; new="$MADE"
    printf '%s\0' "${RECORD[@]}" > "$new"
    into_place "$new" "$INSTALL_ARGS"
    # The old program and the old environment are kept until here. If a step after the start of the units stops the
    # run, they're still there for going back by hand.
    # venv.print is written here too, and not when the units were seen running. If a later step failed after that, the
    # run that goes back would keep the new environment and remove the old one. As it is, such a run leaves the old
    # venv.print beside the new environment, and the next run copies the environment once more.
    if [ "$NEW_VENV" = yes ]; then put_line "$VENV_PRINT" "$OPT/venv.print"; fi
    rm -rf -- "$OPT/app.old" "$OPT/venv.old" "$OPT/venv.tried" \
        || say "Note: $OPT/app.old or $OPT/venv.old could not be removed (see the message of rm above). You can remove them by hand."
fi
ACTING=no
say ""
if [ "$SITE" = no ] && [ -L "$NGINX_LINK" ]; then
    say "Installed. The nginx site and the certificate weren't changed (--no-site)."
elif [ "$SITE" = no ]; then
    say "Installed. The console answers on this machine only (http://$PHONE_HOST:$PHONE_PORT). When you want to open it"
    say "to the internet, run:  sudo bash $AGAIN$SITE_AGAIN --site-only"
elif [ -n "$UNVERIFIED" ]; then
    say "The console is installed, but its site https://$HOST was NOT verified: $UNVERIFIED"
else
    say "All set: https://$HOST"
fi
if [ "$SITE" != only ]; then
    if [ "$LOCAL_BOT" = yes ]; then say "The console's Bot is set up as $STATE."
    else say "There's no Bot on this machine. Every Bot joins from another one, with a key made here."; fi
    # If there's nobody to log in as yet, say how to add somebody. (The list has names in it, so it isn't shown.)
    PEOPLE="$(as_service timeout -k 5 30 env PYTHONPATH="$OPT/app/console" /usr/bin/python3 -m zcb_console \
        list-people --dir "$INSTANCE" 2>/dev/null || true)"
    if [ -z "$PEOPLE" ] && [ "$LOCAL_BOT" = no ]; then
        say "Next, run these in this order. MACHINE is your name for the other computer, DIR a directory there, and LOGIN"
        say "your login name (letters, digits, _ - .):"
        say "  sudo console-admin add-machine MACHINE --keyfile FILE     # writes the key for that computer's Bot into FILE"
        say "  sudo console-admin add-person --login LOGIN --role owner --machine MACHINE --root DIR"
        say "                                    # shows the TOTP secret once: put it into your authenticator app"
        say "  sudo console-admin link LOGIN     # a one-time link, good for 10 minutes: open it on your device"
        say "Then set up the Bot on that computer (docs/CONSOLE.md, \"Another computer in the same page\")."
    elif [ -z "$PEOPLE" ]; then
        say "Next, make your own login and set up your phone. LOGIN is your login name (letters, digits, _ - .):"
        say "  sudo console-admin add-person --login LOGIN --role owner --root /A/WORKSPACE/ROOT"
        say "                                    # shows the TOTP secret once: put it into your authenticator app"
        say "  sudo console-admin link LOGIN     # a one-time link, good for 10 minutes: open it on your phone"
    fi
    if [ "$NO_EXISTING" = yes ] || [ "$LOCAL_BOT" = no ]; then
        say "For everything else (devices, daily use, updating, other machines, removal), see docs/CONSOLE.md."
    else
        say "For everything else (devices, your own buttons, backup, removal), see docs/CONSOLE.md."
    fi
fi
if [ "${#NOTES[@]}" -gt 0 ]; then
    say ""
    for line in "${NOTES[@]}"; do say "Note: $line"; done
fi
# The site is open. Are the ports behind it limited to nginx's user and root? A run for the site alone doesn't make
# the rules, and any other run makes them only if nft is there and nginx's user is known. If nginx was installed after
# that run, say, there are none, and nothing else would tell you. This isn't refused, because a machine without nft
# may run the console (docs/CONSOLE.md, section 7). The kernel is asked and not a file, and it's said last.
if [ "$SITE" != no ]; then
    OPEN_PORTS=""
    RULES="$(nft list table inet "$NFT_TABLE" 2>/dev/null || true)"
    for port in "$PHONE_PORT" $([ "$MACHINES" = no ] || echo "$REMOTE_PORT"); do
        [[ "$RULES" == *"tcp dport $port "* ]] || OPEN_PORTS="$OPEN_PORTS${OPEN_PORTS:+ and }$port"
    done
    if [ -n "$OPEN_PORTS" ]; then
        say ""
        say "NOT CONFINED: the site is up, but nothing limits port $OPEN_PORTS to nginx and root. Any user or program on this"
        say "machine can skip nginx, connect there directly and claim to be any address it likes, and the login limits and"
        say "the audit log will believe it. (Nobody outside this machine can.) Make sure that nft and nginx are installed,"
        say "then put the firewall rule in place (this uses the words of your installation again):"
        say "  sudo console-admin install"
        say "If you still see this paragraph after that, nginx doesn't say who its workers run as. ps -o user= -C nginx"
        say "shows it. Then run this once, with the words of your installation and --nginx-user USER, without --site-only:"
        say "  sudo bash $AGAIN"
    fi
fi
