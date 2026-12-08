import assert from 'node:assert/strict';
import test from 'node:test';
import { isPptxBlockContent } from '../../packages/ui/src/pptx-block-locator.js';
export const pptxContent=()=>({source_version_id:'sv-1',source_sha256:'a'.repeat(64),serialization_version:'pptx-structure-v1',selected_block_id:'s:2:tb:3:r:1:c:2:p:1',selected_start:1,selected_end:2,blocks:[{block_id:'s:2:tb:3:r:1:c:2:p:1',ordinal:4,slide:2,object_id:3,block_type:'table_cell_paragraph',text:'가😀나 <script>bad</script>',table:{row:1,column:2,paragraph:1}}]});
// 예전 근거를 지금 서버가 다시 열면 새 해석기 모양(pptx-structure-v2, kind 포함)으로 온다.
export const pptxContentV2=()=>({source_version_id:'sv-1',source_sha256:'a'.repeat(64),serialization_version:'pptx-structure-v2',selected_block_id:'s:2:sp:2:p:2',selected_start:6,selected_end:18,blocks:[
 {block_id:'s:2:sp:2:p:1',ordinal:40,slide:2,object_id:2,block_type:'shape_paragraph',text:'',table:null,kind:'shape'},
 {block_id:'s:2:sp:2:p:2',ordinal:41,slide:2,object_id:2,block_type:'shape_paragraph',text:'Code: REF-DELTA-17',table:null,kind:'shape'},
 {block_id:'s:2:nt:4:p:1',ordinal:42,slide:2,object_id:4,block_type:'notes_paragraph',text:'노트',table:null,kind:'notes'}]});
test('PPTX original range, same slide, actual fields and source binding',()=>{
 const value=pptxContent(), locator=JSON.stringify({block:value.selected_block_id,start:1,end:2});
 assert.equal(isPptxBlockContent(value,locator,'sv-1'),true);
 assert.equal(Array.from(value.blocks[0].text).slice(1,2).join(''),'😀');
 assert.equal(isPptxBlockContent(value,locator,'sv-other'),false);
 for(const mutate of [v=>v.extra=1,v=>v.blocks[0].slide=1,v=>v.blocks[0].object_id=2,v=>v.blocks[0].table.column=1,v=>v.blocks[0].text='a',v=>v.selected_start=true,v=>v.blocks=[],v=>v.blocks.push({...v.blocks[0]}),v=>v.source_sha256='invalid',v=>v.blocks[0].text='a'.repeat(2001),v=>v.blocks[0].kind='table']){const next=pptxContent();mutate(next);assert.equal(isPptxBlockContent(next),false,String(mutate));}
 const raw=JSON.stringify(value);assert.equal(isPptxBlockContent(raw),true);
 assert.equal(isPptxBlockContent(raw.replace('"slide":2','"slide":1,"slide":2')),false);
 assert.equal(isPptxBlockContent(raw+' '.repeat(32768)),false);
 const mixed=pptxContent();mixed.blocks.push({block_id:'s:3:sp:2:p:1',ordinal:5,slide:3,object_id:2,block_type:'shape_paragraph',text:'next',table:null});assert.equal(isPptxBlockContent(mixed),false);
});
test('PPTX v2 view of an old locator keeps opening with notes and the new bounds',()=>{
 const value=pptxContentV2();
 assert.equal(isPptxBlockContent(value,'{"block":"s:2:sp:2:p:2","start":6,"end":18}','sv-1'),true);
 const long=pptxContentV2();long.blocks[1].text='a'.repeat(5000);long.selected_end=5000;long.selected_start=0;
 assert.equal(isPptxBlockContent(long,'{"block":"s:2:sp:2:p:2","start":0,"end":5000}','sv-1'),true);
 for(const mutate of [v=>delete v.blocks[0].kind,v=>v.blocks[2].kind='shape',v=>v.blocks[2].block_type='shape_paragraph',v=>v.blocks[0].kind='unknown',v=>v.blocks[2].slide=3,v=>v.blocks[2].ordinal=44,v=>v.serialization_version='pptx-structure-v3']){const next=pptxContentV2();mutate(next);assert.equal(isPptxBlockContent(next),false,String(mutate));}
});
