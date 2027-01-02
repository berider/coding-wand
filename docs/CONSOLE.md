# The console: your coding CLIs in a web page

> **中文摘要**：「我的魔杖」是一个网页（手机、电脑都能开），在你自己的服务器上驱动 Claude Code、Codex、Antigravity
> 这些命令行工具：每个对话就是一个 CLI 会话，各 CLI 自己的命令照旧能用。装在一台 Ubuntu 24.04 服务器上，
> 要一个指向它的域名；登录靠设备 + 验证器 App 的六位码。agent 以你的 Linux 用户身份运行，能做这个用户能做的一切。
> 页面和服务说英文或中文，安装时选定一种（`--language zh` 是中文）。安装步骤和清单见下文英文。

You need a server, and a subscription to one or more of the coding CLIs. This page is for you, and for the coding agent
you may hand it to. It says what the console is, what you need, which commands to run and in what order, and what's
particular to this project. Other projects' tools (nginx, certbot, an authenticator app) are named here, not taught:
for those, go by their own documentation. An agent that does the install needs the network and has to write outside its
working directory; one that runs in a sandbox needs both allowed before it starts.

## 1. What it is

It's a web page for running **Claude Code, Codex and Antigravity** on your own server. The phone in your pocket is the
wand; the server does the work. The page is made for a phone and works fine on a computer. Each chat is one session of one
CLI, in a directory you choose. Type what you'd type in the CLI, and everything comes back to the page: answers,
progress, files and questions. Behind it is this project's Bot, the program that runs the CLIs
([BOT.md](BOT.md) says what it may do and how to give it tools of your own), with a small service in front.

It's for **a subscriber of one or more of these CLIs, on a server of their own**, who wants to keep working from the
phone. Any one CLI is enough, and you can add the others later.

It is not:

- a way to share a subscription: every turn runs under the CLI login on your server, for your own use (the
  [note on subscriptions](BOT.md#a-note-on-subscriptions) says more, including what Google says about Antigravity);
- a sandbox: the agents run as your Linux user (section 7);
- a chat room: up to twenty people can have a login, but each sees only their own chats, and on one computer everybody's
  agents act as the same user (section 6 has the way for people who each bring a computer);
- a source of push notifications: an open page counts what's unread and can play a sound, a closed one is silent;
- an installer for Windows or macOS servers (for a PC or a Mac by itself, see section 6).

The page, the login and the service speak English or Chinese. You choose one for the whole installation (section 3).
Where this document names something on the page, it gives the English label and the Chinese one.

## 2. What you need

- A server with **Ubuntu 24.04** or later (its `/usr/bin/python3` must be 3.12 or newer, because the service runs on
  it). 2 vCPU and 4 GB of memory are enough for one person.
- A **domain name** (or a subdomain) whose DNS record points at the server, and ports 80 and 443 reachable
  from the internet: the certificate is issued over port 80. (If only your own devices are to reach the console, there's
  a way without either: "Over Tailscale, without a domain" at the end of section 3.)
- From Ubuntu's packages: **nginx**, **certbot**, **nftables** (`nft`), **git**, and Python's `venv`.
- A Linux user that runs the Bot and owns the CLI logins. It must not be root, and its home directory must be closed to
  other users (Ubuntu's default is). Your own account will do; a dedicated one is the better boundary (section 7).
- **At least one CLI installed and logged in as that user**, as its vendor describes. The Bot looks for the CLIs in
  `~/.local/bin`, `/usr/local/bin` and `/usr/bin`, and its unit's PATH is those and `/bin`. If a CLI is installed
  somewhere else (by a Node version manager, say), link it into `~/.local/bin` yourself, and link `node` with it when the
  CLI is started through `node`.
- One or more directories for the agents to work in (for example `~/work`), made by that user.
- An **authenticator app** on your phone (any TOTP app). Optional: `qrencode`, which shows the secret as a QR code.

If your server reaches the CLIs' vendors only through a proxy or a VPN, set that up for the user first. The console adds
nothing for it.

## 3. Install

**Tested**: the console alone (`--no-bot`), that is the installation with its rules, its certificate and its site,
running it again, and updates from the terminal. **Tested only with stand-ins** for root and systemd: the installation
with a Bot beside the console, an update from the page, the way back to an earlier version, and the uninstaller. So read
what `--check` says, try it on a server you can afford to set up again, and tell us what differs.

As the user who runs the Bot, get the repository and make its virtual environment:

```bash
git clone https://github.com/berider/coding-wand.git ~/console && cd ~/console
python3 -m venv .venv && .venv/bin/pip install -e .
mkdir -p ~/work
```

Then run five commands from that checkout. In them:

- `HOST` is your domain name.
- `/home/YOU/work` is the directory the agents work in. For several directories, give the word once for each.
- **The language** is English unless you give the first installation `--language zh` (to the `--check` and the `--no-site`
  run). It applies to the page, the login and the service. To change it once the console is installed, change the
  `"language"` field of `/var/lib/coding-wand-console/service/config.json` and run `sudo systemctl restart coding-wand-console`.
- **The name** the page and the login show (`Wand` in English) is the `"app_name"` field of the same file, and you
  change it the same way. The browser's tab and the page put on a phone's home screen have that name too. The Android
  app ([android-console/](../android-console/README.md)) doesn't follow it: it's called 我的魔杖 on a Chinese phone and
  Wand on any other, unless you build your own with another name.
- **The commands with `sudo`** are run by an account that may use it. If that isn't the Bot's user (a dedicated user is not
  in `sudo`), add `--bot-user USER` to every `install.sh` command with `sudo`, use the checkout's full path for `--repo`
  and the script, and give the commit by its id, read as the Bot's user:
  `sudo -u USER git -C /home/USER/console rev-parse HEAD`.

Before the first `sudo`, know what root will run. Every `sudo bash deploy/console/install.sh …` (the `--check` with `sudo`
too) runs the first lines of the checkout's script and its `deploy/console/pinned_tree.py` as root. Those take the rest of
the installer out of the commit, by its hash. But the checkout belongs to the Bot's user, so the agents can write to it
too. On a server where agents have already worked, compare those two files with a fresh clone of the same commit first.
After the `--no-site` run, root runs only its own copy (`/opt/coding-wand-console/app/…`).

```bash
bash deploy/console/install.sh --host HOST --version "$(git rev-parse HEAD)" --repo "$PWD" --workspace-root /home/YOU/work --check
sudo bash deploy/console/install.sh --host HOST --version "$(git rev-parse HEAD)" --repo "$PWD" --workspace-root /home/YOU/work --no-site
sudo console-admin add-person --login LOGIN --role owner --root /home/YOU/work
sudo bash /opt/coding-wand-console/app/deploy/console/install.sh --host HOST --repo "$PWD" --site-only
sudo console-admin link LOGIN
```

What each command does, and what to look for:

1. **`--check`** changes nothing. It prints `ok`, `NOTE` and `PROBLEM` lines and the steps a run would take. A `PROBLEM`
   says what to do about it (a missing package, a directory that isn't there, a DNS record that doesn't point here). Then
   run it again with `sudo` in front, because root sees what the first run had to skip.
   - On a server without a public address on its own interfaces (most cloud servers, for IPv4), the DNS check asks for
     `--public-address ADDR`, the address in your DNS record. Add it to every command that names `--host`.
   - `--check` can't try the CLIs. The `--no-site` run finds a CLI whose program or home directory is missing for that
     user (one that was never run there). If that leaves no CLI at all, it stops at the Bot's settings and prints the
     command that says why: put it right and run it again.
   - It doesn't notice an expired login. Start each CLI once as that user and make sure that it answers.
2. **`--no-site`** installs everything but the certificate and the nginx site: a system user `codingwandconsole` for the service,
   the program under `/opt/coding-wand-console` (root's, read-only), the data under `/var/lib/coding-wand-console`, two systemd units
   (`coding-wand-console`, `coding-wand-console-bot`), firewall rules for the two local ports (884 for the page, 885 for the Bot; 886 is
   the one for Bots on other computers, section 6), and the command `console-admin`. It ends with
   `Installed. The console answers on this machine only` and
   `The console's Bot is set up as this user's only Bot on this machine.`
3. **`add-person`** makes your login, with the owner role, and sets the directories your chats may open in (each must lie
   under a `--workspace-root`). It prints the **TOTP secret once**, as text, and as a QR code if `qrencode` is installed.
   Put it into your authenticator app now.
4. **`--site-only`** asks certbot for a certificate and installs the nginx site. It ends with `All set: https://HOST`.
   - **Port 80.** If no other web server is there for the certificate check, the site gets a port-80 server of its own
     for `HOST` (it answers the check and sends everything else to https) and keeps it for the renewals. If something else
     already serves `/.well-known/acme-challenge/` on port 80, name its directory with `--acme-webroot DIR`. Give that word
     to every run (`--check`, `--no-site`, `--site-only`), as with `--public-address` above, because the updates use the
     words of the `--no-site` run.
   - **Expiry mails.** certbot makes its account without an e-mail address. To get its expiry mails, add one later
     (`sudo certbot update_account --email ADDRESS`).
   - **HTTP/2.** If other sites on the server share port 443 and don't use HTTP/2
     (`sudo nginx -T | grep -c 'listen.*http2'` says 0), give `--no-http2` to every run: before nginx 1.25.1, this site
     would switch HTTP/2 on for all of them. For the first site, the checks ask nginx themselves, and they stop the run
     when the word doesn't fit what the other sites do, either way. If the other sites don't all do the same, the checks
     say so in a NOTE with what they counted, and go by your word.
   - **If a paragraph `NOT CONFINED` follows**, the firewall rules for the service's local ports aren't there (because
     nginx or `nft` was installed after step 2, say). The paragraph tells you what to run.
5. **`link`** prints a **one-time link**, good for ten minutes and one use. Open it on your phone and enter the code from
   the authenticator: that sets up the device. On an iPhone, do this in Safari first, and only then "Add to Home Screen".

The TOTP secret and the link are secrets: whoever has both can set up a device as you. Run `add-person`, `link` and
`reset-totp` in your own terminal, never through an agent: an agent's transcript goes to its vendor.

If a run stops, it says which step stopped it. Run it again: it starts from the top and changes only what differs.
`--render DIR` writes the units, the site, the firewall rule and the Bot's settings into a directory for you to read, and
changes nothing. `bash deploy/console/install.sh --help` lists every word.

You may want to change some defaults. The memory limits are sized for a 4 GB server (`MemoryMax=1536M` for the Bot and the
CLIs it runs, `200M` for the service). Raise them with a drop-in (`sudo systemctl edit coding-wand-console-bot`), which the
installer leaves alone. The Bot runs three turns at once by default. [BOT.md](BOT.md#adding-your-own-tools) says where its
other settings go.

**The console without a Bot.** If the server is only to hold the page, and every Bot runs on another computer (section 6),
the word `--no-bot` installs the console alone, confined as above. Of section 2 you then need the server, the domain name,
nginx, certbot, `nft`, git and the authenticator app; you don't need a CLI, a user for a Bot, a `.venv` or a directory to
work in. The service is limited to 200 MB of memory. Choose at the start: you can't turn one kind of installation into the
other.

```bash
git clone https://github.com/berider/coding-wand.git ~/console && cd ~/console
bash deploy/console/install.sh --no-bot --host HOST --version "$(git rev-parse HEAD)" --repo "$PWD" --check
sudo bash deploy/console/install.sh --no-bot --host HOST --version "$(git rev-parse HEAD)" --repo "$PWD" --no-site
sudo bash /opt/coding-wand-console/app/deploy/console/install.sh --no-bot --host HOST --repo "$PWD" --site-only
mkdir -m 700 -p ~/machines
sudo console-admin add-machine home-pc --keyfile ~/machines/home-pc.keyfile   # --paths windows for a Windows PC
sudo console-admin add-person --login LOGIN --role owner --machine home-pc --root /srv/work
sudo console-admin link LOGIN
```

`add-machine` writes the machine's key file, which holds the key for that computer's Bot and the console's address.

Points 1, 4 and 5 above hold here too, and `--language`, `--public-address`, `--acme-webroot`, `--no-http2` and `--hide`
are the same words. Then set up the Bot on the other computer (section 6; the way in for it is open already, so you don't
need `install --machines`). A few things to know:

- The machine comes before the person: without a machine, `add-person` is refused.
- Keep the checkout: git reads it, as its owner, for every update.
- You install updates from the server's terminal (section 5), not from the page.
- If you work as root there, clone the repository where every user can read it (`/srv/console`, say; not under `/root`).
  git then reads it as `nobody`, never as root.

**Over Tailscale, without a domain.** If only your own devices are to reach the console, `tailscale serve` can stand in
front of it instead of nginx. Then you need no domain name, no open port, no nginx and no certbot. **This way isn't tested
yet**: by the code it should work, so tell us what differs.

1. Put the server in your tailnet and settle its name: steps 1 to 4 of
   ["From the phone"](../console/DESKTOP.md#from-the-phone) in console/DESKTOP.md. That name
   (`NAME.TAILNET.ts.net`) is `HOST`, and it can't change later.
2. Run the `--check` and the `--no-site` command from above with `--nginx-user root` added: Tailscale runs as root, and the
   firewall rule then lets nobody else in. `--check` looks at the domain's DNS record too, unless you add `--no-site` to it.
3. In `/var/lib/coding-wand-console/service/config.json`, set `"client_ip_header"` to `"X-Forwarded-For"`, then run
   `sudo systemctl restart coding-wand-console`. The sign-in limits then count by device. Without it, anyone who can reach
   the page can write a made-up address there.
4. `sudo tailscale serve --bg 884`. If `sudo tailscale serve status` shows that port 443 already leads elsewhere, don't run
   it: it would take that address away.
5. `sudo console-admin add-person …` and `sudo console-admin link LOGIN`, as above. Leave out `--site-only`.

Section 6 (Bots on other computers) needs the nginx site and doesn't work this way.

**The same in a container.** On a server that has Docker, or one that's older than Ubuntu 24.04, the console without a
Bot can run in a container instead: [deploy/console/container/README.md](../deploy/console/container/README.md).
The `console-admin` commands on this page are the same there, but you install updates with its `setup`, not from the
page. Use one of the two on a server, not both.

## 4. Daily use

- **Each chat is a CLI session.** Start one from the list: choose the CLI and the directory, and give it a title. The same
  form attaches a session you started somewhere else. You can pin, archive and search chats from the list.
- **What you archive stays, with one exception: workers.** The chat of a worker (one that an agent started for a piece of
  work) goes into the archive by itself one quiet day after the worker finished. An archived worker is deleted after seven
  quiet days, along with those of its files that no other chat has.
- **Search** is in the menu, under the list's own search box, and in a chat's menu. It finds messages that hold every
  word you type ("double quotes" keep words together). It also finds files that were sent, by name; give no name and it
  lists them all. Look through all chats or just the open one, with the archived ones or without. Tap a message it found,
  or the button beside a file, and the chat opens at that place.
- **Each CLI keeps its own commands.** Type `/` and the page lists what the CLI in that chat reports. If the Bot has a
  command of the same name (`/model`, `/effort`, `/new`, `/stop`, `/compact` and more; `/bot help` lists them), you get
  the Bot's, with or without `/bot` in front. Every other `/name` goes to the CLI. Codex takes no typed commands of its own
  through the Bot, only the Bot's. [USER_GUIDE.en.md](USER_GUIDE.en.md) describes the Bot's commands.
- **Buttons** behind the "+" beside the input give you the Bot's commands without typing (model, effort, context, stop,
  retry and more). The owner can add buttons of their own (**My spells**): `sudo console-admin buttons FILE`, where FILE is a JSON
  list of `{"label": …, "text": …}` (optional `confirm`, `backends`). A button sends its text as if you'd typed it.
- **Files** go both ways. Attach them to a message (50 MB a file); what an agent writes and names comes back as an
  attachment. Everything a person has sent counts together, up to 512 MB (`max_person_upload_bytes` in the service's
  `config.json`). A file that was uploaded and never sent is removed after seven days.
- **An Android app**, if you'd rather have one than a browser tab: a full-screen window around this page. The package is
  on the releases page of the repository, and it asks for your console's address the first time you start it. You can also
  build the app from its sources and sign it with a key of your own.
  [android-console/README.md](../android-console/README.md) describes both, and how to check the package you downloaded.
  The app opens addresses without a port only.
- **Voice** works in Antigravity chats: while the input is empty, the button beside it is a microphone. It records a
  message of up to two minutes, which goes to the CLI as a sound file for the model to listen to. Claude Code and Codex
  take no sound, so their chats don't have the button.
- **Waiting on you (待你处理)** collects what the agents ask you in the middle of a turn. You get a button at the top of the
  chat and a mark in the list, and each question has its options as buttons.
- **Forward to… (转发到…)** in a message's menu sends a piece of it into another of your chats.
- **Boards (留言板)** are notice boards: the agents of several chats, on one computer or on several, leave each other
  messages there.
  - Make one with **New board (新建留言板)** in the form for a new chat, and give it a name. Then add the chats that are to
    use it: send `/board NAME` in each, or take **Boards (留言板)** behind its "+". `/board leave NAME` takes a chat out
    again. A line on the board says so each time.
  - Only the agents of those chats can read the board and post to it; the others don't learn that it's there. That keeps
    an agent from looking unasked. It's no wall against a program on the same computer: the agents run as the Bot's user
    (section 7).
  - Then tell an agent, in its own chat, what to do ("post what you changed to the board X", "see what is new on the board
    X"). A message on a board starts no work and wakes nobody.
  - Over each message stands who wrote it (the computer, the CLI, the chat) and, after an arrow, whom it's for: some chats
    by name, or everyone. An agent has to say whom a message is for, and reads only what is for its own chat or for
    everyone.
  - In the list a board has a mark of its own. You can read it there, rename it and archive it, but only agents write on
    it. Their command is `agent-board`, and a chat posts at most 20 messages until you next write in it.
  - Boards are the owner's alone. [USER_GUIDE.en.md](USER_GUIDE.en.md) has the details.
- **Bot news (通知)** in the list holds what the Bot says outside any chat (a CLI's new version, a login about to end).
- **Another computer of yours** can join the same page with its own chats: section 6.
- **Devices and people.** `sudo console-admin --help` lists the commands for a lost phone (`devices`, `revoke`,
  `logout-all`, `reset-totp`), for locking a person out (`lock`, `unlock`) and for reading the `audit` log. To add a second
  person, run `sudo console-admin add-person --login NAME --machine MACHINE --root DIR` (a member), then `link NAME`.
  MACHINE is the computer that DIR is on, as `list-machines` names it. Without `--machine` it's this server, which a
  console without a Bot refuses. You also have to tell the Bot on another computer about them (section 6,
  `WAND_ALLOWED_USER_IDS`).

## 5. Updating

The page's menu has a row **Version (版本)** (owner only). It shows the installed version and the titles of the commits that
the branch `main` of your checkout has beyond it. Getting new commits into the checkout is up to you (`git pull` as the
Bot's user): the console fetches from nowhere. **Update to … (发布)** asks for a code from your authenticator and installs that
commit as root, from the hashed objects of the repository. The page loses its connection for a minute or two and then loads
itself again. If the new version doesn't come up, the one before is put back by itself. **What you agree to is a commit id
and its titles, not code you have read.**

From a terminal, the same:

```bash
sudo console-admin install --version SHA    # that commit, with the words of the last installation
sudo console-admin install                  # the installed version again
```

If a version needs a new Python package, put the package into `.venv` first (`.venv/bin/pip install -e .` again, or
`uv pip install -e .` if you made the environment with uv). The installer copies that environment. If the new program
doesn't import, the installer gives up before it has stopped anything.

**Update the Bots on other computers first.** This server's own Bot is updated and restarted together with the service, but
a Bot on another computer (section 6) runs from its own checkout. Bring that one to the new version and restart it before
you update here. A Bot that's too old to know `/bot` hands `/bot status`, and whatever the page's buttons send, to the CLI
as if it were one of the CLI's own commands. Then update here soon after. A service that doesn't know the word yet lets a
line typed with it past the limits on what a member may do, and doesn't ask for the fresh code. Boards (section 4) need
nothing more: a Bot that started before the console had them finds them within ten minutes of the console's update, without
another restart.

If an update goes wrong, `cat /opt/coding-wand-console/app/VERSION` says which version is in place, and
`journalctl -u coding-wand-console-release` and the row's "output" say what happened. To go back to a version by hand, run
`sudo console-admin install --version OLDSHA`.

**A console from before the rename** (its program is in `/opt/zcb-console`) keeps its earlier names for its directories, its
units and its settings. Until its first update its command is `zcb-console-admin`, so that update is
`sudo zcb-console-admin install --version SHA`. After it, both names work. `ZCB_X` and `WAND_X` are the same setting: where a
settings file has the old name, change that line and don't add a second one.

## 6. Another computer in the same page

A Bot on another computer (at home, at work, another server, behind any NAT) can join the page. It connects out to your
server, and nothing connects in to it. Each chat belongs to one machine, and the page shows the machine's name when you
have more than one. The server itself doesn't have to run a Bot: a console made without one has only the computers you add
here, and you update it from its terminal, not from the page (see the end of section 3). A Bot on Linux joining such a
console over the internet is tested. Two Bots on one page are tested only with both of them and the service on the same
machine.

On the server:

```bash
sudo console-admin install --machines   # not for a console without a Bot: there the way in is open already
mkdir -m 700 -p ~/machines
sudo console-admin add-machine home-pc --keyfile ~/machines/home-pc.keyfile   # --paths windows for a Windows PC
sudo console-admin add-person --login LOGIN --machine home-pc --root /srv/work
```

- `install --machines` runs the installer once more with the words of your installation and `--machines` added. It's
  recorded, so updates keep it.
- `add-machine` writes the machine's key into the file you name (0600, never printed). There is room for eight other
  machines in an installation's life, and a removed one's place isn't given to another.
- For a computer of your own, `LOGIN` in `add-person` is the login you already have: your id and your authenticator stay
  as they are, and you get the directory on that machine. A name that no login has yet makes a new login.
- If a computer is lost, run `sudo console-admin remove-machine NAME`: its key stops working at once.
- For a Windows PC, give `add-machine` the words `--paths windows`, and quote the root (`--root 'C:\code'`) or write
  `C:/code`: the server's shell takes a bare backslash away.

On the other computer, install the Bot as the page for its system says: [LINUX.md](LINUX.md), [WINDOWS.md](WINDOWS.md) or
[MACOS.md](MACOS.md). Carry the key file over yourself (not through a chat). Put it where that Bot looks for it
(`WAND_KEYFILE`; `~/.config/coding-wand/keyfile` without that setting), 0600, and set these lines in its `config.env` (a
comment there needs a line of its own):

```
WAND_CONSOLE_LINK=1
WAND_NATIVE_SLASH=1
WAND_ALLOWED_STREAM_IDS=1
# The ids of the people who may use it: `list-people` on the server shows them.
WAND_ALLOWED_USER_IDS=10
# Your own id there: the page's menu shows it.
WAND_OWNER_USER_ID=10
# Its own directories; they must hold the roots you gave with --machine.
WAND_WORKSPACE_ROOTS=/srv/work
# What the server takes for one file, in MB.
WAND_MAX_UPLOAD_MB=50
```

If the Bot has served another server before (another console, say), give it a **new, empty `WAND_STATE_DIR`** for this
one. Otherwise it would pass over everything posted here while it was away. If the old Bot goes on running beside it, give
the new one its own `WAND_DATA_DIR` as well (on Windows a task of its own too: [WINDOWS.md](WINDOWS.md), "Install on
Windows"). You don't lose its CLI sessions: attach them with the page's form for a new chat. On a Mac and on Linux the
install scripts know one Bot for each user, so either point the Bot you have at the console, or give the second one a user
of its own. `sudo console-admin list-machines` says `connected` when it's in.

**Several people, each with their own computer.** Everything above works for more than one person: add a machine for each,
then give each person a login with a directory on theirs (`add-person --login NAME --machine MACHINE --root DIR`, then
`link NAME`). That computer's Bot runs under its user's own account, with their own CLI logins, and
`WAND_ALLOWED_USER_IDS` there holds their id alone. They see their own chats and no machine but theirs.

- **This way isn't tested yet**: not with several people on machines of their own.
- A new person is a *member*. What is the owner's alone stays so on every machine: attaching a session started elsewhere,
  `/usage`, `/restart`, `/upgrade`, `/send` and the boards. The owner can also list the CLI sessions on every machine.
- The next paragraph holds for them too: they trust whoever runs the server.

**Who trusts whom.** A Bot obeys its server: whoever runs the server, or takes over its service, drives every session on
every machine attached to it. Attach a machine only to a server that is yours, or one whose administrator you'd give a
shell on that machine. In the other direction, a machine's key reaches that machine's chats, and of another
machine's only its name and the titles and CLIs of the same owner's chats there, so that `agent-tell` can name one. Nothing goes into such a chat
until the owner presses "Send" on the card. On that machine, every agent can read the key.

**The console on a PC or a Mac by itself** (the service, the page and the Bot on one computer, as you, without a server):
[../console/DESKTOP.md](../console/DESKTOP.md), with the steps for
reaching it from your phone over Tailscale. It is a first step: it has run on a real Mac, not yet on a real
Windows PC, and it gives up the separate user, the sandbox and the firewall rule of the server installation.

## 7. Security, in plain words

What the login protects you from:

- Nobody gets in without a **device that has been set up, and a code**. Setting up a device takes a one-time link and the
  TOTP code together, and a stolen code alone or a used link is worth nothing. Both the codes and the setting up of
  devices are rate-limited, and nginx limits what one address may send before anything reaches the service.
- The service runs as a **user of its own** (`codingwandconsole`), sandboxed by systemd. It can write its own data directory and
  nothing else, sees no home directory and no workspace, and talks to the local machine only. The login database (the
  TOTP secrets) belongs to that user, out of the agents' reach.
- Firewall rules (by Linux user) let only nginx's user and root connect to the page's local port. Only the Bot's user, and
  so every agent too, may connect to the Bot's. If `nft` can't load the rules, the installer says so and goes on without
  that layer.
- The service's local ports (884, 885, 886) are **below 1024**, where Linux lets only root listen, or a program that was
  given the one capability for it. The service's unit has that capability and no other, and may listen on these ports
  alone. So no other account on the server can take a port at a moment when the service doesn't hold it (an update, a
  restart, a boot) and have nginx hand it what's meant for the service: your session cookie, a login's code, a Bot's key.
  This holds as long as the server's `net.ipv4.ip_unprivileged_port_start` is the kernel's own 1024; the installer's checks
  say when it isn't. A console in a container (`deploy/console/container/`) keeps ports above 1024 and doesn't have this
  protection.
- Root installs a new version from a commit named by its hash, and only after a fresh code.

What follows from **agents running as your user**:

- An agent can read and change whatever that user can: your files, the CLIs' logins, SSH keys, and the console Bot's own
  key, with which it can read every chat and write into any of them. The Bot's unit keeps the system read-only to it, but
  reading isn't confined, and neither is the network.
- **Every person you add** can make an agent do all of that, whatever their role. Roles and roots separate people in the
  page, not on the machine. Add nobody you would not hand a shell as that user.
- What you type, and what the agents read, goes to the CLIs' vendors, as it does when you use the CLIs directly.

The service doesn't see home directories, the workspaces and a few other places. To hide more from it
(another service's data on the same server), give the installer `--hide DIR` once for each directory, or add one later with
`sudo console-admin install --hide DIR`.

What isn't protected:

- the server itself (its root and its other services are yours to look after);
- an agent that's talked into something by what it reads (a prompt injection acts with your user's rights);
- the data at rest (the databases and uploads are plain files under `/var/lib/coding-wand-console`).

## 8. Backing up, and removing it

Everything the console keeps is under `/var/lib/coding-wand-console`. Back it up with the units stopped, or copy each SQLite
database through SQLite's own backup, and keep the copy as private as the server (it holds the TOTP secrets).

To put a copy back:

- Stop the service and every Bot together, including the ones on other computers, and put `service/` and `bot/` back from
  the same copy. Messages sent after the copy was made are not in it.
- **Move the message numbers ahead before you let anybody in.** A Bot passes over a message whose number it has seen
  before, so the numbers of new messages must be above all that the Bots have seen. The copies that
  `console-container-backup` makes of a console in a container are already prepared for that. In a copy you took
  yourself, when a Bot runs on another computer, move the next number far ahead before the service starts, in its
  `service/console.sqlite3`: `UPDATE sqlite_sequence SET seq = seq + 1000000 WHERE name = 'messages'`.
- If a chat is missing from the copy, don't give its title to a new one until the Bots have connected again: a Bot may
  still have that title bound to the old session, in the old directory.

To remove the console:

```bash
sudo bash /opt/coding-wand-console/app/deploy/console/uninstall.sh                 # units, rules, site, command, program; the data stays
sudo bash /opt/coding-wand-console/app/deploy/console/uninstall.sh --purge-data    # the data and the user codingwandconsole too
sudo certbot delete --cert-name HOST                                      # the certificate, if you want it gone
```
