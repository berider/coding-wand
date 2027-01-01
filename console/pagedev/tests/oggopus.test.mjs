


import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { oggOpus, packetSamples } from '../../zcb_console/static/js/oggopus.js';
import { initVoice, toOgg } from '../../zcb_console/static/js/voice.js';

const { crc, readOgg } = createRequire(import.meta.url)('./oggcheck.cjs');



const hex = (text) => Buffer.from(text.replace(/ /g, ''), 'hex');
const UNKNOWN = null;

function el(id, content, size) {
  const body = Buffer.isBuffer(content) ? content : Buffer.concat(content);
  if (size === UNKNOWN) return Buffer.concat([hex(id), hex('01 ff ff ff ff ff ff ff'), body]);
  if (body.length < 127 && size !== 8) return Buffer.concat([hex(id), Buffer.from([0x80 | body.length]), body]);
  const length = Buffer.alloc(8);
  length.writeUInt32BE(body.length, 4);
  length[0] = 0x01;
  return Buffer.concat([hex(id), length, body]);
}
const HEAD = Buffer.concat([Buffer.from('OpusHead'), hex('01 01 38 01 80 bb 00 00 00 00 00')]);
const header = (type = 'webm') => el('1a45dfa3', [el('4286', hex('01')), el('4282', Buffer.from(type))]);
const entry = ({ codec = 'A_OPUS', head = HEAD, type = '02', extra = [] } = {}) => el('ae', [el('d7', hex('01')),
  el('73c5', hex('01 02 03')), el('83', hex(type)), el('86', Buffer.from(codec)), el('63a2', head),
  el('e1', [el('b5', hex('47 3b 80 00')), el('9f', hex('01'))]), ...extra]);
const block = (packet, { track = '81', flags = '80' } = {}) => el('a3', [hex(track), hex('00 00'), hex(flags), packet]);
const cluster = (blocks, size = UNKNOWN) => el('1f43b675', [el('e7', hex('00')), ...blocks], size);
const INFO = el('1549a966', [el('2ad7b1', hex('0f 42 40'))]);
const segment = (parts, size = UNKNOWN) => el('18538067', parts, size);
const webm = (blocks) => Buffer.concat([header(), segment([INFO, el('1654ae6b', [entry()]), cluster(blocks)])]);


function packet(length, toc = 0x58, seed = 1) {
  const p = Buffer.alloc(length);
  for (let i = 1; i < length; i++) p[i] = (i * 31 + seed * 17) & 0xFF;
  p[0] = toc;
  return p;
}
const some = [packet(119), packet(120, 0x58, 2), packet(3, 0x58, 3)];
const packetsOf = (bytes) => readOgg(bytes).packets.map((p) => p.toString('hex'));
const same = (packets) => packets.map((p) => p.toString('hex'));

test('the head, the tags, then the packets byte for byte, with the samples up to each page\'s end', () => {
  const packets = Array.from({ length: 40 }, (_, i) => packet(100 + i, 0x58, i));
  const out = oggOpus(new Uint8Array(webm(packets.map((p) => block(p)))));
  const ogg = readOgg(out);
  assert.deepEqual(ogg.head, HEAD);
  assert.equal(ogg.tags.toString('latin1'), 'OpusTags\x03\0\0\0zcb\0\0\0\0');
  assert.deepEqual(same(ogg.packets), same(packets));
  assert.deepEqual(ogg.pages.slice(2).map((p) => [p.packets.length, p.granule]), [[17, 48960], [17, 97920], [6, 115200]]);
});

test('the checksum is Ogg\'s (a page known from elsewhere: the CRC of "123456789" with this polynomial from 0)', () => {
  assert.equal(crc(Buffer.from('123456789')), 0x89A1897F);
});

test('packet sizes around the lacing\'s 255, and pages with room for no more of them', () => {
  const packets = [254, 255, 256, 510, 1, 2].map((n, i) => packet(n, 0x58, i));
  assert.deepEqual(packetsOf(oggOpus(webm(packets.map((p) => block(p))))), same(packets));

  const large = Array.from({ length: 60 }, (_, i) => packet(1275, 0x78, i));
  const ogg = readOgg(oggOpus(webm(large.map((p) => block(p)))));
  assert.deepEqual(same(ogg.packets), same(large));
  assert.deepEqual(ogg.pages.slice(2).map((p) => [p.packets.length, p.granule]), [[42, 42 * 960], [18, 60 * 960]]);

  assert.deepEqual(readOgg(oggOpus(webm([block(packet(255 * 254 + 254))]))).packets[0].length, 65024);
  assert.equal(oggOpus(webm([block(packet(255 * 255))])), null);
});

test('how long a packet is, from its first byte: SILK, hybrid, CELT; one frame, two, or a count', () => {
  const samples = (...bytes) => packetSamples(Uint8Array.from(bytes));
  assert.deepEqual([0, 1, 2, 3, 11].map((config) => samples(config << 3)), [480, 960, 1920, 2880, 2880]);
  assert.deepEqual([12, 13, 14, 15].map((config) => samples(config << 3)), [480, 960, 480, 960]);
  assert.deepEqual([16, 17, 18, 19, 31].map((config) => samples(config << 3)), [120, 240, 480, 960, 960]);
  assert.deepEqual([samples(15 << 3 | 1), samples(15 << 3 | 2), samples(15 << 3 | 3, 0x83)], [1920, 1920, 2880]);
  for (const bad of [[15 << 3 | 3], [15 << 3 | 3, 0], [15 << 3 | 3, 7], [11 << 3 | 3, 3]]) assert.throws(() => samples(...bad));
});

test('Clusters and a Segment of known size, several Clusters, and what may stand between them', () => {
  const tracks = el('1654ae6b', [entry()]);
  const [a, b, c] = some.map((p) => block(p));
  const gap = el('ec', Buffer.alloc(5));
  const shapes = {
    'known sizes': segment([INFO, tracks, cluster([a, b], 0), cluster([c], 8)], 8),
    'unknown clusters': segment([INFO, tracks, cluster([a]), cluster([b, gap]), cluster([c])]),
    'mixed, with a SeekHead, Void, Cues and Tags': segment([el('114d9b74', gap), gap, INFO, tracks, cluster([a], 8),
      cluster([b]), el('1c53bb6b', gap), cluster([el('a7', hex('05')), el('ab', hex('05')), c]), el('1254c367', gap)]),
  };
  for (const [what, body] of Object.entries(shapes)) {
    const out = oggOpus(Buffer.concat([header(), body]));
    assert.ok(out, what);
    assert.deepEqual(packetsOf(out), same(some), what);
  }
});

test('not mine: whatever is not known for certain', () => {
  const blocks = some.map((p) => block(p));
  const file = (tracks, clusters = [cluster(blocks)], head = header()) =>
    Buffer.concat([head, segment([INFO, el('1654ae6b', tracks), ...clusters])]);
  assert.ok(oggOpus(file([entry()])), 'the plain one is');
  const whole = file([entry()]);
  const cases = {
    'nothing': Buffer.alloc(0),
    'an MP4': Buffer.concat([hex('00 00 00 18'), Buffer.from('ftypM4A '), Buffer.alloc(12)]),
    'an Ogg': Buffer.from(oggOpus(whole)),
    'noise': packet(500, 0x1A),
    'Matroska': file([entry()], undefined, header('matroska')),
    'two tracks': file([entry(), entry()]),
    'no track': file([]),
    'another codec': file([entry({ codec: 'A_VORBIS' })]),
    'a picture': file([entry({ type: '01' })]),
    'encrypted or compressed': file([entry({ extra: [el('6d80', Buffer.alloc(3))] })]),
    'no head': file([entry({ head: Buffer.alloc(0) })]),
    'another head': file([entry({ head: Buffer.concat([Buffer.from('OpusHeaD'), HEAD.subarray(8)]) })]),
    'surround': file([entry({ head: Buffer.concat([HEAD.subarray(0, 18), hex('01 01 00 00')]) })]),
    'a BlockGroup': file([entry()], [cluster([blocks[0], el('a0', [el('a1', Buffer.alloc(9))])])]),
    'laced': file([entry()], [cluster([blocks[0], block(some[1], { flags: '82' })])]),
    'another track\'s block': file([entry()], [cluster([blocks[0], block(some[1], { track: '82' })])]),
    'an empty packet': file([entry()], [cluster([blocks[0], block(Buffer.alloc(0))])]),
    'a packet of no frames': file([entry()], [cluster([block(packet(5, 0x5B).fill(0, 1))])]),
    'an element nobody knows': file([entry()], [cluster([blocks[0], el('af', Buffer.alloc(4))])]),
    'one in a known Cluster': file([entry()], [cluster([blocks[0], INFO], 8)]),
    'a block of unknown size': file([entry()], [cluster([blocks[0], Buffer.concat([hex('a3 ff'), Buffer.alloc(9)])])]),
    'no packets': file([entry()], [cluster([])]),
    'no Cluster': file([entry()], []),
    'sound before its track': Buffer.concat([header(), segment([cluster(blocks), el('1654ae6b', [entry()])])]),
    'cut off': whole.subarray(0, whole.length - 1),
    'something after the Segment': Buffer.concat([header(), segment([el('1654ae6b', [entry()]), cluster(blocks, 8)], 8), hex('ec 80')]),
  };
  for (const [what, bytes] of Object.entries(cases)) assert.equal(oggOpus(new Uint8Array(bytes)), null, what);
});

test('toOgg: the recording as .ogg, or as it was recorded', async () => {
  const recorded = new File([webm(some.map((p) => block(p)))], 'voice-20300102-090507.webm', { type: 'audio/webm' });
  const ogg = await toOgg(recorded);
  assert.deepEqual([ogg.name, ogg.type], ['voice-20300102-090507.ogg', 'audio/ogg']);
  assert.deepEqual(packetsOf(await ogg.arrayBuffer()), same(some));
  const phone = new File([hex('00 00 00 18 66 74 79 70')], 'voice-20300102-090507.m4a', { type: 'audio/mp4' });
  assert.equal(await toOgg(phone), phone);
  const gone = { name: 'voice-20300102-090507.webm', arrayBuffer() { throw new Error('gone'); } };
  assert.equal(await toOgg(gone), gone);
  const later = { name: 'voice-20300102-090507.webm', arrayBuffer: () => Promise.reject(new Error('gone')) };
  assert.equal(await toOgg(later), later);
});




async function recorded(bytes, type) {
  const nodes = new Map();
  const node = (id) => {
    if (!nodes.has(id)) nodes.set(id, { hidden: false, textContent: '', on: {}, addEventListener(name, fn) { this.on[name] = fn; } });
    return nodes.get(id);
  };
  class Recorder {
    static isTypeSupported(t) { return t === type; }
    constructor() { this.mimeType = type; this.state = 'inactive'; this.on = {}; }
    addEventListener(name, fn) { this.on[name] = fn; }
    start() { this.state = 'recording'; }
    stop() {
      this.state = 'inactive';
      this.on.dataavailable({ data: new Blob([bytes]) });
      this.on.stop();
    }
  }
  const stands = {
    document: { getElementById: node, addEventListener() {}, visibilityState: 'visible' },
    window: { MediaRecorder: Recorder }, MediaRecorder: Recorder,
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } },
  };
  const before = Object.keys(stands).map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]);
  const clock = Date.now;
  for (const [k, value] of Object.entries(stands)) Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });
  try {
    return await new Promise((resolve, reject) => {
      initVoice({ toast: (text) => reject(new Error(text)), conversation: () => 7, deliver: (id, file) => resolve([id, file]) });
      node('voice-button').on.click();
      setTimeout(() => {
        Date.now = () => clock() + 5000;
        node('voice-send').on.click();
      }, 0);
    });
  } finally {
    Date.now = clock;
    for (const [k, was] of before) was ? Object.defineProperty(globalThis, k, was) : delete globalThis[k];
  }
}

test('a finished recording is handed on as Ogg; one that cannot be moved, and an MP4, as recorded', async () => {
  const [id, ogg] = await recorded(webm(some.map((p) => block(p))), 'audio/webm;codecs=opus');
  assert.equal(id, 7);
  assert.match(ogg.name, /^voice-\d{8}-\d{6}\.ogg$/);
  assert.equal(ogg.type, 'audio/ogg');
  assert.deepEqual(packetsOf(await ogg.arrayBuffer()), same(some));
  const odd = webm([block(some[0], { flags: '82' })]);
  for (const [bytes, type, name] of [[odd, 'audio/webm;codecs=opus', /^voice-\d{8}-\d{6}\.webm$/],
    [hex('00 00 00 18 66 74 79 70'), 'audio/mp4', /^voice-\d{8}-\d{6}\.m4a$/]]) {
    const [, file] = await recorded(bytes, type);
    assert.match(file.name, name);
    assert.equal(file.type, type.split(';')[0]);
    assert.deepEqual(Buffer.from(await file.arrayBuffer()), bytes);
  }
});
