"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { InfoTip } from "./info-tip.jsx";
import { StudioIcon } from "./studio-icon.js";
import { msg, studioErrorMessage } from "./studio-messages.ko.js";
import { StudioChatEdit } from "./studio-chat-edit.jsx";
import { ExportStepUpDialog } from "./studio-dialogs.jsx";
import { OutlineEditor, parseTarget, withRowIds, withoutRowIds } from "./authoring-outline.jsx";
import { mergeHiddenMatrix, outlineForFormat } from "./authoring-outline.js";
import { FORMAT_UNIT, isLeafAt } from "./authoring-outline.js";
import { POLL_RETRY_LIMIT, retryDelay } from "./studio-panel-model.js";
import "./studio-icon.css";
import "./studio-panel.css";

const SLIDE_CODES = ["slide_overflow", "slide_shortened", "slide_cut", "overflow", "off_slide", "occluded", "low_contrast", "uneven_gap", "misaligned", "placeholder_token", "old_text", "order", "sheet_dropped", "sheet_blank", "sheet_matrix_left", "sheet_unanswered"];
const DOCX_CODES = ["old_text", "placeholder_token", "pattern_leftover", "empty_block", "table_too_wide", "cover_overflow", "direct_format"];
const STATE_LABEL = { collecting: msg("authoring.state.collecting"), analyzing: msg("authoring.state.analyzing"), review: msg("authoring.state.review"), generating: msg("authoring.state.generating"), completed: msg("authoring.state.completed"), failed: msg("authoring.state.failed"), cancelled: msg("authoring.state.cancelled") };
const STEPS = ["collecting", "analyzing", "review", "generating", "completed"];
const UNIT_LABEL = { pending: msg("authoring.unit.pending"), done: msg("authoring.unit.done"), needs_review: msg("authoring.unit.needs_review"), failed: msg("authoring.unit.failed"), material_review: msg("authoring.unit.material_review"),
  flagged: msg("authoring.unit.flagged"), writing: msg("authoring.unit.writing") };
// 목차 세션(WO-N12) 확인 필요 표시 코드(장표 flags·단위 warnings·점검 flagged_review). 모르는 코드는 "기타 확인 항목".
const FLAG_CODES = new Set(["SLIDE_EMPTY", "NUMBER_WITHHELD", "NOTES_WITHHELD", "ANCHOR_MISMATCH", "UNSUPPORTED_SOURCE_CLAIM", "NO_MATERIAL", "NO_EVIDENCE", "NUMBERS_ONLY", "UNKNOWN_REF", "UNSUPPORTED_NUMBER", "slide_overflow", "slide_shortened", "slide_cut", "STORYLINE_FALLBACK", "NO_PAST_PROPOSAL", "OLD_CUSTOMER_FACT", "SHEET_PENDING", "SHEET_LONG", "SHEET_NUMBER", "SHEET_WORDING", "SHEET_SAMPLE"]);
// 예전에 완성된 덱은 작성 때 줄인 장표도 slide_overflow로 저장했다(이 설명 글로 구별) — 지금 코드(slide_shortened)와 셈에 맞춘다.
const currentSlideCheck = (check) => {
  const old = (item) => item.code === "slide_overflow" && item.detail === msg("authoring.slide_code.legacy_shortened_detail");
  const count = (check.items ?? []).filter(old).length;
  if (!count) return check;
  return { ...check, summary: { ...check.summary, issues: Math.max(0, (check.summary?.issues ?? 0) - count), shortened: (check.summary?.shortened ?? 0) + count },
    items: check.items.map((item) => (old(item) ? { ...item, code: "slide_shortened" } : item)) };
};
const SUPPORT = ["numbers", "content", "mismatch"];  // 장표 문단: 문장의 뜻을 확인하지 못했다(확인한 문단은 verified)
const flagLabel = (code) => msg(`authoring.flag_code.${FLAG_CODES.has(code) ? code : "other"}`);
const REASON_LABEL = { user: msg("authoring.reason.user"), cancelled: msg("authoring.reason.cancelled"), needs_review: msg("authoring.reason.needs_review"), unit_failed: msg("authoring.reason.unit_failed"), quota: msg("authoring.reason.quota"), egress_blocked: msg("authoring.reason.egress_blocked"), size_limit: msg("authoring.reason.size_limit"),
  material_review: msg("authoring.reason.material_review"), terms_review: msg("authoring.reason.terms_review"),
  terms_review_unavailable: msg("authoring.reason.terms_review_unavailable") };
const GROUNDING_WARNINGS = new Set(["ANCHOR_MISMATCH", "UNSUPPORTED_SOURCE_CLAIM"]);
const groundingWarnings = (unit) => unit.status === "needs_review"
  ? (unit.warnings ?? []).filter((warning) => GROUNDING_WARNINGS.has(warning.code)) : [];
// 목표 분량은 확인 단계에서 정한다(WO-N12). 목차 세션이 아닌 세션은 지금 구조(6장×소목차 8×2,400자, 1쪽 1,500자)로 낼 수 있는 약 70쪽이 상한.
const LEGACY_PAGE_MAX = 70;
const OUTLINE_PAGE_MAX = 300;
const STATUS_LABEL = { covered: msg("authoring.coverage.covered"), partial: msg("authoring.coverage.partial"), missing: msg("authoring.coverage.missing") };
const POLL_MS = 3000;
const LOAD_ALERT_AFTER = 3; // 상태 조회가 이만큼 이어서 실패해야 알린다(한두 번은 조용히 다시 묻는다)
// 다시 물어도 같은 답인 실패: 요청 자체가 잘못됐거나(0) 4xx(없어짐·로그인 만료). 시간 초과(408)·요청 많음(429)은 다시 묻는다.
const isFinalFailure = (e) => e?.status === 0 || (e?.status >= 400 && e?.status < 500 && e.status !== 408 && e.status !== 429);
const DOCUMENT_GROUP_LABEL = { proposal: msg("authoring.group.proposal"), insurance_terms: msg("authoring.group.insurance_terms"), contract: msg("authoring.group.contract") };
const DIFF_LABEL = { unchanged: msg("authoring.diff.unchanged"), modified: msg("authoring.diff.modified"), new: msg("authoring.diff.new") };
const RELATION_LABEL = { related: msg("authoring.relation.related"), possible_conflict: msg("authoring.relation.possible_conflict"), unchecked: msg("authoring.relation.unchecked") };
const LAW_REASONS = ["no_law_connection", "no_law_articles", "law_server_failed", "law_model_failed", "law_check_failed"];
const lawReason = (code) => msg(`authoring.law.reason.${LAW_REASONS.includes(code) ? code : "no_law_articles"}`);
const PLACEHOLDER = msg("authoring.placeholder");

function StepBar({ state }) {
  const current = Math.max(0, STEPS.indexOf(state === "failed" || state === "cancelled" || state === "paused" ? "generating" : state));
  return <ol className="studio-row" aria-label={msg("authoring.steps")} style={{ listStyle: "none", padding: 0 }}>
    {STEPS.map((step, index) => <li key={step} aria-current={index === current ? "step" : undefined}
      className="studio-chip" style={{ fontWeight: index === current ? 700 : 400, opacity: index <= current ? 1 : 0.55 }}>{index + 1}. {STATE_LABEL[step]}</li>)}
  </ol>;
}

const MAX_SOURCE_FILES = 10;
const FAILED_SOURCE_STATES = new Set(["failed", "waiting_model", "needs_review", "partial_understanding"]);

// 소스가 하나도 없을 때 무엇을 추가할지 문서 이름으로 알리는 질문. 나머지 질문은 일반 문구를 쓴다.
const NAMED_SOURCE_KEYS = new Set(["rfp_document", "base_terms", "reference_proposals"]);

function noReadySourceMessage(sources, questionKey) {
  if (sources.length === 0) return NAMED_SOURCE_KEYS.has(questionKey) ? `authoring.no_ready_source.${questionKey}` : "authoring.no_ready_source";
  if (sources.some((s) => FAILED_SOURCE_STATES.has(s.sourceState))) return "authoring.source_failed";
  // 처리 중인 소스가 없는데도 고를 것이 없으면 준비된 소스가 템플릿 파일(.potx·.dotx)뿐이다.
  return sources.every((s) => s.ready) ? "authoring.source_templates_only" : "authoring.source_processing";
}

function scanWarning(warning) {
  const [code, detail] = String(warning).split(":");
  if (!code.startsWith("REQUIREMENTS_")) return null;
  return msg(`authoring.review.warning.${code}`, { detail: detail ?? "" });
}

// 노트북 문서 템플릿은 이름이 .pptx·.potx·.docx·.dotx인 소스만 받는다(서버 TEMPLATE_FORMATS와 같은 규칙).
// 템플릿 파일(.potx·.dotx)은 템플릿으로만 쓰므로 다른 소스 질문(학습 문서·근거)에는 내지 않는다.
const TEMPLATE_KEY = "document_template";
const isTemplateFile = (source) => /\.(pptx|potx|docx|dotx)$/iu.test(String(source.filename ?? "").trim());
const isTemplateOnlyFile = (source) => /\.(potx|dotx)$/iu.test(String(source.filename ?? "").trim());

function Questions({ session, sources, adapter, onSubmit, busy }) {
  const [values, setValues] = useState({});
  const [connectors, setConnectors] = useState(null);
  const [documents, setDocuments] = useState([]);
  const [picked, setPicked] = useState([]);
  const [scopeIndex, setScopeIndex] = useState(0);
  const [connectorId, setConnectorId] = useState("");
  const scopeChosenByUser = useRef(false);
  const knowledgeQuestion = session.pending_questions.find((q) => q.kind === "knowledge_ref");
  const documentType = knowledgeQuestion?.document_type ?? "proposal";
  const needsKnowledge = session.pending_questions.some((q) => q.kind === "knowledge_ref");
  useEffect(() => {
    if (!needsKnowledge) return undefined;
    let alive = true;
    adapter.listConnectors().then((list) => { if (alive) { const rag = list.filter((c) => c.kind === "daon2_rag"); setConnectors(rag); if (rag[0]) setConnectorId(rag[0].connector_id); } })
      .catch(() => { if (alive) setConnectors([]); });
    return () => { alive = false; };
  }, [adapter, needsKnowledge]);
  const connector = (connectors ?? []).find((c) => c.connector_id === connectorId);
  // 실제 연결은 연결마다 범위를 정해 두지 않으므로 이 작업공간이 볼 수 있는 업무 패키지에서 고른다.
  const [openScopes, setOpenScopes] = useState([]);
  const needsScopes = Boolean(connector) && !connector.virtual && !connector.allowed_scopes?.length;
  useEffect(() => {
    if (!needsScopes || typeof adapter.listKnowledgeScopes !== "function") { setOpenScopes([]); return undefined; }
    let alive = true;
    adapter.listKnowledgeScopes().then((list) => { if (alive) setOpenScopes(list); }).catch(() => { if (alive) setOpenScopes([]); });
    return () => { alive = false; };
  }, [adapter, needsScopes, connectorId]);
  const scopes = needsScopes ? openScopes : connector?.allowed_scopes ?? [];
  const scope = scopes[scopeIndex];
  useEffect(() => {
    if (!connector || !scope) { setDocuments([]); return undefined; }
    let alive = true;
    adapter.listDocuments(connector.connector_id, { projectId: scope.project_id, workPackageId: scope.work_package_id, documentType })
      .then((list) => {
        if (!alive) return;
        // 사용자가 컬렉션을 고르지 않았다면, 해당 문서 종류가 있는 첫 컬렉션으로 자동 이동한다.
        if (list.length === 0 && !scopeChosenByUser.current && scopeIndex + 1 < scopes.length) { setScopeIndex(scopeIndex + 1); return; }
        setDocuments(list);
      }).catch(() => { if (alive) setDocuments([]); });
    return () => { alive = false; };
  }, [adapter, connector, scope, documentType, scopeIndex]);
  const submit = (event, skipRemaining = false) => {
    event.preventDefault();
    const answers = [];
    for (const q of session.pending_questions) {
      // 건너뛸 때는 고른 문서 템플릿을 보내지 않고 건너뜀만 보낸다(서버가 전에 저장한 값도 해제한다).
      if (skipRemaining && q.key === TEMPLATE_KEY) answers.push({ key: q.key, skip: true });
      else if (q.kind === "source_ref" && values[q.key]?.length) answers.push({ key: q.key, source_version_ids: values[q.key] });
      else if (q.kind === "knowledge_ref" && picked.length && connector && scope) {
        answers.push({ key: q.key, knowledge_ref: { connector_id: connector.connector_id, project_id: scope.project_id, work_package_id: scope.work_package_id, document_ids: picked } });
      } else if ((q.kind === "text" || q.kind === "structured") && values[q.key]?.trim()) answers.push({ key: q.key, value: values[q.key] });
      else if (q.kind === "choice" && values[q.key]) answers.push({ key: q.key, value: values[q.key] });
    }
    onSubmit(answers, skipRemaining);
  };
  const onlyOptional = session.pending_questions.every((q) => !q.required);
  return <form onSubmit={submit} aria-label={msg("authoring.questions")}>
    {session.pending_questions.map((q) => <fieldset key={q.key} style={{ border: 0, padding: 0, margin: "12px 0" }}>
      <legend><strong>{q.question}</strong>{q.required ? <span aria-label={msg("authoring.required")}> *</span> : <span> {msg("authoring.optional")}</span>}</legend>
      {q.kind === "source_ref" && <div role="group" aria-label={q.question}>{sources.filter((s) => s.ready && (q.key === TEMPLATE_KEY ? isTemplateFile(s) : !isTemplateOnlyFile(s))).map((s) => <label key={s.sourceVersionId} style={{ display: "block" }}>
        <input type={q.max_sources === 1 ? "radio" : "checkbox"} name={q.key} checked={(values[q.key] ?? []).includes(s.sourceVersionId)}
          disabled={q.key === "reference_proposals" && (session.inputs?.rfp_document?.source_version_ids ?? []).includes(s.sourceVersionId)}
          onChange={() => setValues((v) => {
          if (q.max_sources === 1) return { ...v, [q.key]: [s.sourceVersionId] };
          const list = v[q.key] ?? [];
          return { ...v, [q.key]: list.includes(s.sourceVersionId) ? list.filter((id) => id !== s.sourceVersionId) : [...list, s.sourceVersionId].slice(0, MAX_SOURCE_FILES) };
        })} /> {s.filename ?? s.sourceId}</label>)}
        {q.key === TEMPLATE_KEY ? !sources.some((s) => s.ready && isTemplateFile(s)) && <p>{msg("authoring.template.none")}</p>
          : !sources.some((s) => s.ready && !isTemplateOnlyFile(s)) && <p>{msg(noReadySourceMessage(sources, q.key))}</p>}</div>}
      {q.kind === "knowledge_ref" && <div>
        {connectors === null ? <p role="status">…</p> : connectors.length === 0 ? <p>{msg("authoring.no_connectors")}</p> : <>
          <label>{msg("authoring.connector")} <select value={connectorId} onChange={(event) => { setConnectorId(event.target.value); setScopeIndex(0); setPicked([]); }}>
            {connectors.map((c) => <option key={c.connector_id} value={c.connector_id}>{c.name}{c.virtual ? ` ${msg("authoring.virtual")}` : ""}</option>)}</select></label>
          {scopes.length > 1 && <label> {msg("authoring.scope")} <select value={scopeIndex} onChange={(event) => { scopeChosenByUser.current = true; setScopeIndex(Number(event.target.value)); setPicked([]); }}>
            {scopes.map((s, i) => <option key={i} value={i}>{s.label ?? `${s.project_id} / ${s.work_package_id}`}</option>)}</select></label>}
          <div role="group" aria-label={DOCUMENT_GROUP_LABEL[documentType] ?? msg("authoring.group.default")}>{documents.map((d) => <label key={d.document_id} style={{ display: "block" }}>
            <input type="checkbox" checked={picked.includes(d.document_id)} onChange={() => setPicked((list) => list.includes(d.document_id) ? list.filter((x) => x !== d.document_id) : [...list, d.document_id].slice(0, 10))} /> {d.title}</label>)}
            {documents.length === 0 && <p>{msg("authoring.no_documents")}</p>}</div></>}</div>}
      {(q.kind === "text" || q.kind === "structured") && <textarea rows={3} maxLength={4000} value={values[q.key] ?? ""} aria-label={q.question} style={{ width: "100%" }}
        onChange={(event) => setValues((v) => ({ ...v, [q.key]: event.target.value }))} />}
      {q.kind === "choice" && <select value={values[q.key] ?? ""} onChange={(event) => setValues((v) => ({ ...v, [q.key]: event.target.value }))}>
        <option value="">{msg("authoring.choose")}</option>{q.choices.map((c) => <option key={c} value={c}>{c}</option>)}</select>}
    </fieldset>)}
    <div className="studio-row">
      <button type="submit" className="studio-btn studio-btn--primary" disabled={busy}>{msg("authoring.next")}</button>
      {onlyOptional && <button type="button" className="studio-btn" disabled={busy} onClick={(event) => submit(event, true)}>{msg("authoring.skip")}</button>}
    </div>
  </form>;
}

const OFFICE_FORMATS = new Set(["docx", "pptx"]);
const extensionOf = (name) => { const match = /\.([^.\s]+)$/u.exec(String(name ?? "").trim()); return match ? match[1].toLowerCase() : null; };

/** 확인 단계에서 무엇이 결과 모양을 정하는지: 노트북 문서 템플릿, 같은 형식 학습 문서(둘 이상이면 고름), 없으면 기본 서식.
 * 서버가 확정할 때 최종으로 정하고, 여기서는 고른 형식에 맞춰 바로 보여 준다. */
function formatShape(session, sources, format) {
  const filename = (id) => sources.find((source) => source.sourceVersionId === id)?.filename;
  const templateId = session.inputs?.document_template?.source_version_ids?.[0] ?? null;
  const templateExt = templateId ? extensionOf(filename(templateId)) : null;
  const templateFormat = OFFICE_FORMATS.has(templateExt) ? templateExt
    : templateId && session.template_source_version_id === templateId ? session.output_formats?.[0] : null;
  if (templateId && templateFormat === format) return { template: filename(templateId) ?? templateId, candidates: [] };
  const candidates = (session.reference_files ?? []).filter((file) => file.format === format)
    .map((file) => ({ id: file.source_version_id, name: filename(file.source_version_id) ?? file.source_version_id }));
  return { template: null, candidates };
}

// 쓸 템플릿(③-0): 서버가 정한 template_choice와 같은 형식의 고를 수 있는 목록(template_options). 선택지 id는
// "notebook:<판>"·"dt-…"·"generate:<판>"·"none". 확정 요청에 바꾼 id만 보낸다(서버는 확정 때만 저장).
const templateOriginLabel = (origin) => msg(`authoring.template.origin.${["notebook", "org", "saved", "generate", "none"].includes(origin) ? origin : "none"}`);
function choiceOptionId(choice) {
  if (!choice) return null;
  if (choice.origin === "notebook") return choice.source_version_id ? `notebook:${choice.source_version_id}` : null;
  if (choice.origin === "generate") return choice.source_version_id ? `generate:${choice.source_version_id}` : null;
  if (choice.origin === "none") return "none";
  return choice.template_id ?? null;
}

// 확정 전에 보는 사용할 지식·점검 규칙·가정(S4-14, 읽기 전용). 예전 세션이거나 읽지 못했으면 「없음」이 아니라 「확인하지 못함」이다.
function PlanBasis({ basis }) {
  const none = msg("authoring.review.basis.none"), unknown = msg("authoring.review.basis.unavailable");
  const part = (group, text) => (group?.status === "ready" ? { items: group.items.map(text), more: group.truncated } : group?.status === "none" ? none : unknown);
  const rows = {
    knowledge: part(basis?.knowledge, (item) => msg("authoring.review.basis.package", { project: item.project_name, package: item.work_package_name })),
    rules: part(basis?.rules, (item) => (item.revision == null ? item.name : msg("authoring.review.basis.revision", item))),
    assumptions: Array.isArray(basis?.assumptions) ? (basis.assumptions.length ? { items: basis.assumptions.map((item) => msg("authoring.review.basis.assumption", { name: item.name, value: item.default })) } : none) : unknown,
  };
  const list = (items) => <ul>{items.map((text, i) => <li key={i}>{text}</li>)}</ul>;
  return <section aria-label={msg("authoring.review.basis")}>
    <h3>{msg("authoring.review.basis")} <InfoTip label={msg("authoring.review.basis")}>{msg("authoring.review.basis.help")}</InfoTip></h3>
    <dl>{Object.entries(rows).map(([key, value]) => <div key={key}><dt>{msg(`authoring.review.basis.${key}`)}</dt>
      <dd>{typeof value === "string" ? value : value.items.length > 5 || value.more
        ? <details><summary>{msg(value.more ? "authoring.review.basis.count_more" : "authoring.review.basis.count", { count: value.items.length })}</summary>{list(value.items)}</details>
        : list(value.items)}</dd></div>)}</dl>
  </section>;
}

function Review({ session, sources = [], onConfirm, busy }) {
  const [requirements, setRequirements] = useState(session.requirements);
  const [sections, setSections] = useState(session.plan?.sections ?? []);
  // 목차 세션(WO-N12)은 outline_meta로 가른다. 목표 기본값(Ruling 10): 저장된 목표 → RFP 쪽수 제한 → 비움(작성자 지정 우선, 서버와 같음).
  const outlineMeta = session.outline_meta && typeof session.outline_meta === "object" && Array.isArray(session.outline) ? session.outline_meta : null;
  const [outline, setOutline] = useState(() => (outlineMeta ? withRowIds(session.outline) : []));
  const [outlineTouched, setOutlineTouched] = useState(false);
  const initialTarget = outlineMeta ? (session.target_pages ?? outlineMeta.page_limit ?? null) : (session.target_pages ?? null);
  const [pagesInvalid, setPagesInvalid] = useState(false);
  const [targetText, setTargetText] = useState(initialTarget == null ? "" : String(initialTarget));
  const targetValue = parseTarget(targetText, outlineMeta ? OUTLINE_PAGE_MAX : LEGACY_PAGE_MAX);
  const decision = session.format_decision ?? null;
  const asking = Boolean(decision?.needs_choice && !decision?.chosen);
  // 출력 형식은 하나만. 묻는 경우에는 고르기 전까지 비워 두고, 예전 세션은 저장된 첫 형식을 고른 채로 둔다.
  const [format, setFormat] = useState(asking ? null : (session.output_formats?.[0] ?? "docx"));
  const [styleSource, setStyleSource] = useState(session.style_source_version_id ?? null);
  const baseOnly = session.analysis === "base_document";
  // 요구사항이 꼭 있어야 하는 것은 RFP 제안서뿐이다. 일반 문서는 0건이 정상이고 서버도 받는다.
  const requirementsMissing = !baseOnly && session.analysis !== "free_outline" && requirements.length === 0;
  const choices = (session.output_choices ?? ["docx", "pptx"]).filter((f) => OFFICE_FORMATS.has(f));
  const shape = decision && format ? formatShape(session, sources, format) : null;
  const style = shape && !shape.template && shape.candidates.length
    ? (shape.candidates.some((c) => c.id === styleSource) ? styleSource : shape.candidates[0].id) : null;
  const sourceRoles = ["rfp_document", "reference_proposals", "base_terms"].flatMap((key) => {
    const input = session.inputs?.[key];
    if (!input) return [];
    const versions = input.source_version_ids ?? (input.source_version_id ? [input.source_version_id] : []);
    return versions.length ? [[key, versions.map((id) => sources.find((source) => source.sourceVersionId === id)?.filename ?? id)]] : [];
  });
  const hasSourceNames = requirements.some((r) => r.source_name);
  const scanWarnings = (session.analysis_warnings ?? []).map(scanWarning).filter(Boolean);
  const choice = session.template_choice ?? null;
  const choiceApplies = Boolean(choice && format && choice.format === format);
  const templateOptions = choiceApplies ? (session.template_options ?? []) : [];
  const currentOptionId = choiceOptionId(choice);
  const [templatePick, setTemplatePick] = useState(null);
  const pickedOption = templateOptions.find((option) => option.template_id === templatePick) ?? null;
  const shownTemplate = pickedOption ?? choice;
  // 제안서 장표로 쓸 수 있는 템플릿의 장표 수(서버가 목차를 읽을 때 셈). 없으면 지금 방식으로 만든다.
  const sheetsOf = (option) => (option ? outlineMeta?.template_sheets?.[choiceOptionId(option) ?? option.template_id] : null);
  const sheetText = (option) => (sheetsOf(option) ? msg("authoring.review.template.sheets", { count: sheetsOf(option) }) : "");
  const changedTemplate = choiceApplies && pickedOption && pickedOption.template_id !== currentOptionId ? pickedOption.template_id : null;
  const move = (index, delta) => setSections((list) => { const next = list.slice(); const j = index + delta; if (j < 0 || j >= next.length) return list; [next[index], next[j]] = [next[j], next[index]]; return next; });
  return <div>
    {sourceRoles.length > 0 && <dl>{sourceRoles.map(([key, names]) => <div key={key}>
      <dt>{msg(`authoring.review.source.${key}`)}</dt><dd>{names.join(", ")}</dd>
    </div>)}</dl>}
    {["purpose", "changes"].map((key) => typeof session.inputs?.[key] === "string" && <p key={key}>
      <strong>{msg(`authoring.review.input.${key}`)}</strong> {session.inputs[key]}
    </p>)}
    {baseOnly ? <p><small>{msg("authoring.review.base_only")}</small></p> : <>
    <h3>{msg("authoring.review.requirements", { count: requirements.length })}</h3>
    <p><small>{msg("authoring.review.requirements_help")}</small></p>
    {scanWarnings.map((text) => <p key={text} role="status">{text}</p>)}
    <div style={{ overflowX: "auto" }}><table className="studio-table"><thead><tr><th>ID</th><th>{msg("authoring.review.col.requirement")}</th>{hasSourceNames && <th>{msg("authoring.review.col.source")}</th>}<th>{msg("authoring.review.col.mandatory")}</th><th><span className="sr-only">{msg("authoring.review.col.delete")}</span></th></tr></thead>
      <tbody>{requirements.map((r, i) => <tr key={r.id}><td>{r.id}</td>
        <td><input aria-label={msg("authoring.review.req.content", { id: r.id })} value={r.text} maxLength={1000} style={{ width: "100%" }} onChange={(event) => setRequirements((list) => list.map((x, j) => j === i ? { ...x, text: event.target.value } : x))} /></td>
        {hasSourceNames && <td><small>{r.source_name ?? ""}</small></td>}
        <td><input type="checkbox" aria-label={msg("authoring.review.req.mandatory", { id: r.id })} checked={r.mandatory} onChange={() => setRequirements((list) => list.map((x, j) => j === i ? { ...x, mandatory: !x.mandatory } : x))} /></td>
        <td><button type="button" className="studio-icon-button" aria-label={msg("authoring.review.req.delete", { id: r.id })} onClick={() => setRequirements((list) => list.filter((_, j) => j !== i))}><StudioIcon name="delete" size={18} /></button></td></tr>)}</tbody></table></div>
    <button type="button" className="studio-btn" onClick={() => setRequirements((list) => [...list, { id: `REQ-${String(list.length + 1).padStart(3, "0")}-N`, text: msg("authoring.review.req.new"), mandatory: true, category: "", refs: [] }])}>{msg("authoring.review.req.add")}</button></>}
    {outlineMeta ? <OutlineEditor outline={outlineForFormat(outline, format)} meta={outlineMeta} showKind={format === "pptx" && Boolean(sheetsOf(shownTemplate))} fmt={format ?? "pptx"} target={targetText} serverEstimate={session.outline_estimate ?? null}
      pristine={!outlineTouched} onChange={(next) => { setOutline((before) => mergeHiddenMatrix(before, next, format)); setOutlineTouched(true); }} onTarget={setTargetText} onPagesInvalid={setPagesInvalid} /> : <>
    <h3>{msg("authoring.review.plan")}</h3>
    {session.analysis === "free_outline" && <p><small>{msg("authoring.outline.free")}</small></p>}
    <ol>{sections.map((s, i) => <li key={s.key}><strong>{s.title}</strong> {(session.units ?? []).some((unit) => unit.section_key === s.key) && <ul>{session.units.filter((unit) => unit.section_key === s.key).map((unit) => <li key={unit.key}>{unit.title} <small>{msg("authoring.unit.target", { count: unit.target_chars })}{unit.title !== s.title && session.analysis !== "free_outline" ? ` · ${msg("authoring.outline.added")}` : ""}</small></li>)}</ul>} {baseOnly ? null : <small>{msg("authoring.review.plan.requirements", { count: s.requirement_ids.length })}</small>}
      <button type="button" className="studio-icon-button" aria-label={msg("authoring.review.plan.up", { title: s.title })} disabled={i === 0} onClick={() => move(i, -1)}><StudioIcon name="chevron_down" size={16} style={{ transform: "rotate(180deg)" }} /></button>
      <button type="button" className="studio-icon-button" aria-label={msg("authoring.review.plan.down", { title: s.title })} disabled={i === sections.length - 1} onClick={() => move(i, 1)}><StudioIcon name="chevron_down" size={16} /></button>
      <button type="button" className="studio-icon-button" aria-label={msg("authoring.review.plan.delete", { title: s.title })} disabled={sections.length <= 1} onClick={() => setSections((list) => list.filter((_, j) => j !== i))}><StudioIcon name="delete" size={16} /></button></li>)}</ol>
    <p className="studio-row"><label>{msg("authoring.review.target", { unit: FORMAT_UNIT.docx })}{" "}
      <input type="number" className="studio-pages-input" min="1" max={String(LEGACY_PAGE_MAX)} step="1" inputMode="numeric" value={targetText}
        aria-label={msg("authoring.review.target", { unit: FORMAT_UNIT.docx })} aria-invalid={targetValue === undefined ? "true" : "false"} onChange={(event) => setTargetText(event.target.value)} /></label>
      <small>{msg("authoring.review.target.help")}</small></p>
    {targetValue === undefined && <p className="studio-alert" role="alert">{msg("authoring.review.target.invalid")}</p>}
    </>}
    <fieldset style={{ border: 0, padding: 0 }}><legend>{msg("authoring.review.formats")}</legend>
      {asking && <p role="status">{msg(`authoring.review.format.question.${decision.reason}`)}</p>}
      {choices.map((f) => <label key={f} style={{ marginRight: 12 }}>
        <input type="radio" name="authoring-output-format" checked={format === f} onChange={() => setFormat(f)} /> {f.toUpperCase()}</label>)}
      {choiceApplies && <>
        <p><small>{msg("authoring.review.template.use", { name: shownTemplate.name, origin: templateOriginLabel(shownTemplate.origin) })}{sheetText(shownTemplate)}</small></p>
        {shape && !shape.template && shape.candidates.length > 1 && <p><label>{msg("authoring.review.format.style_pick")} <select value={style} onChange={(event) => setStyleSource(event.target.value)}>
          {shape.candidates.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label></p>}
        {templateOptions.length > 1 && <p><label>{msg("authoring.review.template.pick")} <select value={pickedOption?.template_id ?? currentOptionId ?? ""} onChange={(event) => setTemplatePick(event.target.value)}>
          {templateOptions.map((option) => <option key={option.template_id} value={option.template_id}>{option.name} ({templateOriginLabel(option.origin)}){sheetText(option)}</option>)}</select></label></p>}
      </>}
      {!choiceApplies && shape && (shape.template ? <p><small>{msg("authoring.review.format.template", { name: shape.template })}</small></p>
        : shape.candidates.length > 1 ? <p><label>{msg("authoring.review.format.style_pick")} <select value={style} onChange={(event) => setStyleSource(event.target.value)}>
          {shape.candidates.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label></p>
        : shape.candidates.length === 1 ? <p><small>{msg("authoring.review.format.style", { name: shape.candidates[0].name })}</small></p>
        : <p><small>{msg("authoring.review.format.basic")}</small></p>)}</fieldset>
    <PlanBasis basis={session.plan?.basis} />
    {requirementsMissing && <p role="status">{msg("authoring.review.requirements_missing")}</p>}
    <div className="studio-row"><button type="button" className="studio-btn studio-btn--primary"
      disabled={busy || requirementsMissing || !format || targetValue === undefined || (outlineMeta !== null && (pagesInvalid || outline.some((row) => !row.title.trim())))}
      onClick={() => onConfirm({ requirements, ...(outlineMeta ? { outline: withoutRowIds(outlineForFormat(outline, format)) } : { planSections: sections }), outputFormats: [format],
        ...(targetValue ? { targetPages: targetValue } : {}), ...(style ? { styleSourceVersionId: style } : {}), ...(changedTemplate ? { templateId: changedTemplate } : {}) })}>{msg("authoring.review.confirm")}</button></div>
  </div>;
}

const tabEntry = (id) => [id, msg(`authoring.tab.${id}`)];
const RESULT_TABS = {
  proposal: [tabEntry("body"), tabEntry("coverage"), tabEntry("checks"), tabEntry("open")],
  terms: [tabEntry("body"), tabEntry("diff"), tabEntry("checks"), tabEntry("open")],
  contract: [tabEntry("body"), tabEntry("law"), tabEntry("checks"), tabEntry("open")],
};

const RULE_ORDER = ["mismatch", "undetermined", "match", "no_clause"];
const RULE_CASE_LABEL = { applies: msg("authoring.rule_case.applies"), not_applies: msg("authoring.rule_case.not_applies"), needs_review: msg("authoring.rule_case.needs_review"), not_stated: msg("authoring.rule_case.not_stated") };

/** Daon2 규칙 근거 항목(evidence_id·resolved·page_no·block_no)을 짧은 위치 글자로만 보인다. 못 푼 항목은 근거 번호. 원문 HTML은 쓰지 않는다. */
function evidenceText(item) {
  if (!item || typeof item !== "object") return "";
  const isInt = (v) => Number.isInteger(v);
  if (item.resolved === true && isInt(item.page_no)) {
    return isInt(item.block_no) ? msg("authoring.rule_case.evidence_at", { page: item.page_no, block: item.block_no }) : msg("authoring.rule_case.evidence_page", { page: item.page_no });
  }
  const id = typeof item.evidence_id === "string" ? item.evidence_id : "";
  return id && item.resolved === false ? msg("authoring.rule_case.evidence_unresolved", { id }) : id;
}

/** 규칙 행 요약에 붙일 표시: 판정 불가 사유, 일치의 답하지 않은 사례 수, 인용 불일치. */
function ruleNotes(rule) {
  const notes = [];
  if (rule.reason) notes.push(msg("authoring.rule_case.reason", { reason: rule.reason }));
  if (rule.verdict === "match" && rule.unanswered > 0) notes.push(msg("authoring.rule_case.unanswered", { count: rule.unanswered }));
  if (rule.quote_mismatch) notes.push(msg("authoring.rule_case.quote_mismatch_mark"));
  return notes.map((note) => ` — ${note}`).join("");
}

/** 승인 규칙 사례 대조: 불일치 → 판정 불가 → 일치 → 대응 조항 없음 순. 목록은 칸 안에서 스크롤한다.
 * 대응 조항 없음은 이름만 접어 보이되, 인용 불일치로 대응 조항 없음이 된 규칙은 표시가 사라지지 않게 펼칠 수 있는 행으로 보인다. */
function RuleConsistency({ check }) {
  const rules = [...(check.rules ?? [])].sort((a, b) => RULE_ORDER.indexOf(a.verdict) - RULE_ORDER.indexOf(b.verdict));
  const named = rules.filter((rule) => rule.verdict === "no_clause" && !rule.quote_mismatch);
  const shown = rules.filter((rule) => rule.verdict !== "no_clause" || rule.quote_mismatch);
  const summary = check.summary ?? {};
  return <div>
    <p>{msg("authoring.check.rule_consistency", { match: summary.match ?? 0, mismatch: summary.mismatch ?? 0, no_clause: summary.no_clause ?? 0, undetermined: summary.undetermined ?? 0 })}</p>
    {check.notice && <p role="note"><small>{check.notice}</small></p>}
    <div data-rule-list="" style={{ overflow: "auto", maxHeight: "60vh", minHeight: 0 }}>
      {shown.map((rule, i) => <details key={`${rule.ruleset_id}-${i}`}>
        <summary><span className="studio-badge">{msg(`authoring.rule_verdict.${rule.verdict}`)}</span> {rule.name}{ruleNotes(rule)}</summary>
        {rule.section_title && <p><small>{msg("authoring.rule_case.section", { title: rule.section_title })}</small></p>}
        {(rule.scenarios ?? []).length > 0 && <div style={{ overflowX: "auto" }}><table className="studio-table"><thead><tr><th>{msg("authoring.rule_case.col.facts")}</th><th>{msg("authoring.rule_case.col.daon2")}</th><th>{msg("authoring.rule_case.col.draft")}</th><th>{msg("authoring.rule_case.col.quote")}</th></tr></thead>
          <tbody>{rule.scenarios.map((s, j) => <tr key={j}><td>{(s.facts ?? []).map((f) => `${f.label}: ${f.value_text}`).join(" / ")}</td><td>{RULE_CASE_LABEL[s.daon2] ?? s.daon2}</td><td>{RULE_CASE_LABEL[s.draft] ?? s.draft}</td>
            <td>{s.quote}{s.quote_mismatch ? ` ${msg("authoring.rule_case.quote_mismatch")}` : ""}</td></tr>)}</tbody></table></div>}
        {(rule.evidence ?? []).length > 0 && <div><strong>{msg("authoring.rule_case.evidence")}</strong><ul>{rule.evidence.map((item, k) => <li key={k}>{evidenceText(item)}</li>)}</ul></div>}
      </details>)}
      {named.length > 0 && <details><summary>{msg("authoring.rule_case.no_clause_names")} ({named.length})</summary><ul>{named.map((rule, i) => <li key={i}>{rule.name}</li>)}</ul></details>}
    </div>
  </div>;
}

// 문장이 모두 새 제안인 문단(WO-N16): 근거가 빠진 문장과 구별해 보여 준다
const proposed = (p) => p.sentences?.length > 0 && p.sentences.every((line) => line.kind === "plan");

function Result({ document, formats = [], onDownload, onOpenEvidence }) {
  const [tab, setTab] = useState("body");
  const style = document.style ?? "proposal";
  const tabs = (RESULT_TABS[style] ?? RESULT_TABS.proposal).filter(([id]) => id !== "coverage" || document.analysis !== "base_document");
  const lawCheck = (document.checks ?? []).find((c) => c.id === "law_crosscheck");
  const changes = (document.checks ?? []).find((c) => c.id === "terms_change_summary");
  return <div>
    <p className="studio-chip" role="note">{document.notice}</p>
    <div className="studio-row" role="tablist" aria-label={msg("authoring.result")}>{tabs.map(([id, label]) => <button key={id} type="button" role="tab" aria-selected={tab === id} className="studio-btn" onClick={() => setTab(id)}>{label}</button>)}</div>
    {tab === "body" && document.sections.map((s) => <section key={s.key}><h3>{s.title}</h3>{s.paragraphs.map((p, i) => <p key={i}>{p.text.split(PLACEHOLDER).flatMap((part, j, arr) => j < arr.length - 1 ? [part, <mark key={j}>{PLACEHOLDER}</mark>] : [part])}
      {p.refs.length ? <small> {p.refs.map((ref) => onOpenEvidence ? <button key={ref} type="button" className="studio-btn" onClick={() => onOpenEvidence(ref)}
        aria-label={msg("authoring.evidence.open", { ref })}>[{ref}]</button> : <span key={ref}>[{ref}]</span>)}</small> : !p.support && !proposed(p) && <span className="studio-warning">{msg("authoring.new_sentence")}</span>}{proposed(p) && <small> {msg("authoring.proposed")}</small>}{SUPPORT.includes(p.support) && <span className="studio-warning"> {msg(`authoring.support.${p.support}`)}</span>}{p.support === "verified" && <small> {msg("authoring.support.verified")}</small>}{p.gap && <InfoTip label={msg("authoring.support.gap")}>{msg("authoring.support.gap_text", { text: p.gap })}</InfoTip>}</p>)}</section>)}
    {tab === "diff" && <>
      {(changes?.uncompared_passages > 0 || changes?.source_truncated || changes?.status === "skipped") && <p role="note">{msg("authoring.diff.uncompared")}</p>}
      {document.sections.map((s) => <section key={s.key}><h3>{s.title}</h3>
        {s.paragraphs.map((p, i) => <p key={i}>{p.diff ? p.diff.sentences.map((sentence, j) => <span key={j} data-diff={sentence.tag} title={sentence.base ? msg("authoring.diff.base", { text: sentence.base }) : undefined}>
          <mark className="studio-chip" aria-label={DIFF_LABEL[sentence.tag]}>{DIFF_LABEL[sentence.tag]}</mark> {sentence.text} </span>) : p.text}</p>)}
        {s.delete_suggested?.length ? <div role="note"><strong>{msg("authoring.delete_suggested")}</strong><ul>{s.delete_suggested.map((text, k) => <li key={k}><del>{text}</del></li>)}</ul></div> : null}</section>)}
    </>}
    {tab === "law" && (lawCheck?.rows?.length ? <div><p role="note">{lawCheck.notice}</p><table className="studio-table"><thead><tr><th>{msg("authoring.law.col.clause")}</th><th>{msg("authoring.law.col.law")}</th><th>{msg("authoring.law.col.judgement")}</th><th>{msg("authoring.law.col.memo")}</th></tr></thead>
      <tbody>{lawCheck.rows.map((r, i) => <tr key={i}><td>{r.section_title}</td><td>{r.law}</td><td>{RELATION_LABEL[r.relation] ?? r.relation}</td><td>{r.note}</td></tr>)}</tbody></table></div>
      : <p>{lawReason(lawCheck?.reason)}</p>)}
    {tab === "coverage" && <table className="studio-table">
      <thead><tr><th>ID</th><th>{msg("authoring.review.col.requirement")}</th><th>{msg("authoring.coverage.col.section")}</th><th>{msg("authoring.coverage.col.state")}</th></tr></thead>
      <tbody>{document.coverage.map((c) => <tr key={c.requirement_id}>
        <td>{c.requirement_id}</td><td>{c.text}</td>
        <td>{document.sections.find((section) => section.key === c.section_key)?.title || "-"}</td>
        <td>{STATUS_LABEL[c.status]}</td>
      </tr>)}</tbody>
    </table>}
    {tab === "checks" && document.checks.map((c) => <section key={c.id}><h3>{c.title}</h3>{c.status === "skipped" ? <p>{msg("authoring.check.skipped", { reason: c.id === "law_crosscheck" ? lawReason(c.reason) : c.reason })}</p>
      : c.id === "terms_rule_consistency" ? <RuleConsistency check={c} />
      : c.results ? <>{c.basis === "outline" && <p role="note"><small>{msg("authoring.check.outline_basis")}</small></p>}
        <ul>{c.results.map((r) => <li key={r.rule_id}>{r.status === "pass" ? msg("authoring.rule.pass") : r.status === "fail" ? msg("authoring.rule.fail") : msg("authoring.rule.review")} — {r.message}</li>)}</ul></>
        : c.id === "flagged_review" ? <><p>{msg("authoring.check.flagged", { count: (c.items ?? []).length })}</p>{(c.items ?? []).length > 0 && <><p><small>{msg("authoring.check.flagged_hint")}</small></p>
          <ul>{c.items.map((item, i) => <li key={i}>{msg("authoring.check.flagged_item", { location: item.location, title: item.title, codes: (item.codes ?? []).map(flagLabel).filter((label, j, all) => all.indexOf(label) === j).join(", ") })}</li>)}</ul></>}</>
        : c.id === "outline_rfp_missing" ? <><p>{msg("authoring.check.rfp_missing", { count: c.summary?.missing ?? (c.items ?? []).length })}</p>{(c.items ?? []).length > 0 && <ul>{c.items.map((item, i) => <li key={i}>{item.title}</li>)}</ul>}</>
        : c.id === "outline_requirements" ? <><p>{msg("authoring.check.outline_requirements", { count: c.summary?.unmapped ?? (c.items ?? []).length })}</p>{(c.items ?? []).length > 0 && <ul>{c.items.map((item) => <li key={item.id}>{msg("authoring.check.outline_requirement_item", { id: item.id, text: item.text })}</li>)}</ul>}</>
        : c.id === "docx_length" ? <><p>{msg("authoring.check.docx_length", { target: c.summary?.target_pages ?? 0, actual: c.summary?.actual_pages ?? 0, issues: c.summary?.issues ?? 0 })}</p>{(c.items ?? []).length > 0 && <ul>{c.items.map((item, i) => <li key={i}>{msg("authoring.check.docx_length_item", { location: item.location, target: item.target_pages, actual: item.actual_pages })}</li>)}</ul>}</>
        : c.id === "evidence_integrity" ? <><p>{msg(c.summary?.numbers_only === undefined ? "authoring.check.evidence" : "authoring.check.evidence_slides", { verified: 0, unverified: 0, content_unverified: 0, ...c.summary, left: (c.summary?.numbers_only ?? 0) + (c.summary?.content_unverified ?? 0) + (c.summary?.unverified ?? 0) })}{c.summary?.proposed > 0 && <> · {msg("authoring.check.proposed", { proposed: c.summary.proposed })}</>}{c.summary?.check_failed > 0 && <span className="studio-warning"> · {msg("authoring.check.evidence_failed", { count: c.summary.check_failed })}</span>}</p>{(c.items ?? []).length > 0 && <ul>{c.items.map((item, i) => <li key={i}><span className="studio-badge">{msg("authoring.badge.unverified")}</span> {item.section_title} — {item.text}</li>)}</ul>}</>
        : c.id === "term_consistency" ? <><p>{msg("authoring.check.terms", { mixed: c.summary?.mixed ?? 0, synonym_only: c.summary?.synonym_only ?? 0 })}</p>{(c.items ?? []).length > 0 && <ul>{c.items.map((item, i) => <li key={i}>{item.kind === "mixed" ? msg("authoring.term.mixed") : msg("authoring.term.review")} — {msg("authoring.term.item", { found: item.found, count: item.count, preferred: item.preferred })}</li>)}</ul>}</>
        : c.id === "style_match" ? <><p>{msg("authoring.check.style", { rate: c.summary?.match_rate ?? 0, dominant: msg(`authoring.ending.${c.summary?.dominant ?? "other"}`), document_dominant: msg(`authoring.ending.${c.summary?.document_dominant ?? "other"}`) })}</p>{(c.items ?? []).length > 0 && <><p>{msg("authoring.check.style_items")}</p><ul>{c.items.map((item, i) => <li key={i}>{item.section_title} — {item.text}</li>)}</ul></>}</>
        : c.id === "slide_check" ? ((c) => <><p>{msg("authoring.check.slide", { issues: c.summary?.issues ?? 0 })}</p>{(c.summary?.shortened ?? 0) > 0 && <p>{msg("authoring.check.slide_shortened", { count: c.summary.shortened })}</p>}{(c.items ?? []).length > 0 && <ul>{c.items.map((item, i) => { const shown = { code: msg(SLIDE_CODES.includes(item.code) ? `authoring.slide_code.${item.code}` : "authoring.slide_code.other"), detail: item.detail ? ` (${item.detail})` : "" };
          return <li key={i}>{item.location ? msg("authoring.check.slide_item_at", { location: item.location, ...shown }) : msg("authoring.check.slide_item", { slide: item.slide, ...shown })}</li>; })}</ul>}</>)(currentSlideCheck(c))
        : c.id === "docx_check" ? <><p>{msg("authoring.check.docx", { issues: c.summary?.issues ?? 0 })}</p>{(c.items ?? []).length > 0 && <ul>{c.items.map((item, i) => <li key={i}>{msg("authoring.check.docx_item", { location: item.location, code: msg(DOCX_CODES.includes(item.code) ? `authoring.docx_code.${item.code}` : "authoring.docx_code.other"), detail: item.detail ? ` (${item.detail})` : "" })}</li>)}</ul>}</>
        : c.id === "template_cleanup" ? <><p>{msg("authoring.check.template_cleanup", { texts: c.summary?.removed_texts ?? 0, pictures: c.summary?.removed_pictures ?? 0, kept: c.summary?.kept_small_pictures ?? 0 })}</p>{(c.summary?.kept_cover_pictures ?? 0) > 0 && <p>{msg("authoring.check.kept_cover_pictures")}</p>}{(c.items ?? []).length > 0 && <ul>{c.items.map((item, i) => <li key={i}>{item}</li>)}</ul>}</>
        : c.id === "terms_change_summary" ? <p>{msg("authoring.check.change_summary", { unchanged: c.summary?.unchanged ?? 0, modified: c.summary?.modified ?? 0, new: c.summary?.new ?? 0, delete_suggested: c.summary?.delete_suggested ?? 0 })}</p>
        : c.id === "law_crosscheck" ? <p>{msg("authoring.check.law_summary", { related: c.summary?.related ?? 0, conflict: c.summary?.possible_conflict ?? 0, unchecked: c.summary?.unchecked ?? 0 })} <small>{msg("authoring.check.law_hint")}</small></p>
        : <p>{msg("authoring.check.coverage_summary", { covered: c.summary?.covered ?? 0, partial: c.summary?.partial ?? 0, missing: c.summary?.missing ?? 0 })}</p>}</section>)}
    {tab === "open" && <ul>
      {(document.assumptions ?? []).filter((item) => item.default !== PLACEHOLDER).map((item) => <li key={item.key}>
        {item.key}: {item.reason} → {item.default}
      </li>)}
      {document.open_items.length ? document.open_items.map((item) => <li key={item}>{item}</li>) : <li>{msg("authoring.open.empty")}</li>}
    </ul>}
    <div className="studio-row">{formats.filter((f) => OFFICE_FORMATS.has(f)).map((f) => <button key={f} type="button" className="studio-btn" onClick={() => onDownload(f)}>{msg("authoring.download", { format: f.toUpperCase() })}</button>)}</div>
  </div>;
}

/** 소목차 진행 현황과 사람 개입(일시 정지, 본문 수정, 구조 변경, 이어서 작성). */
function MaterialChoice({ unit, busy, onApply }) {
  const [kept, setKept] = useState(() => unit.material.map((item) => item.ref));
  const toggle = (ref) => setKept((list) => list.includes(ref) ? list.filter((value) => value !== ref) : [...list, ref]);
  if (!unit.material.length) return <p><small>{msg("authoring.material.none")}</small></p>;
  return <div>
    <ul>{unit.material.map((item) => <li key={item.ref}><label><input type="checkbox" checked={kept.includes(item.ref)} onChange={() => toggle(item.ref)} /> {msg("authoring.material.item", { heading: item.heading, page: item.page })}</label> <small>{item.text}</small></li>)}</ul>
    <button type="button" className="studio-btn" disabled={busy} onClick={() => onApply(unit.key, kept)}>{msg("authoring.material.apply")}</button>
  </div>;
}

function UnitProgress({ session, busy, onPause, onResume, onEdit, onOutline, onRedo, onMaterial }) {
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState("");
  const [titles, setTitles] = useState({});
  const [impact, setImpact] = useState(null);
  const units = session.units ?? [];
  const termsReview = session.terms_review ?? [];
  const paused = session.state === "paused";
  const groundingReview = units.some((unit) => groundingWarnings(unit).length > 0);
  const finished = units.filter((unit) => unit.status === "done" || (unit.status === "needs_review" && !groundingWarnings(unit).length)).length;
  const change = units.map((unit) => titles[unit.key] !== undefined && titles[unit.key] !== unit.title ? { key: unit.key, title: titles[unit.key] } : { key: unit.key });
  const changed = change.some((item) => item.title !== undefined);
  const preview = async () => setImpact(await onOutline(change, false));
  const apply = async () => { await onOutline(change, true); setTitles({}); setImpact(null); };
  const save = async (key) => { await onEdit(key, draft.split(/\n\s*\n/u).map((part) => part.trim()).filter(Boolean)); setEditing(null); };
  const titleOf = (key) => units.find((unit) => unit.key === key)?.title ?? key;
  return <div aria-label={msg("authoring.units")}>
    <p role="status">{msg("authoring.units.progress", { done: finished, total: units.length })}</p>
    {paused && session.pause_reason && <p role="status">{groundingReview ? msg("authoring.reason.grounding_review") : REASON_LABEL[session.pause_reason]}</p>}
    {session.pause_requested && !paused && <p role="status">{msg("authoring.pause.requested")}</p>}
    <div className="studio-row">
      {session.state === "generating" && <button type="button" className="studio-btn" disabled={busy || session.pause_requested} onClick={onPause}>{msg("authoring.pause")}</button>}
      {paused && <button type="button" className="studio-btn studio-btn--primary" disabled={busy || termsReview.length > 0 || groundingReview} onClick={onResume}>{msg("authoring.resume")}</button>}
    </div>
    <ol>{units.map((unit) => <li key={unit.key}>
      {paused ? <input aria-label={msg("authoring.unit.title", { title: unit.title })} value={titles[unit.key] ?? unit.title} maxLength={120} onChange={(event) => { const value = event.target.value; setImpact(null); setTitles((old) => ({ ...old, [unit.key]: value })); }} /> : <strong>{unit.title}</strong>}
      {" "}<small>{UNIT_LABEL[unit.status] ?? unit.status}{unit.locked ? ` · ${msg("authoring.unit.locked")}` : ""}</small>
      {paused && termsReview.filter((issue) => issue.unit_key === unit.key).map((issue) => <div className="studio-warning" key={issue.unit_key}>
        <p>{issue.reason}</p><blockquote>{issue.quote}</blockquote>
      </div>)}
      {paused && unit.status === "material_review" && <MaterialChoice unit={unit} busy={busy} onApply={onMaterial} />}
      {paused && unit.paragraphs?.length > 0 && editing !== unit.key && <>
        {unit.paragraphs.map((paragraph, index) => <p key={index} className={groundingWarnings(unit).some((warning) => warning.path === `units.${unit.key}.p${index}`) ? "studio-warning" : undefined}>{paragraph.text}</p>)}
        <button type="button" className="studio-btn" disabled={busy} onClick={() => { setEditing(unit.key); setDraft(unit.paragraphs.map((paragraph) => paragraph.text).join("\n\n")); }}>{msg("authoring.unit.edit")}</button>
        {!unit.locked && <button type="button" className="studio-btn" disabled={busy} onClick={() => onRedo(unit.key)}>{msg("authoring.unit.redo")}</button>}
      </>}
      {editing === unit.key && <>
        <textarea aria-label={msg("authoring.unit.body", { title: unit.title })} rows={8} style={{ width: "100%" }} value={draft} onChange={(event) => setDraft(event.target.value)} />
        <button type="button" className="studio-btn studio-btn--primary" disabled={busy || !draft.trim()} onClick={() => void save(unit.key)}>{msg("authoring.unit.save")}</button>
        <button type="button" className="studio-btn" disabled={busy} onClick={() => setEditing(null)}>{msg("authoring.unit.cancel")}</button>
      </>}
    </li>)}</ol>
    {paused && changed && <div className="studio-row">
      <button type="button" className="studio-btn" disabled={busy} onClick={() => void preview()}>{msg("authoring.outline.preview")}</button>
      {impact && <button type="button" className="studio-btn studio-btn--primary" disabled={busy} onClick={() => void apply()}>{msg("authoring.outline.apply")}</button>}
    </div>}
    {impact && <p role="status">{impact.affected.length ? msg("authoring.outline.affected", { titles: impact.affected.map(titleOf).join(", ") }) : msg("authoring.outline.none")}</p>}
  </div>;
}

/** 목차 세션(WO-N12)인지: 확인 단계와 같이 outline_meta와 목차 배열로 가른다. 예전 세션은 예전 소목차 진행 목록 그대로. */
const isOutlineSession = (session) => Boolean(session.outline_meta && typeof session.outline_meta === "object" && Array.isArray(session.outline));
// 목차 PPT 문서(WO-N12): 장표는 대화로 고치지 않고 다시 열어 다시 쓴다(서버도 CHAT_EDIT_UNSUPPORTED로 거절).
const outlineSlides = (session) => isOutlineSession(session) && (session.output_formats ?? []).length === 1 && session.output_formats[0] === "pptx";
const FINISHED = new Set(["done", "flagged"]);
const SLIDE_LABEL = { pending: msg("authoring.unit.pending"), done: msg("authoring.unit.done"), flagged: msg("authoring.unit.flagged"), failed: msg("authoring.unit.failed") };

/** 잎 상태: 작성 중(지금 쓰는 단위가 이 잎) → 실패 → 확인 필요·자료 확인(멈춤 사유) → 모두 끝남(확인 필요가 하나라도 있으면 flagged) → 대기. */
function leafState(rows, writing) {
  if (!rows.length) return "pending";
  if (writing) return "writing";
  if (rows.some((unit) => unit.status === "failed")) return "failed";
  const review = rows.find((unit) => unit.status === "needs_review" || unit.status === "material_review");
  if (review) return review.status;
  if (rows.every((unit) => FINISHED.has(unit.status))) return rows.some((unit) => unit.status === "flagged") ? "flagged" : "done";
  return "pending";
}

/** 목차를 단계대로 묶은 나무: [{ item, leaf, children }]. 앞 항목보다 깊은 항목은 그 아래로 들어간다. */
function outlineTree(outline) {
  const root = [];
  const stack = [];
  outline.forEach((item, index) => {
    const node = { item, leaf: isLeafAt(outline, index), children: [] };
    while (stack.length && stack[stack.length - 1].item.level >= item.level) stack.pop();
    (stack.length ? stack[stack.length - 1].children : root).push(node);
    stack.push(node);
  });
  return root;
}

/** 목차 세션 작성 진행: 서버 진행 문구, 목차 나무(잎 상태·PPT 장표 목록), 멈춤 상태의 장표 다시 쓰기·잎 다시 기획·워드 단위 고치기·목차 바꾸기.
 * 진행 문구는 자주 바뀌어 알림 영역에 넣지 않고, 화면 읽기 프로그램에는 잎이 끝날 때만 바뀌는 짧은 알림을 준다. 나무는 칸 안에서 스크롤한다. */
function OutlineProgress({ session, busy, onPause, onResume, onEdit, onOutline, onRedo, onRedoSlide, onReplan }) {
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState("");
  const [rows, setRows] = useState(null);
  const [touched, setTouched] = useState(false);
  const [pagesInvalid, setPagesInvalid] = useState(false);
  const [impact, setImpact] = useState(null);
  const [agree, setAgree] = useState(false);
  const units = session.units ?? [];
  const paused = session.state === "paused";
  const pptx = (session.output_formats ?? [])[0] === "pptx";
  const fmt = pptx ? "pptx" : "docx";
  const writingKey = session.state === "generating" ? units.find((unit) => unit.status === "pending")?.outline_key ?? null : null;
  const byLeaf = new Map();
  for (const unit of units) {
    if (!byLeaf.has(unit.outline_key)) byLeaf.set(unit.outline_key, []);
    byLeaf.get(unit.outline_key).push(unit);
  }
  const leaves = session.outline.filter((_, index) => isLeafAt(session.outline, index));
  const states = new Map(leaves.map((item) => [item.key, leafState(byLeaf.get(item.key) ?? [], writingKey === item.key)]));
  const leavesDone = leaves.filter((item) => FINISHED.has(states.get(item.key))).length;
  const titlesOf = (keys) => [...new Set((keys ?? []).map((key) => units.find((unit) => unit.key === key)?.title ?? key))].join(", ");
  const openOutline = () => { setRows(withRowIds(session.outline)); setTouched(false); setImpact(null); setAgree(false); };
  const closeOutline = () => { setRows(null); setImpact(null); setAgree(false); };
  const changeRows = (next) => { setRows(next); setTouched(true); setImpact(null); setAgree(false); };
  const preview = async () => setImpact((await onOutline(withoutRowIds(rows), false)) ?? null);
  const apply = async () => { const result = await onOutline(withoutRowIds(rows), true); if (result?.applied) closeOutline(); };
  const save = async (key) => { await onEdit(key, draft.split(/\n\s*\n/u).map((part) => part.trim()).filter(Boolean)); setEditing(null); };
  const removedLocked = impact?.removed_locked ?? [];

  const slideList = (item, unit) => <ol className="studio-outline-progress__slides" aria-label={msg("authoring.tree.slides", { title: item.title })}>
    {unit.slides.map((slide) => <li key={slide.slide_no} data-slide-state={slide.status}>
      <span>{msg("authoring.tree.slide", { n: slide.slide_no, headline: slide.headline })}</span>{" "}
      <small className="studio-badge">{SLIDE_LABEL[slide.status] ?? slide.status}</small>
      {(slide.flags ?? []).some((code) => code !== "STORYLINE_FALLBACK") && <small> {(slide.flags ?? []).map(flagLabel).filter((label, j, all) => all.indexOf(label) === j).join(", ")}</small>}
      {paused && !unit.locked && slide.status !== "pending" && <button type="button" className="studio-btn" disabled={busy}
        aria-label={msg("authoring.tree.slide_redo_label", { n: slide.slide_no, headline: slide.headline })} onClick={() => onRedoSlide(unit.key, slide.slide_no)}>{msg("authoring.tree.slide_redo")}</button>}
    </li>)}
  </ol>;

  const docxUnit = (unit) => <div key={unit.key} className="studio-outline-progress__part">
    {unit.parts > 1 && <p><small>{msg("authoring.tree.part", { part: unit.part, parts: unit.parts })} · {UNIT_LABEL[unit.status] ?? unit.status}{unit.locked ? ` · ${msg("authoring.unit.locked")}` : ""}</small></p>}
    {editing === unit.key ? <>
      <textarea aria-label={msg("authoring.unit.body", { title: unit.title })} rows={8} style={{ width: "100%" }} value={draft} onChange={(event) => setDraft(event.target.value)} />
      <button type="button" className="studio-btn studio-btn--primary" disabled={busy || !draft.trim()} onClick={() => void save(unit.key)}>{msg("authoring.unit.save")}</button>
      <button type="button" className="studio-btn" disabled={busy} onClick={() => setEditing(null)}>{msg("authoring.unit.cancel")}</button>
    </> : <>
      {unit.paragraphs.map((paragraph, index) => <p key={index}>{paragraph.text}</p>)}
      <button type="button" className="studio-btn" disabled={busy} aria-label={msg("authoring.tree.edit_label", { title: unit.title })}
        onClick={() => { setEditing(unit.key); setDraft(unit.paragraphs.map((paragraph) => paragraph.text).join("\n\n")); }}>{msg("authoring.unit.edit")}</button>
      {!unit.locked && <button type="button" className="studio-btn" disabled={busy} aria-label={msg("authoring.tree.redo_label", { title: unit.title })} onClick={() => onRedo(unit.key)}>{msg("authoring.tree.redo")}</button>}
    </>}
  </div>;

  const leafNode = (item) => {
    const state = states.get(item.key);
    const leafUnits = byLeaf.get(item.key) ?? [];
    const slideUnit = pptx ? leafUnits[0] : null;
    return <li key={item.key} data-outline-leaf={item.key} data-leaf-state={state}>
      <span className="studio-outline-progress__title">{item.title}</span>{" "}
      <small className="studio-badge" data-state={state}>{UNIT_LABEL[state] ?? state}</small>
      {leafUnits.some((unit) => unit.locked) && <small> · {msg("authoring.unit.locked")}</small>}
      {paused && slideUnit && !slideUnit.locked && <button type="button" className="studio-btn" disabled={busy}
        aria-label={msg("authoring.tree.replan_label", { title: item.title })} onClick={() => onReplan(slideUnit.key)}>{msg("authoring.tree.replan")}</button>}
      {slideUnit?.slides?.length > 0 && slideList(item, slideUnit)}
      {paused && !pptx && leafUnits.filter((unit) => unit.paragraphs?.length > 0).map(docxUnit)}
    </li>;
  };
  const treeNode = (node) => (node.leaf ? leafNode(node.item)
    : <li key={node.item.key} data-outline-group={node.item.key}>
      <strong>{node.item.title}</strong>
      <ul>{node.children.map(treeNode)}</ul>
    </li>);

  return <section className="studio-outline-progress" aria-label={msg("authoring.tree")}>
    {session.progress?.text && <p className="studio-outline-progress__text">{session.progress.text}</p>}
    <p className="sr-only" role="status">{msg("authoring.tree.done_sr", { done: leavesDone, total: leaves.length })}</p>
    {paused && session.pause_reason && <p role="status">{REASON_LABEL[session.pause_reason] ?? REASON_LABEL.user}</p>}
    {session.pause_requested && !paused && <p role="status">{msg("authoring.pause.requested")}</p>}
    <div className="studio-row">
      {session.state === "generating" && <button type="button" className="studio-btn" disabled={busy || session.pause_requested} onClick={onPause}>{msg("authoring.pause")}</button>}
      {paused && <button type="button" className="studio-btn studio-btn--primary" disabled={busy || rows !== null} onClick={onResume}>{msg("authoring.resume")}</button>}
      {paused && rows === null && <button type="button" className="studio-btn" disabled={busy} onClick={openOutline}>{msg("authoring.tree.outline")}</button>}
    </div>
    {paused && rows === null && <p><small>{msg("authoring.tree.help")}</small></p>}
    {rows !== null ? <div className="studio-outline-progress__edit">
      <OutlineEditor outline={rows} meta={session.outline_meta} showKind={(session.units ?? []).some((unit) => unit.slides?.some((row) => Number.isInteger(row.sheet)))} fmt={fmt} target={session.target_pages == null ? "" : String(session.target_pages)} showTarget={false}
        serverEstimate={session.outline_estimate ?? null} pristine={!touched} onChange={changeRows} onTarget={() => {}} onPagesInvalid={setPagesInvalid} />
      {impact && <p role="status">{impact.affected?.length ? msg("authoring.tree.outline.affected", { titles: titlesOf(impact.affected) }) : msg("authoring.tree.outline.none")}</p>}
      {removedLocked.length > 0 && <div className="studio-alert" role="alert">
        <p>{msg("authoring.tree.outline.removed_locked", { titles: titlesOf(removedLocked) })}</p>
        <label><input type="checkbox" checked={agree} onChange={(event) => setAgree(event.target.checked)} /> {msg("authoring.tree.outline.agree")}</label>
      </div>}
      <div className="studio-row">
        <button type="button" className="studio-btn" disabled={busy || pagesInvalid || rows.some((row) => !row.title.trim())} onClick={() => void preview()}>{msg("authoring.tree.outline.preview")}</button>
        {impact && <button type="button" className="studio-btn studio-btn--primary" disabled={busy || (removedLocked.length > 0 && !agree)} onClick={() => void apply()}>{msg("authoring.tree.outline.apply")}</button>}
        <button type="button" className="studio-btn" disabled={busy} onClick={closeOutline}>{msg("authoring.tree.outline.cancel")}</button>
      </div>
    </div> : <div className="studio-outline-progress__scroll">
      <ul className="studio-outline-progress__tree">{outlineTree(session.outline).map(treeNode)}</ul>
    </div>}
  </section>;
}

/** 작성 마법사: 세션을 만들거나 이어서 열고, 상태에 맞는 화면을 보여 준다. authoring = adapter.studioV2.authoring */
export function AuthoringWizard({ studio, sources = [], outputId = null, onClose, onChanged, onOpenEvidence, pollMs = POLL_MS }) {
  const authoring = studio.authoring;
  const [session, setSession] = useState(null);
  const [id, setId] = useState(outputId);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [templates, setTemplates] = useState(null);
  const [confirmMaterial, setConfirmMaterial] = useState(false);
  const timer = useRef(null);
  const fail = useCallback((e) => { setError(e?.code ?? e?.message ?? "STUDIO_REQUEST_FAILED"); setBusy(false); }, []);

  useEffect(() => { if (id) return undefined; let alive = true; authoring.listTemplates().then((t) => { if (alive) setTemplates(t); }).catch(fail); return () => { alive = false; }; }, [authoring, id, fail]);

  // 상태 조회 실패: { code, final, count }. 이어지면(final이 아니면) 다음 주기에 다시 묻고, 성공하면 지운다.
  const [loadFailure, setLoadFailure] = useState(null);
  const load = useCallback(async () => {
    if (!id) return;
    try { setSession(await authoring.getSession(id)); setLoadFailure(null); }
    catch (e) { setLoadFailure((before) => ({ code: e?.code ?? "STUDIO_REQUEST_FAILED", final: isFinalFailure(e), count: (before?.count ?? 0) + 1 })); }
  }, [authoring, id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (loadFailure?.final || loadFailure?.count >= POLL_RETRY_LIMIT) return undefined;
    const waiting = session && session.job_status !== "failed"
      && (session.state === "analyzing" || session.state === "generating" || session.job_status === "queued" || session.job_status === "generating");
    if (!waiting && !loadFailure) return undefined;
    timer.current = setTimeout(load, retryDelay(pollMs, loadFailure?.count ?? 0));
    return () => clearTimeout(timer.current);
  }, [session, loadFailure, load, pollMs]);
  const loadStopped = Boolean(loadFailure) && !loadFailure.final && loadFailure.count >= POLL_RETRY_LIMIT;
  const loadAlert = !loadFailure ? null
    : loadStopped ? msg("authoring.load.stopped")
    : loadFailure.final || !session ? studioErrorMessage(loadFailure.code)
    : loadFailure.count >= LOAD_ALERT_AFTER ? msg("authoring.load.retrying") : null;

  const start = async (templateId) => {
    setBusy(true);
    try { const created = await authoring.createSession({ templateId, ...(confirmMaterial ? { confirmMaterial: true } : {}) }); setId(created.output_id); setSession(created); onChanged?.(); } catch (e) { fail(e); }
    setBusy(false);
  };
  const submit = async (answers, skipRemaining) => {
    setBusy(true); setError(null);
    try { await authoring.answer(id, { expectedRevision: session.revision_no, answers, skipRemaining }); await load(); onChanged?.(); } catch (e) { fail(e); }
    setBusy(false);
  };
  const confirm = async (edit) => {
    setBusy(true); setError(null);
    try { await authoring.review(id, { expectedRevision: session.revision_no, ...edit, confirm: true }); await load(); onChanged?.(); } catch (e) { fail(e); }
    setBusy(false);
  };
  const act = async (work) => {
    setBusy(true); setError(null);
    let result;
    try { result = await work(); await load(); onChanged?.(); } catch (e) { fail(e); }
    setBusy(false);
    return result;
  };
  const pause = () => act(() => authoring.control(id, { action: "pause" }));
  const resume = () => act(() => authoring.control(id, { action: "resume", expectedRevision: session.revision_no }));
  const applyMaterial = (unitKey, materialRefs) => act(async () => { const saved = await authoring.control(id, { action: "material", expectedRevision: session.revision_no, unitKey, materialRefs }); return authoring.control(id, { action: "resume", expectedRevision: saved.revision_no }); });
  const redoUnit = (unitKey) => act(() => authoring.control(id, { action: "redo", expectedRevision: session.revision_no, unitKey }));
  const redoSlide = (unitKey, slideNo) => act(() => authoring.control(id, { action: "redo", expectedRevision: session.revision_no, unitKey, slideNo }));
  const replanLeaf = (unitKey) => act(() => authoring.control(id, { action: "replan", expectedRevision: session.revision_no, unitKey }));
  const changeOutlineTree = (outline, apply) => act(() => authoring.outline(id, { expectedRevision: session.revision_no, outline, confirm: apply }));
  const reopen = () => act(() => authoring.control(id, { action: "reopen", expectedRevision: session.revision_no }));
  const editUnit = (key, paragraphs) => act(() => authoring.editUnit(id, key, { expectedRevision: session.revision_no, paragraphs }));
  const changeOutline = (units, apply) => act(() => authoring.outline(id, { expectedRevision: session.revision_no, units, confirm: apply }));
  const [stepUp, setStepUp] = useState(null); // { format, pending, error } — 조직이 내보내기 추가 인증을 켠 경우(ST-T27)
  const download = async (format, grant) => {
    try {
      const { bytes, contentType, disposition } = grant ? await studio.downloadExport(id, format, { stepUp: grant }) : await studio.downloadExport(id, format);
      setStepUp(null);
      const url = globalThis.URL.createObjectURL(new Blob([bytes], { type: contentType }));
      const match = /filename\*=UTF-8''([^;]+)/u.exec(disposition);
      const a = globalThis.document.createElement("a");
      a.href = url; a.download = match ? decodeURIComponent(match[1]) : `authored.${format}`;
      globalThis.document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => globalThis.URL.revokeObjectURL(url), 60_000);
    } catch (e) {
      if (e?.code === "STEP_UP_REQUIRED" && typeof studio.issueExportStepUp === "function") setStepUp({ format, pending: false, error: null });
      else { setStepUp(null); fail(e); }
    }
  };
  const submitStepUp = async (password) => {
    const { format } = stepUp;
    setStepUp({ format, pending: true, error: null });
    let grant;
    try { grant = await studio.issueExportStepUp(id, password); }
    catch { setStepUp({ format, pending: false, error: msg("dialog.stepup.failed") }); return; }
    await download(format, grant);
  };

  return <section className="studio-detail" aria-label={msg("authoring.title")}>
    <div className="studio-detail__bar">
      <button type="button" className="studio-icon-button" aria-label={msg("authoring.back")} onClick={onClose}><StudioIcon name="chevron_right" size={20} style={{ transform: "rotate(180deg)" }} /></button>
      <h2 className="studio-detail__title">{msg("authoring.title")}</h2>
    </div>
    {error && <p className="studio-alert" role="alert">{studioErrorMessage(error)}</p>}
    {!error && loadAlert && <p className="studio-alert" role="alert">{loadAlert}{loadStopped && <> <button type="button" className="studio-btn" onClick={load}>{msg("authoring.load.again")}</button></>}</p>}
    <div className="studio-detail__body">
      {!id && <label><input type="checkbox" checked={confirmMaterial} onChange={(event) => setConfirmMaterial(event.target.checked)} /> {msg("authoring.material.confirm")}</label>}
      {!id && (templates === null ? <p role="status">…</p> : <div role="list" aria-label={msg("authoring.templates")}>{templates.map((t) => <div key={t.template_id} role="listitem" className="studio-card">
        <div className="studio-card__main"><span className="studio-card__text"><span className="studio-card__title">{t.title}</span><span className="studio-card__subtitle">{t.description}</span></span></div>
        <button type="button" className="studio-btn studio-btn--primary" disabled={busy} aria-label={`${t.title} ${msg("authoring.start")}`} onClick={() => start(t.template_id)}>{msg("authoring.start")}</button></div>)}</div>)}
      {id && !session && !error && !loadAlert && <p role="status">…</p>}
      {session && <>
        <StepBar state={session.state} />
        {session.state === "collecting" && <Questions session={session} sources={sources} adapter={authoring} busy={busy} onSubmit={submit} />}
        {session.job_status !== "failed" && (session.state === "analyzing" || session.state === "generating") && <p role="status"><StudioIcon name="spinner" size={18} /> {session.state === "analyzing" ? msg({ base_document: "authoring.wait.base", free_outline: "authoring.wait.free" }[session.analysis] ?? "authoring.wait.rfp") : msg("authoring.wait.generating")}</p>}
        {session.mode === "agent" && (session.state === "generating" || session.state === "paused") && session.units?.length > 0 && (isOutlineSession(session)
          ? <OutlineProgress session={session} busy={busy} onPause={pause} onResume={resume} onEdit={editUnit} onOutline={changeOutlineTree} onRedo={redoUnit} onRedoSlide={redoSlide} onReplan={replanLeaf} />
          : <UnitProgress session={session} busy={busy} onPause={pause} onResume={resume} onEdit={editUnit} onOutline={changeOutline} onRedo={redoUnit} onMaterial={applyMaterial} />)}
        {session.mode === "agent" && session.state === "completed" && <button type="button" className="studio-btn" disabled={busy} onClick={reopen}>{msg("authoring.reopen")}</button>}
        {session.state === "completed" && (session.analysis_warnings ?? []).includes("SLIDE_COUNT_MISMATCH") && <p role="note" className="studio-warning">{msg("authoring.warning.slide_count")}</p>}
        {session.state === "completed" && (session.analysis_warnings ?? []).includes("SHEET_DECK_FALLBACK") && <p role="note" className="studio-warning">{msg("authoring.warning.sheet_fallback")}</p>}
        {(session.analysis_warnings ?? []).includes("TEMPLATE_UNAVAILABLE") && <p role="status">{msg("authoring.template.unavailable", { name: session.template_choice?.name ?? templateOriginLabel("none") })}</p>}
        {session.state === "review" && <Review session={session} sources={sources} busy={busy} onConfirm={confirm} />}
        {session.state === "completed" && session.document && <Result document={session.document} formats={session.output_formats?.length ? session.output_formats : (session.output_choices ?? [])}
          onDownload={(format) => void download(format)} onOpenEvidence={onOpenEvidence && ((ref) => onOpenEvidence(id, session.revision_no, ref))} />}
        {session.mode === "agent" && session.state === "completed" && typeof studio.listEditTurns === "function" && !outlineSlides(session)
          && <StudioChatEdit studio={studio} outputId={id} onApplied={async () => { await load(); onChanged?.(); }} />}
        {session.mode === "agent" && session.state === "completed" && outlineSlides(session) && <p role="note">{msg("authoring.chat.slides")}</p>}
        {(session.state === "failed" || session.job_status === "failed") && <p role="alert">{studioErrorMessage(session.error_code)}</p>}
      </>}
    </div>
    {stepUp && <ExportStepUpDialog pending={stepUp.pending} error={stepUp.error} onSubmit={(password) => void submitStepUp(password)} onCancel={() => setStepUp(null)} />}
  </section>;
}

export default AuthoringWizard;
