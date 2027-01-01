# The console on your own Windows PC or Mac

> **Status.** First version. On a real Mac (Apple silicon, Tailscale from Homebrew) it has been set up, started at
> login, reached from a phone over Tailscale and given a task. Nothing here has run on a real Windows PC yet, and
> removing it hasn't been tried on a real computer; the rest was tested on Linux with the other systems stood in
> for. Report what differs.

## What this is, and what it is not

The whole console (the service, its page, and its Bot) on **one computer, for one person, run as that person**:
no server, no root or administrator rights, no nginx. You open the page on your phone or on the computer itself.
Everything is in `deploy/console-desktop/`; one program, `console_desktop.py`, does the setting up and the
day-to-day commands, and two small installers make it start at login.

It is not the installation on a Linux server ([docs/CONSOLE.md](../docs/CONSOLE.md)), and it gives up the
walls that installation puts up, said plainly:

- **No separate system user.** The service, its login database (every TOTP secret, the session hashes) and
  the Bot's key are files of your own user. Every agent the Bot runs is your user too, so a prompt-injected
  agent can read all of them: read every conversation, or plant a device session. On Linux they are hidden
  from the Bot.
- **No root's installer and no pinned program.** It runs from your checkout of the repository, which the
  agents can write to; what runs is whatever is there when it starts.
- **No sandbox** (systemd's) and no memory limit.
- **No firewall rule** keeping other local programs off the two loopback ports. The Bot's port still needs
  the Bot's key; the phone's port answers anything local.
- **On Windows, only your profile's own permissions** keep the instance from the PC's other accounts (the
  program's 0600/0700 do nothing there): keep the instance in its default place, and on a shared PC keep the
  checkout inside your profile too.

For one person on their own computer this adds little to what their agents can already do as them (their SSH
keys, the CLIs' logins). A second person on such an install is not supported. To harden it, the service would
run as a separate OS user (not built).

## What you need

- The repository checked out, with its virtual environment (`uv venv .venv`, `uv pip install -e .`): Python
  3.12 or newer. On Windows, not the Microsoft Store's Python: it keeps what it writes under `%LOCALAPPDATA%`
  in its own package folder, where the CLIs cannot see the instance (`setup` warns).
- At least one CLI (Claude Code, Codex or Antigravity), logged in, as for the Bot
  ([docs/WINDOWS.md](../docs/WINDOWS.md), [docs/MACOS.md](../docs/MACOS.md)).
- An HTTPS name for the computer. With Tailscale it's the computer's own name there: do steps 1 to 4 of
  ["From the phone"](#from-the-phone) before `setup`, because the name can't change afterwards.
- The language: the page, the login and the service speak English unless `setup` is given `--language zh`.
- An authenticator app on the phone (TOTP).

## Windows, step by step

In PowerShell, in the repository (`...` below stands for `.venv\Scripts\python.exe deploy\console-desktop\console_desktop.py`):

1. `.venv\Scripts\python.exe deploy\console-desktop\console_desktop.py setup --tailscale --root C:\code`
   (With an HTTPS name that isn't Tailscale's: `--origin https://NAME` in place of `--tailscale`.)
   (`--root`: the directory the agents work in, which must exist; the same as in step 2.)
   Makes `%LOCALAPPDATA%\coding-wand-console\` (`service\`, `bot\state`, `bot\data`, `etc\bot.env`, `logs\`). If a Bot
   of yours is installed here already (one that joins a console on a server), its settings
   (`%USERPROFILE%\.config\coding-wand\config.env`) are taken over, except what is the console Bot's own (then `--root`
   may be left out); `--no-env` takes none.
2. `... add-person --login YOU --role owner --root C:\code` — your login. It prints the TOTP
   secret once: put it into the authenticator app now.
3. `... start`, then `... status` (both parts running, the Bot seen).
4. To have it start at every logon:
   `powershell -ExecutionPolicy Bypass -File deploy\console-desktop\install-tasks.ps1` (two Scheduled Tasks,
   `CodingWandConsoleService` and `CodingWandConsoleBot`, without a window; `-Uninstall` removes them). They run only while you
   are logged on; keep the PC from sleeping, as for the Bot.

`stop` stops both until you `start` again or log on again; ending the tasks in Task Scheduler does not stop the
parts (it ends only each task's first process, not the supervisor under it). Logs: `%LOCALAPPDATA%\coding-wand-console\logs\`.

## macOS, step by step

In Terminal, in the repository (`...` below stands for `.venv/bin/python deploy/console-desktop/console_desktop.py`):

1. `.venv/bin/python deploy/console-desktop/console_desktop.py setup --tailscale --root /Users/you/code`
   (With an HTTPS name that isn't Tailscale's: `--origin https://NAME` in place of `--tailscale`.)
   (`--root`: the directory the agents work in, which must exist; the same as in step 2.)
   Makes `~/Library/Application Support/coding-wand-console/` (the same parts as on Windows). Settings of an existing Bot
   in `~/.config/coding-wand/config.env` are taken over as on Windows.
2. `... add-person --login YOU --role owner --root /Users/you/code` (the TOTP secret, once).
3. `... start`, then `... status`. (Until step 6 of "From the phone" is done, `status` names the `tailscale serve` command
   to run; `page: answers` comes after it.)
4. To have it start at every login: `deploy/console-desktop/install-agents.sh` (two LaunchAgents,
   `io.github.berider.coding-wand-console-service` and `…-bot`; `--uninstall` removes them). Keep your workspace roots out
   of Documents, Desktop and iCloud Drive ([docs/MACOS.md](../docs/MACOS.md) says why).

## Linux

`console_desktop.py` runs on Linux too: the macOS commands in steps 1 to 3 are the same there, with `--root /home/you/code`,
and the instance is in `~/.local/share/coding-wand-console/`. Nothing starts it at login: run `start` yourself after each
one. The installation in [docs/CONSOLE.md](../docs/CONSOLE.md) is the better way on Linux. It starts by itself, keeps the
walls listed above, and can also be reached over Tailscale without a domain (its section 3).

## From the phone

The page needs HTTPS: without it, no browser keeps you signed in. Plain HTTP on a home network isn't supported. The
recommended way is **Tailscale**. Its command `tailscale serve` gives the computer an address like
`https://NAME.TAILNET.ts.net` with a real certificate. You need no domain, no router port and no nginx, and only
devices in your own Tailscale network (your *tailnet*) can reach it.

Wand reads what Tailscale says of itself. It never signs in to Tailscale and never changes its settings: where a command
does that, Wand prints it and you run it.

Do steps 1 to 4 before `setup`.

1. **Install Tailscale on the computer and sign in.** Tailscale takes a sign-in with Apple, Google, GitHub, Microsoft and
   some others. There's no sign-up with an email address alone.
   - Windows: get the installer from <https://tailscale.com/download>, then right-click the Tailscale icon in the system
     tray and choose **Log in**.
   - macOS: get the app from the same page (Tailscale recommends its own package over the App Store's), then sign in
     through it. Homebrew's command-line Tailscale works too; its commands that change something take `sudo`.
   - Linux: install it as <https://tailscale.com/download> says, then run `sudo tailscale up` and open the link it prints.
2. **Settle the computer's name, for good.** The name becomes the address. If it changes later, the address stops working
   and every device has to be set up again. Open <https://console.tailscale.com/admin/machines>, find the computer, and
   choose **Edit machine name** in its menu.
   - Type the name you want. It becomes public (every certificate is listed in a public register), so leave your own name
     out of it.
   - **Untick "Auto-generate from OS hostname".** While that box is ticked, renaming the computer changes its Tailscale
     name too, the next time Tailscale starts.
3. **Switch off key expiry for the computer**: **Disable key expiry** in the same menu. Otherwise Tailscale signs the
   computer out after 180 days, and nothing can reach it until you sign in again. From then on the computer stays in your
   tailnet until you remove it on that page, so remove it there if it's stolen or you give it away.
4. **Switch on HTTPS**: on <https://console.tailscale.com/admin/dns>, see that **MagicDNS** is on, then choose **Enable
   HTTPS** under **HTTPS Certificates**. If you skip this, the command in step 6 shows a link where you can do it.
5. **Run `setup --tailscale`, then `add-person` and `start`**: steps 1 to 3 for Windows or macOS above. `setup` shows the
   address it took from Tailscale and prints the command for step 6.
   - If port 443 of that name already leads to something else, Wand leaves that alone and takes port 8443. The address is
     then `https://NAME.TAILNET.ts.net:8443`, with the port. If 8443 is taken as well, name a port of your own:
     `setup --tailscale 8444`.
   - A browser sends Wand's sign-in cookie to every port of the name. So serve only programs you trust under it.
6. **Run the `tailscale serve` command that `setup` printed.** It's one of these:

   | | Port 443 | When 443 is taken |
   |---|---|---|
   | Windows, macOS with the Tailscale app | `tailscale serve --bg 8390` | `tailscale serve --bg --https=8443 8390` |
   | Linux, macOS with Homebrew's Tailscale (no app) | `sudo tailscale serve --bg 8390` | `sudo tailscale serve --bg --https=8443 8390` |

   - `--bg` keeps it running after the terminal closes and brings it back after a restart. Without it, the address stops
     working when you close the terminal.
   - If the system doesn't know the word `tailscale`, `setup` prints the program's full path instead. Copy the whole line.
   - `8390` is the page's port on this computer, or what you gave `--phone-port`.
   - Don't use `tailscale funnel`: it opens the address to the whole internet.
7. **Run `status`.** Its second half is about the address: every line that isn't right says what to do. The first request
   waits about half a minute for the certificate. When the last line says `page: answers`, open the address in a browser on
   the computer: you should see Wand's login page.
8. **On the phone, install the Tailscale app and sign in to the same account.** Switch it on. A phone runs one VPN at a
   time, so while a proxy or another VPN app is on, Tailscale is off and the address can't be reached. An iPhone can switch
   Tailscale on by itself when you open the address: set that in the Tailscale app's settings, **VPN On Demand**, with
   the rules for Wi-Fi and cellular on "Do Nothing".
9. **Open the address on the phone.** Wand says that this device isn't set up yet, and that's right: go on with "The first
   login" below.

**Another person's phone.** This installation is for one person: whoever has a login drives agents that run as you, on your
computer. Signing in to Wand is a separate matter from reaching it, and Tailscale lets somebody reach it in two ways:

- Invite them into your tailnet: <https://console.tailscale.com/admin/users>, **Invite external users**. They sign in with
  an account of their own, because Tailscale doesn't allow several people to share one. The free plan covers six people,
  you included. By default they can reach **every** device in your tailnet, so narrow that in its access controls. Their
  phone's key expires after 180 days too, unless you switch that off.
- Share only this computer with them: **Share** in its menu on the Machines page. They need a tailnet of their own, and can
  then reach this computer and nothing else of yours. They don't count towards the six.

**When it stops working**, run `status` on the computer first. If everything there is right, look at these:

- **The computer is asleep or switched off.** Nothing answers then. On Windows, set the sleep time to "Never" in the power
  settings. On a Mac the Bot holds off sleep while the lid is open.
- **Tailscale is off on the phone**, or another VPN took its place, or the phone is signed in to another account.
- **The phone works and the browser on the computer doesn't**: this computer's own way to the name is broken, by a proxy
  or by its DNS settings. `status` says which: where the name doesn't lead, its `page:` line asks the page at the
  computer's own Tailscale address. A proxy has to leave `*.ts.net` alone altogether: no address of its own making for
  those names, and no detour for the connection.

**To undo it**: run the `serve` command of step 6 again with `off` in place of `8390` and with the port written out, so
`tailscale serve --https=443 off` or `tailscale serve --https=8443 off` (with `sudo` where step 6 had it). Anything else
you serve stays. Don't use `tailscale serve reset`: it takes everything away.

**To remove Wand from the computer**: take away what starts it (`deploy/console-desktop/install-agents.sh --uninstall`
on a Mac, `install-tasks.ps1 -Uninstall` on Windows; `... stop` where you started it by hand), give the address back as
above, then delete the instance directory that `setup` made: the one `status` prints as `instance:` (unless you chose
another: `~/Library/Application Support/coding-wand-console/`, `%LOCALAPPDATA%\coding-wand-console\`,
`~/.local/share/coding-wand-console/`). It holds the logins and everything the
page showed; the CLIs' own sessions aren't in it and stay. A Bot installed on its own, as [docs/MACOS.md](../docs/MACOS.md)
or [docs/WINDOWS.md](../docs/WINDOWS.md) says, is another installation: its `~/.config/coding-wand/`, its own start-up
entry and the repository stay as they are. Not tried on a real computer yet.

**Without Tailscale**: a reverse proxy of your own or another VPN works if it gives the page HTTPS on the one name you give
as `--origin`. On the computer itself, open that same name: the page answers for no other.

## The first login

1. `console_desktop.py link YOU` prints a one-time link (ten minutes, one use) on your terminal.
2. Open it on the phone, give the code from the authenticator app. The device is enrolled.
   The link is too long to type. If you have no way to get it to the phone, set up the browser on the computer with it
   first. Then make a new one there, under "Devices and sign-in", "Add a device", and send that to yourself. Without a
   code from your authenticator app, the link alone lets nobody in.
3. On an iPhone: enrol in Safari first, then "Add to Home Screen" (iOS 17.2 or newer carries the login over).

Other commands, all with the instance filled in: `list-people`, `reset-totp`, `devices`, `revoke`, `lock`,
`unlock`, `audit`, `buttons FILE|--show|--remove` and the rest of the list at the top of `console_desktop.py`
(the Linux installation's `console-admin` commands, without `sudo console-admin`). `add-machine` is
not offered: several machines need the hub on a Linux server.
A secret or a link is printed only on your terminal: run these yourself, not through an agent.

## Updating

From a terminal, in the repository, as yourself: first bring the checkout to the new version (`git pull`, or
however you get it: that part is yours; `update` fetches nothing), then

    ... update

It refuses, changing nothing, when the checkout has uncommitted changes to tracked files in what the console runs
from (`console/`, `src/`, `deploy/console-desktop/`, `pyproject.toml`; it names them), or when it is not a git
checkout (then: `stop`, put the new files in place, `start`). Otherwise it stops the Bot and the service as
`stop` does; runs `uv pip install -e .` into the repository's `.venv` when the dependency list in
`pyproject.toml` changed since the version that ran (or when that version is not known: the first `update`);
starts both as `start` does, waits until the service answers on its port, and says `now runs <commit>`. If the
new version does not come up, it says so with where the logs are and undoes nothing; it prints the commit that
ran before (`git checkout <that commit>`, then `update` again runs it). If the login-start installer itself
changed, run it again too.

Run `start` and `update` in the desktop session (a local Terminal or PowerShell), not over SSH: the parts they
start belong to that session, and over SSH they end with it (Windows) or cannot reach the login Keychain (macOS).

`status` shows the commit that runs (`version:`) and, when the checkout is at another one, `an update is
waiting: run update`. The service records the commit each time it starts, with git; that is what the page's
version row (版本) shows. The row installs nothing on a desktop install: it shows the version and offers no
button (with "No repository is set" under it, 「没有设置代码目录」 in Chinese, the line of an install that has no
repository to offer from).

## Open points

- **The client's address.** The service counts refused sign-ins by the address they come from. Behind `tailscale serve`
  it reads that from `X-Forwarded-For`, which Tailscale's published source sets itself, over whatever a phone sends;
  `setup --tailscale` writes it into `service/config.json` (`"client_ip_header"`). Not yet seen on a real computer. With
  `--origin` no header is believed: every request counts as from the computer itself, and ten refused enrolments pause
  enrolling for everybody for ten minutes. An installation made with `--origin https://….ts.net` can set the field to
  `"X-Forwarded-For"` by hand (`stop`, change it, `start`). With another proxy in front, name the header only if that
  proxy sets it itself.
- **Over Tailscale, nothing has been tried yet**: whether an answer appears while it's being written, a 50 MB upload, a
  voice message, and what happens after the computer has slept.
- Removing Wand leaves the Antigravity hook group the Bot added to `~/.gemini/config/hooks.json`: not covered here
  yet.
