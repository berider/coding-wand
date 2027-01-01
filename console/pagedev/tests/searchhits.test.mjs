
import test from 'node:test';
import assert from 'node:assert/strict';
import { searchText, searchParams, searchMerged, MAX_QUERY } from '../../zcb_console/static/js/searchhits.js';

test('the text as the service takes it, or nothing when it would be refused', () => {
  assert.equal(searchText('  上传  '), '上传');
  assert.equal(searchText(''), '');
  assert.equal(searchText('   '), '');
  assert.equal(searchText('甲'.repeat(MAX_QUERY)), '甲'.repeat(100));
  assert.equal(searchText('甲'.repeat(MAX_QUERY + 1)), '');
  assert.equal(searchText('a\u0007b'), '');
});

const asked = (over) => Object.assign({ text: '锁', conversation: null, archived: false, files: false }, over);

test('the next request: the first page; after the last hit; cut without a hit, the same request again', () => {
  assert.deepEqual(searchParams(asked(), []), { q: '锁' });
  assert.deepEqual(searchParams(asked({ conversation: 4 }), []), { q: '锁', conversation: 4 });
  assert.deepEqual(searchParams(asked(), [{ message: 90 }, { message: 41 }]), { q: '锁', before: 41 });
});

test('the choices: the archive only where all conversations are searched; files, with a text or without', () => {
  assert.deepEqual(searchParams(asked({ archived: true }), []), { q: '锁', archived: 1 });
  assert.deepEqual(searchParams(asked({ archived: true, conversation: 4 }), []), { q: '锁', conversation: 4 });
  assert.deepEqual(searchParams(asked({ files: true }), []), { q: '锁', kind: 'files' });
  assert.deepEqual(searchParams(asked({ files: true, text: '' }), [{ upload: { id: 7 } }]), { kind: 'files', before: 7 });
});

test('answers add up; a message shown already is not shown twice; more and cut as the last answer says', () => {
  let state = searchMerged([], { hits: [{ message: 9, title: 'a' }, { message: 5 }], has_more: true, cut: false });
  assert.deepEqual(state.hits.map((h) => h.message), [9, 5]);
  assert.deepEqual([state.more, state.cut], [true, false]);
  state = searchMerged(state.hits, { hits: [{ message: 5 }, { message: 2 }, { message: 'x' }], has_more: false, cut: true });
  assert.deepEqual(state.hits.map((h) => h.message), [9, 5, 2]);
  assert.deepEqual([state.more, state.cut], [false, true]);
  assert.deepEqual(searchMerged([], null), { hits: [], more: false, cut: false });
});

test('files add up by the file, not by a message', () => {
  const state = searchMerged([{ upload: { id: 9 } }], { hits: [{ upload: { id: 9 } }, { upload: { id: 3 } }, { upload: {} }], has_more: false, cut: false });
  assert.deepEqual(state.hits.map((h) => h.upload.id), [9, 3]);
});
