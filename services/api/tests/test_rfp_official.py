"""제안요청서의 요구사항 상세표(고유번호·명칭·세부내용)에서 요구사항 뽑기."""
from __future__ import annotations

from types import SimpleNamespace

from daon2_user_api.authoring.rfp import official_requirements, scan_requirements
from daon2_user_api.studio_source_reader import SourceSection, SourceText

NAMES = ["근거기반질의응답", "문서사전검토", "회의록작성", "자료수집", "권한관리", "기록보관"]


def block(number: int, name: str, *details: str) -> str:
    return "\n".join(["요구사항분류", "기능요구사항", "요구사항고유번호", f"SFR-{number:03d}", "요구사항명칭", name, "요구사항", "상세설명", "정의",
                      f"{name} 기능", "세부내용", *(details or ("❍반드시 이력을 남겨야 한다", "- 결과를 제공해야 한다")), "산출정보", "개발산출물"])


def source(*pages: str, name: str = "요청서.pdf") -> SourceText:
    return SourceText("s", "v", name, tuple(SourceSection("v", None, "page", str(i), None, text) for i, text in enumerate(pages, 1)), False)


def rfp(*extra: str) -> SourceText:
    listed = "\n".join(["나. 요구사항목록", "요구사항분류", "고유번호", "요구사항명칭", *(line for n, name in enumerate(NAMES, 1) for line in (f"SFR-{n:03d}", name)),
                        "SFR-007", "목록에만있는요구"])
    return source(listed, *(block(n, name) for n, name in enumerate(NAMES, 1)), *extra)


class Llm:
    def __init__(self, reply=None):
        self.prompts, self.reply = [], reply

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(data=self.reply(prompt) if callable(self.reply) else {})


def scan(sources, llm):
    return scan_requirements(sources, llm, None, budget_chars=1000)


def test_each_official_number_is_one_requirement():
    rows, warnings = scan([rfp()], Llm())
    assert warnings == [] and [row["id"] for row in rows] == [f"SFR-{n:03d}" for n in range(1, 8)]
    assert rows[0]["text"] == "근거기반질의응답: 근거기반질의응답 기능 ❍반드시 이력을 남겨야 한다 - 결과를 제공해야 한다"
    assert rows[6]["text"] == "목록에만있는요구"
    assert all(row["source_name"] == "요청서.pdf" and row["mandatory"] for row in rows)


def test_a_block_may_run_over_a_page_and_its_name_over_two_lines():
    first = "\n".join(["요구사항고유번호", "SFR-010", "요구사항명칭", "지식데이터범위", "수립", "요구사항", "상세설명", "정의", "앞쪽 설명", "- 31 -"])
    rows = official_requirements(rfp(first, "뒤쪽 설명\n산출정보\n보고서"))
    assert next(row for row in rows if row["id"] == "SFR-010")["text"] == "지식데이터범위 수립: 앞쪽 설명 뒤쪽 설명"


def test_labels_and_values_on_one_line():
    pages = [f"요구사항 고유번호 | PER-{n:03d}\n요구사항 명칭 | 응답 시간 {n}\n세부내용 | {n}초 이내" for n in range(1, 7)]
    rows = official_requirements(source(*pages))
    assert [(row["id"], row["text"]) for row in rows][:2] == [("PER-001", "응답 시간 1: 1초 이내"), ("PER-002", "응답 시간 2: 2초 이내")]


def test_few_numbers_keep_the_old_way():
    text = block(1, NAMES[0])
    assert official_requirements(source(text)) == []
    rows, _ = scan([source(text)], Llm())
    assert any("이력을 남겨야 한다" in row["text"] for row in rows)


def test_names_get_their_spaces_back_only_when_the_letters_are_the_same():
    llm = Llm(lambda prompt: {"names": [{"id": "SFR-001", "text": "근거 기반 질의응답"}, {"id": "SFR-002", "text": "문서 사후 검토"}, {"id": "X", "text": "y"}]})
    rows, _ = scan([rfp()], llm)
    assert rows[0]["text"].startswith("근거 기반 질의응답: ") and rows[1]["text"].startswith("문서사전검토: ")
    assert len(llm.prompts) == 1
    assert [row["id"] for row in scan([rfp()], Llm(RuntimeError()))[0]][0] == "SFR-001"


def test_another_file_without_numbers_is_still_read():
    rows, _ = scan([rfp(), source("교육을 반드시 2회 실시해야 한다.", name="특수조건.pdf")], Llm())
    assert len(rows) == 8 and rows[-1]["source_name"] == "특수조건.pdf" and rows[-1]["id"].startswith("REQ-")


# ---------------------------------------------------------------- 번호가 겹치거나 모양이 다른 파일

def by_id(rows):
    return {row["id"]: row["text"] for row in rows}


def test_the_same_number_in_two_files_keeps_both_contents():
    other = source(*(block(n, f"다른업무{n}", f"전혀 다른 {n}번째 내용") for n in range(1, 7)), name="추가.pdf")
    rows, _ = scan([rfp(), other], Llm())
    assert len(rows) == 13 and len({row["id"] for row in rows}) == 13
    assert all(any(f"다른업무{n}" in row["text"] for row in rows) for n in range(1, 7))
    assert len(scan([rfp(), rfp()], Llm())[0]) == 7  # 같은 내용은 한 번만


def test_a_detailed_number_beats_a_name_only_number_of_another_file():
    other = source(*(block(n, f"목록에만있는요구{n}" if n != 7 else "목록에만있는요구", "자세한 내용") for n in range(7, 13)), name="추가.pdf")
    rows, _ = scan([rfp(), other], Llm())
    assert "자세한 내용" in by_id(rows)["SFR-007"] and len(rows) == 12


def test_a_repeated_head_continues_the_same_requirement():
    first = block(9, "이어지는요구", "앞부분")
    for head in ("요구사항고유번호 SFR-009\n뒷부분", "요구사항고유번호\nSFR-009\n요구사항명칭\n이어지는요구\n세부내용\n뒷부분"):
        text = by_id(official_requirements(rfp(first.split("\n산출정보")[0], head)))["SFR-009"]
        assert "앞부분 뒷부분" in text and "고유번호" not in text


def test_two_contents_under_one_number_are_both_kept():
    rows, _ = scan([rfp(block(9, "첫째요구", "가나다"), block(9, "둘째요구", "라마바"))], Llm())
    assert any("첫째요구" in row["text"] for row in rows) and any("둘째요구" in row["text"] for row in rows)


def test_a_number_inside_the_details_does_not_cut_them():
    text = by_id(official_requirements(rfp(block(9, "참조요구", "다음 요구와 연계", "SFR-002", "이력을 5년 보관", "암호화한다"))))["SFR-009"]
    assert "이력을 5년 보관" in text and "암호화한다" in text


def test_other_shapes_of_numbers_are_read():
    more = [block(9, name, "내용").replace("SFR-009", number) for name, number in (("긴줄표", "SER–001"), ("한자리", "PER-1"), ("가지번호", "SFR-009-1"))]
    assert {"SER-001", "PER-1", "SFR-009-1"} <= set(by_id(official_requirements(rfp(*more))))


def test_names_and_labels_are_not_mixed_up():
    listed = "요구사항목록\nSFR-003\n이름 변경 이력 관리"
    details = [block(n, name) for n, name in enumerate(NAMES, 1)]
    details[0] = details[0].replace("세부내용", "상세내용").replace("상세설명\n정의\n", "")
    details[1] += "\n관련요구사항\nPER-001\n요구사항출처\n사업부서"
    found = by_id(official_requirements(source(listed, *details)))
    assert found["SFR-003"].startswith("회의록작성: ") and "PER-001" not in found
    assert found["SFR-001"].startswith("근거기반질의응답: ")


def test_a_list_in_another_file_is_not_added_again():
    other = source("\n".join(f"SFR-{n:03d} {name} 기능을 제공해야 한다" for n, name in enumerate(NAMES, 1)), name="목록.pdf")
    assert len(scan([rfp(), other], Llm())[0]) == 7
