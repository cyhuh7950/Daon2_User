"use client";

import { StudioIcon } from "./studio-icon.js";
import { msg } from "./studio-messages.ko.js";
import { FORMAT_UNIT, OUTLINE_MAX_LEVEL, OUTLINE_PAGES_MAX, addAfter, allocateOutline, estimateFromAlloc, indent, isLeafAt, moveItem,
  outdent, outlineTotals, removeItem, renameItem, setPages } from "./authoring-outline.js";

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
  return { format, alloc: computed.alloc, pages: previewPages(outline, computed.alloc), totals, estimate, raised,
    defaultTarget: allocateOutline(outline, null, format, { ...meta, page_limit: null }).target };
}

/** 확인 단계 목차 편집 칸. 표(단계 들여쓰기 제목·쪽수·출처·바꾸기 버튼)는 칸 안에서 스크롤한다. */
export function OutlineEditor({ outline, meta, fmt, target, onChange, onTarget, serverEstimate = null, pristine = false }) {
  const parsed = parseTarget(target, OUTLINE_PAGES_MAX);
  const preview = outlinePreview({ outline, meta, fmt, target: parsed ?? null, serverEstimate, pristine });
  const unit = FORMAT_UNIT[preview.format];
  const change = (next) => { if (next !== outline) onChange(withRowIds(next)); };
  const nameOf = (item, index) => item.title.trim() || msg("authoring.outline.item.nth", { n: index + 1 });
  const warnings = (meta?.warnings ?? []).filter((code) => WARNINGS.has(code));
  const typePages = (index, value) => {
    const text = String(value ?? "").trim();
    if (text === "") change(setPages(outline, index, null));
    else if (/^[0-9]{1,3}$/u.test(text) && Number(text) >= 1 && Number(text) <= OUTLINE_PAGES_MAX) change(setPages(outline, index, Number(text)));
  };
  const button = (label, icon, disabled, onClick, rotate) => <button type="button" className="studio-icon-button studio-outline-editor__action" aria-label={label} title={label}
    disabled={disabled} onClick={onClick}><StudioIcon name={icon} size={16} className={rotate ? `studio-outline-editor__icon--${rotate}` : ""} /></button>;
  return <section className="studio-outline-editor" aria-label={msg("authoring.outline.editor")}>
    <h3>{msg("authoring.outline.editor")}</h3>
    {warnings.map((code) => <p key={code} role="status" className="studio-outline-editor__note">{msg(`authoring.outline.warning.${code}`)}</p>)}
    <div className="studio-outline-editor__summary">
      <strong>{msg("authoring.outline.totals", { sum: preview.totals.sum, target: preview.totals.target, unit })}</strong>
      <label className="studio-outline-editor__target">{msg("authoring.outline.target", { unit })}{" "}
        <input type="number" className="studio-pages-input" min="1" max={String(OUTLINE_PAGES_MAX)} step="1" inputMode="numeric" value={target}
          placeholder={String(preview.defaultTarget)} aria-label={msg("authoring.outline.target", { unit })} aria-invalid={parsed === undefined ? "true" : "false"}
          onChange={(event) => onTarget(event.target.value)} /></label>
    </div>
    <p className="studio-outline-editor__note"><small>{msg(`authoring.outline.totals.help.${preview.format}`)} {msg("authoring.outline.editor.help")}</small></p>
    {parsed === undefined && <p className="studio-alert" role="alert">{msg("authoring.outline.target.invalid")}</p>}
    {parsed !== undefined && preview.raised && <p role="status" className="studio-outline-editor__note">{msg("authoring.outline.raised", { target: preview.totals.target, unit })}</p>}
    <p role="status" className="studio-outline-editor__estimate">{msg(`authoring.outline.estimate.${preview.format}`, preview.estimate)}</p>
    {outline.some((item) => !item.title.trim()) && <p className="studio-alert" role="alert">{msg("authoring.outline.title_required")}</p>}
    <div className="studio-outline-editor__scroll">
      <table className="studio-table studio-outline-editor__table">
        <thead><tr><th>{msg("authoring.outline.col.title")}</th><th>{msg("authoring.outline.col.pages")}</th><th>{msg("authoring.outline.col.source")}</th>
          <th><span className="sr-only">{msg("authoring.outline.col.actions")}</span></th></tr></thead>
        <tbody>{outline.map((item, index) => {
          const name = nameOf(item, index);
          const label = sourceLabel(item.source);
          return <tr key={item[ROW_ID] ?? item.key ?? index} data-outline-row="" data-level={String(item.level)} data-title={item.title} data-source-label={label}>
            <td className={`studio-outline-editor__title studio-outline-editor__title--l${Math.min(Math.max(item.level, 1), OUTLINE_MAX_LEVEL)}`}>
              <input value={item.title} maxLength={120} aria-label={msg("authoring.outline.item.name", { title: name })} onChange={(event) => change(renameItem(outline, index, event.target.value))} /></td>
            <td><input type="number" className="studio-outline-editor__pages" min="1" max={String(OUTLINE_PAGES_MAX)} step="1" inputMode="numeric"
              value={item.pages == null ? "" : String(item.pages)} placeholder={preview.pages[index] == null ? "" : String(preview.pages[index])}
              aria-label={msg("authoring.outline.item.pages", { title: name })} onChange={(event) => typePages(index, event.target.value)} /></td>
            <td><span className={`studio-badge studio-outline-editor__source studio-outline-editor__source--${SOURCES.has(item.source) ? item.source : "user"}`}>{label}</span></td>
            <td className="studio-outline-editor__actions">
              {button(msg("authoring.outline.item.up", { title: name }), "chevron_down", moveItem(outline, index, -1) === outline, () => change(moveItem(outline, index, -1)), "up")}
              {button(msg("authoring.outline.item.down", { title: name }), "chevron_down", moveItem(outline, index, 1) === outline, () => change(moveItem(outline, index, 1)))}
              {button(msg("authoring.outline.item.outdent", { title: name }), "chevron_right", outdent(outline, index) === outline, () => change(outdent(outline, index)), "left")}
              {button(msg("authoring.outline.item.indent", { title: name }), "chevron_right", indent(outline, index) === outline, () => change(indent(outline, index)))}
              {button(msg("authoring.outline.item.add", { title: name }), "add", false, () => change(addAfter(outline, index, msg("authoring.outline.new"))))}
              {button(msg("authoring.outline.item.delete", { title: name }), "delete", removeItem(outline, index) === outline, () => change(removeItem(outline, index)))}
            </td>
          </tr>;
        })}</tbody>
      </table>
    </div>
  </section>;
}
