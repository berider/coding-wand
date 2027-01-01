# macOS

> **中文摘要**：把 Bot 装在一台 Mac 上，接进一个架在别处的「我的魔杖」（[CONSOLE.md](CONSOLE.md)）。接上以后，在网页里新建对话时可以选这台 Mac。Bot 在 Mac 上原生运行，由 launchd 托管（登录后自动启动，`/restart`、`/upgrade` 后自己回来）。
> 在真实的 Mac（Apple 芯片）上跑过：下文的安装、`check`、`probe`、`listen`、从别处的魔杖发来的一个 Codex 任务、由 launchd 启动 Bot。**还没试过**：Bot 下面的 Claude Code 和 Antigravity、`/restart`、`/upgrade`、睡眠与唤醒、注销再登录、离线测试。当 beta 看待。
> 想把魔杖整个装在这台 Mac 上、不要服务器：见 [console/DESKTOP.md](../console/DESKTOP.md)。
> Mac 上和 Linux 不一样的几件事（登录在钥匙串里、系统对文件夹和本地网络的授权、睡眠）见下文英文。
> **注意**：Mac 上没有任何东西限制 agent——它以你的身份运行，能做你能做的一切、读你能读的一切（包括密钥），联网也不受限。要有边界就另建一个 macOS 用户，代价是它只在那个用户登录着时运行。见下文 "No outer fence"。

This page puts the Bot on a Mac and joins it to a console that runs somewhere else ([CONSOLE.md](CONSOLE.md)). From then
on you can choose this Mac when you start a chat, and the agents work here. The Bot connects out to the console's server.
Nothing connects in, so it works behind any router. The Bot runs natively, next to the native CLIs, as a LaunchAgent of the
logged-in user.

**Run on a real Mac so far** (Apple silicon): the install below, `check`, `probe`, `listen`, a Codex task sent from a
console elsewhere, and the Bot started by its LaunchAgent. **Not yet**: Claude Code and Antigravity under the Bot,
`/restart` and `/upgrade`, sleep and wake, logging out and in, and the offline tests. The page was written on Linux from
Apple's manual pages and the CLIs' own documentation, and the parts whose logic doesn't depend on macOS have tests that
run on Linux. Treat it as a beta. The last section says what we'd like to hear back.

This page is for the coding agent that does the install. It says what's particular to this Bot on a Mac. Install
Homebrew, Python and the CLIs the way that suits the machine. (Carrying the key file over is for a person, not for the
agent.) The install needs the network and writes outside the agent's working directory; an agent that runs in a sandbox
needs both allowed before it starts.

**The whole console on this Mac**, without a server, is another way: [console/DESKTOP.md](../console/DESKTOP.md).

## Install

You need:

- Python 3.12 or newer. (The `python3` that comes with the system or the command line tools is older;
  `uv venv --python 3.12` fetches one.)
- git.
- At least one of the CLIs, installed and signed in as you, as its vendor's page says:
  [Claude Code](https://code.claude.com/docs/en/setup), [Codex](https://github.com/openai/codex),
  [Antigravity](https://antigravity.google/docs/getting-started/). Have each one answer a prompt in a new terminal first.

**On the console's server**: section 6 of [CONSOLE.md](CONSOLE.md) has the commands. Bring three things from there:

- the key file that `add-machine` wrote. Carry it over yourself, with `scp` or on a stick, never through a chat or an
  agent. Then delete the copy on the server: the console doesn't need it;
- the ids of the people who may use this Mac (`sudo console-admin list-people`; each person's own is in the page's menu);
- the directories you gave with `--root`. They are directories of this Mac, written with the letters as they are on disk.

**On the Mac**, in a terminal of the logged-in desktop session:

```bash
git clone https://github.com/berider/coding-wand.git ~/coding-wand && cd ~/coding-wand
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e .
mkdir -p ~/code ~/.config/coding-wand && chmod 700 ~/.config/coding-wand
cp deploy/config.env.example ~/.config/coding-wand/config.env
# put the key file at ~/.config/coding-wand/keyfile, then:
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
WAND_WORKSPACE_ROOTS=/Users/you/code
```

`10` stands for the ids from the server: everybody who may use this Mac in the first line, yourself in the second.
`WAND_WORKSPACE_ROOTS` must hold the directories you gave with `--root`, and they must exist. If this Bot has been joined
to another console before, set `WAND_STATE_DIR` to a new, empty directory too: with the old state it could pass over
messages of this one.

Then try it:

```bash
.venv/bin/coding-wand check
.venv/bin/coding-wand probe --seconds 5
.venv/bin/coding-wand listen
```

- `check` should say `configuration ready`, `allowed users: [10]` and `allowed channels: [1]`. A line that begins with
  `blocked:` says what to put right.
- `probe` connects to the console and sends nothing. After about 15 seconds it should have printed
  `private channels subscribed: [1, 2]`, a `heartbeat` line and `queue deregistered`.
- While `listen` runs, `sudo console-admin list-machines` on the server says `connected` for this Mac. In the page, start a
  new chat on it with a small task. Stop the Bot with Ctrl+C when the answer has come.

Then have launchd run it:

```bash
deploy/macos/install-agent.sh
```

Run it as yourself, without `sudo`, in a terminal of the logged-in desktop session (launchd has no place for the agent
in a bare SSH login). It checks the configuration with the environment the service will have, writes
`~/Library/LaunchAgents/io.github.berider.coding-wand.plist`, and starts it.

From then on the Bot starts when you log in, and it comes back after `/restart` and `/upgrade` (any exit other than a
clean one). It logs to `~/Library/Logs/coding-wand/bot.log`; what it prints before its log is set up goes to
`launchd.log` next to it. If you change the template or move a CLI, run the script again.

```bash
launchctl print gui/$(id -u)/io.github.berider.coding-wand          # state, last exit status
launchctl kickstart -k gui/$(id -u)/io.github.berider.coding-wand   # restart it by hand
deploy/macos/install-agent.sh --uninstall                                 # stop it and remove the plist
```

Several people can each join a Mac of their own to one console this way. "Several people, one console" in
[LINUX.md](LINUX.md) says what goes into `config.env` then, and what the others still see.

**Updating.** Bring this Bot to a new version before the console ([CONSOLE.md](CONSOLE.md), section 5, says why): send
`/upgrade` in a chat on this Mac. It pulls the new commits, installs the packages again if their list changed, and restarts
the Bot when no task is running. It refuses while a file of the clone has been changed. The page takes `/upgrade` and
`/restart` from a login with the owner role only, and asks for a code from your authenticator. Its version row updates the
server, not this Mac. From a terminal, or if your login is a member's: `git pull`, the `uv pip install` line from above, and
`launchctl kickstart -k …` as above.

**Removing the Bot altogether**: on the console's server, run `sudo console-admin remove-machine NAME` (the key stops
working at once, and the chats stay readable). On the Mac, run `--uninstall`, then delete the clone, `~/.config/coding-wand`,
`~/.local/state/coding-wand`, `~/.local/share/coding-wand` and `~/Library/Logs/coding-wand`. The CLIs,
their logins and their session history aren't the Bot's, and stay. A session that was renamed from a chat keeps its title (the Bot adds a title line to a Claude Code session's own record), and that harms nothing. One thing is yours to take out by hand, and only where Antigravity was in use: the Bot's group in `~/.gemini/config/hooks.json` (named `coding-wand-`
and eight characters that stand for this installation's state directory). Take that group out too, because it runs the Python of the clone you just
deleted.

## What is different on a Mac

- **`PATH`.** launchd starts an agent without your shell's `PATH`. The installer writes into the plist the folders
  where `claude`, `codex`, `agy`, `uv` and `git` are at that moment, plus `~/.local/bin` and Homebrew's. If you move
  or reinstall a CLI, run the installer again, or set `WAND_CLAUDE_BIN` / `WAND_CODEX_BIN` / `WAND_ANTIGRAVITY_BIN` in
  `config.env`.
- **Claude Code keeps its login in the Keychain**, not in `~/.claude/.credentials.json`. Tasks are expected to use it
  as they do in a terminal. Whether a background agent gets at it, without a prompt that nobody sees, is the first
  thing to find out on a real Mac. If it doesn't, use a token account, which bypasses the Keychain: run
  `claude setup-token`, put the token into `~/.config/coding-wand/claude-accounts/<label>.token`, then send
  `/account <label>` (section 6 of the [user guide](USER_GUIDE.en.md)). Either way, the two things that read the
  credentials file don't work on a Mac yet: live quota from the login in `/usage`, and the reminder before a login
  ends.
- **Folders macOS guards.** Keep the workspace roots out of Documents, Desktop, Downloads and iCloud Drive: a
  background process is asked for permission there, or simply refused. `check` says so when a root is in one of them.
  The default, `~/code`, isn't affected.
- **Local network (macOS 15 and later).** A LaunchAgent needs the user's permission to reach an address on the local
  network (System Settings → Privacy & Security → Local Network). It matters when the console's server is at a LAN
  address. Loopback, a Tailscale name and a public name aren't local network in this sense.
- **Sleep.** While it runs, the Bot holds a `caffeinate -i`, so the Mac doesn't go to sleep from idleness. It still
  sleeps when you close the lid, and a Mac nobody is logged in to has no Bot. After a sleep the Bot reconnects and
  catches up on what was sent meanwhile.
- **CLIs from Homebrew** live under Homebrew's prefix and don't update themselves. Set the `WAND_*_BIN` paths, and
  upgrade them with `brew upgrade`, not with `/upgrade <cli>`. To add a CLI later, install it, sign in once in a
  terminal, take its empty `WAND_…_BIN=` line out of `config.env` if there is one, and run the installer again so that the
  new program's folder is on the service's `PATH`.
- **The file system doesn't tell upper from lower case, the Bot does.** Write the folders in
  `WAND_WORKSPACE_ROOTS` and with `--root` on the server with the letters as they are on disk.
- **No outer fence.** On Linux the systemd unit caps memory and keeps the service from writing outside its folders. A
  LaunchAgent has neither.
  - The agents can write wherever you can, and there is no memory limit and no notice about memory. `WAND_WATCH_UNITS`
    is for systemd only.
  - Codex sessions always run without approval prompts and without a sandbox. Antigravity's auto mode approves every
    action. Claude sessions default to auto mode (Claude Code's own classifier judges commands and refuses some;
    `/permission manual` asks in the chat first).
  - The agents can read whatever you can, including the Bot's key for the console, the CLIs' logins and your SSH keys, and
    nothing limits their network access.
  - The Bot obeys the people whose ids are in `WAND_ALLOWED_USER_IDS`. Each of them can therefore make an agent do what
    you can. So can whoever runs the console's server: join only a console that's yours, or one whose administrator you'd
    let use your account.
  - If you want a boundary, use a separate macOS user. The CLIs must then be signed in under that user, and its
    LaunchAgent runs only while that user is logged in.

## Known gaps

- If the Bot is killed outright, the CLI processes it started keep running until they finish (launchd ends only the
  Bot's own process group).
- Live quota from a login and the login-expiry reminder (above).
- Letter case in paths (above).
- The offline tests haven't been run on a Mac. A few use `/proc` and are skipped; some may trip over `/var` being
  `/private/var` in temporary paths.
- `tools/probe_memory_limit.py`, `probe_background_wait.py` and `probe_codex_commands.py` need Linux.

## Verifying it: hand this to a coding agent on the Mac

1. Run the offline tests: `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests`. Whatever fails is a macOS
   gap: fix it in place, keep the Linux behaviour, and note what it was.
2. With the real CLIs and a console, in a terminal first: `check`, `probe`, `listen`, and in a new chat on this Mac for
   each CLI a small task that writes a file, a task told to wait 90 seconds with a message sent while it waits, `/stop` on
   a long command (did the command end?).
3. Then as the LaunchAgent: the same small task (does Claude Code find its login? any prompt on screen?), `/restart`
   and `/upgrade` (does launchd bring it back, and how fast?), log out and in, sleep and wake, a task in a folder
   under Documents. Run `launchctl print` after each.
4. Send what you changed back as a pull request (see `CONTRIBUTING.md`), with the test log and what you saw in step 3.
   If there was nothing to change, open an issue at <https://github.com/berider/coding-wand/issues> saying what
   ran and what didn't.

Sources: Apple's `launchd.plist(5)`, `launchctl(1)` and `caffeinate(8)` manual pages and TN3179 "Understanding local
network privacy"; Claude Code's authentication and setup pages.
