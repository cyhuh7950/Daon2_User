// 답변 표시 규칙. 문서명은 승인 지식 인용에만 온다.
import { msg } from "./studio-messages.ko.js";

export const CITATION_KEYS = Object.freeze(["citation_id", "source_id", "source_version_id", "evidence_span_id", "page", "origin", "context_item_id", "locator"]);
const NAMED_ORIGINS = new Set(["mcp_daon_rag", "mcp_external"]);
// 노트북 소스가 아닌 바깥 근거(승인 지식·연결한 MCP). 원문은 새 창에서 저장본으로 본다.
export const isOutsideCitation = (citation) => NAMED_ORIGINS.has(citation?.origin);

export function citationKeys(value) {
  const named = value && typeof value === "object" && NAMED_ORIGINS.has(value.origin) && "document_name" in value;
  return named ? [...CITATION_KEYS, "document_name"] : CITATION_KEYS;
}

export function validCitationDocumentName(value) {
  return !("document_name" in value) || (typeof value.document_name === "string" && value.document_name.length >= 1 && value.document_name.length <= 1024);
}

// 서버가 붙인 지식 종류(온톨로지·규칙·GraphRAG·승인 자산·규칙 판정)는 그대로, 문서는 "문서 · 이름 N쪽"으로 보인다.
const NAMED_KNOWLEDGE = /^(온톨로지|규칙|규칙 판정|GraphRAG|승인 자산) · /u;

export function approvedKnowledgeCitationLabel(citation) {
  if (citation.origin === "mcp_external") return citation.document_name ?? "MCP";
  if (NAMED_KNOWLEDGE.test(citation.document_name ?? "")) return citation.document_name;
  return `문서 · ${citation.document_name ?? "승인 지식"} ${citation.page}쪽`;
}

// NB2-U1 Citation 출처 라벨: daon_knowledge→승인 지식, mcp_daon_rag→문서 근거, mcp_law→법령, mcp_external→MCP, raw_source→소스 이름(모르면 "소스").
const ORIGIN_LABELS = new Set(["daon_knowledge", "mcp_daon_rag", "mcp_law", "mcp_external"]);

export function citationOriginLabel(citation, sourceName) {
  if (ORIGIN_LABELS.has(citation?.origin)) return msg(`notebook.question_tools.origin.${citation.origin}`);
  const name = typeof sourceName === "string" ? sourceName.trim() : "";
  return name || msg("notebook.question_tools.origin.raw_source");
}

// 문서 근거 Citation의 출처 라벨 뒤에 붙는 부분: 지식 종류가 붙은 이름은 그대로, 문서는 "이름 N쪽".
export function approvedKnowledgeCitationDetail(citation) {
  if (citation.origin === "mcp_external") return citation.document_name ?? msg("notebook.question_tools.origin.raw_source"); // MCP 결과에는 쪽이 없다
  if (NAMED_KNOWLEDGE.test(citation.document_name ?? "")) return citation.document_name;
  const page = msg("notebook.question_tools.origin.page", { page: citation.page });
  return citation.document_name ? `${citation.document_name} ${page}` : page;
}

export function usesApprovedKnowledge(answer) {
  return Boolean(answer?.citations?.some((citation) => citation.origin === "mcp_daon_rag"));
}

export function usesMcp(answer) {
  return Boolean(answer?.citations?.some((citation) => citation.origin === "mcp_external"));
}

// 한글 조합 중의 Enter는 글자 확정이므로 전송하지 않는다.
export function shouldSubmitOnEnter(event) {
  const native = event.nativeEvent ?? event;
  return event.key === "Enter" && !event.shiftKey && !native.isComposing && native.keyCode !== 229;
}

function segments(text) {
  return text.split(/\*\*(?=\S)(.+?)(?<=\S)\*\*/u)
    .map((part, index) => ({ text: part, bold: index % 2 === 1 }))
    .filter((part) => part.text.length > 0);
}

export function parseAnswerBlocks(text) {
  const blocks = [];
  for (const line of text.split(/\r?\n/u)) {
    const content = line.trim();
    if (!content) continue;
    const item = content.match(/^[-*•]\s+(.+)$/u);
    if (item) {
      const last = blocks[blocks.length - 1];
      if (last?.type === "list") last.items.push(segments(item[1]));
      else blocks.push({ type: "list", items: [segments(item[1])] });
      continue;
    }
    const heading = content.match(/^#{1,6}\s+(.+)$/u);
    blocks.push({ type: "paragraph", segments: heading ? [{ text: heading[1].replaceAll("**", ""), bold: true }] : segments(content) });
  }
  return blocks;
}

/** 이름이 같은 근거 칩·근거 항목에만 순번(" 1", " 2")을 붙인다(후속 A-4). 칩마다 열리는 위치는 그대로다. */
export function numberDuplicateLabels(labels) {
  const total = new Map();
  for (const label of labels) total.set(label, (total.get(label) ?? 0) + 1);
  const seen = new Map();
  return labels.map((label) => {
    if (total.get(label) < 2) return label;
    const n = (seen.get(label) ?? 0) + 1;
    seen.set(label, n);
    return `${label} ${n}`;
  });
}
