



import test from 'node:test';
import assert from 'node:assert/strict';
import {
  chooseType, voiceName, clockText, longEnough, rightButton, micError, MAX_MS, MIN_MS, BITRATE,
} from '../../zcb_console/static/js/voice.js';
import { T, setLanguage } from '../../zcb_console/static/js/texts.js';

test('the type: WebM Opus first, then MP4 Opus, then MP4; none means no voice messages', () => {
  const only = (types) => (t) => types.indexOf(t) >= 0;
  assert.equal(chooseType(only(['audio/mp4', 'audio/webm;codecs=opus', 'audio/mp4;codecs=opus'])), 'audio/webm;codecs=opus');
  assert.equal(chooseType(only(['audio/mp4', 'audio/mp4;codecs=opus'])), 'audio/mp4;codecs=opus');
  assert.equal(chooseType(only(['audio/mp4'])), 'audio/mp4');
  assert.equal(chooseType(only(['audio/webm', 'audio/ogg;codecs=opus'])), '');
  assert.equal(chooseType(() => { throw new Error('old browser'); }), '');
});

test('the name: voice-<date>-<time>.webm, .m4a for an MP4 type', () => {
  assert.equal(voiceName(new Date(2030, 0, 2, 9, 5, 7), 'audio/webm;codecs=opus'), 'voice-20300102-090507.webm');
  assert.equal(voiceName(new Date(2030, 11, 25, 21, 47, 30), 'audio/mp4;codecs=opus'), 'voice-20301225-214730.m4a');
  assert.equal(voiceName(new Date(2030, 0, 2, 0, 0, 0), 'audio/mp4'), 'voice-20300102-000000.m4a');
});

test('the clock: minutes and two-digit seconds', () => {
  assert.equal(clockText(0), '0:00');
  assert.equal(clockText(999), '0:00');
  assert.equal(clockText(7400), '0:07');
  assert.equal(clockText(59999), '0:59');
  assert.equal(clockText(MAX_MS), '2:00');
  assert.equal(clockText(-5), '0:00');
});

test('the right-hand buttons: the microphone with no text, Send too with attachments; only where it works', () => {
  assert.equal(rightButton(true, '', 0), 'voice');
  assert.equal(rightButton(true, ' \n\t\u3000', 0), 'voice');
  assert.equal(rightButton(true, 'hello', 0), 'send');
  assert.equal(rightButton(true, '', 1), 'both');
  assert.equal(rightButton(true, ' ', 7), 'both');
  assert.equal(rightButton(true, 'hello', 2), 'send');
  assert.equal(rightButton(true, null, 0), 'voice');
  assert.equal(rightButton(false, '', 0), 'send');
  assert.equal(rightButton(false, '', 2), 'send');
  assert.equal(rightButton(false, 'hello', 2), 'send');
});

test('what a refused or failed microphone says, in the page\'s language', () => {
  for (const lang of ['zh', 'en']) {
    setLanguage(lang);
    assert.equal(micError({ name: 'NotAllowedError' }), T.voiceNoPermission);
    assert.equal(micError({ name: 'SecurityError' }), T.voiceNoPermission);
    assert.equal(micError({ name: 'NotFoundError' }), T.voiceNoMic);
    for (const err of [{ name: 'NotReadableError' }, { name: 'NotSupportedError' }, new Error('x'), null, undefined]) {
      assert.equal(micError(err), T.voiceFailed, String(err && err.name));
    }
    assert.equal(T.voiceText, lang === 'zh' ? '（语音消息）' : '(voice message)');
  }
  setLanguage('zh');
});

test('the fixed numbers: 16 kbit/s, one second to two minutes', () => {
  assert.equal(BITRATE, 16000);
  assert.equal(MIN_MS, 1000);
  assert.equal(MAX_MS, 120000);
  assert.deepEqual([0, 999, 1000, 5000].map(longEnough), [false, false, true, true]);
});
