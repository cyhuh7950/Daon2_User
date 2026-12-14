"use client";

import { useEffect, useRef, useState } from "react";
import { InfoTip } from "./info-tip.jsx";
import { StudioIcon } from "./studio-icon.js";
import { msg } from "./studio-messages.ko.js";
import { FORMAT_UNIT, OUTLINE_MAX_ITEMS, OUTLINE_MAX_LEVEL, OUTLINE_PAGES_MAX, addAfter, allocateOutline, estimateFromAlloc, indent, isLeafAt, isMatrixAt, moveItem,
  outdent, outlineTotals, removeItem, renameItem, setKind, setPages } from "./authoring-outline.js";

// 화면에서만 쓰는 행 번호(React key). 새 항목은 서버 key가 없어서 붙인다. 보내기 전에 withoutRowIds로 뗀다.
const ROW_ID = Symbol("outlineRow");
let rowCounter = 0;
export const withRowIds = (outline) => outline.map((item) => (item[ROW_ID] ? item : { ...item, [ROW_ID]: `row-${++rowCounter}` }));
export const withoutRowIds = (outline) => outline.map(({ [ROW_ID]: _row, ...item }) => item);

const SOURCES = new Set(["file", "rfp", "default", "user"]);
const sourceLabel = (source) => msg(`authoring.outline.source.${SOURCES.has(source) ? source : "user"}`);
const WARNINGS = new Set(["OUTLINE_FILE_UNUSABLE", "RFP_OUTLINE_NOT_FOUND"]);

/** 목표 글자 → 정수(1~max) | null(비움) | undefined(틀림). */
export function parseTarget(text, max) {
  const value = String(text ?? "").trim();
  if (value === "") return null;
  if (!/^[0-9]{1,3}$/u.test(value)) return undefined;
  const number = Number(value);
  return number >= 1 && number <= max ? number : undefined;
}

/** 보이는 쪽수 미리보기: 잎은 나눈 값, 상위는 하위 잎 합. 새 항목은 allocateOutline과 같은 임시 key(new-위치)로 찾는다. */
function previewPages(outline, alloc) {
  const keyOf = (item, index) => item.key ?? `new-${index}`;
  return outline.map((item, index) => {
    if (isLeafAt(outline, index)) return alloc[keyOf(item, index)] ?? null;
    let total = 0;
    for (let position = index + 1; position < outline.length && outline[position].level > item.level; position += 1) {
      if (isLeafAt(outline, position)) total += alloc[keyOf(outline[position], position)] ?? 0;
    }
    return total || null;
  });
}

/** 목차 편집 칸의 계산: 서버 보기(outline_estimate)가 지금 화면과 같은 조건이면 그 나누기를, 아니면 화면에서 같은 식으로 다시 나눈다. */
export function outlinePreview({ outline, meta, fmt, target, serverEstimate = null, pristine = false }) {
  const format = fmt === "docx" ? "docx" : "pptx";
  const useServer = Boolean(pristine && serverEstimate?.alloc && serverEstimate.format === format && (serverEstimate.requested_pages ?? null) === (target ?? meta?.page_limit ?? null));
  const computed = useServer ? { alloc: serverEstimate.alloc, target: serverEstimate.target_pages } : allocateOutline(outline, target, format, meta);
  const estimate = useServer ? { pages: serverEstimate.pages, calls: serverEstimate.calls, minutes: serverEstimate.minutes } : estimateFromAlloc(outline, computed.alloc, format, meta);
  const totals = { ...outlineTotals(outline, target, format, meta), target: computed.target };
  const requested = target ?? (Number.isInteger(meta?.page_limit) ? meta.page_limit : null);
  const raised = useServer ? Boolean(serverEstimate.raised) : requested !== null && computed.target > requested;
  // F8-06: 쪽수를 정하지 않았고 근거 원문이 짧으면 서버가 기본 분량을 원문에 맞춰 줄인다(서버 보기를 쓸 때만 알 수 있다)
  const sourceLimited = useServer && serverEstimate.source_limited === true;
  return { format, alloc: computed.alloc, pages: previewPages(outline, computed.alloc), totals, estimate, raised, sourceLimited,
    sourceChars: sourceLimited ? serverEstimate.source_chars : null,
    defaultTarget: allocateOutline(outline, null, format, meta).target };  // 칸을 비우면 실제로 쓰일 목표(RFP 쪽수 제한, 없으면 기본 나누기)
}

/** 확인 단계 목차 편집 칸. 표(단계 들여쓰기 제목·쪽수·출처·바꾸기 버튼)는 칸 안에서 스크롤한다. */
const ACTIONS = ["up", "down", "outdent", "indent", "add", "delete"];
const isPages = (text) => /^[0-9]{1,3}$/u.test(text) && Number(text) >= 1 && Number(text) <= OUTLINE_PAGES_MAX;

// showKind: 제안서 템플릿의 장표로 쓰는 세션만 항목마다 공통/업무를 고른다(서버 unit_kind).
// showTarget=false: 멈춘 목차 세션의 목차 바꾸기(WO-N12 작업 12)는 목표 분량을 바꾸지 않으므로 목표 칸을 숨기고 합계만 보인다.
export function OutlineEditor({ outline, meta, fmt, target, onChange, onTarget, onPagesInvalid, serverEstimate = null, pristine = false, showTarget = true, showKind = false }) {
  // 범위 밖 쪽수는 목차에 넣지 않고 칸에 그대로 두어 안내한다(행 번호 → 입력 글자).
  const [pageDrafts, setPageDrafts] = useState({});
  // 위·아래·삭제 뒤 포커스: 옮긴 행의 같은 버튼(잠겼으면 같은 행의 다른 버튼), 지운 뒤에는 그 자리에 온 행(없으면 앞 행).
  const buttons = useRef(new Map());
  const pendingFocus = useRef(null);
  const draftsInvalid = outline.some((item) => pageDrafts[item[ROW_ID]] !== undefined);
  useEffect(() => { onPagesInvalid?.(draftsInvalid); }, [draftsInvalid, onPagesInvalid]);
  useEffect(() => {
    const want = pendingFocus.current;
    pendingFocus.current = null;
    if (!want) return;
    const row = want.row ?? outline[Math.min(want.index, outline.length - 1)]?.[ROW_ID];
    for (const action of [want.action, ...ACTIONS]) {
      const node = buttons.current.get(`${row}:${action}`);
      if (node && !node.disabled) { node.focus(); return; }
    }
  });
  const parsed = parseTarget(target, OUTLINE_PAGES_MAX);
  const preview = outlinePreview({ outline, meta, fmt, target: parsed ?? null, serverEstimate, pristine });
  const unit = FORMAT_UNIT[preview.format];
  const change = (next) => { if (next !== outline) onChange(withRowIds(next)); };
  const nameOf = (item, index) => item.title.trim() || msg("authoring.outline.item.nth", { n: index + 1 });
  const warnings = (meta?.warnings ?? []).filter((code) => WARNINGS.has(code));
  const full = outline.length >= OUTLINE_MAX_ITEMS;
  const typePages = (index, value) => {
    const text = String(value ?? "").trim();
    const row = outline[index][ROW_ID];
    const valid = text === "" || isPages(text);
    setPageDrafts((drafts) => {
      const next = { ...drafts };
      if (valid) delete next[row]; else next[row] = String(value ?? "");
      return next;
    });
    if (valid) change(setPages(outline, index, text === "" ? null : Number(text)));
  };
  const act = (index, action, next) => {
    if (next === outline) return;
    pendingFocus.current = action === "delete" ? { index, action } : { row: outline[index][ROW_ID], action };
    change(next);
  };
  const button = (item, action, label, icon, disabled, onClick, rotate) => <button type="button" className="studio-icon-button studio-outline-editor__action" aria-label={label} title={label}
    ref={(node) => { const id = `${item[ROW_ID]}:${action}`; if (node) buttons.current.set(id, node); else buttons.current.delete(id); }}
    disabled={disabled} onClick={onClick}><StudioIcon name={icon} size={16} className={rotate ? `studio-outline-editor__icon--${rotate}` : ""} /></button>;
  return <section className="studio-outline-editor" aria-label={msg("authoring.outline.editor")}>
    <h3>{msg("authoring.outline.editor")}</h3>
    {warnings.map((code) => <p key={code} role="status" className="studio-outline-editor__note">{msg(`authoring.outline.warning.${code}`)}</p>)}
    <div className="studio-outline-editor__summary">
      <strong>{msg("authoring.outline.totals", { sum: preview.totals.sum, target: preview.totals.target, unit })}</strong>
      {showTarget && <label className="studio-outline-editor__target">{msg("authoring.outline.target", { unit })}{" "}
        <input type="number" className="studio-pages-input" min="1" max={String(OUTLINE_PAGES_MAX)} step="1" inputMode="numeric" value={target}
          placeholder={String(preview.defaultTarget)} aria-label={msg("authoring.outline.target", { unit })} aria-invalid={parsed === undefined ? "true" : "false"}
          onChange={(event) => onTarget(event.target.value)} /></label>}
    </div>
    <p className="studio-outline-editor__note"><small>{msg(`authoring.outline.totals.help.${preview.format}`)} {msg("authoring.outline.editor.help")}</small></p>
    {parsed === undefined && <p className="studio-alert" role="alert">{msg("authoring.outline.target.invalid")}</p>}
    {parsed !== undefined && preview.raised && <p role="status" className="studio-outline-editor__note">{msg("authoring.outline.raised", { target: preview.totals.target, unit })}</p>}
    <p role="status" className="studio-outline-editor__estimate">{msg(`authoring.outline.estimate.${preview.format}`, preview.estimate)}</p>
    {preview.sourceLimited && <p role="note" className="studio-outline-editor__note">{msg("authoring.outline.source_limited",
      { chars: Number(preview.sourceChars ?? 0).toLocaleString("ko-KR"), pages: preview.estimate.pages, unit })}</p>}
    {outline.some((item) => !item.title.trim()) && <p className="studio-alert" role="alert">{msg("authoring.outline.title_required")}</p>}
    {full && <p role="status" className="studio-outline-editor__note">{msg("authoring.outline.max_items", { max: OUTLINE_MAX_ITEMS })}</p>}
    <div className="studio-outline-editor__scroll">
      <table className="studio-table studio-outline-editor__table">
        <thead><tr><th>{msg("authoring.outline.col.title")}</th><th>{msg("authoring.outline.col.pages")}</th>{showKind && <th>{msg("authoring.outline.col.kind")} <InfoTip label={msg("authoring.outline.col.kind")}>{msg("authoring.outline.kind.help")}</InfoTip></th>}<th>{msg("authoring.outline.col.source")}</th>
          <th><span className="sr-only">{msg("authoring.outline.col.actions")}</span></th></tr></thead>
        <tbody>{outline.map((item, index) => {
          const name = nameOf(item, index);
          const label = sourceLabel(item.source);
          const draft = pageDrafts[item[ROW_ID]];
          return <tr key={item[ROW_ID] ?? item.key ?? index} data-outline-row="" data-level={String(item.level)} data-title={item.title} data-source-label={label}>
            <td className={`studio-outline-editor__title studio-outline-editor__title--l${Math.min(Math.max(item.level, 1), OUTLINE_MAX_LEVEL)}`}>
              <input value={item.title} maxLength={120} aria-label={msg("authoring.outline.item.name", { n: index + 1, level: item.level })} onChange={(event) => change(renameItem(outline, index, event.target.value))} /></td>
            <td><input type="number" className="studio-outline-editor__pages" min="1" max={String(OUTLINE_PAGES_MAX)} step="1" inputMode="numeric"
              value={draft ?? (item.pages == null ? "" : String(item.pages))} placeholder={preview.pages[index] == null ? "" : String(preview.pages[index])}
              aria-label={msg("authoring.outline.item.pages", { title: name })} aria-invalid={draft !== undefined ? "true" : "false"} onChange={(event) => typePages(index, event.target.value)} />
              {draft !== undefined && <small className="studio-outline-editor__invalid" role="alert">{msg("authoring.outline.pages.invalid")}</small>}</td>
            {showKind && <td>{isLeafAt(outline, index) && !isMatrixAt(outline, index) && <select className="studio-outline-editor__kind" value={item.content_kind ?? "business"}
              aria-label={msg("authoring.outline.item.kind", { title: name })} onChange={(event) => change(setKind(outline, index, event.target.value))}>
              {["common", "business"].map((kind) => <option key={kind} value={kind}>{msg(`authoring.outline.kind.${kind}`)}</option>)}</select>}</td>}
            <td><span className={`studio-badge studio-outline-editor__source studio-outline-editor__source--${SOURCES.has(item.source) ? item.source : "user"}`}>{label}</span></td>
            <td className="studio-outline-editor__actions">
              {button(item, "up", msg("authoring.outline.item.up", { title: name }), "chevron_down", moveItem(outline, index, -1) === outline, () => act(index, "up", moveItem(outline, index, -1)), "up")}
              {button(item, "down", msg("authoring.outline.item.down", { title: name }), "chevron_down", moveItem(outline, index, 1) === outline, () => act(index, "down", moveItem(outline, index, 1)))}
              {button(item, "outdent", msg("authoring.outline.item.outdent", { title: name }), "chevron_right", outdent(outline, index) === outline, () => act(index, "outdent", outdent(outline, index)), "left")}
              {button(item, "indent", msg("authoring.outline.item.indent", { title: name }), "chevron_right", indent(outline, index) === outline, () => act(index, "indent", indent(outline, index)))}
              {button(item, "add", msg("authoring.outline.item.add", { title: name }), "add", full, () => change(addAfter(outline, index, msg("authoring.outline.new"))))}
              {button(item, "delete", msg("authoring.outline.item.delete", { title: name }), "delete", removeItem(outline, index) === outline, () => act(index, "delete", removeItem(outline, index)))}
            </td>
          </tr>;
        })}</tbody>
      </table>
    </div>
  </section>;
}
