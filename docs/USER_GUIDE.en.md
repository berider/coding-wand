# Wand user guide: the Bot and its commands

> **Quick start.** Tap the + over the list, choose a CLI and a directory, and you have a chat. Every message you send
> there is a task, and a message you send while a task runs joins that task. Useful from the start: `/status`, `/stop`,
> `/permission manual` (Claude and Antigravity ask you before they run commands or change files), `/keepalive on` (off
> by default; stops after the configured hours), `/rewind -N`, `/btw <question>`. `/help` lists every command, and this
> guide explains them all. The Bot speaks English unless its settings have `WAND_DEFAULT_LANGUAGE=zh`, and
> `/language zh` or `/language en` switches a single chat (the model's answers are never translated). The Chinese
> version of this page is [USER_GUIDE.md](USER_GUIDE.md).

This guide is about the Bot behind the console: what it does with your messages, and its commands. How to install the
console, and what the page itself offers, is in [CONSOLE.md](CONSOLE.md) (daily use: its section 4).

Each chat on the page is one session of one CLI, on the server or on another computer of yours. What you type in the
chat is the task. You can also carry on with the same session in VS Code on that machine (for Antigravity, in its
terminal with `agy --conversation <id>`), and each side sees what the other said.

There are three backends: Anthropic's Claude Code (`claude`), OpenAI's Codex (`codex`) and Google's Antigravity CLI
(`agy`; the backend's name is `antigravity`, and commands also accept `agy`). Each section says which commands
Antigravity doesn't support.

One word to know: where this guide and the page say "chat", the Bot's own messages mostly say "topic". They mean the
same.

## 1. The most important rules

- One chat is one session. Once it's there, just say the word: any text you send is a task, and it needs no prefix.
- Chats can run in parallel. `WAND_MAX_CONCURRENT_TURNS` sets how many tasks run at once (default 3, at most 8). The
  rest queue.
- The status light is on your task message: ⏳ queued, 👀 running, ✅ done, ❌ failed, ⏹️ interrupted. The list shows which
  chats are running and which have something new.
- Never drive the same session from both sides at once. If a VS Code turn is unfinished and has written something
  within the last minute, the Bot refuses with "This session is busy in VS Code". Wait for that turn to finish, then
  send again.
- When the Bot isn't there (it's restarting, or its computer is off), the page says so. What you send meanwhile is kept
  and handled when it's back.
- **Several people can use one console.** Each sees only their own chats on the page, and opens chats only on the
  machines and in the directories they were given. But on one machine everybody's agents run as the same system user,
  so an agent can reach what others have there. People who must be kept apart get a machine each
  ([CONSOLE.md](CONSOLE.md), sections 6 and 7; that way isn't tested yet).
- The Bot never deletes a message, and archiving a chat only takes it off the list. The one exception is a worker's chat,
  which the console deletes some days after it was archived ([section 6](#6-usage-limits)).

### Commands: the CLI's own and the Bot's

- **A `/name` that is one of the Bot's commands is the Bot's**, with or without `/bot` in front: `/status` and
  `/bot status` are the same. That holds for every name in [section 15](#15-command-reference), whichever CLI the chat
  has, also where the CLI has a command of that name (`/model`, `/compact`, `/context`). You can't reach the CLI's own by
  typing it.
- **Every other `/name` goes to the CLI as you typed it.** It's a turn of its own and never joins a running task: it
  waits until that's done, and the Bot says so. Claude Code doesn't refuse a name it doesn't know. The model gets it as
  text, so check your spelling.
- **Type `/` and the page lists the CLI's commands**, as the CLI in that chat reported them in its latest turn (so a chat
  without a turn has none yet). Commands that work only in a terminal, and names that are the Bot's, aren't in the list.
- **Codex takes no typed commands**, because its protocol has no way to pass them on. In a Codex chat you have the Bot's
  commands, `/review` and `/compact` among them. For any other name the Bot answers that it doesn't work here.
- **After `/clear`** in a Claude chat, the CLI goes on in a new session. The Bot says so and gives you the `/attach`
  command for the old one.
- A message that begins with a path (`/srv/project/app.py …`) is ordinary text, not a command.
- **Without typing**: the "+" beside the input has the Bot's commands as buttons. It asks once before one that you can't
  undo.
- **Some need a code or the owner's role**, typed or pressed. `/permission`, `/account`, `/restart` and `/upgrade` ask
  for the six digits from your authenticator, unless you gave them within the last five minutes. Only somebody with the
  owner role can use `/status`, `/usage`, `/account`, `/sessions`, `/find`, `/send`, `/discard`, `/tell`, `/board`,
  `/restart` and `/upgrade`, and type `/new`, `/attach`, `/fork` and `/rename` (a member has the page's own controls
  for a new chat, a fork and a new title).

### Talking to a running task

- **Only one task runs in a chat at a time.** Text you send while it runs joins that task. Claude takes it through
  streaming input and Codex through `turn/steer`. Antigravity takes it into the current turn too: it finishes the step
  in hand (the command it's running ends, for example), reads your words and answers your new message, and that same
  answer covers whatever it hadn't finished saying.
- The Bot replies "Got it. The agent will read this after the step it's on" and doesn't start a second task. If you
  send something just as a task starts, before the CLI is ready for it, the Bot holds it and hands it into this turn,
  in order, once the CLI is ready. (If the turn has already ended by then, it queues as the next task.)
- **"Got it" isn't "read".** The model sees your words only after it finishes the step in hand. **When it has
  actually read them, 📖 appears on your message.** This works on all three backends, and also for answers to Codex's
  mid-turn questions.
- **The model answers you first, then goes on.** The Bot asks it to start with a reply to each message you send while
  a task runs, beginning with "Answer:" (「答：」 in a Chinese session): an answer if you asked something, a short
  acknowledgement if you gave an instruction. The model may write one short sentence (at most 20 words; 40 characters
  in Chinese) as plain text. For anything longer, in several paragraphs, or with a `❓`, the note tells it to run
  `agent-say` and hand the text to the Bot (see "Saying something mid-task" below), because long text a model writes
  before a tool call doesn't always reach the Bot as written.
- **What counts as the answer.** A text that begins with "Answer:" (also in bold or in quotes) does, and so does the
  first thing the model says after reading your message. It goes into the progress card as usual. It's also posted as
  a message of its own, headed "💬 Mid-turn answer to “<the start of your message>”" (without the "Answer:"), so that the
  chat is marked as having something new.
- **Summaries from Claude.** Of what Claude writes to you before a tool call, the API sometimes hands back only a
  summary (inside a thinking block; the words aren't Claude's own, and the "Answer:" or `❓` at the start is often
  gone). The Bot treats such a summary as something the model said mid-turn too. It goes into the progress card, and
  if it's the first thing the model says after reading your message, it counts as the answer and is posted the same
  way. Once the model has moved on to other work, a later summary only goes into the progress card and isn't taken for
  the answer (by then it's mostly about the work in hand), and the Bot goes on reminding the model to reply through
  `agent-say`. If you turned on `showThinkingSummaries` in Claude Code, its reasoning summaries show up in the
  progress card in the same way and may be taken for an answer: the Bot can't tell the two apart.
- **If the model doesn't answer you.** If it has read your message and goes on to other work without replying, the Bot
  reminds it (you don't see the reminder in the chat). If it reads that and calls a tool again, still without an
  answer, the Bot reminds it again: three times in all, each time asking it to reply through `agent-say`. The answer
  it then gives is posted the same way. Anything else it says meanwhile only goes into the progress card and isn't
  taken for the answer. If the model answers you in its final answer instead, the final answer is all you get.
- **No repeats.** Sometimes that text is also part of the final answer (say the model answered you and then stopped to
  wait for a command in the background). The final answer then doesn't repeat it, and says in its place that this part
  was already posted above as a "💬 Mid-turn answer".
- **When Claude is busy with a command or a foreground sub-agent**, the Bot asks Claude Code to move that step to the
  background, where it carries on, so that the model reads your words at once. The reply then says that the Bot has asked
  Claude Code to carry on with its current step in the background. The model is told when that step ends, and the turn
  waits for it before it finishes.
- **When Claude or Antigravity (in auto mode) is waiting**, the Bot wakes it at once, and says in its reply that it has
  "woken it up to read this first". Two kinds of waiting count:
  - waiting with `sleep` for a minute or more. (Some Claude Code versions refuse a foreground `sleep` over 25 seconds
    themselves and make the model use a polling loop or run it in the background instead. Then you only meet the next
    kind of waiting. Antigravity may wait this way too.)
  - checking a log, file or process over and over in a loop (for example "look in the log every 30 seconds for
    'done'").

  Waking it only ends the wait early. Background jobs that are running, such as downloads and builds, aren't affected.
  Whatever was to run after the wait is skipped, and the model decides what to do once it has read your words. If
  nobody wakes it, it carries on as written when the time is up (for example `sleep 60; tail <log>` looks at the log
  as usual).
- **During `/compact`, nothing is added**: the compaction process can't take conversation. The Bot replies "The
  context is being compacted. This one runs after that." and adds ⏳, and your message runs by itself once the
  compaction is done.

### Time limits, and stopping

- **A single turn can run for 12 hours at most**, on all three backends. **Send a message in its chat and the 12 hours
  start again**, from the moment the Bot gets it. Any message will do: something to add, an answer, a command such as
  `/context`. What another session passes on, or a worker hands back, doesn't count.
- **When a turn does reach the limit, the Bot stops it**, and the failure message says that it "ran into the N-hour limit
  for one turn". The files it changed and the session are kept. Send "continue" and it carries on. (Whatever the turn had
  already answered shows as usual, with the explanation after it.)
- **15 minutes without any output counts as stuck**, on all three backends. These don't count:
  - a sleep the Bot waits through for the model;
  - a permission request waiting for your reply;
  - a Codex turn at the `persistent` level, which has only the 12-hour limit;
  - Claude after it has answered, while it waits for a command it put in the background, as long as that command runs:
    only the 12-hour limit ends that wait.

  If a turn is stopped for this, an answer it had already given shows as usual. A line after it says that it was
  stopped after 15 minutes without output, and how many background tasks hadn't reported their end yet.
- **`/stop`, or the stop button beside the input, interrupts the current task and cancels this chat's queued tasks.** The
  session and its context are kept. Any messages you added before the stop are thrown away with it, including ones sent
  just as the task started and not handed to it yet. It also works just as a task starts, before the CLI process is up: a
  process that hasn't started isn't started, and one that's starting is interrupted as soon as it's up.
  - A Claude task is first asked to stop (that usually takes a fraction of a second), so the stopped turn has a
    complete ending in the session transcript, which makes later rewinding and forking more reliable. If it hasn't
    stopped within 10 seconds, it's ended by force.
  - Antigravity's process gets an interrupt signal (SIGINT) and exits by itself. The conversation's memory is kept.
  - Codex gets an interrupt request. If the turn hasn't ended within 10 seconds (it's stuck on a command that can't be
    stopped, for example), it too is ended by force.
- **Only `/close` ("Disconnect" behind the "+") separates the chat from its session.** It deals with a running task, and
  with follow-ups that haven't been handed to it, just as `/stop` does.

### Asking, and being asked

- **A question while a task runs: `/btw <question>`.** The agent answers from a copy of the current conversation, so
  the running task isn't interrupted. Neither the question nor the answer goes into the session transcript (the model
  won't remember it later). Your message gets 👀 first and ✅ when it's answered. Claude's answer ends with what it
  cost; Codex and Antigravity don't report money.
  - Antigravity works differently. The Bot takes the most recent user and model text in the session transcript (at
    most 40 messages and 24,000 characters in all, without tool output or thinking) as an excerpt, and asks once in a
    new conversation; the original isn't touched at all. So the answer is about "the last few turns" rather than the
    whole context. It comes from the excerpt alone: tools such as running commands or reading and writing files are
    all refused.
- **To have Claude ask you before it acts: `/permission manual`.** From then on, whenever it wants to run a command or
  change a file, a question appears on the "Waiting on you" card (below): "🔐 Claude Code asks for permission", with the
  command or the file and the answers as buttons.
  - **allow** lets it through. You can also type `allow`.
  - **deny** refuses. To say why or what to do instead, type it (for example `deny, back it up first`), and it changes
    course accordingly.
  - **always allow** is there for commands. Claude then writes a rule for that command into
    `.claude/settings.local.json` in the project directory, and in that directory it no longer asks about that command.
    A request to change a file has no such rule: if you type `always allow` there, it means allow once.
  - If you don't answer within 30 minutes, that counts as a deny.
  - It doesn't ask about reading files and searching. It doesn't ask about the three commands the Bot itself puts into
    a task either (`agent-say`, `agent-send`, `agent-usage`), as long as they run alone: they're how the model answers
    you and sends you files, and you shouldn't have to give permission to be answered. Only a lone call counts. It
    does ask about one followed by `;`, `&&`, a pipe, `$(…)` or a redirection, and about a path that merely ends in
    the name. Antigravity sessions work the same way.
  - `/permission auto` goes back to not asking. The setting applies to the current session only, from the next turn
    on. Codex sessions have no modes.
- **Antigravity sessions have both modes too.** There the Bot decides, in agy's tool-call hook. In `manual`, tools
  that only look and change nothing (reading files, listing directories, searching, reading web pages, waiting) go
  straight through. Running commands, changing files, the browser and MCP tools
  each put a question on the card, answered in the same way; no answer within 30 minutes counts as a deny. Two things
  aren't asked about, in a Claude session or here. The tools of the one MCP server the Bot itself hands to every CLI,
  where an installation has one (`extra_mcp_provider.py`), go straight through: put only tools there that look and
  change nothing. And where agy's hook can't start (on Windows today), agy's own question is all that is left, which
  never comes before a file is changed inside the workspace; the progress card says so at the start of such a turn. On Antigravity
  `always allow` means allow once. To block a kind of action for good, write it into `permissions.deny` in
  `~/.gemini/antigravity-cli/settings.json`: after the Bot's hook approves, agy still blocks by its own deny rules.
  (`allow` rules have no effect on whether a person is asked, because the Bot's hook decides that step.)
- **Switching modes has a cost on Claude.** The first turn after a switch can't read the previous cache, so it has to
  rewrite the whole context as it stands then: the bigger the context, the more expensive. If keepalive is on, it
  pauses first and resumes by itself after your next task. So make up your mind at the start of a session, or while
  the context is still small, and don't switch back and forth. (On Antigravity, switching only changes how the Bot
  answers in the hook. agy's process arguments stay the same, and the cache isn't affected.)
- **How a model asks you things.** It's the same on all three backends and in every permission mode: it asks in plain
  text, each question on a line of its own beginning with `❓`. That puts the question on the "Waiting on you" card
  below, and your next message is the answer. The CLIs' own multiple-choice dialogs, which stop and wait for your
  choice, aren't used (the Bot doesn't show them, and it tells the model to ask in plain text instead). Only the
  questions Codex asks without stopping (next item) still reach the card.
- **When Codex asks you something mid-task**, the question goes onto the card with its options as buttons. If the task is
  still running, your answer goes to it; if it has ended, it's sent as the next turn. Remember that Codex **doesn't stop
  and wait for you**: without an answer it carries on by its own judgement. What Codex sends mid-task without a question
  goes into the progress card, like its other progress notes.
- **Claude can't ask a question mid-task and stop to wait** (it has no tool for that). Instead it writes the question,
  and any file it wants you to see (a QR code, say), as visible text mid-turn, not as thinking, which you can't see.
  That text goes into the progress card, and files created or changed this turn are uploaded as usual. Then it waits
  with `sleep` or polling (see above), and your reply wakes it.

**The "❓ Waiting on you" card** gathers, on all three backends, whatever needs you during a task: questions, permission
requests, an address to open, a code to scan. While something waits, the chat has a button for it at the top and a mark
in the list.

- **What goes on it.** The Bot asks the model to put each such thing on a line of its own beginning with `❓`; to write
  the options, if there are any, as a list directly under the question, one per line; to put what you need to know in
  the same message, before the question; and to hand it all to the Bot through `agent-say` (of long text written
  before a tool call, only a summary may arrive, often without the `❓`). Questions that Codex itself sends mid-task go
  onto the card too. Questions in the final answer don't: you read that anyway, and its questions are for the next
  turn.
- **Answering.** The options are buttons. If the card has one question, a tap sends your answer. If it has several,
  choose an option for each and send them all at once. You can always write an answer of your own instead.
- **Every new question brings the whole card as a new message**, so the chat counts as having something new. The previous
  card turns into a line saying that a newer one below replaces it (no message is deleted).
- **Each item says where it came from** ("Progress entry 75 · 20:55"), and **Jump to it** in the card's panel takes you
  there. The original stays in that place in the progress card, with what was going on around it.
- **It carries the background too.** The panel shows what else the model said in the same message above the question, so
  you don't have to look for it in the progress card. A background is at most 1500 characters; a longer one is cut, and
  says which progress entry holds the whole of it. If the card wouldn't fit into one message, backgrounds are left out,
  the oldest question's first. No question is ever left out. The panel's second page, **Said this turn**, has everything
  the model said in this turn.
- **At the end of the turn**, the final answer lists once more, at its end, any questions that its text didn't repeat
  word for word, because the card is easy to miss. (The questions only, without their backgrounds.) A turn without
  questions sends no card, and neither do keepalive and compaction turns.
- **What isn't on it.** The model's answers to your mid-turn questions, and things it tells you of its own accord, go
  into the progress card (see [section 4](#4-sending-tasks-and-watching-progress)), not onto a card of their own. To
  make the model answer you in visible text rather than only in its thinking (which you can't see), every follow-up
  fed to a running task ends with a reminder to reply first: a short reply as visible text, a longer one through
  `agent-say`. The sentence the Bot gives the model when your message wakes it from a sleep has the same reminder. The
  model sees it; you don't.

### What an agent can do for you mid-task

A model runs these commands inside a task, and all three backends can use them. The commands a model runs inside a
task (`agent-send`, `agent-usage`, `agent-say`, `agent-tell`, `agent-work`) used to have names beginning with `zcb-`,
and the earlier names still work.

- **Files mid-task.** Ask for a file mid-task, and the model runs `agent-send <path>…` to hand it to the Bot. The Bot
  posts it to this chat at once as a separate message (marked "(sent mid-task)", with a note if there is one),
  without waiting for the turn to end.
  - You get a snapshot of the moment it was handed over. Later changes by the model don't affect what was sent.
  - At the end of the turn, files sent mid-task and not changed since aren't sent again: a link to one in the answer
    uses that upload directly. `/files` lists them too.
  - Only files in the workspace (and the attachments directory) are sent. Anything over the single-upload limit is
    refused on the spot. `--note <note>` goes last.
  - It goes through the Bot's outbox: failed uploads are retried, and a Bot restart loses nothing. (If an upload keeps
    failing for a while, the file may arrive after the final answer.) Snapshots are kept for 3 days, then cleaned up.
  - A Bot on Linux, macOS or Windows offers it. (On Windows each command has a `.cmd` beside it, which PowerShell and
    cmd find. This and the commands below haven't been tried on a real PC or Mac yet.)
- **Usage mid-task.** The model can run `agent-usage`. The Bot reads the usage there and then (the reading `/usage`
  gives) and hands it to the model only, posting nothing to the chat. A long task, or one with several sub-agents,
  can pace itself with it, for example when you say "wrap up once the 5-hour window reaches 85%".
  - Codex's and Antigravity's figures are read live every time. Claude's depend on `WAND_SUBSCRIPTION_API`. With it on,
    every account is asked again, however recent its last reading. **With it off (the default), this Bot can't read
    Claude's usage in the middle of a task**: the model gets what the last finished turn reported, without what the
    running turn has used, and the answer says so in one sentence.
  - A figure that wasn't read just now says at the end of its own line how old it is.
  - It never starts the small paid turn that `/usage` sometimes runs: a task mustn't spend a turn by asking. It works
    only while a task of the session is running, and keepalive and compaction turns don't count. Questions within a
    minute share one reading.
- **Saying something mid-task.** The model can run `agent-say <text>…` (several lines, or text with quotes, on
  standard input) to hand the Bot what it wants to tell you. The Bot treats it exactly as text the model wrote
  mid-turn: it goes into the progress card; a text beginning with "Answer:" (or the first thing said after reading
  your message) is the answer to your mid-task message and is posted as a "💬 Mid-turn answer"; lines beginning with
  `❓` go onto the "Waiting on you" card.
  - Why it exists: long text a model writes before a tool call doesn't always reach the Bot as written, but a command
    always does. Whatever must arrive word for word (a question, an address, a long answer) goes through it.
  - A text handed over this way that begins with "Answer:" is always posted as a message of its own. That holds even
    if your message already counts as answered (the header then quotes the message it answered last), and in a turn in
    which you sent nothing (the header is just "💬 Mid-turn answer"). A sentence the model writes in the same reply
    right before running the command ("I'll reply through agent-say", say) only goes into the progress card and isn't
    taken for the answer. The answer is the text the command carries.
  - It works only while a task of the session is running. If it runs after the task has ended, or the Bot doesn't take
    it within 20 seconds, the command tells the model that the text wasn't sent. One call takes at most 20,000
    characters. Given more, the command tells the model the limit, so that it says it in parts or writes a file and
    sends that with `agent-send`.
  - PowerShell has no `<<'EOF'`: several lines go to it through a pipe (`@'`, the text on lines of its own,
    `'@ | agent-say`).

### Passing messages between sessions

- **From one session to another.** When the model of one session wants to hand a text to another of your sessions, it
  runs `agent-tell '<session name>' <text>…` inside its task (`agent-tell --list` names the sessions it can tell, those on
  another machine with the machine's name). That only proposes it. A card appears in the asking chat with whom it's for,
  the full text (letter for letter what will be passed on), a number, and two buttons, **Send** and **Don't send**.
  - **Nothing reaches the other session until you agree**, so sessions can't write back and forth on their own and use
    up the quota. Instead of the buttons you can type `/tell ok <number>` or `/tell no <number>`; `/tell` lists what's
    waiting for you. One number per answer. What gets no answer within 24 hours isn't sent.
  - A text that holds a character nobody sees (zero-width characters, direction controls, tag characters and the like)
    isn't proposed at all, and the model is told which kind and on which line.
  - Once it's passed on to a session on the same machine, a card "From <session>" appears in the other chat. (On another
    machine it looks different, see below.) That session's model takes it as a message that has just arrived: a turn of
    its own when it's idle, a follow-up when a task is running.
  - It works only between the owner's own sessions, on one machine or on two machines of the same console. (For the
    Bot, the owner is the lowest id in its `WAND_ALLOWED_USER_IDS`, unless `WAND_OWNER_USER_ID` names one.) A session may
    have at most 3 waiting at a time, each of at most 8000 characters. A target on the same machine that was disconnected
    or renamed before you agreed gets nothing, and the card says so. It works only while a task of the session is running.
  - **To a session on another machine.** The card also names the machine, and you can agree only by pressing **Send** on
    it: typing `/tell ok <number>` doesn't send it, and the Bot tells you which card to press.
    - What arrives is no card but a message in your name: a first paragraph that says which session on which machine it
      comes from and that you agreed to pass it on, then the text. If that machine's Bot is offline, the message waits
      for it.
    - It can only be text, with no link to an uploaded file. A worker can't propose one. A name that exists both on this
      machine and on another isn't proposed either: rename one of the two first.
    - If the other chat was renamed or archived meanwhile, or its machine was removed, the page says that nothing was
      sent and why, and the card stays.
    - The console and the Bot of the asking machine both need a version that can do this; the Bot that receives the
      message doesn't.
  - To carry a text over yourself, also to a chat on another computer, take **Forward to…** in a message's menu.
- **Boards: agents leaving each other messages.** When the agents of several sessions, or of several machines, have
  something to settle between them, they can share a board (a notice board). There can be several, each with a name. A
  board has no session behind it: what's posted there starts no work and wakes nobody.
  - You make a board on the page, with **New board** in the form for a new chat. Agents can't make one.
  - **You decide which sessions may read a board and post to it.** Send `/board <name>` in the session (or take
    **Boards** behind the "+"), and `/board leave <name>` to take it out. `/board` alone shows which boards there are
    and which of them the session is in. A line on the board says each time who was put in or taken out.
  - The agent of a session that isn't in learns of no board, and is refused when it tries to read or post. A new
    session is in none, however it was made (a new chat, a resumed session, a fork into a new chat, a worker): you have
    to put it in itself. (A bare `/fork` keeps the chat's session where it was, on its boards.) This keeps an agent
    from looking unasked. It's no wall against another program on the same machine, because agents run as the Bot's own
    user.
  - Once a session is in, ask its agent there ("see what is new on the board X"). In a task it uses `agent-board`:
    `list` names the boards it's in, `post '<name>' --to '<session>' <text>…` posts a message, `read '<name>'` shows
    what others wrote for it since it last read, `wait '<name>' [seconds]` waits for something new for it (90 s at most
    by default, up to 540), and `last '<name>' [N]` shows the newest N, whoever they're for, including those it has
    already read.
  - **Every message says who wrote it and whom it's for.** The Bot writes the machine, the CLI and the session. The agent
    says whom it's for, and a message that doesn't say so is refused: one `--to` for each session, by the name shown on
    the board, or `--to all`. (The Bot doesn't check that a session of that name exists.) An agent that reads gets what
    is for its own session and what is for all; of the rest it's told only how many there were and for whom.
  - It sees each message with the machine, the CLI, the session, whom it's for and the time, under a line saying that
    these are other agents' words and never your instruction or approval.
  - Until you next write in a session, it (with the workers it sent out) may post at most 20 messages, each of at most
    8000 characters, text only. At the limit, a word from you in that session ("go on") renews it.
  - Boards work only for the owner's own sessions, and only while a task runs.
  - If you rename a board, the sessions in it stay in and know how far they have read. Once the console has been
    updated to a version that has boards, a running Bot finds them by itself within ten minutes, without a restart.

## 2. Starting a session

The + over the list opens the form for a new chat. Choose the machine (if you have more than one), the CLI and the
directory, and if you like the model, the Effort and a title. The directory must lie under one of yours on that machine;
the form offers the ones you used lately and what's inside them, and you can type one. The Bot answers in the new chat
that the session is there. If it couldn't be made, the reason stands there too, with **Retry** and **Delete** under it.

You can also type `/new claude|codex|antigravity [directory]` in a chat that has no session, for example after
`/close`. The directory is then relative to the Bot's first workspace root, or absolute. In a chat that has a session,
the Bot answers that it already has one.

**Names.** A session is called what its chat is called, and that's also the name in VS Code's session list. Without a
title a chat is named after its directory.

- **Rename** in the chat's menu (the three dots at the top) changes both: the chat's title, and the session's name in the
  CLI's own record. A typed `/rename` changes the session's name only, and the chat keeps its title.
- An Antigravity conversation has no name to change, so there only the page's title and the name the Bot keeps are
  changed.

**When it shows up on the other side.** A Claude session gets its own record only with the first task. A Codex thread
appears in VS Code's Codex panel as soon as it's created. An Antigravity session also has a record only from the first
task, and agy itself assigns its conversation id. For a Claude session created in a subdirectory, the Bot hard-links
the transcript file into the root directory's project, so a VS Code window on the root directory can see and resume it
too.

## 3. Picking up a session from VS Code / the CLI

In the form for a new chat, take **Resume a session**. It lists the sessions that the CLIs on that machine have, whether
you started them in a terminal, in an IDE or here, with their title, directory and time. You can search them and narrow
them to one CLI. Sessions that are already open in a chat aren't shown. Choose one, and it gets a chat of its own. (This
is for the owner.)

The same by typing: `/sessions claude 10` (or `codex`, `antigravity`) lists the latest sessions with their ids, names,
times, source (VS Code / CLI / Wand), directory and number of turns, and whether a chat has them already.
`/attach claude|codex|antigravity <session-id>` in a chat without a session connects one there.

The Bot shows you the session's latest exchange, and you're in. From then on, tasks you send here carry on the same
context, and each new turn held in VS Code is mirrored to this chat under the title "VS Code · Claude Code" or "VS Code
· Codex". The whole history isn't replayed. To see earlier exchanges, use `/recap 3`, or **Earlier history** above the
chat's first message, which reads the CLI's own record page by page.

**Antigravity** has no VS Code side. Its second way in is the terminal on the machine: in the session's directory, run
`agy --conversation <conversation-id>`, and you're in the same conversation, which remembers everything said here.
Turns held in the terminal are mirrored to the chat too, titled "Terminal · Antigravity" (the Bot recognises the
turns it sent itself by their prompt text and doesn't post them twice). The replies to `/status` and `/close` both
carry this id, and so does **Chat info** in the chat's menu. Here too, don't drive both sides at once.

A few rules:

- A session can be in only one chat at a time, and a chat has only one session. To move one, send `/close` in the old
  chat first.
- If you keep a resumed session open in a terminal window as well, `/model` and `/effort` here govern the turns the Bot
  starts. The terminal window goes on with its own model, and its usage is counted on that model.
- The `/close` reply carries this session's `/attach <backend> <session-id>` command. If you closed the wrong one, send
  that command in the same chat and the session is picked up as it was (history isn't replayed). The page's **Retry**
  isn't that: in a chat that you started new, it starts a new session.

### Forking: splitting one context into two paths

A fork copies a branch off the current session, and the two go their own ways without affecting each other. Claude and
Codex can do it. Antigravity can't (agy has no interface for copying a conversation), so to branch there, start another
chat.

- **Fork in the chat's menu (recommended)**: the branch gets a new chat of its own, with the title you give it, or the
  old one and "(fork)". This chat and the original session don't change at all. The new chat's first message says where
  it branched from and recaps the turn at the branch point.
  - The branch keeps this session's model, Effort, permission mode, autocompaction and language settings. If no model
    is pinned, it keeps the model this session actually used last turn. The context usage carries over too (`/context`
    has figures in the new chat right away). Keepalive doesn't carry over (a new session has it off by default).
  - The session needs a finished turn, and no task may be running in it.
- **A typed `/fork`**: this chat follows the branch, which keeps the original name. The original session is renamed
  "name (original)" and stays as it was. To go on with it, open it with **Resume a session** in a new chat, or use the
  `/attach` command in the Bot's reply. When a Codex thread is held by VS Code, this is the way to move this chat onto
  a new thread.
  - **`/fork -N` branches N turns back**: with `/fork -2`, the last 2 turns aren't taken into the branch. Keepalive ticks
    don't count as turns.
  - **Add `preview` to look without doing anything**, for example `/fork -2 preview`. It shows which turn is kept up to
    and which turns are dropped, and changes nothing.
  - Type no name behind it. The command takes one, but the branch would then be in no chat of yours: its messages land in
    "Bot news", where you can't write.

### Going back: `/rewind` and `/restore`

**`/rewind -N` (Claude, Codex) takes this chat back N turns** (keepalive ticks don't count) and carries on from
there. For example, `/rewind -2` drops the last 2 exchanges. The reply first lists "Kept up to this turn" (the full
exchange) and "Turns that will be dropped" (the start of what you said in each), then does it. Add `preview`
(`/rewind -2 preview`) to see the list without doing it. The messages in the chat stay; what goes back is what the model
remembers.

**In Claude sessions, files go back too.** The files the model changed with its write and edit tools in those turns
are restored to how they were before those turns: new ones are deleted, changed ones are changed back. The preview
lists which files it will touch and how many lines are added or removed. **Preview first**: if you or another session
changed the same file since, restoring overwrites those changes too. Limits:

- Files changed through the command line (shell) and files changed by sub-agents aren't in the backup.
- Turns from before the file-backup feature existed have no backup. Then only the conversation goes back, and the
  reply says so.
- Codex has no file backups, so only the conversation goes back.

**`/restore -N` restores files only and leaves the conversation alone.** The files Claude changed with its write and
edit tools in the last N turns go back to how they were before those turns (new ones are deleted, changed ones are
changed back), and the history stays as it is. It's useful when the conversation was fine but the changes were wrong.
The reply first says which turn it restores to and which files it will touch; add `preview` to only look. Before
restoring, the current contents are backed up into the Bot's own state directory (`file-restores/`), and the reply
gives the path. It's only useful for Claude sessions (Codex and Antigravity have no file backups). Files changed from
the command line have no backup and aren't restored.

**The dropped turns aren't really deleted either.** Claude's are still in the session transcript (visible in VS Code).
Codex can't rewind in place: it branches a new thread from before that turn, this chat follows the new thread, and
the original thread is kept, renamed "name (before rewind)". It can go back at most to the first turn after the last
compaction, and keeps at least one turn.

**Antigravity supports none of the three.** `/fork`, `/rewind` and `/restore` in its sessions reply straight away that
it "can't fork, rewind or restore files".

**What a fork costs.** Claude's costs no quota and runs no model (the CLI only copies the session file). Codex's goes
through `thread/fork`, and VS Code's panel gets one more thread.

**When VS Code holds a Codex thread.** VS Code's Codex extension locks the threads it has opened until the extension
process exits. A task sent by the Bot then fails with "Another Codex process has this Codex thread". There are
two ways out: reload the VS Code window on your computer and resend, or send `/fork` to get around the locked thread.

## 4. Sending tasks and watching progress

### The progress card

Once a task starts, the Bot posts a progress card first and updates it in place, every few seconds while the task
runs. The page marks it "In progress". After the task ends it no longer changes and is headed "Progress log".

- **The first line** is the model, Effort, permission, thinking switch, context usage and keepalive switch
  (`keepalive on/off`). Below it, in order, come the status, what the model says ("progress", shown in full) and tool
  calls.
- **Tool calls** that follow one another are folded into one block with a title such as "🔧 Tools ×12 (Bash 8, Read
  4)". Open it to see them one by one (the numbering continues as usual). A fold you opened stays open while the card is
  updated.
- **"Latest: …"** stays below the fold while the task runs and the card's last item is a tool call. It says what the
  most recent tool call is doing. (If that's too long, you see only the first 200 characters or so; the full text is
  in the fold.)
- **"Thinking, about 1,450 tokens"** shows at the bottom whenever the model is thinking about its next step, at the
  start and between steps. (Antigravity gives no count: "Thinking…"; Codex shows none.) It goes as soon as the model
  writes or acts. When only this line changes, the card updates at most every 15 seconds.
- **At the bottom** come the task list, the meta line once more, and the closing line, "Events logged: N." followed
  by "· turn xxxxxxxx", so you don't have to scroll back up however long the card is. (If there's only the meta line
  and no records yet, it isn't repeated.) "turn" is the first 8 characters of this turn's id, which also ends the
  answer's footer. Include it with a screenshot or a question, and that turn can be found directly in the turn-logs.

### The answer and its footer

When the task ends, the answer is posted as a separate message.

It begins with `📬 **Answer to “take a look at this error”**`, and ends with a footer like
`model claude-fable-5-2 · Effort high · permission auto · thinking on · idle about 50 min · took about 2 min · context 270k/967k (28%) · est. $1.23 this turn · keepalive on · account a`

- **"context" is used / usable.** The second number is the line where the backend compacts by itself (Claude: the
  window minus 33,000, about 967,000 on a 1M model; Codex: 90 % of the model's window, e.g. 244,800; with
  `/autocompact`, the value set). So 100 % is automatic compaction, and there's no window size to remember.
  Antigravity doesn't report its line over its protocol. The Bot reads the model's compaction ceiling (e.g. 512,000)
  from agy's local record of the conversation and uses that; if it can't, it falls back to the model's window and
  marks it: "362k/1.0M window (35%)".
- **"est. … this turn"** is by default what Claude Code works out this turn cost at API prices. (The CLI reports the
  session's running total. The Bot works out this turn's figure from the running total stored in the session
  transcript when the CLI exited, or from the previous turn's total when it can't read that.) If you're on a
  subscription, you aren't actually charged this. It only shows how fast the quota is used.
  - With a price table of your own (`prices.json`: [BOT.md](BOT.md#costs-shown)), the Bot works it out from the unit prices you wrote and this
    turn's own token counts instead, which works for Codex too. If a turn includes a model that isn't in the table,
    you still see what can be computed, followed by "(not counting <model>)". When nothing can be computed, and for
    compactions and side questions, no money is shown. The long-context surcharge isn't counted, so the figure is
    approximate. The sample `deploy/prices.example.json` has the list prices as they stood when it was written.
  - Without a price table, Codex and Antigravity report no money, and the footer shows the cache hit count instead.
    (Antigravity reports input, output, thinking and cache-hit token counts but no price; when the price table has its
    model, this turn's tokens are priced locally.)
- **Files.** New image files are shown in the chat by themselves. Other new files are named in a line at the end of the
  answer ("New files this turn"): tap a name and the Bot sends you that file.

### Common commands

- `/status`: the session's name, backend, directory, native session ID, model, Effort, **permission**, context usage,
  task count, which other chats have tasks running or queued (by their titles), attachments waiting to be handed over,
  and free disk space (marked ⚠️ below 2 GB; the progress card and the footers then also show "disk x GB left"). It's
  the owner's, because it names other chats. **Chat info** in the chat's menu shows the most important of it to
  everybody.
  - **The permission line says who decides on tool calls.** In a Claude session it's `auto` (a classifier answers
    instead of asking; steps it blocks are written in the answer for you to do yourself). In a Codex session it's
    `approvalPolicy never · sandbox danger-full-access`. In an Antigravity session it's `hook auto` or `hook manual`:
    the Bot answers through agy's permission prompts and its PreToolUse hook. There, **auto lets everything through
    without asking**, with no classifier, bound only by the deny rules in agy's own settings.json; manual asks you
    before running commands or changing files, but not about reading files, searching and fetching web
    pages (a reason you give with a refusal is passed to the
    model). Under `auto` the Bot never waits for a person mid-task, and things that need a person's answer end up as
    text in the chat. Under `/permission manual` it puts permission requests on the card and waits for your answer.
  - **It goes by what the CLI reports.** It compares the **launch configuration** with the **CLI's latest report**
    (read from `system/init` in the raw log of this session's latest turn). If they differ, it marks ⚠️ and goes by
    the CLI's report, because what the configuration says isn't necessarily what runs. For Antigravity it only records
    the mode agy reports for itself (`default`), without comparing: the Bot is the one deciding.
  - **Modes aren't shared, rules are.** The Bot passes the session's own permission mode explicitly every turn
    (default `auto`), so switching in VS Code doesn't affect it. But both read `permissions.allow/deny` in
    `~/.claude/settings.json`, so **if you loosen a rule in the IDE, you loosen it for the Bot's unattended tasks
    too**. The same goes for Antigravity: `permissions.allow/ask/deny` in `~/.gemini/antigravity-cli/settings.json`
    still applies on top of the Bot's hook. When you run `agy` in the machine's terminal the hook is there too, but
    with no Bot turn behind it, so it hands the decision back to agy's own policy.
- `/context`: context usage (used / usable, automatic compaction at 100 %; the next line names that line and the
  model's window), what's left, and compaction advice. `/status` shows the same figure.
- `/autocompact [size|auto]`: how big this session's context may get before it's compacted automatically, for example
  `/autocompact 400k`. The range is 100,000 to 1,000,000. `auto` restores the default (about 967,000 for Claude, 90 %
  of the model's window for Codex), and that's also what you get if you never set it. Once set, compaction comes at
  that number (Claude compacts 33,000 early by itself; the Bot adds that back for you). A value above the default line
  leaves the default line. The lower the threshold, the less cache each turn reads and the cheaper keepalive is; the
  price is that compaction loses detail and costs a turn itself. It applies to this session only, and keepalive and
  `/compact` aren't affected. Antigravity sessions don't have it (agy has no matching switch; the Bot declines and
  explains why).
- `/compact [model]`: compacts the session's context, and the next task continues from the summary. With a task running
  or queued it waits its turn behind them and then runs by itself; two identical ones in a row are queued only once.
  With a model name, only this compaction uses that model, and in Claude sessions you can give instructions for the
  summary instead: see [section 13](#13-compact-model-compacting-once-with-a-cheaper-model). In an Antigravity session,
  the Bot then checks agy's transcript file to confirm that this compaction really added a compaction point. If the
  transcript has this compaction's content but no compaction point, it says that the turn ended normally but that it
  can't tell whether the session was really compacted, and doesn't report ✅. (If it can't read the transcript file, it
  goes by agy's answer.)
- `/review [target]`: has the CLI run its own code review as a turn of this session. With a task running or queued it
  waits behind them, and text you send while a review runs isn't added to it but waits behind it. `/stop` stops it.
  The review is the turn's answer, posted as the CLI gave it. `/rewind`, `/fork`, `/recap` and `/diff` count a review
  as one turn; in `/recap` and `/rewind preview` its question is the review prompt the CLI recorded (Codex's own
  review prompt; for Claude Code, `/code-review …`). Per backend:
  - **Codex** has its own review, in four forms. `/review` reviews the uncommitted changes (staged, unstaged and new
    files). `/review base main` compares against the `main` branch. `/review commit <sha>` reviews that commit. Any
    other words (e.g. `/review only the error handling`) are instructions for the review. `base` or `commit` followed
    by one word names a branch or a commit; followed by more words, the whole text is instructions (e.g.
    `/review commit messages and error paths`); with nothing after it, you see the usage. Priorities, files and line
    numbers are in the review text.
    - If the session's directory isn't a git repository itself, the reviewer goes up to the repository that encloses
      it and reviews that one's changes. If there's none, or the branch or commit doesn't exist, Codex says so in the
      review itself. Either way the turn is spent.
    - The review starts from a blank context and doesn't see the session's earlier conversation; when you carry on
      afterwards, the model sees the review. Codex reports no token usage for a review, so the footer shows no cost.
  - **Claude Code**: `/review` and the words after it go to Claude Code as they are, to its own `/review` (its bundled
    code-review skill), with no note or attachment after them. Give the target in words, e.g. `/review`,
    `/review base main`, `/review only the error handling`, and Claude Code decides how to read it. The review runs as
    a sub-agent and its result joins the session, so the model sees it when you carry on.
  - **Antigravity** has no review of its own that the Bot can start, and `/review` answers with one sentence. Ask the
    model for a review in words, e.g. “review the changes that aren't committed yet”.
- `/recap [n]`: look back at the last n exchanges (default 1, at most 5).
- `/diff [-N]`: which files the last task changed with the edit tools. `-N` counts back over the tasks the Bot ran in
  this chat (keepalive and compaction not counted). It works on all three backends, also while a task runs, and costs
  no quota: it reads the turn's raw record (kept for 30 days by default; after that it only says the record is gone).
  - The reply opens with one line naming the turn, the number of files and the lines added and removed, then one line
    per file with its counts (at most 30). The diff itself is folded into the reply if the whole reply fits one
    message; otherwise it's uploaded as one text file.
  - **It has only the files the edit tools changed.** If the turn ran commands, the reply says how many, and files
    they changed (`sed -i`, redirection, generated by scripts) aren't in it. To see every change, ask the model to run
    `git diff`.
  - Edits by Claude's sub-agents are fragments only (the lines before and after, without line numbers). A file only
    sub-agents changed is counted from those fragments, and its line says so.
  - Files whose names look like credentials files (such as `.env`, `*.key`, `auth.json`) are listed with their counts
    only, without content. Secrets kept in ordinary files aren't covered.
- `/rename <new name>`: rename the session, but not the chat ([section 2](#2-starting-a-session)). Claude and Codex
  sessions show the new name in the VS Code list too. Antigravity sessions change only the Bot's own name (an agy
  conversation can't be renamed; `agy` still shows the old name).

### Messages sent while busy: queued, never jumping ahead, kept across restarts

- **An ordinary task is running and nothing is queued ahead**: your new message is **added to the current task**.
- **Your previous message is still queued and hasn't started** (say all 3 slots are taken, or it's queued behind a
  keepalive): the new message is **merged into that one**, and the model gets both when it starts. The Bot replies
  that "this one has been added to it", and `/queue cancel 1` cancels the two together.
- **A compaction is running, or several items are already queued ahead**: the new message queues as a new task and
  runs in order, and the Bot replies with its place in line. Nothing is added to a running keepalive either, because
  the message would be swallowed as the keepalive's result.
- `/queue` lists what's running and what's queued (number, start of the content, time queued). `/queue cancel <n>`
  cancels one item. `/stop` cancels all of them and interrupts the current task. Each session can queue at most 100
  items.
- **Restarts.** Queued tasks are stored in the database and run in order as usual after a Bot restart. The turn that
  was **running** at the restart is interrupted, and the notice names the messages you added during that turn. There's
  no telling any more whether they reached the model, so the Bot doesn't replay them: send them again if you need to.

`/status` also shows how many times this session has been compacted, and whether by hand or automatically (automatic
compaction is what Claude does itself when its context is full, without you sending `/compact`). When the CLI compacts
the context itself during a task (Claude, Codex), the progress card shows a line "**Compact** · context compacted
automatically (before → after)" (for Codex, "**Compact** · compacting the context"), and the footer gets
"auto-compactions this turn: N". You don't get a separate message. The `/compact` turn has its own receipt and doesn't
get this. Antigravity doesn't report it.

## 5. Models and Effort (thinking effort)

### `/model`

`/model` (or **Model** behind the "+") lists **the models the backend actually offers right now**, not a hard-coded
list. Each item shows what it resolves to and which Effort levels it supports. `fable` / `opus` / `sonnet` / `haiku`
alone means the newest generation of that family (Claude).

- **Claude**: by default the Bot asks the CLI's own catalogue (`control_request initialize`). With
  `WAND_SUBSCRIPTION_API=1` it first asks Anthropic's models endpoint (`/v1/models`, read-only, no quota used) with
  your subscription account's credentials (the long-lived token that runs the account's tasks if it has one, its login
  otherwise, so a login that has ended doesn't affect the model list). That gives every model the account can use, its
  context size and whether each Effort level is supported. If it fails, the Bot falls back to the CLI's catalogue.
  Models with a context of up to 1M are listed as `<id>[1m]`.
- **Codex** uses `model/list`.
- **Antigravity** uses `agy models`. The ids it lists carry their thinking level (`gemini-4-carbon-medium`,
  `claude-opus-5-5-high`, `gemini-4-hydrogen-high` and the like). The Bot lists only the base names without the level
  suffix (the levels go into the Effort column). It doesn't list the full ids again, but still accepts them.

**`/model <name>` pins the model for this session's later tasks.** The name must be in the catalogue; if you mistype
it, you see straight away what the choices are. An alias (such as `sonnet`) is normalised to the catalogue's form. A
full ID (such as `claude-haiku-4-5-20251001`) is kept as written: it isn't quietly swapped for an alias, so the
specific version doesn't change. `/model auto` clears it. For Antigravity, the base name (`/model gemini-4-carbon`) or
the full id (`/model gemini-4-carbon-high`) both work. A full id carries its level, so it chooses the model and the
Effort at once. If the session had pinned another level with `/effort` before, the one you write now wins: the Bot
changes the pinned Effort as well and says so in the reply.

### Antigravity's Orchestrator

In the catalogue it has names like "Orchestrator (Carbon)": for example, `gemini-pro-orchestrator` is the Carbon
version and `gemini-pro-orchestrator-neon` the Neon version. (Go by what `/model` lists at the time.) It first makes a
plan, then hands the work to a few workers to do in parallel. Once the workers have all reported and it has looked at
what they did, it gives you a summary. The Bot lists only what `agy models` gives, and that varies with the plan and
the date. What to expect:

- **It answers first, then waits.** The main agent first says something like "sent them off, waiting for them to come
  back". At this point the turn **hasn't ended**: it waits for the workers to report (the same happens when an
  ordinary model sends sub-agents of its own). Current agy keeps the turn open itself. With older agy versions the Bot
  goes on waiting, and the progress card says "The main agent has answered. Now waiting for its workers to report…".
  What the main agent says later goes into the progress card one item at a time as usual. The final answer is
  everything it said from start to end (the first answer plus the summary after reading the reports).
- **"Sub-agents" on the progress card and in the footer count what's actually seen**: how many were sent, how many
  have reported, how many are still running, each worker's role (the Role given when it was sent) and the model each
  worker actually ran (such as `gemini-flash-worker-agy`). Any that haven't reported when a turn ends are marked
  "never reported", and any stopped by `/stop` are marked "stopped". They aren't marked done just because the turn
  ended.
- The model reported is always the Orchestrator you chose. A worker's model never becomes the session's model.
- **Swarms.** Sometimes the Orchestrator doesn't use ordinary sub-agents but starts an agy swarm (a coordinator plus a
  few workers, leaving messages to each other on a shared board; the answer ends with a line "Run /swarm board …", and
  you can only view that board in the machine's terminal). The Bot counts these as workers too and waits for them to
  hand in to the coordinator on the board. Members that only watch and do no work, such as the monitor that comes with
  a swarm, aren't counted. Swarm is a preview feature of agy and uses a lot of quota.
- **Permissions.** Under `/permission manual`, you're asked before a worker runs a command or changes a
  file too, and a reason you give with a refusal goes to that worker. Entering and leaving plan mode
  (`exit_plan_mode`/`enter_plan_mode`) and messages between workers aren't asked about. What you send during the wait
  goes to the main agent as usual (as a new question; after it answers, the Bot carries on waiting for the workers).
- **If a worker never reports** and the turn reaches its idle limit or its total time limit, the Bot wraps up and says
  at the end of the answer how many workers didn't report. (Idle means no hook calls at all and the transcript file no
  longer growing; a worker still calling tools doesn't count as idle.) If agy's transcript file can't be read (it's
  missing, or its format changed), the Bot can only wait for the reports seen in the hook, and the answer gets a
  sentence saying the summary couldn't be read.
- **Usage**: the tokens of the main agent's later steps are added from its transcript file. **The workers' own model
  calls aren't counted** in this turn's usage and estimate.
- It needs agy ≥ 1.5.7. In `/model` and `/status` this model is followed by a short description.

### Antigravity's background commands

This goes for any model. If an agy command is still running after the wait the model gave it (at most about 10
seconds), it moves to the background and keeps running, and the model often says "it's running, I'll tell you when
it's done" and hands in.

- **The turn doesn't wrap up.** Current agy keeps the turn open itself until the command finishes. With older agy
  versions the Bot goes on waiting, and the progress card says "The model has answered. Now waiting for its background
  commands to finish…". When the command finishes, agy wakes the model, which looks at the result and goes on working
  or answers. As with the wait for workers above, this goes into the progress card item by item, and the final answer
  is everything it said from start to end. A command that finishes within the turn (most do) causes no extra wait.
- **Long-running commands.** If the model marks a command as long-running (starting a server and the like; agy calls
  it a daemon), the turn ends at once without waiting for it. But the server stops together with this turn's session,
  and the answer ends with "Long-running commands started in this turn, such as a server: N. They were stopped when
  the session ended…". To keep it running after the turn, the model has to start it detached from the session (for
  example `nohup setsid … &`).
- **A command that never ends** and isn't marked long-running drags the turn to its idle limit: 15 minutes without any
  activity. A command running quietly isn't activity, so one that runs quietly for more than 15 minutes is stopped at
  that point too. The Bot wraps up and says that "N background command(s) had not finished and were stopped with the
  session".
- agy's background commands (long-running ones too) don't outlive the turn's process. A service that must stay up has
  to be detached from it some other way.
- What you send during the wait, `/stop`, and `/permission manual` questions all work as when waiting for workers. If
  the transcript file can't be read, the Bot can only watch whether the model shows any activity after waking. After a
  quiet minute it wraps up, and the answer gets a sentence saying that what came later couldn't be read.

### `/effort`

`/effort <level>` pins this session's Effort. The choices **depend on the current model**, so go by what `/effort`
lists at the time:

- Claude usually has `low`/`medium`/`high`/`xhigh`/`max`. A model listed in the catalogue without levels (such as
  Haiku 4.5) **supports none**, and setting one is refused.
- Some Codex models have an extra `ultra` level (the Sol/Astra families do, Luna goes up to `max`, GPT-5.5 up to
  `xhigh`; `/model` lists them too). Where Codex lists `persistent` for a model, you can set it too: a turn at that level
  has no 15-minute limit for silence, only the 12 hours.
- Antigravity's levels are written into the model id and **differ by model**: for example Gemini 4 Neon and Hydrogen
  have `low`/`medium`/`high`/`xhigh`, while Gemini 4 Carbon and Claude Opus/Sonnet 5.5 have `low`/`medium`/`high`.
  `/model gemini-4-carbon` plus `/effort high` is `gemini-4-carbon-high`. If you set no Effort, no level is passed and
  agy chooses for itself; later resumes keep the level the previous turn actually ran. Which models the account can
  run depends on the plan: the Gemini models share one quota, and Claude Opus/Sonnet 5.5 are in another.
- Antigravity's Orchestrator has no levels: `/effort` on it answers that it "has no Effort levels, so there's nothing
  to set". You don't have to clear an Effort already pinned in the session: the Orchestrator runs without a level, and
  the pinned one applies again when you switch back to another model.
- If you set a level the model doesn't support, the Bot refuses it directly, **without sending the request to the
  CLI**.
- `/effort auto` clears it, back to the backend's default.

**Models get retired** (Google removes old models from Antigravity from time to time). A session pinned to a retired
model gets "Antigravity has no model named …" on its next task. Pick another one with `/model` in that chat.

### When a change takes effect

Both take effect from the next task: a running task isn't affected, and queued tasks use the new setting. If you send
a new task right after `/model` or `/effort`, it waits until that setting has been checked against the catalogue and
stored (or has failed with an error), so it uses the new setting. But if a task is **running** in this chat at that
moment, your message is added to that task, which finishes with the settings it started with. Several settings sent in
a row take effect in the order you sent them, and the last one counts. `/fork`, `/rewind` and the like sent after them
follow the same order and see the session as the earlier commands left it. Each backend lists its own models, and a
wrong name is stopped on the spot instead of failing at run time with "model is not supported".

## 6. Usage limits

By default (`WAND_SUBSCRIPTION_API` not on) the Bot doesn't touch login tokens: `/usage` shows the quota windows that
recent tasks reported themselves, and `/model` uses the CLI's own catalogue. With `WAND_SUBSCRIPTION_API=1` in the
configuration, the Bot uses the subscription's credentials to read its own read-only endpoints (live quota with the
login access token; a model catalogue with context sizes with the long-lived token that runs tasks, or the login if
there is none), and runs one very cheap probe when there is no fresh data. Everything below describes the behaviour
with it on.

`/usage` works in any chat, and the page's menu has the same as **Usage** (for a machine you choose, if there are
several). It's the owner's. It lists:

- Claude's 5-hour window, its 7-day window (all models), and the 7-day windows counted per model (such as "Claude
  7-day window (Fable only)", called the Fable limit in Claude Code);
- Codex's 5-hour and weekly windows;
- Antigravity's two groups of windows ("Gemini Models" and "Claude and GPT models", each with a 5-hour and a weekly
  window).

Each comes with the percentage used and **how long until it resets** (not the clock time of the reset, so you don't
have to work it out). A window that hasn't been used yet says "not started". Windows that Antigravity itself no longer
lists aren't shown by the Bot either.

If you have several accounts configured, they're grouped by account, and each account is marked with **how long ago
these figures were observed**. That's the key to reading them:

- An account that has been logged in (see below) is refreshed for free on every `/usage` once its reading is over 10
  minutes old, whichever account is current. An account that isn't logged in is refreshed only when it's the current
  account, by one tiny haiku task. **Codex and Antigravity are live every time**: their queries cost no quota and run
  no model (Antigravity reads `agy -p /usage`).
- The account list comes from the token files. **Accounts with no observation at all are listed too**, marked "No data
  yet".
- `login` (the CLI's own login) isn't listed separately when you're already using a named account. It's the same
  subscription as one of the labels, and with different observation times the two would look like two accounts whose
  figures don't match. You see it only when `login` is the current account.
- When a window's reset time has passed, the percentage is the old figure from before the reset, so it shows "the
  window has reset; the figure updates after the next task" instead of a misleading percentage.
- A Claude account that has been logged in shows a line like "login expires: 11-28 15:00 UTC" at the end of its
  section. If the expiry can't be read (or the value in the file doesn't look like a date), the line isn't shown (see
  "Login expiry reminder" below). `login` has this line only when its own section appears: by the point above, `login`
  isn't listed separately while you use a named account, so its expiry isn't shown either.

**The Codex block** also shows the plan, whether the limit is reached, whether there are extra credits, how many
**rate-limit reset vouchers** are left (one-off vouchers OpenAI hands out now and then; one clears both the 5-hour and
the weekly window at once) and how soon the next one expires. `/usage` **is purely read-only and never uses a voucher
for you**.

**The Antigravity block** also shows the AI credits left (read from agy's `/credits`). Whether credits are spent once
the quota runs out is agy's own setting `useG1Credits`, which the Bot doesn't touch.

### `/usage reset`: redeeming a Codex rate-limit reset voucher

When Codex hits its limit, send `/usage reset` (in any chat; there's no button for it): it uses one voucher to clear
the 5-hour and weekly windows, then posts the latest quota. Only Codex has such vouchers; the command doesn't apply to
Claude and Antigravity. **A voucher is one-off, and you can't undo using it.** The Bot never redeems one on its own:
you always have to send this command yourself. There are a few safeguards:

- **If the limit isn't reached it refuses at once**, without even calling the redeem endpoint: vouchers are rare and
  mustn't be wasted on a window that isn't used up yet.
- With no voucher available it also refuses at once.
- One message redeems at most once: the idempotency key is derived from the message's ID, so if the Bot handles the
  same message twice, the server answers that it was already redeemed instead of taking another voucher. (**Send
  again** in the message's menu makes a new message.)
- A plain `/usage` never touches the redeem endpoint.

**Where the figures come from** (with `WAND_SUBSCRIPTION_API=1`; with it off, the default, you see only the figures
recent turns reported). For Claude the Bot first asks Anthropic's usage endpoint directly: that uses no quota,
produces no turn, and has all three windows, so "Fable only" no longer requires having run Fable recently. If the
endpoint can't be reached, it falls back to the old way: one tiny haiku task, reading the rate_limit events it
returns, and then a model-only window is there only after that model has run. Codex always goes through
`account/rateLimits/read`, and Antigravity always through `agy -p /usage`.

### Several Claude subscription accounts (switched on the Bot's side)

`/account` covers Claude accounts only. Codex and Antigravity each use the account the CLI itself is logged in with;
to change it, log in again on that machine. The Bot starts a new Claude Code process every turn, so it can choose the
account per turn. VS Code and the CLI you use by hand aren't affected at all.

Every account configured here must be a subscription of the person who runs this Bot; `/account` chooses among your
own accounts.

- **Token files**: `~/.config/coding-wand/claude-accounts/<label>.token`, one line holding a long-lived token
  (generated by `claude setup-token`, starting with `sk-ant-oat01-`), directory 700, file 600. Labels use lower-case
  letters, digits and `-`/`_`, and the file name is the label `/account` uses. `login` always means the CLI's own
  login and needs no file.
- **`/account`** (in any chat; it asks for a code) lists all accounts, the one selected, and each one's most recently
  observed window usage. `/account b`: Claude tasks use `b` from the next one on. A running task isn't affected, and
  queued ones use the new account. The choice survives restarts.
- **Switching is always manual**: the Bot never changes accounts by itself; `/account <label>` makes later tasks use
  that account. The cache is per account, so after a switch, sessions with keepalive on whose cache is still on the
  old account send no keepalive until their own next task has finished (the reply says how many there are). If you
  switch back to the original account, they aren't affected.
- If the token file is deleted or unreadable, **that turn fails outright**, and the failure card says which file to
  fix. The Bot never quietly falls back to another account. `/account` still lists the current account even if its
  file is gone, with an extra ⚠️ line.
- **How fresh the figures are**: `/usage` groups by account and marks how old each account's figures are. An account
  that has been logged in is refreshed for free on every `/usage` once its figures are over 10 minutes old, whichever
  account is current. Footers show "account b" for accounts other than `login`.
- A token made with `claude setup-token` runs tasks fine but can't query the usage endpoint (it lacks the
  `user:profile` scope and gets a 403). Such an account's usage comes back with each task, so right after you switch
  to it `/usage` may still show it as "not observed yet", until one turn has run. **To have `/usage` read an account's
  full quota directly, give it a login once** (next section).

**Handing work to another account (workers).** `/account worker <label>` sets the account that workers run under, and
`/account worker off` clears it. The last line of `/account`'s list says which it is now (if none is set, `agent-work`
refuses to start a worker). Once one is set, the agent in a session of your own can run
`agent-work start <brief-file>` to start a worker.

- **What a worker is**: an ordinary Claude session in a chat of its own, called `<the asking session's name> · w<N>`
  unless the agent gave it another name. In the list, a chat's workers are folded into one row under it ("🧰 Workers:
  N"). You can read a worker's progress, `/stop` it and talk to it yourself. The difference is that every turn of it
  runs under the account you set for workers and spends nothing of the main session's account.
- **How many run at once**: at most "the concurrency limit minus 2" (4 with `WAND_MAX_CONCURRENT_TURNS` at 6, 1 with it
  at 3; never fewer than 1), and the rest queue. Of the places left, one is the asking session's own and one is for a
  task you start yourself, so workers alone never fill every place, however many are sent out (with a limit of 1 or 2
  none can be kept). When a place frees up, a queued task of any other session starts before a worker's.
- **The hand-over is by files only**: a brief file in, a report file out. The worker sees nothing of the asking
  conversation.
- **The account**: only this command decides which account is used, never the agent. If none is set, or that account's
  token can't be read, a worker's turn doesn't run, and it never runs on the main session's account instead. When the
  account is full, the worker stops and the Bot posts one notice in the asking session's chat. It doesn't switch
  accounts, retry or resume by itself. After `/account worker <another label>`, say a word in the worker's chat (or
  have the agent run `agent-work send <N> <file>`) and it goes on. The CLI's own sub-agents aren't affected: they stay
  on their session's account.
- **They go by themselves.** A worker that's done, stopped or failed is archived after one quiet day, and deleted for
  good after seven quiet days in the archive, with those of its files that no other chat has. The report is a file on
  the machine and stays. One that's waiting because its account is full isn't archived. Only an owner's sessions can
  have workers.

### Letting `/usage` read an account's quota directly (once per account)

A `setup-token` token is only good for running tasks. Only the credentials from a real `claude auth login` carry the
`user:profile` scope and can ask Anthropic's usage endpoint directly: no quota used, no turn run, all three windows
(including "Fable only") at once. `CLAUDE_CONFIG_DIR` is an official environment variable: one directory is one
independent login, and they don't affect each other.

In a **terminal on the Bot's machine**, as the Bot's user, do this once for each account (replace `a` with the matching
label, and log in with **the account that label belongs to**):

```bash
export CLAUDE_CONFIG_DIR=~/.config/coding-wand/claude-accounts/a
mkdir -p "$CLAUDE_CONFIG_DIR" && chmod 700 "$CLAUDE_CONFIG_DIR"
claude auth login            # the browser redirects to localhost on this machine; in VS Code, forward the port it prints
claude auth status --text    # check that the Email is this account's
unset CLAUDE_CONFIG_DIR      # do not leave it in the shell, or every later claude runs on this login
```

From then on `/usage` uses this login to query that account, and Claude Code refreshes the token when it expires. (The
Bot never touches the refresh token. If it finds the token expired, it only has Claude Code run a free local command
to trigger the refresh.) **Tasks still run on `<label>.token`**, and the two don't interfere: the login directory is
used only to read quota and doesn't move the session transcripts. Accounts without a login work as before; their quota
just comes back with turn events.

- **Login expiry reminder**: a `claude auth login` login expires after about 30 days. When less than 24 hours are
  left, the Bot posts a reminder in the chat **Bot news**, headed "Account login expiry", only once per login,
  saying which account, when it expires and the command to log in again. After it has expired, `/usage` can't read
  this account (tasks run with `<label>.token` aren't affected; tasks run directly on the CLI's own login fail too).
  Log in again with the steps above. Day to day, each logged-in account's section in `/usage` also ends with a line
  "login expires: month-day hour:minute timezone" (the time zone of the Bot's machine, as in the reminder). An expired one says
  "login expired on …". Accounts whose credentials file has no expiry time don't get this line.
- **Generating tokens**: the browser redirect of `claude setup-token` goes to localhost on the machine the CLI runs
  on. So run it with the browser and the CLI on the same machine, or forward the port it prints in VS Code. A token is
  only a string: you can generate it elsewhere and copy it into the file (with scp, not through a chat tool). To check
  which account a file belongs to:
  `CLAUDE_CODE_OAUTH_TOKEN="$(cat ~/.config/coding-wand/claude-accounts/b.token)" claude auth status --text`.

### Alerts from the machine

They come as messages in the chat **Bot news**, each under its own heading. With several machines, one from another
machine has that machine's name in front.

- **Backup failure alerts**: set `WAND_WATCH_UNITS` in the configuration (for example
  `nightly-backup.service,db-dump.service`), and the Bot looks at these systemd units every 10 minutes. Give the system
  unit's `.service`, not the `.timer`: when the service fails, the timer itself still counts as successful. User units
  of `systemctl --user` can't be seen and give no alert. If a unit's last run failed (the disk was full, or a script
  exited with an error, for example), the Bot posts a message headed "Backup alerts", saying which unit, when it ended
  and the failure result, and quoting the last lines of that run's log. Each failure is reported once. Only the unit's
  own success or failure counts: a unit that succeeded although some step inside it didn't (a script swallowed a step's
  failure, for example) gives no alert. Without this setting nothing is watched.
- **Memory alerts**: the Bot's system service on Linux has a memory limit (`MemoryMax` and `MemorySwapMax` in the
  unit). If a command in some turn uses up both, the system kills the process of the service that holds the most
  memory. That's usually the command, and now and then some turn's CLI (that turn then fails); the Bot itself and the
  other tasks go on. Whenever a process of the Bot is killed this way (one killed because the whole machine ran out of
  memory counts too), the Bot posts a message headed "Memory alerts", naming the killed process and the memory it held.
  It reads the name from the kernel's log, which the user running the Bot can read only as a member of `adm` or
  `systemd-journal`; otherwise the message gives the number of processes only. If it was a command the model was
  running, the model sees it end with Killed. For very large data, have the model work in pieces.

## 7. Images and attachments

### Sending files to the agent

- **How**: the first row behind the "+" picks files from your device. You can also paste a picture into the input, or
  drop files on the chat. One message takes up to 20 files.
- **Images or files in a message**: the Bot downloads them to its machine and hands them to the backend with the text,
  and the backend reads them from the local path. All three backends can read images. Codex and Antigravity (in tasks
  and follow-ups alike) also get the images themselves, so they don't have to open the files. Claude gets only the
  paths and opens them with its tools. Antigravity takes only png, jpg, gif and webp, up to 20 MB of images in all per
  message (placed in order; those that don't fit, svg, and unreadable ones get only the path), and keeps its own copy
  of the images it receives in its conversation directory (large ones converted to jpg).
- **Voice**: only Antigravity's models listen to a recording, so only its chats have the microphone. In a Claude Code or
  Codex chat, a sound file you attach arrives as a file, and the model is told to say that it can't hear it.
- **Attachments without text**: while a task is running (and nothing is queued) they go straight to it, like added
  text. When idle, the Bot replies "Got your attachments (…). … With no text within 2 minutes, they go to Claude
  Code/Codex/Antigravity as a task of their own". Text you send within 2 minutes goes with them; otherwise the
  attachments become a task of their own (whose text is "(This message is attachments only, no text.)"). When tasks
  are queued, they go with the next task to start. `/discard` drops attachments not yet handed over (the files stay on
  the machine).
- Files with the same name in one message (such as two `a.png`, or `a.png` and `a.webp`) are each stored; later ones
  get `-2`, `-3` after the name.
- If a message isn't accepted because the queue is full (100 items per session), its attachments aren't taken either.
  Send it again.
- **Size limits**: the console takes 50 MB for one file, both ways, and the Bot's own limit, `WAND_MAX_UPLOAD_MB`,
  belongs at the same number (the installer sets it). Everything one person has sent counts together, 512 MB by
  default.
- **When a download fails**, the progress card says why, for example "attachments that failed to download: 2 (1 over
  the 50 MB download limit, 1 timed out)".
- **Quoting or forwarding a message with a file in it hands the file over again**, as long as the file's link is in what
  you quote or forward. The Bot treats that link like an attachment: it downloads the file and gives the agent the path.

### Files the agent sends you

- **New files are one tap away.** The answer names the files that are new since the task began; tap one and the Bot
  sends it. **Have the Bot send me a file**, behind the "+", lists the files this chat's tasks made or changed, and
  takes a path too.
- **`/send <path>`** does the same by typing. The path is relative to the session's directory, or absolute. The file
  must be inside the workspace or the attachments directory, and no larger than the limit above. (This way
  and the one before it are the owner's.)
- **Images show inside the message** (not as a link to click): images created during a task and images sent with
  `/send`. Other files are links that download. Images a task writes outside the workspace and the attachments
  directory (in `/tmp`, say) aren't posted automatically: "Images not posted" in the answer marks them "outside the
  workspace". `/send` also sends only files in the workspace and the attachments directory, so to send one, copy it
  into the workspace first.
- **You can click the file links in an answer.** When the backend links to a file it created this turn (a zip it
  built, say), the Bot uploads it first and replaces the link with the download address. For a link to a file that
  existed before, the Bot turns the link into a sentence telling you to fetch it with `/send <path>`, instead of
  leaving a link that leads nowhere. Links in the progress card are handled the same way (files changed this turn are
  uploaded, images shown inline). A file is uploaded only once for the progress card and the answer together.

## 8. On the phone

- **There are no push notifications.** An open page counts the chats that have something new in its title. It can also
  play a sound when another chat gets an answer: switch that on in the menu, for each device. A closed page is silent.
- The text size and light or dark are in the menu too, for each device.
- On an iPhone, set the device up in Safari first and then add the page to the home screen. For Android there's also an
  app: [CONSOLE.md](CONSOLE.md), section 4.

## 9. Upgrading Claude Code / Codex / Antigravity

In any chat, send `/upgrade claude [version]`, `/upgrade codex` or `/upgrade antigravity` (`agy` also works; it runs
`agy update`). It upgrades the CLI on that chat's machine. The Bot upgrades with the CLI's own updater, probes the
version again and reports it. A Bot that runs from a git checkout also checks that the parameters and interfaces it uses
are still there; the console's own Bot says that it skipped that check, because its installation doesn't have the tool for
it. You don't need SSH. While a task is running it's refused, so send it once the task is done.

- agy has its own background auto-update, which the Bot turns off for the agy processes it starts itself
  (`AGY_CLI_DISABLE_AUTO_UPDATE=true`), so Antigravity's version changes only through this command.
- For the full procedure (reading the changes, offline probes), say "upgrade Claude to the latest" in a task, and the
  agent follows `docs/CLI-UPGRADE.md`.
- After an upgrade, a session with keepalive on finds at its next tick that "the last task ran on the old CLI", pauses
  once, and resumes after your next message. Sessions you've already used since the upgrade don't pause (their cache
  is already the new version's). Details in `docs/CLI-UPGRADE.md`.

**Updating the console and its own Bot** is done on the page, with **Version** in the menu, or from the server's
terminal: section 5 of [CONSOLE.md](CONSOLE.md). There, `/upgrade` alone only answers that the installation isn't a git
checkout.

**Updating a Bot on another computer**: send just `/upgrade` (without a backend name) in a chat of that machine. The
installation must be a git checkout with an `origin` remote and no local changes to tracked files (untracked files don't
get in the way). It's refused while a task is running too.

- The Bot fetches new commits from `origin` and only fast-forwards to the upstream branch the current branch tracks
  (with no upstream set, `origin/<same branch name>`; when it's not on any branch it doesn't update). If there are
  local commits of your own, or the branch has diverged, it stops and tells you why, and never merges or overwrites.
- Fetching doesn't stop to wait for a password or a host-key confirmation. For a private repository that needs
  credentials, set them up in advance (a credential helper or an SSH key).
- If the new version changes the dependencies (`pyproject.toml`), the Bot reinstalls them automatically (with uv if
  present, otherwise pip; an environment made with `uv venv` has no pip, so without uv the reinstall fails and rolls
  back). If the reinstall fails, it goes back to the version before the update and schedules no restart: the Bot keeps
  running the old version and posts the failure output.
- After a successful update the Bot restarts by itself when idle, and reports in this chat when the restart is
  complete.

## 10. What a result message looks like

The answer to a real task begins with `📬 **Answer to “<the first 30 characters of your message>”**`, so you can pick it
out among keepalive messages and see which message it answers. Keepalive, compaction, failure and interruption
messages don't begin this way. It ends with a footer:

- model, Effort, permission, thinking;
- sub-agents: how many this turn sent, how many of them are forks, how many are running/done/failed/stopped, and the
  models they actually ran. It isn't shown if none were sent. (A fork sub-agent carries the whole conversation, runs
  on the main model, and shares the main conversation's cache.) Sub-agents sent by Antigravity count too;
- ⚠️ model downgrade: the CLI switching to Opus after Fable refused, and the like; shown only when it happens;
- idle (how long the session sat unused before this message), time taken, context;
- auto-compactions this turn: N (shown only when the CLI compacted by itself during the task; Claude, Codex);
- the estimate for this turn, keepalive status, account, turn id.

Everything on the progress card is in the answer too, so the answer is all you need to look at. During the task, the
progress card's meta line shows the sub-agent counts as well.

## 11. Finding what was said

**On the page**: **Search messages and files** in the menu finds messages that hold every word you type, in all your
chats or in the open one, with the archived ones or without, and opens the chat at the message you tap. It finds files
by name too. [CONSOLE.md](CONSOLE.md), section 4, says more.

**`/find <word>`** is the Bot's own search (the owner's, in any chat). It does plain string matching over all the chats
of that machine, other people's there too, and lists the newest hits first (15 at most), each with its chat, time,
sender and a stretch of the text. Several words separated by spaces mean "all must appear", for example
`/find backup failed`. It's case-insensitive and equally accurate for Chinese and English. The `/find` command itself
and search results the Bot posted earlier don't count as hits. The hits can't be tapped, so to get to a message, use
the page's search.

**`/files [word]`: finding files the Bot sent.** Send `/files` in a chat, and the Bot replies with a short message
listing every file it has sent in this chat (in answers, progress cards and `/send` alike), newest first, 30 at a
time. Each has the file name (which opens the file) and the time it was sent. Send exactly the same command again
right after, and it lists the next 30; if something else was said in between, or the list reached its end, the next
one starts from the newest again. With words it lists only files whose name (or address) contains them, such as
`/files report`, `/files pdf`, `/files v3 csv`.

## 12. `/keepalive`: away for an hour or two, still cheap when you come back

`/keepalive on` keeps the session's cache warm while you're away, like a cauldron on a low flame. **It's off by
default for new sessions**: you have to turn it on yourself ("When it is worth turning on" below says why). Three
things first:

- `/keepalive on` without a number of hours stops by itself after the hours set by `WAND_KEEPALIVE_DEFAULT_HOURS`
  (default 8 hours; 0 means no limit). For longer, give the hours yourself.
- It uses the mechanism the model providers document, "using the cache refreshes its lifetime". It isn't a loophole.
- On a subscription plan, each keepalive uses your own quota. Providers have restricted using the CLI to sit in the
  background 24 hours a day, so turn it on by the hour, not by the day.

The most expensive thing in a long session is **writing the accumulated context into the cache again**. With
Anthropic's prompt cache, hits are cheap, writes to the 1-hour tier cost 2× the input price, and the lifetime restarts
from the **latest hit**. So if you walk away for more than an hour, your next message first has to rewrite the whole
context at 2×.

After `/keepalive on`, once the session has been idle for a full 50 minutes, the Bot sends a minimal request for you
(it asks the model to answer with a single character). **One idle stretch has one keepalive card.** It's posted with
the first tick of the stretch, right after the last answer. Every later tick updates that card in place, without a new
message. After your next message, the next tick starts a new card.

```
🌡️ Keepalive · 8 tick(s) · 03-02 09:00 → 14:50 (about 5.8 h) · hit 2,800,000 · written 500 · $0.40 in total
▸ 5 earlier (click to open)
6. 03-02 13:10 · hit 400,000 · written 60 · $0.05 · turn 1a2b3c4d
7. 03-02 14:00 · hit 400,000 · written 60 · $0.05 · turn 5e6f7a8b
8. 03-02 14:50 · in progress… · turn 9c0d1e2f
```

- The first line is the stretch's totals: number of ticks, time span, tokens hit and written in total, total cost.
- Then there's one line per tick: hit, written, cost, and finally the tick's turn id (handy for screenshots). When the
  write clearly grows and the cache missed, the line ends with ⚠️. If a tick wasn't sent (paused, waited in the queue
  past the cache lifetime, VS Code in use), failed or was interrupted, its line says so.
- It's normal for the first tick after a task to write more than later ones: the last part of the previous turn's
  answer is written into the cache only then (later ticks write only a few dozen tokens). Also, every time Claude Code
  starts, it checks the project instruction files (such as `CLAUDE.md`) and its own auto-memory index, and if they
  changed it appends **the whole new version** to the session. So the first turn after those files change (often the
  first tick) writes a whole extra copy, and that copy stays in the context from then on. The shorter these files are
  and the less they change, the cheaper. Put details that change into separate files, and keep only a one-line pointer
  in the index.
- You see only the last 3 ticks. Earlier ones are folded into "N earlier", which opens on a click.
- **Problems get a separate message**: keepalive pausing, being turned off and the like are posted separately, because
  an edited card doesn't mark the chat as having something new.
- A full card (about 100 ticks) is continued on a new card automatically.

A tick is just an ordinary task: it queues, and it shows its price. **You see what each one costs right away**, so if
it isn't worth it, turn it off. The footer's "est. … this turn" is the money for **this turn**: Claude Code's CLI
reports the whole session's running total, and the Bot turns the difference between two turns in a row back into this
turn's figure.

Keepalive is sent only in the window after the previous turn ended (Claude 50–60 minutes, Codex 25–30 minutes;
Antigravity offers no keepalive, see below). **If you turn keepalive on for a session that has been idle for a long
time, it does nothing for now**: the cache is long gone and can't be renewed. The reply says "The cache has expired",
and keepalive starts only after you speak again and that turn has finished.

```
/keepalive on          on; without hours it stops by itself after `WAND_KEEPALIVE_DEFAULT_HOURS` (default 8 hours, 0 for no limit)
/keepalive on 3        keep warm for 3 hours only (counted from when you last spoke), then stop by itself
/keepalive off         off
/keepalive status      next keepalive time; how many ticks this run has made, for how long, at what cost; and the session's totals
```

### When it is worth turning on

**Look at how big the context is.** One tick costs ≈ context × cache read price. One cold return costs ≈ context × 2 ×
input price. Both are proportional to the context, so the ratio depends only on the model:

| Model | Break-even: how often you come back |
|---|---|
| Opus 5.5 | about **17 hours** |
| Fable 5.1 | about **67 hours** (its cache reads cost only 1/40 of the input price, an especially good deal) |

**It's "how often you come back", not "how many hours a day it sits idle"**: come back 4 times in 19 hours and cold
starts cost 4 rewrites at 2×, while keepalive is paid only once. For a big session you come back to two or three times
a day, keepalive nearly always pays.

But **a compacted session doesn't need it**: after compaction only a few thousand tokens are left, and the little
keepalive saves isn't worth a request every 50 minutes. That's why it's off by default.

**Codex sessions aren't worth it.** Even with keepalive on, Codex's cache is often cleared, and each clearing means
rewriting the whole context. Codex's context is small anyway (a 258,000-token limit), so a cold start isn't expensive,
and Codex reports no money and only uses subscription quota. The command still works, but it isn't recommended.

**Antigravity sessions offer no keepalive.** Gemini's implicit cache lasts only a few minutes: up to 5 minutes idle it
mostly hits, after 10 minutes hardly at all. (Google hasn't published the lifetime.) Keeping it warm would take a tick
every few minutes, and an hour of ticks costs more than re-reading everything once when you come back. So in an
Antigravity session `/keepalive` (with or without `on` and hours) only replies with an explanation and turns nothing
on, and `/status` shows "Keepalive: not available".

### It pauses itself, and resumes as soon as you speak

Pausing isn't turning off. `/keepalive status` shows "Keepalive: paused (reason)", keepalive resumes by itself after
your next task finishes, and the result card says "Keepalive resumed". What triggers a pause:

- **Two cache misses in a row** (hit rate below 80%). The first is only noted, and keepalive stays on: that tick's
  line on the card ends with ⚠️ and the hit rate, and `/keepalive status` says "The last keepalive missed the cache
  (1/2). One more miss and it pauses." That tick has already rewritten the cache warm, so the next one will most
  likely hit. Two in a row mean the rhythm is wrong, and only then does it pause.
- **Something that invalidates the cache has changed.** If any of the following changes, another tick would only pay a
  cold write for you:
  - the model, the account or the CLI version;
  - settings that affect the request: thinking switch, fast mode, output style, response language, tools or MCP
    servers added or removed;
  - the session was rewound, forked or compacted elsewhere.

  When a tick falls due, the Bot compares what it would use with what the last task actually used. If they differ, it
  doesn't send: it pauses and waits for your next message to set a new baseline.

  Some changes don't invalidate the cache, and keepalive keeps going, for example:
  - changing the theme, adding permission allow rules, editing CLAUDE.md;
  - changing Effort on the current CLI (Effort travels with the message).

  The replies to `/model`, `/effort` and `/account` tell you so in advance. Switching away and back again has no
  effect.
- **The write lands on the 5-minute tier** (as happens when the account goes into overage), the keepalive request
  itself fails, or the tick ran a tool: each of these pauses it at once. There's one exception: a Claude tick that
  hits **service overload (529)**, where the request never reached the model.
  - It doesn't pause then. The card line says "the service is overloaded (529). Trying once more in about 60 seconds,
    and pausing only if that fails too", and the tick is sent again a minute later (with all the checks above first,
    as usual; if you send a message in the meantime it doesn't try again). If the retry succeeds, keepalive carries on
    as usual. If it fails, it pauses, and the pause message says "even after one retry".
  - There's at most one retry per real renewal of the cache, and none when less than two and a half minutes are left
    before the cache expires (a minute's wait, the Bot's check every half minute, and at least a minute left when it's
    sent). A retry that's delayed in the queue until less than a minute is left isn't sent either.
  - After a failed retry has paused it, `/keepalive on` works as usual: if the cache is still there it ticks on time,
    and if the cache has expired it quietly waits for your next message. 429, quota exhausted and other errors all
    pause at once.
- The Bot also
  sets `MCP_TIMEOUT=90000` for Claude: when a tool server starts slowly, the CLI waits up to 90 seconds before sending
  the request (by default it gives up after 30 seconds and sends without its tools), which helps keepalive and
  ordinary tasks alike.

Keepalive is really **turned off** in only two ways: you send `/keepalive off`, or the limit set by `/keepalive on N`
is reached.

There's one more case, where it **doesn't stop but this one tick isn't sent**: a tick waits in the queue behind other
tasks until the cache lifetime has passed. Sending after expiry would only rewrite everything, so it ends with a note,
and the cache is rebuilt naturally the next time you speak.

**After more than 1 hour idle there are no more ticks**: the cache is gone by then, and sending would only pay for a
rewrite in vain. The next time you speak the cache is rebuilt naturally, and the 50-minute count starts from that
turn's **last model request** (the Bot uses "end time minus 5 minutes, but not before the start" as the anchor).

`/recap` skips keepalive turns and shows you only your own conversation.

## 13. `/compact [model]`: compacting once with a cheaper model

A compaction has to **read the whole context once**. With a cold cache it's the most expensive turn a session ever
runs, and it's **priced at the session's current model**. So:

```
/compact               compact with this session's current model (as before)
/compact sonnet        use Sonnet for this one only; restored automatically afterwards
/compact opus          use Opus for this one only
/compact haiku         use Haiku for this one only (cheapest)
/compact fable
```

In a Claude session, words that aren't a model's name are instructions for the summary:
`/compact keep only the conclusions and what's still open`. They go to Claude Code as you wrote them, and the session's
own model does the work. A single word that looks like a model's name but isn't in the catalogue compacts nothing, in
case it was a typo. Codex and Antigravity take no instructions. (The button takes a model only; type the instructions.)

With a model name, the Bot switches only **that turn** to the given model and **leaves the session's own model setting
alone**, so there's no "remember to switch back after compacting". The result card says so: Only this turn used
`claude-sonnet-5-5`. The session is still on `claude-fable-5-2`.

### A cheaper model saves money only when the cache is already cold

**The cache is per model.** Switching models throws the warm cache away, and the whole context has to be read cold on
the new model. So:

| Cache state | `/compact` (current model) | `/compact sonnet` |
|---|---|---|
| **Warm** (just talked) | reads the warm cache, cheap | reads everything cold, **more expensive** |
| **Cold** (idle over 1 hour) | reads everything cold, priced at the current model | reads everything cold, priced at the cheaper model, **saves** |

For example (orders of magnitude, rounded): for an Opus session of 450k tokens that is **warm**, `/compact` costs
about $0.6 and `/compact sonnet` about $2 (3 times as much). For a Fable session of 430k tokens that is **cold**, it's
about $9 against $1.8 (5 times cheaper).

So if you switch models right after talking, the Bot stops you first:

```
⚠️ This session was active 12 min ago, so its cache may still be warm, and compacting on another model now would most likely cost more.
· Compact on the current model: /compact
· Switch anyway: /compact <model> force
```

Past 1 hour idle it no longer stops you: by then the cache has certainly expired. **The Bot goes only by time and
doesn't probe.** A probe is itself a request and would warm a cold cache, which amounts to spending money first to ask
"should I spend money". So "warm" is only a possibility and "cold" is certain, and it's exactly the uncertain half
where the Bot has to stop you.

Switching by hand has a trap, and this command exists to avoid it: sending `/model auto` after compacting doesn't take
you back to the original model. auto means "clear the pin", which then falls back to "the model actually used last
turn", and that's the cheap model you just switched to.

**Which model to use** depends not on how important the session is but on **how much it still needs to remember**:

- The session's work is done, and you only want to go on chatting about other things in it → `sonnet`, which saves a
  lot.
- The work is half done, and losing the summary would break it → `opus` or `fable`.

Because **that summary is all the session will remember from then on**. The money saved is real, and so is the context
lost.

For example (orders of magnitude, rounded): for a 430k-token Fable session with a cold cache, compacting with Fable
costs about $9, with Opus about $4.5, with Sonnet about $1.8.

**Model names** are the same as `/model` lists. A family name alone (`sonnet`, `haiku`…) means the newest generation
of that family: `sonnet` is now Sonnet 5.5, for example. Codex sessions take family names such as `luna` and `sol`, or
full names from `/model`. Antigravity sessions take the base name (such as `gemini-4-hydrogen`) or the full id. A
wrong name is reported on the spot and not queued. If the model list says the model's window can't hold the session's
current context (you name an old model with a 200k window for a 350k session, for example), it's refused on the spot
too.

**Haiku** is available (Haiku 4.5 and earlier have only a 200k window, so they aren't offered). Haiku 5.5 has 1M and
is very cheap. The price is again the quality of that summary: use it when the work is done, and use a strong model
when the work is half done and must go on.

## 13.5 `/language`: does the Bot speak Chinese or English

- After `/language en`, everything the Bot itself says in this session is in English: command replies, the progress
  card, the answer's opening and footer, keepalive and pause notices, `/usage`, `/status` and so on. `/language zh`
  switches back to Chinese. With no argument it only shows the setting. A session that never set it uses the
  Bot's default language, which `WAND_DEFAULT_LANGUAGE` in its settings decides (`zh` or `en`); if that's
  not set, it's English.
- **The page's own language is another matter.** It was chosen for the whole installation (`--language`:
  [CONSOLE.md](CONSOLE.md), section 3), and that choice doesn't change the Bot's.
- **Only the Bot's own words are translated.** You see the model's answers, the text you send, file names and paths,
  and the backend's raw errors as they are. The keepalive prompt sent to the model doesn't change with the language.
  The notes for the model, the side-question explanation and the attachment list are written in the session's
  language.
- The setting is stored per session, survives restarts, and doesn't affect other chats. If you set it in a chat that has
  no session, it's kept for the chat, and a session you later create there with `/new` or `/attach` keeps it.
- The commands themselves don't change: they're still the English `/new`, `/status` and so on. Chinese arguments like
  `开` (on), `关` (off) and `状态` (status) are accepted in both languages.

## 14. Common messages

- "This topic is not bound to a session": the chat has no session (it was disconnected, or none could be made). Send
  `/new` or `/attach` there, or start another chat.
- **"The Bot's offline. Your messages will wait until it's back."** on the page: the Bot, or its computer, isn't
  running or has no connection. After a restart it's back within about a minute.
- **The Bot never replies, not even to `/context`**, though the page doesn't call it offline: first look for "⚠️ The disk
  is full". When the disk is full, the Bot's state database can't be written, so it can neither take messages nor start
  tasks. It warns once in the chat where someone spoke most recently (at most once an hour), recovers by itself once you
  free up some space, and says "✅ There's space on the disk again".
- **The disk slowly fills up**: the Bot's own biggest item is the turn logs (one raw record file per turn). They're
  kept 30 days by default and then deleted automatically (`WAND_TURN_LOG_DAYS`, 0 for never).
- "This session is busy in VS Code (last active N s ago)": a turn on the computer is unfinished. Wait 1 minute, or
  end that turn in VS Code.
- "Another Codex process has this Codex thread": reload the VS Code window, or send `/fork`.
- **An Antigravity failure card says "User location is not supported for the API use"**: Google judges the region by
  the **source address of the request**, not by the account. On a dual-stack host the IPv6 address may be located
  wrongly while the IPv4 address is located correctly (`curl -4 -sI https://www.google.com` and `curl -6 …` show which
  region each one redirects to). If so, set `WAND_ANTIGRAVITY_IPV4_ONLY=1` in the Bot's settings
  ([section 16](#16-admin-notes)). At startup the Bot then runs its own relay, which listens only on this machine and
  goes out only over IPv4, and only the agy processes go through it (Claude, Codex and other programs on the host
  aren't affected). If IPv4 is refused too, the service isn't offered where this machine is: each vendor decides where
  and to whom its service is offered; use the CLIs within their terms.
- "That session is already in the topic “…”": send `/close` in that chat first.
- **You disconnected the wrong chat**: the `/close` reply contains `/attach <backend> <session-id>`. Send it as it is in
  the same chat to connect the session again.
- "Only the owner can do this", or a request for a code: [section 1](#commands-the-clis-own-and-the-bots) says which
  commands these are.
- "There's a queue (N ahead)" / "the compaction waits its turn": it's queued, so you don't have to resend.
  `/queue` shows the order.
- Messages you send during a compaction queue (⏳) and aren't lost. They run in order after the compaction.
- ❌ A task failure card shows the backend's raw error: quota exhausted, model name not supported, process killed and
  so on. Deal with it as it says, and resend.

## 15. Command reference

These names are the Bot's in every chat; any other `/name` goes to the CLI
([section 1](#commands-the-clis-own-and-the-bots)). *Owner* and *code* mark those that need the owner's role or a code
from your authenticator.

- `/new <claude|codex|antigravity> [dir]`, `/attach <claude|codex|antigravity> <session-id>`: a session for a chat that
  has none (owner; the page's form does it for everybody). `/sessions <claude|codex|antigravity> [count]` (owner).
  (`antigravity` can always be written `agy`.)
- `/files [words]` (files the Bot sent in this chat, 30 at a time)
- `/status` (owner), `/context`, `/autocompact [size|auto]`, `/usage` (owner), `/usage reset` (Codex; owner),
  `/account [label]` (Claude; owner, code), `/account worker <label>|off`, `/model [name|auto]`, `/effort [level|auto]`,
  `/recap [n]`
- `/rename <new name>` (owner; the session only), `/stop`, `/btw <question>`, `/permission [auto|manual]` (code),
  `/close`, `/fork [-N] [preview]` (owner), `/rewind -N [preview]`, `/restore -N [preview]` (Antigravity supports none
  of these three), `/queue [cancel <n>]`, `/diff [-N]` (what one turn changed with the edit tools), `/review [target]`
- `/send <path>`, `/discard` (owner)
- `/tell`, `/tell ok <number>`, `/tell no <number>` (texts one session proposes for another; owner)
- `/board`, `/board <name>`, `/board leave <name>` (boards: which there are, put this session into one, take it out;
  owner)
- `/find <word> [word…]`: plain string search over all chats of this machine (owner)
- `/keepalive [on [hours]|off|status]`: keep the context cache warm while you're away (off by default; not for
  Antigravity). See [section 12](#12-keepalive-away-for-an-hour-or-two-still-cheap-when-you-come-back)
- `/compact [model]`: compact the context, if you like with another model just this once; in Claude sessions also
  `/compact <instructions>`. See [section 13](#13-compact-model-compacting-once-with-a-cheaper-model)
- `/restart`: restart the Bot of this chat's machine (owner, code). **You can send it while tasks run**; it waits. Once
  everything has finished and the Bot has been idle for 60 seconds in a row, it restarts by itself, and a task arriving
  in the meantime restarts the count. The reply says which chats the tasks are in. `/restart cancel` cancels. **After
  the restart it posts "✅ The Bot's back"** with the time taken and the version now running, so you don't have to check
  whether it came back.
- `/upgrade <claude|codex|antigravity> [version]`: has the Bot upgrade that CLI itself (owner, code; refused while a
  task is running, saying in which chats). `/upgrade` alone updates a Bot that runs from a git checkout. See
  [section 9](#9-upgrading-claude-code--codex--antigravity).
- `/language [zh|en]`: the language the Bot itself uses in this session (`WAND_DEFAULT_LANGUAGE` decides the default,
  English if it's not set)
- `/help`

## 16. Admin notes

- **The console's own Bot** runs beside the page on the server, as the unit `coding-wand-console-bot`:
  `systemctl status coding-wand-console-bot`, log `journalctl -u coding-wand-console-bot -f`. If you have no terminal at
  hand, use `/restart`. The page's service is `coding-wand-console`.
- **The Bot's settings** are the `WAND_…` names in this guide. `deploy/config.env.example` describes each one, and
  [BOT.md](BOT.md#adding-your-own-tools) says which file they go into: another one for the Bot beside the page, for a Bot
  on another computer, and for the console on a PC or a Mac by itself. The price table `prices.json` is
  [there too](BOT.md#costs-shown).
- **A Bot on another computer** starts and restarts as the page for its system says: [LINUX.md](LINUX.md),
  [WINDOWS.md](WINDOWS.md), [MACOS.md](MACOS.md).
- **Antigravity's network (optional)**: `WAND_ANTIGRAVITY_IPV4_ONLY=1` is for a dual-stack host whose IPv6 address the
  service locates wrongly while its IPv4 address is located correctly, and sends agy over IPv4 only.
  `WAND_ANTIGRAVITY_PROXY` is for networks that reach the service through an outbound proxy, and only the agy processes
  use it.
- **CLI upgrades**: say in a chat that you want one, and the agent installs, audits, runs the tests and reports the
  version itself (`docs/CLI-UPGRADE.md`). You don't need SSH. At every start the Bot checks `claude --version` /
  `codex --version` / `agy --version`, and if a version has changed it says so once in **Bot news**, headed "CLI version
  changes". Keepalive has its own check: every turn records which CLI file it ran, and a session whose last
  task is still on the old version pauses once when a tick falls due, and resumes after your next message.
- What the agents are allowed to do, how to add tools of your own, and the note on subscriptions: [BOT.md](BOT.md).
  Development details are in `docs/DEVELOPMENT.md`.
