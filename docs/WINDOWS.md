# Windows

> **中文摘要**：把 Bot 装在一台 Windows 电脑上，接进一个架在别处的「我的魔杖」（[CONSOLE.md](CONSOLE.md)）。接上以后，在网页里新建对话时可以选这台电脑。Claude Code / Codex / Antigravity 装在 Windows 上，Bot 也原生跑在 Windows 上，不走 WSL。
> 已在 Windows 11 上测过 Bot 本身：三家 CLI 都在它下面跑过任务（安装、任务、文件回传、长等待、`/restart`、`/upgrade`、登录后自动运行），当时接的是另一种服务器。**接进魔杖还没在真实的 Windows 电脑上测过**，整体当 beta 看待。
> 想把魔杖整个装在这台电脑上、不要服务器：见 [console/DESKTOP.md](../console/DESKTOP.md)。
> **注意**：Windows 上没有任何东西限制 agent——它能以运行 Bot 的那个账号的全部权限跑命令、读这个账号能读的一切（包括密钥），联网也不受限；以你自己的账号运行时就是你能做的一切。要有边界就另建一个 Windows 用户，代价是任务只在那个用户登录着时运行。见下文 "What the agents can do on Windows"。
> 计划任务没有窗口；较早版本注册的任务会留一个滚动日志的窗口，**那个窗口就是 Bot 本身，不要关**（重新运行一次 `install-task.ps1` 就没有了）；重启用这台电脑的对话里的 `/restart`。安装步骤和验证清单见下文英文。

This page puts the Bot on a Windows PC and joins it to a console that runs somewhere else ([CONSOLE.md](CONSOLE.md)).
From then on you can choose this PC when you start a chat, and the agents work here. The Bot connects out to the console's
server. Nothing connects in, so it works behind any router.

If you use Windows, you install Claude Code, Codex and Antigravity **on Windows**, to work on Windows things. So the
Bot has to run there too, natively, next to the native CLIs, not in WSL. This page says what has been seen working on
Windows, what hasn't been tried yet, and how to run it.

**The whole console on this PC**, without a server, is another way: [console/DESKTOP.md](../console/DESKTOP.md).

## Status

**A Bot on a Windows PC joining a console hasn't been tested yet.** The Bot itself has been, on Windows 11 (Python 3.12 or
newer, uv, an HTTPS clone of this repository) with Claude Code, Codex and Antigravity, but with another server in the
console's place:

- `check`, `probe`, `listen`;
- a task in each backend, a file the task writes coming back as an attachment, `/context`;
- a long wait in a background command;
- a message sent during a wait ending the wait within seconds (both while the model waited for a background command
  and while it sat in a foreground `until … sleep` loop the Bot had taken over);
- `/restart`, and `/upgrade` (the Bot pulls its next version and restarts on it);
- the Scheduled Task registered, started at logon and windowless;
- the one-Bot-per-state-directory lock (`msvcrt.locking`: a second `listen` on the same state directory exits with 3
  and names the running interpreter's pid);
- the launcher watch (see "Restarting and stopping");
- the Bot finding its server again by itself after the server was rebuilt.

Not yet tested on Windows at all: `/stop`, `/send`, the task across a logoff and logon, a reboot, sleep and wake.
The offline test suite doesn't pass on Windows yet (see the gaps below).

## What the agents can do on Windows

Nothing confines the Bot on Windows: no systemd unit, no read-only system, no memory limit.

- Codex sessions always run without approval prompts and without a sandbox. Antigravity's auto mode approves every
  action. Claude sessions default to auto mode (Claude Code's own classifier judges commands and refuses some;
  `/permission manual` per session asks in the chat first).
- The agents can read and write whatever the Windows account the Bot runs as can, including the Bot's key for the console,
  the CLIs' logins and that account's SSH keys, and nothing limits their network access.
- The Bot obeys the people whose ids are in `WAND_ALLOWED_USER_IDS`. Each of them can therefore make an agent run commands
  with that account's full rights. So can whoever runs the console's server: join only a console that's yours, or one
  whose administrator you'd let use this account.

If you run it as yourself, as the Scheduled Task below does, the Bot's agents can do what you can, including reading
your files and keys. If you want a boundary, use a separate Windows user. The CLIs must then be installed and signed
in under that user, and the task runs only while that user is logged on.

## What was changed for Windows

| Where | Was | Now |
|---|---|---|
| child processes (`claude -p`, `codex app-server`, `agy`) | POSIX session + `killpg` | own process group; stopped with `taskkill /T` on Windows |
| environment handed to the CLIs (both) | PATH, locale, TZ, proxy only | plus `SYSTEMROOT`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `TEMP`, `PATHEXT`, `COMSPEC`, `PROGRAMFILES`… on Windows; variable names matched case-insensitively, so `HTTPS_PROXY` is passed on |
| stop signal | SIGTERM | SIGTERM; on Windows also Ctrl+Break, not yet seen to arrive (see the gaps below); the CLIs get a hidden console of their own (`CREATE_NO_WINDOW`) so a Ctrl+Break or a closed window on the Bot's console does not kill them |
| text encoding | — | UTF-8 everywhere (`PYTHONUTF8=1` in `run-bot.ps1`; the audit, git and version files read/write UTF-8 explicitly); `config.env` may carry a BOM, must not be UTF-16 |
| log | stderr (journal) | `--log-file`, by default `%LOCALAPPDATA%\coding-wand\bot.log`, rotated at 5 MB |
| links to files the model wrote | POSIX paths | `C:\…`, `C:/…` and `file:///C:/…` recognised as local files; reserved names (`CON`, `NUL`, …) avoided for attachments |
| home directory, credential file checks | `pwd`/`getuid`, POSIX modes | `Path.home()`; mode checks skipped on Windows (NTFS ACLs guard the profile) |
| default CLI paths | `/usr/bin/claude` | whatever `PATH` finds, else `~\.local\bin\claude.exe` |
| service | systemd unit, exit 75 = restart | `deploy\windows\run-bot.ps1` (restart loop) + `deploy\windows\install-task.ps1` (Scheduled Task at logon) |
| tests | fake CLIs run by shebang | a `.cmd` shim per fake on Windows (`tests/fakes.py`) |

Known gaps on Windows:

- **A task registered by an older `install-task.ps1` has a window, and that window is the Bot.** The older script
  started PowerShell with `-WindowStyle Hidden`, yet a terminal window can stay on screen with the Bot's log scrolling
  in it. If you close it, you end the Bot, and nothing starts it again (`Start-ScheduledTask CodingWand` does).
  The task is now started through `conhost.exe --headless` and has no window. If yours is an older install, run
  `install-task.ps1` again. `-Window` registers it the old way, in case a Windows doesn't know `--headless`. (A clone
  in a folder with a space in its name hasn't been tried either way.)
- **If the Bot dies without cleaning up** (logout, a crash, the Bot's process ended outright), the running
  `claude.exe` / `codex.exe` / `agy.exe` keep going; on Linux the systemd cgroup ends them. A Windows Job Object would
  do the same and is the planned fix.
- **CLIs installed with npm are `.cmd` files.** cmd.exe re-parses their arguments, so a chat's title or a path containing
  `& | < > ^ %` can break the call. Prefer the native installers (`claude.exe`, the Codex release binary).
  - An npm install of Claude Code also carries the real program,
    `%APPDATA%\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe`: set `WAND_CLAUDE_BIN` to that file and no
    `.cmd` is involved.
  - Such an install updates itself in the background unless told not to. The Bot starts Claude Code with its
    self-update switched off, and `"env": {"DISABLE_AUTOUPDATER": "1"}` in `%USERPROFILE%\.claude\settings.json` does
    the same for your own terminal sessions. Then don't send `/upgrade claude` on it either (that would put a native
    copy elsewhere while the Bot keeps using this one): update it with npm.
- The Scheduled Task runs only while its user is logged on. A PC parked at the login screen has no Bot. Stop the PC
  from sleeping in the power settings.
- Also open: `projects/<slug>` naming for `C:\…` folders, Codex's recorded `cwd` form, `\r\n` on the pipes, the Store
  build of Codex (`WindowsApps` alias), `~\.claude\.credentials.json` location, long attachment paths (enable long
  paths), Defender briefly locking freshly written files.
- The test suite doesn't pass on Windows yet: symlinks need a permission an ordinary user lacks, several fakes are
  POSIX programs, and `test_config.py` has chmod/symlink/`/tmp` cases that only make sense on POSIX. This doesn't
  touch the Bot itself.
- **The agents' commands** (`agent-send`, `agent-say`, `agent-usage`, `agent-tell`, `agent-work`, `agent-board`) are
  offered as on Linux. Not yet tried on a real PC.
  - Each has a `.cmd` of its name beside it in the Bot's `bin` directory, which PowerShell and `cmd` find, and the
    shell wrapper for Git Bash (Claude Code's shell). The `.cmd` is ASCII and takes the Bot's Python and the commands'
    folder from the turn's environment (`ZCB_PYTHON`, `ZCB_COMMANDS_DIR`), so a user name in Chinese doesn't break it.
  - PowerShell has no `<<'EOF'`: several lines go through a pipe, `@'` … `'@ | agent-say` (CRLF and a BOM are taken
    care of). In Windows PowerShell 5.1 run `$OutputEncoding = [Text.UTF8Encoding]::new()` first, or Chinese arrives
    as `?`.
  - Through a `.cmd` an argument can't hold a line break, and `cmd` reads `&`, `|`, `^` in an unquoted argument: put
    such text on standard input.
- **The Bot can't see the background commands a CLI starts.** If the model has answered but a background command is
  still running and prints nothing for 15 minutes (the idle limit), the turn ends as timed out and the command is
  ended with it (on Linux the Bot keeps waiting). The same holds for a command that was moved to the background
  because you sent a message while it ran. After a normal turn, what the CLI left running in the background isn't
  cleaned up (on Linux the Bot ends it). The planned Job Object covers both.
- If the Scheduled Task step says Access is denied, run it in an administrator PowerShell. Work or school (Azure AD)
  accounts are untested: the task is registered for the bare user name.
- Each CLI has a hidden console of its own. Whether Ctrl+Break reaches it hasn't been checked on a machine. If it
  doesn't, `/stop` on Antigravity waits out the 10-second grace period before ending it by force.

## Install on Windows

**First, on the console's server**: section 6 of [CONSOLE.md](CONSOLE.md) has the commands. For a PC, `add-machine` takes
the words `--paths windows`, and the directories you give with `--root` are the PC's (`C:/code`). Bring three things from
there: the key file, the ids of the people who may use this PC (`sudo console-admin list-people`; each person's own is in
the page's menu), and those directories.
Carry the key file over yourself, with `scp` or on a stick, never through a chat or an agent. Then delete the copy on the
server: the console doesn't need it.

Several people can each join a PC of their own to one console this way (not tested yet). Then put only your own id into
`WAND_ALLOWED_USER_IDS` below. "Several people, one console" in [LINUX.md](LINUX.md) says what the others still see.

On the PC you need:

- Windows 10 1809+/Windows 11, 64-bit;
- Python 3.12 or newer from python.org or `winget install Python.Python.3.12`;
- `uv` (`winget install astral-sh.uv`) or plain `venv`;
- Git;
- at least one of the CLIs, installed as its vendor's own installation page says:
  [Claude Code](https://code.claude.com/docs/en/setup) (Git for Windows recommended so the Bash tool works),
  [Codex](https://github.com/openai/codex), [Antigravity](https://antigravity.google/docs/getting-started/) (its
  installer puts `agy.exe` in `%LOCALAPPDATA%\agy\bin`).

Log in to each CLI once in a terminal. The Bot doesn't manage a CLI's subscription, login or network. Before
connecting one, open a new terminal and have it answer a prompt: what works there works under the Bot.

```powershell
git clone https://github.com/berider/coding-wand.git C:\code\coding-wand
cd C:\code\coding-wand
uv venv .venv; uv pip install --python .venv\Scripts\python.exe -e .
mkdir C:\code\test                                   # a folder to try it in
mkdir $env:USERPROFILE\.config\coding-wand
copy deploy\config.env.example $env:USERPROFILE\.config\coding-wand\config.env
# copy the key file to $env:USERPROFILE\.config\coding-wand\keyfile (the file itself, not its text pasted into a new
# one), and edit config.env
$cfg = "$env:USERPROFILE\.config\coding-wand\config.env"; $env:PYTHONPATH="src"; $env:PYTHONUTF8="1"
.venv\Scripts\coding-wand.exe --env-file $cfg check
.venv\Scripts\coding-wand.exe --env-file $cfg probe --seconds 5    # connects and sends nothing; ends after about 15 seconds
.venv\Scripts\coding-wand.exe --env-file $cfg listen               # in the page: New chat, this PC, a small task; Ctrl+C when done
powershell -ExecutionPolicy Bypass -File C:\code\coding-wand\deploy\windows\install-task.ps1   # background, at every logon
```

In `config.env` (save it as UTF-8, not UTF-16), fill in the first and the last of these lines and take the `#` away from
the second. The others are there already:

```
WAND_ALLOWED_USER_IDS=10
WAND_OWNER_USER_ID=10
WAND_ALLOWED_STREAM_IDS=1
WAND_CONSOLE_LINK=1
WAND_NATIVE_SLASH=1
WAND_MAX_UPLOAD_MB=50
WAND_WORKSPACE_ROOTS=C:\code
```

- `10` stands for the ids from the server: everybody who may use this PC in the first line, yourself in the second.
- `WAND_WORKSPACE_ROOTS` must hold the directories you gave with `--root`, and they must exist. Several are separated by
  commas (`C:\code,D:\notes`).
- **A CLI you didn't install**: set `WAND_CODEX_BIN=` or `WAND_ANTIGRAVITY_BIN=` (empty). agy's installer puts it in
  `%LOCALAPPDATA%\agy\bin`: set `WAND_ANTIGRAVITY_BIN` to that `agy.exe` if it isn't on `PATH`. Set `WAND_CLAUDE_BIN` to
  the full path of `claude.exe` when more than one `claude` is on `PATH` or it came from npm.
- The rest defaults to your profile (`%USERPROFILE%\.claude`, `\.codex`, `\.local\bin\claude.exe`, `\.local\state\…`),
  and the file explains it.
- Behind a proxy, set `HTTPS_PROXY` for your Windows user, and `NO_PROXY` for the console's host name if it's reached
  directly (the Bot reads both).
- If this Bot has been joined to another console before, set `WAND_STATE_DIR` to a new, empty directory too. With the old
  state it could pass over messages of this one.

`check` should say `configuration ready`, `allowed users: [10]` and `allowed channels: [1]`; a line that begins with
`blocked:` says what to put right. `probe` should print `private channels subscribed: [1, 2]`, a `heartbeat` line and
`queue deregistered`. While `listen` runs, `sudo console-admin list-machines` on the server says `connected` for this PC.

Three things about the last two commands:

- `listen --seconds N` ends whatever task is running when the time is up. So for a first try, run it without a limit
  and stop it with Ctrl+C.
- `install-task.ps1` registers the task and starts it at once. End the `listen` in the terminal first, because only
  one Bot runs on a state directory, and the task's Bot waits until the other has gone.
- Give `install-task.ps1` its full path: an administrator PowerShell (needed when it says Access is denied) opens in
  another folder.

Afterwards `Get-ScheduledTask CodingWand | Select-Object State` says `Running`, and after `/restart` in a chat on this PC
the Bot is back in a few seconds.

`listen` on Windows is the same program; `/restart` makes it exit with 75 and `run-bot.ps1` starts it again. The
task's log is `%LOCALAPPDATA%\coding-wand\bot.log`.

**A second Bot of the same user** (for a second console, say) needs a `config.env` of its
own, whose `WAND_KEYFILE`, `WAND_STATE_DIR` and `WAND_DATA_DIR` differ from the first one's, and a task of its own:
`install-task.ps1 -TaskName ConsoleMachineBot -EnvFile C:\path\to\its\config.env`. Its log is `ConsoleMachineBot.log`
in the same folder, or what `-LogFile` names (not yet tried on a real PC).

**Restarting and stopping.** Restart with `/restart` in a chat on this PC: it waits until no task is running. (The page
takes `/restart` and `/upgrade` from a login with the owner role only, and asks for a code from your authenticator.)

- **`Stop-ScheduledTask CodingWand` doesn't wait**, and it ends only the task's first process (the hidden console
  host, or PowerShell in an older install). The Bot under it is left running. The Bot therefore watches its launcher:
  within seconds it notices that it's gone, then finishes its current wait for the console (up to about 15 seconds),
  interrupts its turns and exits, PowerShell right after it. So stop the task only for what `/restart` can't do (a
  changed user-level environment variable reaches the Bot only through a new launcher), and only when no task is
  running.
- **Start it again whenever you like.** Only one Bot runs on a state directory, so the new one waits, trying every ten
  seconds, until the old one has gone (the log says `another Bot is running` meanwhile). Two Bots never listen at
  once. `/restart` doesn't run into this: the lock is released as the Bot exits. The lock is `listen.lock` in the
  state directory, holding the pid of the Bot that has it. While the Bot holds it, `Get-ChildItem` shows it as 0
  bytes, but the pid is in the content.

**Adding a CLI later.** One CLI is enough to start with, any of the three. To add another, install it, sign in once in
a terminal, take its empty `WAND_…_BIN=` line out of `config.env` (or set it to the program's full path), and send
`/restart`.

**Updating.** Bring this Bot to a new version before the console ([CONSOLE.md](CONSOLE.md), section 5, says why): send
`/upgrade` in a chat on this PC. It pulls the new commits, installs the packages again if their list changed, and restarts
the Bot when no task is running. It refuses while a file of the clone has been changed. The page's version row updates the
server, not this PC. From a terminal, or if your login is a member's: `git pull`, the `uv pip install` line from above, and,
when no task is running, `Stop-ScheduledTask CodingWand; Start-ScheduledTask CodingWand`.

**Removing it.** On the console's server, run `sudo console-admin remove-machine NAME`: the key stops working at once, and
the chats stay readable. On the PC, run `Stop-ScheduledTask CodingWand; Unregister-ScheduledTask CodingWand -Confirm:$false`,
then delete:

- the clone;
- `%USERPROFILE%\.config\coding-wand` (the settings and the key);
- `%USERPROFILE%\.local\state\coding-wand` and `%USERPROFILE%\.local\share\coding-wand` (its database and
  the attachments it kept);
- `%LOCALAPPDATA%\coding-wand` (the log).

The CLIs, their logins and their session history aren't the Bot's, and stay. A session that was renamed from a chat keeps its title (the Bot adds a title line to a Claude Code session's own record), and that harms nothing. One thing is yours to take out by hand, and only where Antigravity was in use: the Bot's group in `%USERPROFILE%\.gemini\config\hooks.json` (named
`coding-wand-` and eight characters that stand for this installation's state directory). Take that group out too, because it runs the
Python of the clone you just deleted.

## Antigravity on Windows

Antigravity ships a Windows build, so the third backend exists there too. It has run tasks under the Bot on Windows 11
in auto mode (`WAND_ANTIGRAVITY_BIN` set to `%LOCALAPPDATA%\agy\bin\agy.exe`). Manual mode and the rest below haven't
been checked there. On its first run in a folder agy asks whether to trust it: answer that in a terminal, in the
folder you'll work in, before the first task.

What to expect:

- The Bot registers its permission hook in the same file under the profile, `%USERPROFILE%\.gemini\config\hooks.json`
  (a group whose name starts with `coding-wand-`). agy's home is `%USERPROFILE%\.gemini\antigravity-cli`
  (`WAND_ANTIGRAVITY_HOME`). Credentials go to the OS keyring where agy finds one, else a token file in that home.
- **One known gap: the hook talks to the Bot over a Unix socket**, which Python on Windows doesn't offer. So the Bot's
  hook server can't start there, and the hook client answers "allow", which hands each call to agy's own policy. Tool
  calls are then decided through ACP alone: agy asks the Bot (`session/request_permission`) where its policy wants a
  question, and the Bot answers as usual. Auto mode allows. Manual mode asks you in the chat, but a write inside the
  workspace goes through unasked, a refusal carries no reason to the model, and long waits can't be woken early (the
  card says so at the start of a manual turn). This holds until a localhost TCP socket or a named pipe replaces the
  Unix socket.
- `WAND_ANTIGRAVITY_PROXY` works the same way as on Linux.

## Verifying it: hand this to a coding agent on the Windows machine

1. Clone the repository, create the venv, run the offline tests:
   `cd tests; $env:PYTHONPATH="..\src"; ..\.venv\Scripts\python.exe -m unittest discover -s .` Everything that fails
   is a Windows gap: fix it in place (keep the Linux behaviour: use `os.name == "nt"` branches) and note what it was.
2. With the real CLIs and a console: `check`, `probe`, then `listen` and, in a new chat on this PC for each CLI, a small
   task that writes a file, `/send <that file>`, and `/stop` on a long command.
3. Things to watch: the answer's links to files the model wrote (`C:\…` paths); the Bot finding the session file of a
   new Claude chat (`projects/<slug>` naming); `/stop` actually ending the command (`taskkill /T`); Chinese text in both
   directions; the Scheduled Task surviving logout/login and leaving a readable `bot.log`.
4. Send the changes back as a pull request (see `CONTRIBUTING.md`), with the test log.

The three CLIs have each run under the Bot on Windows (see Status). Until the rest is done, treat Windows as **beta**.
WSL 2 isn't the recommended path: the CLIs in WSL can't work on the Windows side of the machine, which is what a
Windows user wants.

Sources on the CLIs' Windows support: [Claude Code setup](https://code.claude.com/docs/en/setup),
[Codex CLI](https://github.com/openai/codex) (README: Windows support and the native sandbox).
