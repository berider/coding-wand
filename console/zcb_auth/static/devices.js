


import { call, digits } from "./api.js";
import { T, fill } from "./texts.js";

const error = document.getElementById("error");
const linkPanel = document.getElementById("link-panel");
const linkUrl = document.getElementById("link-url");
const linkCopy = document.getElementById("link-copy");
const dialog = document.getElementById("code-dialog");
const codeForm = document.getElementById("code-form");
const code = document.getElementById("code");
const codeError = document.getElementById("code-error");
const codeCancel = document.getElementById("code-cancel");
const codeConfirm = document.getElementById("code-confirm");
let linkTimer = 0;

function show(message) {
  error.textContent = message;
  error.hidden = !message;
}

function when(seconds) {
  return new Date(seconds * 1000).toLocaleString("zh-CN", {
    year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}


function gone(answer) {
  if (answer.status !== 401) return false;
  location.replace("/auth/");
  return true;
}


function askCode() {
  return new Promise((resolve) => {
    const finish = (taken) => {
      codeForm.removeEventListener("submit", onSubmit);
      codeCancel.removeEventListener("click", onCancel);
      dialog.removeEventListener("cancel", onCancel);
      dialog.close();
      resolve(taken);
    };
    const onCancel = (event) => {
      event.preventDefault();
      finish(false);
    };
    const onSubmit = async (event) => {
      event.preventDefault();
      const value = digits(code.value);
      if (value.length !== 6) {
        code.focus();
        return;
      }
      codeConfirm.disabled = true;
      const answer = await call("POST", "/auth/verify", { code: value });
      codeConfirm.disabled = false;
      if (answer.status === 200) {
        finish(true);
        return;
      }
      if (gone(answer)) return;
      codeError.textContent = answer.data.error || T.failed;
      codeError.hidden = false;
      code.value = "";
      code.focus();
    };
    code.value = "";
    codeError.hidden = true;
    codeForm.addEventListener("submit", onSubmit);
    codeCancel.addEventListener("click", onCancel);
    dialog.addEventListener("cancel", onCancel);
    dialog.showModal();
    code.focus();
  });
}



async function withCode(action) {
  let answer = await action();
  if (answer.status === 403 && answer.data.code === "REVERIFY") {
    if (!(await askCode())) return null;
    answer = await action();
  }
  return answer;
}


function settled(answer) {
  if (answer === null) return false;
  if (answer.status === 200) {
    show("");
    return true;
  }
  if (!gone(answer)) show(answer.data.error || T.failed);
  return false;
}

async function remove(device) {
  if (!window.confirm(T.removeConfirm)) return;
  settled(await withCode(() => call("POST", "/auth/revoke", { device_id: device.id })));
  await load();
}

function deviceItem(device) {
  const item = document.createElement("li");
  const text = document.createElement("div");
  const name = document.createElement("div");
  name.className = "device-name";
  name.textContent = device.name;
  if (device.current) {
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = T.current;
    name.append(badge);
  }
  const times = document.createElement("div");
  times.className = "device-times";
  times.textContent = `${T.enrolled}${when(device.created)} · ${T.lastUsed}${when(device.last_used)}`;
  text.append(name, times);
  item.append(text);
  if (!device.current) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "small danger";
    button.textContent = T.remove;
    button.addEventListener("click", () => remove(device));
    item.append(button);
  }
  return item;
}

function render(state) {
  document.getElementById("who").textContent = state.user.name;
  document.getElementById("devices").replaceChildren(...state.devices.map(deviceItem));

  const others = document.getElementById("others");
  others.replaceChildren(...(state.others || []).map((other) => {
    const section = document.createElement("section");
    section.className = "card";
    const title = document.createElement("h2");
    title.textContent = other.user.name + T.othersDevices;
    const list = document.createElement("ul");
    list.className = "devices";
    list.append(...other.devices.map(deviceItem));
    section.append(title, list);
    return section;
  }));
}

async function load() {
  const answer = await call("GET", "/auth/state");
  if (gone(answer)) return;
  if (answer.status !== 200) {
    show(answer.data.error || T.failed);
    return;
  }
  render(answer.data);
}

function hideLink() {
  clearTimeout(linkTimer);
  linkPanel.hidden = true;
  linkUrl.value = "";
  linkCopy.textContent = T.copy;
}

async function addDevice() {
  const answer = await withCode(() => call("POST", "/auth/link"));
  if (!settled(answer)) return;
  hideLink();
  linkUrl.value = answer.data.url;
  document.getElementById("link-lead").textContent =
    T.linkLead.replace("{minutes}", String(Math.round(answer.data.expires_in / 60)));
  linkPanel.hidden = false;

  linkTimer = setTimeout(hideLink, answer.data.expires_in * 1000);
}

async function copyLink() {
  try {
    await navigator.clipboard.writeText(linkUrl.value);
  } catch (failure) {
    linkUrl.select();
    document.execCommand("copy");
  }
  linkCopy.textContent = T.copied;
}

async function logout() {
  if (!window.confirm(T.logoutConfirm)) return;
  await call("POST", "/auth/logout");
  location.replace("/auth/");
}

async function logoutAll() {
  if (!window.confirm(T.logoutAllConfirm)) return;
  if (settled(await withCode(() => call("POST", "/auth/logout-all")))) location.replace("/auth/");
}

fill();
code.addEventListener("input", () => { code.value = digits(code.value); });
document.getElementById("add").addEventListener("click", addDevice);
linkCopy.addEventListener("click", copyLink);
document.getElementById("link-hide").addEventListener("click", hideLink);
document.getElementById("logout").addEventListener("click", logout);
document.getElementById("logout-all").addEventListener("click", logoutAll);
load();
