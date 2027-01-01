"""제안서 장표로 처음부터 끝까지: 기획 → 칸별 쓰기 → 덱 조립 → 내려받기."""
from __future__ import annotations

import copy
import io
import re
from types import SimpleNamespace

import pytest
from pptx import Presentation

import daon2_user_api.authoring.pipeline as pipeline_module
from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.outline import outline_signature
from daon2_user_api.authoring.outline_pages import session_allocate
from daon2_user_api.authoring.pipeline import SHEET_FALLBACK_WARNING, AuthoringPipeline
from daon2_user_api.authoring.pptx_sheet_deck import pack_groups, render_sheets
from daon2_user_api.authoring.sheet_catalog import read_book
from daon2_user_api.authoring.sheet_pages import cover_of, has_sheets, labelled_project, matrix_pages, matrix_rows, requirement_groups
from daon2_user_api.authoring.sheet_writer import company_known
from daon2_user_api.authoring.slide_plan import slide_shape
from daon2_user_api.studio_source_reader import SourceSection, SourceText
from daon2_user_api.studio_v2_export import export_v2
from pptx_sheet_fixture import template
from test_authoring_outline_docx import REGISTRY, ctx
from test_authoring_storyline import Store, ppt_session

TEMPLATE = template()
BOOK = read_book(TEMPLATE)
OUTLINE = [
    {"key": "o9", "level": 1, "title": "요구사항 대응표", "pages": 1, "source": "default", "fill": "matrix"},
    {"key": "o1", "level": 1, "title": "기술 부문", "pages": None, "source": "file"},
    {"key": "o2", "level": 2, "title": "검색 기능 구현", "pages": 3, "source": "file"},
    {"key": "o3", "level": 2, "title": "품질 관리", "pages": 1, "source": "file"},
]
REQUIREMENTS = [{"id": "SFR-001", "text": "규정을 검색해야 한다", "mandatory": True, "category": ""},
                {"id": "SFR-002", "text": "출처를 표시해야 한다", "mandatory": True, "category": ""},
                {"id": "QUR-001", "text": "품질을 점검해야 한다", "mandatory": True, "category": ""}]
RFP = ("사업명: 상담 지식 통합\n발주기관: 새빛공단", "규정을 검색해야 한다. 응답 시간 3초", "품질을 점검해야 한다")


class Reader:
    def read(self, context, ids, **options):
        return tuple(SourceText(v, v, "요구서.pdf", tuple(SourceSection(v, None, "page", str(i), None, text) for i, text in enumerate(RFP, 1)), False)
                     for v in ids)


class SheetLlm:
    """기획은 고를 장표를 돌려 가며, 쓰기는 spec의 칸 번호마다 짧은 글을 쓴다."""

    def __init__(self, change=None):
        self.prompts, self.change, self.slides = [], change, 0

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        data = {}
        if prompt.schema_name == "authoring_sheet_plan":
            n = int(re.search(r"\[장수\] (\d+)장", prompt.user).group(1))
            title = re.search(r"\[항목\] \S+ (.+)", prompt.user).group(1)
            names = re.findall(r"^- (\w+-\d+):", prompt.user.split("<requirements>")[1], re.M)
            data = {"slides": [{"slide_no": i + 1, "sheet": BOOK.choices[i % 3], "headline": f"{title} {['절차', '체계', '도구'][i % 3]}",
                                "purpose": "", "needs": "", "requirements": names if i == 0 else []} for i in range(n)]}
        elif prompt.schema_name == "authoring_sheet_write":
            data = {"slides": [self.slide(part) for part in prompt.user.split("### slide_no ")[1:]], "terms": [{"term": "근거", "value": "규정"}]}
        if self.change:
            data = self.change(prompt, data)
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")

    def slide(self, part):
        self.slides += 1  # 장마다 이름이 다르다
        text = "가나다라마바사아자차카타파하"[self.slides % 14] + "안 처리 절차 확립"
        cells = [{"id": name, "text": text[:int(limit)]} for name, limit in re.findall(r"(c\d+): [^,|]+, (\d+)자", part)]
        needs = re.findall(r"^  - (\w+-\d+):", part, re.M)
        asked = (needs + ["점검"] * 3)[:3]
        if cells and needs and "- 표 t" not in part:  # 표가 없는 장표는 칸에 요구 번호를 적는다
            cells[-1]["text"] = ", ".join(needs)
        tables = [{"id": name, "columns": ["가"] * int(count), "rows": [[head, *["점검"] * (int(count) - 1)] for head in asked], "bars": [[0, 1]] * 3}
                  for name, count in re.findall(r"표 (t\d+): 열 (\d+)개", part)]
        return {"slide_no": int(part.split("\n", 1)[0]), "cells": cells, "tables": tables, "notes": "발표 말", "refs": ["S2"]}


def session_of(outline=OUTLINE, **more):
    session = ppt_session(outline)
    session.update({"requirements": copy.deepcopy(REQUIREMENTS), "template_choice": {"format": "pptx", "origin": "org", "template_id": "t"}, **more})
    for unit, ids in zip([u for u in session["units"] if u["outline_key"] in ("o2", "o3")], (["SFR-001", "SFR-002"], ["QUR-001"])):
        unit["requirement_ids"] = ids
    return session


def generate(session, llm=None, original=TEMPLATE, read=None):
    llm, store = llm or SheetLlm(), Store(session)
    templates = SimpleNamespace(read_bytes=read or (lambda *_: original))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pipeline_module.template_choice_module, "prepare", lambda *a, **k: (None, False))
        made = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge, templates=templates)
        made._gather_unit = lambda *_: []
        made._ops_connector = lambda *_: None
        result = made.generate_units(ctx(), store.session)
    return result.content, llm, result


def deck_text(content):
    prs = Presentation(io.BytesIO(content))

    def words(shape):
        if shape.has_text_frame:
            return [shape.text_frame.text]
        if getattr(shape, "has_table", False) and shape.has_table:
            return [cell.text for row in shape.table.rows for cell in row.cells]
        return []
    return ["\n".join(text for shape in slide.shapes for text in words(shape)) for slide in prs.slides]


def exported(content, original=TEMPLATE):
    output = {"title": "제안", "type_id": "authored_document", "evidence": [], "revision": {"revision_no": 1, "content": content}}
    return deck_text(export_v2("pptx", output, sheet_bytes=original).content)


def test_whole_deck_uses_template_sheets():
    content, llm, result = generate(session_of())
    document = content["document"]
    assert content["state"] == "completed" and SHEET_FALLBACK_WARNING not in (content.get("analysis_warnings") or [])
    pages = exported(content)
    assert len(pages) == content["target_pages"] == len(document["slides"]) == 1 + 1 + 1 + 1 + 4
    rows = [row for unit in content["units"][1:] for row in unit["slides"]]
    assert all(row["sheet"] in BOOK.choices and row["values"]["cells"] for row in rows)
    assert [row["flags"] for row in rows] == [[], [], [], ["NO_PAST_PROPOSAL"]]
    assert "가. 검색 기능 구현 절차" in pages[4] and "나. 검색 기능 구현 체계" in pages[5] and "가. 품질 관리 절차" in pages[7]
    assert "SFR-001" in pages[2] and "QUR-001" in pages[2]  # 조견표
    assert "새빛공단" in pages[4] and not any("입력하세요" in page for page in pages)
    assert not any(prompt.schema_name.startswith(("authoring_storyline", "authoring_slide")) for prompt in llm.prompts)
    assert {row["ref_id"] for row in result.evidence} == {"S2"}  # 근거 번호는 제안요청서 전체 구간 기준


def test_matrix_points_to_the_answering_pages():
    content, _, _ = generate(session_of())
    table = [re.split(r"\n", page) for page in exported(content)][2]
    assert any("-1" in cell for cell in table) and any("검색 기능 구현" in cell for cell in table)


def test_prompts_carry_kind_and_requirements():
    _, llm, _ = generate(session_of())
    writes = [prompt.user for prompt in llm.prompts if prompt.schema_name == "authoring_sheet_write"]
    answers = [text for text in writes if "SFR-001: 규정을 검색해야 한다" in text]
    assert len(answers) == 1 and "빠짐없이" in answers[0] and "- 표 t" in answers[0]  # 요구는 표가 있는 장에서 답한다
    assert "되도록 그대로" in writes[-1] and "품질 관리" in writes[-1]



def test_problems_keep_their_place_in_the_check():
    def long(prompt, data):
        if prompt.schema_name == "authoring_sheet_write":
            for slide in data["slides"]:
                slide["cells"][-1]["text"] = "\n".join(["아주 긴 설명이 이어지는 줄입니다"] * 20)
        return data
    content, _, _ = generate(session_of(), SheetLlm(long))
    check = next(item for item in content["document"]["checks"] if item["id"] == "slide_check")
    assert check["items"] and all(item["code"] in ("sheet_dropped", "slide_overflow", "sheet_blank", "sheet_unanswered") and item["location"] for item in check["items"])


def test_export_falls_back_with_a_note_when_the_template_changed():
    content, _, _ = generate(session_of())
    for other in (template("cover", "layers"), None):
        pages = exported(content, other)
        assert len(pages) == content["target_pages"] and any("검색 기능 구현 절차" in page for page in pages)


def test_old_sessions_keep_the_old_way():
    session = session_of()
    unit = next(unit for unit in session["units"] if unit["outline_key"] == "o2")
    unit["slides"] = [{"slide_no": i, "headline": f"예전 {i}", "type": "cards", "purpose": "", "needs": "", "status": "done", "flags": [],
                       "slide": {"visual": "cards", "headline": f"예전 {i}", "items": [], "refs": []}} for i in (1, 2, 3)]
    unit["status"] = "done"
    _, llm, _ = generate(session)
    assert not any(prompt.schema_name.startswith("authoring_sheet") for prompt in llm.prompts)


def test_without_body_sheets_the_old_way_is_used():
    _, llm, _ = generate(session_of(), original=template("cover", "section"))
    assert not any(prompt.schema_name.startswith("authoring_sheet") for prompt in llm.prompts)


def test_redo_one_slide_keeps_its_sheet():
    content, _, _ = generate(session_of())
    paused = {**content, "state": "paused"}
    key = next(unit["key"] for unit in content["units"] if unit["outline_key"] == "o2")
    again = S.redo_slide(paused, key, 2)
    again["state"] = "generating"
    content2, llm, _ = generate(again)
    before, after = ([row for unit in c["units"] if unit["key"] == key for row in unit["slides"]] for c in (content, content2))
    assert [row["sheet"] for row in before] == [row["sheet"] for row in after] and after[1]["values"]
    assert [prompt.schema_name for prompt in llm.prompts if "sheet" in prompt.schema_name] == ["authoring_sheet_write"]


def test_cover_values_come_from_rfp_and_author():
    cover = cover_of("사업", "초안", "2026. 1. 1", ["가", "발주기관 : 새빛공단, 담당"], "회사명: 한결시스템\n실적")
    assert (cover["agency"], cover["proposer"], cover["title"]) == ("새빛공단", "한결시스템", "제안서")
    assert cover_of("", "초안", "", [], "(주)한결 소개")["proposer"] == "(주)한결" and cover_of("", "초안", "", [], "")["proposer"] == ""


def test_cover_reads_values_written_on_the_next_line():
    rfp = ["사업명\n상담지식통합구축용역\n주관기관\n새빛공단\n2026. 1.", "발주기관은 다음을 따른다"]
    assert cover_of("", "초안", "", rfp, "")["agency"] == "새빛공단"
    assert cover_of("", "초안", "", ["주관기관\n사업기간: 7개월"], "")["agency"] == ""
    assert labelled_project(rfp) == "상담지식통합구축용역"
    assert labelled_project(rfp, ["상담 지식 통합 구축 용역 제안서를 써 주세요"]) == "상담 지식 통합 구축 용역"  # 요청 글의 띄어쓰기를 따른다
    assert labelled_project(["사업명은 다음과 같다", "가나다"]) == ""


def test_cover_shows_the_project_of_the_rfp():
    content, _, _ = generate(session_of())
    cover = content["document"]["sheet_deck"]["cover"]
    assert cover["project"] == "상담 지식 통합" and cover["agency"] == "새빛공단" and cover["title"] == "제안서"


def test_matrix_rows_are_spread_evenly():
    many = [{"id": f"SFR-{i:03d}", "text": f"요구 {i}"} for i in range(1, 142)]
    sizes = [len(row["slide"]["table"]["rows"]) for row in matrix_rows({"requirements": many}, 14)]
    assert sum(sizes) == 141 and set(sizes) == {10, 11}


def test_pages_follow_the_number_of_requirements():
    """요구가 몰린 잎이 남는 잎의 장을 받는다. 정한 장수와 전체 장수는 그대로다."""
    outline = [{"key": "o1", "level": 1, "title": "기술 부문", "pages": None, "source": "file"},
               {"key": "o2", "level": 2, "title": "기능 요구사항", "pages": None, "source": "file"},
               {"key": "o3", "level": 2, "title": "사업 이해", "pages": None, "source": "file"},
               {"key": "o4", "level": 2, "title": "특징과 장점", "pages": 4, "source": "file"}]
    needs = [{"id": f"SFR-{i:03d}", "text": f"요구 {i}", "mandatory": True, "category": ""} for i in range(1, 31)]

    def link(prompt, data):
        if prompt.schema_name != "authoring_outline_requirements":
            return data
        return {"rows": [{"requirement_id": row["id"], "leaf_key": "o2"} for row in needs]}
    session = session_of(outline)
    session["requirements"] = needs
    session["outline_meta"] = {**session["outline_meta"], "requirements_for": None}
    content, _, _ = generate(session, SheetLlm(link))
    assert content["outline_alloc"] == {"o2": 4, "o3": 2, "o4": 4} and content["target_pages"] == session["target_pages"]
    assert {unit["outline_key"]: len(unit["slides"]) for unit in content["units"]} == content["outline_alloc"]


def test_matrix_size_follows_the_requirement_count():
    many = [{"id": f"SFR-{i:03d}", "text": f"요구 {i}"} for i in range(1, 41)]
    groups = requirement_groups([*many, {"id": "REQ-001", "text": "가", "category": "일반"}])
    assert [len(group["rows"]) for group in groups] == [40, 1] and groups[0]["title"].startswith("기능")
    tables = BOOK.matrix.tables
    assert matrix_pages(many, BOOK) >= 40 / sum(table.max_rows for table in tables) and matrix_pages([], BOOK) == 0


def writes(llm):
    return [prompt for prompt in llm.prompts if prompt.schema_name == "authoring_sheet_write"]


def test_missing_slides_are_asked_once_more():
    seen = []

    def drop(prompt, data):
        if prompt.schema_name == "authoring_sheet_write":
            seen.append(1)
            if len(seen) == 1:
                data["slides"] = []
        return data
    content, llm, _ = generate(session_of(), SheetLlm(drop))
    rows = [row for unit in content["units"][1:] for row in unit["slides"]]
    assert all(row["slide"] for row in rows)
    assert len(writes(llm)) == len(rows) + 1 and "1번 장표가 없습니다" in writes(llm)[1].user


def test_mostly_empty_sheets_move_to_a_smaller_sheet():
    big = max(BOOK.choices, key=lambda index: len(BOOK.cells(index)))
    sheets = []

    def empty(prompt, data):
        if prompt.schema_name == "authoring_sheet_plan":
            for slide in data["slides"]:
                slide["sheet"] = big
        if prompt.schema_name == "authoring_sheet_write":
            sheets.append(prompt.user)
            if "칸이 더 적은 장표로 바꿨습니다" not in prompt.user:
                for slide in data["slides"]:
                    slide["cells"] = slide["cells"][:1]
                    slide["tables"] = []
        return data
    content, _, _ = generate(session_of(), SheetLlm(empty))
    rows = [row for unit in content["units"][1:] for row in unit["slides"]]
    assert all(len(BOOK.cells(row["sheet"])) < len(BOOK.cells(big)) for row in rows if row["sheet"] != big)
    assert any(row["sheet"] != big for row in rows) and any("바꿨습니다" in user for user in sheets)


def test_a_failed_batch_can_be_resumed():
    from daon2_user_api.studio_workspace import StudioError

    def fail(prompt, data):
        if prompt.schema_name == "authoring_sheet_write":
            raise StudioError("PROVIDER_UNAVAILABLE", 503)
        return data
    content, _, _ = generate(session_of(), SheetLlm(fail))
    assert content["state"] == "paused"
    again = S.resume(content)
    done, _, _ = generate(again)
    assert done["state"] == "completed" and all(row["values"] for unit in done["units"][1:] for row in unit["slides"])


def test_small_requirement_groups_share_a_table():
    few = [{"id": f"{head}-{i:03d}", "text": "요구"} for head, n in (("SFR", 6), ("PER", 2), ("SER", 2), ("DAR", 1), ("QUR", 1), ("PMR", 1)) for i in range(1, n + 1)]
    groups = [(group["title"], group["rows"]) for group in requirement_groups(few)]
    packed = pack_groups(groups, 6)
    assert [(name, len(rows)) for name, rows in packed] == [
        ("기능 요구사항 (SFR)", 6), ("성능·보안·데이터·품질 요구사항", 6), ("프로젝트 관리 요구사항 (PMR)", 1)]
    assert [name for name, _ in pack_groups([("기능 요구사항 (SFR)", [{}] * 8), ("보안 요구사항 (SER)", [{}] * 2)], 6)] == [
        "기능 요구사항 (SFR)", "기능·보안 요구사항"]


def test_matrix_shows_the_requirement_name():
    from daon2_user_api.authoring.pptx_sheet_deck import MATRIX_NAME, _matrix_cell
    row = {"no": "SFR-001", "name": "규정 검색: 규정을 낱말과 문장 뜻으로 검색해야 한다"}
    assert _matrix_cell("요구사항 명칭", row) == "규정 검색" and _matrix_cell("요구사항", row) == row["name"]
    assert len(_matrix_cell("요구사항 명칭", {"name": "가" * 90})) == MATRIX_NAME


def test_an_empty_sheet_is_rewritten_twice():
    asked = []

    def empty(prompt, data):
        if prompt.schema_name == "authoring_sheet_write":
            asked.append(prompt.user)
            if len(asked) < 3:
                for slide in data["slides"]:
                    slide["cells"], slide["tables"] = [], []
        return data
    content, _, _ = generate(session_of(), SheetLlm(empty))
    rows = [row for unit in content["units"][1:] for row in unit["slides"]]
    assert len(asked) == len(rows) + 2 and all(row["values"]["cells"] for row in rows)


def old_plan(session):
    """장표 방식이 생기기 전에 기획만 남은 세션."""
    for unit in session["units"][1:]:
        unit["slides"] = [{"slide_no": number, "headline": f"옛 기획 {number}", "type": "cards", "purpose": "", "needs": "", "status": "pending",
                           "slide": None} for number in range(1, unit["target_slides"] + 1)]
    return session


def test_old_plans_without_sheets_keep_the_old_way():
    _, llm, _ = generate(old_plan(session_of()))
    assert not any(prompt.schema_name.startswith("authoring_sheet") for prompt in llm.prompts)


def test_a_template_that_fails_once_is_read_again():
    calls = []

    def read(*_):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("잠깐 끊김")
        return TEMPLATE
    session = session_of()
    session["outline_meta"]["template_sheets"] = {"t": 3}
    content, llm, _ = generate(session, read=read)
    assert has_sheets(content["units"]) and SHEET_FALLBACK_WARNING not in (content.get("analysis_warnings") or [])


def test_author_is_told_when_the_promised_template_is_unreadable():
    session = old_plan(session_of())  # 장표로 못 써서 기본 디자인으로 쓴 세션
    session["outline_meta"]["template_sheets"] = {"t": 3}
    for unit in session["units"][1:]:
        unit["status"] = "done"
        for row in unit["slides"]:
            row.update({"status": "done", "slide": slide_shape({"visual": "text", "headline": row["headline"], "items": [{"title": "가", "text": "나"}]})})

    def read(*_):
        raise OSError("없음")
    content, _, _ = generate(session, read=read)
    assert not has_sheets(content["units"]) and SHEET_FALLBACK_WARNING in content["analysis_warnings"]


def test_matrix_without_a_matrix_sheet_lists_the_requirements():
    original = template("cover", "section", "layers", "response", "schedule")
    book = read_book(original)
    slides = [{"kind": "matrix", "section_title": "요구사항 대응표", "groups": [{"title": "기능", "rows": [{"no": "SFR-001", "name": "검색: 해야 한다"}]}]},
              {"kind": "matrix", "section_title": "요구사항 대응표", "groups": []},
              {"kind": "body", "sheet": 3, "chapter": 1, "chapter_title": "장", "section_title": "절", "headline": "가", "requirements": ["SFR-001"],
               "values": {"cells": {cell.id: "SFR-001" for cell in book.cells(3)}, "tables": {}}}]
    made = render_sheets(book.content, slides, title="", agency="", proposer="")
    assert any("SFR-001 검색\tI-1" in text for text in deck_text(made.content))
    assert all(issue["kind"] == "blank" for issue in made.issues)


def test_real_proposal_tells_the_author_what_was_removed():
    from test_sheet_catalog import real_proposal
    content, _, _ = generate(session_of(), original=real_proposal())
    check = next(check for check in content["document"]["checks"] if check["id"] == "template_cleanup")
    assert check["summary"]["removed_pictures"] and any("한빛병원" in text for text in check["items"])
def test_cover_does_not_take_the_next_heading_as_a_value():
    for text in ("1. 사업명\n2. 사업기간", "가. 사업명\n나. 사업기간", "사업명\n사업개요", "□ 사업명\n□ 추진 배경"):
        assert labelled_project([text]) == "", text
    for text in ("발주기관\n2. 사업기간", "주관기관\n수행기관", "주관기관\n○ 담당부서"):
        assert cover_of("", "초안", "", [text], "")["agency"] == "", text
    assert labelled_project(["사업명\n사업비 관리 시스템 구축"]) == "사업비 관리 시스템 구축"


def test_saving_the_same_outline_keeps_every_written_unit():
    """요구에 맞춰 나눈 장수는 멈춘 뒤 목차를 그대로 저장할 때 다시 나눈 장수와 같다(저장하며 키 순서가 바뀌어도)."""
    outline = [{"key": key, "level": 1, "title": title, "pages": None, "source": "file"}
               for key, title in (("o3", "개요"), ("o1", "기능"), ("o2", "보안"), ("o4", "사업 이해"), ("o5", "데이터"))]
    needs = [{"id": f"SFR-{i:03d}", "text": f"요구 {i}", "mandatory": True, "category": ""} for i in range(1, 63)]
    places = ["o1"] * 30 + ["o2"] * 2 + ["o5"] * 30

    def link(prompt, data):
        if prompt.schema_name != "authoring_outline_requirements":
            return data
        return {"rows": [{"requirement_id": row["id"], "leaf_key": place} for row, place in zip(needs, places)]}
    session = session_of(outline)
    session["requirements"] = needs
    session["outline_meta"] = {**session["outline_meta"], "requirements_for": None}
    session["outline_alloc"] = dict(sorted(session["outline_alloc"].items(), reverse=True))
    content, _, _ = generate(session, SheetLlm(link))
    alloc, _ = session_allocate(content["outline"], content["outline_meta"], "pptx", content["target_pages"])
    assert content["outline_alloc"] == alloc


def test_company_is_known_only_when_the_author_names_it():
    for session in ({"request_text": "소요 기간(주)을 적어 주세요"}, {"request_text": "발주처 한국가스(주) 제안서"},
                    {"inputs": {"proposer_profile": "없음"}}, {"inputs": {"proposer_profile": " - "}}, {}):
        assert not company_known(session), session
    for session in ({"request_text": "회사명: 한결소프트"}, {"request_text": "우리 회사는 ㈜한결입니다"}, {"inputs": {"proposer_profile": "한결, 2010년 설립"}}):
        assert company_known(session), session


def test_a_deck_is_made_from_what_was_written_not_from_the_word_wording(monkeypatch):
    """작성 표시를 읽는 말로 바꾸는 일은 워드의 것이다. 장표에 하면 안내 문장이 카드에 실리고 노트의 미결이 사라진다."""
    asked = []
    monkeypatch.setattr(pipeline_module, "finished_document", lambda document: asked.append(1) or document)
    content, _, _ = generate(session_of())
    assert content["document"]["sheet_deck"] and not asked
