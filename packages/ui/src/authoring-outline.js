// 확인 단계 목차 편집 칸의 순수 함수(WO-N12 작업 11). 목차를 바꾸는 함수는 새 배열을 돌려주고, 바꿀 수 없으면 받은 배열을 그대로 돌려준다.
// 쪽수 나누기·예상은 서버 authoring/outline_pages.py의 allocate·estimate와 같은 식이다(시험 값 공유).

import { msg } from "./studio-messages.ko.js";

export const OUTLINE_MAX_LEVEL = 3;
export const OUTLINE_PAGES_MAX = 300;
export const OUTLINE_MAX_ITEMS = 400;
export const FORMAT_UNIT = { pptx: msg("authoring.outline.unit.pptx"), docx: msg("authoring.outline.unit.docx") };
const AGENDA_PER_SLIDE = 8;
const TOC_LINES_PER_PAGE = 40;
const DEFAULT_LEAF_PAGES = { pptx: 3, docx: 2 };
const SLIDE_BATCH = 3;
const REQUIREMENTS_PER_SLIDE = 6; // 서버 outline_pages.py와 같은 값
// 예상 시간: 호출 종류별 가중치(초) — 장표 기획(잎마다), 장표 3장 묶음, 워드 단위. 서버 outline_pages의 PLAN_SECONDS 등과 같은 값.
export const ESTIMATE_SECONDS = Object.freeze({ plan: 40, slideBatch: 20, docxUnit: 40 });
// 워드 목차 세션 1쪽 = 본문 1,000자(서버 outline_pages.DOCX_CHARS_PER_PAGE와 같은 값).
export const DOCX_CHARS_PER_PAGE = 1000;
const MAX_UNIT_CHARS = 2400;
const MAX_PARTS = 99;
const NO_EXCLUDES = { cover: false, toc: false, divider: false };
const EPSILON = 1e-9;

const fmtOf = (fmt) => (fmt === "docx" ? "docx" : "pptx");

/** index 항목과 그 하위가 차지하는 끝 위치(끝은 포함하지 않음). */
function blockEnd(outline, index) {
  const level = outline[index].level;
  let end = index + 1;
  while (end < outline.length && outline[end].level > level) end += 1;
  return end;
}

export const isLeafAt = (outline, index) => index + 1 >= outline.length || outline[index + 1].level <= outline[index].level;

/** 하위째 같은 부모 안의 앞·뒤 항목과 자리를 바꾼다(delta -1 위, +1 아래). */
export function moveItem(outline, index, delta) {
  if (!outline[index] || (delta !== -1 && delta !== 1)) return outline;
  const level = outline[index].level;
  const end = blockEnd(outline, index);
  if (delta === -1) {
    let start = index - 1;
    while (start >= 0 && outline[start].level > level) start -= 1;
    if (start < 0 || outline[start].level !== level) return outline;
    return [...outline.slice(0, start), ...outline.slice(index, end), ...outline.slice(start, index), ...outline.slice(end)];
  }
  if (end >= outline.length || outline[end].level !== level) return outline;
  const nextEnd = blockEnd(outline, end);
  return [...outline.slice(0, index), ...outline.slice(end, nextEnd), ...outline.slice(index, end), ...outline.slice(nextEnd)];
}

function shiftBlock(outline, index, delta) {
  const end = blockEnd(outline, index);
  return outline.map((item, position) => (position >= index && position < end ? { ...item, level: item.level + delta } : item));
}

/** 하위째 한 단계 들여쓴다. 첫 항목, 앞 항목보다 2단계 깊어지는 경우, 3단계를 넘는 경우는 그대로. */
export function indent(outline, index) {
  if (!outline[index] || index === 0) return outline;
  if (outline[index].level + 1 > outline[index - 1].level + 1) return outline;
  const end = blockEnd(outline, index);
  if (outline.slice(index, end).some((item) => item.level + 1 > OUTLINE_MAX_LEVEL)) return outline;
  return shiftBlock(outline, index, 1);
}

/** 하위째 한 단계 내어쓴다. 1단계는 그대로. */
export function outdent(outline, index) {
  if (!outline[index] || outline[index].level <= 1) return outline;
  return shiftBlock(outline, index, -1);
}

/** 서버가 채우는 요구사항 대응표(하위 없는 1단계). 장 구분 쪽이 없다. */
export const isMatrixAt = (outline, index) => outline[index]?.fill === "matrix" && outline[index].level === 1 && isLeafAt(outline, index);

/** 그 형식에서 쓰는 목차. 요구사항 대응표는 PPT에만 있다(서버 outline.for_format과 같다). */
export function outlineForFormat(outline, fmt) {
  if (fmt !== "docx") return outline;
  const rows = outline.filter((item) => item.fill !== "matrix");
  return rows.length ? rows : outline;
}

/** 그 형식에서 보인 목차를 고친 결과를 저장할 목차. 워드에서 고칠 때 감춘 대응표는 제자리에 남긴다(PPT로 돌아오면 다시 보인다). */
export function mergeHiddenMatrix(before, after, fmt) {
  if (fmt !== "docx" || outlineForFormat(before, fmt) === before) return after;
  const at = before.findIndex((item) => item.fill === "matrix");
  if (at < 0) return after;
  return [...after.slice(0, at), ...before.filter((item) => item.fill === "matrix"), ...after.slice(at)];
}

/** 잎의 공통 내용/업무 내용. */
export function setKind(outline, index, kind) {
  if (!outline[index]) return outline;
  return outline.map((item, position) => (position === index ? { ...item, content_kind: kind } : item));
}

/** index 항목(하위 포함) 바로 뒤에 같은 단계 새 항목을 넣는다. key가 없고 출처는 작성자(user). */
export function addAfter(outline, index, title = msg("authoring.outline.new")) {
  if (!outline[index]) return outline;
  const end = blockEnd(outline, index);
  return [...outline.slice(0, end), { level: outline[index].level, title, pages: null, source: "user", ...(outline[index].content_kind ? { content_kind: outline[index].content_kind } : {}) }, ...outline.slice(end)];
}

/** 하위째 지운다. 목차가 비게 되면 그대로. */
export function removeItem(outline, index) {
  if (!outline[index]) return outline;
  const end = blockEnd(outline, index);
  if (index === 0 && end >= outline.length) return outline;
  return [...outline.slice(0, index), ...outline.slice(end)];
}

export function renameItem(outline, index, title) {
  if (!outline[index]) return outline;
  return outline.map((item, position) => (position === index ? { ...item, title } : item));
}

export function setPages(outline, index, pages) {
  if (!outline[index]) return outline;
  return outline.map((item, position) => (position === index ? { ...item, pages: pages ?? null } : item));
}

// ---- 쪽수 나누기(서버 outline_pages.py와 같은 식) ----

function splitInt(total, weights, minimum = 1) {
  const count = weights.length;
  if (count === 0) return [];
  if (total <= minimum * count) return Array(count).fill(minimum);
  let ratios = weights.map((weight) => (typeof weight === "number" && weight > 0 ? weight : 0));
  let whole = ratios.reduce((a, b) => a + b, 0);
  if (whole === 0) { ratios = Array(count).fill(1); whole = count; }
  const exact = ratios.map((ratio) => (total * ratio) / whole);
  const shares = exact.map((value) => Math.floor(value + EPSILON));
  const order = [...Array(count).keys()].sort((a, b) => {
    const diff = (exact[b] - shares[b]) - (exact[a] - shares[a]);
    return Math.abs(diff) > EPSILON ? diff : a - b;
  });
  const left = total - shares.reduce((a, b) => a + b, 0);
  for (const index of order.slice(0, Math.max(0, left))) shares[index] += 1;
  for (let index = 0; index < count; index += 1) {
    while (shares[index] < minimum) {
      let donor = -1;
      for (let i = 0; i < count; i += 1) if (shares[i] > minimum && (donor < 0 || shares[i] >= shares[donor])) donor = i;
      shares[donor] -= 1;
      shares[index] += 1;
    }
  }
  return shares;
}

export function fixedPages(outline, fmt, excludes = NO_EXCLUDES) {
  const chapters = outline.filter((item, index) => item.level === 1 && !isMatrixAt(outline, index)).length;
  const found = fmtOf(fmt) === "pptx"
    ? { cover: 1, toc: Math.max(1, Math.ceil(chapters / AGENDA_PER_SLIDE)), divider: chapters }
    : { cover: 1, toc: Math.max(1, Math.ceil(outline.length / TOC_LINES_PER_PAGE)), divider: 0 };
  return Object.fromEntries(Object.entries(found).map(([name, count]) => [name, excludes?.[name] ? 0 : count]));
}

const sumValues = (object) => Object.values(object).reduce((a, b) => a + b, 0);
const leafKeys = (outline) => outline.filter((_, index) => isLeafAt(outline, index)).map((item) => item.key);

function ancestors(outline, key) {
  const stack = [];
  for (const item of outline) {
    while (stack.length && stack.at(-1).level >= item.level) stack.pop();
    if (item.key === key) return stack.slice();
    stack.push(item);
  }
  return [];
}

function subtreeLeaves(outline, index) {
  const keys = [];
  const end = blockEnd(outline, index);
  for (let position = index + 1; position < end; position += 1) if (isLeafAt(outline, position)) keys.push(outline[position].key);
  return keys;
}

const childrenHavePages = (outline, index) => outline.slice(index + 1, blockEnd(outline, index)).some((item) => item.pages != null);

function weights(outline, scores, keys) {
  const score = (key) => { const value = scores[key]; return typeof value === "number" && value > 0 ? value : 0; };
  const chains = Object.fromEntries(keys.map((key) => [key, ancestors(outline, key)]));
  const under = {};
  for (const chain of Object.values(chains)) for (const row of chain) under[row.key] = (under[row.key] ?? 0) + 1;
  const found = keys.map((key) => {
    let weight = score(key) || null;
    for (const row of [...chains[key]].reverse()) if (weight === null && score(row.key)) weight = score(row.key) / under[row.key];
    return weight;
  });
  const known = found.filter((weight) => weight !== null);
  if (!known.length) return keys.map(() => 0);
  const mean = known.reduce((a, b) => a + b, 0) / known.length;
  return found.map((weight) => (weight === null ? mean : weight));
}

function specified(outline, scores) {
  const fixed = {};
  const partial = [];
  outline.forEach((item, index) => {
    if (item.pages == null) return;
    if (isLeafAt(outline, index)) fixed[item.key] = item.pages;
    else if (!childrenHavePages(outline, index)) {
      const keys = subtreeLeaves(outline, index);
      splitInt(item.pages, weights(outline, scores, keys), 1).forEach((share, i) => { fixed[keys[i]] = share; });
    } else partial.push(index);
  });
  for (const index of [...partial].sort((a, b) => outline[b].level - outline[a].level)) {
    const mine = subtreeLeaves(outline, index);
    const free = mine.filter((key) => !(key in fixed));
    if (free.length) {
      const budget = outline[index].pages - mine.reduce((total, key) => total + (fixed[key] ?? 0), 0);
      splitInt(Math.max(budget, free.length), weights(outline, scores, free), 1).forEach((share, i) => { fixed[free[i]] = share; });
    }
  }
  return fixed;
}

/** 화면 목차에는 key 없는 새 항목이 있을 수 있어 계산용 임시 key를 붙인다(돌려주는 alloc의 key도 같은 것). */
const keyed = (outline) => outline.map((item, index) => (item.key ? item : { ...item, key: `new-${index}` }));

function outlineScores(outline, meta) {
  const rfp = Object.fromEntries((meta?.rfp_outline ?? []).filter((row) => row && typeof row === "object").map((row) => [row.key, row.score]));
  const found = {};
  for (const item of outline) {
    const score = rfp[item.rfp_ref];
    if (typeof score === "number" && score > 0) found[item.key] = score;
  }
  return found;
}

const pageLimitOf = (meta) => (Number.isInteger(meta?.page_limit) ? meta.page_limit : null);

/** 요구가 몰린 잎(free 중)에 남는 잎의 장을 하나씩 옮긴다. 전체 장수는 그대로고 주는 잎은 처음 장수의 절반은 남긴다. 서버 follow_requirements와 같다. */
function followRequirements(alloc, free, counts) {
  if (!free.length) return;
  const need = (key) => Math.max(1, Math.ceil((counts[key] ?? 0) / REQUIREMENTS_PER_SLIDE));
  const least = Object.fromEntries(free.map((key) => [key, Math.max(need(key), Math.ceil(alloc[key] / 2))]));
  const most = (gap) => free.reduce((best, key) => (gap(key) > gap(best) ? key : best));
  for (;;) {
    const short = most((key) => need(key) - alloc[key]);
    const spare = most((key) => alloc[key] - least[key]);
    if (need(short) <= alloc[short] || alloc[spare] <= least[spare]) return;
    alloc[short] += 1;
    alloc[spare] -= 1;
  }
}

/** 잎마다 쪽수(alloc)와 실제 목표(고정 쪽 + 본문). 서버 session_allocate와 같다. */
export function allocateOutline(outline, target, fmt, meta) {
  const items = keyed(outline);
  const format = fmtOf(fmt);
  const scores = outlineScores(items, meta);
  const fixedTotal = sumValues(fixedPages(items, format, meta?.excludes ?? NO_EXCLUDES));
  const pinned = specified(items, scores);
  const rest = leafKeys(items).filter((key) => !(key in pinned));
  const goal = Number.isInteger(target) ? target : pageLimitOf(meta);
  const shares = goal == null ? rest.map(() => DEFAULT_LEAF_PAGES[format])
    : splitInt(Math.max(goal - fixedTotal - sumValues(pinned), rest.length), weights(items, scores, rest), 1);
  const pages = { ...pinned };
  rest.forEach((key, i) => { pages[key] = shares[i]; });
  const alloc = Object.fromEntries(leafKeys(items).map((key) => [key, pages[key]]));
  if (format === "pptx" && meta?.requirement_counts) followRequirements(alloc, rest, meta.requirement_counts);
  return { alloc, target: fixedTotal + sumValues(alloc) };
}

/** 합계/목표: 합계 = 고정 쪽 + 작성자가 정한 쪽수(잎으로 푼 값), 목표 = 실제 목표(정한 합이 크면 올라간 값). */
export function outlineTotals(outline, target, fmt, meta) {
  const items = keyed(outline);
  const format = fmtOf(fmt);
  const fixed = sumValues(fixedPages(items, format, meta?.excludes ?? NO_EXCLUDES));
  const sum = fixed + sumValues(specified(items, outlineScores(items, meta)));
  return { sum, target: allocateOutline(outline, target, format, meta).target, unit: FORMAT_UNIT[format], fixed };
}

const partsOf = (pages) => Math.min(MAX_PARTS, Math.max(1, Math.ceil((pages * DOCX_CHARS_PER_PAGE) / MAX_UNIT_CHARS)));

/** 예상: 장표(쪽) 수, 모델 호출 수, 분. 서버 estimate와 같다. */
export function estimateFromAlloc(outline, alloc, fmt, meta) {
  const format = fmtOf(fmt);
  const counts = Object.values(alloc);
  const pages = counts.reduce((a, b) => a + b, 0) + sumValues(fixedPages(outline, format, meta?.excludes ?? NO_EXCLUDES));
  const groups = counts.reduce((total, count) => total + Math.ceil(count / SLIDE_BATCH), 0);
  const parts = counts.reduce((total, count) => total + partsOf(count), 0);
  const calls = format === "pptx" ? counts.length + 2 * groups : 2 * parts;
  const seconds = format === "pptx"
    ? counts.length * ESTIMATE_SECONDS.plan + groups * ESTIMATE_SECONDS.slideBatch
    : parts * ESTIMATE_SECONDS.docxUnit;
  return { pages, calls, minutes: Math.ceil(seconds / 60) };
}

export function estimateOutline(outline, target, fmt, meta) {
  return estimateFromAlloc(outline, allocateOutline(outline, target, fmt, meta).alloc, fmt, meta);
}
