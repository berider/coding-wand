---
name: brothers
description: A discussion between models of different vendors, through two or three of Claude Code, Codex and Antigravity. Use it when the person asks to "have the brothers discuss" something, or for a multi-model or three-way discussion, or to ask another vendor's model as well, in any language. The same question goes to each model; each proposes on its own, then they review one another, and you, the host, sum up what they agree on, where they differ and what you think. For hard questions of design, architecture and trade-offs; not for simple questions or for looking up facts.
---

# Brothers: models of different vendors discuss one question

Three models of different vendors, or two, each answer a hard question on their own, review one another, and you sum
up. Any of the three CLIs can be the host. The advisers are those CLIs started as sub-agents, in new sessions of their
own. At the end you **give your own view**, apart from what they said. A majority is not a proof.

Two rounds are two requests to a large model for each adviser, on the person's own accounts. Start it only when the
person asked for it or agreed to it.

## 1. See who is there, and choose the models

One Claude model through Claude Code (A), one OpenAI model through Codex (B), one Google model through Antigravity,
`agy` (C). The letters are for the discussion, so that no answer is judged by its vendor.

**Two of the three are enough.** Run `panel.py doctor --members <members.json beside this file>` first (section 2 says
how). It says who is ready, who is left out and why, and whether a discussion can run; one ready member is no
discussion. Nobody has to set anything up for that. Tell the person who is left out, in its words: "not installed" is
no fault, but "installed, but …" is something they may want to put right first. (That the account's list does not have
the example's model only means that the example is old: choose another one below.) Two give one independent view fewer;
say so, and do not press them to install the third.

- For those who take part, use the vendor's current flagship for hard reasoning that this account can use. Look it up,
  do not guess it from a version number: <https://code.claude.com/docs/en/model-config>,
  <https://learn.chatgpt.com/docs/models>, <https://antigravity.google/docs/models> and
  `AGY_CLI_DISABLE_AUTO_UPDATE=true agy models` (a Google model there, not another vendor's).
- A model or effort the person named comes first. If it cannot be had, ask; do not start with a similar one and tell
  them afterwards.
- Write them into `members.selected.json`, in the format of `members.json` (an example; its names age): concrete
  names, no alias that moves. Keep the example's entry for one that is left out. `effort` is `low`, `medium`, `high`,
  `xhigh` or `max` (Codex also `ultra`). An Antigravity name that ends in a level (`…-high`) says it already: leave
  `effort` out there.
- **Before you start, tell the person which models you chose and which vendors will get the question.**
- Send no test requests, update no CLI, change no settings or accounts.

## 2. The steps

`panel.py` is `scripts/panel.py` in the directory of this file; run it as `python3 -I <that
directory>/scripts/panel.py`. Each discussion gets a new directory `D` outside any project, for example
`~/.local/share/brothers/<date>-<topic>`.

1. **Write the question**, `question.md`. It decides how good the result is. The advisers can look things up on the
   web, but they see no project, no conversation and no files: give the background and the present state (with
   numbers), what the person has in mind, the limits, the questions one by one, and the length you want. Say that the
   length is for round one: every round gets the whole question, and `--words` sets the length of a later one.
   - It goes to each member's company. Leave out names of people, companies, projects and customers, keys and
     passwords, and internal addresses. If it cannot be asked without them, ask the person first.
   - Write a conclusion you already have as "what we think so far", or they will all agree with you.
2. **Check, make the discussion, start round one:**
   ```
   panel.py doctor --members members.selected.json
   panel.py init   --dir D --question question.md --members members.selected.json
   panel.py start  --dir D --round r1
   panel.py wait   --dir D --round r1
   ```
   `doctor` sends nothing to a model. Run it again with the models you chose: a reason you can put right yourself,
   such as a name that the account's list does not have, put right. A `Note:` stops nothing, but read it: if it says
   that Antigravity goes to Google directly and you do not know that this works here, ask before you start. `start`
   makes the same check (up to a minute or two), prints who takes part, then returns while the members work. Who is
   ready then is the panel for all rounds; if that is not who `doctor` said, tell the person.

   `wait` returns within two minutes. Exit 0: everybody answered. **Exit 3: still running, call it again.** Exit 2:
   somebody failed or was stopped. Two members run at once, a third after them, up to thirty minutes each; say now and
   then who has finished. If your CLI moves a long command to the background, wait for it to end, then call it again.

   **Keep calling `wait` until the round is over.** A round nobody asks about for five minutes ends itself
   (`abandoned`): what it cost is spent, and it has to be run again.
3. **Read every answer in full**: `D/r1/claude.md`, `D/r1/codex.md`, `D/r1/agy.md`, those that are there.
4. **Round two**, where they review one another:
   ```
   panel.py start --dir D --round r2 --words "At most 1,000 words"
   panel.py wait  --dir D --round r2
   ```
5. **Round three** (`--round r3`, a short final position each) only if they still differ on something that matters and
   no experiment would settle it, or if the person asked for three rounds.
6. **Sum up** in `D/synthesis.md`, in the person's language:
   - the conclusion in one sentence;
   - what they all agree on;
   - who changed their mind in round two, about what, and because of whom;
   - what they still disagree on: each position, and the fact or experiment that would settle it;
   - the facts you checked: whose number or claim was wrong; mark what you could not check as "not verified". If
     `wait` said that no member looked anything up in a round, say that too;
   - **your own view**: what you accept, what you do not, what to do next, what the person has to decide.

   Do not smooth over a disagreement. If they are all against what the person has in mind, say so plainly, and add
   what they could not know. With two members, say that it was two.
7. **Make the record and hand it over:**
   ```
   panel.py bundle --dir D --out <a directory you can deliver from>/<topic>-discussion.md --synthesis D/synthesis.md
   ```
   It holds your summary, the question and every answer. Give the person the file the way you give them files; a path
   on this machine is not a delivery. In your reply: the conclusion, the disagreements, your view, what they decide.

## 3. When it does not go smoothly

- **Never start again on your own after a failure.** Say who failed, why, and which requests were already made; the
  person decides. After a **failed** round one member can be run again: `panel.py start --dir D --round r1 --only agy`
  (later rounds that rested on the old answer move to `D/history/`). After a round that was `cancelled` or `abandoned`
  the whole round has to be run again. Never present fewer answers than the panel has as the whole.
- **Stop** with `panel.py stop --dir D`, and see that it says the processes have ended. `bundle` then still makes the
  record of the rounds before.
- `panel.py status --dir D`: `unconfirmed` means that nothing proves how that member stands; do not report it as
  running or failed.
- A receipt (`D/r1/<member>.rc.json`) may have `warnings`: a page that was refused, a tool a member tried. The answer
  counts; mention a warning only if it matters.
- A member that was ready in round one and is not any more stops the next round before anything is sent. The person
  puts it right, or decides to run round one again with who is there.
- A changed question or model needs a new discussion.

## 4. What a member can do

It searches the web and reads pages. It gets no files and no commands: the CLIs' own switches turn those off. It is an
ordinary process under the person's login of that CLI, not confined. Anything it should know about the person's code
or data you look up yourself and put into the question.
