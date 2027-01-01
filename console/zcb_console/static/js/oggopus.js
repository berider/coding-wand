







const EBML = 0x1A45DFA3, DOC_TYPE = 0x4282, SEGMENT = 0x18538067, TRACKS = 0x1654AE6B, CLUSTER = 0x1F43B675;
const TRACK_ENTRY = 0xAE, TRACK_NUMBER = 0xD7, TRACK_TYPE = 0x83, CODEC_ID = 0x86, CODEC_PRIVATE = 0x63A2;
const CONTENT_ENCODINGS = 0x6D80, SIMPLE_BLOCK = 0xA3;

const SKIPPED = [0xEC, 0xBF, 0x114D9B74, 0x1549A966, 0x1C53BB6B, 0x1254C367];
const SKIPPED_IN_CLUSTER = [0xEC, 0xBF, 0xE7, 0xA7, 0xAB];

const SERIAL = 0x5A434221;
const PAGE_SAMPLES = 48000;

function no(why) { throw new Error('not mine: ' + why); }





function vint(b, at, end, longest, isId) {
  let length = 1;
  while (length <= longest && !(b[at] & (0x80 >> (length - 1)))) length++;
  if (length > longest || at + length > end) no('a number');
  const mask = 0xFF >> length;
  let value = isId ? b[at] : b[at] & mask;
  let ones = (b[at] & mask) === mask;
  for (let i = 1; i < length; i++) {
    value = value * 256 + b[at + i];
    ones = ones && b[at + i] === 0xFF;
  }
  return { value: value, next: at + length, ones: ones };
}


function element(b, at, end) {
  const id = vint(b, at, end, 4, true);
  const size = vint(b, id.next, end, 8, false);
  const stop = size.ones ? null : size.next + size.value;
  if (stop !== null && stop > end) no('cut off');
  return { id: id.value, start: size.next, end: stop };
}

function sized(e) {
  if (e.end === null) no('an unknown size');
  return e;
}

function children(b, parent) {
  const out = [];
  for (let at = parent.start; at < parent.end; at = out[out.length - 1].end) out.push(sized(element(b, at, parent.end)));
  return out;
}

function only(list, id) {
  const found = list.filter(function (e) { return e.id === id; });
  if (found.length !== 1) no(found.length + ' of 0x' + id.toString(16));
  return found[0];
}

function uint(b, e) {
  let value = 0;
  for (let i = e.start; i < e.end; i++) value = value * 256 + b[i];
  return value;
}

function ascii(b, start, end) { return String.fromCharCode.apply(null, b.subarray(start, end)); }


function opusTrack(b, tracks) {
  const fields = children(b, only(children(b, tracks), TRACK_ENTRY));
  const codec = only(fields, CODEC_ID);
  const priv = only(fields, CODEC_PRIVATE);
  const head = b.subarray(priv.start, priv.end);
  if (ascii(b, codec.start, codec.end) !== 'A_OPUS' || uint(b, only(fields, TRACK_TYPE)) !== 2) no('the codec');
  if (fields.some(function (e) { return e.id === CONTENT_ENCODINGS; })) no('compressed or encrypted');

  if (head.length !== 19 || ascii(head, 0, 8) !== 'OpusHead' || head[8] !== 1 || head[9] < 1 || head[9] > 2 ||
      head[18] !== 0) no('the head');
  return { number: uint(b, only(fields, TRACK_NUMBER)), head: head };
}


function packetOf(b, block, track) {
  const number = vint(b, block.start, block.end, 8, false);
  const from = number.next + 3;
  if (number.value !== track.number || from >= block.end || b[number.next + 2] & 0x06) no('the block');
  return b.subarray(from, block.end);
}


function readWebm(b) {
  const top = sized(element(b, 0, b.length));
  if (top.id !== EBML) no('not EBML');
  const type = only(children(b, top), DOC_TYPE);
  if (ascii(b, type.start, type.end) !== 'webm') no('not WebM');
  const segment = element(b, top.end, b.length);
  if (segment.id !== SEGMENT || (segment.end !== null && segment.end !== b.length)) no('the segment');
  let track = null;
  let cluster = null;
  const packets = [];
  for (let at = segment.start; at < b.length;) {
    if (cluster !== null && at === cluster.end) cluster = null;
    const e = element(b, at, cluster ? cluster.end : b.length);
    if (cluster && e.id === SIMPLE_BLOCK) {
      packets.push(packetOf(b, sized(e), track));
    } else if (!(cluster && SKIPPED_IN_CLUSTER.indexOf(e.id) >= 0)) {

      if (cluster && !cluster.open) no('in a cluster: 0x' + e.id.toString(16));
      cluster = null;
      if (e.id === CLUSTER) {
        if (!track) no('sound before its track');
        cluster = { end: e.end === null ? b.length : e.end, open: e.end === null };
        at = e.start;
        continue;
      }
      if (e.id === TRACKS && !track) track = opusTrack(b, sized(e));
      else if (SKIPPED.indexOf(e.id) < 0) no('0x' + e.id.toString(16));
    }
    at = sized(e).end;
  }
  if (!packets.length) no('no packets');
  return { head: track.head, packets: packets };
}




export function packetSamples(packet) {
  const config = packet[0] >> 3;
  const code = packet[0] & 3;
  const frame = config < 12 ? [480, 960, 1920, 2880][config % 4] : config < 16 ? [480, 960][config % 2]
    : [120, 240, 480, 960][config % 4];
  const frames = code === 0 ? 1 : code < 3 ? 2 : packet.length > 1 ? packet[1] & 0x3F : 0;
  if (!frames || frames * frame > 5760) no('a packet');
  return frames * frame;
}


let table = null;
function crc(bytes) {
  if (!table) {
    table = new Uint32Array(256);
    for (let i = 0; i < 256; i++) {
      let r = i << 24;
      for (let k = 0; k < 8; k++) r = r & 0x80000000 ? (r << 1) ^ 0x04C11DB7 : r << 1;
      table[i] = r;
    }
  }
  let c = 0;
  for (let i = 0; i < bytes.length; i++) c = (c << 8) ^ table[((c >>> 24) ^ bytes[i]) & 0xFF];
  return c >>> 0;
}


function laces(packet) { return Math.floor(packet.length / 255) + 1; }


function page(packets, granule, sequence, flags) {
  const lacing = [];
  packets.forEach(function (p) {
    for (let i = laces(p); i > 1; i--) lacing.push(255);
    lacing.push(p.length % 255);
  });
  const size = packets.reduce(function (sum, p) { return sum + p.length; }, 0);
  const out = new Uint8Array(27 + lacing.length + size);
  const view = new DataView(out.buffer);
  out.set([0x4F, 0x67, 0x67, 0x53, 0, flags]);
  view.setUint32(6, granule, true);
  view.setUint32(14, SERIAL, true);
  view.setUint32(18, sequence, true);
  out[26] = lacing.length;
  out.set(lacing, 27);
  let at = 27 + lacing.length;
  packets.forEach(function (p) { out.set(p, at); at += p.length; });
  view.setUint32(22, crc(out), true);
  return out;
}


const TAGS = [0x4F, 0x70, 0x75, 0x73, 0x54, 0x61, 0x67, 0x73, 3, 0, 0, 0, 0x7A, 0x63, 0x62, 0, 0, 0, 0];

function writeOgg(sound) {
  const pages = [page([sound.head], 0, 0, 2), page([Uint8Array.from(TAGS)], 0, 1, 0)];
  let waiting = [];
  let lacing = 0;
  let samples = 0;
  let granule = 0;
  function flush(flags) {
    pages.push(page(waiting, granule, pages.length, flags));
    waiting = [];
    lacing = samples = 0;
  }
  sound.packets.forEach(function (p) {
    if (laces(p) > 255) no('a packet too large for a page');
    if (waiting.length && (samples >= PAGE_SAMPLES || lacing + laces(p) > 255)) flush(0);
    waiting.push(p);
    lacing += laces(p);
    samples += packetSamples(p);
    granule += packetSamples(p);
  });
  flush(4);
  const out = new Uint8Array(pages.reduce(function (sum, p) { return sum + p.length; }, 0));
  let at = 0;
  pages.forEach(function (p) { out.set(p, at); at += p.length; });
  return out;
}


export function oggOpus(bytes) {
  try {
    return writeOgg(readWebm(bytes));
  } catch (e) {
    return null;
  }
}
