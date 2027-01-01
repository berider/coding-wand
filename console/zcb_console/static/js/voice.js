






import { oggOpus } from './oggopus.js';
import { T } from './texts.js';
import { $, show } from './ui.js';

export const MAX_MS = 120000;
export const MIN_MS = 1000;
export const BITRATE = 16000;
const TYPES = ['audio/webm;codecs=opus', 'audio/mp4;codecs=opus', 'audio/mp4'];
const CONSTRAINTS = { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } };

function pad(n) { return (n < 10 ? '0' : '') + n; }


export function chooseType(isTypeSupported) {
  for (let i = 0; i < TYPES.length; i++) {
    try {
      if (isTypeSupported(TYPES[i])) return TYPES[i];
    } catch (e) {  }
  }
  return '';
}




export function voiceName(date, type) {
  return 'voice-' + date.getFullYear() + pad(date.getMonth() + 1) + pad(date.getDate()) + '-' +
    pad(date.getHours()) + pad(date.getMinutes()) + pad(date.getSeconds()) +
    (String(type).indexOf('audio/mp4') === 0 ? '.m4a' : '.webm');
}



export function toOgg(file) {
  return Promise.resolve().then(function () { return file.arrayBuffer(); }).then(function (bytes) {
    const ogg = oggOpus(new Uint8Array(bytes));
    return ogg ? new File([ogg], file.name.replace(/\.[^.]*$/, '') + '.ogg', { type: 'audio/ogg' }) : file;
  }).catch(function () { return file; });
}


export function clockText(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return Math.floor(s / 60) + ':' + pad(s % 60);
}


export function longEnough(ms) {
  return ms >= MIN_MS;
}




export function rightButton(available, text, attachments) {
  if (!available || String(text || '').trim()) return 'send';
  return attachments ? 'both' : 'voice';
}


export function micError(err) {
  const name = err && err.name;
  if (name === 'NotAllowedError' || name === 'SecurityError') return T.voiceNoPermission;
  if (name === 'NotFoundError') return T.voiceNoMic;
  return T.voiceFailed;
}



export function initVoice(deps) {
  const el = { button: $('voice-button'), row: $('composer'), bar: $('voice-bar'), clock: $('voice-clock'),
    cancel: $('voice-cancel'), send: $('voice-send') };
  const media = navigator.mediaDevices;
  const type = typeof window.MediaRecorder === 'function' && typeof window.MediaRecorder.isTypeSupported === 'function' &&
    media && typeof media.getUserMedia === 'function'
    ? chooseType(function (t) { return window.MediaRecorder.isTypeSupported(t); }) : '';
  let rec = null;

  function showBar(on) {
    show(el.row, !on);
    show(el.bar, on);
  }

  function release(session) {
    if (session.stream) session.stream.getTracks().forEach(function (track) { track.stop(); });
  }

  function start() {
    const conversation = deps.conversation();
    if (rec || !type || conversation === null) return;
    const session = { conversation: conversation, stream: null, recorder: null, chunks: [], started: 0, ticker: 0, send: false };
    rec = session;
    let asking;
    try {
      asking = media.getUserMedia(CONSTRAINTS);
    } catch (e) {
      asking = Promise.reject(e);
    }
    asking.then(function (stream) {
      session.stream = stream;
      if (rec !== session) {
        release(session);
        return;
      }
      const recorder = new MediaRecorder(stream, { mimeType: type, audioBitsPerSecond: BITRATE });
      session.recorder = recorder;
      recorder.addEventListener('dataavailable', function (event) { if (event.data && event.data.size) session.chunks.push(event.data); });
      recorder.addEventListener('stop', function () { stopped(session); });
      recorder.addEventListener('error', function () { failed(session, null); });
      recorder.start();
      session.started = Date.now();
      showBar(true);
      tick();
      session.ticker = setInterval(tick, 250);
    }).catch(function (err) { failed(session, err); });
  }

  function failed(session, err) {
    if (rec !== session) {
      release(session);
      return;
    }
    finish(false);
    deps.toast(micError(err));
  }

  function tick() {
    if (!rec || !rec.started) return;
    const gone = Date.now() - rec.started;
    el.clock.textContent = clockText(Math.min(gone, MAX_MS));
    if (gone >= MAX_MS) finish(true);
  }


  function finish(send) {
    const session = rec;
    if (!session) return;
    rec = null;
    clearInterval(session.ticker);
    showBar(false);
    el.clock.textContent = clockText(0);
    if (send && session.started && !longEnough(Date.now() - session.started)) {
      deps.toast(T.voiceTooShort);
      send = false;
    }
    session.send = send && session.started > 0;
    if (session.recorder && session.recorder.state !== 'inactive') session.recorder.stop();
    release(session);
  }

  function stopped(session) {

    if (rec === session) return failed(session, null);
    if (!session.send || !session.chunks.length) return;
    const blob = new Blob(session.chunks, { type: session.recorder.mimeType || type });
    toOgg(new File([blob], voiceName(new Date(), type), { type: type.split(';')[0] }))
      .then(function (file) { deps.deliver(session.conversation, file); });
  }

  el.button.addEventListener('click', start);
  el.cancel.addEventListener('click', function () { finish(false); });
  el.send.addEventListener('click', function () { finish(true); });

  document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'hidden') finish(false); });

  return {
    available: type !== '',

    cancel: function () { finish(false); },
  };
}
