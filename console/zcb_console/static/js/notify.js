





export const SOUND_KEY = 'zcb.console.sound';


export function titleFor(name, count) {
  return count > 0 ? '(' + count + ') ' + name : name;
}


export function unreadCount(convs) {
  let count = 0;
  convs.forEach(function (conv) { if (conv && conv.unread && !conv.archived) count += 1; });
  return count;
}




export function isAnswer(data) {
  return !!data && data.from === 'bot' && (data.kind === '' || data.kind === undefined || data.kind === 'ask' || data.kind === 'tell');
}


export function shouldSound(on, data, openId, inFront) {
  return !!on && isAnswer(data) && !(inFront && data.conversation === openId);
}

export function readSound(storage) {
  try {
    return !!storage && storage.getItem(SOUND_KEY) === 'on';
  } catch (e) {
    return false;
  }
}

export function writeSound(storage, on) {
  try {
    if (!storage) return;
    if (on) storage.setItem(SOUND_KEY, 'on');
    else storage.removeItem(SOUND_KEY);
  } catch (e) {

  }
}



export function initSound() {
  let context = null;
  const sounded = new Set();

  function wake() {
    const Context = window.AudioContext || window.webkitAudioContext;
    if (!Context) return;
    if (!context) context = new Context();
    if (context.state === 'suspended') context.resume();
  }

  return {
    wake: wake,
    play: function (id) {
      if (sounded.has(id)) return false;
      sounded.add(id);
      window.__soundAsked = (window.__soundAsked || 0) + 1;
      if (!context || context.state !== 'running') return false;

      const now = context.currentTime;
      [[880, 0], [1320, 0.11]].forEach(function (note) {
        const osc = context.createOscillator();
        const gain = context.createGain();
        osc.type = 'sine';
        osc.frequency.value = note[0];
        gain.gain.setValueAtTime(0.0001, now + note[1]);
        gain.gain.exponentialRampToValueAtTime(0.18, now + note[1] + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + note[1] + 0.14);
        osc.connect(gain);
        gain.connect(context.destination);
        osc.start(now + note[1]);
        osc.stop(now + note[1] + 0.16);
      });
      window.__sounded = (window.__sounded || 0) + 1;
      return true;
    },
  };
}
