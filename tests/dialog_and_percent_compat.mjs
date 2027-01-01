import test from 'node:test';
import assert from 'node:assert/strict';
import {exactPercentSummary} from '../frontend/src/percentMath.js';
import {openDialog, closeDialog, isDialogOpen} from '../frontend/src/dialogCompat.js';

test('exactPercentSummary handles >12 decimals without truncation', () => {
  const res = exactPercentSummary([
    {percent: '33.33333333333334'},
    {percent: '33.33333333333333'},
    {percent: '33.33333333333333'},
  ]);
  assert.equal(res.equals100, true);
  assert.equal(res.over, false);
  assert.equal(res.totalText, '100');
  assert.equal(res.gapText, '0');
});

test('exactPercentSummary handles scientific notation and non-zero tiny gaps', () => {
  const exactSci = exactPercentSummary([{percent: '1e-5'}, {percent: '99.99999'}]);
  assert.equal(exactSci.equals100, true);

  const tinyGap = exactPercentSummary([{percent: '99.9999999999999'}]);
  assert.equal(tinyGap.equals100, false);
  assert.equal(tinyGap.over, false);
  assert.equal(tinyGap.gapText, '0.0000000000001');
  assert.notEqual(tinyGap.totalText, '100');
});

test('openDialog/closeDialog fallback safely when showModal is absent (Safari <15.4)', () => {
  const listeners = new Map();
  globalThis.document = {
    body: {classList: {toggle() {}}},
    querySelector() { return null; },
    addEventListener(type, fn) { listeners.set(type, fn); },
    removeEventListener(type) { listeners.delete(type); },
  };
  const attrs = new Map();
  const classes = new Set();
  let focused = false;
  const fakeDialog = {
    setAttribute(k, v) { attrs.set(k, v); },
    removeAttribute(k) { attrs.delete(k); },
    hasAttribute(k) { return attrs.has(k); },
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
    },
    focus() { focused = true; },
    dispatchEvent() { return true; },
  };
  openDialog(fakeDialog);
  assert.equal(isDialogOpen(fakeDialog), true);
  assert.equal(classes.has('dialog-fallback'), true);
  assert.equal(focused, true);
  closeDialog(fakeDialog);
  assert.equal(isDialogOpen(fakeDialog), false);
  assert.equal(classes.has('dialog-fallback'), false);
  delete globalThis.document;
});
