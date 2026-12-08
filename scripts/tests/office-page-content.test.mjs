import assert from 'node:assert/strict';
import test from 'node:test';
import { parseOfficePage, isOfficePageContent, officePageLabel } from '../../packages/ui/src/office-page-locator.js';

// 서버 근거 보기(WO-N11 ⓪)가 돌려주는 모양: 그 슬라이드·부분의 블록 전부, 256KiB 넘으면 앞쪽 블록만 + truncated.
export const slideContent = () => ({source_version_id:'sv-1',source_sha256:'a'.repeat(64),serialization_version:'pptx-structure-v2',slide:3,truncated:false,blocks:[
  {block_id:'s:3:sp:2:p:1',ordinal:7,slide:3,object_id:2,block_type:'shape_paragraph',text:'제목 😀 <script>bad</script>',table:null,kind:'shape'},
  {block_id:'s:3:tb:5:d:2:r:1:c:2:p:1',ordinal:8,slide:3,object_id:5,block_type:'table_cell_paragraph',text:'57000',table:{row:1,column:2,paragraph:1},kind:'table'},
  {block_id:'s:3:dg:7:p:1',ordinal:9,slide:3,object_id:7,block_type:'shape_paragraph',text:'SmartArt',table:null,kind:'smartart'},
  {block_id:'s:3:sp:9:p:1',ordinal:10,slide:3,object_id:9,block_type:'chart_title_paragraph',text:'차트 제목',table:null,kind:'chart_title'},
  {block_id:'s:3:nt:4:p:1',ordinal:11,slide:3,object_id:4,block_type:'notes_paragraph',text:'발표 노트',table:null,kind:'notes'},
]});

export const partContent = () => ({source_version_id:'sv-1',source_sha256:'b'.repeat(64),serialization_version:'docx-structure-v2',part:2,truncated:true,blocks:[
  {block_id:'p:12',ordinal:20,block_type:'paragraph',text:'본문',style_id:'Heading1',outline_level:0,table:null,kind:'body'},
  {block_id:'t:13:r:1:c:2:p:1',ordinal:21,block_type:'table_cell_paragraph',text:'KRW',style_id:null,outline_level:null,table:{body_index:13,row:1,column:2,paragraph:1},kind:'table'},
  {block_id:'tx:1:p:1',ordinal:22,block_type:'textbox_paragraph',text:'글상자',style_id:null,outline_level:null,table:null,kind:'textbox'},
  {block_id:'hd:1:p:1',ordinal:30,block_type:'header_paragraph',text:'머리말',style_id:null,outline_level:null,table:null,kind:'header'},
  {block_id:'ft:1:p:1',ordinal:31,block_type:'footer_paragraph',text:'꼬리말',style_id:null,outline_level:null,table:null,kind:'footer'},
  {block_id:'fn:1:p:1',ordinal:32,block_type:'footnote_paragraph',text:'각주',style_id:null,outline_level:null,table:null,kind:'footnote'},
]});

test('office page locator is the exact compact {"slide":N}/{"part":N} form', () => {
  assert.equal(parseOfficePage('pptx_slide', '{"slide":300}'), 300);
  assert.equal(parseOfficePage('docx_part', '{"part":20000}'), 20000);
  for (const [kind, value] of [['pptx_slide','{"slide":301}'],['pptx_slide','{"slide":0}'],['pptx_slide','{"slide": 3}'],['pptx_slide','{"slide":"3"}'],
    ['pptx_slide','{"slide":3,"x":1}'],['pptx_slide','{"part":3}'],['docx_part','{"part":20001}'],['docx_part','{"part":1.5}'],['page','{"slide":1}'],['docx_part',3]])
    assert.equal(parseOfficePage(kind, value), null, `${kind} ${value}`);
  assert.equal(officePageLabel('pptx_slide', '{"slide":3}'), '슬라이드 3');
  assert.equal(officePageLabel('docx_part', '{"part":2}'), '부분 2');
});

test('slide and part content bind version, page, block positions and kinds', () => {
  assert.equal(isOfficePageContent('pptx_slide', slideContent(), '{"slide":3}', 'sv-1'), true);
  assert.equal(isOfficePageContent('docx_part', partContent(), '{"part":2}', 'sv-1'), true);
  assert.equal(isOfficePageContent('pptx_slide', slideContent(), '{"slide":2}', 'sv-1'), false);
  assert.equal(isOfficePageContent('pptx_slide', slideContent(), '{"slide":3}', 'sv-other'), false);
  assert.equal(isOfficePageContent('docx_part', slideContent(), '{"slide":3}'), false);
  for (const mutate of [v=>v.extra=1, v=>v.truncated='no', v=>v.blocks=[], v=>v.serialization_version='pptx-structure-v1', v=>v.source_sha256='bad',
    v=>v.blocks[0].slide=2, v=>v.blocks[0].object_id=3, v=>v.blocks[0].kind='notes', v=>v.blocks[1].table.column=1, v=>v.blocks[1].block_id='s:3:tb:5:d:1:r:1:c:2:p:1',
    v=>v.blocks[2].block_type='notes_paragraph', v=>v.blocks.push({...v.blocks[0]}), v=>v.blocks[1].ordinal=7, v=>v.blocks[0].extra=1, v=>v.blocks[0].text='a'.repeat(20001)]) {
    const value = slideContent(); mutate(value);
    assert.equal(isOfficePageContent('pptx_slide', value), false, String(mutate));
  }
  for (const mutate of [v=>v.part=0, v=>v.blocks[0].outline_level=10, v=>v.blocks[1].table=null, v=>v.blocks[2].kind='body', v=>v.blocks[3].block_id='hd:0:p:1',
    v=>v.blocks[4].table={body_index:1,row:1,column:1,paragraph:1}, v=>v.blocks[5].style_id=3, v=>v.serialization_version='docx-structure-v1']) {
    const value = partContent(); mutate(value);
    assert.equal(isOfficePageContent('docx_part', value), false, String(mutate));
  }
});

test('raw JSON rejects duplicate keys and the final UTF-8 256KiB bound is exact', () => {
  const raw = JSON.stringify(slideContent());
  assert.equal(isOfficePageContent('pptx_slide', raw, '{"slide":3}', 'sv-1'), true);
  assert.equal(isOfficePageContent('pptx_slide', raw.replace('"slide":3,', '"slide":2,"slide":3,')), false);
  const value = partContent();
  value.blocks[0].style_id = '';
  const base = new TextEncoder().encode(JSON.stringify(value)).length;
  value.blocks[0].style_id = 'a'.repeat(262144 - base);
  assert.equal(new TextEncoder().encode(JSON.stringify(value)).length, 262144);
  assert.equal(isOfficePageContent('docx_part', value), true);
  value.blocks[0].style_id += 'a';
  assert.equal(isOfficePageContent('docx_part', value), false);
});
