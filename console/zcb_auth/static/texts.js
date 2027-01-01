


const ZH = {

  enrollTitle: "登记这台设备",
  enrollLead: "打开手机上的验证器 App，输入它现在显示的 6 位验证码。登记之后，这台设备只要 30 天内用过就不用再登记；从最近一次输验证码算起，最长 90 天要重新登记一次。",
  enrollNoToken: "这个链接不完整，或者已经打开过一次。请在已经登记的设备上重新生成一个链接。",
  code: "验证码",
  codePlaceholder: "6 位数字",
  deviceName: "给这台设备起个名字",
  deviceDefault: "我的设备",
  enroll: "登记",
  working: "请稍候…",

  closedTitle: "这台设备还没有登记",
  closedLead: "这里没有密码，也没有登录框。要用这台设备，需要一个一次性链接，再加上验证器里的验证码。",
  closedHowDevice: "在一台已经登记的设备上打开「设备与登录」，点「添加新设备」，把生成的链接发到这台设备上打开。",
  closedHowServer: "没有已登记的设备时，在服务器上用命令生成链接。",
  closedNote: "链接 10 分钟内有效，只能用一次。",

  devicesTitle: "设备与登录",
  back: "返回",
  signedInAs: "登录的人：",
  myDevices: "我的设备",
  othersDevices: "的设备",
  current: "本机",
  enrolled: "登记于 ",
  lastUsed: "最近使用 ",
  remove: "移除",
  removeConfirm: "移除这台设备？它会立刻下线，要再用就得重新登记。",
  addDevice: "添加新设备",
  linkLabel: "一次性链接",
  linkLead: "在新设备上打开这个链接，再输入验证码。{minutes} 分钟内有效，只能用一次；不要发给别人。",
  copy: "复制链接",
  copied: "已复制",
  hide: "收起",
  logout: "退出本设备",
  logoutConfirm: "退出本设备？要再用就得重新登记。",
  logoutAll: "全部设备下线",
  logoutAllConfirm: "所有设备（包括这一台）都会下线，没用过的链接也会作废。之后要在服务器上重新生成链接。继续吗？",
  codeLead: "这一步需要验证器里的 6 位验证码。",
  confirm: "确认",
  cancel: "取消",

  offline: "连不上服务器，请检查网络后再试。",
  failed: "没有成功，请再试一次。",
};

const EN = {

  enrollTitle: "Add this device",
  enrollLead: "Open the authenticator app on your phone and enter the 6-digit code it’s showing now. After that, this device stays signed in as long as you use it at least once every 30 days. 90 days after the last code you typed, you’ll have to add it again.",
  enrollNoToken: "This link is incomplete, or it’s already been opened once. Make a new one on a device that’s already set up.",
  code: "Code",
  codePlaceholder: "6 digits",
  deviceName: "Name this device",
  deviceDefault: "My device",
  enroll: "Add this device",
  working: "Just a moment…",

  closedTitle: "This device isn’t set up yet",
  closedLead: "There’s no password to type here. To use this device, you need a one-time link and a code from your authenticator app.",
  closedHowDevice: "Got another device that’s already set up? Open “Devices and sign-in” there and tap “Add a device”. Then open the link it gives you on this device.",
  closedHowServer: "No device set up yet? Make the link with a command on the server.",
  closedNote: "A link works once, and only for 10 minutes.",

  devicesTitle: "Devices and sign-in",
  back: "Back",
  signedInAs: "Signed in as ",
  myDevices: "My devices",
  othersDevices: "’s devices",
  current: "this one",
  enrolled: "added ",
  lastUsed: "last used ",
  remove: "Remove",
  removeConfirm: "Remove this device? It’s signed out straight away, and you’ll have to add it again to use it.",
  addDevice: "Add a device",
  linkLabel: "One-time link",
  linkLead: "Open this link on the new device, then enter a code. It works once, and only for {minutes} minutes. Don’t send it to anyone else.",
  copy: "Copy link",
  copied: "Copied",
  hide: "Hide",
  logout: "Sign out this device",
  logoutConfirm: "Sign out this device? You’ll have to add it again to use it.",
  logoutAll: "Sign out all devices",
  logoutAllConfirm: "Sign out every device, including this one? Unused links stop working too. To get back in, you’ll have to make a new link on the server.",
  codeLead: "This step needs the 6-digit code from your authenticator app.",
  confirm: "Confirm",
  cancel: "Cancel",

  offline: "Can’t reach the server. Check your network and try again.",
  failed: "That didn’t work. Give it another try.",
};


export const T = document.documentElement.lang.startsWith("en") ? EN : ZH;



export function fill(root = document) {
  for (const element of root.querySelectorAll("[data-t]")) {
    element.textContent = T[element.dataset.t] || "";
  }
  for (const element of root.querySelectorAll("[data-t-placeholder]")) {
    element.placeholder = T[element.dataset.tPlaceholder] || "";
  }
}
