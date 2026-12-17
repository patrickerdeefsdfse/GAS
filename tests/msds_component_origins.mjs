import assert from 'node:assert/strict';
import test from 'node:test';
import {changeMsdsSource,mergeMsdsComponents,restoreMsdsComponent} from '../frontend/src/msdsComponents.js';

const cas='7439-92-1',shaA='a'.repeat(64),shaB='b'.repeat(64);
const resolve=id=>id,key=()=>1;
const record=(name,content)=>({cas,name,content,mass_basis:true});
const read=(rows,source_sha,records,part='',resumed=false)=>mergeMsdsComponents(rows,{source_sha,records},part,resumed,resolve,key);
const [original]=read([],shaA,[record('A 成分','20%')]);
const edited={...original,fromDraft:false,percent:'22',remark:'手工核对'};

test('a replacement attaches its own source quotation to the existing manual declaration',()=>{
  const replaced=changeMsdsSource([edited],[],resolve);
  assert.equal(replaced[0].originalContent,undefined);
  const [next]=read(replaced,shaB,[record('B 成分','30%')]);
  assert.deepEqual([next.percent,next.remark,next.originalName,next.originalContent,next.originalSha],
    ['22','手工核对','B 成分','30%',shaB]);
  assert.equal(next.fromDraft,false);
});

test('removal, missing CAS and conflicting replacement readings leave manually entered values alone',()=>{
  const removed=changeMsdsSource([edited,{...original,cas:'unrelated'}],[],resolve);
  assert.equal(removed.length,1);
  for(const rows of [removed,read(removed,shaB,[{...record('其他','50%'),cas:'1309-60-0'}]),
    read(removed,shaB,[record('B','30%'),record('B','40%')])]){
    const manual=rows.find(row=>row.cas===cas);
    assert.deepEqual([manual.percent,manual.originalName,manual.originalContent,manual.originalSha],['22',undefined,undefined,undefined]);
  }
});

test('reopening and cancelling a replacement show quotations only for the actual saved file',()=>{
  const saved={cas,percent:'22',original_name:'A 成分',original_content:'20%',original_sha:shaA};
  const restored=restoreMsdsComponent(saved,shaA,42);
  assert.equal(restored.originalContent,'20%');
  for(const row of [restoreMsdsComponent(saved,shaB,42),restoreMsdsComponent(saved,null,42),
    restoreMsdsComponent({...saved,original_sha:undefined},shaA,42)]){
    assert.equal(row.percent,'22');assert.equal(row.originalContent,undefined);
  }
  const replacement=read([edited],shaB,[record('B 成分','30%')]);
  const [cancelled]=changeMsdsSource(replacement,[restored],resolve);
  assert.deepEqual([cancelled.percent,cancelled.originalContent,cancelled.originalSha],['22','20%',shaA]);
});

test('selecting another component of the same file cannot carry its predecessor’s source text',()=>{
  const rows=[{...record('铜箔','20%'),component:'A'},{...record('层压板','35%'),component:'B'}];
  const [next]=read([edited],shaA,rows,'B');
  assert.deepEqual([next.percent,next.originalName,next.originalContent],['22','层压板','35%']);
  const [noScope]=read([next],shaA,rows);
  assert.equal(noScope.originalContent,undefined);
});

test('two manual constituents without a CAS keep separate names, notes and percentages on reread',()=>{
  const manual=[
    {cas:'/',name:'包覆物',percent:'15',remark:'自产配方',_key:1},
    {cas:'/',name:'',percent:'25',remark:'未公开成分',_key:2}
  ];
  const unnumbered={...record('未识别 CAS','80%'),cas:'/'};
  assert.deepEqual(read(manual,shaA,[unnumbered]),manual);
  const source=manual.map(row=>({...row,originalName:'另一个未编号组分',originalContent:'40%',originalSha:shaA}));
  assert.deepEqual(changeMsdsSource(manual,source,resolve),manual);
});

test('plain exact percentages fill the row, including zero, and an explicit edit wins',()=>{
  for(const [content,value] of [['70.000%','70.000'],['0.500％','0.500'],['0 %','0'],['.5 wt%','.5'],['4 % (m/m)','4']]){
    const rows=[{...record('fixture',content),mass_basis:false}];
    assert.equal(read([],shaA,rows)[0].percent,value);
    assert.equal(read([{cas,percent:''}],shaA,rows)[0].percent,value);
    assert.equal(read([{cas,percent:'',percentEdited:true}],shaA,rows)[0].percent,'');
    assert.equal(read([{cas,percent:'1'}],shaA,rows)[0].percent,'1');
  }
});

test('plain numbers in a composition column retain decimal precision, including numeric zero',()=>{
  for(const content of ['92.47','0.07','6.11','0.62','0.0049','80','100','0',0,0.07]){
    const row={...record('fixture',content),mass_basis:false,issues:['原件含量基准待核对']};
    const [result]=read([],shaA,[row]);
    assert.equal(result.percent,String(content));
    assert.equal(result.originalContent,String(content));
  }
});

test('draft restore fills only untouched blanks confirmed by the current MSDS, keeping removed rows removed',()=>{
  const saved={cas,percent:'',original_content:'92.47',original_sha:shaA,from_draft:true};
  const row=restoreMsdsComponent(saved,shaA,1);
  const restore=(prior,records,source_sha=shaA)=>mergeMsdsComponents(prior,{source_sha,records},'',true,resolve,key,{restoreOnly:true});
  const current=record('Si','92.47');
  assert.deepEqual(restore([],[current]),[]);
  assert.equal(restore([row],[current])[0].percent,'92.47');
  for(const invalid of [[{...current,non_mass_basis:true}],[current,record('Si','92')],[record('Si','90')],[]])
    assert.deepEqual(restore([row],invalid),[row]);
  assert.deepEqual(restore([row],[current],shaB),[row]);
  for(const manual of [{...row,fromDraft:false},{...row,percent:'0'},{...row,percentEdited:true}])
    assert.deepEqual(restore([manual],[current]),[manual]);
});

test('ambiguous, non-mass, qualified and conflicting concentrations stay manual',()=>{
  for(const content of ['1-20%','< 0.5%','20 ppm','80 vol%','101%','101','-1','200 ppm','4% w/v'])
    assert.equal(read([],shaA,[record('fixture',content)])[0].percent,'');
  assert.equal(read([],shaA,[{...record('fixture','40'),non_mass_basis:true}])[0].percent,'');
  assert.equal(read([],shaA,[{...record('fixture','40%'),non_mass_basis:true}])[0].percent,'');
  assert.equal(read([],shaA,[{...record('fixture','40%'),issues:['不同页的补读结果不一致，请核对原页']}])[0].percent,'');
});
