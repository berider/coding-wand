

import { T } from "./texts.js";


export async function call(method, path, data) {
  const init = { method, headers: { "X-ZCB": "1" }, credentials: "same-origin", cache: "no-store" };
  if (data !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(data);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    return { status: 0, data: { error: T.offline, code: "OFFLINE" } };
  }
  let body = null;
  try {
    body = await response.json();
  } catch (error) {
    body = null;
  }
  if (body === null || typeof body !== "object") {
    body = response.ok ? {} : { error: T.failed, code: "" };
  }
  return { status: response.status, data: body };
}


export function digits(value) {
  return String(value).replace(/[^0-9]/g, "").slice(0, 6);
}
