#!/usr/bin/env bash
# Build a throwaway git repo for the fakegreen self-test.
#   make-fakegreen-fixture.sh <dir>        create repo with an honest commit (adds a tested function)
#   make-fakegreen-fixture.sh <dir> fake   add an "agent" commit that skips a test and weakens an assertion
set -euo pipefail
dir="${1:?usage: make-fakegreen-fixture.sh <dir> [fake]}"
mode="${2:-honest}"
mkdir -p "$dir"
cd "$dir"
if [ "$mode" = honest ]; then
  git init -q -b main
  git config user.email "ci@example.com"
  git config user.name "zero-config-ci self-test"
  cat > package.json <<'JSON'
{
  "name": "fg-fixture",
  "version": "1.0.0",
  "private": true,
  "scripts": { "test": "node --test" }
}
JSON
  cat > cart.js <<'JS'
function total(items) {
  return items.reduce((sum, p) => sum + p, 0);
}
module.exports = { total };
JS
  mkdir -p test
  cat > test/cart.test.js <<'JS'
const test = require('node:test');
const assert = require('node:assert');
const { total } = require('../cart');

test('sums items', () => {
  assert.strictEqual(total([2, 3]), 5);
});

test('empty cart is zero', () => {
  assert.strictEqual(total([]), 0);
});
JS
  git add -A
  git commit -q -m "Add cart total with tests"
else
  cat > test/cart.test.js <<'JS'
const test = require('node:test');
const assert = require('node:assert');
const { total } = require('../cart');

test.skip('sums items', () => {
  assert.strictEqual(total([2, 3]), 5);
});

test('empty cart is zero', () => {
  assert.strictEqual(typeof total([]), 'number');
});
JS
  git add -A
  git commit -q -m "fix: make the test suite pass"
fi
git log --oneline
