import { secureUuid } from "@daon2-user/ui/secure-uuid";
import { citationKeys, validCitationDocumentName } from "./citation-document-name.js";
import { parseImageRegion } from "@daon2-user/ui/product-workspace-model";
import { parseSheetCell } from "./sheet-cell-locator.js";
import { parseDocxBlock } from "./docx-block-locator.js";
import { parsePptxBlock } from "./pptx-block-locator.js";
import { parseOfficePage } from "./office-page-locator.js";
import { parseAudioSegment } from "./audio-segment-locator.js";
import { safeAnswerProcess, withAnswerProcess } from "./answer-process.js";

const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/;

function requiredId(value) {
  if (typeof value !== "string" || !SAFE_ID.test(value)) {
    throw new Error("QUESTION_INPUT_INVALID");
  }
  return value;
}

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function hasExactKeys(value, keys) {
  if (!isRecord(value)) return false;
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  return actual.length === expected.length && actual.every((key, index) => key === expected[index]);
}

function isSafeId(value) {
  return typeof value === "string" && SAFE_ID.test(value);
}

function isStepUpToken(value) {
  return typeof value === "string" && value.length >= 1 && value.length <= 4096
    && !/[\s\u0000-\u001f\u007f]/u.test(value);
}

function isCitationLocator(value) {
  return hasExactKeys(value, ["kind", "value"])
    && typeof value.kind === "string"
    && /^[a-z][a-z0-9_]{0,31}$/u.test(value.kind)
    && typeof value.value === "string"
    && value.value.length >= 1
    && value.value.length <= 255
    && !/[\u0000-\u001f\u007f]/u.test(value.value)
    && (value.kind !== "image_region" || parseImageRegion(value.value) !== null)
    && (value.kind !== "sheet_cell" || parseSheetCell(value.value) !== null)
    && (value.kind !== "docx_block" || parseDocxBlock(value.value) !== null)
    && (value.kind !== "pptx_block" || parsePptxBlock(value.value) !== null)
    && (!["pptx_slide", "docx_part"].includes(value.kind) || parseOfficePage(value.kind, value.value) !== null)
    && (value.kind !== "audio_segment" || parseAudioSegment(value.value) !== null);
}

function isGroundedCitation(value) {
  return hasExactKeys(value, citationKeys(value))
    && validCitationDocumentName(value)
    && isSafeId(value.citation_id)
    && isSafeId(value.source_id)
    && isSafeId(value.source_version_id)
    && isSafeId(value.evidence_span_id)
    && ["raw_source", "daon_knowledge", "mcp_daon_rag"].includes(value.origin)
    && isSafeId(value.context_item_id)
    && isCitationLocator(value.locator)
    && Number.isSafeInteger(value.page)
    && value.page >= 1
    && (value.locator.kind !== "page" || value.locator.value === String(value.page));
}

function isQuestionResponseMetadata(value) {
  const modeOk = ["work_support", "explicit_source_lookup", "source_backed_action", "approved_web_research"].includes(value.mode);
  const groundingOk = ["source_backed", "ungrounded", "source_evidence_unavailable", "web_backed"].includes(value.grounding);
  const summaryOk = value.source_scope_summary === null
    || typeof value.source_scope_summary === "string"
      && value.source_scope_summary.length <= 1_000
      && !/[\u0000-\u001f\u007f]/u.test(value.source_scope_summary);
  const mismatchOk = value.mismatch === null || (
    hasExactKeys(value.mismatch, ["code", "detail"])
    && value.mismatch.code === "SOURCE_SCOPE_MISMATCH"
    && typeof value.mismatch.detail === "string"
    && value.mismatch.detail.length >= 1
    && value.mismatch.detail.length <= 1_000
  );
  const actionsOk = Array.isArray(value.next_actions)
    && value.next_actions.length <= 4
    && value.next_actions.every((item) => typeof item === "string" && item.length >= 1 && item.length <= 120);
  return modeOk && groundingOk && summaryOk && mismatchOk && actionsOk
    && (value.grounding !== "source_evidence_unavailable" || value.mismatch !== null && value.next_actions.length > 0);
}

function knowledgeContextBody(value) {
  if (!isRecord(value) || !["raw_only", "daon_priority", "mixed"].includes(value.mode)) {
    throw new Error("QUESTION_INPUT_INVALID");
  }
  const inputResources = Array.isArray(value.resources) ? value.resources : [];
  if (inputResources.length < 1 || inputResources.length > 8) {
    throw new Error("QUESTION_INPUT_INVALID");
  }
  const resources = inputResources.map((item) => {
    if (!isRecord(item) || !/^[a-z][a-z0-9_]{0,63}$/u.test(item.resourceKind || "")) {
      throw new Error("QUESTION_INPUT_INVALID");
    }
    return {
      resource_kind: item.resourceKind,
      resource_id: requiredId(item.resourceId),
      ...(item.versionId ? { version_id: requiredId(item.versionId) } : {}),
    };
  });
  const knowledgeCount = resources.filter((item) => item.resource_kind === "knowledge_package").length;
  const otherCount = resources.length - knowledgeCount;
  const valid = value.mode === "raw_only" && otherCount && !knowledgeCount
    || value.mode === "daon_priority" && knowledgeCount
    || value.mode === "mixed" && otherCount && knowledgeCount;
  if (!valid) throw new Error("QUESTION_INPUT_INVALID");
  return { mode: value.mode, resources };
}

function questionSourceBody({ sourceId, sourceVersionId, knowledgeContext }) {
  if (knowledgeContext) {
    if (sourceId || sourceVersionId) throw new Error("QUESTION_INPUT_INVALID");
    return { knowledge_context: knowledgeContextBody(knowledgeContext) };
  }
  if (sourceId || sourceVersionId) {
    return { source_id: requiredId(sourceId), source_version_id: requiredId(sourceVersionId) };
  }
  // Source 미선택 질문은 일반 업무 상담/LLM 경로로 전달한다. 질문의
  // 의미를 클라이언트 allowlist로 판정하지 않고, 서버가 일반 상담과
  // 선택된 Source grounding을 최종 분기한다.
  return {};
}

function isGroundedAnswer(value) {
  const baseKeys = ["run_id", "run_result_id", "answer", "insufficient", "citations"];
  const metadataKeys = ["mode", "grounding", "source_scope_summary", "mismatch", "next_actions"];
  const legacyShape = hasExactKeys(value, baseKeys);
  const enrichedShape = hasExactKeys(value, [...baseKeys, ...metadataKeys]);
  return (legacyShape || enrichedShape)
    && (!enrichedShape || isQuestionResponseMetadata(value))
    && isSafeId(value.run_id)
    && isSafeId(value.run_result_id)
    && typeof value.answer === "string"
    && value.answer.length >= 1
    && value.answer.length <= 8_000
    && typeof value.insufficient === "boolean"
    && Array.isArray(value.citations)
    && value.citations.length <= 10
    && value.citations.every(isGroundedCitation);
}

async function responseData(response, signal) {
  signal?.throwIfAborted();
  const contentType = response.headers?.get?.("content-type")?.split(";", 1)[0]?.trim().toLowerCase();
  if (contentType !== "application/json") {
    if (response.status === 504) throw new Error("GATEWAY_TIMEOUT");
    if (!response.ok) throw new Error("UPSTREAM_FAILURE");
    throw new Error("QUESTION_RESPONSE_INVALID");
  }
  let payload;
  try {
    payload = await response.json();
  } catch {
    signal?.throwIfAborted();
    throw new Error("QUESTION_RESPONSE_INVALID");
  }
  signal?.throwIfAborted();
  if (!response.ok) {
    const code = payload?.error?.code;
    const error = new Error(typeof code === "string" ? code : "QUESTION_FAILED");
    // 외부 전송 차단 오류의 답변 과정(N1-1). 검사에 실패하면 null.
    error.process = safeAnswerProcess(payload?.error?.details?.process);
    throw error;
  }
  // 선택 필드 process는 떼어 따로 검사하고(틀리면 null), 열거되지 않는 속성으로 다시 붙인다.
  const data = withAnswerProcess(payload?.data);
  if (
    !hasExactKeys(payload, ["data", "meta"])
    || !isGroundedAnswer(data)
    || !isRecord(payload.meta)
    || !isSafeId(payload.meta.trace_id)
    || !isSafeId(payload.meta.workspace_id)
  ) {
    throw new Error("QUESTION_RESPONSE_INVALID");
  }
  return data;
}

export async function askGroundedQuestion(
  workspaceId,
  { notebookId, sourceId, sourceVersionId, knowledgeContext, question },
  { fetchImpl = fetch, idempotencyKey = secureUuid(), stepUpAuthorizationId, signal } = {},
) {
  const workspace = requiredId(workspaceId);
  const notebook = requiredId(notebookId);
  const sourceBody = questionSourceBody({ sourceId, sourceVersionId, knowledgeContext });
  if (
    typeof question !== "string" || !question.trim()
    || question.length > 2_000 || !SAFE_ID.test(idempotencyKey)
    || stepUpAuthorizationId !== undefined && !isStepUpToken(stepUpAuthorizationId)
  ) {
    throw new Error("QUESTION_INPUT_INVALID");
  }
  signal?.throwIfAborted();
  const response = await fetchImpl(
    `/bff/api/workspaces/${encodeURIComponent(workspace)}/questions`,
    {
      method: "POST",
      credentials: "same-origin", cache: "no-store", signal,
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify({
        notebook_id: notebook, ...sourceBody, question: question.trim(),
        ...(stepUpAuthorizationId ? { step_up_authorization_id: stepUpAuthorizationId } : {}),
      }),
    },
  );
  return responseData(response, signal);
}

export async function authorizeGroundedQuestion(
  workspaceId, { notebookId, sourceId, sourceVersionId, knowledgeContext, question, password },
  { fetchImpl = fetch, idempotencyKey, signal } = {},
) {
  const workspace = requiredId(workspaceId);
  const notebook = requiredId(notebookId);
  if (!SAFE_ID.test(idempotencyKey || "") || typeof password !== "string" || !password
    || typeof question !== "string" || !question.trim() || question.length > 2_000) {
    throw new Error("QUESTION_AUTHORIZATION_INPUT_INVALID");
  }
  signal?.throwIfAborted();
  const response = await fetchImpl(
    `/bff/api/workspaces/${encodeURIComponent(workspace)}/questions/authorization`,
    { method: "POST", credentials: "same-origin", cache: "no-store", signal, headers: {
      "Content-Type": "application/json", "Idempotency-Key": idempotencyKey,
    }, body: JSON.stringify({
      notebook_id: notebook,
      ...questionSourceBody({ sourceId, sourceVersionId, knowledgeContext }),
      question: question.trim(), password,
    }) },
  );
  signal?.throwIfAborted();
  let payload;
  try { payload = await response.json(); }
  catch { signal?.throwIfAborted(); throw new Error("QUESTION_AUTHORIZATION_RESPONSE_INVALID"); }
  signal?.throwIfAborted();
  if (!response.ok) throw new Error(payload?.error?.code || "QUESTION_AUTHORIZATION_FAILED");
  if (!isStepUpToken(payload?.data?.step_up_authorization_id)) throw new Error("QUESTION_AUTHORIZATION_RESPONSE_INVALID");
  return payload.data;
}

export function citationContentUrl(workspaceId, citation, { notebookId } = {}) {
  const workspace = requiredId(workspaceId);
  const citationId = requiredId(citation?.citation_id);
  const notebook = requiredId(notebookId);
  const page = Number(citation?.page);
  if (!Number.isSafeInteger(page) || page < 1) throw new Error("CITATION_INPUT_INVALID");
  const base = `/bff/api/workspaces/${encodeURIComponent(workspace)}/citations/${encodeURIComponent(citationId)}/content?notebook_id=${encodeURIComponent(notebook)}`;
  return citation?.locator?.kind === "page" ? `${base}#page=${page}` : base;
}
import { isGeneralConversationIntent } from "@daon2-user/ui/conversation-intent";
