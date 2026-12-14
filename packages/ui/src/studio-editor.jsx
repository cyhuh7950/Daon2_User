"use client";

import { useState } from "react";
import { StudioIcon } from "./studio-icon.js";
import { msg } from "./studio-messages.ko.js";

// 산출물 편집기(S2-11): 보고서·슬라이드·플래시카드·퀴즈의 본문을 고쳐 새 리비전으로 저장한다.
// 근거 번호(refs)는 그대로 유지되고, 서버가 구조와 근거 라벨을 다시 정리한다. 서버 상한: 보고서 문장 5000자, 카드 앞면 300·뒷면 800자 등.

export const EDITABLE_TYPES = ["report", "slides", "flashcards", "quiz"];

const lines = (value) => String(value ?? "").split("\n").map((line) => line.trim()).filter(Boolean);
const update = (list, index, patch) => list.map((item, i) => (i === index ? { ...item, ...patch } : item));
const remove = (list, index) => list.filter((_, i) => i !== index);

function ReportEditor({ body, onChange }) {
  const sections = body.sections ?? [];
  const setSection = (si, patch) => onChange({ ...body, sections: update(sections, si, patch) });
  const setBlock = (si, bi, patch) => setSection(si, { blocks: update(sections[si].blocks, bi, patch) });
  return <div>
    <label>{msg("editor.report.title")}<input aria-label={msg("editor.report.title.label")} value={body.title ?? ""} maxLength={200} onChange={(event) => onChange({ ...body, title: event.target.value })} style={{ width: "100%" }} /></label>
    <label>{msg("editor.report.summary")}<textarea aria-label={msg("editor.report.summary.label")} rows={3} value={body.summary ?? ""} maxLength={2000} onChange={(event) => onChange({ ...body, summary: event.target.value })} style={{ width: "100%" }} /></label>
    {sections.map((section, si) => <fieldset key={si} style={{ border: "1px solid var(--studio-border, #8883)", margin: "8px 0", padding: 8 }}>
      <legend>{msg("editor.report.section", { n: si + 1 })}</legend>
      <input aria-label={msg("editor.report.section.title", { n: si + 1 })} value={section.heading ?? ""} maxLength={160} onChange={(event) => setSection(si, { heading: event.target.value })} style={{ width: "100%" }} />
      {section.blocks.map((block, bi) => <div key={bi}>
        {block.type === "paragraph" && <textarea aria-label={msg("editor.report.paragraph", { n: si + 1, b: bi + 1 })} rows={4} value={block.text ?? ""} maxLength={5000}
          onChange={(event) => setBlock(si, bi, { text: event.target.value })} style={{ width: "100%" }} />}
        {block.type === "bullets" && <textarea aria-label={msg("editor.report.bullets", { n: si + 1, b: bi + 1 })} rows={Math.max(3, (block.items ?? []).length + 1)} value={(block.items ?? []).join("\n")}
          onChange={(event) => setBlock(si, bi, { items: lines(event.target.value) })} style={{ width: "100%" }} />}
        {block.type === "table" && <p><small>{msg("editor.report.table_locked")}</small></p>}
        <button type="button" className="studio-icon-button" aria-label={msg("editor.report.block.delete", { n: si + 1, b: bi + 1 })} onClick={() => setSection(si, { blocks: remove(section.blocks, bi) })}><StudioIcon name="delete" size={16} /></button>
      </div>)}
      <button type="button" className="studio-btn" onClick={() => setSection(si, { blocks: [...section.blocks, { type: "paragraph", text: "", refs: [] }] })}>{msg("editor.report.paragraph.add")}</button>
      <button type="button" className="studio-icon-button" aria-label={msg("editor.report.section.delete", { n: si + 1 })} disabled={sections.length <= 1} onClick={() => onChange({ ...body, sections: remove(sections, si) })}><StudioIcon name="delete" size={16} /></button>
    </fieldset>)}
  </div>;
}

// v2 슬라이드 편집(디자인 1단계): 헤드라인·항목(제목·설명·수치)·노트. 구성(visual)은 목록에서만 고른다(요구사항 대응표 없음).
const SLIDE_VISUALS = ["cover", "section", "text", "cards", "grid", "steps", "timeline", "kpi", "compare", "table", "chart"];
// 도식 7종과 그릴 수 있는 항목 수(서버 studio_slide_plan.DIAGRAM_ITEMS와 같다). 수가 맞지 않으면 서버가 카드 등으로 바꾸므로 고를 수 없게 한다.
const DIAGRAM_ITEMS = { cycle: [3, 6], funnel: [3, 5], pyramid: [3, 5], hierarchy: [3, 6], hub: [3, 6], matrix: [4, 4], before_after: [2, 2] };
const CENTER_MAX = 8;
const AXIS_MAX = 12;
const VISUAL_CHOICES = [...SLIDE_VISUALS, ...Object.keys(DIAGRAM_ITEMS)];

function DesignedSlidesEditor({ body, onChange }) {
  const slides = body.slides ?? [];
  const set = (index, patch) => onChange({ ...body, slides: update(slides, index, patch) });
  const setItem = (index, itemIndex, patch) => set(index, { items: update(slides[index].items ?? [], itemIndex, patch) });
  return <div>{slides.map((slide, index) => {
    const n = index + 1;
    const items = slide.items ?? [];
    return <fieldset key={index} style={{ border: "1px solid var(--studio-border, #8883)", margin: "8px 0", padding: 8 }}>
      <legend>{msg("editor.slides.legend", { n })}</legend>
      <input aria-label={msg("editor.slides.headline", { n })} value={slide.headline ?? ""} maxLength={160} onChange={(event) => set(index, { headline: event.target.value })} style={{ width: "100%" }} />
      <select aria-label={msg("editor.slides.visual", { n })} value={VISUAL_CHOICES.includes(slide.visual) ? slide.visual : "cards"} onChange={(event) => set(index, { visual: event.target.value })}>
        {VISUAL_CHOICES.map((visual) => {
          const [low, high] = DIAGRAM_ITEMS[visual] ?? [0, Infinity];
          const fits = items.length >= low && items.length <= high;
          return <option key={visual} value={visual} disabled={!fits}>{msg(`editor.slides.visual.${visual}`)}{fits ? "" : msg("editor.slides.visual.needs", { count: low === high ? low : `${low}~${high}` })}</option>;
        })}
      </select>
      {(slide.visual === "cycle" || slide.visual === "hub") && <input aria-label={msg("editor.slides.center", { n })} placeholder={msg(slide.visual === "hub" ? "editor.slides.center.required" : "editor.slides.center.short")} value={slide.center ?? ""} maxLength={CENTER_MAX} onChange={(event) => set(index, { center: event.target.value })} />}
      {slide.visual === "matrix" && [0, 1].map((axis) => <input key={axis} aria-label={msg(`editor.slides.axis.${axis}`, { n })} placeholder={msg(`editor.slides.axis.${axis}.short`)} value={slide.axes?.[axis] ?? ""} maxLength={AXIS_MAX}
        onChange={(event) => set(index, { axes: [0, 1].map((i) => (i === axis ? event.target.value : slide.axes?.[i] ?? "")) })} />)}
      {slide.visual === "hub" && !slide.center?.trim() && <small role="status">{msg("editor.slides.center.blank")}</small>}
      {slide.visual === "matrix" && [0, 1].some((axis) => !slide.axes?.[axis]?.trim()) && <small role="status">{msg("editor.slides.axis.blank")}</small>}
      {items.map((item, itemIndex) => {
        const m = itemIndex + 1;
        return <div key={itemIndex} className="studio-row">
          <input aria-label={msg("editor.slides.item_title", { n, m })} value={item.title ?? ""} maxLength={120} onChange={(event) => setItem(index, itemIndex, { title: event.target.value })} />
          <input aria-label={msg("editor.slides.item_text", { n, m })} value={item.text ?? ""} maxLength={600} onChange={(event) => setItem(index, itemIndex, { text: event.target.value })} style={{ flex: 1 }} />
          <input aria-label={msg("editor.slides.item_value", { n, m })} value={item.value ?? ""} maxLength={40} onChange={(event) => setItem(index, itemIndex, { value: event.target.value || null })} style={{ width: 96 }} />
          <button type="button" className="studio-icon-button" aria-label={msg("editor.slides.item_delete", { n, m })} onClick={() => set(index, { items: remove(items, itemIndex) })}><StudioIcon name="delete" size={16} /></button>
        </div>;
      })}
      <button type="button" className="studio-btn" disabled={items.length >= 12} onClick={() => set(index, { items: [...items, { title: "", text: "", value: null }] })}>{msg("editor.slides.item_add", { n })}</button>
      <textarea aria-label={msg("editor.slides.notes", { n })} rows={2} value={slide.notes ?? ""} maxLength={1500} onChange={(event) => set(index, { notes: event.target.value })} style={{ width: "100%" }} />
      <button type="button" className="studio-icon-button" aria-label={msg("editor.slides.delete", { n })} disabled={slides.length <= 1} onClick={() => onChange({ ...body, slides: remove(slides, index) })}><StudioIcon name="delete" size={16} /></button>
    </fieldset>;
  })}</div>;
}

function SlidesEditor({ body, onChange }) {
  if ((body.slides ?? []).some((slide) => slide && "headline" in slide)) return <DesignedSlidesEditor body={body} onChange={onChange} />;
  const slides = body.slides ?? [];
  const set = (index, patch) => onChange({ ...body, slides: update(slides, index, patch) });
  return <div>{slides.map((slide, index) => <fieldset key={index} style={{ border: "1px solid var(--studio-border, #8883)", margin: "8px 0", padding: 8 }}>
    <legend>{msg("editor.slides.legend", { n: index + 1 })}</legend>
    <input aria-label={msg("editor.slides.title", { n: index + 1 })} value={slide.title ?? ""} maxLength={160} onChange={(event) => set(index, { title: event.target.value })} style={{ width: "100%" }} />
    <textarea aria-label={msg("editor.slides.bullets", { n: index + 1 })} rows={4} value={(slide.bullets ?? []).join("\n")} onChange={(event) => set(index, { bullets: lines(event.target.value) })} style={{ width: "100%" }} />
    <textarea aria-label={msg("editor.slides.notes", { n: index + 1 })} rows={2} value={slide.notes ?? ""} maxLength={1500} onChange={(event) => set(index, { notes: event.target.value })} style={{ width: "100%" }} />
    <button type="button" className="studio-icon-button" aria-label={msg("editor.slides.delete", { n: index + 1 })} disabled={slides.length <= 1} onClick={() => onChange({ ...body, slides: remove(slides, index) })}><StudioIcon name="delete" size={16} /></button>
  </fieldset>)}</div>;
}

function FlashcardsEditor({ body, onChange }) {
  const cards = body.cards ?? [];
  const set = (index, patch) => onChange({ ...body, cards: update(cards, index, patch) });
  return <div>{cards.map((card, index) => <fieldset key={index} style={{ border: "1px solid var(--studio-border, #8883)", margin: "8px 0", padding: 8 }}>
    <legend>{msg("editor.cards.legend", { n: index + 1 })}</legend>
    <input aria-label={msg("editor.cards.front", { n: index + 1 })} value={card.front ?? ""} maxLength={300} onChange={(event) => set(index, { front: event.target.value })} style={{ width: "100%" }} />
    <textarea aria-label={msg("editor.cards.back", { n: index + 1 })} rows={3} value={card.back ?? ""} maxLength={800} onChange={(event) => set(index, { back: event.target.value })} style={{ width: "100%" }} />
    <button type="button" className="studio-icon-button" aria-label={msg("editor.cards.delete", { n: index + 1 })} disabled={cards.length <= 1} onClick={() => onChange({ ...body, cards: remove(cards, index) })}><StudioIcon name="delete" size={16} /></button>
  </fieldset>)}
  <button type="button" className="studio-btn" onClick={() => onChange({ ...body, cards: [...cards, { front: "", back: "", refs: [] }] })}>{msg("editor.cards.add")}</button></div>;
}

function QuizEditor({ body, onChange }) {
  const questions = body.questions ?? [];
  const set = (index, patch) => onChange({ ...body, questions: update(questions, index, patch) });
  return <div>{questions.map((q, index) => <fieldset key={index} style={{ border: "1px solid var(--studio-border, #8883)", margin: "8px 0", padding: 8 }}>
    <legend>{msg("editor.quiz.legend", { n: index + 1 })}</legend>
    <input aria-label={msg("editor.quiz.question", { n: index + 1 })} value={q.q ?? ""} maxLength={500} onChange={(event) => set(index, { q: event.target.value })} style={{ width: "100%" }} />
    {(q.options ?? []).map((option, oi) => <label key={oi} style={{ display: "flex", gap: 6 }}>
      <input type="radio" name={`answer-${index}`} aria-label={msg("editor.quiz.answer", { n: index + 1, o: oi + 1 })} checked={q.answer_index === oi} onChange={() => set(index, { answer_index: oi })} />
      <input aria-label={msg("editor.quiz.option", { n: index + 1, o: oi + 1 })} value={option} maxLength={300} onChange={(event) => set(index, { options: q.options.map((o, i) => (i === oi ? event.target.value : o)) })} style={{ flex: 1 }} /></label>)}
    <textarea aria-label={msg("editor.quiz.explanation", { n: index + 1 })} rows={2} value={q.explanation ?? ""} maxLength={1000} onChange={(event) => set(index, { explanation: event.target.value })} style={{ width: "100%" }} />
    <button type="button" className="studio-icon-button" aria-label={msg("editor.quiz.delete", { n: index + 1 })} disabled={questions.length <= 1} onClick={() => onChange({ ...body, questions: remove(questions, index) })}><StudioIcon name="delete" size={16} /></button>
  </fieldset>)}</div>;
}

const EDITORS = { report: ReportEditor, slides: SlidesEditor, flashcards: FlashcardsEditor, quiz: QuizEditor };

/** output: getOutput 결과(revision.content.body 포함). onSave(content): 저장 약속을 돌려주는 함수. */
export function StudioEditor({ output, onSave, onCancel }) {
  const [body, setBody] = useState(() => JSON.parse(JSON.stringify(output.revision?.content?.body ?? {})));
  const [state, setState] = useState({ saving: false, error: null });
  const Editor = EDITORS[output.type_id];
  if (!Editor) return <p>{msg("editor.unsupported")}</p>;
  const save = async () => {
    setState({ saving: true, error: null });
    try { await onSave({ ...output.revision.content, body }); } catch (error) { setState({ saving: false, error: error?.code ?? "STUDIO_REQUEST_FAILED" }); }
  };
  return <div className="studio-editor" role="form" aria-label={msg("editor.form")}>
    <Editor body={body} onChange={setBody} />
    {state.error && <p role="alert" className="studio-alert">{msg("editor.error", { code: state.error })}</p>}
    <div className="studio-row">
      <button type="button" className="studio-btn studio-btn--primary" disabled={state.saving} onClick={save}>{msg("editor.save")}</button>
      <button type="button" className="studio-btn" disabled={state.saving} onClick={onCancel}>{msg("editor.cancel")}</button>
    </div>
  </div>;
}

export default StudioEditor;
