# Wand

**Point your phone. Say the word. Your computer gets to work.**

A wand is no use without a hand to hold it, and this one's yours. From the bus, the café or the sofa, tell it what you
need. At the other end, **Claude Code**, **OpenAI Codex** or **Google Antigravity** rolls up its sleeves on your own
computer or server: the real CLIs (`claude -p`, `codex app-server`, `agy`), on the subscription you already have, in
your own folders. When the sparks settle, the answer and the files are waiting in the same chat.

The wand stays in your hands. Everything you say, every file the agent touches and every answer stays on your
machines, and no chat platform sees your chats. The model provider sees what the agent sends it, and nothing else
leaves unless you give the agent web tools.

The part you hold is **the console**, a web page of your own, made for your phone and happy in any browser. Behind it a
small program, **the Bot**, runs the CLIs. You run both yourself.

It's a young wand, so expect the odd stray spark. [Status](#status) says what's tested and what isn't.

中文说明见下方 [中文](#中文).

<img src="docs/images/console-working.png" width="300" alt="A chat on a phone while the agent works: the progress card with its steps, the tool calls folded, the task list and the model line">

*A chat on a phone while the agent works (the names are made up).*

## Why you'll want one

- **Your agent, from anywhere, on your own machine.** Take out your phone on the bus, in a café or at a client's
  office, and put the Claude Code, Codex or Antigravity on your own computer to work: fix the build, write the report,
  run the tests, move the files. Watch the progress card fill in as it goes, and find the answer and the files back in
  the same chat. The computer does the heavy lifting. All you need is the phone, and a flick of the wrist.
- **Your data stays with you.** The server is yours, the page is yours, the Bot is yours, and your code stays on the
  machine it's on. No chat platform keeps your chats, no relay service sits in the middle, and the page loads nothing
  from anybody else's server. The model provider sees what the agent sends it. Web search and fetch tools, if you
  allow them, go where they must.
- **A cheap VPS is all it takes, or nothing at all.** One small server can hold the lot: the page, the Bot and the
  CLIs (2 vCPU and 4 GB of memory are enough for one person). Or the server holds only the page, while the Bot and the
  CLIs stay on your own computers and connect out to it. Or everything sits on the PC or the Mac you already have, and
  your phone reaches it through a private Tailscale link, with no domain, no open ports and no server to rent.
  [Status](#status) says which of these are tested.
- **Several computers, one wand.** Your PC at home, the one at work, a server somewhere: each runs its own Bot,
  connects out from behind any router, and appears on your page under its own name.
- **No second bill.** The Bot runs the official CLIs on the login you already have. There are no API keys to look
  after, and you never hand anyone a token.
- **One Google subscription, a whole shelf of models.** The Antigravity backend brings the Gemini 4 models and, on
  Google AI Pro or Ultra, Claude Opus and Sonnet 5.5, all under one Google login. The usage page shows each quota
  group on its own.
- **Agents that work together.** Agents in different chats reach each other with no effort, whatever model and
  whatever CLI each one runs on. Make a notice board and put several chats on it: the agents in those chats leave
  notes for one another and sort out who does what, across computers too. A note interrupts nobody and starts no
  work: tell an agent in its own chat to read the board or to post to it. You decide which chats are on a board, and
  you can read everything on it.
- **Call a council.** This is more than switching models. Models from different vendors can work on one question
  together: each thinks it through on its own and can look things up on the web, and then they review one another. You
  get one summary, with what they agree on, where they differ and what still needs checking. It's called the brothers
  skill ([docs/BROTHERS.md](docs/BROTHERS.md)). Two or three of the CLIs are enough, and with two you get one
  independent view fewer. It's new in this version, and tested only on Linux, with models set to low effort. The
  console can also forward a piece of one chat into another, whichever CLI is at work there.
- **Built for long jobs, not quick questions.** Tasks run for hours if they must. Along the way you can add
  instructions, stop them, rewind the chat and the files, fork off into a new chat, ask something on the side without
  disturbing the work, and keep the context cache warm while you're away. (The [user guide](docs/USER_GUIDE.en.md)
  says which CLI can do which.)
- **One session, two doorways.** Start a session in VS Code or the CLI and pick it up from your phone, or the other
  way round. Attach it to a chat, and both sides see every turn: what you say on the page goes into the CLI's own
  session file, and what you do in the IDE turns up in the chat. Start at your desk, carry on from the bus, finish at
  your desk. (One side at a time: while the IDE is mid-answer, the Bot won't start a task, and it says so.) For
  Antigravity the other doorway is the CLI: `agy --conversation <id>`.
- **Keep the cauldron warm.** The priciest moment in a long session is the one when you come back to a cold cauldron.
  The model's prompt cache has expired, and the whole context gets written again at a premium. `/keepalive on` keeps
  that cache warm while you're gone, using the cache refresh exactly as the vendor documents it. It shows you what
  every refresh costs, pauses when it can't hit the cache, and stops after the hours you set. On a subscription it
  spends your own quota, so it's built for hours, not days. (It's meant for Claude Code. Codex gains little, and
  Antigravity doesn't have it.)
- **Boil it down for less.** When a long session has gone cold and its context needs compacting, one command,
  `/compact sonnet`, runs that single step on a cheaper model and then switches back by itself. The summary costs a
  fraction, and the work carries on at full strength. While the cache is still warm this would cost more, and the Bot
  tells you so first.
- **It looks after itself.** `/upgrade claude`, `/upgrade codex` and `/upgrade antigravity` update the CLIs and check
  the result. If your server has the Bot on it, you can install the console's own new version from the page: you see
  the new commits and agree with a code from your authenticator. If the new version doesn't come up, the one before is
  put back. After a reboot, systemd starts it all again.

## For a company or a team

- **You need a commercial license to use it in a company** (see [License](#license)). The software is the same.
- **Several people, one console.** Up to twenty people can have a login, and each sees only their own chats. They can
  share the server's Bot if they trust each other: on one machine, everybody's agents run as the same account. Or each
  brings a computer of their own with a Bot of its own and their own CLI login (subscriptions are per person). Up to
  eight computers can join the page, and you give each person theirs
  ([docs/CONSOLE.md](docs/CONSOLE.md#6-another-computer-in-the-same-page), section 6). Know the limits: whoever runs the
  server can drive every computer attached to it, and carrying on a session from an IDE, `/usage`, `/restart`, `/upgrade`
  and the notice boards are the console's owner's alone. Several people on computers of their own is a way nobody has
  tested yet.
- **Your company's chats aren't someone else's data.** Every message a company sends through a hosted chat platform
  sits on that platform. With today's models, whoever holds that archive can read it as a whole: what you're building,
  who you're talking to, where you're weak. On your own server you get the same AI help, and the archive stays yours.
- **Your people only need to reach your server.** The Bot runs on a machine where your CLIs already work. The people
  using it reach *your* server, from a phone or a laptop, and nothing else. Each vendor decides where and to whom its
  service is offered, so use the CLIs within their terms.
- **A record of who asked for what.** Only a device you've set up gets into the console, and the console keeps an
  audit log of logins and of who did what, without the text. Every request and its answer stay in the chat, with what
  the task cost ([how that's worked out](docs/BOT.md#costs-shown)). You can set Claude and Antigravity sessions to
  ask a person before they run commands or edit files (`/permission manual`). Codex sessions never ask. Read
  [What the agents are allowed to do](docs/BOT.md#what-the-agents-are-allowed-to-do) before you add people.

## What you see in the console

- **Each chat is a CLI session.** To start one, pick a CLI, a directory and a model.
- **Each CLI keeps its own commands.** Type `/` and the page lists the commands that the CLI in that chat reports. The
  Bot's own commands are buttons behind the "+", and you can add buttons of your own.
- **A progress card that updates as you watch**: the steps, the tool calls folded by kind, the task list, the model
  and the context size. The answer follows below it.
- **Questions in one place.** Whatever an agent asks you mid-task is gathered in one panel. Each question has its
  options as buttons and a link back to where it was asked.
- **Files both ways.** Send pictures and files with a message (pick, paste or drop them). Files the agent sends back
  arrive in the chat.

| | | |
|---|---|---|
| <img src="docs/images/console-list.png" width="240" alt="The list of chats: each row a CLI session with its CLI, its machine and its directory; a worker under its chat"> | <img src="docs/images/console-answer.png" width="240" alt="The same chat when the answer has arrived, under the closed progress card"> | <img src="docs/images/console-questions.png" width="240" alt="The panel of questions the agents asked, each with its options as buttons"> |
| *The list: two machines, and a worker (a session that an agent sent out) under its chat.* | *The answer, under the closed card.* | *Questions in one place, options as buttons.* |

There's more: search the messages and the files that were sent, in one chat or in all of them; pin chats; check how
much of your subscriptions you've used; pick light or dark; "install as an app". The page and the service speak
English or Chinese. You choose one when you install.

| | |
|---|---|
| <img src="docs/images/console-new.png" width="240" alt="The form for a new chat: a machine, a CLI, a directory, a model"> | <img src="docs/images/console-forward.png" width="240" alt="Forwarding a piece of an answer into another chat"> |
| *A new chat: the machine, the CLI, the directory.* | *Forwarding part of an answer into another chat.* |

![On a laptop's screen: the list of chats beside the open one](docs/images/console-wide.png)

*On a wider screen the list stays beside the open chat.*

There's an Android app as well. The package is on the releases page of the repository, and the sources are here if you'd
rather build your own. [android-console/README.md](android-console/README.md) covers both.

## Ways to run it

1. **On a server of your own, the Bot beside the page.** You need Ubuntu 24.04 or later and a domain name. One script
   installs the service, its page behind HTTPS, and the Bot, each part confined. [docs/CONSOLE.md](docs/CONSOLE.md)
   says what you need and how to do it, whether you do it yourself or a coding agent helps you.
2. **On a server that holds only the page**, with every Bot on another computer. It's the same script with one word
   more, `deploy/console/install.sh --no-bot` ([docs/CONSOLE.md](docs/CONSOLE.md), section 3). That server needs no
   Docker and no CLI. If your system is older and has Docker, there's a container:
   [deploy/console/container/README.md](deploy/console/container/README.md).
3. **On a PC or a Mac by itself**, for one person, with no server and no domain:
   [console/DESKTOP.md](console/DESKTOP.md). From your phone you reach it over Tailscale, or by an HTTPS name of your
   own. It has run on a real Mac, not yet on a real Windows PC. It gives up the separation that the server install has
   (the document says what you lose), and you update it from a terminal with one command, not from the page.

To put a Bot on another computer and join it to the console on your server, see [docs/LINUX.md](docs/LINUX.md),
[docs/WINDOWS.md](docs/WINDOWS.md) or [docs/MACOS.md](docs/MACOS.md).

Whichever way you choose, the computer that does the work needs Python 3.12 or newer and at least one of the CLIs,
logged in. If your own coding agent sets the console up for you, still make the login's secret and the one-time links
in your own terminal: what an agent sees goes to its vendor. The agent that does an install needs the network and has to
write outside its working directory; if it runs in a sandbox, allow both in its own settings before it starts.

## What it isn't

- It isn't a hosted service. You run every part yourself, and no service of ours, or of anybody's, keeps your chats.
- It doesn't manage your CLIs. Their subscription, login, network and configuration are yours, set up the way each CLI
  documents. If your computer reaches the model providers only through a proxy, that's between the CLI and your
  network.
- It isn't a new agent. It starts the official CLIs as you would in a terminal and shows you what they do. The MCP
  servers, skills and plugins you set up there [still work](docs/BOT.md#adding-your-own-tools).
- It isn't a sandbox. Whatever an agent could do in your terminal, it can do here.
- It isn't affiliated with Anthropic, OpenAI or Google. It runs the CLIs under your own login for your own use, and never
  shares or resells access. Check your plan's terms. For Antigravity, read the note on Google's terms in
  [docs/BOT.md](docs/BOT.md#a-note-on-subscriptions) before you turn it on.

## Security in five lines

- The console has no password. To set up a device you need a one-time link made on the server and a code from an
  authenticator app (TOTP). Neither alone gets in, and risky actions ask for a fresh code.
- Every agent runs commands with the full rights of the account the Bot runs as, and its network isn't limited.
- So run the Bot under an account, and on a machine, that you're prepared to hand over to it. Add only people you'd
  give a shell as that account.
- On a server, the console's service runs as a user of its own, and the agents can't reach the login database.
- On a PC or a Mac by itself there's no such wall: your agents can read the console's files too.

For the details, see [What the agents are allowed to do](docs/BOT.md#what-the-agents-are-allowed-to-do) and the security
sections of [docs/CONSOLE.md](docs/CONSOLE.md) and [console/DESKTOP.md](console/DESKTOP.md).

## Status

**It's new.** The console is the youngest part of the project. The Bot behind it is older, and its Antigravity backend
is newer than the ones for Claude Code and Codex. Here's what has been tested, and how:

- The service and the login: offline tests. The page: unit tests of its rules in Node, and browser tests that
  drive it in Chromium against a mock service.
- The service together with the real Bot and stand-in CLIs, including two Bots on one console.
- The whole chain with each of the real CLIs (Claude Code, Codex, Antigravity), with the console started by hand beside
  the Bot.
- The installation of the page alone (`--no-bot`): its certificate and site, running it again, and updates from the
  terminal.
- A Bot on Linux joining such a console over the internet.
- A Bot on a Mac (Apple silicon) joining a console that already has a Bot on another machine: the install, a Codex task,
  the start at login.
- The console on a Mac by itself: set up, started at login, reached from a phone over Tailscale, a Codex task.

And here's what hasn't been tested yet:

- the installation with the Bot beside the page, and so the update from the page;
- the way back to an earlier version, and the uninstaller (both tested with stand-ins only);
- several people who each bring their own computer;
- a Bot on a Windows PC joining a console, and on a Mac anything beyond a first Codex task (the other CLIs, `/restart`,
  `/upgrade`, sleep);
- the console on a Windows PC by itself, and on a Mac its removal and anything beyond a first task.

So expect rough edges. Issues and pull requests are welcome: [CONTRIBUTING.md](CONTRIBUTING.md). What helps most right
now is a report from a real install, above all from a first run on Windows.

This project began at 2 a.m. Beijing time on 18 July 2026. From a bot inside a chat app to today's Wand, it took
many rounds to become what you see here.

## License

**Free for individuals and noncommercial organizations; companies need a commercial license.** The code is under the
[PolyForm Noncommercial License 1.0.0](LICENSE). Personal use, study, hobby projects and research are free, and so is
use by charities, schools and public bodies. You may change it and pass it on under the same terms. To use it inside a
company, or for any other commercial purpose, you need a commercial license from the maintainers: open an issue to
ask.

---

# 中文

English: [back to the top](#wand).

**Wand：用手机或任何浏览器，指挥你自己电脑或服务器上的 Claude Code、Codex 和 Antigravity。**

你手里拿的是**控制台**，你自己的一个网页，手机优先，任何浏览器都能开；网页背后有个小程序，就是 **Bot**，由它去运行各家 CLI。两样都由你自己运行。

打开网页，开一个对话，写下任务，网页背后的 Bot 就用你自己电脑或服务器上**真正的** Claude Code（`claude -p`）、
Codex（`codex app-server`）或 Antigravity（`agy`）去跑——同一套 CLI、你自己的订阅登录、你自己的代码目录。你说的每句话、
agent 碰的每个文件、每个结果都留在自己的机器上；没有任何聊天平台看得到你的对话，模型服务商看到的是 agent 发给它的内容；
除非你给 agent 联网工具，否则不会有别的东西发出去。

（上面的截图是英文界面；页面和服务说英文或中文，安装时选定一种，默认英文。）

## 你为什么会想要它

- **在任何地方，用手机指挥自己的电脑干活。** 公交上、咖啡馆里、客户的会议室——打开手机上的网页，给你自己电脑上的
  Claude Code、Codex 或 Antigravity 派活：修一个 bug、写一份报告、跑一遍测试、整理一批文件。进度卡一行行刷新，结果和文件
  回到同一个对话里。干活的是那台电脑，你手上只需要一部手机。
- **数据始终在你自己手里。** 服务器是你自己的，网页是你自己的，Bot 是你自己的，代码一直在它原来的机器上。没有哪个聊天平台
  保存你的对话，中间没有任何转发服务，网页也不从别人的服务器加载任何东西。模型服务商看到的只是 agent 发给它的内容；你允许的
  联网搜索、抓取工具该去哪就去哪。
- **一台便宜的 VPS 就够——也可以一分钱不花。** 一台小服务器跑网页、Bot 和 CLI（一个人用，2 vCPU、4 GB 内存就够）；或者服务器上
  只放网页，Bot 和 CLI 留在你自己的几台电脑上、向外连过来；也可以全部放在你现有的一台 PC 或 Mac 上，手机通过 Tailscale 的私有链路
  连回来，不用租服务器、不用买域名、不用开端口。哪些用法测过，见[现状](#现状)。
- **几台电脑，一个网页。** 家里的电脑、公司的电脑、一台服务器：各跑各的 Bot，在任何路由器后面都能向外连到你的网页，在里面各有
  各的名字。
- **用你已经在付的订阅，不多花一分钱。** Bot 驱动的是官方 CLI，用你已经登录好的账号。不用管 API key，没有第二份账单，令牌不交给
  任何人。
- **一个 Google 订阅，几家的模型。** Antigravity 后端带来 Gemini 4 各模型；Google AI Pro 或 Ultra 上还有 Claude Opus/Sonnet 5.5，
  都在同一个 Google 登录下，各组额度在用量页里分开显示。
- **几个 agent 之间（不同模型、不同 CLI 都可以）能非常轻松地互相联系，协同工作。** 建一块留言板，把几个对话放进去，这些对话里的 agent
  就能在上面互相留话、商量分工，跨电脑也行。留言不会打断谁，也不会让谁自己开始干活：要哪个 agent 去看、去写，在它的对话里说一声就行。
  哪些对话能看、能写由你定，板上的留言你都看得到。
- **不止于切换模型。** 不同厂商的模型可以一起讨论同一个问题：各自独立分析（可以上网查资料）、交叉评审，再把共识、分歧和需要验证的地方
  汇总给你。这就是 brothers 技能（[docs/BROTHERS.md](docs/BROTHERS.md)）。三家 CLI 装了两家就能用，只是少一份独立的意见。这一版新带的，只在 Linux 上、用 low 档的 Effort 测过。
  控制台还能把一个对话里的一段转发到另一个对话，不管那边跑的是哪家的 CLI。
- **为长活儿设计，不是只能问一句答一句。** 任务跑几个小时也行；中途可以追加指示、叫停、把对话连同文件一起回退、分叉出一个新对话、
  不打断工作地旁问一句，离开时还能给上下文缓存保温。（哪个 CLI 支持哪几样，见[使用说明](docs/USER_GUIDE.md)。）
- **一个会话，两个入口。** 在电脑的 VS Code / CLI 里开的会话，接到一个对话上就能在手机上接着推进；反过来也一样，两边互相看得见
  每一轮——网页里说的写进原生会话文件，IDE 里做的镜像到对话里。桌前开始，公交上继续，回到桌前接着来。（一次一边：IDE 那边一轮没答完时，
  Bot 不会开工，会告诉你等它答完再发。）Antigravity 的另一个入口是终端：`agy --conversation <id>`。
- **走开再回来，也便宜。** 长会话最贵的一刻是离开太久再回来：模型的 prompt 缓存已经过期，整段上下文要按加价重写一遍。`/keepalive on`
  在你离开时续住这份缓存——用的是服务商文档写明的缓存刷新机制，每次花多少都显示，命中不了就暂停，到你设的小时数自己停。订阅计划下花的是
  你自己的额度，所以它是为「几个小时」设计的，不是为「几天」。（主要给 Claude Code 用；Codex 上不划算，Antigravity 没有。）
- **压缩时换个便宜模型。** 长会话放凉了、又到了要压缩上下文的时候，一句 `/compact sonnet` 就让这一步用便宜模型来做，压完自动换回原来的
  模型：摘要只花零头的钱，干活还是原来的水平。缓存还热着的时候换模型反而更贵，Bot 会先提醒你。
- **它自己照顾自己。** `/upgrade claude`、`/upgrade codex`、`/upgrade antigravity` 升级 CLI 并核对结果。服务器上带着 Bot 的，控制台自己的
  新版本在网页里装：看到新提交，输一次验证器的六位码同意，新版本起不来就放回上一版。开机后由 systemd 把它们带回来。

## 给公司和团队

- **公司使用需要商业授权**（见下方[许可证](#许可证)），软件本身是同一套。
- **几个人可以共用一个控制台。** 最多二十个人有登录，每个人只看得到自己的对话。互相信得过的人可以共用服务器上的那个 Bot：同一台机器上，大家的
  agent 都以同一个系统账号运行。也可以每人带一台自己的电脑，上面跑自己的 Bot、用自己的 CLI 登录（订阅按人）；最多八台电脑能接进这个网页，
  谁用哪台由你指定（[docs/CONSOLE.md](docs/CONSOLE.md#6-another-computer-in-the-same-page) 第 6 节）。要知道它的限制：管服务器的人能指挥接进来的
  每一台电脑；接着用 IDE 里开的会话、`/usage`、`/restart`、`/upgrade` 和留言板，只有控制台的所有者能用；「几个人各用自己的电脑」这种用法还没人测过。
- **公司的对话不再是别人的数据。** 公司通过托管聊天平台发出的每一条消息，都存在那个平台上。有了今天的大模型，谁握着这份档案，谁就能把它
  当成一个整体来读：你在做什么、在跟谁谈、哪里是短板。在自己的服务器上，你得到同样的 AI 帮助——档案留在自己手里。
- **用的人只需要连你的服务器。** Bot 跑在你的 CLI 本来就能用的那台机器上；用它的人只需要连得上*你自己的*服务器，手机、电脑都行，别的都
  不用。各服务商自己决定在哪里、向谁提供服务；请在它们的条款之内使用这些 CLI。
- **谁要了什么，都有记录。** 只有登记过的设备进得了控制台；它记着一份审计日志：谁登录过、谁做了什么，不含内容。每一次请求和结果都留在对话里，
  连同这个任务花了多少钱（[怎么算的](docs/BOT.md#显示的费用)）。Claude 和 Antigravity 会话可以设成跑命令、改文件前先问人
  （`/permission manual`）；Codex 会话从不询问。加人之前请先看 [agent 被允许做什么](docs/BOT.md#agent-被允许做什么)。

## 在控制台里你会看到什么

- **一个对话就是一个 CLI 会话。** 新开一个，选 CLI、目录和模型。
- **各 CLI 自己的命令照用。** 输入 `/`，网页列出这个对话里的 CLI 报出来的命令；Bot 自己的命令是「+」后面的按钮，你也可以加自己的按钮。
- **原地更新的进度卡**：步骤、按种类折起来的工具调用、任务清单、模型和上下文大小。答复在它下面。
- **问题汇到一处。** agent 中途问你的事集中在一个面板里，每个问题的选项就是按钮，还能跳回当时说话的地方。
- **文件双向。** 图片和文件随消息发出（选取、粘贴或拖进来）；agent 发回的文件出现在对话里。

另外：搜消息、搜发过的文件（只搜一个对话或搜全部）、置顶、看各订阅的用量、浅色和深色、「装成 App」。截图见上方英文部分。

还有一个安卓 App：安装包在仓库的 Releases 页面；想自己构建、用自己的密钥签名，源码也在这里。两种都见
[android-console/README.md](android-console/README.md)（英文）。

## 几种用法

1. **装在自己的服务器上，Bot 和网页在一起。** 要 Ubuntu 24.04 或更新、一个域名；一个脚本装好服务、HTTPS 后面的网页和 Bot，各部分互相隔离。
   需要什么、怎么装见 [docs/CONSOLE.md](docs/CONSOLE.md)（英文，开头有中文摘要），写给你，也写给帮你装的编程 agent。
2. **服务器上只放网页**，Bot 都在别的电脑上：同一个脚本多写一个词，`deploy/console/install.sh --no-bot`
   （[docs/CONSOLE.md](docs/CONSOLE.md) 第 3 节）。那台服务器上不用 Docker，也不用装 CLI。系统较旧、有 Docker 的，另有容器装法：
   [deploy/console/container/README.md](deploy/console/container/README.md)。
3. **单独一台 PC 或 Mac**，一个人用，不要服务器和域名：[console/DESKTOP.md](console/DESKTOP.md)（英文）。手机要连上它，走 Tailscale，
   或者用你自己的 HTTPS 域名。它在真实的 Mac 上跑过，还没在真实的 Windows 电脑上跑过；没有服务器装法的那些隔离（文档里写明了少了什么），更新是在终端里
   敲一条命令，不在网页里。

在另一台电脑上装 Bot、接到你服务器上的控制台：[docs/LINUX.md](docs/LINUX.md)、[docs/WINDOWS.md](docs/WINDOWS.md)、[docs/MACOS.md](docs/MACOS.md)
（都是英文，开头有中文摘要）。

不管哪种，干活的那台电脑上都要装好并登录至少一个 CLI，还要有 Python 3.12 或更新的版本。控制台交给自己的编程 agent 去装也行，但登录用的密钥和
一次性链接请在你自己的终端里生成：agent 看到的东西会发给它的服务商。负责安装的 agent 要能联网、能写它工作目录以外的地方；它要是在沙箱里
跑，开始之前先在它自己的设置里把这两样放开。

## 它不是什么

- 不是托管服务：每一部分都由你自己运行；没有我们的、也没有别人的服务保存你的对话。
- 不管理你的 CLI：订阅、登录、网络和配置都是你自己的，照各 CLI 的文档来。如果你的电脑要经代理才连得上模型服务商，那是 CLI 和你的网络之间的事。
- 不是一个新的 agent：它像你在终端里那样启动官方 CLI，把它们做的事显示出来。你在 CLI 里配好的 MCP 服务、技能、插件[照常生效](docs/BOT.md#加自己的工具)。
- 不是沙箱：agent 在你的终端里能做什么，在这里就能做什么。
- 与 Anthropic、OpenAI、Google 无关。它用你自己的登录、给你自己用，从不共享、不转售；请看你所在套餐的条款。打开 Antigravity 之前，
  先看 [docs/BOT.md](docs/BOT.md#关于订阅) 里关于谷歌条款的那一段。

## 安全，五句话

- 控制台没有密码：登记一台设备要两样东西，在服务器上生成的一次性链接，加验证器 App 的六位码（TOTP）；只有一样进不来，有风险的操作还要再输一次码。
- 每个 agent 都以运行 Bot 的那个账号的全部权限跑命令，联网不受限制。
- 所以请用一个你愿意交给它的账号、放在一台你愿意交给它的机器上；只加你愿意把那个账号的终端交给他的人。
- 在服务器上，控制台的服务以它自己的系统用户运行，agent 碰不到登录数据库。
- 在单独一台 PC 或 Mac 上没有这道墙：你的 agent 也读得到控制台的文件。

细节见 [agent 被允许做什么](docs/BOT.md#agent-被允许做什么)，和 [docs/CONSOLE.md](docs/CONSOLE.md)、
[console/DESKTOP.md](console/DESKTOP.md) 里讲安全的部分。

## 现状

**刚做出来。** 控制台是这个项目里最新的部分。它背后的 Bot 做得更早，其中 Antigravity 后端比 Claude Code 和 Codex 的加得晚。
测过什么、怎么测的：

- 服务和登录：离线测试。网页：在 Node 里跑的规则单元测试，和在 Chromium 里对着模拟服务操作网页的浏览器测试。
- 服务、真实的 Bot 和假 CLI 放在一起跑，包括两个 Bot 连同一个控制台。
- 整条链路，三个真实的 CLI（Claude Code、Codex、Antigravity）都测过；控制台是手工启动的，和 Bot 在同一台机器上。
- 只放网页的装法（`--no-bot`）：证书和站点、重复运行安装脚本、从终端更新。
- Linux 上的 Bot 经公网连进这样的控制台。
- Mac（Apple 芯片）上的 Bot 接进一个已经有另一台机器的 Bot 的控制台：安装、一个 Codex 任务、登录后自动启动。
- 控制台单独装在一台 Mac 上：安装、登录后自动启动、手机经 Tailscale 打开、一个 Codex 任务。

还没测过的：Bot 和网页装在一起的装法，因而也包括从网页里更新；退回旧版本和卸载（只用替身测过）；几个人各带自己的电脑、连同一个
网页；Windows 电脑上的 Bot 接进控制台；控制台单独装在一台 Windows 电脑上；Mac 上第一个 Codex 任务以外的事（另两家 CLI、`/restart`、`/upgrade`、睡眠、卸载）。

会有毛刺。欢迎提 issue 和 PR，见 [CONTRIBUTING.md](CONTRIBUTING.md)（有中文）。现在最有用的是：真实安装的反馈（你跑了什么、看到了什么），
尤其是第一次在 Windows 上运行的情况。

我们这项目从北京时间 2026 年 7 月 18 号凌晨两点开始，从聊天软件里的机器人到现在的魔杖，历经多次迭代，终于有了现在这个模样。

## 许可证

**个人和非营利组织免费，企业使用需要商业授权。** 代码按 [PolyForm Noncommercial License 1.0.0](LICENSE)
发布：个人使用、学习、业余项目、科研，以及慈善、教育、公共机构的使用都免费，并且可以修改、再分发（同样条款）。
在公司内部使用或用于其他商业目的，需要向维护者取得商业授权——开一个 issue 来问就行。
