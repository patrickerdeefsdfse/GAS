import test from 'node:test';
import assert from 'node:assert/strict';
import {erpLabel,modelCode,receiptNote,sourceModel,tableValue} from '../frontend/src/erpDisplay.js';

test('flow labels retain the real brand and model without generated markers',()=>{
  const record=Object.freeze({brand:'旧 ERP 厂家编码 · 国巨',mpn:'AC0805FR-0725K5L · 旧 ERP 型号 ID · 10226650'});
  assert.equal(tableValue('brand',record.brand),'国巨');
  assert.equal(tableValue('mpn',record.mpn),'AC0805FR-0725K5L');
  assert.equal(erpLabel('旧ERP型号ID · 10226676'),'');
  assert.equal(erpLabel('旧 ERP 型号 ID · 10226676 · AC0603FR-0771K5L'),'AC0603FR-0771K5L');
  assert.equal(erpLabel('旧 ERP 厂家编码 · CAPXON'),'CAPXON');
  assert.equal(erpLabel('125 · 47μF'),'125 · 47μF');
  assert.equal(erpLabel('00123'),'00123');
  assert.equal(erpLabel(null),null);
  assert.equal(tableValue('description',record.mpn),record.mpn);
});

test('maker display excludes fallback IDs but keeps an independent numeric code',()=>{
  for(const id of [5385000,162133,162132,162134,162135]){
    assert.equal(modelCode({model_code:String(id),model_id:id}),'');
  }
  assert.equal(modelCode({model_code:'00162',model_id:'162133'}),'00162');
  assert.equal(modelCode({model_code:'AC0805'}),'AC0805');
  assert.equal(modelCode({}),'');
});

test('BOM display retains project type and revision without changing request values',()=>{
  const project='旧 ERP BOM（按母件）';
  assert.equal(tableValue('project',project),'BOM（按母件）');
  assert.equal(tableValue('version','旧 ERP 接收修订 23'),'接收修订 23');
  assert.equal(tableValue('project','旧项目 · 2'),'旧项目 · 2');
  assert.equal(tableValue('project','旧 ERP 接口验收'),'旧 ERP 接口验收');
});

test('source and receipt display never replace the raw submission keys',()=>{
  const row=Object.freeze({model_name:'',mpn:'162133',brand:'旧 ERP 厂家编码 · 中络'});
  assert.equal(sourceModel(row),'');
  assert.equal(row.mpn,'162133');
  assert.equal(sourceModel({mpn:'AC0805FR · 旧 ERP 型号 ID · 123'}),'AC0805FR');
  assert.equal(sourceModel({model_name:'00042',mpn:'旧 ERP 型号 ID · 4'}),'00042');
  assert.equal(tableValue('model','旧 ERP 型号 ID · 123'),'');
  assert.equal(tableValue('maker',row.brand),'中络');
  assert.equal(receiptNote('请在旧接口收件箱核对旧厂家记录'),'请在接口收件箱核对厂家记录');
});
