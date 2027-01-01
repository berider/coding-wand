

import { call, digits } from "./api.js";
import { T, fill } from "./texts.js";



const token = location.hash.slice(1);
history.replaceState(null, "", location.pathname);


window.addEventListener("hashchange", () => {
  if (location.hash.length > 1) location.reload();
});

const form = document.getElementById("form");
const code = document.getElementById("code");
const device = document.getElementById("device");
const submit = document.getElementById("submit");
const error = document.getElementById("error");


function guessName() {
  const agent = navigator.userAgent || "";
  let machine = "";
  if (/iPhone/.test(agent)) machine = "iPhone";
  else if (/iPad/.test(agent) || (/Macintosh/.test(agent) && navigator.maxTouchPoints > 1)) machine = "iPad";
  else if (/Android/.test(agent)) machine = "Android";
  else if (/Windows/.test(agent)) machine = "Windows";
  else if (/Macintosh/.test(agent)) machine = "Mac";
  else if (/CrOS/.test(agent)) machine = "Chromebook";
  else if (/Linux/.test(agent)) machine = "Linux";
  let browser = "";
  if (/Edg(e|A|iOS)?\//.test(agent)) browser = "Edge";
  else if (/Firefox\/|FxiOS\//.test(agent)) browser = "Firefox";
  else if (/Chrome\/|CriOS\//.test(agent)) browser = "Chrome";
  else if (/Safari\//.test(agent)) browser = "Safari";
  return [machine, browser].filter(Boolean).join(" ") || T.deviceDefault;
}

function show(message) {
  error.textContent = message;
  error.hidden = !message;
}

async function enroll(event) {
  event.preventDefault();
  const value = digits(code.value);
  if (value.length !== 6) {
    code.focus();
    return;
  }
  show("");
  submit.disabled = true;
  submit.textContent = T.working;
  const answer = await call("POST", "/auth/enroll", {
    token,
    code: value,
    device_name: device.value.trim() || guessName(),
  });
  if (answer.status === 200) {
    location.replace("/");
    return;
  }
  submit.disabled = false;
  submit.textContent = T.enroll;
  show(answer.data.error || T.failed);
  code.value = "";
  code.focus();
}

fill();
if (token) {
  device.value = guessName();
  code.addEventListener("input", () => { code.value = digits(code.value); });
  form.addEventListener("submit", enroll);
  form.hidden = false;
  code.focus();
} else {
  document.getElementById("no-token").hidden = false;
}
