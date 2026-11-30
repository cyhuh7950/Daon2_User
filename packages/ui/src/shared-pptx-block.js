const exact=(v,keys)=>v!==null&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k));
// 서버 해석기(pptx-structure-v2) 한도: 300장, 문단 번호 10,000, 행·열 1,000, 문단 글자 20,000, 겹친 개체 번호 2..1,000,000.
const MAX_SLIDE=300,MAX_OBJECT=4294967295,MAX_PARAGRAPH=10000,MAX_CELL=1000,MAX_DUPLICATE=1000000;
export const PPTX_MAX_PARAGRAPH_CHARS=20000;
const N='([1-9][0-9]*)';
const SPACE_ID=new RegExp(`^s:${N}:(sp|nt|dg):${N}(?::d:${N})?:p:${N}$`,'u');
const TABLE_ID=new RegExp(`^s:${N}:tb:${N}(?::d:${N})?:r:${N}:c:${N}:p:${N}$`,'u');
// 블록 종류(kind) → (번호 공간, block_type)
export const PPTX_BLOCK_KINDS=Object.freeze({shape:['sp','shape_paragraph'],chart_title:['sp','chart_title_paragraph'],smartart:['dg','shape_paragraph'],notes:['nt','notes_paragraph'],table:['tb','table_cell_paragraph']});
export function pptxBlockPosition(id){
 if(typeof id!=='string'||id.length>100)return null;
 const shape=SPACE_ID.exec(id),table=shape?null:TABLE_ID.exec(id);
 if(!shape&&!table)return null;
 const number=value=>value===undefined?null:Number(value);
 const position=shape
  ?{slide:number(shape[1]),space:shape[2],object_id:number(shape[3]),duplicate:number(shape[4]),paragraph:number(shape[5])}
  :{slide:number(table[1]),space:'tb',object_id:number(table[2]),duplicate:number(table[3]),row:number(table[4]),column:number(table[5]),paragraph:number(table[6])};
 if(!Object.values(position).every(v=>v===null||typeof v==='string'||Number.isSafeInteger(v)))return null;
 if(position.slide>MAX_SLIDE||position.object_id>MAX_OBJECT||position.paragraph>MAX_PARAGRAPH)return null;
 if(position.duplicate!==null&&(position.duplicate<2||position.duplicate>MAX_DUPLICATE))return null;
 if(table&&(position.row>MAX_CELL||position.column>MAX_CELL))return null;
 return position;
}
export function parsePptxBlock(value){
 if(typeof value!=='string'||new TextEncoder().encode(value).length>256)return null;
 try{const v=JSON.parse(value);
  if(!exact(v,['block','start','end'])||Object.keys(v).join(',')!=='block,start,end'||!pptxBlockPosition(v.block)||!Number.isSafeInteger(v.start)||!Number.isSafeInteger(v.end)||v.start<0||v.end<=v.start||v.end>PPTX_MAX_PARAGRAPH_CHARS||JSON.stringify(v)!==value)return null;
  return v;
 }catch{return null;}
}
// 문자열 JSON은 같은 키가 두 번 나오면 거부한다(JSON.parse가 앞 값을 지우기 전에 검사).
export function parseUniqueJson(value,maxBytes){
 if(typeof value!=='string')return value;
 if(new TextEncoder().encode(value).length>maxBytes)return undefined;
 try{
  const tokens=value.match(/"(?:\\.|[^"\\])*"|[{}\[\]:,]/gu)??[],stack=[];
  for(let i=0;i<tokens.length;i++){const t=tokens[i];if(t==='{')stack.push(new Set());else if(t==='[')stack.push(null);else if(t==='}'||t===']')stack.pop();else if(t.startsWith('"')&&tokens[i+1]===':'&&stack.at(-1) instanceof Set){const k=JSON.parse(t);if(stack.at(-1).has(k))return undefined;stack.at(-1).add(k);}}
  return JSON.parse(value);
 }catch{return undefined;}
}
const V1_KEYS=['block_id','ordinal','slide','object_id','block_type','text','table'];
// 한 블록이 서버 해석기 모양과 맞는지(v1: 예전 엄격 해석기, v2: 지금 해석기). 맞으면 위치를 돌려준다.
export function validPptxBlock(block,version){
 const v2=version==='pptx-structure-v2';
 if(!exact(block,v2?[...V1_KEYS,'kind']:V1_KEYS))return null;
 const p=pptxBlockPosition(block.block_id);
 if(!p||block.slide!==p.slide||block.object_id!==p.object_id||!Number.isSafeInteger(block.ordinal)||block.ordinal<1||typeof block.text!=='string')return null;
 if(v2){
  const expected=Object.hasOwn(PPTX_BLOCK_KINDS,block.kind)?PPTX_BLOCK_KINDS[block.kind]:null;
  if(!expected||expected[0]!==p.space||expected[1]!==block.block_type||Array.from(block.text).length>PPTX_MAX_PARAGRAPH_CHARS)return null;
 }else if(p.space==='nt'||p.space==='dg'||p.duplicate!==null||block.ordinal>128||Array.from(block.text).length>2000)return null;
 if(p.space==='tb'){if(block.block_type!=='table_cell_paragraph'||!exact(block.table,['row','column','paragraph'])||['row','column','paragraph'].some(k=>block.table[k]!==p[k]))return null;}
 else if((!v2&&block.block_type!=='shape_paragraph')||block.table!==null)return null;
 return p;
}
export function isPptxBlockContent(value,locatorValue,sourceVersionId){
 value=parseUniqueJson(value,32768);
 if(!exact(value,['source_version_id','source_sha256','serialization_version','selected_block_id','selected_start','selected_end','blocks'])||typeof value.source_version_id!=='string'||!/^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/u.test(value.source_version_id)||typeof value.source_sha256!=='string'||!/^[0-9a-f]{64}$/u.test(value.source_sha256)||!['pptx-structure-v1','pptx-structure-v2'].includes(value.serialization_version)||(sourceVersionId!==undefined&&sourceVersionId!==value.source_version_id))return false;
 const locator=JSON.stringify({block:value.selected_block_id,start:value.selected_start,end:value.selected_end});
 const pos=pptxBlockPosition(value.selected_block_id);
 if(!parsePptxBlock(locator)||(locatorValue!==undefined&&locatorValue!==locator)||!Array.isArray(value.blocks)||value.blocks.length<1||value.blocks.length>3)return false;
 const ids=new Set();let previous=0;
 for(const block of value.blocks){
  const p=validPptxBlock(block,value.serialization_version);
  if(!p||p.slide!==pos.slide||ids.has(block.block_id)||(previous&&block.ordinal!==previous+1))return false;
  ids.add(block.block_id);previous=block.ordinal;
 }
 const selected=value.blocks.find(b=>b.block_id===value.selected_block_id);
 if(!selected||value.selected_end>Array.from(selected.text).length)return false;
 const index=value.blocks.indexOf(selected);if(index>1||(index===0&&value.blocks.length>2))return false;
 try{return new TextEncoder().encode(JSON.stringify(value)).length<=32768;}catch{return false;}
}
export function pptxBlockPositionLabel(p){
 if(!p)return 'PPTX 구간';
 if(p.space==='nt')return `슬라이드 ${p.slide} · 노트 · 문단 ${p.paragraph}`;
 return `슬라이드 ${p.slide} · ${p.space==='dg'?'SmartArt':'객체'} ${p.object_id}${p.row!==undefined?` · 표 행 ${p.row} · 열 ${p.column}`:''} · 문단 ${p.paragraph}`;
}
export function pptxBlockLabel(value){return pptxBlockPositionLabel(pptxBlockPosition(parsePptxBlock(value)?.block));}
