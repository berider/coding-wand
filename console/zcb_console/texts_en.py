
from __future__ import annotations

LOGIN = "Please sign in first"
REVERIFY = "This step needs your code again"
BAD_ORIGIN = "The request came from the wrong place"
NO_PERSON = "This account hasn't been given access to the console yet"
OWNER_ONLY = "Only the owner can do this"
NOT_FOUND = "No such address"
METHOD_NOT_ALLOWED = "Method not supported"
INTERNAL = "Internal server error"
BUSY = "The server is busy. Give it a moment and try again."
BAD_REQUEST = "Invalid request"
TOO_LARGE = "Request too large"
BODY_INCOMPLETE = "Request body incomplete"
NO_TRANSFER_ENCODING = "Transfer-Encoding is not supported; use Content-Length"
LENGTH_TWICE = "Content-Length given twice"
LENGTH_INVALID = "Content-Length is invalid"
GET_WITH_BODY = "A GET request cannot have a body"
LENGTH_REQUIRED = "Content-Length is required"
BAD_JSON = "The request is not valid JSON"
NOT_AN_OBJECT = "The request must be a JSON object"
NOT_A_NUMBER = "{name} must be a number"
BAD_LIMIT = "limit must be between 1 and {most}"
BAD_FIELD = "{name} is invalid"

NO_CONVERSATION = "There's no such chat"
BAD_BACKEND = "No such backend"
BAD_CWD = "The directory has to be a plain absolute path"
CWD_OUTSIDE = "You can't use that directory. Pick one you have access to."
NO_DIRECTORY = "That directory doesn't exist, or it can't be read"
BAD_SESSION_ID = "That isn't a session id (it should be a UUID)"
BAD_MODEL = "That doesn't look like a model's name"
BAD_EFFORT = "That doesn't look like an Effort level"
BAD_TITLE = "Keep the title to one line, {most} characters at most"
TITLE_TAKEN = "There's already a chat with this name"
TITLE_TAKEN_OUT = "There's already a chat with this name in your list. Rename one of them, then unarchive this one."
WORKER_TITLE = "A title can't start with “🧰”: the Bot uses that for the worker chats it starts"
EMPTY = "The message is empty"
TOO_LONG = "That message is too long. The limit is {most} characters."
BAD_CONTENT = "content must be text"
BAD_CLIENT_ID = "client_id is invalid"
BAD_UPLOADS = "uploads must be a list of attachment ids"
TOO_MANY_UPLOADS = "You can attach {most} files to one message at most"
NO_UPLOAD_TO_SEND = "That attachment doesn't exist, or it isn't yours"
UPLOAD_NOT_YOURS = "This message uses an attachment that isn't yours"
TOO_MANY = "Steady on. Give it a minute."
NO_MESSAGE = "There's no such message"
PIN_LIMIT = "You can pin {most} chats at most. Unpin one first."
PIN_ARCHIVED = "You can't pin an archived chat. Unarchive it first."
ONE_PLACE = "Give only one of before, after and around"
BAD_SEARCH = "Search for something 1 to {most} characters long, with no control characters"
TOO_MANY_WORDS = "You can search for {most} words at once at most. To find a whole sentence, put it in double quotes."
NO_ACTION = "No such action"
BAD_ARGS = "That argument isn't valid for this action"
NO_LINE = ("This chat can't be retried: it's an early one, and the command that started it wasn't kept. Archive it "
           "and start a new one.")
BOUND = "This chat already has its session with the Bot, so there's no need to retry"
FORK_TITLE = "{title} (fork)"
NO_FORK = "This can't be forked (it's an Antigravity session, or it isn't a chat)"
FORK_UNBOUND = "There's nothing to fork yet. Send a task first, and fork once it's been answered."
FORK_RUNNING = "Wait for the task to finish, then fork"
BAD_FORK_TITLE = ("A fork's title can't have a word such as “preview”, “预览” or “-3” on its own, because the Bot "
                  "would take it for an argument. Please pick another title.")
FORK_IN_MENU = ("To fork into a new chat, use “Fork” in the chat's menu: a typed `/fork` with a name would open the "
                "fork where nobody can write")
BAD_BACK = "back must be a whole number from 0 to {most}"
NOTICES_TITLE = "Bot news"
NOTICES = ("This is where the Bot posts its news (a CLI has changed version, a login is about to expire). It isn't a "
           "chat, so you can't send or do anything here.")
BOARD = ("This is a board. The agents post to it and read it by themselves. It isn't a chat, so you can't send or do "
         "anything here.")
BOARD_TITLE = "A board's name can't start with “leave”, because “/board leave name” takes a session out of a board"
OLD_TOPIC = ("This chat was made under the old rules, so you can't send or do anything here any more. You can still "
             "read it. Start a new chat, or ask the owner.")

BUTTONS = {
    "stop": ("Stop", ""),
    "status": ("Status", ""),
    "model": ("Model", "a model's name, or auto; leave empty to see the list"),
    "effort": ("Effort", "a level, or auto; leave empty to see the list"),
    "permission": ("Permission mode", "auto or manual; leave empty to see which it is"),
    "keepalive": ("Keepalive", "on, on and a number of hours, or off; leave empty to see how it stands"),
    "queue": ("Queue", "cancel and a number cancels one; leave empty to see the queue"),
    "btw": ("Side question", "your question"),
    "review": ("Code review", "what to review, or how; leave empty for the changes you haven't committed"),
    "language": ("The Bot's language", "zh or en; leave empty to see which it is"),
    "close": ("Disconnect", ""),
    "tell": ("Messages to pass on", "ok and a number sends it, no and a number doesn't; leave empty to see what's "
                                    "waiting for your OK"),
    "board": ("Boards", "a board's name adds this session to it; leave and a name takes it out; empty lists the "
                        "boards"),
    "context": ("Context", ""),
    "compact": ("Compact", "a model to use just this once; leave empty to use the session's own"),
    "autocompact": ("Auto-compact", "how big it can get, such as 400k; auto goes back to the default; leave empty to "
                                    "see what it is"),
    "recap": ("Recap", "how many turns, 1 to 5; leave empty for the last one"),
    "rewind": ("Rewind", "-N goes back N turns; add “preview” to look first, changing nothing"),
    "diff": ("Diff", "-N shows the Nth task before; leave empty for the last turn"),
    "restore": ("Restore files", "-N puts back the files changed in the last N turns; add “preview” to look first, "
                                 "changing nothing"),
    "files": ("Sent files", "a word in the file's name; leave empty to see them all"),
    "send": ("Have the Bot send me a file", "the file's path, absolute or from the session's directory"),
    "discard": ("Discard unsent attachments", ""),
    "usage": ("Usage", ""),
    "account": ("Account", "the account to switch to; worker and an account sets the workers' one, worker off clears "
                           "it; leave empty to see them"),
    "sessions": ("Local sessions", "claude, codex or antigravity, and how many if you like"),
    "find": ("Search", "what to find, with spaces between the words"),
    "restart": ("Restart the Bot", "cancel calls off a planned restart; leave empty to restart"),
    "upgrade": ("Upgrade", "claude, codex or antigravity (and a version if you like); leave empty to update the Bot "
                           "itself"),
    "help": ("Help", ""),
}

NO_FILE_NAME = "The file has no name"
BAD_FILE_NAME = "That file name can't be used"
BAD_FILE_SIZE = "The file size is invalid"
NO_FILE = "There's no such file"
BAD_RANGE = "The requested range is wrong"
UPLOAD_GONE = "This upload has expired. Please upload the file again."
UPLOAD_TOO_OFTEN = "That's a lot of uploads at once. Give it a minute."
FILE_TOO_LARGE = "That file is too big"
STORAGE_FULL = "The storage is full"
STORAGE_FULL_PERSON = "Your storage is full"
UPLOAD_BROKEN = "The upload was cut off"
NO_ROOM_FOR_NAME = "Couldn't find a free name for the file"
TOO_MANY_UNFINISHED = "Too many files haven't finished uploading. Try again in a bit."
UPLOADS_AT_ONCE = "That's too many uploads at once ({most} at most). Wait for the others to finish."
UPLOAD_TOO_SLOW = "The upload was too slow and ran out of time. Check your network and try again."
BAD_OFFSET = "The upload offset is wrong"
BAD_PART_LENGTH = "This part has the wrong length"
SAVE_FAILED = "Couldn't save it"

NOT_INSTALLED = "This isn't an installed copy (it has no version number), so you can't update it from the page"
NOT_OFFERED = "That version isn't on the list. Open “Version” again and pick one from there."
RELEASE_IN_PROGRESS = "An update is already under way. Try again when it's finished."
CODE_WRONG = "Wrong code. After 5 wrong codes in a row, this device is signed out."
CODE_LOCKED = "Too many wrong codes. Try again in 15 minutes."
RELEASE_RUN_LOST = ("This machine started installing this version over an hour ago, and hasn't said how it went. You "
                    "can update again. To see where things stand, run sudo console-admin install in a terminal.")
RELEASE_RUN_LOST_INSTALLED = ("This version's program is in place, but the machine never said that the install had "
                              "finished. To install it again and see where things stand, run sudo console-admin "
                              "install in a terminal.")

BOT_AWAY = "The Bot isn't connected. Try again in a bit."
BOT_TIMEOUT = "The Bot didn't answer in time. You can try again."
BOT_ERROR = "The Bot couldn't answer this request"
TOO_MANY_QUERIES = "Too many requests are waiting for the Bot. Try again in a bit."

TELL_SENT = "This one has already been sent, so it wasn't sent again"
TELL_CLOSED = "This one has already been dealt with, so nothing was sent"
TELL_EDITED = "This card was changed after it was posted, so nothing was sent. Ask this chat's agent to propose it again."
TELL_EXPIRED = ("This was proposed more than 24 hours ago, so nothing was sent. If you still want it sent, ask this chat's "
                "agent to propose it again.")
TELL_WORKER = ("Nothing was sent: this is a worker's chat, and what it writes can't be passed on to another machine. Ask the "
               "chat that sent it out to propose it.")
TELL_TITLE = ("Nothing was sent: this chat's title holds characters that don't show, so the other side couldn't tell who "
              "wrote it. Rename this chat and press again.")
TELL_NO_TARGET = ("Nothing was sent: there's no chat called “{to}” on “{machine}” that can take a message right now. It may "
                  "have been renamed or archived, or the machine was removed.")
TELL_PASSED_ON = ("(Passed on: what follows was written to you by the agent of the session “{name}” on the machine "
                  "“{machine}”. The user read it and agreed to pass it on; the user did not write it. To answer, run "
                  "`agent-tell {quoted} <your text>…`, which again is delivered only after the user agrees.)")

NO_MACHINE = "There's no such machine"
MACHINE_REMOVED = ("This machine has been removed. You can still read its chats, but you can't send or do anything "
                   "in them.")
NOTICE_OF_MACHINE = "[{name}] "
MACHINE_ONE = "local"
APP_NAME = "Wand"
