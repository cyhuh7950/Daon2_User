import assert from "node:assert/strict";
import test from "node:test";

import {
  TILE_ORDER, LENGTH_SLIDES, cardState, cardSubtitle, createStudioPanelState, formatRelativeTime, hasActiveJob, illustrationEstimate, latestOutputOfType, menuItems, optimisticOutput, pollInterval, POLL_RETRY_LIMIT, reduce, retryDelay, tileState,
} from "../../packages/ui/src/studio-panel-model.js";
import { STUDIO_MESSAGES, msg, studioErrorMessage } from "../../packages/ui/src/studio-messages.ko.js";

const NOW = Date.parse("2026-10-20T12:00:00Z");
const out = (over = {}) => ({ output_id: `sv2-${"a".repeat(32)}`, type_id: "report", format_id: "summary", title: "보고서", status: "completed", error_code: null,
  source_count: 14, current_revision: 1, created_at: "2026-07-19T12:00:00Z", updated_at: "2026-07-19T12:00:00Z", stale: false, ...over });

test("타일 순서는 NotebookLM 배치(9종)과 웹 페이지·데이터 집계와 같다", () => {
  assert.equal(TILE_ORDER.length, 11);
  assert.deepEqual(TILE_ORDER.slice(0, 3), ["audio_overview", "slides", "video_overview"]);
  for (const id of TILE_ORDER) assert.ok(STUDIO_MESSAGES[`studio.tile.${id}`], id);
});

test("타일 활성 규칙", () => {
  const report = { type_id: "report", available: true };
  assert.deepEqual(tileState({ type_id: "video_overview", available: false }, {}), { enabled: false, reason: "unavailable" });
  assert.equal(tileState(report, { sourceCount: 0 }).reason, "no_sources");
  assert.deepEqual(tileState(report, { sourceCount: 0, knowledgeCount: 1 }), { enabled: true, reason: null });
  assert.deepEqual(tileState(report, { sourceCount: 3, checkedCount: 0, knowledgeCount: 2 }), { enabled: true, reason: null });
  assert.equal(tileState(report, { sourceCount: 3, checkedCount: 0 }).reason, "none_selected");
  assert.equal(tileState(report, { sourceCount: 3, checkedCount: 2, readySourceCount: 0, processingCount: 1 }).reason, "processing");
  assert.equal(tileState(report, { sourceCount: 3, checkedCount: 2, readySourceCount: 0 }).reason, "no_sources");
  assert.deepEqual(tileState(report, { sourceCount: 3, checkedCount: 2, readySourceCount: 2 }), { enabled: true, reason: null });
  assert.equal(tileState({ type_id: "memo", available: true }, { sourceCount: 0 }).enabled, true);
});

test("카드 부제와 상대 시간", () => {
  assert.equal(cardSubtitle(out(), { now: NOW }), "요약 · 소스 14개 · 93일 전");
  assert.equal(cardSubtitle(out({ type_id: "memo", format_id: null }), { now: NOW }), "93일 전");
  assert.equal(cardSubtitle(out({ format_id: null, updated_at: "2026-10-20T11:59:50Z" }), { now: NOW }), "소스 14개 · 방금");
  assert.equal(formatRelativeTime("2026-10-20T11:30:00Z", NOW), "30분 전");
  assert.equal(formatRelativeTime("2026-10-20T07:00:00Z", NOW), "5시간 전");
  assert.equal(formatRelativeTime("garbage", NOW), "");
});

test("폴링 판정: 활성 작업이 있을 때만, 숨김 탭은 느리게", () => {
  assert.equal(hasActiveJob([out()]), false);
  assert.equal(pollInterval([out()]), null);
  assert.equal(pollInterval([out({ status: "generating" })]), 1500);
  assert.equal(pollInterval([out({ status: "queued" })], true), 10000);
});

test("리듀서: 낙관적 카드 삽입·교체·폴링 병합·삭제", () => {
  let state = reduce(createStudioPanelState(), { type: "LOADED", types: [], outputs: [out()] });
  state = reduce(state, { type: "CREATE_STARTED", typeId: "quiz" });
  assert.deepEqual(state.pendingCreate, ["quiz"]);
  const pending = optimisticOutput("quiz", "퀴즈", NOW);
  state = reduce(state, { type: "OUTPUT_UPDATED", output: pending });
  assert.equal(state.outputs[0].optimistic, true);
  const real = out({ output_id: `sv2-${"b".repeat(32)}`, type_id: "quiz", status: "queued", title: "퀴즈" });
  state = reduce(state, { type: "OUTPUT_REMOVED", outputId: pending.output_id });
  state = reduce(state, { type: "OUTPUT_CREATED", typeId: "quiz", output: real });
  assert.equal(state.pendingCreate.length, 0);
  assert.equal(state.outputs[0].output_id, real.output_id);
  state = reduce(state, { type: "POLL_RESULT", outputs: [{ ...real, status: "completed" }, out()] });
  assert.equal(state.outputs.find((o) => o.output_id === real.output_id).status, "completed");
  assert.equal(state.outputs.length, 2);
  state = reduce(state, { type: "SELECT", outputId: real.output_id });
  state = reduce(state, { type: "OUTPUT_REMOVED", outputId: real.output_id });
  assert.equal(state.selectedOutputId, null);
  state = reduce(state, { type: "CREATE_FAILED", typeId: "quiz", code: "STUDIO_NO_READY_SOURCE" });
  assert.equal(state.error, "STUDIO_NO_READY_SOURCE");
  assert.equal(reduce(state, { type: "UNKNOWN" }), state);
});

test("카드 상태와 메뉴 항목 규칙", () => {
  assert.equal(cardState(out({ status: "generating" })), "generating");
  assert.equal(cardState(out({ stale: true })), "stale");
  const generating = menuItems(out({ status: "generating", current_revision: 0 }));
  assert.deepEqual(generating.map((i) => i.id), ["share", "rename", "download", "provenance", "regenerate", "regenerate_with_settings", "save_memo", "delete"]);
  assert.equal(generating.find((i) => i.id === "save_memo").disabled, true);
  assert.equal(generating.find((i) => i.id === "download").disabled, true);
  assert.equal(generating.find((i) => i.id === "delete").danger, true);
  assert.deepEqual(menuItems(out({ type_id: "memo" })).map((i) => i.id), ["share", "rename", "download", "provenance", "delete"]);
});

test("메모로 저장(S1-13)은 글 산출물이 완성됐을 때만 켜지고 오디오·마인드맵 등에는 없다", () => {
  for (const type_id of ["report", "data_table", "flashcards", "quiz", "slides", "authored_document"]) {
    const memo = menuItems(out({ type_id })).find((i) => i.id === "save_memo");
    assert.ok(memo, type_id);
    assert.equal(memo.disabled, false, type_id);
  }
  assert.equal(menuItems(out({ status: "failed" })).find((i) => i.id === "save_memo").disabled, true);
  for (const type_id of ["audio_overview", "video_overview", "mind_map", "infographic", "memo", "web_page", "data_aggregation"]) {
    assert.equal(menuItems(out({ type_id })).some((i) => i.id === "save_memo"), false, type_id);
  }
  assert.equal(msg("studio.menu.save_memo"), "메모로 저장");
  assert.match(studioErrorMessage("MEMO_TOO_LARGE"), /너무 길어 메모로 저장할 수 없습니다/u);
});

test("멈춘 목차 작성 세션 카드는 완성·내려받기가 아니라 멈춤", () => {
  const paused = out({ type_id: "authored_document", status: "completed", current_revision: 7, authoring_paused: true });
  assert.equal(cardState(paused), "paused");
  const menu = menuItems(paused);
  // 멈춘 세션은 이어 쓰기만: 공유·내려받기·다시 만들기는 숨긴다(WO-N12 후속)
  assert.deepEqual(menu.map((i) => i.id), ["rename", "provenance", "delete"]);
  assert.equal(menu.find((i) => i.id === "rename").disabled, false);
  assert.equal(cardState(out({ type_id: "authored_document", status: "completed", authoring_paused: false })), "ready");
  assert.equal(cardState(out({ type_id: "authored_document", status: "completed" })), "ready", "예전 서버 응답(키 없음)");
  assert.equal(msg("studio.card.paused"), "멈춤 · 열어서 이어서 작성할 수 있습니다");
});

test("끝내 실패해 멈춘 목차 세션 카드도 실패가 아니라 멈춤", () => {
  const failed = out({ type_id: "authored_document", status: "failed", current_revision: 3, authoring_paused: true, error_code: "STUDIO_VALIDATION_FAILED" });
  assert.equal(cardState(failed), "paused");
  assert.deepEqual(menuItems(failed).map((i) => i.id), ["rename", "provenance", "delete"]);
  // 목차 세션이 아닌 실패 카드는 지금 그대로(실패 · 다시 만들기)
  const plain = out({ type_id: "authored_document", status: "failed", current_revision: 3, authoring_paused: false });
  assert.equal(cardState(plain), "failed");
  assert.ok(menuItems(plain).some((i) => i.id === "regenerate"));
  assert.equal(cardState(out({ type_id: "report", status: "failed" })), "failed", "예전 서버 응답(키 없음)");
});

test("메시지는 키로만 찾고 오류 코드는 안전한 문구로 바꾼다", () => {
  assert.equal(msg("studio.card.count", { count: 3 }), "산출물 3개");
  assert.throws(() => msg("studio.nope"), /STUDIO_MESSAGE_MISSING/);
  assert.match(studioErrorMessage("STUDIO_NO_READY_SOURCE"), /소스/);
  assert.equal(studioErrorMessage("select * from secrets"), STUDIO_MESSAGES["studio.error.generic"]);
  assert.equal(studioErrorMessage("UNKNOWN_CODE_X"), STUDIO_MESSAGES["studio.error.generic"]);
});

test("이 슬라이드로 동영상 만들기: 슬라이드 카드에 늘 보이고, 생성 중·구성 확인 중·동영상 유형 못 씀은 회색 + ⓘ 이유", () => {
  const slides = out({ type_id: "slides", format_id: null });
  const ids = (items) => items.map((i) => i.id);
  const entry = (output, options) => menuItems(output, options).find((i) => i.id === "video_from_slides");
  assert.deepEqual(ids(menuItems(slides, { videoAvailable: true })),
    ["share", "rename", "download", "provenance", "regenerate", "regenerate_with_settings", "save_memo", "video_from_slides", "delete"]);
  // v1이거나 상세를 아직 못 읽었어도 켜 둔다(누르면 서버가 400 → 「슬라이드를 다시 확인」)
  assert.deepEqual(entry(slides, { videoAvailable: true }), { id: "video_from_slides", disabled: false, tip: null });
  assert.deepEqual(entry(slides, { videoAvailable: false }), { id: "video_from_slides", disabled: true, tip: "unavailable" });
  assert.deepEqual(entry(out({ type_id: "slides", status: "generating" }), { videoAvailable: true }), { id: "video_from_slides", disabled: true, tip: "generating" });
  assert.deepEqual(entry(out({ type_id: "slides", status: "queued" }), { videoAvailable: true }), { id: "video_from_slides", disabled: true, tip: "generating" });
  assert.deepEqual(entry(slides, { videoAvailable: true, outlinePending: true }), { id: "video_from_slides", disabled: true, tip: "outline" });
  assert.equal(entry(out({ type_id: "slides", status: "failed" }), { videoAvailable: true }).disabled, false);
  assert.equal(entry(out(), { videoAvailable: true }), undefined, "슬라이드가 아님");
  assert.equal(msg("studio.menu.video_from_slides"), "이 슬라이드로 동영상 만들기");
  for (const tip of ["unavailable", "generating", "outline"]) assert.equal(typeof msg(`studio.menu.video_from_slides.${tip}`), "string");
  assert.equal(studioErrorMessage("STUDIO_FROM_SLIDES_INVALID"), "슬라이드를 다시 확인");
  assert.equal(studioErrorMessage("ILLUSTRATION_FAILED"), "그림을 만들지 못해 멈춤");
});

test("그림 수·호출 수 견적: 장 수 상한·장 구분 어림(최대 장 수의 1/3, 내림)·검사 2배", () => {
  assert.deepEqual(LENGTH_SLIDES, { short: 6, normal: 10, long: 16 });
  assert.deepEqual(illustrationEstimate({ illustrate: "all", length: "long", maxImages: 10, inspect: true }), { images: 10, calls: 20 });
  assert.deepEqual(illustrationEstimate({ illustrate: "pick", length: "long", maxImages: 30, inspect: false }), { images: 16, calls: 16 });
  // 표지 1 + 장 구분 floor(16/3)=5
  assert.deepEqual(illustrationEstimate({ illustrate: "cover_section", length: "long", maxImages: 30, inspect: true }), { images: 6, calls: 12 });
  assert.deepEqual(illustrationEstimate({ illustrate: "cover_section", length: "short", maxImages: 30, inspect: false }), { images: 3, calls: 3 });
  assert.deepEqual(illustrationEstimate({ illustrate: "cover_section", length: "normal", maxImages: 2, inspect: false }), { images: 2, calls: 2 });
  // 길이를 고르지 않으면(자동) 보통으로 어림한다.
  assert.deepEqual(illustrationEstimate({ illustrate: "all", length: "", maxImages: 30, inspect: false }), { images: 10, calls: 10 });
});

test("같은 유형의 가장 최근 산출물을 고른다(낙관적 항목 제외)", () => {
  const outputs = [out({ output_id: "pending-slides-1", type_id: "slides", optimistic: true, created_at: "2026-09-01T00:00:00Z" }),
    out({ output_id: "sv2-old", type_id: "slides", created_at: "2026-07-01T00:00:00Z" }),
    out({ output_id: "sv2-new", type_id: "slides", created_at: "2026-08-01T00:00:00Z" }), out({ output_id: "sv2-r", type_id: "report", created_at: "2026-09-02T00:00:00Z" })];
  assert.equal(latestOutputOfType(outputs, "slides").output_id, "sv2-new");
  assert.equal(latestOutputOfType(outputs, "quiz"), null);
});

test("진행 상태 재조회는 간격을 늘리며 정한 횟수까지만 한다", () => {
  const delays = Array.from({ length: POLL_RETRY_LIMIT }, (_, failures) => retryDelay(3000, failures));
  assert.deepEqual(delays.slice(0, 6), [3000, 3000, 6000, 12000, 24000, 30000]);
  const total = delays.reduce((sum, delay) => sum + delay, 0);
  assert.ok(total > 90_000 && total < 300_000); // 배포로 끊기는 시간은 견디고 끝없이 묻지는 않는다
});
