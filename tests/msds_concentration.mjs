import assert from 'node:assert/strict';
import test from 'node:test';
import {compareMsdsContent} from '../frontend/src/msdsConcentration.js';

test('employee review respects both original range endpoints and equivalent mass units',()=>{
  const row={content:'≥ 5 -< 10 % w/w'};
  assert.equal(compareMsdsContent(row,50000).mismatch,false);
  assert.equal(compareMsdsContent(row,100000).mismatch,true);
  assert.equal(compareMsdsContent({content:'≤ 3 mg/kg'},3).mismatch,false);
  assert.equal(compareMsdsContent({content:'< 3 mg/kg'},3).mismatch,true);
  assert.equal(compareMsdsContent({content:'0.0003%',mass_basis:true},3).mismatch,false);
  assert.equal(compareMsdsContent({content:'2% – 5%',mass_basis:true},51000).mismatch,true);
});

test('ambiguity and component scope stay with the human reviewer',()=>{
  assert.equal(compareMsdsContent({content:'3%'},3).manual,true);
  assert.equal(compareMsdsContent({content:'4 wt.%'},40000).mismatch,false);
  assert.equal(compareMsdsContent({content:'４％ (m/m)'},40000).mismatch,false);
  assert.equal(compareMsdsContent({content:'4 wt.%',non_mass_basis:true},40000).manual,true);
  assert.equal(compareMsdsContent({content:'2% v/v'},3),null);
  assert.equal(compareMsdsContent({content:'1 mg/kg',component_table:true},1).manual,true);
  assert.equal(compareMsdsContent({content:'1 mg/kg',component:'Coating'},1).manual,true);
  assert.equal(compareMsdsContent({content:'~ 2 wt%'},20000),null);
  assert.equal(compareMsdsContent({content:'8 wt% - 4 wt%'},40000),null);
  assert.equal(compareMsdsContent({content:'1 mg/kg - 4 wt%'},4),null);
});
