

BAD_REQUEST = "请求不对"
BAD_ORIGIN = "请求来源不对"
TOO_LARGE = "请求太大"
NOT_FOUND = "没有这个地址"
NO_METHOD = "不支持的请求方法"
INTERNAL = "服务器内部错误"
LOGIN = "这台设备还没有登记，或者登记已经失效"
REVERIFY = "请输入验证器里的 6 位验证码"
DENIED = "没能登记：链接或验证码不对，链接用过了、过期了，或者试的次数太多。请重新生成链接再试。"
BAD_CODE = "验证码不对。连续错 5 次，这台设备会被下线。"
LOCKED = "验证码错的次数太多，请过一刻钟再试"
TOO_MANY = "尝试次数太多，请过十分钟再试"
NO_DEVICE = "没有这台设备"
DEVICE_UNNAMED = "未命名设备"
PAGE_NEEDS_JS = "这个页面需要 JavaScript。"
PAGE_CLOSED = "这台设备还没有登记。请在已经登记的设备上生成一个一次性链接，再在这里打开。"


CLI_NO_DB = "没有这个数据库文件：{path}（第一次用请先 add-user）"
CLI_BAD_NAME = "名字只能用字母、数字、汉字和 _ - .，最多 32 个字"
CLI_NAME_TAKEN = "已经有 {name} 了（要换验证器密钥用 reset-totp）"
CLI_NO_USER = "没有 {name} 这个人"
CLI_USER_LOCKED = "{name} 被锁定了，先 unlock"
CLI_NO_ORIGIN = "不知道网站地址：服务还没有用这个数据库启动过，请加 --origin https://…"
CLI_BAD_ORIGIN = "网站地址不对：要写成 https://域名 这样"
CLI_NO_DEVICE = "没有编号 {id} 的设备"
CLI_ADDED = "已添加 {name}（{role}）。"
CLI_RESET = "{name} 的验证器密钥已更换，原来的 {count} 台设备已下线，没用过的链接已作废。"
CLI_SECRET_INTRO = "用验证器 App 扫下面的二维码，或手动输入密钥。只显示这一次："
CLI_SECRET = "密钥：{secret}"
CLI_URI = "地址：{uri}"
CLI_NO_QR = "（没有找到 qrencode，所以没有二维码；把上面的地址或密钥手动输入验证器即可）"
CLI_LINK = "给 {name} 的一次性链接（{minutes} 分钟内有效，只能用一次，打开后还要输入验证码）："
CLI_REVOKED = "设备 {id} 已下线。"
CLI_LOGGED_OUT = "{count} 台设备已下线，没用过的链接已作废。"
CLI_LOCKED = "{name} 已锁定，{count} 台设备已下线。"
CLI_UNLOCKED = "{name} 已解锁。"
CLI_NOBODY = "还没有人。"
CLI_NO_DEVICES = "没有已登记的设备。"
CLI_NO_AUDIT = "还没有记录。"
CLI_STATE_OK = "正常"
CLI_STATE_LOCKED = "已锁定"
CLI_STATE_WAIT = "验证码暂停到 {time}"
CLI_EXPIRED = "（已过期）"
CLI_USERS_HEAD = "编号  名字  角色  状态  设备数  添加时间"
CLI_DEVICES_HEAD = "设备编号  人  设备名  登记时间  最近使用  到期  浏览器"
CLI_AUDIT_HEAD = "时间  人  设备  来源  动作  详情"
CLI_ACTION = "（{action}）"

ACTIONS = {
    "add-user": "添加了人",
    "reset-totp": "更换验证器密钥",
    "lock": "锁定",
    "unlock": "解锁",
    "locked": "验证码连错，暂停",
    "link": "生成了链接",
    "enroll": "登记了设备",
    "enroll-refused": "登记被拒绝",
    "verify": "验证码通过",
    "code-wrong": "验证码错误",
    "device-out": "验证码连错，设备下线",
    "revoke": "移除了设备",
    "logout": "退出了设备",
    "logout-all": "全部设备下线",
    "expired": "登记过期",
}

LANGUAGES = ("zh", "en")
LANGUAGE = "zh"
HTML_LANG = {"zh": "zh-CN", "en": "en"}
_NAMES = [name for name in list(globals()) if name.isupper() and name not in ("LANGUAGES", "LANGUAGE", "HTML_LANG")]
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
