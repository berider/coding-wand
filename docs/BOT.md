# The Bot behind the console

The Bot is the program that runs Claude Code, Codex and Antigravity for you and passes what they say to the page. It
works beside the CLIs: on the server, on another computer of yours, or on a PC or a Mac by itself. This page says what
the agents may do, where to add tools of your own, what the money shown means, and what the vendors' terms say. How to
install the console is in [CONSOLE.md](CONSOLE.md).

中文说明见下方 [中文](#中文).

## What the agents are allowed to do

**Without asking:**

- **Codex** sessions always run without approval prompts and without a sandbox.
- **Antigravity** sessions start in auto mode, which approves every action that `agy`'s own settings don't forbid.
- **Claude** sessions start in auto mode: Claude Code's own classifier judges commands and refuses some, whatever tool
  list the Bot passes it (`WAND_CLAUDE_ALLOWED_TOOLS`). A repository's own `.claude/settings.json` is read too
  (`WAND_CLAUDE_SETTING_SOURCES`) and can widen what runs unasked.

**Asking first.** `/permission manual` makes a Claude or Antigravity session ask in the chat before it runs a command or
changes a file, with two exceptions: the tools of the MCP server you hand to all three CLIs at once (below) are never
asked about, and where Antigravity's hook can't start (on Windows today) a file inside the workspace is changed unasked. The question has its answers as buttons: `allow`, `deny` and, for Claude's commands, `always allow`,
which is kept as a rule of the project. If you type `deny`, you can add the reason, and the model gets to read it. No
answer within 30 minutes is a no. To change the mode, you need a fresh code from your authenticator.

**Who can tell them what to do**: the people you've added, on the devices they've set up. In the page, each person sees
only their own chats, and a member opens chats only in the directories you gave them. On the computer there's no such
wall: everybody's agents run as the same user. A Bot on another computer has a list of its own as well
(`WAND_ALLOWED_USER_IDS` in its `config.env`), and obeys nobody who isn't on it. So people who must be kept apart each get
a computer of their own ([CONSOLE.md](CONSOLE.md#6-another-computer-in-the-same-page), section 6). Whoever runs the
console's server can still drive all of them.

**What they run as**: the account the Bot runs as.

- **On a Linux server or computer**, the system unit confines what the Bot and its agents can **write**. They can't gain
  privileges. The system is read-only except the account's home, the workspace roots, tmp and the Bot's own files (and
  the Bot's checkout, where it runs from one). There's a memory limit. A user service (`systemctl --user`,
  [LINUX.md](LINUX.md)) stops them only from gaining privileges and has the memory limit.
- **Reading isn't confined.** The agents can read whatever the account can: your files, the CLIs' logins, the account's
  SSH keys, and the Bot's own key for the console. With that key they can read every chat of that computer and write into
  it. The only thing kept from them is the console's own data on a server, with the login's secrets.
- **Nothing limits their network access.**
- **On macOS and Windows nothing confines them**, and nothing does either where the console runs on one computer by itself
  ([console/DESKTOP.md](../console/DESKTOP.md)).

So anyone you add can make an agent run commands with the full rights of that account, and send what it can read
anywhere. On a server, use a dedicated account without `sudo`, on a machine you're prepared to hand over to it. On your
own computer the Bot runs as you, so the agents can do what you can. If you want a boundary there, give the Bot a user
account of its own. The CLIs must then be signed in under that account, and on Windows and macOS the Bot runs only while
that account is logged in.

## Adding your own tools

You'll want tools of your own: an MCP server, a skill, a plugin. You don't have to change this code for any of them.
There are three places to put them. None of them is a file this repository tracks, so they don't get in the way of an
update.

1. **The CLI's own configuration**: MCP servers, skills, plugins, custom commands, set up the way that CLI documents, as
   the user the Bot runs as. The Bot leaves that configuration in force: Claude Code is started with
   `--setting-sources user,project,local` (the default of `WAND_CLAUDE_SETTING_SOURCES`) and never with
   `--strict-mcp-config`, Codex with your `CODEX_HOME` (`~/.codex`), Antigravity with its own configuration directory
   (`~/.gemini`). Loading what you set up there is the CLI's own business, in a chat as in any other session. The Bot
   doesn't manage it.
2. **The Bot's own switches.** `deploy/config.env.example` describes each one. Where they go:
   - A Bot on another computer: `config.env` in its configuration directory (`~/.config/coding-wand/`).
   - The console on a PC or a Mac by itself: `etc/bot.env` in the console's directory.
   - The Bot beside the page on a server: the installer writes that Bot's settings and writes them again with every
     update, so a line you add there doesn't last. Write your own into `~/.config/coding-wand/config.env` of the Bot's
     user, `WAND_WORKSPACE_ROOTS=` with your directories among them, and leave `--workspace-root` out of the install
     commands. The installer then takes the settings from that file each time.
3. **One MCP server for all three CLIs at once**: a provider file you write,
   `src/coding_wand/extra_mcp_provider.py`. With it the Bot hands that server to Claude Code, Codex and
   Antigravity each time it starts one of them (once the key file your provider names is in place), without writing it
   into any CLI's configuration file. Its tools run without a question even in `manual` mode, so register only tools
   that look and change nothing. The repository never carries a file of that name, and `.gitignore` lists it.
   [DEVELOPMENT.md](DEVELOPMENT.md) (section 3) says what goes into the file, with an example. This is for a Bot that runs
   from its checkout. The Bot beside the page on a server is installed from a commit, and a file that isn't in the commit
   isn't there.

## Costs shown

The line under each answer says what the turn cost (`est. … this turn`). Without a price table, that figure is what the
Claude CLI reports at its vendor's list prices. On a subscription it isn't a bill: the turn spends your quota. (Codex and
Antigravity show none. Both report token counts, so with a table they're priced like Claude.)

If you reach the models through a gateway, or run other models behind the same protocol, put the prices you actually
pay in a file called `prices.json`. `deploy/prices.example.json` is ready to copy. It has the list prices of Claude,
GPT-6 and Gemini models as they stood when the sample was written, per million tokens, all four of input / output / cache
read / cache write, per model id or the longest id prefix (`claude-opus-5-5[1m]` uses `claude-opus-5-5`), plus a
`default` and your currency symbol. Keep what you use and put in what you pay. The file goes beside the Bot's settings:

- a Bot on another computer: `~/.config/coding-wand/`;
- the console on a PC or a Mac by itself: `etc/` in the console's directory;
- the Bot beside the page on a server: `/var/lib/coding-wand-console/etc/`, put there by root and readable by the Bot's
  user.

After a change, send `/restart`. Each computer's Bot has a table of its own.

The Bot then prices every turn and every keepalive from its own token counts, sub-agent calls included. If a turn ran
partly on a model the table lacks, you see what could be priced, and the rest is named
(`(not counting claude-haiku-5-5)`). If nothing could be priced, no money is shown. Compactions and side questions
show none either, because the CLI doesn't report their counts.

It's an estimate: long-context surcharges (GPT-6 above 272K input tokens, Claude Haiku 5.5 above 100K) aren't applied,
and introductory prices (Gemini) change on their own dates.

## A note on subscriptions

The Bot runs the official CLIs under **your own** login, on **your own** computers, for **your own** use. It doesn't
proxy, share or resell access. By default it only starts the CLIs and never uses a login token. (It looks into Claude's
login file for one thing, the date the login ends, so that it can tell you in time. `WAND_SUBSCRIPTION_API=1` opts into
reading the account's own usage and model-catalogue endpoints with the token. The vendor doesn't document those endpoints,
so turning it on is your call.) Model inference still happens at Anthropic / OpenAI / Google, so check your plan's terms
before you rely on this. This project isn't affiliated with Anthropic, OpenAI or Google.

**Google Antigravity: read this before you turn it on.** Google's Antigravity FAQ says the CLI's headless mode "is
intended for direct scripting and CI workflows" and that "wrapping agy inside third-party coding agents or
applications [...] is not supported under consumer plans". Its terms say that using third-party software, tools or
services to access the service "may be grounds for suspension or termination" of the account. This Bot runs Google's
own `agy`, signed in by you, through its own ACP interface, and never touches the Antigravity login token (quota comes
from `agy` itself). Whether Google counts this as wrapping is Google's call, and the account at stake is yours. The
Antigravity backend is optional: use it or not, as you judge. Google also states that Antigravity is unavailable to
users under 18. These pages change, so read them yourself before you decide:
[FAQ](https://antigravity.google/docs/faq/), [terms](https://antigravity.google/terms).

---

# 中文

English: [back to the top](#the-bot-behind-the-console).

Bot 是替你运行 Claude Code、Codex 和 Antigravity、再把它们说的话交给网页的那个程序。它和 CLI 在同一台机器上：服务器上、你的另一台电脑上，或者
单独一台 PC 或 Mac 上。这一页讲：agent 被允许做什么，自己的工具加在哪里，显示的费用是什么意思，各服务商的条款怎么说。控制台怎么装见
[CONSOLE.md](CONSOLE.md)（英文，开头有中文摘要）。

## agent 被允许做什么

**不问就做的：**

- **Codex** 会话一律不询问、不带沙箱运行。
- **Antigravity** 会话默认 auto 模式：只要 `agy` 自己的设置没有禁止，一律放行。
- **Claude** 会话默认 auto 模式：Claude Code 自己的分类器判断命令、会拒掉一些，不管 Bot 交给它的工具清单（`WAND_CLAUDE_ALLOWED_TOOLS`）怎么写。
  仓库自己的 `.claude/settings.json` 也会读（`WAND_CLAUDE_SETTING_SOURCES`），它能放宽不问就跑的范围。

**先问再做。** `/permission manual` 让 Claude 或 Antigravity 会话在跑命令、改文件之前，先在对话里问你。两样例外：一次交给三个 CLI 的那个 MCP
服务（见下）的工具从不询问；Antigravity 的钩子起不来的地方（目前是 Windows），改工作区里的文件不会先问。问题下面的选项就是按钮：`允许`、`拒绝`，
Claude 要跑命令时还有`永久允许`（写成这个项目的规则）。自己打字回`拒绝`时，后面可以接上理由，模型会读到。30 分钟没人回答，按拒绝处理。
切换这个模式要再输一次验证器的六位码。

**谁能指挥它们**：你加进来的人，用他们登记过的设备。在网页里，每个人只看得到自己的对话，普通成员只能在你给他的目录里开对话。但在那台机器上没有这道墙：
大家的 agent 都以同一个系统用户运行。装在另一台电脑上的 Bot 还有自己的一份名单（它的 `config.env` 里的 `WAND_ALLOWED_USER_IDS`），不在名单上的人它不理。
所以要彼此隔开的人，每人各用一台电脑（[CONSOLE.md](CONSOLE.md#6-another-computer-in-the-same-page) 第 6 节）；不过管控制台服务器的人仍然能指挥每一台。

**它们以什么身份运行**：运行 Bot 的那个账号。

- **Linux 服务器或电脑上**，系统单元限制的是 Bot 和它的 agent 能**写**什么：不能提权；系统只读，只有账号的家目录、工作区根、tmp 和 Bot 自己的文件可写
  （Bot 直接从代码目录运行时，那个目录也可写）；另有内存上限。装成用户服务（`systemctl --user`，见 [LINUX.md](LINUX.md)）时，只有不能提权和内存上限这两条。
- **读不受限制。** 那个账号能读的，agent 都能读：你的文件、各 CLI 的登录、这个账号的 SSH 密钥，还有 Bot 自己连控制台用的密钥；拿着这把密钥，
  就能读这台机器上的每个对话，也能往里写。唯一挡住它们的，是服务器上控制台自己的数据，登录用的密钥就在里面。
- **联网不受任何限制。**
- **macOS 和 Windows 上没有任何东西限制它们**；控制台单独装在一台电脑上时也一样（[console/DESKTOP.md](../console/DESKTOP.md)）。

所以你加进来的任何人，都能让 agent 以那个账号的全部权限跑命令，并把它读得到的东西发到任何地方。在服务器上，请用一个不带 `sudo` 的专门账号，放在你愿意
交给它的机器上。在你自己的电脑上，Bot 以你的身份运行，agent 能做你能做的事。想在那里有一道边界，就给 Bot 单独建一个系统用户；代价是各 CLI 要在那个用户下
登录，而且在 Windows 和 macOS 上，Bot 只在那个用户登录着的时候运行。

## 加自己的工具

你多半想加自己的工具：一个 MCP 服务、一个技能、一个插件。这些都不用改本项目的代码。放的地方有三处，都不是这个仓库跟踪的文件，所以不妨碍更新。

1. **CLI 自己的配置**：MCP 服务、技能、插件、自定义命令，用运行 Bot 的那个用户，按那个 CLI 自己文档里的办法配。CLI 自己的配置照常生效：
   Claude Code 启动时带 `--setting-sources user,project,local`（`WAND_CLAUDE_SETTING_SOURCES` 的默认值），从不带 `--strict-mcp-config`；
   Codex 用你的 `CODEX_HOME`（`~/.codex`）；Antigravity 用它自己的配置目录（`~/.gemini`）。你在那里配好的东西怎么加载是 CLI 自己的事，在对话里和在别处开的
   会话一样；Bot 不管理它们。
2. **Bot 自己的开关**，每一项在 `deploy/config.env.example` 里有说明。写在哪里：
   - 装在另一台电脑上的 Bot：它配置目录（`~/.config/coding-wand/`）里的 `config.env`。
   - 控制台单独装在一台 PC 或 Mac 上：控制台目录里的 `etc/bot.env`。
   - 服务器上和网页在一起的 Bot：它的设置由安装脚本写，每次更新都重写，自己加进去的行留不住。请把自己的设置写进运行 Bot 的那个用户的
     `~/.config/coding-wand/config.env`，里面要有 `WAND_WORKSPACE_ROOTS=` 和你的目录，安装命令里就不要再写 `--workspace-root`；安装脚本每次都从这个文件取设置。
3. **一次交给三个 CLI 的一个 MCP 服务**：你自己写的提供方文件 `src/coding_wand/extra_mcp_provider.py`。有了它，Bot 每次启动 Claude Code、Codex 或
   Antigravity 时都把这个服务交给它（提供方指定的密钥文件放好之后），不用把它写进任何 CLI 的配置文件。它的工具在 `manual` 模式下也不询问，所以只登记只看不动的工具。这个仓库永远不带这个名字的文件，`.gitignore`
   里也列了它。文件里写什么、连同一个例子，见 [DEVELOPMENT.md](DEVELOPMENT.md) 第 3 节（英文）。这个办法给直接从代码目录运行的 Bot 用；服务器上和网页在一起的
   Bot 是按提交安装的，提交里没有的文件，装好的那份里也没有。

## 显示的费用

每个答复下面的那一行写着这一轮花了多少（「本轮估算 …」）。没有价目表时，这个数是 Claude CLI 按厂商牌价报的；用订阅时它不是账单，这一轮花的是你的额度。
（Codex、Antigravity 不报价钱，但都报 token 数，有了价目表就和 Claude 一样能算。）

如果你走的是网关、或者用的是同一协议后面的别的模型，就把你实际付的单价写进一个叫 `prices.json` 的文件。样例 `deploy/prices.example.json` 可以直接复制：
里面是写样例时 Claude、GPT-6、Gemini 几个模型的牌价（每百万 token，输入、输出、缓存读、缓存写四项），按模型 id 或最长前缀匹配（`claude-opus-5-5[1m]`
用 `claude-opus-5-5` 那条），带一条 `default` 兜底，币种符号自定；留下你用的、改成你实际付的价。文件放在 Bot 的设置旁边：

- 装在另一台电脑上的 Bot：`~/.config/coding-wand/`；
- 控制台单独装在一台 PC 或 Mac 上：控制台目录里的 `etc/`；
- 服务器上和网页在一起的 Bot：`/var/lib/coding-wand-console/etc/`，由 root 放进去，并且让运行 Bot 的用户读得到。

改完发 `/restart`。每台电脑上的 Bot 各用各的价目表。

之后每一轮任务和每次保温，都按 Bot 自己记下的 token 数算钱，子 agent 的调用也算在内。一轮里有表里没有的模型时，算得出的照样显示，后面注明
「（未含 某模型 的部分）」；一个都算不出就不显示。压缩和旁问也不显示，因为 CLI 不报它们的 token 数。

这是大约数：超长上下文加价不计（GPT-6 单次输入超过 27.2 万 token、Claude Haiku 5.5 超过 10 万），Gemini 的限时价到期也要自己改。

## 关于订阅

Bot 用**你自己的**登录、在**你自己的**电脑上、给**你自己**用，不代理、不共享、不转售。默认它只负责启动 CLI，从不使用登录令牌。（它只从 Claude 的登录文件里看一样东西：
登录哪天到期，好提前告诉你。设了 `WAND_SUBSCRIPTION_API=1`，它才会用令牌去读账号自己的用量和模型清单接口；这些接口厂商没有公开文档，开不开由你决定。）模型推理仍在
Anthropic / OpenAI / Google 那边完成，用之前请看你所在套餐的条款。本项目与 Anthropic、OpenAI、Google 无关。

**Google Antigravity：打开之前请先看这一段。** 谷歌 Antigravity 的常见问题写明：CLI 的无头模式「用于直接写脚本和 CI 流程」，「把 agy 包进第三方编码代理或
应用……在消费者套餐下不受支持」；它的条款写明：用第三方软件、工具或服务访问该服务，「可构成暂停或终止」账号的理由。本 Bot 运行的是谷歌自己的 `agy`、用你本人的
登录、经它自带的 ACP 接口，从不碰 Antigravity 的登录令牌（额度也是让 `agy` 自己报）；谷歌是否把这算作「包装」，由谷歌决定，承担风险的是你自己的账号。Antigravity
后端是可选的，用不用由你判断。谷歌还写明，Antigravity 不向未满 18 岁的人开放。这两页会变，决定之前请自己看一遍：
[常见问题](https://antigravity.google/docs/faq/)、[条款](https://antigravity.google/terms)。
