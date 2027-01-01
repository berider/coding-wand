#!/bin/bash
# Wand's console: bring the installed console to another version, with root's own copy of the installer and the
# words of the last installation (docs/CONSOLE.md, "Updating"). The copy of this file that runs is root's own, the
# one of the installed version in /opt/coding-wand-console/app/deploy/console:
#
#   /bin/bash release.sh --request     what coding-wand-console-release.service runs: take up the request that the
#                                      page left, if there's one and it's valid
#   sudo console-admin install [--version SHA] [--only-bot | --trial] [--machines] [--hide DIR]
#                                      the same from a terminal, without a request
#   /bin/bash release.sh --stopped     what coding-wand-console-release.service runs when it stops: if the status
#                                      still says "running" and no run holds the lock, it's set to failed
#   --version SHA          the version: a commit of the repository the console was installed from, by the 40
#                          digits of its name (default: the installed version again)
#   --only-bot, --trial    what the console's Bot is from this run on: this user's only Bot on this machine, or a
#                          trial beside the existing one. Without either it stays as it is
#   --machines, --hide DIR add this installer word to the recorded ones, for this run and, if it succeeds, for all
#                          later ones. That way you can let Bots on other machines in, or hide one more directory
#                          from the service, without typing the whole installation again
#   A console without a Bot (install.sh --no-bot) stays one. It refuses --only-bot and --trial, and it has
#   --machines already.
#
# This runs the installer of that version. If the version can't be installed and another one was in place, it runs
# that one's installer to bring it back. The result is in /opt/coding-wand-console/release.json (the page reads it)
# and in the journal: journalctl -u coding-wand-console-release
set -euo pipefail
# Root's own PATH, whatever the caller's was: the directories in Ubuntu's secure_path, all of them root's (install.sh
# sets the same one and says why).
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin"
# A run can be ended from outside: the unit is stopped or times out, a terminal is closed, somebody presses Ctrl-C.
# bash runs no exit trap for a signal it doesn't catch, so these lines catch them. Otherwise the copy under /run would
# stay behind.
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/console/layout.sh
. "$HERE/layout.sh"
say() { printf '%s\n' "$*"; }
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }
misused() { printf 'release.sh: %s\n\n' "$1" >&2; usage >&2; exit 2; }

# ---- Arguments ------------------------------------------------------------------------------------------------
GIVEN=("$@")
FROM_PAGE=no; NEW=""; STATE=""; STOPPED=no; ADDED=()
if [ "${1:-}" = --request ]; then
    [ $# -eq 1 ] || misused "--request doesn't go with any other word"
    FROM_PAGE=yes
elif [ "${1:-}" = --stopped ]; then
    [ $# -eq 1 ] || misused "--stopped doesn't go with any other word"
    STOPPED=yes
else
    while [ $# -gt 0 ]; do
        case "$1" in
            --version)
                [ $# -ge 2 ] && [[ "$2" =~ ^[0-9a-f]{40}$ ]] || misused "--version needs the 40 digits of a commit's name"
                NEW="$2"; shift 2 ;;
            --only-bot|--trial)
                [ -z "$STATE" ] || misused "give either --only-bot or --trial, and only once"
                STATE="$1"; shift ;;
            --machines) ADDED+=(--machines); shift ;;
            --hide)
                [ $# -ge 2 ] && [ -n "$2" ] && [[ "$2" != -* ]] || misused "--hide needs a directory"
                ADDED+=(--hide "$2"); shift 2 ;;
            -h|--help) usage; exit 0 ;;
            *) misused "unknown argument: $1" ;;
        esac
    done
fi
[ "$(id -u)" = 0 ] || die "run this as root: sudo console-admin install ... Nothing was changed."
cd /
# Only root's own copy may run. A release.sh anywhere else (in a checkout, say) is somebody else's file.
# This script continues from a copy under COPIES (below): /run, where only root can write.
COPIES="/run"
COPY=""
if [ "$(dirname "$HERE")" = "$COPIES" ] && [[ "$(basename "$HERE")" == zcb-console-release.?* ]]; then
    COPY="$HERE"
elif ! [ "$HERE" -ef "$OPT/app/deploy/console" ]; then
    die "only root's own copy of the installed version may run release.sh. Use: sudo console-admin install ... Nothing was changed."
fi

# ---- One run at a time ------------------------------------------------------------------------------------------
# This is the installer's own lock, and it's held from here to the end. So no installer, no uninstaller and no other
# update runs beside this one. Descriptor 9 goes to the copy of this script and to the installers it starts.
# (install.sh says how it takes the lock on a descriptor that was handed to it.)
# If another run is at work, a request waits for as long as a request is good (the service removes an older one
# itself). If the lock isn't free by then, the request stays where it is, and this ends as a failure.
LOCK_WAIT_SECONDS=600
# Root's alone, 0600 from the moment it's made, and set back to that if it's found otherwise (install.sh says why).
if ! [ /dev/fd/9 -ef "$LOCK" ]; then UMASK_WAS="$(umask)"; umask 077; exec 9> "$LOCK"; umask "$UMASK_WAS"; fi
chmod 600 -- "$LOCK"
# The unit has stopped (ExecStopPost=, in coding-wand-console-release.service.in). If something ended its run from
# outside, the status still says "running", and the page would wait an hour for it. So the status is set to failed
# right away, by release_files.py in this directory (nothing is installed, so nothing is copied). This happens only if
# the lock is free, and it doesn't wait for it: whoever holds it is at work (a run of yours, the uninstaller), and the
# status is theirs. After a run that ended normally there's nothing to do here.
if [ "$STOPPED" = yes ]; then
    flock -n 9 || { say "Another run is at work, so the status isn't changed."; exit 0; }
    exec /usr/bin/python3 -I "$HERE/release_files.py" stale "$RELEASE_STATUS"
fi
if [ "$FROM_PAGE" = yes ]; then
    flock -w "$LOCK_WAIT_SECONDS" 9 \
        || die "an installer (or the uninstaller) has been at work for $LOCK_WAIT_SECONDS seconds and hasn't ended. The request was not taken up."
else
    flock -n 9 || die "an installer, the uninstaller or another update is at work. Wait until it has ended. Nothing was changed."
fi

# ---- Continue from a copy -----------------------------------------------------------------------------------------
# The run replaces the program that this file is part of. So it first copies this directory into a new one of root's
# own under /run, where only root can write. Everything after that comes from the copy: this script, layout.sh,
# release_files.py, and the install.sh and pinned_tree.py that root runs first for every version (install.sh, "Root
# runs the version's own installer"). The copy is removed when the run ends, whatever way it ends.
if [ -z "$COPY" ]; then
    COPY="$(mktemp -d "$COPIES/zcb-console-release.XXXXXX")"
    trap 'rm -rf -- "$COPY"' EXIT   # until the copy takes over (it has the same line for itself)
    cp -R -- "$HERE/." "$COPY/"
    exec /bin/bash "$COPY/release.sh" "${GIVEN[@]}"
fi
# Every run that a request started ends through here, three seconds late, whatever way it ends (the request was
# installed, there was none, it was refused, release_files.py failed, a die, a signal). The unit is started for every
# file that appears under the request's name, and the service's user can write as many as they like. If a unit is
# started too often in a short time (by default five times in ten seconds), systemd stops starting it, and the path
# unit too, until root runs `systemctl reset-failed`. So a flood of files could switch updates off. With this pause
# on every way out, no more than four runs begin in ten seconds.
# The lock is given back first. Nothing is done in these seconds, and the admin command shouldn't hear that an update
# is at work.
ended() {
    local code=$?
    rm -rf -- "$COPY"
    if [ "$FROM_PAGE" = yes ]; then
        exec 9>&-
        sleep 3
    fi
    exit "$code"
}
trap ended EXIT
FILES=(/usr/bin/python3 -I "$COPY/release_files.py")
# A run that took up no request ends here (there was none, or it was refused). That isn't a failure of the unit.
no_request() {
    exit 0
}

# A run that died (it was killed, or the machine went down) left a status that says "running". This run holds the
# lock, so no other one is running. The status is set to failed before anything else is done.
"${FILES[@]}" stale "$RELEASE_STATUS"

# ---- What can be installed here at all ----------------------------------------------------------------------------
OLD="$(cat "$OPT/app/VERSION" 2>/dev/null || true)"
WHY_NOT=""
if ! [[ "$OLD" =~ ^[0-9a-f]{40}$ ]]; then
    WHY_NOT="no version of the console is installed here ($OPT/app/VERSION). Install it from a terminal first: docs/CONSOLE.md, \"Install\""
elif [ ! -f "$INSTALL_ARGS" ] || [ -L "$INSTALL_ARGS" ] || [ ! -s "$INSTALL_ARGS" ]; then
    WHY_NOT="this installation has no record of the words it was installed with ($INSTALL_ARGS). Run the installer once from a terminal, and after that you can update this way: sudo bash $OPT/app/deploy/console/install.sh --host NAME --repo DIR (add --only-bot if the console's Bot is this user's only one, or --no-bot if the console has no Bot)"
fi

# Is it a console without a Bot? The first word of the record says so (install.sh --no-bot).
ALONE=no
if [ -z "$WHY_NOT" ] && IFS= read -r -d '' FIRST < "$INSTALL_ARGS" && [ "$FIRST" = --no-bot ]; then ALONE=yes; fi

# ---- The version -------------------------------------------------------------------------------------------------
if [ "$FROM_PAGE" = yes ]; then
    # The only file of the service that root reads. release_files.py removes it and checks it. Only the commit in it
    # comes back here, and only if the whole request passed. The nonce stays in the status.
    SERVICE_UID="$(id -u "$SERVICE_USER" 2>/dev/null || true)"
    [[ "$SERVICE_UID" =~ ^[0-9]+$ ]] || die "there's no user $SERVICE_USER on this machine, so there's no service that could have asked for an update."
    # A request for the version that is installed already is refused without running the installer (the page never
    # asks for that). So is every request while this installation can't take one up (WHY_NOT).
    JUDGED=()
    if [[ "$OLD" =~ ^[0-9a-f]{40}$ ]]; then JUDGED+=(--installed "$OLD"); fi
    if [ -n "$WHY_NOT" ]; then JUDGED+=(--why-not "$WHY_NOT"); fi
    CODE=0
    NEW="$("${FILES[@]}" begin "$RELEASE_STATUS" --request "$VAR" "$REQUEST" "$SERVICE_UID" "${JUDGED[@]}")" || CODE=$?
    case "$CODE" in
        0) ;;
        4) no_request ;;   # there was none, or it was refused (printed above, and in the status)
        *) die "the request could not be taken up (release_files.py ended with $CODE; see its message above)." ;;
    esac
    [[ "$NEW" =~ ^[0-9a-f]{40}$ ]] || die "release_files.py didn't name a version."
else
    [ -z "$WHY_NOT" ] || die "$WHY_NOT. Nothing was changed."
    [ "$ALONE" = no ] || [ -z "$STATE" ] || die "this console has no Bot of its own, so $STATE has no meaning here. Leave it out. Nothing was changed."
    [ -n "$NEW" ] || NEW="$OLD"
    "${FILES[@]}" begin "$RELEASE_STATUS" --commit "$NEW"
fi

# ---- The installer's words ----------------------------------------------------------------------------------------
# The words as install.sh recorded them at the end of its last good run, with a NUL after each. They're handed on as
# they are, and no shell reads them. If that run had --only-bot, it's the first word of the record.
mapfile -d '' -t RECORDED < "$INSTALL_ARGS"
WAS=()
if [ "${RECORDED[0]}" = --only-bot ]; then WAS=(--only-bot); RECORDED=("${RECORDED[@]:1}"); fi
case "$STATE" in
    --only-bot) NOW=(--only-bot) ;;
    --trial) NOW=() ;;
    *) NOW=("${WAS[@]}") ;;
esac
# Words added for this run (--machines, --hide DIR). One that is in the record already isn't given twice. The
# installer checks them like every other word. A run that goes back doesn't get them: it goes back to what was there.
MORE=()
for index in "${!ADDED[@]}"; do
    case "${ADDED[$index]}" in
        --machines)
            [ "$ALONE" = yes ] || [[ " ${RECORDED[*]} " == *" --machines "* ]] || [[ " ${MORE[*]} " == *" --machines "* ]] || MORE+=(--machines) ;;
        --hide)
            word="${ADDED[$((index + 1))]}"; there=no
            for at in "${!RECORDED[@]}"; do
                if [ "${RECORDED[$at]}" = --hide ] && [ "${RECORDED[$((at + 1))]:-}" = "$word" ]; then there=yes; fi
            done
            if [ "$there" = no ]; then MORE+=(--hide "$word"); fi ;;
    esac
done
# The certificate and the nginx site are part of a run only if the installer has put a site in place. A console that
# was installed with --no-site and never opened stays that way.
SITE=()
if [ ! -L "$NGINX_LINK" ]; then SITE=(--no-site); fi

# How long one run of the installer may take. After that it gets TERM and ends through its exit trap, which stops the
# units and puts back what it moved aside. If it hasn't ended GRACE seconds later, it gets KILL. (Stopping a Bot can
# take 150 seconds, the TimeoutStopSec of its unit.) All of this fits into the 40 minutes of the unit
# (coding-wand-console-release.service.in): the wait for the lock (LOCK_WAIT_SECONDS), the run for the new version and
# the run that goes back, each 11 + 3 minutes at most, and the pause of a request (3 seconds). So the way back is
# always reached. Otherwise systemd would kill a run that doesn't end together with this script, and nothing would go
# back.
INSTALLER_SECONDS=660
INSTALLER_GRACE_SECONDS=180

# installed SHA FILE [--only-bot]: run root's copy of the installer for that version. Its first lines and
# pinned_tree.py fetch that version's own installer, check it against its hash and hand over to it. It gets nothing of
# this process's environment but PATH. Its output is kept in FILE for the status, and printed when it has ended (to
# the journal or to your terminal). The exit status is the installer's. If its time was up, that's a failure (124 or
# 137), and FILE says so.
installed() {
    local version="$1" said="$2" code=0
    shift 2
    timeout --kill-after="$INSTALLER_GRACE_SECONDS" "$INSTALLER_SECONDS" \
        env -i PATH="$PATH" /bin/bash "$COPY/install.sh" --version "$version" "${RECORDED[@]}" "$@" "${SITE[@]}" \
        > "$said" 2>&1 < /dev/null || code=$?
    if [ "$code" = 124 ] || [ "$code" = 137 ]; then
        printf '\nThe installer was still running after %s seconds, so it was stopped (%s).\n' "$INSTALLER_SECONDS" \
            "$([ "$code" = 124 ] && echo TERM || echo KILL)" >> "$said"
    fi
    cat -- "$said"
    return "$code"
}

# ---- The run -------------------------------------------------------------------------------------------------------
say "Installing version ${NEW:0:12}. Version ${OLD:0:12} is in place now. You'll see what the installer prints when it has ended."
RESULT=1
if installed "$NEW" "$COPY/said" "${NOW[@]}" "${MORE[@]}"; then
    "${FILES[@]}" end "$RELEASE_STATUS" done --old "$OLD" --output "$COPY/said"
    say "Version ${NEW:0:12} is installed."
    RESULT=0
elif [ "$NEW" = "$OLD" ]; then
    "${FILES[@]}" end "$RELEASE_STATUS" failed --output "$COPY/said"
    say "Version ${NEW:0:12} was not installed again (see the installer's messages above)."
else
    # Go back to the version that was there, as it was: with its own installer and the recorded words. If the first run
    # changed nothing, this one finds everything as it should be and changes nothing either.
    say "Version ${NEW:0:12} was not installed (see the installer's messages above). Going back to version ${OLD:0:12}."
    if installed "$OLD" "$COPY/said-going-back" "${WAS[@]}"; then
        "${FILES[@]}" end "$RELEASE_STATUS" failed --went-back yes --output "$COPY/said"
        say "Version ${NEW:0:12} was not installed. Version ${OLD:0:12} is in place again."
    else
        "${FILES[@]}" end "$RELEASE_STATUS" failed --went-back no --output "$COPY/said"
        say "Version ${NEW:0:12} was not installed, and version ${OLD:0:12} could not be brought back either. The messages of both installers are above: put right what they say, then run sudo console-admin install again."
    fi
fi
# If a request was taken up and dealt with, that isn't a failure of the unit, whatever became of the version.
if [ "$FROM_PAGE" = yes ]; then exit 0; fi
exit "$RESULT"
