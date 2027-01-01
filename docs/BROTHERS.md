# Brothers: models of different vendors discuss one question

`skills/brothers` is a skill for the coding CLIs. Give one of them a hard question and ask it to have the "brothers"
discuss it. The same question goes to models of different vendors, through two or three of Claude Code, Codex and
Antigravity. Each answers on its own and can look things up on the web. Then each reads all the answers and reviews
them. The CLI you asked, the host, sums up: what they agree on, who changed their mind and why, what they still
disagree on and what would settle it, and its own view, kept apart from the rest. You get the summary, and a file with
the question and every answer.

It's for questions with real trade-offs: an architecture, a plan, a choice between approaches. For a simple question
or a fact, it's slow and expensive.

**Tested**: two-round discussions of Claude Haiku 5.5, GPT-6.3 Astra and Gemini 4 Carbon, all at low effort and with web
searches, with Claude Code as the host, on Linux, with Claude Code 2.1.353, Codex 0.179.0 and Antigravity 1.6.1. Also a
discussion of two, Claude Haiku 5.5 and GPT-6.3 Astra at low effort, without web searches, and with Antigravity hidden
from the skill rather than missing from the machine.

**Not tested**: any model at a higher effort, the large models of Claude and Gemini, Codex or Antigravity as the host,
macOS.

A CLI update can change an option the skill relies on. That member is then left out, and you're told the reason.

## What it needs

- **Two or three of the CLIs** `claude`, `codex` and `agy`, in `~/.local/bin` or on `PATH`, **signed in** as the user
  the Bot runs as: `claude auth login`, `codex login`, `agy login`. The members use each CLI's own login, whatever
  account a Bot may be switched to. You don't have to configure anything: the skill finds out who is there. If a CLI
  isn't installed, or isn't ready, it's left out, and you're told which of the two it is. With two you get one
  independent view fewer; with one there is no discussion.
- **Python 3.11 or later.**
- **Linux.** macOS should work and hasn't been tried. On Windows use WSL, which hasn't been tried either.
- **Memory**: about 300 to 600 MB for each member that's working. Two work at once.

**Antigravity behind a relay or a proxy.** If your Bot sends its own Antigravity that way
(`WAND_ANTIGRAVITY_IPV4_ONLY`, `WAND_ANTIGRAVITY_PROXY`), the member goes the same way, but only in a turn of the Bot. A
proxy with a password in its address isn't handed on, and the check says so in a `Note:`. An Antigravity that uses an
API key instead of a login can't be a member.

**Codex** members leave your `config.toml` unread, except for how you sign in and your model provider. If your
provider's key is written in that file, Codex is left out: name an environment variable there instead (`env_key`).
Install Codex with its own installer. The members' way to the web goes through a helper program
(`codex-code-mode-host`) that it brings, and `doctor` says so in a `Note:` when the helper isn't there.

## Install it

As the user the Bot runs as, from the checkout:

```bash
python3 skills/brothers/install.py
```

It links the skill into the directories where the three CLIs look for skills, says where, and runs the skill's check.
It overwrites nothing it didn't make.

| CLI | Directory | Another one |
|---|---|---|
| Claude Code | `~/.claude/skills` | `--claude-dir DIR` |
| Codex | `~/.agents/skills` (not confirmed for current versions) | `--codex-dir DIR` |
| Antigravity | `~/.gemini/config/skills` | `--agy-dir DIR` |

A linked skill changes with the next `git pull`. `--copy` makes copies that stay as they are. To renew the copies, run
it again; you then lose anything you changed in them. `--remove` takes away what it installed.

It doesn't mind a CLI you don't have. You can also run the check by itself. It says who is ready, who is left out and
why, and whether a discussion can run, and it sends nothing to a model:

```bash
python3 -I skills/brothers/scripts/panel.py doctor --members skills/brothers/members.json
```

For example: "Two of three are ready: a discussion will run with Claude Code and Codex." If it says that your account
doesn't have the example's Antigravity model, nothing is wrong with the installation: the host chooses the models anew
for each discussion.

## Start a discussion

**This sentence works everywhere**, in the console and in a terminal, with any of the CLIs as the host:

> Have the brothers discuss: should we split the service in two, or keep one with a queue?

Say what you already know and what limits you have. The members see only what the host writes into the question, and
the web.

- **Console, with Claude Code or Antigravity as the host**: `/brothers <question>` is the short form.
- **Codex as the host**: use the sentence. The Bot doesn't pass `/brothers` on to Codex.

You can name models ("with Opus instead of Fable") or ask for three rounds. If you don't, the host chooses each
vendor's current flagship and tells you which before it starts.

## What you see

The host says who takes part and who doesn't, which models it chose, and that the round has started. Then the card
shows it waiting, again and again, and now and then who has finished. **You see no answer while a round runs.** At the
end you get the summary, and the full record as a file. The card's count of sub-agents doesn't include the members,
and its cost is the host's own turn only.

## What it costs

Two rounds are the usual. That's two requests to each member's large model, which thinks at length, on your own
subscription or key: six with three members, four with two. A third round is one more each. The members' web searches
come on top, and so does the host's own turn, which is called again about every 100 seconds while it waits. Nobody has
measured a whole discussion yet, so look at `/usage` before and after your first.

The question, and in the second round all the answers, go to the vendors of the members: Anthropic, OpenAI, Google.
What a member searches for goes to whoever answers its searches. The host is told to leave names, keys and internal
addresses out. You can check what it wrote: it's `question.md` in the discussion's directory.

## Limits

- **Two members at once**, and thirty minutes a member a round. So a round can take an hour at worst, or half an hour
  with two members.
- **Stop.** The Bot's Stop ends the host's turn, but not the members at once: they run on their own. When nobody has
  asked about a round for **five minutes**, it ends its members and itself (`abandoned`). What they had used by then
  is spent, and that round has to be run again; the rounds before it are kept. To end it at once, ask the host to stop
  the discussion instead: that takes seconds.
- For the same reason you lose a round when the host's turn hangs for five minutes, for example on a permission
  question you don't answer (`/permission manual`).
- **A failed member isn't tried again by itself.** The host tells you who failed, and you decide whether to pay for
  that one again. Whoever took part in round one stays the panel: nobody joins or is dropped later.
- A restart of the Bot's service ends a running round.

## What a member can do

It searches the web and reads web pages. It gets no files and no commands: each CLI's own switches turn those off.
(Codex keeps one tool for changing files that no switch removes; its read-only mode refuses every change.) Your MCP
servers, hooks and instructions are left out as far as the CLI allows. Codex still reads your global instructions file
in `~/.codex`, and Antigravity what is in `~/.gemini/config` (its tools are refused).

It's an ordinary process under your login, like any sub-agent, started in an empty directory. It is not confined.
