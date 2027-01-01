# The console's deployment: names and places. Sourced by install.sh, uninstall.sh and release.sh.
# The admin command (console-admin) is installed on its own and repeats what it needs.
# test_deploy_console.py checks that the two agree.
# The only thing decided here is which names apply: the ones written out below, or, on a machine that has an
# installation from before the rename, the ones that installation was made with ("The old names").
# shellcheck shell=bash disable=SC2034

SERVICE_USER="codingwandconsole"     # runs the console service and owns its instance directory; no login, no home
OPT="/opt/coding-wand-console"       # the program: root's, read-only to everybody else
VAR="/var/lib/coding-wand-console"   # the data: everything a backup has to take
UNITS_ARE="coding-wand-console"      # what each unit's name begins with
NFT_TABLE="codingwandconsole"        # our own table: no other table is read or written
# nginx. The default site of a machine as a rule has no server_name, and is the default because it's loaded first.
# So this site must come after it: it goes into sites-enabled (conf.d is loaded before that) under a name that
# sorts last.
NGINX_SITE="/etc/nginx/sites-available/coding-wand-console"
NGINX_LINK="/etc/nginx/sites-enabled/zzz-coding-wand-console"
NGINX_LOG="/var/log/nginx/coding-wand-console.error.log"
LOCK="/run/coding-wand-console-install.lock"
# The old names. An installation from before the rename keeps them for good. An update finds it by its directories
# (by the data's alone if it was uninstalled without --purge-data), updates it where it is and moves nothing. With
# the new names there would be a second, empty console beside it, and its ports would be taken.
if [ -d "${OPT%/*}/zcb-console" ] || [ -d "${VAR%/*}/zcb-console" ]; then
    SERVICE_USER="zcbconsole"
    OPT="${OPT%/*}/zcb-console"
    VAR="${VAR%/*}/zcb-console"
    UNITS_ARE="zcb-console"
    NFT_TABLE="zcbconsole"
    NGINX_SITE="${NGINX_SITE%/*}/zcb-console"
    NGINX_LINK="${NGINX_LINK%/*}/zzz-zcb-console"
    NGINX_LOG="${NGINX_LOG%/*}/zcb-console.error.log"
    LOCK="${LOCK%/*}/zcb-console-install.lock"
fi
INSTANCE="$VAR/service"              # the service's instance directory (two SQLite files, uploads, config.json)
ETC="$VAR/etc"                       # the console Bot's configuration directory (root's; the Bot's group reads)
BOT_DIR="$VAR/bot"                   # the console Bot's state and data directories (the Bot's user's)

# Both listeners stay on the loopback address. nginx proxies the first. Only the Bot's user may connect to the
# second (firewall.nft.in).
# The ports are below 1024, where only root or a process with CAP_NET_BIND_SERVICE may listen. The service's unit has
# that one capability, and its SocketBindAllow= lines limit it to these ports. So no other account of the machine can
# take one of them while the service doesn't hold it (an update, a restart, a boot), and get from nginx what is meant
# for the service. (The first versions used other ports. A run of install.sh moves such an installation:
# see "The ports of an installation" there.)
PHONE_HOST="127.0.0.1"; PHONE_PORT=884
BOT_HOST="127.0.0.1";   BOT_PORT=885
# The way in for Bots elsewhere (install.sh --machines): a third listener of the service, on the phone listener's
# address. nginx proxies /api/v1/ to it.
REMOTE_PORT=886
# The ids the service gives to people: from 10, never used twice. The Bot allows this whole range, so
# you can add a person without changing the Bot's settings and without a restart.
PEOPLE_FIRST=10; PEOPLE_LAST=29

SERVICE_UNIT="$UNITS_ARE.service"
BOT_UNIT="$UNITS_ARE-bot.service"
FIREWALL_UNIT="$UNITS_ARE-firewall.service"
# An update asked for in the page. The service writes one file. The path unit sees it and starts the release unit,
# which is root's and runs release.sh. What root keeps for that:
RELEASE_UNIT="$UNITS_ARE-release.service"
RELEASE_PATH_UNIT="$UNITS_ARE-release.path"
REQUEST="$INSTANCE/release/request.json"   # the service's: the one file of its own that root reads
INSTALL_ARGS="$OPT/install.args"     # the words the installer last ran with (root's, 0600, NUL after each)
RELEASE_STATUS="$OPT/release.json"   # what became of the last release (root's, 0644: the service reads it)
UNIT_DIR="/etc/systemd/system"
# This user's existing Bot, as deploy/install.sh installs it. The console's installer only asks whether it runs
# (install.sh --only-bot) and never starts, stops or changes it.
EXISTING_UNIT="coding-wand.service"

# The directory the certificate check (/.well-known/acme-challenge/) is answered from. This one is the console's own:
# the site gets a port-80 server of its own for the host name that serves it. Where port 80 of the machine already
# answers the check for every host name from another directory, install.sh is told (--acme-webroot), and the
# certificate is issued without the site having a port-80 server.
ACME_WEBROOT="$VAR/acme"

ADMIN="/usr/local/sbin/console-admin"
ADMIN_BEFORE="${ADMIN%/*}/zcb-console-admin"   # its old name: a link to it, so that you can type either
