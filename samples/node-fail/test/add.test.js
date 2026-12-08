const test = require('node:test');
const assert = require('node:assert');
const { add } = require('../add');

test('deliberately failing test', () => {
  assert.strictEqual(add(2, 3), 6);
});
