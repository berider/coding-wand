




import * as EN from './texts_en.js';

export const T = {
  appName: '我的魔杖',


  boot: '正在打开…',
  bootFailed: '连不上服务器。',
  retry: '重试',


  searchPlaceholder: '搜索标题或目录',
  searchLabel: '搜索会话',
  searchOff: '关闭搜索',
  searchClear: '清空搜索',
  menu: '菜单',
  newConversation: '新建会话',
  listLoading: '正在加载…',
  listEmpty: '还没有会话。',
  listEmptyHint: '点右上角的“＋”新建一个。',
  listNoMatch: '没有匹配的会话。',
  busy: '运行中',
  busyAway: 'Bot 不在线',
  unread: '有新消息',
  untitled: '（无标题）',
  noBackend: '未绑定',
  noDirectory: '没有目录',


  back: '返回',
  nothingOpen: '选一个会话，或新建一个。',
  threadLoading: '正在加载消息…',
  threadEmpty: '还没有消息。在下面写第一句。',
  threadStart: '会话开始',
  olderLoading: '正在加载更早的消息…',
  newBelow: '↓ 新消息',
  copy: '复制',
  copied: '已复制',
  copyFailed: '没能复制，请长按选中文字复制。',

  newSubdirs: '下面的目录',
  newSubdirsOf: '「{name}」下面的目录：',
  newSubdirsUp: '↑ 上一级',
  newSubdirsLoading: '正在列出…',
  newSubdirsNone: '下面没有目录。',
  newSubdirsCut: '目录太多，只列出了前面一部分；没列出的可以直接接着打名字。',

  sound: '提醒音（别的会话有回答时）',
  soundOn: '开',
  soundOff: '关',

  theme: '外观',
  themeSystem: '跟随系统',
  themeLight: '浅色',
  themeDark: '深色',

  archiveList: '归档的会话',
  archiveLoading: '正在读取…',
  archiveNone: '归档里没有会话。',
  archiveOut: '取出',
  archivedOut: '已取出：{title}',

  archiveDeleteIn: '{days} 天后删除',
  archiveDeleteSoon: '1 天内删除',

  fork: '分叉',
  forkTitle: '分叉出一个新会话',
  forkHint: '从这里分出去，接着现在的上下文另开一条线。标题可以不填，默认是「{title} 支线」。',
  forkOk: '分叉',

  workerMark: 'w{n}',

  workerOf: '「{title}」的 worker',
  workerOfNobody: 'Bot 派出的 worker',

  foldCount: '🧰 {n} 个 worker',
  foldRunning: '{n} 个在跑',

  pin: '置顶',
  unpin: '取消置顶',
  pinned: '已置顶',

  searchInMessages: '在消息里找「{q}」',
  searchTitle: '搜索消息和文件',
  searchTextHint: '几个词用空格隔开',
  searchFileHint: '文件名；空着就全列出来',
  searchGo: '找',
  searchHere: '在这个会话里找',
  searchWhere: '在哪里找',
  searchEverywhere: '所有会话',
  searchThisOne: '这个会话',
  searchArchived: '归档的也找',
  searchWhat: '找什么',
  searchMessages: '消息',
  searchFiles: '文件',
  searchShow: '在会话里看',
  searchRunning: '正在找…',
  searchNone: '没有找到。',
  searchCut: '没查完：更早的还没看。',
  searchGoOn: '继续找',
  searchMore: '更多',
  searchFromMe: '我',
  searchFromBot: 'Bot',
  searchTooLong: '最多 {most} 个字。',
  searchGone: '那条消息找不到了，这里是最新的消息。',
  toNewest: '↓ 回到最新',

  messageMenu: '这条消息的操作',
  copyWhole: '复制全文',
  enlarge: '放大看',

  preview: '预览',
  previewLoading: '正在打开…',
  download: '下载',
  previewTooLarge: '文件太大，不在这里打开。可以下载后再看。',
  previewGone: '这个文件已经不在了，或者你不能再看它。',
  previewUnreadable: '这个文件在这里打不开。可以下载后再看。',
  previewEmpty: '这个文件里没有内容。',
  previewPassword: '这个 PDF 有密码，在这里打不开。可以下载后再看。',
  previewPage: '第 {n} 页，共 {total} 页',
  previewPageFailed: '这一页显示不出来。',
  previewSimple: '这里只显示内容，不是原来的版式。要看原样，请下载。',
  previewNoPicture: '［有一张图在这里显示不了］',
  copiedWhole: '已复制全文',
  hiddenDropped: '已去掉 {n} 个看不见的字符（零宽字符、方向标记之类），其余照原文。',
  quoteReply: '引用回复',
  resend: '再发一次',
  resendAsk: '再发一次这条命令？',

  forwardTo: '转发到…',
  forwardFrom: '（转自「{title}」）',
  forwardFind: '按标题找会话',
  forwardNone: '没有可以转发到的会话。',
  forwardText: '要转发的内容（可以改）',
  forwardPick: '先在上面选一个会话。',
  forwardTooLong: '太长了：{n} 字，最多 {max} 字。请删掉 {over} 字再发。',
  forwarded: '已转发到「{title}」',
  forwardedAway: '已转发到「{title}」，{away}',
  spoiler: '展开',
  cardLive: '进行中',
  cardDone: '进度记录',
  youPressed: '你点了：{label}',
  sending: '正在发送…',
  sendFailed: '没发出去',



  askMark: '❓',
  askTitle: '待你处理',
  askCount: '{n} 件',
  askButtonLabel: '待你处理 {n} 件，点开看',
  askRowLabel: '有 {n} 件事等你处理',
  askOld: '这张「待你处理」换成了下面更新的一张',
  askWithContext: '连同当时说的话一起看',
  askChooseHint: '每件点一个选项，再一起发送',
  askWriteHere: '这件没有选项，点这里写回答',
  askSendChosen: '发送回答',
  askSendChosenN: '发送回答（已选 {n} 件）',
  askPanel: '待你处理，和这一轮说过的话',
  askSaid: '这一轮说过的话',
  askNone: '现在没有等你处理的事。',
  askNotLoaded: '等你处理的那张卡片不在已加载的消息里，回到会话往上翻或回到最新可以看到。',
  askSaidNone: '这一轮还没有说过什么。',
  askContext: '当时说的',
  askWhere: '进度第 {n} 条',
  askWhereAt: '进度第 {n} 条 · {at}',
  askJump: '跳到原处',
  askJumpGone: '原来那条消息找不到了。',
  askWrite: '或者直接写回答',
  askWriteOnly: '写下你的回答',
  askSaidEntry: '第 {n} 条',
  askSaidStatus: '状态',

  tellOk: '发送',
  tellNo: '不发',
  tellHead: '📨 第 {n} 条 · 转给「{to}」',
  tellHeadMachine: '📨 第 {n} 条 · 转给「{to}」（机器「{machine}」）',
  tellWaiting: '等你同意',
  tellRemoved: '机器已移除，发不了',
  tellSent: '已发送',
  tellSentAt: '已发送 · {at}',
  tellNotSent: '没有发',
  tellNotSentWhy: '没有发：{why}',
  tellCaption: '要转交的原文，一字不差：',



  unboundText: '这个会话没有建成：Bot 没有给它接上 CLI 的会话，原因在上面。',
  retrying: '正在重试…',
  delete: '删除',
  deleteAsk: '删除这个会话？它会被归档，不再出现在列表里。',
  conversationArchived: '这个会话已经归档了。',
  ok: '确定',


  noticesMark: '通',
  noticesName: 'Bot 的通知',
  noticesLine: '这里是 Bot 的通知（CLI 版本变化、登录快到期之类），不是会话，不能在这里发消息。',



  boardMark: '板',
  boardName: '留言板',
  boardLast: '{machine}：{text}',
  boardLine: '留言板只读。要让某个会话来写、来看，先把它放进来：在那个会话里发「/board {name}」',
  boardAll: '所有会话',
  boardEmpty: '还没有消息。',
  boardStart: '留言板开始',
  boardRename: '给留言板改名',
  boardArchiveAsk: '归档这个留言板？它不再出现在列表里，agent 也不能再看、再写；可以从归档里取出来。',
  newBoard: '新建留言板',
  newBoardHint: '建好以后，把要用它的会话放进来（在那个会话里发「/board 名字」），那个会话才能来写、来看。',


  convMenu: '会话菜单',
  convInfo: '会话信息',
  rename: '改名',
  renameTitle: '给会话改名',
  archive: '归档',
  archiveAsk: '归档这个会话？它不再出现在列表里，CLI 那边的会话记录还留着。',
  infoLoading: '正在读取…',
  infoUnbound: '这个会话没有接上 CLI 的会话。',
  infoFailed: '没读到 Bot 那边的信息：{why}',
  infoBackend: 'CLI',
  infoCwd: '目录',
  infoModel: '模型',
  infoEffort: '思考强度',
  infoPermission: '权限',
  infoContext: '上下文',
  infoContextOf: '{used} / {limit}（{percent}%）',
  infoKeepalive: '保温',
  infoAccount: '账号',
  infoState: '状态',
  infoQueued: '排队',
  infoQueuedN: '{n} 条',
  infoSessionId: 'CLI 会话 ID',


  inputPlaceholder: '写消息，或 / 选命令',
  send: '发送',
  stop: '停止',
  stopping: '正在停止…',
  tooLong: '消息太长了（最多 {max} 字），请分几次发。',


  more: '更多',
  composerGrow: '放大输入框',
  composerShrink: '缩回输入框',
  toolsTitle: 'Bot 的命令',
  toolsNote: 'CLI 自己的命令：在输入框里打 / 选。',
  toolsLoading: '正在读取…',
  toolsEmpty: '这个会话里没有可用的 Bot 命令。',
  toolsFailed: '没读到：{why}',
  buttonsCustom: '我的按钮',
  buttonsOther: '其他',
  needsCode: '要验证码',
  needsCodeLabel: '{label}（要验证码）',
  run: '执行',
  sendFile: '让 Bot 发这个文件',
  sendAsked: '已让 Bot 发这个文件。',
  sendPlaceholder: '名字里的几个字，或文件路径',
  sendNoPick: '列表里没有。写的是文件路径就直接执行。',

  boardIn: '本会话在里面，点一下移出',
  boardOut: '点一下放进来',
  boardNoPick: '没有这个名字的留言板。',
  argsRequired: '这一项要填',
  sendThis: '发送这段内容？',
  closeAsk: '解除绑定？这个会话就不再连着 CLI 的会话了（CLI 那边的记录还在，机主可以再接上）。',
  discardAsk: '放弃还没送给 CLI 的附件？',
  confirmRow: '确定要{label}？这一步做了就收不回。',
  codeTitle: '需要验证码',
  codeNote: '这一步要先输入验证器 App 里现在的 6 位数字。',
  codePlaceholder: '6 位数字',
  codeLabel: '验证码',
  confirm: '确认',
  verifying: '正在验证…',


  attachFile: '从这台设备选文件或图片…',
  attachmentsLabel: '要发的文件',
  uploadRetry: '重传',
  uploadFailed: '没传上去',
  uploadFailedWhy: '“{name}”没传上去：{why}',
  uploadTooLarge: '“{name}”太大了，最大 {max}。',
  uploadRemove: '去掉 {name}',
  uploadRemoveTitle: '去掉这个文件',
  uploadUnnamed: '文件',
  uploadsGoing: '文件还在上传，传完再发。',
  uploadsLeft: '没传上去的文件没有一起发，可以点「重传」。',
  dropHere: '松开，把文件加到这条消息里',


  voice: '语音',
  voiceText: '（语音消息）',
  voiceTooShort: '说话时间太短，没有发。',
  voiceNoPermission: '没有麦克风权限，用不了语音。请在手机或浏览器的设置里给这个页面打开麦克风。',
  voiceNoMic: '这台设备没有麦克风。',
  voiceFailed: '录音没有成功，请再试一次。',


  historyOpen: '更早的记录',
  historyMore: '再往前',
  historyLoading: '正在读取…',
  historyStart: 'CLI 的记录到头了。',
  historyNone: 'CLI 那边没有更早的记录。',
  historyFailed: '没读到：',
  historyCaption: '以上是 CLI 自己的会话记录，以下是这里的消息',
  historyCut: '太长，只显示了前面一部分',


  usage: '用量',
  refresh: '刷新',
  usageLoading: '正在读取…',
  usagePendingOld: '正在读取新的，下面是上一次读到的（{time}）。',
  usageWaited: '已等 {n} 秒。',
  usageStill: '等了两分钟还没读完。点「刷新」再读一次。',
  usageStillOld: '等了两分钟，新的还没读完；下面是上一次读到的（{time}）。点「刷新」再读一次。',
  usageAt: '读取于 {time}',
  usageFailed: '没读到：',


  releaseRow: '版本',
  releaseInstalled: '现在的版本 {id}',
  releaseNotInstalled: '这不是安装好的版本',
  releaseLoading: '正在读取…',
  releaseReadFailed: '没读到：',
  releaseLatest: '已是最新',
  releaseNew: '有 {n} 个新提交',
  releaseAgents: '这些说明是 agent 写的，不是代码审查',
  releaseMore: '还有更多',
  releaseDiverged: 'main 不是从现在这版接着改的',
  releaseBotAway: 'Bot 不在',
  releaseBotTimeout: 'Bot 没有及时回答，可以点「刷新」再试',
  releaseNotSet: '没有设置代码目录',
  releaseUnreadable: '读不出来',
  releaseByHand: '要装新版本，请到控制台所在的服务器上用终端安装。',
  releaseGo: '发布 {id}',
  releaseBack: '退回上一版 {id}',
  releaseBackNote: '退回只换程序，不会撤销新版本对数据做过的改动',
  releaseBusy: '有 {n} 个任务在跑，发布会打断它们，仍然发布？',
  releaseBusyYes: '仍然发布',
  releaseBackBusy: '有 {n} 个任务在跑，退回会打断它们，仍然退回？',
  releaseBackYes: '仍然退回',
  releaseAsked: '等机器接手…',
  releaseRunning: '正在安装，页面会断开一会儿…',
  releaseDone: '已更新到 {id}',
  releaseFailedBack: '没装上，已回到原来的版本',
  releaseFailedStuck: '没装上，也没能回到原来的版本：请到终端处理',
  releaseFailed: '没装上',
  releaseRefused: '机器没有接受这次发布',
  releaseExpired: '机器没有接手这次发布（10 分钟内没有动静）',
  releaseTail: '看输出',
  releaseTailHide: '收起输出',


  sessionEnds: '这台设备的登录还有 {days} 天到期，输入一次验证码就延长',
  sessionEndsSoon: '这台设备的登录今天到期，输入一次验证码就延长',
  sessionExtended: '登录已延长。',
  deviceEnrolled: '新设备已登记：{name}',
  deviceUnnamed: '（没有名字）',


  commandsLabel: '命令',
  commandsCaption: 'CLI 的命令',
  commandsCaptionHint: 'Bot 的命令在左边的 ＋ 里',
  commandsLoading: '正在读取命令…',
  commandsNone: '这个 CLI 还没有报告命令。',
  commandsNoneToOffer: '这个 CLI 没有能在这里用的命令。',
  commandsNoMatch: '没有匹配的命令。',
  commandsAway: 'Bot 没有连接，读不到命令。',
  commandsLate: 'Bot 没有及时回答，命令没读到；把 / 删掉再输一次，会重新读。',
  commandsFailed: '命令没读到。',


  newTitle: '新建会话',
  newBackend: '用哪个 CLI',
  newCwd: '工作目录',
  newCwdPlaceholder: '在下面选，或者直接填',
  newName: '标题（可不填）',
  newNamePlaceholder: '不填就由服务器起名',
  newCwdMissing: '请填工作目录。',
  cancel: '取消',
  create: '新建',
  creating: '正在新建…',
  newTabNew: '新建',
  newTabAttach: '接着已有的会话',
  newDirs: '可以选的目录',
  newDirRoot: '根目录',
  newChoicesLoading: '正在读取可以选的目录…',
  newChoicesFailed: 'Bot 没有连上，读不到可以选的目录和模型；目录可以直接填。',
  newChoicesStale: 'Bot 没有连上，下面是上次读到的；目录也可以直接填。',
  newChoicesLate: 'Bot 没有及时回答，没读到可以选的目录和模型；目录可以直接填，关掉再打开会重新读。',
  newChoicesLateStale: 'Bot 没有及时回答，下面是上次读到的；目录也可以直接填，关掉再打开会重新读。',
  newNoDirs: '还没有用过的目录，请直接填。',
  newModel: '模型',
  newEffort: '思考强度',
  newDefault: '默认',
  attach: '接上',
  attaching: '正在接上…',
  attachNote: '这台机器上 CLI 已有的会话（终端里、IDE 里开的也算），选一个接着聊。已经接在别的会话上的不列出。',
  attachSearch: '搜索标题或目录',
  attachBackend: '哪个 CLI',
  attachAll: '全部 CLI',
  attachLoading: '正在读取…',
  attachNone: '没有可以接上的会话。',
  attachStillReading: 'Bot 还在读会话记录，点「更多」接着找。',
  attachFailed: '没读到：',
  attachMore: '更多',


  menuPerson: '用户 ID：{id}',
  menuDevice: '设备：{device}',
  menuAuth: '设备与登录',
  menuVersion: '页面 {version}',
  close: '关闭',
  textSize: '字号',


  dateThisYear: '{month}月{day}日',
  dateOtherYear: '{year}年{month}月{day}日',


  reconnecting: '连接断了，正在重连…',
  botAway: 'Bot 不在线，消息会先存着',
  storedAway: '已存下，等 Bot 上线',
  networkError: '网络不通，请稍后再试。',
  unknownError: '出错了，请再试一次。',
  conversationGone: '这个会话不在了。',

  machine: '机器',
  machines: '机器',
  machineAwayMark: '不在线',
  machineRemovedMark: '已移除',
  machineAwayOption: '{name}（不在线）',
  botAwayOn: '「{name}」的 Bot 不在线，消息会先存着',
  machineRemoved: '这台机器已经移除：这个会话只能查看，不能再发消息。',
  newMachineAway: '这台机器的 Bot 不在线，现在没有可以选的目录和会话。',
  menuVersionHere: '这是本服务器的版本',
  noMachine: '还没有可以用的机器：在控制台所在的服务器上用 add-machine 加一台，再用 add-person --machine 给出目录。',
};




export const ACTION_LABELS = {
  new: '新建会话',
  attach: '接上已有会话',
  rename: '改名',



  stop: '停止',
  status: '状态',
  model: '模型',
  effort: '思考强度',
  permission: '权限',
  keepalive: '保温',
  queue: '排队',
  btw: '旁问',
  review: '代码审查',
  language: 'Bot 的语言',
  close: '解除绑定',
  tell: '转交的消息',
  board: '留言板',
  context: '上下文',
  compact: '压缩',
  autocompact: '自动压缩',
  recap: '回顾',
  rewind: '回退',
  diff: '改了什么',
  restore: '恢复文件',
  files: '发过的文件',
  send: '让 Bot 发文件给我',
  discard: '放弃待送附件',
  usage: '用量',
  account: '账号',
  sessions: '本机会话',
  find: '搜索',
  restart: '重启 Bot',
  upgrade: '升级',
  help: '帮助',
};


export const TEXT_SIZE_LABELS = { small: '小', standard: '标准', large: '大', xlarge: '特大' };


export const BUTTON_GROUPS = {
  session: '这个会话',
  context: '上下文和回合',
  files: '文件',
  instance: 'Bot 和这台机器',
};


export const REACTION_LABELS = {
  hourglass: '排队中',
  eyes: '处理中',
  check: '已完成',
  cross_mark: '失败了',
  stop_button: '已停止',
  book: '已读入正在运行的任务',
};


export const KEEPALIVE_LABELS = { on: '开', off: '关', paused: '暂停中', unavailable: '这个 CLI 不支持' };
export const STATE_LABELS = { idle: '空闲', queued: '排队中', running: '运行中' };


export function t(key, params) {
  const template = Object.prototype.hasOwnProperty.call(T, key) ? T[key] : key;
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, function (whole, name) {
    return Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : whole;
  });
}

const learned = {};


export function learnActionLabels(labels) {
  Object.keys(labels || {}).forEach(function (name) {
    if (typeof labels[name] === 'string' && labels[name]) learned[name] = labels[name];
  });
}

export function actionLabel(action) {
  const name = String(action || '');

  if (Object.prototype.hasOwnProperty.call(learned, name)) return learned[name];
  return Object.prototype.hasOwnProperty.call(ACTION_LABELS, name) ? ACTION_LABELS[name] : name;
}



export const PREVIEW_WORDS = ['预览', 'preview'];


export const WORKER_STATES = { running: '在跑', done: '完成', failed: '出错', stopped: '已停', full: '额度满，等你' };





const TABLES = { T: T, ACTION_LABELS: ACTION_LABELS, TEXT_SIZE_LABELS: TEXT_SIZE_LABELS, BUTTON_GROUPS: BUTTON_GROUPS,
  REACTION_LABELS: REACTION_LABELS, KEEPALIVE_LABELS: KEEPALIVE_LABELS, STATE_LABELS: STATE_LABELS,
  WORKER_STATES: WORKER_STATES };
const ZH = {};
Object.keys(TABLES).forEach(function (name) { ZH[name] = Object.assign({}, TABLES[name]); });

let current = 'zh';


export function language() { return current; }


export function setLanguage(lang) {
  current = lang === 'en' ? 'en' : 'zh';
  const from = current === 'en' ? EN : ZH;
  Object.keys(TABLES).forEach(function (name) {
    const table = TABLES[name];
    Object.keys(table).forEach(function (key) {
      if (Object.prototype.hasOwnProperty.call(from[name] || {}, key)) table[key] = from[name][key];
    });
  });
}
