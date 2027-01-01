# The console alone, in a container

This is Wand's console (the page, the login and the service) on a server that runs no Bot and no coding CLI. Every Bot
joins from another computer and connects out to this server. Nothing connects in to those computers. It's for a server
that has Docker and may be too old for the other installation (`deploy/console/install.sh`: Ubuntu 24.04, a systemd
unit). On Ubuntu 24.04 or later, that one installs the same console without Docker, with the word `--no-bot`
([CONSOLE.md](../../../docs/CONSOLE.md), section 3). [CONSOLE.md](../../../docs/CONSOLE.md) also says what the console is
and how to use it.

**Tested with the real Docker**: building the image, starting the compose file, the limits, the firewall unit, a copy and
its restore, and a change to another version and back. Beyond that, the scripts are tested with a stand-in for Docker in
front of the real service (`deploy/console/test_deploy_console_container.py`). **Never tested**: the printed site in a real
nginx, the oldest Docker and the oldest iptables that the next section allows, and a Bot on another computer joining such
a console.

## What it needs

- Root, and Docker 20.10.10 or later with compose v2 (`docker compose version`). If the container's log
  (`docker logs coding-wand-console`) says "can't start new thread", your Docker is older than that. The base image,
  `python:3.12-slim`, is taken from the registry when the image is built. If you use a mirror, give its name for the image
  with `--base`.
- On the host: `curl`, `ss` and `tar`; `git` if the version comes out of a checkout; and `python3` (3.6 will do), which
  only `add-machine` uses, to write the key file. Bash 4.2 is enough.
- An nginx on the host, a host name that points at the server, and a certificate for it. Getting the certificate isn't
  part of this.
- iptables 1.4.20 or later, for the firewall unit.
- About 200 MB of memory for the container, and disk space for the uploads (2 GB at most) and the copies.

## Install

**Make a copy of the tree that belongs to root.** Root runs what is in it, and puts some of it into `/usr/local/sbin`. So
`setup` refuses a tree that somebody else can write to, and a checkout usually is one. Run this in the checkout, as its
owner. (If the checkout is on another computer, carry the archive over.)

```bash
git rev-parse HEAD                                          # the 40 digits: COMMIT below
git archive --prefix=coding-wand-console-src/ HEAD console/zcb_console console/zcb_auth deploy/console \
    | sudo tar -xf - --no-same-permissions -C /root          # without that word the files stay writable by their group
```

**Then run this as root.** `HOST` is your host name. `COMMIT` is the 40 digits. Paste them with care: they become the name
of this tree, of the image, and of the version the page shows.

```bash
bash /root/coding-wand-console-src/deploy/console/container/setup --host HOST --commit COMMIT --check       # changes nothing
bash /root/coding-wand-console-src/deploy/console/container/setup --host HOST --commit COMMIT               # --language zh for Chinese
```

What the second command does:

- It builds the image `coding-wand-console:COMMIT`.
- It makes `/var/lib/coding-wand-console/data` (it belongs to the container's user, 0700) and the instance in it.
- It writes `/var/lib/coding-wand-console/compose.yaml` and starts the container.
- It puts two commands into `/usr/local/sbin`: `console-admin` and `console-container-backup`.
- At the end it asks both ports from the host, without a session and without a key. Both must answer 401.
- The last thing it says is `NOT CONFINED`, until you've done the next step (the firewall).

The ports are 18490 for the page and 18492 for Bots on other machines (`--phone-port`, `--remote-port`), on 127.0.0.1 only.

**Use the container only on a host where every account is yours.** Its ports are above 1024, where every account of the
host may listen. Whenever the container is down (a new image, a restart, a boot before Docker is up), any local account can
take one of them. nginx then hands that account's process people's session cookies, the digits of a login and a Bot's key.
That's why the installation without a container (`deploy/console/install.sh --no-bot`) has its ports below 1024.

### The firewall

Do this before anybody uses the console. `USER` is the user nginx's workers run as (`ps -o user= -C nginx` shows it). The
number of the container's user and the ports are the ones of your console: `setup` prints this command with your own at its
end.

```bash
bash /root/coding-wand-console-src/deploy/console/container/setup --print-firewall --nginx-user USER --uid 61000 --phone-port 18490 --remote-port 18492 > /etc/systemd/system/coding-wand-console-firewall.service
systemctl daemon-reload && systemctl enable coding-wand-console-firewall && systemctl restart coding-wand-console-firewall
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18490/c/me                          # root: 401
runuser -u nobody -- curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18490/c/me     # refused: 000
docker exec coding-wand-console python3 -c 'import socket; socket.create_connection(("127.0.0.1", 18490), 3)'   # refused
```

- **After anything reloads this machine's firewall** (`firewall-cmd --reload`, a restart of `iptables`), run
  `systemctl restart coding-wand-console-firewall`. `iptables -S CODING_WAND_CONSOLE` shows whether the rules are there.
  `systemctl status` can't tell you.
- **If the console's ports change**, print the unit again and put it in place as above.
- **There is one such unit on a machine.** It doesn't cover a second console beside the first.

### nginx

The printed file says at its top which nginx it needs. Read that first. Then put the file where your nginx includes its
sites from, after the site that is the default for port 443:

```bash
bash /root/coding-wand-console-src/deploy/console/container/setup --print-nginx --host HOST --cert /PATH/fullchain.pem --key /PATH/privkey.pem > /WHERE/YOUR/SITES/ARE/coding-wand-console.conf
nginx -t && nginx -s reload
curl -s -o /dev/null -w '%{http_code}\n' https://HOST/c/me                                    # 401
```

If your other sites on port 443 don't use HTTP/2 (`nginx -T | grep -c 'listen.*http2'` says 0), add `--no-http2`. On an
nginx before 1.25.1, this site would otherwise switch it on for all of them.

### The first machine and the first person

Add the machine first, then the person: in a console without a machine there's nothing to open. Then make a link for your
phone.

```bash
mkdir -m 700 -p /root/machines
console-admin add-machine home-pc --keyfile /root/machines/home-pc.keyfile                # --paths windows for a Windows PC
console-admin add-person --login LOGIN --role owner --machine home-pc --root /srv/work
console-admin link LOGIN
```

- **Type these in your own terminal, not through an agent.** `add-person` prints the TOTP secret, once (as text: there's no
  QR code from a container). `link` prints a link that sets up a device.
- **Carry the key file to the other computer yourself** and set up the Bot there, as CONSOLE.md says in "Another computer
  in the same page". Then delete the file here.
- `console-admin --help` lists the other commands. They're the same as without a container, with two exceptions: `setup`
  takes the place of `install`, and `adopt` is refused (it needs a Bot beside the console).

### A copy every night

The copy is on the same machine:

```bash
echo '17 3 * * * root /usr/local/sbin/console-container-backup > /dev/null' > /etc/cron.d/coding-wand-console-copy
console-container-backup                                                                  # one now, to see that it works
```

## Updating, and going back

**Make a copy first** (`console-container-backup`): going back may need it, as you'll see below. Then make a new copy of
the tree, as above. (Run `rm -r /root/coding-wand-console-src` before that, or files that the new version no longer has
stay in it.) Then run the same command with the new commit. The page has no connection for a few seconds.

```bash
bash /root/coding-wand-console-src/deploy/console/container/setup --commit COMMIT
```

The instance knows its host name and its ports by now. `--base`, `--name` and `--dir` aren't recorded, so give them again
if you gave them before. Every run, even one with `--check`, looks whether the firewall's rules are there for this console's
ports and user, and ends with `NOT CONFINED` if they aren't.

**To go back**, run `setup --commit THE-OLD-COMMIT`. The previous image is still there, and the run names it at its end, so
nothing is built. **Going back changes the program and not the data.** When a newer version starts, it adds what it needs to
the databases, and that stays. An older version usually passes over it, but it can also refuse to start.
`docker logs --tail 50 coding-wand-console` says why:

- `schema version ... is newer`: the login's database has a newer format. Then only the data from before the update helps,
  so you need the copy you made first.
- `unknown settings [...]`: `config.json` has a setting that this version doesn't know. Take those lines out.

About the images:

- **Security updates of Python and its base image** come with a rebuild: the same command with `--rebuild`, which asks the
  registry for a newer base image. Do that now and then, even without a new version.
- **Know what you build on.** The base image is the Python that reads the TOTP secrets, and it's whatever its name stood for
  on the day of the build. With a mirror, you have to trust the mirror for that. So build on a digest instead of a tag
  (`--base MIRROR/python@sha256:...`), and compare it with the digest of the official image. It then stays the same until
  you name another one, even with `--rebuild`. `docker image inspect -f '{{.RepoDigests}}' python:3.12-slim` (or the
  mirror's name for it) shows the one on this machine. If it isn't listed, run `docker pull` with that name first: a build
  doesn't always leave its base there.
- `docker image ls coding-wand-console` lists the images. `docker image rm coding-wand-console:COMMIT` removes one that you
  won't go back to.

## The copies

The copies are in `/var/lib/coding-wand-console-copies`, for root only, because they have the TOTP secrets in them. The
newest seven are kept. Each one is a directory laid out like `data/`. The databases are taken through SQLite's own backup
while the service runs, and uploads that didn't change are shared between the copies. The copies are on the same disk: if
you lose the server, you lose them too. To put one back:

```bash
docker stop coding-wand-console
mv -T /var/lib/coding-wand-console/data /var/lib/coding-wand-console/data.before
cp -a /var/lib/coding-wand-console-copies/THE-ONE /var/lib/coding-wand-console/data
docker start coding-wand-console
```

What was said after the copy is gone from the page. The CLI sessions are on the other computers and aren't touched. You
don't have to do anything to the Bots, and you should leave their state directories as they are: a Bot passes over a message
whose number it has seen, and the copy is prepared so that the next message gets a number far above the last. When the page
answers and everything is as it should be, delete `data.before`.

## What nobody does for you

Some of this is said above: the firewall and its restart, the tree that belongs to root, HTTP/2 and IPv6 in the site, your
own terminal and the key file, a copy before an update and one on another disk, `--rebuild` now and then. And there are
things that no script here can see:

- **nginx's user must be used for nothing else.** If it's `nobody` (the default of an nginx built from source), or a user
  that also runs PHP or another application, all of those may connect to the two ports and claim any client address.
- **TLS is as your nginx has it.** The site names no protocols and no ciphers. They come from the `http` block, or they're
  the defaults of that build, which on an old one include TLS 1.0 and 1.1 (`ssl_protocols`).
- **The rest of the `http` block counts too.** Behind a load balancer or a CDN, nginx must be told the client's address
  (`set_real_ip_from`, `real_ip_header`), or everybody is one client to the login's limits. A `proxy_cache` or
  `proxy_intercept_errors on` there would reach into this site.
- **What may come in from outside** is up to the machine's own rules or the cloud's security group. Open ports 443 and 80 as
  your nginx needs them, and nothing of the console's.
- **Nobody checks the commit you type.** The tree gets that name, and an image that is there under a name isn't built again.
  So a wrong name stays wrong until `--rebuild`.
- **Some words aren't recorded.** If you forget `--name`, you change the other console. If you forget `--base`, you build on
  Docker Hub's image. If you forget `--dir`, `setup` notices and refuses.
- **The seconds of a restart.** While the container restarts (an update, a crash, a boot), a local user could take one of its
  ports, and nginx would hand them what the browsers send. Only `setup` looks who holds the ports, at its end. Don't use this
  on a machine whose local users you don't trust.

## Removing it

```bash
docker compose -f /var/lib/coding-wand-console/compose.yaml down
systemctl stop coding-wand-console-firewall; systemctl disable coding-wand-console-firewall
rm /etc/systemd/system/coding-wand-console-firewall.service /etc/cron.d/coding-wand-console-copy
rm /usr/local/sbin/{,zcb-}console-admin /usr/local/sbin/{,zcb-}console-container-backup
docker image ls coding-wand-console            # then docker image rm coding-wand-console:COMMIT for each
```

Then take the site out of nginx (`nginx -t`, reload), and run `systemctl daemon-reload`. The data is still there. If you
don't want any of it any more, delete `/var/lib/coding-wand-console` and `/var/lib/coding-wand-console-copies`.

## What the container may and may not do

- It's **on the host's network**, not on one of Docker's. The service listens on loopback addresses only, and it believes
  the client address that nginx names only if the connection comes from loopback. The login's rate limits count by that
  address, and behind Docker's own network every client would look the same. Nothing is published to any other address.
- So, **until the firewall unit is in place**, the program in it could open connections, even to this machine's own services,
  and every local user could connect to its two ports. With the unit, its user can only send answers from these two ports to
  this machine. It can't start a connection, and if it opened another port, nobody would get an answer from it. Only nginx's
  user and root can connect to it. The service itself never needs more than that.
- It runs as a user of its own, a number without a name (61000, or `--uid`), without capabilities and without a way to get
  any. Its file system is read-only. It writes to `/data`, the only directory of the host it sees, and to a small `/tmp` in
  memory. Its limits are 200 MB of memory and 100 MB of swap, one core, 960 threads and 30 MB of log.
- The image has the program in it and no data, no key and no address. There's no secret in `compose.yaml`.
- Whoever may use Docker on the host is as good as root there, and can read everything the console keeps.
- If SELinux confinement is switched on in Docker itself (`selinux-enabled`), the container may not get into the data
  directory. That isn't tested.
