import assert from "node:assert/strict";
import test from "node:test";

import { DOCX_CHARS_PER_PAGE, ESTIMATE_SECONDS, addAfter, allocateOutline, estimateOutline, indent, mergeHiddenMatrix, moveItem, outdent, outlineForFormat, outlineTotals, removeItem, renameItem, setKind, setPages } from "../../packages/ui/src/authoring-outline.js";

const NONE = { cover: false, toc: false, divider: false };
const META = { origin: "rfp", page_limit: null, excludes: NONE, rfp_outline: [], warnings: [], next_key: 10, requirements_for: null };
let counter = 0;
const outline = (rows) => rows.map(([level, title, pages = null]) => ({ key: `o${++counter}`, level, title, pages, source: "rfp" }));
const titles = (items) => items.map((item) => `${item.level}:${item.title}`);

test("moveItem 하위째", () => {
  const items = outline([[1, "가"], [2, "가1"], [2, "가2"], [1, "나"], [2, "나1"]]);
  assert.deepEqual(titles(moveItem(items, 3, -1)), ["1:나", "2:나1", "1:가", "2:가1", "2:가2"]);
  assert.deepEqual(titles(moveItem(items, 0, 1)), ["1:나", "2:나1", "1:가", "2:가1", "2:가2"]);
  assert.deepEqual(titles(moveItem(items, 2, -1)), ["1:가", "2:가2", "2:가1", "1:나", "2:나1"]);
  // 같은 부모 안에서만 움직인다(첫 하위는 위로 못 감, 마지막 하위는 아래로 못 감).
  assert.equal(moveItem(items, 1, -1), items);
  assert.equal(moveItem(items, 2, 1), items);
  assert.equal(moveItem(items, 0, -1), items);
});

test("indent 한도", () => {
  const items = outline([[1, "가"], [2, "가1"], [3, "가1a"], [1, "나"], [2, "나1"]]);
  assert.equal(indent(items, 0), items, "첫 항목은 들여쓸 수 없다");
  assert.equal(indent(items, 1), items, "앞 항목보다 2단계 깊어지지 않는다");
  assert.equal(indent(items, 2), items, "3단계보다 깊어지지 않는다");
  // 하위째 들여쓴다. 하위가 3단계를 넘으면 못 한다.
  assert.deepEqual(titles(indent(items, 3)), ["1:가", "2:가1", "3:가1a", "2:나", "3:나1"]);
  const deep = outline([[1, "가"], [1, "나"], [2, "나1"], [3, "나1a"]]);
  assert.equal(indent(deep, 1), deep);
  assert.deepEqual(titles(outdent(items, 2)), ["1:가", "2:가1", "2:가1a", "1:나", "2:나1"]);
  assert.deepEqual(titles(outdent(items, 1)), ["1:가", "1:가1", "2:가1a", "1:나", "2:나1"]);
  assert.equal(outdent(items, 0), items, "1단계는 내어쓸 수 없다");
});

test("removeItem 하위째", () => {
  const items = outline([[1, "가"], [2, "가1"], [3, "가1a"], [2, "가2"], [1, "나"]]);
  assert.deepEqual(titles(removeItem(items, 1)), ["1:가", "2:가2", "1:나"]);
  assert.deepEqual(titles(removeItem(items, 0)), ["1:나"]);
  const one = outline([[1, "하나"], [2, "아래"]]);
  assert.equal(removeItem(one, 0), one, "목차가 비지 않게 한다");
});

test("addAfter·renameItem·setPages", () => {
  const items = outline([[1, "가"], [2, "가1"], [1, "나"]]);
  const added = addAfter(items, 0, "새 항목");
  assert.deepEqual(titles(added), ["1:가", "2:가1", "1:새 항목", "1:나"]);
  assert.deepEqual(added[2], { level: 1, title: "새 항목", pages: null, source: "user" });
  assert.equal("key" in added[2], false);
  assert.equal(renameItem(items, 2, "다른 이름")[2].title, "다른 이름");
  assert.equal(setPages(items, 1, 5)[1].pages, 5);
  assert.equal(setPages(items, 1, null)[1].pages, null);
  assert.equal(items[1].pages, null, "원본은 바꾸지 않는다");
});

test("outlineTotals 고정 쪽 포함", () => {
  // 고정: PPT 표지 1 + 목차 1 + 장 구분 2 = 4. 정한 쪽 5 + 3.
  const items = outline([[1, "가"], [2, "가1", 5], [2, "가2"], [1, "나", 3]]);
  assert.deepEqual(outlineTotals(items, 30, "pptx", META), { sum: 4 + 8, target: 30, unit: "장", fixed: 4 });
  // 워드: 표지 1 + 목차 1. 목표가 없으면 RFP 쪽수 제한.
  assert.deepEqual(outlineTotals(items, null, "docx", { ...META, page_limit: 20 }), { sum: 2 + 8, target: 20, unit: "쪽", fixed: 2 });
  // 정한 합이 목표보다 크면 목표를 고정 + 정한 합(+ 남은 잎 최소 1)으로 올린다.
  assert.equal(outlineTotals(items, 5, "pptx", META).target, 4 + 8 + 1);
  // 제외 규정이 있는 고정 쪽은 세지 않는다.
  assert.equal(outlineTotals(items, 30, "pptx", { ...META, excludes: { cover: true, toc: true, divider: false } }).fixed, 2);
});

test("estimateOutline 서버 예와 같음", () => {
  // 작업 1 test_estimate_ppt_and_docx: 장 > 가(4) · 나(4)
  const items = outline([[1, "장"], [2, "가", 4], [2, "나", 4]]);
  // 호출 종류별 가중치: 기획 40초 × 2 + 묶음 20초 × 4 = 160초 → 3분
  assert.deepEqual(estimateOutline(items, null, "pptx", META), { pages: 8 + 1 + 1 + 1, calls: 10, minutes: 3 });
  // 워드 4쪽 = 4,000자(쪽당 1,000자) → 잎마다 2부분, 단위 40초 × 4 = 160초 → 3분
  assert.deepEqual(estimateOutline(items, null, "docx", META), { pages: 8 + 2, calls: 8, minutes: 3 });
  assert.deepEqual(ESTIMATE_SECONDS, { plan: 40, slideBatch: 20, docxUnit: 40 }, "서버 outline_pages와 같은 값");
  assert.equal(DOCX_CHARS_PER_PAGE, 1000, "서버 outline_pages.DOCX_CHARS_PER_PAGE와 같은 값");
  // 실서버 재시험 목차(잎 7개 · 장표 23장, 고정 5장): 실측 1차 약 10분·2차 약 5분 사이 → 8분(서버 시험과 같은 예)
  const retest = outline([[1, "사업 이해"], [2, "가", 3], [2, "나", 2], [1, "수행 방안"], [2, "다", 4], [2, "라", 4], [2, "마", 4],
    [1, "사업 관리"], [2, "바", 3], [2, "사", 3]]);
  assert.equal(estimateOutline(retest, null, "pptx", META).minutes, 8);
});

test("allocateOutline 서버 allocate 예와 같음", () => {
  counter = 0;
  const items = outline([[1, "A", 5], [1, "B"], [1, "C"]]);
  const meta = { ...META, rfp_outline: [{ key: "r2", level: 1, title: "B", pages: null, score: 30 }, { key: "r3", level: 1, title: "C", pages: null, score: 10 }] };
  const scored = items.map((item, index) => (index ? { ...item, rfp_ref: `r${index + 1}` } : item));
  assert.deepEqual(allocateOutline(scored, 20, "pptx", meta), { alloc: { o1: 5, o2: 8, o3: 2 }, target: 20 });
  const plain = outline([[1, "A"], [1, "B"]]);
  assert.deepEqual(allocateOutline(plain, 3, "pptx", META), { alloc: { o4: 1, o5: 1 }, target: 1 + 1 + 2 + 2 });
  assert.deepEqual(allocateOutline(plain, null, "docx", META), { alloc: { o4: 2, o5: 2 }, target: 2 + 4 });
});

test("요구가 많은 항목으로 장을 옮기는 값이 서버 session_allocate 예와 같음", () => {
  counter = 0;
  const items = outline([[1, "A"], [1, "B"], [1, "C", 4], [1, "D"]]);
  const meta = { ...META, requirement_counts: { o1: 20, o2: 0, o3: 30, o4: 6 } };
  assert.deepEqual(allocateOutline(items, 19, "pptx", META), { alloc: { o1: 3, o2: 3, o3: 4, o4: 3 }, target: 19 });
  assert.deepEqual(allocateOutline(items, 19, "pptx", meta), { alloc: { o1: 4, o2: 2, o3: 4, o4: 3 }, target: 19 });
  counter = 0;
  const wide = outline([[1, "A", 10], [1, "B"], [1, "C"]]);
  assert.deepEqual(allocateOutline(wide, 35, "pptx", { ...META, requirement_counts: { o3: 150 } }).alloc, { o1: 10, o2: 5, o3: 15 });
  assert.deepEqual(allocateOutline(items, 19, "docx", meta), allocateOutline(items, 19, "docx", META));
});

test("요구사항 대응표는 장 구분 쪽이 없고 워드에는 없다", () => {
  const items = [{ key: "o90", level: 1, title: "요구사항 대응표", pages: 2, source: "default", fill: "matrix" }, ...outline([[1, "가"], [2, "가1", 3]])];
  // 표지 1 + 목차 1 + 장 구분 1(서버 fixed_pages와 같은 값) + 본문 5
  assert.equal(outlineTotals(items, null, "pptx", META).fixed, 3);
  assert.equal(outlineTotals(items, null, "pptx", META).target, 8);
  assert.deepEqual(titles(outlineForFormat(items, "docx")), ["1:가", "2:가1"]);
  assert.equal(outlineForFormat(items, "pptx"), items);
});

test("공통·업무를 바꾸고 새 항목은 앞 항목을 따른다", () => {
  const items = setKind(outline([[1, "가"], [1, "나"]]), 0, "common");
  assert.equal(items[0].content_kind, "common");
  assert.equal(items[1].content_kind, undefined);
  assert.equal(addAfter(items, 0, "새")[1].content_kind, "common");
});

test("워드에서 목차를 고쳐도 감춘 요구사항 대응표는 남는다", () => {
  const items = [{ level: 1, title: "대응표", fill: "matrix" }, { level: 1, title: "가" }];
  const edited = renameItem(outlineForFormat(items, "docx"), 0, "나");
  assert.deepEqual(mergeHiddenMatrix(items, edited, "docx").map((item) => item.title), ["대응표", "나"]);
  assert.equal(mergeHiddenMatrix(items, edited, "pptx"), edited);
});
