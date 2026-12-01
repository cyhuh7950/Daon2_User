import { parseUniqueJson } from "./shared-pptx-block.js";

const exact = (value, keys) => value !== null && typeof value === "object" && !Array.isArray(value)
  && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));

// 서버 해석기(docx-structure-v2) 한도: 번호 값(본문 순번·행·칸·문단·절·각주·글상자) 20,000, 문단 글자 20,000.
const MAX_INDEX = 20000;
export const DOCX_MAX_PARAGRAPH_CHARS = 20000;
const AREA_KINDS = Object.freeze({ hd: "header", ft: "footer", fn: "footnote", tx: "textbox" });
export const DOCX_BLOCK_TYPES = Object.freeze({ body: "paragraph", table: "table_cell_paragraph", header: "header_paragraph",
  footer: "footer_paragraph", footnote: "footnote_paragraph", textbox: "textbox_paragraph" });

export function docxBlockPosition(block) {
  if (typeof block !== "string" || block.length > 100) return null;
  const match = /^(?:p:([1-9][0-9]*)|t:([1-9][0-9]*):r:([1-9][0-9]*):c:([1-9][0-9]*):p:([1-9][0-9]*)|(hd|ft|fn|tx):([1-9][0-9]*):p:([1-9][0-9]*))$/u.exec(block);
  if (!match) return null;
  const numbers = match.slice(1).filter(value => value !== undefined && /^[0-9]+$/u.test(value)).map(Number);
  if (!numbers.every(value => Number.isSafeInteger(value) && value <= MAX_INDEX)) return null;
  if (match[1]) return { kind: "body", body_index: Number(match[1]) };
  if (match[2]) {
    const [body_index, row, column, paragraph] = match.slice(2, 6).map(Number);
    return { kind: "table", body_index, row, column, paragraph };
  }
  return { kind: AREA_KINDS[match[6]], index: Number(match[7]), paragraph: Number(match[8]) };
}

export function parseDocxBlock(value) {
  if (typeof value !== "string" || new TextEncoder().encode(value).length > 256) return null;
  try {
    const item=JSON.parse(value);
    if (!exact(item,["block","start","end"]) || Object.keys(item).join(',') !== 'block,start,end'
        || !docxBlockPosition(item.block) || !Number.isSafeInteger(item.start) || !Number.isSafeInteger(item.end)
        || item.start < 0 || item.end <= item.start || item.end > DOCX_MAX_PARAGRAPH_CHARS || JSON.stringify(item) !== value) return null;
    return item;
  } catch { return null; }
}

const V1_KEYS = ["block_id","ordinal","block_type","text","style_id","outline_level","table"];
// 한 블록이 서버 해석기 모양과 맞는지(v1: 예전 엄격 해석기, v2: 지금 해석기). 맞으면 위치를 돌려준다.
export function validDocxBlock(block, version) {
  const v2 = version === "docx-structure-v2";
  if (!exact(block, v2 ? [...V1_KEYS, "kind"] : V1_KEYS)) return null;
  const pos = docxBlockPosition(block.block_id);
  if (!pos || !Number.isSafeInteger(block.ordinal) || block.ordinal < 1 || typeof block.text !== "string"
      || (block.style_id !== null && typeof block.style_id !== "string")
      || (block.outline_level !== null && (!Number.isSafeInteger(block.outline_level) || block.outline_level < 0 || block.outline_level > 9))) return null;
  if (v2 ? (block.kind !== pos.kind || Array.from(block.text).length > DOCX_MAX_PARAGRAPH_CHARS)
      : (!["body","table"].includes(pos.kind) || block.ordinal > 128 || Array.from(block.text).length > 2000)) return null;
  if (block.block_type !== DOCX_BLOCK_TYPES[pos.kind]) return null;
  if (pos.kind === "table") {
    if (!exact(block.table,["body_index","row","column","paragraph"]) || ["body_index","row","column","paragraph"].some(key => block.table[key] !== pos[key])) return null;
  } else if (block.table !== null) return null;
  return pos;
}

export function isDocxBlockContent(value, locatorValue, sourceVersionId) {
  value = parseUniqueJson(value, 32768);
  if (!exact(value,["source_version_id","source_sha256","serialization_version","selected_block_id","selected_start","selected_end","blocks"])
      || typeof value.source_version_id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/u.test(value.source_version_id)
      || typeof value.source_sha256 !== "string" || !/^[0-9a-f]{64}$/u.test(value.source_sha256)
      || !["docx-structure-v1","docx-structure-v2"].includes(value.serialization_version)
      || (sourceVersionId !== undefined && value.source_version_id !== sourceVersionId)) return false;
  const locator=JSON.stringify({block:value.selected_block_id,start:value.selected_start,end:value.selected_end});
  if (!parseDocxBlock(locator) || (locatorValue !== undefined && locator !== locatorValue)
      || !Array.isArray(value.blocks) || value.blocks.length < 1 || value.blocks.length > 3) return false;
  const ids=new Set(); let previous=0;
  for (const block of value.blocks) {
    if (!validDocxBlock(block, value.serialization_version) || ids.has(block.block_id) || (previous && block.ordinal !== previous+1)) return false;
    ids.add(block.block_id); previous=block.ordinal;
  }
  const selected=value.blocks.find(block=>block.block_id===value.selected_block_id);
  if (!selected || value.selected_end > Array.from(selected.text).length) return false;
  // 고른 블록은 앞 블록이 있으면 둘째, 없으면(문서·영역의 첫 블록, 크기 때문에 고른 블록만 담은 경우) 첫째다.
  const index=value.blocks.indexOf(selected);
  if (index > 1 || (index === 0 && value.blocks.length > 2)) return false;
  try { return new TextEncoder().encode(JSON.stringify(value)).length <= 32768; } catch { return false; }
}

export function docxBlockPositionLabel(pos, blockId) {
  if (!pos) return "DOCX 구간";
  if (pos.kind === "table") return `표 ${pos.body_index} · 행 ${pos.row} · 열 ${pos.column} · 문단 ${pos.paragraph}`;
  if (pos.kind === "body") return `문단 ${blockId}`;
  const area = { header: "머리말", footer: "꼬리말", footnote: "각주", textbox: "글상자" }[pos.kind];
  return `${area} ${pos.index} · 문단 ${pos.paragraph}`;
}
