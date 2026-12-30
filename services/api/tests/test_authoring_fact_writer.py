"""제안서 소목차 작성(WO-N16): 문장마다 사실·제안을 나누고, 사실은 근거와 대조하고, 배정한 사실은 빠지지 않는다."""
import json
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.fact_writer import FactTask, write_facts
from daon2_user_api.studio_workspace import StudioError
from test_authoring_outline_deck import ctx


def fact(number, text, role="rfp", **more):
    return {"id": f"F{number}", "kind": "requirement", "text": text, "quote": text, "ref": {"rfp": "S1", "reference": "S2"}.get(role), "role": role, "mandatory": role == "rfp",
            "requirement_id": None, **more}


SCAN, SEARCH, WEEKLY = fact(1, "카탈로그 기록 240건을 전산화한다."), fact(2, "제목으로 검색한다."), fact(3, "주간 시연을 진행한다.", "reference")


def line(text, *facts, kind="fact"):
    return {"kind": kind, "text": text, "facts": list(facts)}


class Model:
    """drafts: 쓰기 답(부를 때마다 하나씩). wrong: 문장 조각 → 근거에 없는 부분. gone: 본문에 없다고 할 사실 글 조각."""

    def __init__(self, *drafts, wrong=None, gone=(), repair=None):
        self.drafts, self.wrong, self.gone, self.repair, self.prompts = list(drafts), wrong or {}, gone, repair, []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if prompt.schema_name == "authoring_fact_unit":
            draft = self.drafts.pop(0)
            if isinstance(draft, Exception):
                raise draft
            data = {"paragraphs": [{"sentences": rows} for rows in draft], "open_items": [], "summary": "요약", "terms": []}
        elif prompt.schema_name == "authoring_meaning_check":
            rows, out = json.loads(prompt.user.split("[확인할 문장]\n")[1]), []
            for row in rows:
                missing = next((v for k, v in self.wrong.items() if k in row["text"]), "")
                missing = missing or next(("빠짐" for part in self.gone if part in row["text"] and "본문" in row["refs"]), "")
                source = prompt.user.split(f'<source id="{row["refs"][0]}">\n')[1].split("\n</source>")[0]
                out.append({"no": row["no"], "quotes": [source], "missing": missing, "verdict": "partial" if missing else "supported"})
            data = {"results": out}
        else:
            data = {"sentences": self.repair(json.loads(prompt.user.split("[고칠 문장]\n")[1])) if self.repair else []}
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="F", connection_short_code="F")


def write(model, facts=(SCAN, SEARCH), **more):
    task = FactTask(title="추진 범위", place="사업 개요", purpose="", target_chars=400, facts=list(facts), **more)
    return write_facts(ctx(), model, task)


def texts(result):
    return [s["text"] for p in result["paragraphs"] for s in p["sentences"]]


FULL = [[line("카탈로그 기록 240건을 전산화한다.", "F1"), line("제목으로 검색한다.", "F2")]]


def test_sentences_keep_their_kind_and_the_paragraph_carries_the_source():
    result = write(Model([[*FULL[0], line("전산화한 기록은 표본을 뽑아 다시 확인할 것을 제안한다.", "F1", kind="plan")]]))
    assert result["paragraphs"] == [{"text": "카탈로그 기록 240건을 전산화한다. 제목으로 검색한다. 전산화한 기록은 표본을 뽑아 다시 확인할 것을 제안한다.", "refs": ["S1"],
                                     "sentences": [{"kind": "fact", "text": "카탈로그 기록 240건을 전산화한다.", "facts": ["F1"]}, {"kind": "fact", "text": "제목으로 검색한다.", "facts": ["F2"]},
                                                   {"kind": "plan", "text": "전산화한 기록은 표본을 뽑아 다시 확인할 것을 제안한다.", "facts": ["F1"]}]}]
    assert result["open_items"] == []


def test_a_sentence_with_something_the_source_does_not_say_is_rewritten():
    model = Model([[line("전문 사서 팀이 카탈로그 기록 240건을 전산화한다.", "F1"), line("제목으로 검색한다.", "F2")]], wrong={"전문 사서": "전문 사서 팀이"},
                  repair=lambda rows: [{"no": row["no"], "parts": [line("카탈로그 기록 240건을 전산화한다.", "F1")]} for row in rows])
    result = write(model)
    assert texts(result) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]
    asked = json.loads(next(p for p in model.prompts if p.schema_name == "authoring_fact_repair").user.split("[고칠 문장]\n")[1])
    assert len(asked) == 1 and "전문 사서 팀이" in asked[0]["why"]


def test_a_sentence_that_stays_wrong_is_replaced_by_the_checked_fact():
    model = Model([[line("전문 사서 팀이 카탈로그 기록 240건을 전산화한다.", "F1"), line("제목으로 검색한다.", "F2")]], wrong={"전문 사서": "전문 사서 팀이"})
    assert texts(write(model)) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


@pytest.mark.parametrize("text", ["카탈로그 기록 250건을 전산화한다.", "카탈로그 기록 240건을 3일 안에 전산화한다."])
def test_a_number_the_fact_does_not_have_never_stays(text):
    assert texts(write(Model([[line(text, "F1"), line("제목으로 검색한다.", "F2")]]))) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


def test_only_the_rfp_can_be_named_as_the_source_of_a_demand():
    result = write(Model([[line("제안요청서는 주간 시연을 요구한다.", "F3")]]), facts=[WEEKLY])
    assert texts(result) == ["주간 시연을 진행한다."]
    kept = write(Model([[line("제안요청서는 카탈로그 기록 240건의 전산화를 요구한다.", "F1")]]), facts=[SCAN])
    assert texts(kept) == ["제안요청서는 카탈로그 기록 240건의 전산화를 요구한다."]


def test_facts_from_different_sources_are_not_joined_in_one_sentence():
    model = Model([[line("카탈로그 기록 240건을 전산화하고 주간 시연을 진행한다.", "F1", "F3")]])
    assert texts(write(model, facts=[SCAN, WEEKLY])) == ["카탈로그 기록 240건을 전산화한다.", "주간 시연을 진행한다."]


def test_an_assigned_fact_left_out_is_put_back():
    assert "제목으로 검색한다." in texts(write(Model([[line("카탈로그 기록 240건을 전산화한다.", "F1")]])))


def test_a_requirement_said_only_in_part_is_put_back_whole():
    """「240건」만 말하고 전산화를 빠뜨린 문장은 필수 요구를 반영한 것이 아니다."""
    model = Model([[line("작업 대상은 카탈로그 기록 240건이다.", "F1"), line("제목으로 검색한다.", "F2")]], gone=["전산화한다"])
    assert texts(write(model)) == ["작업 대상은 카탈로그 기록 240건이다.", "카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


def test_a_new_plan_must_read_as_a_proposal():
    model = Model([[*FULL[0], line("검토팀이 매일 결과를 확인한다.", kind="plan")]],
                  repair=lambda rows: [{"no": rows[0]["no"], "parts": [line("검토팀이 결과를 확인할 것을 제안한다.", kind="plan")]}])
    assert texts(write(model))[-1] == "검토팀이 결과를 확인할 것을 제안한다."
    dropped = write(Model([[*FULL[0], line("검토팀이 매일 결과를 확인한다.", kind="plan")]]))
    assert texts(dropped) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]
    assert dropped["open_items"] == ["확인 필요: 검토팀이 매일 결과를 확인한다."]


def test_a_plan_does_not_bring_new_numbers():
    result = write(Model([[*FULL[0], line("표본 50건을 다시 확인할 것을 제안한다.", kind="plan")]]))
    assert "50" not in " ".join(texts(result))


def test_a_sentence_already_written_in_an_earlier_section_is_not_repeated():
    said = "카탈로그 기록을 검토한 뒤 검색 기능과 내보내기 기능을 차례로 구현하고 표본으로 인수를 확인할 것을 제안한다."
    result = write(Model([[*FULL[0], line(said, kind="plan")]]), earlier=[said])
    assert said not in texts(result) and result["open_items"] == []


def test_a_section_without_facts_is_open_instead_of_invented():
    result = write(Model([[]]), facts=[])
    assert result["paragraphs"] == [] and result["open_items"] == ["추진 범위: 확인된 자료가 없습니다."]


def test_a_failed_call_returns_nothing_so_the_old_way_is_used():
    assert write(Model(StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503), StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503))) is None
