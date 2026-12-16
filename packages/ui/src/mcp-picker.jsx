"use client";
// Source 추가 「MCP 선택」(WO-N14). 설정에서 연결한 MCP 중 이 노트북에서 쓸 것만 고른다. 고르면 바로 저장한다.
// 값의 정본은 질문 도구(getQuestionTools/saveQuestionTools)라 입력창의 「도구」 목록과 항상 같다.
import { useEffect, useRef, useState } from "react";
import { InfoTip } from "./info-tip.jsx";

const mcpOnly = (data) => (Array.isArray(data?.tools) ? data.tools.filter((tool) => tool.kind === "mcp") : []);

export function McpPicker({ studio, onOpenSettings, onChanged, renderLaw }) {
  const supported = typeof studio?.getQuestionTools === "function" && typeof studio?.saveQuestionTools === "function";
  const [state, setState] = useState({ status: "loading", tools: [], saving: false, error: null });
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    if (!supported) return () => { alive.current = false; };
    const controller = new AbortController();
    setState({ status: "loading", tools: [], saving: false, error: null });
    studio.getQuestionTools({ signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setState({ status: "ready", tools: mcpOnly(data), saving: false, error: null }); })
      .catch(() => { if (!controller.signal.aborted) setState({ status: "error", tools: [], saving: false, error: "목록을 불러오지 못했습니다." }); });
    return () => { alive.current = false; controller.abort(); };
  }, [studio, supported]);

  const toggle = async (tool) => {
    if (!tool.available || state.saving) return;
    const previous = state.tools;
    setState((value) => ({ ...value, saving: true, error: null, tools: value.tools.map((item) => (item.id === tool.id ? { ...item, enabled: !tool.enabled } : item)) }));
    try {
      const data = await studio.saveQuestionTools({ [tool.id]: !tool.enabled });
      if (!alive.current) return;
      setState({ status: "ready", tools: mcpOnly(data), saving: false, error: null });
      onChanged?.();
    } catch {
      if (alive.current) setState((value) => ({ ...value, tools: previous, saving: false, error: "저장하지 못했습니다. 다시 시도해 주세요." }));
    }
  };

  const law = state.tools.find((tool) => tool.preset === "open_law" && tool.available);
  return <div className="mcp-picker">
    <div className="mcp-picker__head"><strong>MCP 선택<InfoTip label="MCP 선택">고른 MCP는 이 노트북에서 질문할 때 함께 찾습니다. 입력창의 「도구」에서도 켜고 끌 수 있습니다.</InfoTip></strong>
      <button type="button" onClick={() => onOpenSettings?.()}>새 MCP 연결</button></div>
    {supported && state.status === "loading" ? <p role="status">불러오는 중…</p> : null}
    {!supported || (state.status === "ready" && !state.tools.length) ? <p>연결한 MCP 없음</p> : null}
    {state.tools.length ? <ul className="mcp-picker__list">
      {state.tools.map((tool) => <li key={tool.id}><label>
        <input type="checkbox" aria-label={tool.label} checked={tool.available && tool.enabled} disabled={!tool.available || state.saving} onChange={() => { void toggle(tool); }} />
        <span>{tool.label}</span><small>{tool.available ? "연결됨" : tool.reason === "CONNECTOR_DISABLED" ? "켠 도구 없음" : "연결 안 됨"}</small></label></li>)}
    </ul> : null}
    {state.error ? <p role="alert">{state.error}</p> : null}
    {law && renderLaw ? renderLaw() : null}
  </div>;
}
