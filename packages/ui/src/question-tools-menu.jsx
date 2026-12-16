"use client";

// 질문 도구 켜고 끄기(NB2-U1, WO-N1 N1-2, 결정 D-02 웹 제외). 문구는 notebook-messages.ko.js의 notebook.question_tools.* 키만 쓴다.
// 입력창 아래 모델 선택 옆 "도구" 버튼(켠 도구 수 배지) → 목록 팝오버에서 도구마다 켜고 끈다. 누르면 바로 저장하고 바꾼 도구만 보낸다.
// 값의 정본은 서버다: 열 때마다 studio.getQuestionTools()로 읽고, 저장 응답으로 화면을 맞춘다. 저장에 실패하면 이전 값으로 되돌린다.
// Daon2-RAG·Daon2 연결은 승인 지식 하나로 묶였다(2026-12-02): 스위치는 "Daon 승인 지식" 하나이고, 그 아래에 서버가 준 coverage로 찾는 범위를 짧게 보인다.
// 예전 서버가 daon2_rag·daon2 연결을 보내도 스위치로 그리지 않는다. 법령 연결은 다른 서비스라 따로 스위치로 둔다.
// 설정에서 연결한 MCP(kind=mcp, WO-N14)는 노트북에서 고른 것만 켜진다. revision이 바뀌면(「MCP 선택」에서 저장) 조용히 다시 읽는다.
// studio: 노트북 범위가 묶인 어댑터. getQuestionTools({signal}) → {tools}, saveQuestionTools(enabled) → {tools}. 둘 중 하나라도 없으면 그리지 않는다.
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { msg } from "./studio-messages.ko.js";
import "./question-tools.css";

const REASONS = new Set(["NO_SCOPE_SELECTED", "CONNECTOR_NOT_READY", "CONNECTOR_DISABLED"]);
const reasonText = (reason) => (REASONS.has(reason) ? msg(`notebook.question_tools.reason.${reason.toLowerCase()}`) : null);
const isOn = (tool) => tool.available === true && tool.enabled === true;
const COVERAGE = new Set(["documents_ontology_rules", "documents_only", "not_connected"]);
// 스위치를 꺼 두면 찾는 범위 대신 찾지 않는다는 안내를 보인다.
const coverageText = (tool) => (tool.kind !== "approved_knowledge" ? null : tool.enabled === false ? msg("notebook.question_tools.coverage.off")
  : COVERAGE.has(tool.coverage) ? msg(`notebook.question_tools.coverage.${tool.coverage}`) : null);
const DAON_CONNECTOR_KINDS = new Set(["daon2_rag", "daon2"]);
const visibleTools = (tools) => (Array.isArray(tools) ? tools.filter((tool) => !(tool?.kind === "connector" && DAON_CONNECTOR_KINDS.has(tool.connector_kind))) : []);

export function QuestionToolsMenu({ studio, disabled = false, revision = 0 }) {
  const supported = typeof studio?.getQuestionTools === "function" && typeof studio?.saveQuestionTools === "function";
  const [state, setState] = useState({ status: "loading", tools: [], saving: false, error: null });
  const [open, setOpen] = useState(false);
  const [reload, setReload] = useState(0);
  const mounted = useRef(true);
  const buttonRef = useRef(null);
  const rootRef = useRef(null);
  const baseId = useId();
  const popoverId = `${baseId}-tools`;

  useEffect(() => {
    mounted.current = true;
    if (!supported) return () => { mounted.current = false; };
    const controller = new AbortController();
    setState({ status: "loading", tools: [], saving: false, error: null });
    studio.getQuestionTools({ signal: controller.signal })
      .then((data) => { if (mounted.current && !controller.signal.aborted) setState({ status: "ready", tools: visibleTools(data?.tools), saving: false, error: null }); })
      .catch(() => { if (mounted.current && !controller.signal.aborted) setState({ status: "error", tools: [], saving: false, error: null }); });
    return () => { mounted.current = false; controller.abort(); };
  }, [studio, supported, reload]);

  // 목록을 열 때마다 서버의 최신 상태를 조용히 다시 읽는다(승인 지식 범위·연결 상태가 화면 밖에서 바뀔 수 있다, N1-B07).
  // 보이는 값은 그대로 두고 응답이 오면 바꾼다. 저장 중이면 저장 응답이 정본이므로 다시 읽지 않는다.
  useEffect(() => {
    if ((!open && !revision) || !supported) return undefined;
    const controller = new AbortController();
    studio.getQuestionTools({ signal: controller.signal })
      .then((data) => {
        if (!mounted.current || controller.signal.aborted) return;
        setState((value) => (value.saving ? value : { ...value, status: "ready", tools: data?.tools ? visibleTools(data.tools) : value.tools }));
      })
      .catch(() => {});
    return () => controller.abort();
  }, [open, studio, supported, revision]);

  // 노트북이 바뀌면 목록을 닫는다.
  useEffect(() => { setOpen(false); }, [studio]);

  // 목록 밖을 누르면 닫는다.
  useEffect(() => {
    if (!open) return undefined;
    const doc = rootRef.current?.ownerDocument;
    const onPointer = (event) => { if (rootRef.current && !rootRef.current.contains(event.target)) setOpen(false); };
    doc?.addEventListener?.("mousedown", onPointer);
    return () => doc?.removeEventListener?.("mousedown", onPointer);
  }, [open]);

  const close = useCallback(() => { setOpen(false); buttonRef.current?.focus?.(); }, []);

  const toggle = async (tool) => {
    if (!tool.available || state.saving) return;
    const next = !tool.enabled;
    const previous = state.tools;
    // 누르면 바로 바뀐 값을 보이고, 저장이 끝날 때까지 다른 스위치는 잠근다.
    setState((value) => ({ ...value, saving: true, error: null, tools: value.tools.map((item) => (item.id === tool.id ? { ...item, enabled: next } : item)) }));
    try {
      const data = await studio.saveQuestionTools({ [tool.id]: next });
      if (mounted.current) setState({ status: "ready", tools: data?.tools ? visibleTools(data.tools) : previous, saving: false, error: null });
    } catch {
      if (mounted.current) setState((value) => ({ ...value, tools: previous, saving: false, error: "save_failed" }));
    }
  };

  if (!supported) return null;
  const loading = state.status === "loading";
  const count = state.tools.filter(isOn).length;
  const allOff = state.status === "ready" && count === 0;

  return <div className="question-tools" ref={rootRef}>
    <button type="button" ref={buttonRef} className="question-tools__button" aria-haspopup="true" aria-expanded={open ? "true" : "false"} aria-controls={popoverId}
      aria-busy={loading ? "true" : undefined} aria-label={loading ? msg("notebook.question_tools.button") : msg("notebook.question_tools.button.label", { count })}
      disabled={loading || state.status === "error"} onClick={() => setOpen((value) => !value)}>
      <span>{msg("notebook.question_tools.button")}</span>
      {loading ? null : <span className="question-tools__count" data-question-tools-count="" aria-hidden="true">{count}</span>}
    </button>
    {loading ? <small className="question-tools__status" role="status">{msg("notebook.question_tools.loading")}</small> : null}
    {state.status === "error" ? <p className="question-tools__alert" role="alert">
      {msg("notebook.question_tools.load_failed")}
      <button type="button" className="question-tools__retry" onClick={() => setReload((value) => value + 1)}>{msg("notebook.question_tools.retry")}</button>
    </p> : null}
    {allOff ? <small className="question-tools__status question-tools__sources-only">{msg("notebook.question_tools.sources_only")}</small> : null}
    {state.error && !open ? <p className="question-tools__alert" role="alert">{msg(`notebook.question_tools.${state.error}`)}</p> : null}
    {open && state.status === "ready" ? <div className="question-tools__popover" id={popoverId} role="group" aria-label={msg("notebook.question_tools.list")}
      onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault?.(); event.stopPropagation?.(); close(); } }}>
      <strong className="question-tools__title">{msg("notebook.question_tools.list")}</strong>
      {state.tools.length ? <ul className="question-tools__list">
        {state.tools.map((tool) => {
          const reason = tool.available ? null : tool.kind === "mcp" && tool.reason === "CONNECTOR_DISABLED" ? msg("notebook.question_tools.reason.mcp_no_tools") : reasonText(tool.reason);
          const note = reason ?? coverageText(tool);
          const reasonId = `${baseId}-reason-${tool.id}`;
          return <li key={tool.id} className="question-tools__item" data-available={tool.available ? "true" : "false"}>
            <label className="question-tools__label">
              <span className="question-tools__name">{tool.label}</span>
              <input type="checkbox" role="switch" className="question-tools__switch" checked={isOn(tool)} aria-checked={isOn(tool) ? "true" : "false"}
                disabled={disabled || !tool.available || state.saving} aria-describedby={note ? reasonId : undefined} onChange={() => { void toggle(tool); }} />
            </label>
            {note ? <small className="question-tools__reason" id={reasonId} data-question-tools-note={reason ? "reason" : "coverage"}>{note}</small> : null}
          </li>;
        })}
      </ul> : <p className="question-tools__hint">{msg("notebook.question_tools.empty")}</p>}
      {state.saving ? <small className="question-tools__hint" role="status">{msg("notebook.question_tools.saving")}</small> : null}
      {state.error ? <p className="question-tools__alert" role="alert">{msg(`notebook.question_tools.${state.error}`)}</p> : null}
      <p className="question-tools__hint">{msg("notebook.question_tools.hint")}</p>
    </div> : null}
  </div>;
}
