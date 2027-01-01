#!/bin/bash
# Wand's console: remove it from this machine. Run this as root. The installer left root's own copy of this script at
# /opt/coding-wand-console/app/deploy/console/uninstall.sh (docs/CONSOLE.md, "Backing up, and removing it"):
#
#   sudo bash deploy/console/uninstall.sh                removes the units, the firewall rules, the nginx site, the
#                                                        admin command, the program, and the console Bot's own group
#                                                        in Antigravity's hooks file. The data stays
#   sudo bash deploy/console/uninstall.sh --purge-data   removes the data as well: every chat, upload and login, the
#                                                        Bot's state, and the system user
#
# A console without a Bot (install.sh --no-bot) is removed the same way. There's just nothing of a Bot to remove.
#
# It never touches the existing Bot (or that Bot's group in the hooks file), other services, other nginx sites, other
# nft tables, the CLIs' own records or the certificate. Remove the certificate yourself if you want it gone:
# sudo certbot delete --cert-name NAME.
set -euo pipefail
# Root's own PATH, whatever the caller's was: the directories in Ubuntu's secure_path, all of them root's.
# Some machines have a sudo that keeps the caller's PATH. Without this line, the tools named below would
# there be looked up wherever the caller says.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/console/layout.sh
. "$HERE/layout.sh"

say() { printf '%s\n' "$*"; }
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }

PURGE=no
case "${1:-}" in
    "") ;;
    --purge-data) PURGE=yes ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac
[ $# -le 1 ] || { usage >&2; exit 2; }
[ "$(id -u)" = 0 ] || die "run this as root: sudo bash $0${1:+ $1} (nothing was changed)"
cd /
# Root's alone, 0600 from the moment it's made, and set back to that if it's found otherwise (install.sh says why).
UMASK_WAS="$(umask)"; umask 077; exec 9> "$LOCK"; umask "$UMASK_WAS"
chmod 600 -- "$LOCK"
flock -n 9 || die "the installer (or another run of this script) is at work. Wait until it has ended. Nothing was changed."
# Who runs the console's Bot? The owner of its directory, which install.sh made for that user. This is read before
# anything is removed.
BOT_USER="$(stat -c %U "$BOT_DIR" 2>/dev/null || true)"
# Is it a console without a Bot? The first of the installer's recorded words says so. If the program is gone already,
# the Bot's directory does: such an installation never had one.
LOCAL_BOT=yes; FIRST=""
if [ -f "$INSTALL_ARGS" ]; then IFS= read -r -d '' FIRST < "$INSTALL_ARGS" || true; fi
if [ "$FIRST" = --no-bot ] || { [ ! -e "$OPT" ] && [ ! -e "$BOT_DIR" ]; }; then LOCAL_BOT=no; fi

# Each Bot of a user keeps a group of its own in Antigravity's hooks file, and agy runs every group's hook for every
# tool call of that user. The console Bot's group names the program that is about to go, so it's taken out first. The
# program's own code does that (agy_hook_out.py says what it lets pass), as the Bot's user and after the Bot has
# stopped, because a running Bot writes its group again. Root runs nothing of the program and opens nothing in that
# user's home. Whatever happens here, the removal goes on.
hook_group_out() {
    local home=""
    [ "$LOCAL_BOT" = yes ] || return 0
    if [ ! -x "$OPT/venv/bin/python" ] || [ ! -d "$OPT/app/src" ]; then
        say "The program is gone already and can't take its group out of Antigravity's hooks file, so that file wasn't changed."
        return 0
    fi
    if [ ! -f "$HERE/agy_hook_out.py" ]; then
        say "Note: agy_hook_out.py isn't beside this script, so Antigravity's hooks file wasn't changed."
        return 0
    fi
    if [ -n "$BOT_USER" ]; then home="$(getent passwd "$BOT_USER" | cut -d: -f6 || true)"; fi
    if [ -z "$home" ] || [ "$BOT_USER" = root ] || [ "$BOT_USER" = "$SERVICE_USER" ]; then
        say "Note: $BOT_DIR doesn't say who ran the console's Bot, so Antigravity's hooks file wasn't changed."
        return 0
    fi
    runuser -u "$BOT_USER" -- env -i HOME="$home" PATH=/usr/bin:/bin LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 \
        "$OPT/venv/bin/python" -I - "$OPT/app/src" "$BOT_DIR/state/agy-hook.sock" < "$HERE/agy_hook_out.py" 9>&- \
        || say "Note: the console Bot's group is still in the Antigravity hooks file of $BOT_USER (see above for why). It names a program that is gone now. agy skips a hook that can't start."
}

say "== the units"
# First the watch for an update asked for in the page, so that nothing starts an installer from here on. Then the
# release unit itself. If an update were at work, it would hold the lock, and this script wouldn't have got this far.
# But one that the watch started a moment ago waits for the lock (up to ten minutes, release.sh). It would take its
# request up and install the console again as soon as this script ends, even if it ends early (because nginx refuses
# its configuration, say). When it's stopped, it ends through its exit trap and hasn't taken anything up.
systemctl disable --now "$RELEASE_PATH_UNIT" 2>/dev/null || true
systemctl stop "$RELEASE_UNIT" 2>/dev/null || true
# Then the Bot, so that nothing talks to a service that is going away.
systemctl disable --now "$BOT_UNIT" 2>/dev/null || true
systemctl disable --now "$SERVICE_UNIT" 2>/dev/null || true
# If the service left a request that nobody took up, it's removed. A request is good for ten minutes, and a console
# installed again within that time would take it up. The service's note of it (asked.json beside it) goes too: with
# it, the page of that console would show the request as waiting and refuse new ones. The service is stopped, so no
# other request can come. The service's user does this: the files are that user's, and root follows no path there.
if id "$SERVICE_USER" >/dev/null 2>&1; then
    runuser -u "$SERVICE_USER" -- env -i PATH=/usr/bin:/bin rm -f -- "$REQUEST" "${REQUEST%/*}/asked.json" 9>&- \
        || say "Note: a request for an update, or the service's note of it, could not be removed (${REQUEST%/*}). If you install the console again within ten minutes, it would take that request up."
fi
systemctl disable --now "$FIREWALL_UNIT" 2>/dev/null || true
if command -v nft >/dev/null 2>&1; then nft delete table inet "$NFT_TABLE" 2>/dev/null || true; fi
rm -f "$UNIT_DIR/$BOT_UNIT" "$UNIT_DIR/$SERVICE_UNIT" "$UNIT_DIR/$FIREWALL_UNIT"
rm -f "$UNIT_DIR/$RELEASE_PATH_UNIT" "$UNIT_DIR/$RELEASE_UNIT"
systemctl daemon-reload

[ "$LOCAL_BOT" = no ] || say "== the console Bot's group in Antigravity's hooks file"
hook_group_out

if [ -L "$NGINX_LINK" ] || [ -e "$NGINX_LINK" ] || [ -e "$NGINX_SITE" ]; then
    say "== the nginx site"
    rm -f "$NGINX_LINK" "$NGINX_SITE"
    if nginx -t; then
        systemctl reload nginx
    else
        die "nginx doesn't accept its configuration without the site (see nginx's message above), so it was not reloaded. The units are gone. The program and the data are still there. Put nginx's configuration right, then run this again."
    fi
    # If the site had a port-80 server of its own for the certificate check (install.sh), that went with the site.
    if [ -d "$VAR/acme" ]; then
        say "The certificate was renewed through the site's own port-80 server, and that is gone too. So renewals will fail from now on. To remove the certificate: sudo certbot delete --cert-name NAME"
    fi
fi

say "== the admin command and the program"
rm -f "$ADMIN" "$ADMIN_BEFORE"
# The record of the installer's words and the status of the last update are in $OPT and go with the program.
rm -rf "$OPT"

if [ "$PURGE" = yes ]; then
    say "== the data"
    rm -rf "$VAR"
    if id "$SERVICE_USER" >/dev/null 2>&1; then
        userdel "$SERVICE_USER" || say "Note: the user $SERVICE_USER could not be removed (see the message of userdel above)."
    fi
    say "Removed, including the data. If a certificate was issued, it's still there."
else
    say "Removed. Still there: $VAR (chats, uploads, logins$([ "$LOCAL_BOT" = no ] || echo ", the Bot's state and settings")) and the user"
    say "$SERVICE_USER, who owns part of it. If you install the console again, it finds them and carries on with them."
    if [ -f "$HERE/uninstall.sh" ]; then
        say "To remove them too, run: sudo bash $HERE/uninstall.sh --purge-data"
    else
        # Run from root's own copy in $OPT, which went with the program.
        say "To remove them too, run this in a checkout of the repository: sudo bash deploy/console/uninstall.sh --purge-data"
    fi
fi
