import assert from 'node:assert/strict';
import test from 'node:test';
import { parsePptxBlock } from '../../packages/ui/src/pptx-block-locator.js';
test('PPTX canonical bounded slide/object/table/codepoint locator',()=>{
  const value='{"block":"s:2:tb:4294967295:r:1:c:2:p:1","start":1,"end":2}';
  assert.deepEqual(parsePptxBlock(value),JSON.parse(value));
  // 새 해석기(pptx-structure-v2)의 한도: 300장, 문단 10,000, 행·열 1,000, 문단 글자 20,000
  for(const block of ['s:300:sp:2:p:10000','s:1:tb:3:r:1000:c:1000:p:1','s:1:nt:4:p:1','s:1:dg:7:p:1','s:1:sp:2:d:2:p:1','s:1:tb:3:d:1000000:r:1:c:1:p:1','s:1:nt:4:d:3:p:2'])
    assert.deepEqual(parsePptxBlock(JSON.stringify({block,start:0,end:20000})),{block,start:0,end:20000},block);
  for(const invalid of [value+' ',value.replace('4294967295','4294967296'),value.replace('s:2','s:301'),value.replace('c:2','c:1001'),value.replace('r:1','r:1001'),value.replace('p:1"','p:10001"'),value.replace('"start":1','"start":true'),value.replace('"end":2','"end":20001'),value.replace('"start":1','"start":2'),value.replace('"start":1','"start":0,"start":1')]) assert.equal(parsePptxBlock(invalid),null,invalid);
  for(const block of ['s:1:sp:2:d:1:p:1','s:1:sp:2:d:02:p:1','s:1:sp:2:d:1000001:p:1','s:1:xx:2:p:1','s:01:sp:2:p:1','s:1:nt:4:r:1:c:1:p:1'])
    assert.equal(parsePptxBlock(JSON.stringify({block,start:0,end:1})),null,block);
});
