// 오피스 글자층 근거(WO-N11 ⓪): PPTX 슬라이드(`pptx_slide`, `{"slide":N}`)·DOCX 부분(`docx_part`, `{"part":N}`).
// 근거 보기는 그 슬라이드·부분의 블록 전부를 돌려준다. 256KiB를 넘으면 앞쪽 블록만 담고 `truncated: true`.
import { parseUniqueJson, validPptxBlock, pptxBlockPositionLabel } from "./shared-pptx-block.js";
import { validDocxBlock, docxBlockPositionLabel } from "./shared-docx-block.js";

const exact = (value, keys) => value !== null && typeof value === "object" && !Array.isArray(value)
  && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
const PAGE_KEYS = Object.freeze({ pptx_slide: "slide", docx_part: "part" });
const PAGE_MAX = Object.freeze({ pptx_slide: 300, docx_part: 20000 });
const VERSIONS = Object.freeze({ pptx_slide: "pptx-structure-v2", docx_part: "docx-structure-v2" });
export const OFFICE_PAGE_KINDS = Object.freeze(["pptx_slide", "docx_part"]);
export const OFFICE_PAGE_MAX_BYTES = 256 * 1024;

export function isOfficePageKind(kind) {
  return typeof kind === "string" && Object.hasOwn(PAGE_KEYS, kind);
}

// 정해진 모양만 받아 번호를 돌려준다. 아니면 null.
export function parseOfficePage(kind, value) {
  if (!isOfficePageKind(kind) || typeof value !== "string" || value.length > 32) return null;
  try {
    const item = JSON.parse(value), key = PAGE_KEYS[kind];
    if (!exact(item, [key]) || !Number.isSafeInteger(item[key]) || item[key] < 1 || item[key] > PAGE_MAX[kind]
        || JSON.stringify(item) !== value) return null;
    return item[key];
  } catch { return null; }
}

export function officePageLabel(kind, value) {
  const number = parseOfficePage(kind, value);
  if (number === null) return kind === "pptx_slide" ? "PPTX 구간" : "DOCX 구간";
  return kind === "pptx_slide" ? `슬라이드 ${number}` : `부분 ${number}`;
}

export function officeBlockLabel(kind, block) {
  return kind === "pptx_slide"
    ? pptxBlockPositionLabel(validPptxBlock(block, VERSIONS.pptx_slide))
    : docxBlockPositionLabel(validDocxBlock(block, VERSIONS.docx_part), block?.block_id);
}

export function isOfficePageContent(kind, value, locatorValue, sourceVersionId) {
  if (!isOfficePageKind(kind)) return false;
  value = parseUniqueJson(value, OFFICE_PAGE_MAX_BYTES);
  const key = PAGE_KEYS[kind], number = value?.[key];
  if (!exact(value, ["source_version_id", "source_sha256", "serialization_version", key, "blocks", "truncated"])
      || typeof value.source_version_id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/u.test(value.source_version_id)
      || typeof value.source_sha256 !== "string" || !/^[0-9a-f]{64}$/u.test(value.source_sha256)
      || value.serialization_version !== VERSIONS[kind] || typeof value.truncated !== "boolean"
      || parseOfficePage(kind, JSON.stringify({ [key]: number })) !== number
      || (locatorValue !== undefined && parseOfficePage(kind, locatorValue) !== number)
      || (sourceVersionId !== undefined && value.source_version_id !== sourceVersionId)
      || !Array.isArray(value.blocks) || value.blocks.length < 1 || value.blocks.length > 20000) return false;
  const ids = new Set(); let previous = 0;
  for (const block of value.blocks) {
    const position = kind === "pptx_slide" ? validPptxBlock(block, VERSIONS[kind]) : validDocxBlock(block, VERSIONS[kind]);
    if (!position || ids.has(block.block_id) || block.ordinal <= previous || (kind === "pptx_slide" && position.slide !== number)) return false;
    ids.add(block.block_id); previous = block.ordinal;
  }
  try { return new TextEncoder().encode(JSON.stringify(value)).length <= OFFICE_PAGE_MAX_BYTES; } catch { return false; }
}
