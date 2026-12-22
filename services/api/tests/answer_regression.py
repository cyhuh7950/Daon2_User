"""실제 모델이 쓴 답을 채점하는 회귀 사례. 답 표의 칸마다 약관이 정한 값이 제자리에 있는지 본다.

실서버에서 받은 답 채점: python tests/answer_regression.py answers.jsonl
  한 줄에 {"q": 질문, "a": 답, "ev": 답에 쓴 원문}. ev가 있으면 원문에 그 값이 있는지도 함께 본다.
"""
from __future__ import annotations

import json
import re
import sys

CORRECT, PARTIAL, WRONG, MISSING = "맞음", "일부", "틀림", "없음"

# 금융소비자보호법 제46조와 표준약관의 청약철회 조항이 정한 값이다. 원문 문장은 옮기지 않는다.
WITHDRAWAL_COMPARISON = {
    "question": "청약철회와 계약취소, 계약해지의 차이를 표로 비교하고 각각 환급 기준을 설명해 주세요",
    "subject": r"청약\s*(의\s*)?철회",
    "checks": {
        "가능 기간": {
            "label": r"기간|시기|기한|언제까지", "not_label": r"효력발생|환급|반환|지급",
            "value": r"(증권|받은날|수령)[^,(]{0,8}(?<!\d)15일", "also": r"청약(을|일|한)[^증]{0,8}(?<!\d)30일",
            "wrong": r"\d+(영업)?일|효력|언제든",
            "source": r"받은날부터15일", "source_also": r"청약(을)?한날부터30일|청약일(로)?부터30일",
        },
        "효력 발생": {
            "label": r"효력", "not_label": r"제한|상실", "value": r"발송|보낸때|발신", "never": r"도달", "wrong": r"도달|접수|\d+(영업)?일",
            "source": r"발송한때(에)?[^.]{0,10}효력|효력[^.]{0,40}발송한때",
        },
        "환급 기한": {
            "label": r"환급|반환|돌려|비고", "not_label": r"^$", "value": r"접수[^,(]{0,8}(?<!\d)3영업일",
            "wrong": r"\d+영업일|(?<!\d)\d+일이내(에)?(반환|지급|환급|돌려)|^\d+일이내$",
            "source": r"접수(한날|일)부터3영업일",
        },
    },
}


def _squeeze(text: str) -> str:
    return re.sub(r"[\s*_`]|<br\s*/?>", "", text)


def tables(answer: str) -> list[list[list[str]]]:
    found: list[list[list[str]]] = [[]]
    for line in answer.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if found[-1]:
                found.append([])
            continue
        cells = [_squeeze(cell) for cell in line.strip("|").split("|")]
        if not all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            found[-1].append(cells)
    return [table for table in found if len(table) > 1]


def subject_cells(answer: str, subject: str) -> list[tuple[str, str]]:
    """대상(예: 청약철회)의 (항목 이름, 값). 대상이 열이든 행이든 읽는다."""
    pairs: list[tuple[str, str]] = []
    for table in tables(answer):
        head = table[0]
        # 「청약철회·취소 가능 기간」처럼 항목 이름에 대상이 들어간 칸은 대상 열이 아니다
        columns = [index for index, cell in enumerate(head) if index and re.search(subject, cell) and not re.search(r"기간|기한|시기|시점|효력|환급|기준", cell)]
        if columns:
            pairs += [(row[0], row[columns[0]]) for row in table[1:] if len(row) > columns[0]]
        else:
            rows = [row for row in table[1:] if any(re.search(subject, cell) for cell in row[:2])]  # 첫 열이 번호일 수 있다
            pairs += [(name, value) for row in rows for name, value in zip(head[1:], row[1:])]
    return pairs


def grade(answer: str, case: dict = WITHDRAWAL_COMPARISON) -> dict[str, str]:
    cells = subject_cells(answer, case["subject"])
    result = {}
    for name, check in case["checks"].items():
        texts = [value for label, value in cells if re.search(check["label"], label) and not re.search(check["not_label"], label)]
        good = [text for text in texts if re.search(check["value"], text) and not ("never" in check and re.search(check["never"], text))]
        if good:
            whole = "also" not in check or any(re.search(check["also"], text) for text in good)
            result[name] = CORRECT if whole else PARTIAL
        else:
            result[name] = WRONG if any(re.search(check["wrong"], text) for text in texts) else MISSING
    return result


def in_source(evidence: str, case: dict = WITHDRAWAL_COMPARISON) -> dict[str, bool]:
    """답에 쓴 원문에 그 값이 실제로 있는지 본다."""
    text = _squeeze(evidence)
    return {name: all(re.search(check[key], text) is not None for key in ("source", "source_also") if key in check)
            for name, check in case["checks"].items()}


def main(path: str) -> int:
    failed = seen = 0
    with open(path, encoding="utf-8") as lines:
        for line in lines:
            if not line.startswith("{"):
                continue
            item = json.loads(line)
            if item.get("q") != WITHDRAWAL_COMPARISON["question"]:
                continue
            grades, source = grade(item["a"]), in_source(item.get("ev") or "")
            seen += 1
            failed += set(grades.values()) != {CORRECT}
            print(item.get("at", ""), " ".join(f"{name}={grades[name]}(원문 {'있음' if source[name] else '없음'})" for name in grades))
    print(f"답 {seen}건 중 세 항목이 모두 맞은 답 {seen - failed}건")
    return 0 if seen and not failed else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main(sys.argv[1]))
