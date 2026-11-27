import assert from 'node:assert/strict';
import test from 'node:test';
import {associationUsage, EMPTY_DISPLAY, fmt, isBlankValue, percentFromPpm} from '../frontend/src/domain.js';

test('empty scalar and composite values have the same read-only placeholder', () => {
  assert.equal(EMPTY_DISPLAY, '—');
  for (const input of [null, undefined, '', ' \t\n', '　', [], {}]) {
    assert.equal(fmt(input), EMPTY_DISPLAY);
  }
  assert.equal(fmt({name: '  '}), '名称 —');
});

test('missing mass and concentration never become a numeric zero during conversion', () => {
  for (const value of [null, undefined, '', '  ']) {
    assert.equal(percentFromPpm(value), '');
    assert.equal(associationUsage({unit:'g',grams:value}).totalWeight, null);
  }
  assert.equal(percentFromPpm(0), 0);
  assert.equal(percentFromPpm(120), 0.012);
  assert.equal(associationUsage({unit:'g',grams:0}).totalWeight, 0);
});

test('zero, booleans, measured results and a declared non-CAS component remain distinct', () => {
  for (const [input, display] of [[0,'0'], ['0','0'], [false,'否'], [true,'是'],
    ['ND','ND'], ['NA','NA'], ['N/A','N/A'], ['/','/'], ['PENDING','待定']]) {
    assert.equal(isBlankValue(input), false);
    assert.equal(fmt(input), display);
  }
});
