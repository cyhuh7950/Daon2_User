import assert from 'node:assert/strict';
import test from 'node:test';
import { parseDocxBlock } from '../../packages/ui/src/docx-block-locator.js';

test('DOCX compact block locator preserves code point offsets and bounded original positions', () => {
  // 새 해석기(docx-structure-v2): 번호 값 20,000, 문단 글자 20,000, 머리말·꼬리말·각주·글상자 블록
  for (const block of ['p:1','p:64','p:20000','t:3:r:1:c:2:p:1','t:64:r:64:c:64:p:128','t:20000:r:20000:c:20000:p:20000','hd:1:p:1','ft:2:p:3','fn:5:p:1','tx:1:p:2']) {
    const value = JSON.stringify({block,start:0,end:20000});
    assert.deepEqual(parseDocxBlock(value), {block,start:0,end:20000}, block);
  }
  for (const block of ['p:0','p:01','p:20001','t:1:r:20001:c:1:p:1','t:1:r:1:c:1:p:20001','hd:1','xx:1:p:1','hd:0:p:1','../word','p:1#page=1'])
    assert.equal(parseDocxBlock(JSON.stringify({block,start:0,end:1})),null,block);
  for (const value of ['{"block":"p:1", "start":0,"end":1}', '{"start":0,"block":"p:1","end":1}', '{"block":"p:1","block":"p:1","start":0,"end":1}', '{"block":"p:1","start":false,"end":1}', '{"block":"p:1","start":0,"end":"1"}', '{"block":"p:1","start":0,"end":1,"extra":0}'])
    assert.equal(parseDocxBlock(value),null,value);
  for (const [start,end] of [[-1,1],[1,1],[2,1],[0,20001],[0,1.5]])
    assert.equal(parseDocxBlock(JSON.stringify({block:'p:1',start,end})),null);
});
