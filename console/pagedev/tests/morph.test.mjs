

import test from 'node:test';
import assert from 'node:assert/strict';
import { spoilerKey } from '../../zcb_console/static/js/morph.js';

test('a heading is compared up to its first digit, so growing counts keep the same key', () => {
  assert.equal(spoilerKey('🔧 工具 ×3（Read 2、Grep 1）'), spoilerKey('🔧 工具 ×12（Read 9、Bash 3）'));
  assert.equal(spoilerKey('🔧 工具 ×3（Read 2、Grep 1）'), '🔧 工具 ×');
  assert.equal(spoilerKey('改动内容（14 行）'), spoilerKey('改动内容（240 行）'));
  assert.notEqual(spoilerKey('改动内容（14 行）'), spoilerKey('测试输出（38 项通过）'));
});

test('a heading without numbers is compared whole; white space does not matter', () => {
  assert.equal(spoilerKey('细节'), '细节');
  assert.equal(spoilerKey('  更多   细节 \n'), '更多 细节');
  assert.notEqual(spoilerKey('细节'), spoilerKey('更多细节'));
  assert.equal(spoilerKey(''), '');
  assert.equal(spoilerKey(null), '');
  assert.equal(spoilerKey('42'), '');
});
