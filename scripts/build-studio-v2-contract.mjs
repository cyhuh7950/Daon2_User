#!/usr/bin/env node
// Studio v2 OpenAPI 계약 생성기. 기존 v1 계약(openapi.json, 동결)은 건드리지 않는다.
//   node scripts/build-studio-v2-contract.mjs          생성 결과가 저장된 파일과 같은지 검사한다.
//   node scripts/build-studio-v2-contract.mjs --write  packages/contracts/openapi/v1/studio-v2.openapi.json 갱신
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const CONTRACT_PATH = path.join(root, "packages", "contracts", "openapi", "v1", "studio-v2.openapi.json");

export const ERROR_CODES = [
  "INVALID_REQUEST", "AUTHENTICATION_REQUIRED", "RESOURCE_UNAVAILABLE", "IDEMPOTENCY_CONFLICT", "EXPORT_FORMAT_UNSUPPORTED",
  "STUDIO_INPUT_INVALID", "STUDIO_SERVICE_UNAVAILABLE", "STUDIO_DATABASE_UNAVAILABLE", "STUDIO_NO_READY_SOURCE",
  "STUDIO_TYPE_UNAVAILABLE", "STUDIO_VERSION_CONFLICT", "STUDIO_VALIDATION_FAILED", "STUDIO_GENERATION_FAILED",
  "STUDIO_CANCELLED", "STUDIO_EXTERNAL_PROVIDER_UNSUPPORTED", "STUDIO_REVISION_TOO_LARGE", "STUDIO_SOURCE_TOO_LARGE",
  "NOTEBOOK_SCOPE_REQUIRED", "NOTEBOOK_SCOPE_MISMATCH", "OBJECT_STORAGE_UNAVAILABLE",
  "CHAT_EDIT_UNSUPPORTED", "CHAT_EDIT_BUSY", "CHAT_EDIT_STALE", "CHAT_EDIT_INVALID", "CHAT_EDIT_TOO_LARGE", "CHAT_EDIT_STATE_INVALID",
  "FORBIDDEN", "STUDIO_OUTPUT_NOT_FOUND", "OUTPUT_NOT_MEMO", "MEMO_SOURCE_EXISTS", "MEMO_EMPTY", "MEMO_TOO_LARGE",
  "MEMO_SOURCE_NOT_LINKED", "MEMO_SOURCE_UNCHANGED", "SOURCE_PROCESSING_ACTIVE",
  "OUTLINE_INVALID", "OUTLINE_REVIEW_PENDING",
  // WO-N9 데이터 집계: 표 정보·생성 실패 코드.
  "STUDIO_SOURCE_UNAVAILABLE", "TABLE_TOO_LARGE", "TABLE_TIMEOUT", "TABLE_SHEET_NOT_FOUND", "TABLE_HEADER_INVALID",
  "TABLE_FORMAT_UNSUPPORTED", "TABLE_ENCODING_UNSUPPORTED", "AGGREGATION_FILTER_VALUE_NOT_FOUND", "AGGREGATION_UNSUPPORTED",
  "AGGREGATION_TOO_LARGE", "AGGREGATION_TOO_MANY_GROUPS",
  // WO-N11 ③-0 문서 템플릿 저장소를 읽지 못함(확인 단계 확정 503).
  "TEMPLATE_UNAVAILABLE",
  // 삽화(3단계): 편집형 표현인데 이미지 생성 모델을 쓸 수 없음(접수 거부 409). 기본형 보강 작업 9부터 접수에서 더는 내지 않는다
  // (그림 모델이 없으면 생성에서 실패 정책으로 처리). 이전 응답과의 호환을 위해 코드만 남긴다.
  "STUDIO_IMAGE_MODEL_REQUIRED",
];
const ref = (name) => ({ $ref: `#/components/schemas/${name}` });
const exact = (properties, required = Object.keys(properties)) => ({ type: "object", additionalProperties: false, required, properties });
const id = { type: "string", pattern: "^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$" };
const time = { type: "string", format: "date-time" };
const nullable = (schema) => ({ ...schema, type: [schema.type, "null"] });
const TYPE_IDS = ["report", "data_table", "mind_map", "flashcards", "quiz", "slides", "infographic", "audio_overview", "video_overview", "memo", "authored_document"];
const STATUS = ["queued", "generating", "completed", "failed", "cancelled"];

const schemas = {
  StudioV2Error: exact({ error: exact({ code: { type: "string", enum: ERROR_CODES }, trace_id: { type: "string" }, retryable: { type: "boolean" } }, ["code"]) }, ["error"]),
  StudioV2Meta: { type: "object", properties: { trace_id: { type: "string" }, workspace_id: id, replayed: { type: "boolean" } }, additionalProperties: false },
  StudioV2Type: exact({
    type_id: { type: "string", enum: TYPE_IDS }, formats: { type: "array", items: { type: "string" } },
    presets: { type: "array", items: { type: "string" } }, export_formats: { type: "array", items: { type: "string" } },
    default_format: nullable({ type: "string" }), available: { type: "boolean" },
    reason: { type: "string", enum: ["STUDIO_TYPE_UNAVAILABLE"] }, settings_schema: { type: "object" },
  }, ["type_id", "formats", "presets", "export_formats", "default_format", "available", "settings_schema"]),
  StudioV2Types: exact({ types: { type: "array", items: ref("StudioV2Type") }, limits: { type: "object", additionalProperties: false, required: ["user_concurrency"], properties: { user_concurrency: { type: "integer", minimum: 1 } } },
    // 삽화(3단계): 이미지 생성 모델 사용 가능 여부·검사 가능 여부(모델 능력과 사용자 설정을 합친 값)·사용자 그림 상한. 이전 서버 응답(키 없음)도 받는다.
    illustration: exact({ available: { type: "boolean" }, inspect_available: { type: "boolean" }, max_images: { type: "integer", minimum: 1 },
      // 사용자 그림 설정의 표현(basic=기본형, editable=기본형 + 그림). 접수 때 이 값으로 settings.expression을 채운다.
      expression: { type: "string", enum: ["basic", "editable"] } }) }, ["types", "limits"]),
  StudioV2CreateRequest: exact({
    type_id: { type: "string", enum: TYPE_IDS }, format_id: { type: "string", maxLength: 64 },
    settings: { type: "object" }, source_version_ids: { type: "array", maxItems: 64, items: id },
  }, ["type_id"]),
  StudioV2CreateReceipt: exact({ output_id: id, job_id: id, status: { type: "string", enum: STATUS } }),
  StudioV2Output: exact({
    output_id: id, type_id: { type: "string", enum: TYPE_IDS }, format_id: nullable({ type: "string" }),
    title: { type: "string", minLength: 1, maxLength: 160 }, status: { type: "string", enum: STATUS },
    error_code: nullable({ type: "string" }), source_count: { type: "integer", minimum: 0 },
    current_revision: { type: "integer", minimum: 0 }, created_at: time, updated_at: time, stale: { type: "boolean" },
    // 진행 중(leased·generating) 생성 작업의 진행률·진행 문구(WO-N1 NB4-F2). 진행 중이 아니면 null. 심층 조사: "계획" → "찾기 n/m" → "작성".
    progress: { oneOf: [exact({ pct: { type: "integer", minimum: 0, maximum: 100 }, note: nullable({ type: "string", maxLength: 200 }) }), { type: "null" }] },
    // 목록에서만: 지금 리비전이 멈춘(paused) 목차 작성 세션(WO-N12). 출력 상태가 completed여도 카드는 완성·내려받기가 아니라 멈춤으로 보인다.
    authoring_paused: { type: "boolean" },
  }, ["output_id", "type_id", "format_id", "title", "status", "error_code", "source_count", "current_revision", "created_at", "updated_at", "stale"]),
  StudioV2OutputPage: exact({ items: { type: "array", maxItems: 50, items: ref("StudioV2Output") }, next_cursor: nullable({ type: "string" }) }),
  StudioV2Evidence: exact({
    ref_id: id, source_version_id: nullable(id), evidence_span_id: nullable(id), locator_kind: nullable({ type: "string" }),
    locator_value: nullable({ type: "string" }), origin: { type: "string", enum: ["notebook_source", "mcp_daon_rag", "mcp_daon", "mcp_law"] },
    has_snapshot: { type: "boolean" }, source_name: nullable({ type: "string" }),
  }, ["ref_id", "source_version_id", "evidence_span_id", "locator_kind", "locator_value", "origin", "has_snapshot"]),
  StudioV2OutputDetail: {
    allOf: [ref("StudioV2Output"), exact({
      settings: { type: "object" },
      revision: nullable({ type: "object" }), evidence: { type: "array", items: ref("StudioV2Evidence") },
      assets: { type: "array", items: exact({ kind: { type: "string" }, bytes: { type: "integer" }, revision_no: { type: "integer" } }) },
      source_link: { description: "Memo outputs only (null when the memo is not used as a source).", oneOf: [ref("StudioV2MemoSourceLink"), { type: "null" }] },
    }, ["settings", "revision", "evidence", "assets"])],
  },
  StudioV2MemoSourceLink: exact({ source_id: id, reflected_revision_no: { type: "integer", minimum: 1 }, outdated: { type: "boolean" } }),
  StudioV2MemoSourceReceipt: exact({ source_id: id, source_version_id: id, state: { type: "string" } }),
  StudioV2MemoSourceReflectReceipt: exact({ source_id: id, source_version_id: id }),
  StudioV2RenameRequest: exact({ title: { type: "string", minLength: 1, maxLength: 160 } }),
  StudioV2RenameReceipt: exact({ output_id: id, title: { type: "string" }, updated_at: time }),
  StudioV2RevisionRequest: exact({ content: { type: "object" }, change_reason: { type: "string", maxLength: 200 } }, ["content"]),
  StudioV2RevisionReceipt: exact({ output_id: id, revision_no: { type: "integer", minimum: 1 } }),
  StudioV2RegenerateRequest: exact({ settings: { type: "object" } }, []),
  // 슬라이드·동영상 생성 전 구성 확인(WO-N1 NB3-F1). settings.confirmed_outline은 아래 객체를 JSON 문자열로 담는다.
  // confirm_outline="yes"이면 revision.content.body.outline_review(같은 항목 모양)에서 멈추고, 확정은 regenerate {confirm_outline:"no", confirmed_outline}.
  StudioV2SlidesConfirmedOutline: exact({
    title: { type: "string", maxLength: 160 },
    slides: { type: "array", minItems: 1, maxItems: 30, items: exact({
      title: { type: "string", minLength: 1, maxLength: 100 }, points: { type: "array", maxItems: 5, items: { type: "string", maxLength: 120 } },
    }, ["title"]) },
  }, ["slides"]),
  StudioV2VideoConfirmedOutline: exact({
    title: { type: "string", maxLength: 160 },
    scenes: { type: "array", minItems: 1, maxItems: 20, items: exact({
      title: { type: "string", minLength: 1, maxLength: 100 }, narration_summary: { type: "string", maxLength: 600 },
      bullets: { type: "array", maxItems: 5, items: { type: "string", maxLength: 120 } },
    }, ["title"]) },
  }, ["scenes"]),
  // 심층 조사(WO-N1 NB4-F2, 정정 C-5): type_id "report" 생성·재생성 settings에 아래 두 값을 함께 넣는다(소스 source_version_ids는 보내지 않음, 보내면 400).
  // confirm_outline "yes"·confirmed_outline과 함께 쓰면 400 STUDIO_INPUT_INVALID. 실패 산출물 error_code: RESEARCH_TIMEOUT(10분), DISCOVERY_SCOPE_UNAVAILABLE,
  // DISCOVERY_CONNECTOR_FAILED, DISCOVERY_UNAVAILABLE, RESEARCH_NO_EVIDENCE, STUDIO_VALIDATION_FAILED(근거 있는 문장 없음), STUDIO_TYPE_UNAVAILABLE(조사 생성기 없음).
  StudioV2ResearchSettings: exact({
    research_query: { type: "string", minLength: 1, maxLength: 500 },
    research_scopes: { type: "array", minItems: 1, maxItems: 2, uniqueItems: true, items: { type: "string", enum: ["knowledge", "documents"] } },
  }),
  // 완료된 심층 조사 보고서의 revision.content.research. candidates는 자료 찾기(source-discovery) 후보와 같은 모양이며 candidates[i]가 근거 라벨 S{i+1}이다.
  // 근거 없는 문장은 본문 블록 refs=[]와 글 앞 "근거 부족: "으로 저장되고 warnings에 UNSUPPORTED_CLAIM이 남는다.
  StudioV2ResearchContent: exact({
    query: { type: "string", minLength: 1, maxLength: 500 },
    sub_questions: { type: "array", minItems: 1, maxItems: 5, items: { type: "string", maxLength: 200 } },
    candidates: { type: "array", maxItems: 40, items: exact({
      candidate_id: id, kind: { type: "string", enum: ["knowledge_package", "document"] }, title: { type: "string", maxLength: 200 },
      origin_label: { type: "string", maxLength: 120 }, reason: { type: "string", maxLength: 200 }, preview: { type: "string", maxLength: 300 },
      action: { type: "string", enum: ["add_scope", "add_source"] }, ref: { type: "object" },
    }) },
    unavailable: { type: "array", items: exact({ scope: { type: "string", enum: ["knowledge", "documents"] }, reason: { type: "string" } }) },
    tool_calls: { type: "integer", minimum: 0, maximum: 12 },
  }),
  StudioV2EditTurnRequest: exact({ instruction: { type: "string", minLength: 1, maxLength: 2000 } }),
  StudioV2EditTurnReceipt: exact({ turn_id: id, job_id: id, state: { type: "string", enum: ["queued", "working", "ready", "no_change", "failed", "applied", "discarded"] } }),
  StudioV2EditTurnApplyReceipt: exact({ output_id: id, turn_id: id, revision_no: { type: "integer", minimum: 1 } }),
  StudioV2EditTurn: exact({
    turn_id: id, output_id: id, base_revision: { type: "integer", minimum: 1 }, instruction: { type: "string", minLength: 1, maxLength: 2000 },
    state: { type: "string", enum: ["queued", "working", "ready", "no_change", "failed", "applied", "discarded"] }, reply: nullable({ type: "string" }),
    changes: { type: "array", items: exact({ op: { type: "string", enum: ["replace", "insert_after", "delete"] }, id: { type: "string" }, before_text: { type: "string" }, after_text: { type: "string" }, reason: { type: "string" } }) },
    error_code: nullable({ type: "string" }), applied_revision: nullable({ type: "integer", minimum: 1 }), created_at: time,
    preview_html: nullable({ type: "string" }),
  }),
  StudioV2EditTurnList: exact({ turns: { type: "array", items: ref("StudioV2EditTurn") } }),
  StudioV2CancelReceipt: exact({ output_id: id, cancel_requested: { type: "boolean" } }),
  StudioV2Provenance: exact({
    output_id: id, revision_no: { type: "integer" }, type_id: { type: "string" }, format_id: nullable({ type: "string" }),
    instruction: exact({ focus: { type: ["string", "null"] }, customization_applied: { type: "boolean" } }),
    illustration: { type: "object", additionalProperties: false, properties: { provider: { type: "string" }, model: { type: "string" }, style: { type: "string" } } },
    settings: { type: "object" },
    sources: { type: "array", items: exact({ source_version_id: id, source_id: nullable(id), name: nullable({ type: "string" }), changed: { type: "boolean" } }) },
    evidence: { type: "array", items: ref("StudioV2Evidence") },
  }, ["output_id", "revision_no", "type_id", "format_id", "instruction", "settings", "sources", "evidence"]),
  StudioV2Sharing: exact({ scope: { type: "string", enum: ["notebook"] }, public_link: { type: "boolean", const: false }, notebook_id: id }),
  StudioV2LearningRequest: exact({ revision_no: { type: "integer", minimum: 1 }, kind: { type: "string", enum: ["flashcard", "quiz"] }, payload: { type: "object" } }),
  StudioV2LearningReceipt: exact({ attempt_id: id }),
  StudioV2LearningAttempt: exact({ attempt_id: id, revision_no: { type: "integer" }, kind: { type: "string" }, payload: { type: "object" }, created_at: time }),
  StudioV2LearningAttempts: exact({ items: { type: "array", items: ref("StudioV2LearningAttempt") } }),
  StudioV2Customization: exact({ instruction: { type: "string", maxLength: 4000 }, version: { type: "integer", minimum: 0 } }),
  StudioV2CustomizationRequest: exact({ instruction: { type: "string", maxLength: 4000 } }),
  StudioV2MemoRequest: exact({ title: { type: "string", maxLength: 160 }, markdown: { type: "string", maxLength: 200000 }, from_run_result_id: { type: "string", maxLength: 256 }, from_output_id: { type: "string", maxLength: 256 } }, []),
  StudioV2MemoReceipt: exact({ output_id: id, status: { type: "string", enum: ["completed"] }, replayed: { type: "boolean" } }),
};

Object.assign(schemas, {
  StudioV2AuthoringTemplates: exact({ templates: { type: "array", items: { type: "object" } } }),
  StudioV2AuthoringCreateRequest: exact({ template_id: { type: "string", maxLength: 64 }, request_text: { type: "string", maxLength: 500 }, target_pages: { type: "integer", minimum: 1, maximum: 100 }, confirm_material: { type: "boolean" } }, []),
  StudioV2AuthoringControlRequest: exact({ action: { type: "string", enum: ["pause", "resume", "reopen", "redo", "material", "replan"] }, expected_revision: { type: "integer", minimum: 1 }, unit_key: { type: "string", maxLength: 128 }, material_refs: { type: "array", maxItems: 40, items: { type: "string" } },
    // 목차 PPT 세션(WO-N12): redo + slide_no = 장표 하나만 다시 쓰기, replan = 잎 하나 다시 기획
    slide_no: { type: "integer", minimum: 1, maximum: 300 } }, ["action"]),
  StudioV2AuthoringUnitEditRequest: exact({ expected_revision: { type: "integer", minimum: 1 }, paragraphs: { type: "array", minItems: 1, maxItems: 40, items: { type: "string" } } }, ["expected_revision", "paragraphs"]),
  // units = 소목차 단위 바꾸기(지금 동작), outline = 목차 세션의 목차째 바꾸기(WO-N12 작업 10, 멈춤 상태만). 둘 중 정확히 하나.
  StudioV2AuthoringOutlineRequest: { ...exact({ expected_revision: { type: "integer", minimum: 1 }, units: { type: "array", minItems: 1, maxItems: 60, items: { type: "object" } },
    outline: { type: "array", maxItems: 400, items: { type: "object" } }, confirm: { type: "boolean" } }, ["expected_revision"]),
    oneOf: [{ required: ["units"] }, { required: ["outline"] }] },
  StudioV2AuthoringControlReceipt: { type: "object", required: ["output_id"], properties: { output_id: id, revision_no: { type: "integer" }, state: { type: "string" }, queued: { type: "boolean" }, pause_requested: { type: "boolean" }, affected: { type: "array", items: { type: "string" } },
    // 목차째 바꾸기(WO-N12): 지워지거나 잠금이 풀려 다시 쓰이는 잠긴(사람이 고친) 단위 키
    removed_locked: { type: "array", items: { type: "string" } }, applied: { type: "boolean" } } },
  StudioV2AuthoringSession: { type: "object", required: ["state", "template_id", "revision_no"], properties: {
    output_id: id, template_id: { type: "string" }, analysis: { type: ["string", "null"] }, style: { type: ["string", "null"] }, state: { type: "string", enum: ["collecting", "analyzing", "review", "generating", "paused", "completed", "failed", "cancelled"] },
    inputs: { type: "object" }, assumptions: { type: "array" }, pending_questions: { type: "array", description: "노트북 소스 선택 질문의 kind는 source_ref이다. 기준 약관 질문은 max_sources=1을 함께 반환한다." }, requests: { type: "array" }, requirements: { type: "array" },
    plan: { type: ["object", "null"] }, output_formats: { type: "array" }, document: { type: ["object", "null"] }, revision_no: { type: "integer" }, job_status: { type: "string" },
    pause_reason: { type: ["string", "null"] }, target_pages: { type: ["integer", "null"] },
    // 목차 세션(WO-N12). outline_estimate는 목차가 있을 때만: 저장된 목표·형식으로 나눈 예상(서버가 올린 목표는 target_pages, raised)
    outline: { type: ["array", "null"] }, outline_meta: { type: ["object", "null"] }, outline_alloc: { type: ["object", "null"] }, progress: { type: ["object", "null"] },
    // 목차 PPT 세션: 문서 전체 용어집 [{term, value}](먼저 정한 것 우선, JSON 2KB 이하)
    glossary: { type: ["array", "null"] },
    outline_estimate: { type: "object", required: ["pages", "units", "calls", "minutes", "format", "target_pages", "raised", "alloc"], properties: {
      pages: { type: "integer" }, units: { type: "integer" }, calls: { type: "integer" }, minutes: { type: "integer" }, format: { type: "string", enum: ["pptx", "docx"] },
      unit_label: { type: "string" }, target_pages: { type: "integer" }, requested_pages: { type: ["integer", "null"] }, raised: { type: "boolean" }, alloc: { type: "object" } } },
    terms_review: { type: ["array", "null"], items: exact({ unit_key: id, quote: { type: "string", maxLength: 600 }, reason: { type: "string", maxLength: 300 } }, ["unit_key", "quote", "reason"]) } } },
  StudioV2AuthoringAnswersRequest: exact({ expected_revision: { type: "integer", minimum: 1 }, answers: { type: "array", maxItems: 10,
    description: "소스 답변은 key와 source_version_ids를 보낸다. rfp_document는 제안요청서, reference_proposals는 기존 제안서, base_terms는 기준 약관 한 건이다. 기존 knowledge_ref 답변은 해당 템플릿·세션에서 계속 지원한다." }, skip_remaining: { type: "boolean" } }, ["expected_revision", "answers"]),
  StudioV2AuthoringReviewRequest: exact({ expected_revision: { type: "integer", minimum: 1 }, requirements: { type: "array" }, plan_sections: { type: "array" },
    output_formats: { type: "array" }, confirm: { type: "boolean" },
    // 틀 학습 문서와 쓸 템플릿 선택지(WO-N11 ③-0: "notebook:<판>"·"dt-…"·"generate:<판>"·"none")
    style_source_version_id: id, template_id: { type: "string", minLength: 1, maxLength: 300, pattern: "^[A-Za-z0-9][A-Za-z0-9._:-]{0,299}$" },
    // 목차 세션(WO-N12): 고친 목차와 목표 분량(PPT 장·워드 쪽, 목차 세션 1~300, 그 밖 1~70). 목차가 없는 세션에 outline을 보내면 422
    outline: { type: "array", maxItems: 400, items: { type: "object" } }, target_pages: { type: "integer", minimum: 1, maximum: 300 } }, ["expected_revision"]),
  StudioV2AuthoringReceipt: { type: "object", required: ["output_id", "revision_no"], properties: { output_id: id, revision_no: { type: "integer" }, state: { type: "string" }, queued: { type: "boolean" } } },
});

const envelope = (name) => ({ type: "object", additionalProperties: false, required: ["data", "meta"], properties: { data: ref(name), meta: ref("StudioV2Meta") } });
// WO-N9 데이터 집계 표 정보: 시트 이름·열 이름과 종류·행 수만. 셀 값은 없다.
// error_code(선택): 시트 목록은 읽었지만 고른 시트를 표로 읽지 못했을 때(TABLE_*). 이때 columns는 비고 row_count는 0이다.
schemas.StudioV2TableProfile = exact({
  sheets: { type: "array", items: { type: "string" } },
  columns: { type: "array", items: exact({ name: { type: "string" }, kind: { type: "string", enum: ["date", "number", "text"] } }) },
  row_count: { type: "integer", minimum: 0 },
  error_code: { type: "string", enum: ["TABLE_TOO_LARGE", "TABLE_HEADER_INVALID", "TABLE_SHEET_NOT_FOUND", "TABLE_FORMAT_UNSUPPORTED", "TABLE_ENCODING_UNSUPPORTED", "TABLE_TIMEOUT"] },
}, ["sheets", "columns", "row_count"]);
for (const name of ["TableProfile", "EditTurnReceipt", "EditTurnApplyReceipt", "EditTurnList", "AuthoringTemplates", "AuthoringSession", "AuthoringReceipt", "AuthoringControlReceipt", "Types", "CreateReceipt", "OutputPage", "OutputDetail", "RenameReceipt", "RevisionReceipt", "CancelReceipt", "Provenance",
  "Sharing", "LearningReceipt", "LearningAttempts", "Customization", "MemoReceipt", "MemoSourceReceipt", "MemoSourceReflectReceipt"]) schemas[`StudioV2${name}Envelope`] = envelope(`StudioV2${name}`);

const parameters = {
  WorkspaceId: { name: "id", in: "path", required: true, schema: id },
  NotebookId: { name: "notebook_id", in: "path", required: true, schema: id },
  OutputId: { name: "output_id", in: "path", required: true, schema: { type: "string", pattern: "^sv2-[0-9a-f]{32}$" } },
  TurnId: { name: "turn_id", in: "path", required: true, schema: { type: "string", pattern: "^svt-[0-9a-f]{32}$" } },
  UnitKey: { name: "unit_key", in: "path", required: true, schema: { type: "string", maxLength: 128 } },
  RefId: { name: "ref_id", in: "path", required: true, schema: id },
  FormatName: { name: "format_name", in: "path", required: true, schema: { type: "string", enum: ["docx", "pdf", "md", "txt", "xlsx", "csv", "json", "svg", "png", "pptx", "mp3", "wav", "mp4"] } },
  IdempotencyKey: { name: "Idempotency-Key", in: "header", required: true, schema: { type: "string", minLength: 16, maxLength: 128 } },
  IfMatch: { name: "If-Match", in: "header", required: false, schema: { type: "string" } },
  Revision: { name: "revision", in: "query", required: false, schema: { type: "integer", minimum: 1 } },
  Cursor: { name: "cursor", in: "query", required: false, schema: { type: "string" } },
  Limit: { name: "limit", in: "query", required: false, schema: { type: "integer", minimum: 1, maximum: 50 } },
  SourceVersionId: { name: "source_version_id", in: "query", required: true, schema: id },
  Sheet: { name: "sheet", in: "query", required: false, schema: { type: "string", maxLength: 120 } },
  HeaderRow: { name: "header_row", in: "query", required: false, schema: { type: "integer", minimum: 1, maximum: 50 } },
};
const P = (name) => ({ $ref: `#/components/parameters/${name}` });
const base = [P("WorkspaceId"), P("NotebookId")];
const out = [...base, P("OutputId")];
const json = (name) => ({ required: true, content: { "application/json": { schema: ref(name) } } });
const okJson = (name, description = "OK") => ({ description, content: { "application/json": { schema: ref(name) } } });
const errorResponses = {
  "400": { description: "Invalid request", content: { "application/json": { schema: ref("StudioV2Error") } } },
  "401": { description: "Authentication required", content: { "application/json": { schema: ref("StudioV2Error") } } },
  "404": { description: "Resource unavailable", content: { "application/json": { schema: ref("StudioV2Error") } } },
  "409": { description: "Conflict", content: { "application/json": { schema: ref("StudioV2Error") } } },
};
// 메모를 소스로(WO-N1 NB1-F2): 보기 권한만 있으면 403, 빈 메모·메모 아님 422, 본문이 TXT 상한(32 KiB)을 넘으면 413.
const memoErrors = {
  "403": { description: "Edit permission required", content: { "application/json": { schema: ref("StudioV2Error") } } },
  "413": { description: "Memo is larger than the text source limit", content: { "application/json": { schema: ref("StudioV2Error") } } },
  "422": { description: "Not a memo or empty memo", content: { "application/json": { schema: ref("StudioV2Error") } } },
};
// 슬라이드·동영상 확정 목록(settings.confirmed_outline) 검증 실패: 빈 목록·상한(30장/20장면) 초과·빈 제목·형식 오류.
const outlineErrors = {
  "422": { description: "Confirmed outline is invalid (OUTLINE_INVALID)", content: { "application/json": { schema: ref("StudioV2Error") } } },
};
schemas.StudioV2EmptyRequest = exact({}, []);
const op = (operationId, parameters, responses, requestBody) => ({
  operationId, parameters, ...(requestBody ? { requestBody } : {}), responses: { ...responses, ...errorResponses },
});
const S = "/api/v1/workspaces/{id}/notebooks/{notebook_id}/studio";
const binary = (description) => ({ description, headers: { ETag: { schema: { type: "string" } }, "Content-Disposition": { schema: { type: "string" } } },
  content: { "application/octet-stream": { schema: { type: "string", format: "binary" } } } });
// 화면 표시용 파일(내려받기가 아니라 내보내기 추가 인증을 받지 않는다)
const viewFile = (description, type) => ({ description, headers: { ETag: { schema: { type: "string" } } }, content: { [type]: { schema: { type: "string", format: "binary" } } } });

const paths = {
  [`${S}/types`]: { get: op("listStudioV2Types", base, { "200": okJson("StudioV2TypesEnvelope") }) },
  [`${S}/table-profile`]: { get: op("getStudioV2TableProfile", [...base, P("SourceVersionId"), P("Sheet"), P("HeaderRow")], {
    "200": okJson("StudioV2TableProfileEnvelope"),
    "422": { description: "Table cannot be read (TABLE_*)", content: { "application/json": { schema: ref("StudioV2Error") } } },
    "503": { description: "Object storage unavailable", content: { "application/json": { schema: ref("StudioV2Error") } } },
  }) },
  [`${S}/outputs`]: {
    get: op("listStudioV2Outputs", [...base, P("Cursor"), P("Limit")], { "200": okJson("StudioV2OutputPageEnvelope") }),
    post: op("createStudioV2Output", [...base, P("IdempotencyKey")], { "200": okJson("StudioV2CreateReceiptEnvelope", "Replayed"), "202": okJson("StudioV2CreateReceiptEnvelope", "Accepted"), ...outlineErrors }, json("StudioV2CreateRequest")),
  },
  [`${S}/outputs/{output_id}`]: {
    get: op("getStudioV2Output", [...out, P("Revision")], { "200": okJson("StudioV2OutputDetailEnvelope") }),
    patch: op("renameStudioV2Output", [...out, P("IfMatch")], { "200": okJson("StudioV2RenameReceiptEnvelope") }, json("StudioV2RenameRequest")),
    delete: op("deleteStudioV2Output", out, { "204": { description: "Deleted" } }),
  },
  [`${S}/outputs/{output_id}/revisions`]: { post: op("createStudioV2Revision", [...out, P("IdempotencyKey")], { "201": okJson("StudioV2RevisionReceiptEnvelope", "Created") }, json("StudioV2RevisionRequest")) },
  [`${S}/outputs/{output_id}/regenerate`]: { post: op("regenerateStudioV2Output", [...out, P("IdempotencyKey")], { "202": okJson("StudioV2CreateReceiptEnvelope", "Accepted"), ...outlineErrors }, json("StudioV2RegenerateRequest")) },
  [`${S}/outputs/{output_id}/edit-turns`]: {
    get: op("listStudioV2EditTurns", out, { "200": okJson("StudioV2EditTurnListEnvelope") }),
    post: op("createStudioV2EditTurn", [...out, P("IdempotencyKey")], { "202": okJson("StudioV2EditTurnReceiptEnvelope", "Accepted") }, json("StudioV2EditTurnRequest")),
  },
  [`${S}/outputs/{output_id}/edit-turns/{turn_id}/apply`]: { post: op("applyStudioV2EditTurn", [...out, P("TurnId")], { "201": okJson("StudioV2EditTurnApplyReceiptEnvelope", "Created") }) },
  [`${S}/outputs/{output_id}/edit-turns/{turn_id}/discard`]: { post: op("discardStudioV2EditTurn", [...out, P("TurnId")], { "204": { description: "Discarded" } }) },
  [`${S}/outputs/{output_id}/cancel`]: { post: op("cancelStudioV2Output", out, { "202": okJson("StudioV2CancelReceiptEnvelope", "Accepted") }) },
  [`${S}/outputs/{output_id}/provenance`]: { get: op("getStudioV2Provenance", [...out, P("Revision")], { "200": okJson("StudioV2ProvenanceEnvelope") }) },
  [`${S}/outputs/{output_id}/exports/{format_name}`]: { get: op("exportStudioV2Output", [...out, P("FormatName"), P("Revision")], { "200": binary("Attachment") }) },
  [`${S}/outputs/{output_id}/audio`]: { get: op("getStudioV2Audio", out, { "200": binary("Audio overview mp3 (supports single Range)"), "206": binary("Partial audio") }) },
  [`${S}/outputs/{output_id}/video`]: { get: op("getStudioV2Video", out, { "200": binary("Video overview mp4 (supports single Range)"), "206": binary("Partial video") }) },
  [`${S}/outputs/{output_id}/slides-preview`]: { get: op("getStudioV2SlidesPreview", out, { "200": viewFile("Slides preview PNG (all slides stacked vertically, current revision)", "image/png") }) },
  [`${S}/outputs/{output_id}/image`]: { get: op("getStudioV2Image", out, { "200": viewFile("Infographic PNG for on-screen viewing", "image/png") }) },
  [`${S}/outputs/{output_id}/captions`]: { get: op("getStudioV2Captions", out, { "200": viewFile("Video captions (WebVTT) for the player", "text/vtt") }) },
  [`${S}/outputs/{output_id}/sharing`]: { get: op("getStudioV2Sharing", out, { "200": okJson("StudioV2SharingEnvelope") }) },
  [`${S}/outputs/{output_id}/learning-attempts`]: {
    get: op("listStudioV2LearningAttempts", out, { "200": okJson("StudioV2LearningAttemptsEnvelope") }),
    post: op("recordStudioV2LearningAttempt", [...out, P("IdempotencyKey")], { "201": okJson("StudioV2LearningReceiptEnvelope", "Created") }, json("StudioV2LearningRequest")),
  },
  [`${S}/outputs/{output_id}/evidence/{ref_id}/content`]: { get: op("getStudioV2EvidenceContent", [...out, P("RefId"), P("Revision")], { "200": binary("Evidence content") }) },
  [`${S}/customization`]: {
    get: op("getStudioV2Customization", base, { "200": okJson("StudioV2CustomizationEnvelope") }),
    put: op("putStudioV2Customization", [...base, P("IfMatch")], { "200": okJson("StudioV2CustomizationEnvelope") }, json("StudioV2CustomizationRequest")),
  },
  [`${S}/authoring/templates`]: { get: op("listStudioV2AuthoringTemplates", base, { "200": okJson("StudioV2AuthoringTemplatesEnvelope") }) },
  [`${S}/authoring/sessions`]: { post: op("createStudioV2AuthoringSession", [...base, P("IdempotencyKey")], { "201": okJson("StudioV2AuthoringSessionEnvelope", "Created"), "200": okJson("StudioV2AuthoringSessionEnvelope", "Template candidates") }, json("StudioV2AuthoringCreateRequest")) },
  [`${S}/authoring/sessions/{output_id}`]: { get: op("getStudioV2AuthoringSession", out, { "200": okJson("StudioV2AuthoringSessionEnvelope") }) },
  [`${S}/authoring/sessions/{output_id}/answers`]: { post: op("answerStudioV2AuthoringSession", [...out, P("IdempotencyKey")], { "202": okJson("StudioV2AuthoringReceiptEnvelope", "Accepted") }, json("StudioV2AuthoringAnswersRequest")) },
  [`${S}/authoring/sessions/{output_id}/review`]: { put: op("reviewStudioV2AuthoringSession", out, { "202": okJson("StudioV2AuthoringReceiptEnvelope", "Accepted") }, json("StudioV2AuthoringReviewRequest")) },
  [`${S}/authoring/sessions/{output_id}/control`]: { post: op("controlStudioV2AuthoringSession", out, { "202": okJson("StudioV2AuthoringControlReceiptEnvelope", "Accepted") }, json("StudioV2AuthoringControlRequest")) },
  [`${S}/authoring/sessions/{output_id}/outline`]: { put: op("updateStudioV2AuthoringOutline", out, { "202": okJson("StudioV2AuthoringControlReceiptEnvelope", "Accepted") }, json("StudioV2AuthoringOutlineRequest")) },
  [`${S}/authoring/sessions/{output_id}/units/{unit_key}`]: { put: op("editStudioV2AuthoringUnit", [...out, P("UnitKey")], { "202": okJson("StudioV2AuthoringControlReceiptEnvelope", "Accepted") }, json("StudioV2AuthoringUnitEditRequest")) },
  [`${S}/memos`]: { post: op("createStudioV2Memo", [...base, P("IdempotencyKey")], { "201": okJson("StudioV2MemoReceiptEnvelope", "Created") }, json("StudioV2MemoRequest")) },
  [`${S}/outputs/{output_id}/source`]: { post: op("createStudioV2MemoSource", out, { "201": okJson("StudioV2MemoSourceReceiptEnvelope", "Created"), ...memoErrors }, json("StudioV2EmptyRequest")) },
  [`${S}/outputs/{output_id}/source/reflect`]: { post: op("reflectStudioV2MemoSource", out, { "200": okJson("StudioV2MemoSourceReflectReceiptEnvelope"), ...memoErrors }, json("StudioV2EmptyRequest")) },
};

// 문서 템플릿(WO-N11 ③-0): 조직 템플릿(시스템 관리자만, 아니면 403)과 작업공간 목록·내려받기(보기)·이름 바꾸기·지우기(편집).
// 올리기 본문은 파일 바이트(헤더 Content-Type·X-Template-Filename, 형식은 확장자), 최대 25MiB. 오류 코드는 StudioV2Error와 따로 둔다.
// RESOURCE_UNAVAILABLE(404)·CURRENT_ACCESS_DENIED(403)은 작업공간 권한 서비스가 돌려준다.
const DOCUMENT_TEMPLATE_ERRORS = ["INVALID_REQUEST", "AUTHENTICATION_REQUIRED", "FORBIDDEN", "RESOURCE_UNAVAILABLE", "CURRENT_ACCESS_DENIED", "TEMPLATE_UNKNOWN", "TEMPLATE_UNAVAILABLE", "DOCUMENT_TEMPLATE_INVALID",
  "REQUEST_TOO_LARGE", "UNSUPPORTED_FORMAT", "MIME_MISMATCH", "CORRUPTED_SOURCE", "SOURCE_ENCRYPTED", "LIMIT_EXCEEDED", "MACRO_NOT_ALLOWED", "EXTERNAL_LINK_NOT_ALLOWED"];
const TEMPLATE_ID = { type: "string", pattern: "^dt-[0-9a-f]{32}$" };
const OFFICE_TYPES = ["application/vnd.openxmlformats-officedocument.presentationml.presentation", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"];
const OFFICE_TEMPLATE_TYPES = ["application/vnd.openxmlformats-officedocument.presentationml.template", "application/vnd.openxmlformats-officedocument.wordprocessingml.template"];
schemas.DocumentTemplateError = exact({ error: exact({ code: { type: "string", enum: DOCUMENT_TEMPLATE_ERRORS }, trace_id: { type: "string" }, retryable: { type: "boolean" } }, ["code"]) }, ["error"]);
schemas.DocumentTemplate = exact({
  template_id: TEMPLATE_ID, scope: { type: "string", enum: ["org", "workspace"] }, format: { type: "string", enum: ["pptx", "docx"] },
  name: { type: "string", minLength: 1, maxLength: 300 }, origin: { type: "string", enum: ["upload", "generated"] },
  is_org_default: { type: "boolean" }, byte_size: { type: "integer", minimum: 1 }, created_at: { type: "string" },
});
schemas.DocumentTemplateList = exact({ templates: { type: "array", items: ref("DocumentTemplate") } });
schemas.DocumentTemplateDeleted = exact({ template_id: TEMPLATE_ID, deleted: { type: "boolean", const: true } });
schemas.DocumentTemplateRenameRequest = exact({ name: { type: "string", minLength: 1, maxLength: 80 } });
for (const name of ["DocumentTemplate", "DocumentTemplateList", "DocumentTemplateDeleted"]) {
  schemas[`${name}Envelope`] = exact({ data: ref(name), meta: exact({ trace_id: { type: "string" } }) });
}
parameters.TemplateId = { name: "template_id", in: "path", required: true, schema: TEMPLATE_ID };
parameters.TemplateFilename = { name: "X-Template-Filename", in: "header", required: true, schema: { type: "string", minLength: 1, maxLength: 1024 } };
const templateError = (description) => ({ description, content: { "application/json": { schema: ref("DocumentTemplateError") } } });
const templateOp = (operationId, parameters, responses, requestBody) => ({ operationId, parameters, ...(requestBody ? { requestBody } : {}), responses: { ...responses,
  "400": templateError("Invalid request"), "401": templateError("Authentication required"), "403": templateError("System admin or workspace permission required"),
  "404": templateError("Template unknown (TEMPLATE_UNKNOWN)"), "503": templateError("Template storage unavailable (TEMPLATE_UNAVAILABLE)") } });
const templateJson = (name, description = "OK") => ({ description, content: { "application/json": { schema: ref(name) } } });
const binaryOf = (types, extra = {}) => Object.fromEntries(types.map((type) => [type, { schema: { type: "string", format: "binary", ...extra } }]));
const T = "/api/v1/workspaces/{id}/document-templates";
Object.assign(paths, {
  "/api/v1/admin/document-templates": {
    get: templateOp("listOrgDocumentTemplates", [], { "200": templateJson("DocumentTemplateListEnvelope") }),
    post: templateOp("uploadOrgDocumentTemplate", [P("TemplateFilename")], {
      "201": templateJson("DocumentTemplateEnvelope", "Created"), "413": templateError("Larger than 25 MiB"),
      "422": templateError("Unsupported or unsafe file (UNSUPPORTED_FORMAT, MIME_MISMATCH, MACRO_NOT_ALLOWED, ...)"),
    }, { required: true, content: binaryOf([...OFFICE_TYPES, ...OFFICE_TEMPLATE_TYPES], { maxLength: 26214400 }) }),
  },
  "/api/v1/admin/document-templates/{template_id}": { delete: templateOp("deleteOrgDocumentTemplate", [P("TemplateId")], { "200": templateJson("DocumentTemplateDeletedEnvelope") }) },
  "/api/v1/admin/document-templates/{template_id}/default": { post: templateOp("setOrgDefaultDocumentTemplate", [P("TemplateId")], { "200": templateJson("DocumentTemplateEnvelope") }) },
  [T]: { get: templateOp("listWorkspaceDocumentTemplates", [P("WorkspaceId")], { "200": templateJson("DocumentTemplateListEnvelope") }) },
  [`${T}/{template_id}`]: {
    patch: templateOp("renameDocumentTemplate", [P("WorkspaceId"), P("TemplateId")], { "200": templateJson("DocumentTemplateEnvelope"), "422": templateError("Name must be 1-80 characters") },
      { required: true, content: { "application/json": { schema: ref("DocumentTemplateRenameRequest") } } }),
    delete: templateOp("deleteWorkspaceDocumentTemplate", [P("WorkspaceId"), P("TemplateId")], { "200": templateJson("DocumentTemplateDeletedEnvelope") }),
  },
  [`${T}/{template_id}/content`]: { get: templateOp("downloadDocumentTemplate", [P("WorkspaceId"), P("TemplateId")], {
    "200": { description: "Template file named <name>.pptx|.docx", headers: { "Content-Disposition": { schema: { type: "string" } } }, content: binaryOf(OFFICE_TYPES) },
  }) },
  [`${T}/{template_id}/promote`]: { post: templateOp("promoteDocumentTemplate", [P("WorkspaceId"), P("TemplateId")], { "200": templateJson("DocumentTemplateEnvelope") }) },
});

export function buildContract() {
  return {
    openapi: "3.1.0",
    info: { title: "Daon2-User Studio v2 API", version: "0.1.0", description: "Studio v2 (flag DAON_STUDIO_V2_ENABLED). The v1 Studio contract in openapi.json is frozen." },
    paths,
    components: { parameters, schemas },
  };
}

const serialize = () => `${JSON.stringify(buildContract(), null, 2)}\n`;

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  if (process.argv.includes("--write")) {
    writeFileSync(CONTRACT_PATH, serialize());
    console.log("studio v2 contract written");
  } else {
    const stored = readFileSync(CONTRACT_PATH, "utf8").replace(/\r\n/g, "\n");
    if (stored !== serialize()) {
      console.error("studio v2 contract is stale; run with --write");
      process.exit(1);
    }
    const document = buildContract();
    const operations = Object.values(document.paths).reduce((sum, item) => sum + Object.keys(item).length, 0);
    console.log(`studio v2 contract verified: paths=${Object.keys(document.paths).length} operations=${operations} schemas=${Object.keys(document.components.schemas).length}`);
  }
}
