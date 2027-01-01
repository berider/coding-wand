# Linux

> **中文摘要**：把 Bot 装在另一台 Linux 电脑上，接进一个架在别处的「我的魔杖」（[CONSOLE.md](CONSOLE.md)）。接上以后，在网页里新建对话时可以选这台电脑，agent 就在这台电脑上、用这台电脑的 CLI 登录干活。Bot 只往外连，家里的路由器后面也行。
> 顺序：在魔杖的服务器上登记这台电脑，拿到钥匙文件（自己带过来，别经过聊天）；在这台电脑上装 Bot、填 `config.env`；用 `check` 和 `probe` 试连；装成服务。
> 几个人也可以各自接上自己的电脑，共用一个网页：每人的对话在自己的电脑上、用自己的 CLI 登录跑。
> 已测：Linux 上的 Bot 以用户服务（`systemctl --user`）的方式经互联网接入。没测：这样接入的 Bot 用下文的系统服务来跑；几个人各用各的电脑。
> **注意**：agent 以运行 Bot 的那个账号的全部权限跑命令，联网不受限。在服务器上，给它一个单独的、没有 `sudo` 的账号。步骤见下文英文。

This page puts the Bot on a Linux computer and joins it to a console that runs somewhere else ([CONSOLE.md](CONSOLE.md)).
From then on you can choose this computer when you start a chat, and the agents work here, with the CLIs and the files of
this computer. The Bot connects out to the console's server. Nothing connects in, so it works behind any router.

You don't need this page for the console's own server: its installer sets up the Bot there. For the other systems there
are [WINDOWS.md](WINDOWS.md) and [MACOS.md](MACOS.md).

## Status

**Tested**: a Bot on Linux that joins a console over the internet and runs as a user service (the first way in section 5).

**Not tested**: the system unit (the second way in section 5) with a Bot that joins a console like this. It has only run
with another server in the console's place. Nor several people, each with a computer of their own, on one console.

## What you need

- **A console on a server**, and somebody who can use `sudo` there. A Bot obeys its console: whoever runs that server can
  drive the agents on this computer. So join only a console that's yours, or one whose administrator you'd give a shell
  here.
- **An account for the Bot on this computer**, not root. On your own computer it can be yours. The agents can then do what
  you can, including reading your files and keys. On a server, make one of its own that isn't in the `sudo` group
  (`sudo adduser bot`). [What the agents are allowed to do](BOT.md#what-the-agents-are-allowed-to-do) has the details.
- **At least one of the CLIs, installed and signed in as that account**, as its vendor's page says:
  [Claude Code](https://code.claude.com/docs/en/setup), [Codex](https://github.com/openai/codex),
  [Antigravity](https://antigravity.google/docs/getting-started/). Have each one answer a prompt in a new terminal: what
  works there works under the Bot. The Bot doesn't manage a CLI's subscription, login or network.
- **Python 3.12 or newer** with its `venv` module (on Ubuntu the package `python3-venv`), and **git**. Is the system's
  Python older? [uv](https://docs.astral.sh/uv/) fetches a newer one.
- **A directory for the agents to work in**, `/home/bot/code` below.

Two things about the CLIs:

- The services in section 5 look for programs in `~/.local/bin`, `/usr/local/bin` and `/usr/bin` only. If a CLI is
  somewhere else (a Node version manager's directory, say), link it into `~/.local/bin`, and link `node` with it when the
  CLI is started through `node`. Or give the CLI's full path in `config.env` (`WAND_CLAUDE_BIN`, `WAND_CODEX_BIN`,
  `WAND_ANTIGRAVITY_BIN`).
- The Bot starts them with a clean environment: `PATH`, the locale, the time zone and the proxy variables. So what a CLI
  needs beyond its login (a gateway's address and key, say) belongs in the CLI's own configuration, not in your shell's
  profile.

**Several people, one console.** Each of you can join a computer of your own this way. Your chats then run on your computer,
with your CLI logins, and nobody else opens or reads them in the page. Put only your own id into `WAND_ALLOWED_USER_IDS`
(section 3). Whoever has a login with the owner role can still list your computer's CLI sessions (titles and directories)
and read its usage. A console takes up to eight other computers, one Bot each.

## 1. On the console's server

Section 6 of [CONSOLE.md](CONSOLE.md) has the commands: open the way in for other computers, `console-admin add-machine`,
and `console-admin add-person … --machine`. Bring three things from there:

- **The key file** that `add-machine` wrote. Carry it over yourself, with `scp` or on a stick, never through a chat or an
  agent. Then delete the copy on the server: the console doesn't need it.
- **The ids** of the people who may use this computer: `sudo console-admin list-people` shows them, and each person sees
  their own in the page's menu. The first person has 10.
- **The directories** that were given with `--root`. They must be directories of this computer.

## 2. Install the Bot

As the Bot's account (`sudo -iu bot`, if it has one of its own):

```bash
git clone https://github.com/berider/coding-wand.git ~/coding-wand && cd ~/coding-wand
python3 -m venv .venv && .venv/bin/pip install -e .
# with uv instead: uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e .
mkdir -p ~/code ~/.config/coding-wand && chmod 700 ~/.config/coding-wand
cp deploy/config.env.example ~/.config/coding-wand/config.env
```

Keep the checkout out of the directories the agents work in. If a task changes a file in it, `/upgrade` refuses to update
the Bot.

## 3. The key and the settings

Put the key file at `~/.config/coding-wand/keyfile`. It must be a file of the Bot's account that nobody else can read:

```bash
chmod 600 ~/.config/coding-wand/keyfile ~/.config/coding-wand/config.env
```

In `~/.config/coding-wand/config.env`, fill in the first and the last of these lines and take the `#` away from the
second. The others are there already:

```
WAND_ALLOWED_USER_IDS=10
WAND_OWNER_USER_ID=10
WAND_ALLOWED_STREAM_IDS=1
WAND_CONSOLE_LINK=1
WAND_NATIVE_SLASH=1
WAND_MAX_UPLOAD_MB=50
WAND_WORKSPACE_ROOTS=/home/bot/code
```

- `WAND_ALLOWED_USER_IDS` holds the ids from section 1, separated by commas. `WAND_OWNER_USER_ID` is yours.
- `WAND_WORKSPACE_ROOTS` must hold the directories from section 1, and they must exist. Separate several with commas.
- A comment needs a line of its own.
- The file explains every other setting. You need none of them to start.
- **Has this Bot been joined to another console before?** Then also set `WAND_STATE_DIR` to a new, empty directory. The
  other console numbered its messages differently, and with the old state the Bot could pass over messages of this one.

## 4. The first check

```bash
.venv/bin/coding-wand check
.venv/bin/coding-wand probe --seconds 5
```

- **`check`** doesn't use the network. It says `configuration ready`, `allowed users: [10]`, `allowed channels: [1]`, and
  where it found each CLI (`not used`: it wasn't found, or it was never run by this account). A line that begins with
  `blocked:` says what to put right.
- **`probe`** connects to the console, changes nothing and sends nothing. The Bot's log line should say
  `private channels subscribed: [1, 2]`. After about 15 seconds you see a `heartbeat` line and then `queue deregistered`.

Then run the Bot in the terminal:

```bash
.venv/bin/coding-wand listen
```

On the console's server, `sudo console-admin list-machines` now says `connected` for this computer. Open the page, choose
**New chat**, and in the form this computer (it asks for the **Machine** when you have more than one), a CLI and a
directory. Send a small task. When the answer has come, stop the Bot with Ctrl+C. Only one Bot runs on a state directory:
a second one says `another Bot is running` and ends.

## 5. Run it as a service

**A user service** needs no root, except for one command that lets it run while nobody is logged in:
`sudo loginctl enable-linger bot`. Beyond the memory limit and `NoNewPrivileges` (no `sudo` for the agents) it confines
nothing.

Write this as `~/.config/systemd/user/coding-wand.service` (`%h` is the account's home directory):

```ini
[Unit]
Description=Wand

[Service]
WorkingDirectory=%h/coding-wand
Environment=PYTHONUNBUFFERED=1
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/coding-wand/.venv/bin/coding-wand --env-file %h/.config/coding-wand/config.env listen
# Exit status 75 is /restart: start again. Don't add SuccessExitStatus=75: systemd would take it for a clean stop.
Restart=on-failure
RestartForceExitStatus=75
RestartSec=10
TimeoutStopSec=150
KillMode=mixed
NoNewPrivileges=yes
# For a computer with 4 GB of memory. A command that takes more is ended instead of slowing everything down.
MemoryMax=1536M
MemorySwapMax=1024M
OOMPolicy=continue

[Install]
WantedBy=default.target
```

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)      # only in a `sudo -iu bot` shell
systemctl --user daemon-reload && systemctl --user enable --now coding-wand
journalctl --user -u coding-wand -f            # `registered event queue`: it's connected
```

**Or a system unit.** It confines what the Bot and its agents can write: the system is read-only to them except for the
account's home, the checkout, the workspace roots and the temporary directories. They can still read whatever the account
can, and the network isn't limited. An administrator installs it, and the Bot's account needs no `sudo`.

`install.sh` renders the unit from the checkout it's run from. The agents can write to that checkout, so **every time**
before you run it as root, compare its `deploy/` with a clone of your own at the same commit. (`git status` in the Bot's
checkout proves nothing: an agent can change git's own files too.)

```bash
c=$(sudo -u bot git -C /home/bot/coding-wand rev-parse HEAD)
rm -rf /tmp/wand-ref && git clone -q https://github.com/berider/coding-wand.git /tmp/wand-ref \
  && git -C /tmp/wand-ref checkout -q "$c" \
  && sudo diff -r /tmp/wand-ref/deploy /home/bot/coding-wand/deploy && echo 'deploy/ is as shipped'
```

If the project doesn't have that commit, or anything differs, stop and read it first. Then:

```bash
sudo /home/bot/coding-wand/deploy/install.sh --user bot
journalctl -u coding-wand -f
```

It runs `check` as the Bot's account with the service's `PATH`, installs the unit `coding-wand.service`, and starts it. Its
memory limits are the ones above. For a bigger computer, raise them in a drop-in (`sudo systemctl edit coding-wand`),
which the script leaves alone. If you add a workspace root outside the account's home, run the script again.

**Don't run both.** If the Bot should name the process that was ended when a memory limit was reached, its account must be
in the group `adm` (`sudo usermod -aG adm bot`). The agents can then read the system's logs too.

## 6. Updating

**Update this Bot before the console** ([CONSOLE.md](CONSOLE.md), section 5, says why). The page's version row updates the
server, not this computer. In a chat on this computer:

- **`/upgrade`** brings the checkout to the newest commit of its branch, installs the packages again if their list changed,
  and restarts the Bot when no task is running.
- **`/upgrade claude`**, `/upgrade codex` and `/upgrade antigravity` run that CLI's own updater.
- **`/restart`** starts the Bot again, after a change in `config.env` for example.

Only a login with the owner role may send them, and the page asks for a code from your authenticator. The buttons behind
the "+" do the same (**Upgrade**, **Restart the Bot**). With a member's login, or from a terminal anyway, it's `git pull`,
`.venv/bin/pip install -e .` (or `uv pip install --python .venv/bin/python -e .`) and a restart of the service.

`/upgrade` never waits for a password. If you cloned over SSH, `github.com` must be in the account's
`~/.ssh/known_hosts`. If the unit changed in the new version, the administrator runs `install.sh` again.

**Adding a CLI later.** Install it, sign in once in a terminal as the Bot's account, take its empty `WAND_…_BIN=` line out
of `config.env` if there is one, and send `/restart`.

## 7. When something isn't right

Look at the log first (`journalctl`, as above).

- **`INVALID_API_KEY: Invalid API key`**: the console refused the key. Either the file isn't the one from
  `add-machine`, or the machine was removed.
- **`Can't reach …. Check site= in the keyfile`** (with the address in the middle): the address in the key file's `site=` line
  doesn't answer from this computer. A second line names the reason.
- **The page says that the Bot on this computer is offline**: the service isn't running, or it can't reach the console.
  What you send meanwhile waits until it's back.
- **The computer isn't in the form for a new chat**: you have no directory on it yet (`add-person … --machine`, section 1).
- **A chat never gets an answer, and the log says `ignored: sender is not allowlisted`**: the person's id is missing from
  `WAND_ALLOWED_USER_IDS`.
- **A new chat says that the directory is outside the workspace, or that it doesn't exist**: `WAND_WORKSPACE_ROOTS` must
  hold it, and it must be there.
- **A task fails because a login has expired**: sign in to that CLI again in a terminal, as the Bot's account. The next task
  uses it, without a restart.

## 8. Removing it

On the console's server, `sudo console-admin remove-machine NAME`: the key stops working at once, and the chats stay
readable. On this computer, stop the service and remove its unit:

```bash
systemctl --user disable --now coding-wand     # the user service; its file is in ~/.config/systemd/user
sudo systemctl disable --now coding-wand       # the system unit; its file is in /etc/systemd/system
```

Then delete the checkout, `~/.config/coding-wand` (the settings and the key), `~/.local/state/coding-wand` and
`~/.local/share/coding-wand` (its database, the logs of the tasks and the files that were sent).

The CLIs, their logins and their session history aren't the Bot's, and stay. A session that was renamed from a chat keeps its title (the Bot adds a title line to a Claude Code session's own record), and that harms nothing. One thing is yours to take out by hand, and only where Antigravity was in use: the Bot's group in `~/.gemini/config/hooks.json` (named `coding-wand-` and
eight characters that stand for this installation's state directory). Take that group out too, because it runs the Python of
the checkout you just deleted.
