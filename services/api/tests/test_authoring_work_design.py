"""수행 방법 설계(WO-N17): 할 일마다 무엇을 어떻게 할지 먼저 정하고 소목차에 나눈다."""
import json
from types import SimpleNamespace

from daon2_user_api.authoring.work_design import design
from daon2_user_api.studio_workspace import StudioError
from test_authoring_outline_deck import ctx

FACTS = [{"id": f"F{at}", "kind": kind, "text": text, "quote": text, "role": "reference", "ref": "S1"} for at, (kind, text) in enumerate([
    ("method", "2단계는 검색과 CSV 내보내기를 구현한다."), ("role", "납품 책임자를 둔다."), ("instruction", "가격은 미결로 남긴다.")], 1)]
UNITS = [{"key": "a", "title": "사업 배경", "section_title": "사업의 이해"}, {"key": "b", "title": "수행 방법론", "section_title": "수행 방안"}, {"key": "c", "title": "수행 조직 및 역할", "section_title": "투입 조직"}]
GOOD = "검색 결과와 내려받은 CSV 파일의 건수를 나란히 대조할 것을 제안한다."


class Model:
    def __init__(self, *rows, error=None):
        self.rows, self.error, self.prompts = rows, error, []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return SimpleNamespace(data={"works": [{"fact": fact, "methods": [{"section": section, "text": text}]} for fact, section, text in self.rows]}, usage={}, model_id="m")


def made(*rows, **more):
    return design(ctx(), Model(*rows, **more), UNITS, FACTS)


def test_each_method_belongs_to_one_section_and_one_fact():
    assert made(("F1", "b", GOOD)) == [{"id": "M1", "section": "b", "facts": ["F1"], "text": GOOD}]


def test_only_work_is_designed():
    model = Model()
    design(ctx(), model, UNITS, FACTS)
    body = json.loads(model.prompts[0].user.split("[자료]\n")[1])
    assert [row["id"] for row in body["works"]] == ["F1", "F2"] and [row["key"] for row in body["sections"]] == ["b", "c"]
    assert body["rules"] == ["가격은 미결로 남긴다."]


def test_empty_or_invented_methods_are_not_used():
    bad = ["검색을 3회 되풀이해 확인할 것을 제안한다.", "2단계에서 검색과 CSV 내보내기를 구현할 것을 제안한다.", "두 작업이 이어지는 흐름을 중심으로 방향을 잡을 것을 제안한다.",
           "찾는 시간을 단축할 것을 제안한다.", "검색 조건을 바르게 살핀다는 뜻이다"]
    assert made(*[("F1", "b", text) for text in bad]) == []
    assert made(("F9", "b", GOOD)) == [] and made(("F3", "b", GOOD)) == []


def test_a_method_for_an_unknown_section_goes_where_methods_belong():
    assert made(("F1", "없음", GOOD))[0]["section"] == "b" and made(("F1", "수행 방법론", GOOD))[0]["section"] == "b"


def test_the_same_method_is_used_once_and_a_section_is_not_flooded():
    assert len(made(("F1", "b", GOOD), ("F1", "c", GOOD))) == 1
    many = ["표제가 비어 있는 줄을 따로 모아 볼 것을 제안한다.", "저자명 띄어쓰기를 한 가지로 맞출 것을 제안한다.", "쉼표가 든 값을 따옴표로 감쌀 것을 제안한다.", "열 이름을 견본 파일에 먼저 적을 것을 제안한다.",
            "빈 검색어를 넣었을 때 안내 글을 띄울 것을 제안한다.", "한글이 깨지는지 두 프로그램에서 열어 볼 것을 제안한다."]
    assert len(made(*[("F1", "b", text) for text in many])) == 4


def test_nothing_is_designed_when_the_model_fails():
    assert made(error=StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503)) == []


def test_a_work_named_by_its_text_is_the_same_work():
    """모델이 번호 대신 할 일의 글을 적어도 방법을 버리지 않는다(실제로 네 문서의 방법 105개가 모두 버려졌다)."""
    assert made(("2단계는 검색과 CSV 내보내기를 구현한다.", "b", GOOD))[0]["facts"] == ["F1"]
    assert made(("F1 2단계는 검색과 CSV 내보내기를 구현한다", "b", GOOD))[0]["facts"] == ["F1"]
    assert made(("없는 일을 한다.", "b", GOOD)) == []


def test_every_work_gets_its_first_method_before_any_gets_a_second():
    texts = ["표제가 비어 있는 줄을 따로 모아 볼 것을 제안한다.", "저자명 띄어쓰기를 한 가지로 맞출 것을 제안한다.", "쉼표가 든 값을 따옴표로 감쌀 것을 제안한다.", "열 이름을 견본 파일에 먼저 적을 것을 제안한다.", "빈 검색어를 넣었을 때 안내 글을 띄울 것을 제안한다."]
    out = made(*[("F1", "b", text) for text in texts[:4]], ("F2", "b", texts[4]))
    assert len(out) == 4 and [row["facts"] for row in out].count(["F2"]) == 1


def test_a_long_section_takes_more_methods():
    texts = ["표제가 비어 있는 줄을 따로 모아 볼 것을 제안한다.", "저자명 띄어쓰기를 한 가지로 맞출 것을 제안한다.", "쉼표가 든 값을 따옴표로 감쌀 것을 제안한다.", "열 이름을 견본 파일에 먼저 적을 것을 제안한다.", "빈 검색어를 넣었을 때 안내 글을 띄울 것을 제안한다.", "한글이 깨지는지 두 프로그램에서 열어 볼 것을 제안한다."]
    units = [{**unit, "target_chars": 864} for unit in UNITS]
    assert len(design(ctx(), Model(*[("F1", "b", text) for text in texts]), units, FACTS)) == 6


def test_a_method_is_told_as_a_thing_to_do():
    assert made(("F1", "b", "검색 결과와 내려받은 CSV 파일의 건수를 나란히 대조하는 방법을 제안한다."))[0]["text"] == GOOD


def test_the_frame_of_the_old_proposal_is_not_designed_next_to_the_steps_of_the_rfp():
    """제안요청서의 네 단계 옆에 참고 제안서의 「3단계 구조를 유지」하는 방법을 쓰면 원문 조건과 어긋난다(실제 결과)."""
    frame = {"id": "F8", "kind": "method", "text": "구조를 유지한다.", "quote": "Retain the three-phase structure, milestone table and acceptance checklist.", "role": "reference", "ref": "S2"}
    rfp = {"id": "F9", "kind": "requirement", "text": "재고 검토, 시범 운영, 검증 단계를 거친다.", "quote": "Delivery: inventory review, pilot, validation.", "role": "rfp", "ref": "S1"}
    method = "단계마다 들어올 파일과 나갈 파일의 이름을 표에 적을 것을 제안한다."
    assert design(ctx(), Model(("F8", "b", method)), UNITS, [*FACTS, rfp, frame]) == []
    assert len(design(ctx(), Model(("F8", "b", method)), UNITS, [*FACTS, frame])) == 1


def test_an_answer_of_the_wrong_shape_designs_nothing():
    for data in ({"works": "없음"}, {"works": 3}, {"works": [{"fact": "F1", "methods": [{"section": ["b"], "text": 3}]}]}, ["works"], None):
        model = SimpleNamespace(generate=lambda *_args, data=data, **_options: SimpleNamespace(data=data, usage={}, model_id="m"))
        assert design(ctx(), model, UNITS, FACTS) == []
