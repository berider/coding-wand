

'use strict';

const assert = require('assert');


function crc(bytes) {
  let c = 0n;
  for (const byte of bytes) {
    c ^= BigInt(byte) << 24n;
    for (let i = 0; i < 8; i++) c = c & 0x80000000n ? ((c << 1n) ^ 0x104C11DB7n) : c << 1n;
  }
  return Number(c);
}


function readOgg(buffer) {
  const b = Buffer.from(buffer);
  const pages = [];
  let serial = null;
  for (let at = 0; at < b.length;) {
    assert.strictEqual(b.toString('latin1', at, at + 4), 'OggS', 'a page at ' + at);
    assert.strictEqual(b[at + 4], 0, 'the version');
    const lacing = b.subarray(at + 27, at + 27 + b[at + 26]);
    const size = 27 + lacing.length + lacing.reduce(function (sum, n) { return sum + n; }, 0);
    assert.ok(at + size <= b.length, 'a whole page');
    if (serial === null) serial = b.readUInt32LE(at + 14);
    assert.strictEqual(b.readUInt32LE(at + 14), serial, 'one stream');
    assert.strictEqual(b.readUInt32LE(at + 18), pages.length, 'the pages in order');
    const plain = Buffer.from(b.subarray(at, at + size));
    plain.writeUInt32LE(0, 22);
    assert.strictEqual(b.readUInt32LE(at + 22), crc(plain), 'the checksum of page ' + pages.length);
    const packets = [];
    let from = at + 27 + lacing.length, length = 0;
    lacing.forEach(function (n, i) {
      length += n;
      if (n === 255) return assert.ok(i < lacing.length - 1, 'a packet ends in its page');
      packets.push(b.subarray(from, from + length));
      from += length;
      length = 0;
    });
    pages.push({ granule: Number(b.readBigInt64LE(at + 6)), flags: b[at + 5], packets: packets });
    at += size;
  }
  assert.deepStrictEqual(pages.map(function (p) { return p.flags; }),
    pages.map(function (_, i) { return i === 0 ? 2 : i === pages.length - 1 ? 4 : 0; }), 'first and last marked');
  assert.deepStrictEqual([pages[0].packets.length, pages[1].packets.length, pages[0].granule, pages[1].granule], [1, 1, 0, 0]);
  return { head: pages[0].packets[0], tags: pages[1].packets[0], pages: pages,
    packets: [].concat.apply([], pages.slice(2).map(function (p) { return p.packets; })) };
}


function readWebm(buffer) {
  const b = Buffer.from(buffer);
  const at = b.indexOf('OpusHead');
  const packets = [];
  function size(i) {
    const n = Math.clz32(b[i]) - 23;
    let value = BigInt(b[i] & (0xFF >> n));
    for (let k = 1; k < n; k++) value = (value << 8n) | BigInt(b[i + k]);
    return { next: i + n, value: Number(value) };
  }
  for (let i = 0; i < b.length;) {
    const idLength = Math.clz32(b[i]) - 23;
    const id = b.toString('hex', i, i + idLength);
    const s = size(i + idLength);
    if (id === '18538067' || id === '1f43b675') { i = s.next; continue; }
    if (id === 'a3') packets.push(b.subarray(s.next + 4, s.next + s.value));
    i = s.next + s.value;
  }
  return { head: b.subarray(at, at + 19), packets: packets };
}

module.exports = { crc: crc, readOgg: readOgg, readWebm: readWebm };
