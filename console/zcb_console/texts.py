
from __future__ import annotations

LOGIN = "请先登录"
REVERIFY = "这一步需要重新输入验证码"
BAD_ORIGIN = "请求来源不对"
NO_PERSON = "这个账号还没有开通控制台"
OWNER_ONLY = "只有机主可以这样做"
NOT_FOUND = "没有这个地址"
METHOD_NOT_ALLOWED = "不支持的请求方法"
INTERNAL = "服务器内部错误"
BUSY = "服务器忙，请稍后再试"
BAD_REQUEST = "请求无效"
TOO_LARGE = "请求太大"
BODY_INCOMPLETE = "请求体不完整"
NO_TRANSFER_ENCODING = "不支持 Transfer-Encoding，请用 Content-Length"
LENGTH_TWICE = "Content-Length 重复"
LENGTH_INVALID = "Content-Length 无效"
GET_WITH_BODY = "GET 请求不能带请求体"
LENGTH_REQUIRED = "需要 Content-Length"
BAD_JSON = "请求不是有效的 JSON"
NOT_AN_OBJECT = "请求必须是 JSON 对象"
NOT_A_NUMBER = "{name} 必须是数字"
BAD_LIMIT = "limit 须在 1 到 {most} 之间"
BAD_FIELD = "{name} 无效"

NO_CONVERSATION = "没有这个会话"
BAD_BACKEND = "没有这个后端"
BAD_CWD = "目录必须是规范的绝对路径"
CWD_OUTSIDE = "这个目录不在你可以使用的范围内"
NO_DIRECTORY = "没有这个目录，或者读不了"
BAD_SESSION_ID = "session-id 格式不正确，应为 UUID"
BAD_MODEL = "模型名格式不正确"
BAD_EFFORT = "思考强度的写法不对"
BAD_TITLE = "标题须为 1 到 {most} 个字，不能换行"
TITLE_TAKEN = "已经有同名的会话"
TITLE_TAKEN_OUT = "列表里已经有同名的会话：先给其中一个改名，再从归档里取出来"
WORKER_TITLE = "标题不能以「🧰」开头：这是 Bot 给它派出的 worker 会话用的"
EMPTY = "消息是空的"
TOO_LONG = "消息太长（最多 {most} 字）"
BAD_CONTENT = "content 必须是文字"
BAD_CLIENT_ID = "client_id 无效"
BAD_UPLOADS = "uploads 必须是附件编号的列表"
TOO_MANY_UPLOADS = "一条消息最多 {most} 个附件"
NO_UPLOAD_TO_SEND = "附件不存在或不属于你"
UPLOAD_NOT_YOURS = "消息里引用了不属于你的附件"
TOO_MANY = "操作太频繁，请稍等一分钟"
NO_MESSAGE = "没有这条消息"
PIN_LIMIT = "置顶的会话最多 {most} 个，先取消一个再置顶"
PIN_ARCHIVED = "归档里的会话不能置顶，先把它取出来"
ONE_PLACE = "before、after、around 只能给一个"
BAD_SEARCH = "要找的词须为 1 到 {most} 个字，不能有控制字符"
TOO_MANY_WORDS = "最多同时找 {most} 个词；要找整句话，请把它放在双引号里"
NO_ACTION = "没有这个操作"
BAD_ARGS = "操作的参数无效"
NO_LINE = "这个会话是早先建的，没有留下建会话用的那条命令，不能重试；可以把它归档，再新建一个"
BOUND = "这个会话已经有 Bot 的会话了，不用重试"
FORK_TITLE = "{title} 支线"
NO_FORK = "这种会话不能分叉（Antigravity 的会话，或者不是会话）"
FORK_UNBOUND = "这个会话还没有可以分叉的内容：先发一条任务，等它答完再分叉"
FORK_RUNNING = "有任务正在运行，等它结束后再分叉"
BAD_FORK_TITLE = "支线的标题里不能有单独的「预览」「preview」「-数字」这类词（Bot 会把它们当成命令的参数），请换一个标题"
FORK_IN_MENU = "要分叉到新会话，请用会话菜单里的「分叉」：手打带名字的 `/fork`，支线会开在没法说话的地方"
BAD_BACK = "back 须为 0 到 {most} 的整数"
NOTICES_TITLE = "通知"
NOTICES = "这里是 Bot 的通知（版本变化、登录到期之类），不是会话，不能在这里发消息或操作"
BOARD = "这里是留言板：各个会话的 agent 自己来写、自己来看，不是会话，不能在这里发消息或操作"
BOARD_TITLE = "留言板的名字不能以 leave 开头：「/board leave 名字」是把会话移出留言板"
OLD_TOPIC = "这个对话是按旧规则建的，现在不能在这里发消息或操作；里面的内容还可以看。请新建一个对话，或请机主处理"

BUTTONS = {
    "stop": ("停止", ""),
    "status": ("状态", ""),
    "model": ("模型", "模型名，或 auto；留空列出可选的模型"),
    "effort": ("思考强度", "等级，或 auto；留空列出可选的等级"),
    "permission": ("权限", "auto 或 manual；留空查看现在的"),
    "keepalive": ("保温", "on、on 加小时数、off；留空查看状态"),
    "queue": ("排队", "cancel 加序号取消一项；留空查看"),
    "btw": ("旁问", "要问的问题"),
    "review": ("代码审查", "审查的目标或说明；留空审查还没提交的改动"),
    "language": ("Bot 的语言", "zh 或 en；留空查看现在的"),
    "close": ("解除绑定", ""),
    "tell": ("转交的消息", "ok 加编号发送，no 加编号不发；留空查看在等你同意的"),
    "board": ("留言板", "留言板的名字，把本会话放进去；leave 加名字移出；留空看有哪些"),
    "context": ("上下文", ""),
    "compact": ("压缩", "只这一次用的模型；留空用会话当前的模型"),
    "autocompact": ("自动压缩", "多大就压缩，如 40万、400k；auto 恢复默认；留空查看"),
    "recap": ("回顾", "最近几轮，1 到 5；留空看最近 1 轮"),
    "rewind": ("回退", "-N 往前退 N 轮；后面加「预览」只看不改"),
    "diff": ("改了什么", "-N 看往前第 N 个任务；留空看最近一轮"),
    "restore": ("恢复文件", "-N 恢复最近 N 轮里改过的文件；后面加「预览」只看不改"),
    "files": ("发过的文件", "只列名字里有这个词的；留空全列"),
    "send": ("让 Bot 发文件给我", "文件路径，相对会话目录或绝对路径"),
    "discard": ("放弃待送附件", ""),
    "usage": ("用量", ""),
    "account": ("账号", "要切换到的账号标签；worker 加标签指定 worker 用的账号，worker off 取消；留空查看"),
    "sessions": ("本机会话", "claude、codex 或 antigravity，后面可加数量"),
    "find": ("搜索", "要找的词，多个词用空格分开"),
    "restart": ("重启 Bot", "cancel 取消已安排的重启；留空就是重启"),
    "upgrade": ("升级", "claude、codex 或 antigravity（可加版本）；留空更新 Bot 自己"),
    "help": ("帮助", ""),
}

NO_FILE_NAME = "缺少文件名"
BAD_FILE_NAME = "文件名无效"
BAD_FILE_SIZE = "文件大小无效"
NO_FILE = "没有这个文件"
BAD_RANGE = "请求的范围不对"
UPLOAD_GONE = "这次上传已失效，请重新上传"
UPLOAD_TOO_OFTEN = "上传太频繁，请稍等一分钟"
FILE_TOO_LARGE = "文件太大"
STORAGE_FULL = "存储空间已满"
STORAGE_FULL_PERSON = "你的存储空间已满"
UPLOAD_BROKEN = "上传中断"
NO_ROOM_FOR_NAME = "无法分配文件名"
TOO_MANY_UNFINISHED = "没传完的文件太多，请稍后再试"
UPLOADS_AT_ONCE = "同时在上传的太多（最多 {most} 个），等前面的传完再传"
UPLOAD_TOO_SLOW = "上传太慢，超过了时限，这一次没有传完；请检查网络后重试"
BAD_OFFSET = "上传位置不对"
BAD_PART_LENGTH = "这一段的长度不对"
SAVE_FAILED = "保存失败"

NOT_INSTALLED = "这里运行的不是安装好的版本（读不到版本号），不能从页面发布"
NOT_OFFERED = "这个版本不是页面刚才列出的：请重新打开「版本」再试"
RELEASE_IN_PROGRESS = "已经有一次发布在进行，等它结束再试"
CODE_WRONG = "验证码不对。连续错 5 次，这台设备会被下线。"
CODE_LOCKED = "验证码错的次数太多，请过一刻钟再试"
RELEASE_RUN_LOST = ("机器在一个多小时前开始安装这个版本，之后一直没有说结果如何。可以重新发布；"
                    "在终端运行 sudo console-admin install 可以看到现在的状态。")
RELEASE_RUN_LOST_INSTALLED = ("这个版本的程序已经换上，但机器一直没有说安装做完了。"
                              "在终端运行 sudo console-admin install 可以再装一次，并看到现在的状态。")

BOT_AWAY = "Bot 没有连上，请稍后再试"
BOT_TIMEOUT = "Bot 没有及时回答，可以再试一次"
BOT_ERROR = "Bot 没能回答这个请求"
TOO_MANY_QUERIES = "等 Bot 回答的请求太多，请稍后再试"

TELL_SENT = "这一条已经发过了，没有再发"
TELL_CLOSED = "这一条已经处理过了，没有发"
TELL_EDITED = "这张卡片发出来以后被改过，没有发：请让这个会话的 agent 重新提一次"
TELL_EXPIRED = "这一条提出来已经超过 24 小时，没有发：还要发的话，请让这个会话的 agent 重新提一次"
TELL_WORKER = "没有发：这是一个 worker 会话，它的话不能转给别的机器上的会话；请让派出它的那个会话来提"
TELL_TITLE = "没有发：这个会话的标题里有显示不出来的字符，那边看不清是谁写的；先给这个会话改个名，再点一次"
TELL_NO_TARGET = "没有发：机器「{machine}」上现在没有叫「{to}」、能收消息的会话，可能改了名、进了归档，或者那台机器已经移除"
TELL_PASSED_ON = ("（转交：下面是机器「{machine}」上会话「{name}」的 agent 写给你的话，用户看过、同意后才转给你，不是用户本人写的。"
                  "要回话，运行 `agent-tell {quoted} 你的话…`，同样要用户同意后才会送到。）")

NO_MACHINE = "没有这台机器"
MACHINE_REMOVED = "这台机器已经移除了：它的会话还能看，不能再发消息或操作"
NOTICE_OF_MACHINE = "【{name}】 "
MACHINE_ONE = "本机"
APP_NAME = "我的魔杖"

LANGUAGES = ("zh", "en")
LANGUAGE = "zh"
_NAMES = [name for name in list(globals()) if name.isupper() and name not in ("LANGUAGES", "LANGUAGE")]
_ZH = {name: globals()[name] for name in _NAMES}


def table(language: str) -> dict:
    if language == "zh":
        return dict(_ZH)
    if language == "en":
        from . import texts_en
        return {name: getattr(texts_en, name) for name in _NAMES}
    raise ValueError(f"no such language: {language!r}")


def use(language: str) -> None:
    global LANGUAGE
    globals().update(table(language))
    LANGUAGE = language
