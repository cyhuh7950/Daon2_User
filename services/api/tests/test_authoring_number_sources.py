"""PPT·워드의 숫자를 현재 사업 근거로만 대조한다: 참고 제안서의 옛 수치·예전에 저장된 용어집은 근거가 아니고, 근거로 산출되는 값은 남긴다."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.number_check import NUMBERS_FLAG, NumberCheck, flag_earlier_units, ground_plan, ground_table, mask_plan
from daon2_user_api.authoring.sheet_evidence import is_past_proposal
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_source_reader import SourceSection, SourceText
from test_authoring_outline_docx import Llm, REGISTRY, ctx, outline_session
from test_authoring_storyline import SlideLlm, ppt_session, run
from test_sheet_pipeline import SheetLlm, generate, session_of

FACTS = ["민원 120건, 문의 80건을 처리한다.", "작업 시간은 3시간에서 1시간으로 줄인다.", "월 200건을 접수한다.", "8명이 6개월 동안 수행한다.",
         "사업비 10억원, 선금 30%.", "시험 기간은 2027년 2월 1일부터 2027년 5월 31일까지다."]


@pytest.mark.parametrize("text", [
    "민원 120건과 문의 80건, 모두 200건", "민원은 120건으로 문의 80건보다 40건 많고 1.5배다", "3시간에서 1시간으로 67% 단축", "3시간을 1시간으로 줄여 66.7% 개선",
    "선금은 10억원의 30%인 3억원", "선금 30%를 뺀 나머지 70%", "8명 × 6개월 = 48M/M", "월 200건, 연 2,400건", "시험 기간 4개월", "민원과 문의를 합쳐 총 200건",
    "민원 비중 60%(120건 ÷ 200건)"])
def test_values_that_follow_from_the_evidence_are_kept(text):
    assert NumberCheck(FACTS).invented(text) == []


@pytest.mark.parametrize("text, found", [
    ("민원 120건과 문의 80건, 모두 210건", ["210건"]), ("3시간에서 1시간으로 90% 단축", ["90%"]), ("작업 시간 57% 단축", ["57%"]),
    ("월 500건, 연 6,000건", ["500건", "6,000건"]), ("선금은 10억원의 30%인 4억원", ["4억원"]), ("9명 × 6개월 = 54M/M", ["9명", "54M/M"])])
def test_a_calculation_needs_grounded_inputs_and_the_right_result(text, found):
    assert NumberCheck(FACTS).invented(text) == found


def test_table_cells_without_a_unit_are_checked_with_their_heading():
    check = NumberCheck(FACTS)
    table = {"columns": ["번호", "구분", "건수(건)", "비중(%)"],
             "rows": [["11", "민원", "120", "60"], ["12", "문의", "80", "40"], ["13", "합계", "200", "100"], ["14", "불만", "55", "27"]]}
    assert ground_table(table, check) == {**table, "rows": [*table["rows"][:3], ["14", "불만", "○○", "○○"]]}


# ---------------------------------------------------------------- 참고 제안서

OLD = "지난 사업에서 상담 4,300건을 처리하고 가용성 97.5%를 유지했습니다. 매출 77억원."


class RefReader:
    def read(self, context, ids, **options):
        return tuple(SourceText(v, v, "참고.pdf" if v == "ref-v1" else "요구서.pdf",
                                (SourceSection(v, None, "page", "1", None, OLD if v == "ref-v1" else "보안 대책. " + " ".join(FACTS)),), False) for v in ids)


def with_reference(session):
    session["inputs"]["reference_proposals"] = {"source_version_ids": ["ref-v1"]}
    return session


class OldNumbers(SlideLlm):
    def generate(self, context, prompt, cancel_check=None):
        found = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_slide_write":
            for row in found.data["slides"]:
                row["items"][0]["text"] = "상담 4,300건 처리, 민원 120건"
                row["notes"] = "가용성 97.5%를 유지했습니다."
            found.data["terms"] = [{"term": "상담 처리량", "value": "4,300건"}, {"term": "민원", "value": "120건"}]
        return found


def test_old_proposal_numbers_are_not_evidence_for_the_deck():
    llm = OldNumbers()
    session = run(with_reference(ppt_session()), llm, reader=RefReader()).session
    saved = json.dumps([[row["headline"], row["slide"]] for unit in session["units"] for row in unit["slides"]], ensure_ascii=False)
    assert "120건" in saved and not any(n in saved for n in ("4,300", "97.5", "77억"))
    assert all(NUMBERS_FLAG in row["flags"] and "확인 필요: " in row["slide"]["notes"] for unit in session["units"] for row in unit["slides"])
    assert [row["value"] for row in session["glossary"]] == ["120건"]
    shown = "".join(p.user for p in llm.prompts if p.schema_name == "authoring_slide_write")
    assert "지난 사업에서 상담" in shown and "97.5%를 유지" not in shown.split("[근거 구간]")[1].split("근거에 없는 숫자")[0]


@pytest.mark.parametrize("numbers_in_rfp", [False, True])
def test_a_saved_glossary_is_checked_again_before_rewriting(numbers_in_rfp):
    session = ppt_session()
    session["glossary"] = [{"term": "절감률", "value": "35%"}, {"term": "운영", "value": "24시간"}, {"term": "민원", "value": "120건"}]
    session["request_text"] = "24시간 운영" + (", 절감률 35%" if numbers_in_rfp else "")
    llm = SlideLlm()
    saved = run(session, llm, reader=RefReader()).session["glossary"]
    assert [row["value"] for row in saved][:3] == (["35%", "24시간", "120건"] if numbers_in_rfp else ["24시간", "120건", "값"])
    assert ("35%" in "".join(p.user for p in llm.prompts)) is numbers_in_rfp


# ---------------------------------------------------------------- 워드

class WordLlm(Llm):
    def __init__(self, text, summary="요약", terms=(), again=None):
        super().__init__()
        self.text, self.summary, self.terms, self.again = text, summary, list(terms), again

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name == "authoring_unit" and "[목표 글자 수]" not in prompt.user:  # 원문 발췌 고르기
            return SimpleNamespace(data={"excerpt_ids": []}, usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")
        found = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_unit":
            text = self.again if self.again is not None and "[근거에 없는 숫자]" in prompt.user else self.text
            found.data.update({"paragraphs": [{"text": text + " 보안 대책을 세웁니다." * 40, "refs": ["S1"]}], "summary": self.summary, "terms": self.terms})
        return found


PACK = ContextPack((Passage("S1", "요구서.pdf", None, "v", None, "page", "1", None, " ".join(FACTS)),), False, 1)
OLD_PACK = ContextPack((Passage("S2", "참고.pdf", None, "r", None, "page", "1", None, OLD),), False, 1)


def word(llm, session=None, reference=None, at=0):
    template, made = outline_session()
    session = session or made
    pipeline = AuthoringPipeline(REGISTRY, RefReader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    return pipeline._write_unit(ctx(), session, template, session["units"][at], PACK, [], reference)


def test_word_body_and_summary_mark_numbers_without_evidence():
    llm = WordLlm("민원 120건과 문의 80건, 모두 200건을 처리하고 비용을 35% 줄입니다.", "민원 120건을 처리하고 35% 줄인다")
    unit = word(llm)
    body = unit["paragraphs"][0]["text"]
    assert "모두 200건을 처리하고 비용을 [확인 필요] 줄입니다." in body and "35%" not in json.dumps(unit, ensure_ascii=False)
    assert "120건" in unit["summary"] and unit["status"] == "flagged"
    assert any(row["code"] == NUMBERS_FLAG for row in unit["warnings"]) and any("[확인 필요]" in text for text in unit["open_items"])
    assert sum("[근거에 없는 숫자]" in p.user for p in llm.prompts) == 1


def test_word_unit_rewritten_without_the_number_is_clean():
    unit = word(WordLlm("비용을 35% 줄입니다.", again="비용을 줄입니다."))
    assert unit["status"] == "done" and "[확인 필요]" not in json.dumps(unit, ensure_ascii=False)


def test_word_unit_does_not_take_numbers_from_the_old_proposal():
    llm = WordLlm("상담 4,300건을 처리합니다.", terms=["상담 4,300건", "민원 120건"])
    unit = word(llm, reference=OLD_PACK)
    assert "4,300" not in json.dumps(unit, ensure_ascii=False) and unit["terms"] == ["민원 120건"]
    assert "지난 사업에서 상담" in llm.prompts[0].user and "4,300" not in llm.prompts[0].user


def test_word_prompt_drops_old_terms_and_summaries_without_evidence():
    _, session = outline_session()
    session["units"][0].update({"status": "done", "terms": ["절감률 35%", "민원 120건"], "summary": "민원 120건을 처리해 35% 줄인다",
                                "paragraphs": [{"text": "본문", "refs": ["S1"]}]})
    llm = WordLlm("민원 120건을 처리합니다.")
    word(llm, session, at=1)
    assert "35%" not in llm.prompts[0].user and "120건" in llm.prompts[0].user


def test_numbers_the_author_wrote_are_evidence():
    _, session = outline_session()
    session["units"][0].update({"status": "done", "locked": True, "terms": [], "summary": "", "paragraphs": [{"text": "상주 인력 17명을 둔다.", "refs": [], "origin": "user"}]})
    assert "17명" in word(WordLlm("상주 인력 17명이 점검합니다."), session, at=1)["paragraphs"][0]["text"]


def test_word_chapter_summary_table_and_figures_are_checked():
    check = NumberCheck(FACTS)
    plan = {"chapters": [{"chapter_key": "a", "summary": ["민원 120건을 처리한다.", "비용을 35% 줄인다."], "refs": [], "blocks": [
        {"after_unit": "u", "type": "table", "text": None, "items": None, "refs": [], "table": {"columns": ["구분", "건수(건)"], "rows": [["민원", "120"], ["불만", "55"]]}},
        {"after_unit": "u", "type": "kpi_row", "text": None, "table": None, "refs": [], "items": [{"value": "120건", "label": "민원"}, {"value": "35%", "label": "절감"}]},
        {"after_unit": "u", "type": "callout", "text": "비용 35% 절감", "table": None, "items": None, "refs": []}]},
        {"chapter_key": "b", "summary": ["비용을 35% 줄인다."], "refs": [], "blocks": []}]}
    out = ground_plan(plan, check)["chapters"]
    assert out[0]["summary"] == ["민원 120건을 처리한다."] and out[1]["summary"] == ["비용을 [확인 필요] 줄인다."]
    assert [block["type"] for block in out[0]["blocks"]] == ["table"]
    assert out[0]["blocks"][0]["table"]["rows"] == [["민원", "120"], ["불만", "[확인 필요]"]]


class PlanLlm(WordLlm):
    """문서 구성(장 요약)에 참고 제안서의 옛 수치를 넣는다."""

    def generate(self, context, prompt, cancel_check=None):
        found = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_docx_plan":
            found.data = {"chapters": [{"chapter_key": key, "summary": ["상담 4,300건을 처리한다.", "민원 120건을 처리한다."], "refs": ["S1", "S2"], "blocks": []}
                                       for key in ("o1", "o3", "o5")], "author": None}
        return found


def test_the_finished_word_document_has_no_old_numbers():
    from test_authoring_outline_docx import Store
    template, session = outline_session()
    store = Store(with_reference(session))
    pipeline = AuthoringPipeline(REGISTRY, RefReader(), PlanLlm("상담 4,300건, 민원 120건을 처리합니다."), None, lambda *_: {}, checkpoint=store.merge)
    pipeline._gather_unit = lambda *_: []
    pipeline._ops_connector = lambda *_: None
    document = pipeline.generate_units(ctx(), store.session).content["document"]
    saved = json.dumps([document["sections"], document["docx_plan"], document["open_items"]], ensure_ascii=False)
    assert "4,300" not in saved and "120건" in saved and "[확인 필요]" in saved
    assert all(any("120건" in text for text in chapter["summary"]) for chapter in document["docx_plan"]["chapters"])


# ---------------------------------------------------------------- 제안서 템플릿 PPT

def test_template_sheets_mark_numbers_left_after_rewriting():
    def change(prompt, data):
        if prompt.schema_name == "authoring_sheet_write":
            for row in data["slides"]:
                if row["cells"]:
                    row["cells"][-1]["text"] = "35% 절감, 3초"
                row["notes"] = "가용성 97.5%를 유지"
        return data
    content, _, _ = generate(session_of(glossary=[{"term": "절감률", "value": "35%"}]), SheetLlm(change))
    rows = [row for unit in content["units"] if unit["outline_key"] != "o9" for row in unit["slides"]]
    saved = json.dumps([[row.get("values"), row["slide"]] for row in rows], ensure_ascii=False)
    assert "35%" not in saved and "97.5%" not in saved and "3초" in saved
    assert all(NUMBERS_FLAG in row["flags"] and "확인 필요: " in row["slide"]["notes"] for row in rows)
    assert not any(term["value"] == "35%" for term in content["glossary"])


# ---------------------------------------------------------------- 별도 검토에서 재현된 경우

@pytest.mark.parametrize("text", ["선금 3억원을 청구합니다", "처리 시간 67% 단축", "총 48M/M", "선금 30%(3억원), 잔금 70%(7억원)",
                                  "1건도 빠짐없이", "1인 창조기업", "1번을 선택하고 3번 항목으로 이동", "10개 항목으로 나눈다"])
def test_values_that_follow_from_one_source_line_and_set_phrases_are_kept(text):
    assert NumberCheck(FACTS).invented(text) == []


@pytest.mark.parametrize("text", ["화면 300개를 개발", "연계 대상 45종", "200여개 고객사", "면적 500㎡", "좌석 120석", "누적 300만 다운로드", "MAU 50만", "회선 10Gbps", "만족도 67% 향상 달성률",
                                  "민원 120건을 8명이 6개월 처리하여 960건 달성"])
def test_counts_and_coincidences_without_evidence_are_found(text):
    assert NumberCheck(FACTS).invented(text)


def test_dates_and_page_numbers_do_not_back_periods_and_counts():
    check = NumberCheck(["검수일은 2026년 3월 15일이다.", "본문 내용이 이어지는 긴 문장입니다.\n38\n다음 쪽 본문이 이어지는 긴 문장입니다."])
    assert check.invented("접수 후 15일 이내 조치") == ["15일"] and check.invented("3월 15일에 검수") == []
    assert check.invented("전담 인력 38명") == ["38명"]
    assert NumberCheck(["응답 시간은 3초이다"]).invented("응답 3,000ms") == []


def test_every_number_in_a_table_cell_uses_the_heading_unit():
    table = {"columns": ["구분", "건수(건)"], "rows": [["민원", "120 이상"], ["상담", "4,300↑"], ["문의", "55 → 80"]]}
    assert [row[1] for row in ground_table(table, NumberCheck(FACTS))["rows"]] == ["120 이상", "○○↑", "○○ → 80"]


def test_old_text_drops_every_old_quantity():
    text = NumberCheck(FACTS).old_text("처리량 4,300 달성, 화면 300개, ISO 9001 인증, 민원 120건")
    assert "4,300" not in text and "300" not in text and "ISO 9001" in text and "120건" in text


@pytest.mark.parametrize("name, past", [("가나 기술제안서(RFP대응).pdf", True), ("가나 제안발표자료.pptx", True), ("가나 제안 최종본.pdf", True), ("제안요청서.pdf", False), ("RFP.pdf", False)])
def test_past_proposals_are_recognised_by_name(name, past):
    assert is_past_proposal(name) is past


def test_a_masked_headline_comes_back_when_evidence_is_added():
    row = {"headline": "비용을 35% 줄입니다"}
    mask_plan([row], NumberCheck(FACTS))
    assert row["headline"] == "비용을 ○○% 줄입니다"
    mask_plan([row], NumberCheck([*FACTS, "비용 35% 절감"]))
    assert row["headline"] == "비용을 35% 줄입니다" and "headline_source" not in row


def test_parts_written_earlier_are_flagged_without_changing_their_text():
    session = {"units": [
        {"key": "a", "status": "done", "open_items": [], "warnings": [], "paragraphs": [{"text": "상담 4,300건을 처리한다.", "refs": [], "origin": "new"}]},
        {"key": "b", "status": "done", "open_items": [], "warnings": [], "locked": True, "paragraphs": [{"text": "상담 4,300건", "refs": [], "origin": "user"}]},
        {"key": "c", "status": "done", "open_items": [], "warnings": [], "numbers_checked": True, "paragraphs": [{"text": "상담 4,300건", "refs": [], "origin": "new"}]},
        {"key": "d", "status": "done", "open_items": [], "warnings": [], "target_slides": 1, "slides": [{"slide_no": 1, "headline": "상담", "status": "done", "flags": [], "slide": {
            "visual": "cards", "headline": "상담", "notes": "말한다", "items": [{"title": "", "text": "상담 4,300건 처리"}], "table": None, "chart": None, "refs": []}}]}]}
    flag_earlier_units(session, NumberCheck(FACTS))
    first, user, checked, deck = session["units"]
    assert first["status"] == "flagged" and first["warnings"][0]["code"] == NUMBERS_FLAG and first["paragraphs"][0]["text"] == "상담 4,300건을 처리한다."
    assert first["open_items"] == ["근거에 없는 숫자: 4,300건"]
    assert user["status"] == checked["status"] == "done"
    slide = deck["slides"][0]
    assert deck["status"] == slide["status"] == "flagged" and slide["flags"] == [NUMBERS_FLAG] and slide["slide"]["notes"].endswith("확인 필요: 4,300건")
    assert slide["slide"]["items"][0]["text"] == "상담 4,300건 처리"
