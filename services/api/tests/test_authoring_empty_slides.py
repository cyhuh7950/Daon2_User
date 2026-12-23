"""본문이 빈 장표: 모델이 메모에만 쓰고 항목을 비우면 그 장표만 따로 다시 받고, 그래도 비면 메모로 채우거나 알린다."""
import pytest
from daon2_user_api.authoring.storyline import EMPTY_FLAG, SLIDE_WRITE_PLAIN_SCHEMA, SLIDE_WRITE_SCHEMA, fill_empty, has_content, validate_written
from test_authoring_storyline import SlideLlm, ppt_session, run

NOTES = "관제 인력이 교대로 근무합니다. 이상 징후를 바로 알립니다."


class Hollow(SlideLlm):
    """2번 장표를 비워 보내는 모델. alone이면 그 장표만 물었을 때는 쓴다(실제 모델에서 본 모습)."""

    def __init__(self, alone=True, notes=NOTES, table=None):
        super().__init__()
        self.alone, self.notes, self.table, self.asked = alone, notes, table, []

    def generate(self, context, prompt, cancel_check=None):
        found = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_slide_write":
            slides = found.data["slides"]
            self.asked.append([s["slide_no"] for s in slides])
            for slide in slides:
                if slide["slide_no"] == 2 and not (self.alone and len(slides) == 1):
                    slide.update({"items": [], "table": self.table, "notes": self.notes})
        return found


def second(llm):
    unit = run(ppt_session(), llm).session["units"][0]
    return next(row for row in unit["slides"] if row["slide_no"] == 2)


def test_a_slide_left_empty_twice_is_asked_alone():
    llm = Hollow()
    row = second(llm)
    assert [2] in llm.asked and row["slide"]["items"] and EMPTY_FLAG not in row["flags"]


def test_a_slide_that_stays_empty_shows_its_notes_and_is_flagged():
    row = second(Hollow(alone=False))
    assert row["slide"]["visual"] == "text" and row["slide"]["items"][0]["text"] == NOTES
    assert row["slide"]["notes"] == NOTES and EMPTY_FLAG in row["flags"] and row["status"] == "flagged"


def test_a_slide_with_nothing_to_show_is_flagged_and_keeps_its_place():
    row = second(Hollow(alone=False, notes="[확인 필요]"))
    assert row["slide"]["items"] == [] and EMPTY_FLAG in row["flags"] and row["status"] == "flagged"


def test_numbers_taken_from_the_notes_are_still_checked():
    row = second(Hollow(alone=False, notes="해마다 777건을 처리합니다."))
    assert "777" not in str(row["slide"]) and "NUMBER_WITHHELD" in row["flags"]


@pytest.mark.parametrize("table", [{"columns": ["항목 구분"], "rows": [[""]]}, {"columns": ["가", "나"], "rows": [["[확인 필요]", " "], ["", ""]]}])
def test_a_table_of_blank_cells_is_empty(table):
    row = {"slide_no": 1, "headline": "사업비를 나눈다", "type": "table", "purpose": "", "needs": ""}
    data = {"slides": [{"slide_no": 1, "items": [], "table": table, "chart": None, "notes": "", "refs": []}]}
    slides, _, violations = validate_written(data, [row], {}, set())
    assert not has_content(slides[1]) and any("비어 있습니다" in text for text in violations)


def test_filled_slides_are_left_alone():
    slide = {"visual": "table", "headline": "가", "items": [], "table": {"columns": ["가"], "rows": [["나"]]}, "chart": None, "notes": NOTES, "refs": [], "continued": False}
    slides, flags = {1: slide}, {1: []}
    fill_empty(slides, flags)
    assert slides == {1: slide} and flags == {1: []}


def test_the_answer_format_says_items_must_not_be_empty():
    for schema in (SLIDE_WRITE_SCHEMA, SLIDE_WRITE_PLAIN_SCHEMA):
        assert "비우지 말 것" in schema["properties"]["slides"]["items"]["properties"]["items"]["description"]
