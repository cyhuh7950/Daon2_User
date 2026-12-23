"""제안서 장표 기획·쓰기의 모델 호출(설계 2026-12-14 제안서 템플릿 장표 §4.2~4.6). 규칙과 검사는 `sheet_story`."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ..studio_context_builder import Passage, build_pack
from ..studio_source_reader import SourceText
from ..studio_v2_generation import GenerationContext
from ..studio_workspace import StudioError
from .number_check import MASK, NUMBERS_FLAG, NumberCheck, ground_table, mask_plan, note_masked
from .outline import ancestors
from .pptx_sheet_deck import named_requirements
from .sheet_catalog import SheetBook, view_of
from .sheet_evidence import BUSINESS, COMMON, Evidence, content_kind, is_past_proposal
from .sheet_story import (SAMPLE_FLAG, Written, answer_cells, body_text, check_sheets, cut_cells, given_answers, long_cells, mark_pending, nameless, official, sheet_answer_prompt,
                          sheet_plan_prompt, sheet_rows_prompt, sheet_tighten_prompt, sheet_write_prompt, short_prompt, short_texts, shorter_cells, smaller_sheet, tightened,
                          validate_sheet_plan, with_answers, with_cells, with_tables)
from .storyline import grounded_terms, storyline_chunks
from .style_profile import _REFERENCE_PARTY

REWRITES = 2
CELLS_PER_ASK = 10  # 한 번에 줄일 표 칸 수(많으면 글자 수를 지키지 못한다)
ASKS = 3  # 넘친 표 하나를 한 차례 줄일 때 묻는 횟수
ANSWERS = 2  # 답이 빠진 요구를 다시 묻는 횟수
SHORTEN = (0.9, 0.7)  # 한 쪽을 넘친 표를 다시 물을 때 쓰게 할 글자 수(한 쪽에 들어가는 글자 수의 비율)
TIGHTEN = (0.7, 0.5)  # 넘친 칸만 다시 물을 때 쓰게 할 글자 수(칸에 들어가는 글자 수의 비율)
_LOG = logging.getLogger(__name__)


def unit_kind(session: Mapping[str, Any], unit: Mapping[str, Any]) -> str:
    """단위가 공통 내용인지 업무 내용인지: 작성자가 목차에서 정한 값, 없으면 제목으로 판단."""
    outline = session.get("outline") or []
    item = next((row for row in outline if row["key"] == unit.get("outline_key")), None)
    if item is None:
        return content_kind([unit.get("title") or ""])
    if item.get("content_kind") in (COMMON, BUSINESS):
        return str(item["content_kind"])
    return content_kind([item["title"], *(row["title"] for row in ancestors(outline, item["key"]))])


def sentence_end(profile: Mapping[str, Any] | None) -> str:
    """학습한 기존 제안서가 주로 쓰는 문장 끝(nida·da). 섞어 쓰거나 모르면 빈 글."""
    endings = ((profile or {}).get("stats") or {}).get("endings") or {}
    return next((key for key in ("nida", "da") if float(endings.get(key) or 0) >= 0.6), "")


def sheet_neighbours(session: Mapping[str, Any], unit: Mapping[str, Any]) -> tuple[list[int], list[str]]:
    """(같은 장 안 앞 잎들의 장표 번호, 다른 잎의 소제목). 장이 바뀌면 장 구분이 끼므로 이어지지 않는다."""
    units = list(session.get("units") or [])
    at = next((i for i, other in enumerate(units) if other.get("key") == unit.get("key")), len(units))
    sheets = [row["sheet"] for other in units[:at] if other.get("section_key") == unit.get("section_key")
              for row in other.get("slides") or [] if isinstance(row.get("sheet"), int)]
    used = [str(row["headline"]) for other in units if other.get("key") != unit.get("key")
            for row in other.get("slides") or [] if row.get("headline")]
    return sheets, used


_NO_PROFILE = re.compile(r"[\s\-.]*(?:없음|없습니다|미정|해당\s*없음|모름)?[\s\-.]*")
# 요청 글의 (주)는 발주처나 「기간(주)」일 수 있어 제안사라고 말한 것만 본다
_SAID_COMPANY = re.compile(r"(?:회사명|제안사(?:명)?|업체명|상호)\s*[:：|\t]\s*[^\s,/|]{2,}"
                           r"|(?:제안사|당사|우리\s*회사|저희\s*회사)(?:는|은|명은)?\s*(?:㈜|\(주\)|주식회사)\s*[가-힣A-Za-z]{2,}")


def company_known(session: Mapping[str, Any]) -> bool:
    """작성자가 제안사 정보를 주었는가(입력 칸 또는 요청 글의 회사명)."""
    profile = (session.get("inputs") or {}).get("proposer_profile")
    if isinstance(profile, str) and not _NO_PROFILE.fullmatch(profile):
        return True
    return bool(_SAID_COMPANY.search(str(session.get("request_text") or "")))


NAME_CHARS = 30


def used_names(session: Mapping[str, Any], unit: Mapping[str, Any], batch: Sequence[Mapping[str, Any]]) -> dict[int, dict[str, set[str]]]:
    """지금 쓰는 장을 뺀 모든 장표에서 칸마다 쓴 짧은 이름(장표 번호 → 칸 번호 → 이름)."""
    now = {row["slide_no"] for row in batch}
    found: dict[int, dict[str, set[str]]] = {}
    for other in session.get("units") or []:
        for row in other.get("slides") or []:
            if not isinstance(row.get("sheet"), int) or (other.get("key") == unit.get("key") and row.get("slide_no") in now):
                continue
            for name, text in ((row.get("values") or {}).get("cells") or {}).items():
                if len(text) <= NAME_CHARS:
                    found.setdefault(row["sheet"], {}).setdefault(name, set()).add(text)
    return found


@dataclass
class SheetWriter:
    """한 작업(장표 덱 하나)에서 쓰는 장표 기획·쓰기."""
    ctx: GenerationContext
    llm: Any
    book: SheetBook
    rfp: Sequence[SourceText]
    references: Sequence[SourceText]
    ref_offset: int  # 기존 제안서 구간 번호가 시작하는 자리(제안요청서 구간 수)
    context_chars: int
    anonymize: Callable[[Passage], Passage]
    questions: Mapping[str, str]  # 작성자 입력 key → 물은 말

    def _ask(self, prompt: Any) -> Any:
        self.ctx.cancel_check()
        return self.llm.generate(self.ctx.context, prompt, cancel_check=self.ctx.cancel_check)

    # ------------------------------------------------------------ 기획

    def plan(self, current: Mapping[str, Any], unit: Mapping[str, Any], n: int, *, label: str, overview: str,
             glossary: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """장표 n장의 기획. 많으면 나눠 묻고, 어긋나면 한 번 다시 물은 뒤 서버가 고친 기획을 쓴다. 공급자 장애만 올린다."""
        texts = {str(row["id"]): str(row.get("text") or "") for row in current.get("requirements") or []}
        needs = [(str(name), texts[str(name)]) for name in unit.get("requirement_ids") or [] if str(name) in texts]
        sheets, used = sheet_neighbours(current, unit)
        book = self.book.for_topic([label, unit.get("title") or ""], company_known=company_known(current))
        deck = [row["sheet"] for other in current.get("units") or [] if other.get("key") != unit.get("key")
                for row in other.get("slides") or [] if isinstance(row.get("sheet"), int)]
        chunks = storyline_chunks(n)
        rows: list[dict[str, Any]] = []
        for start, size in chunks:
            share = needs[start * len(needs) // n:(start + size) * len(needs) // n] if len(chunks) > 1 else needs
            options = {"previous_sheets": [*sheets, *(row["sheet"] for row in rows)], "used_headlines": [*used, *(row["headline"] for row in rows)]}
            check = {"unit": unit, "requirement_ids": [name for name, _ in share], "start": start, "total": n, **options}
            best: tuple[list[dict[str, Any]], list[str]] | None = None
            failure: StudioError | None = None
            for _ in range(2):
                prompt = sheet_plan_prompt(unit, size, book, label=label, overview=overview, glossary=glossary, requirements=share,
                                           violations=best[1] if best else (), part=(start + 1, start + size, n) if len(chunks) > 1 else None,
                                           deck_sheets=[*deck, *(row["sheet"] for row in rows)], **options)
                try:
                    data = self._ask(prompt).data
                except StudioError as error:
                    if error.code != "STUDIO_VALIDATION_FAILED":
                        failure = error
                        continue
                    data = None
                found = validate_sheet_plan(data, size, book, **check)
                if best is None or len(found[1]) < len(best[1]):
                    best = found
                if not found[1]:
                    break
            if best is None:
                assert failure is not None
                raise failure
            for offset, row in enumerate(best[0], 1):
                row["slide_no"] = start + offset
            rows += best[0]
        return rows

    # ------------------------------------------------------------ 쓰기

    def evidence(self, current: Mapping[str, Any], unit: Mapping[str, Any], kind: str, question: str,
                 material: Sequence[Mapping[str, Any]]) -> Evidence:
        """공통 항목은 기존 제안서에, 업무 항목은 제안요청서에 더 많은 자리를 준다."""
        past_share = 2 / 3 if kind == COMMON else 1 / 3
        found = Evidence()
        past_rows = [row for row in material if is_past_proposal(str(row.get("heading") or ""))]
        has_past = bool(self.references or past_rows)
        if self.rfp:
            pack = build_pack(self.rfp, budget_chars=int(self.context_chars * (1 - past_share if has_past else 1)), focus=question,
                              stable_ref_offset=0)
            found.rfp = [(p.ref, p.text) for p in pack.passages]
        if self.references:
            pack = build_pack(self.references, budget_chars=int(self.context_chars * (past_share if self.rfp else 1)), focus=question,
                              stable_ref_offset=self.ref_offset)
            found.past = [(p.ref, self.anonymize(p).text) for p in pack.passages]
        found.past += [(str(row["ref"]), _REFERENCE_PARTY.sub("", str(row.get("text") or ""))) for row in past_rows]
        found.knowledge = [(str(row["ref"]), str(row.get("text") or "")) for row in material if row not in past_rows]
        found.allowed = [section.text for source in self.rfp for section in source.sections]
        found.allowed += [str(current.get("request_text") or ""), *(text for _, text in found.knowledge), *self._inputs(current).values()]
        found.allowed += [f"{row.get('id') or ''} {row.get('text') or ''}" for row in current.get("requirements") or []]
        found.own = [str(current.get("request_text") or ""), *self._inputs(current).values()]
        found.request = [*(section.text for source in self.rfp for section in source.sections), *found.own]
        found.old = [section.text for source in self.references for section in source.sections]
        found.old += [str(row.get("text") or "") for row in past_rows]
        if not self.book.guide:  # 실제 제안서를 템플릿으로 쓰면 장표에 남은 글도 옛 사업의 글이다
            found.old += [cell.text for sheet in self.book.sheets for cell in sheet.all_cells()]
        return found

    @staticmethod
    def _inputs(current: Mapping[str, Any]) -> dict[str, str]:
        return {str(name): value.strip() for name, value in (current.get("inputs") or {}).items() if isinstance(value, str) and value.strip()}

    def write(self, current: Mapping[str, Any], unit: Mapping[str, Any], batch: Sequence[dict[str, Any]], *, label: str, overview: str,
              glossary: Sequence[Mapping[str, Any]], gather: Callable[[str], list[dict[str, Any]]]
              ) -> tuple[dict[int, Written], list[Any], tuple[str, str, str]]:
        """장표 묶음 하나. 어긋난 장표만 다시 쓰고(비었거나 예시를 옮겼거나 넘친 장은 두 번까지), 덜 비고 고칠 점이 적은 쪽을 쓴다. 절반 이상 빈 장은 칸이 더 적은 장표로 바꿔 다시 쓴다.
        (장표 번호 → 결과, 모델이 준 용어, 공급자). 첫 호출의 실패는 그대로 올린다(묶음 실패)."""
        kind = unit_kind(current, unit)
        needs = {str(row["id"]): str(row.get("text") or "") for row in current.get("requirements") or []}
        topic = " / ".join(f"{row['headline']} {row.get('needs') or ''}".strip() for row in batch)
        asked = " ".join(needs.get(name, "") for row in batch for name in row.get("requirements") or [])
        evidence = self.evidence(current, unit, kind, f"{unit['title']} {topic} {asked}".strip(), gather(topic))
        numbers = evidence.numbers = NumberCheck([label, overview, *evidence.allowed, *(str(row.get("title") or "") for row in current.get("outline") or [])])
        evidence.past = [(ref, numbers.old_text(text)) for ref, text in evidence.past]  # 문체·방법만 참고하게 옛 수치를 뺀다
        mask_plan(batch, numbers)
        unit = {**unit, "purpose": numbers.without(str(unit.get("purpose") or ""))}
        options = {"unit": unit, "label": label, "overview": overview, "glossary": glossary, "evidence": evidence, "kind": kind,
                   "author_input": "\n".join(f"- {self.questions.get(name, name)}\n{value}" for name, value in self._inputs(current).items()),
                   "requirements": needs, "has_rfp": bool(self.rfp), "ending": sentence_end(current.get("style_profile"))}
        evidence.company_known = company_known(current)
        used = used_names(current, unit, batch)
        options["used"] = used
        shrink = self.book.for_topic([label, unit.get("title") or ""], company_known=evidence.company_known)
        generation = self._ask(sheet_write_prompt(batch, self.book, **options))
        terms = list(_terms(generation.data))
        done = check_sheets(generation.data, batch, self.book, evidence, kind=kind, used=used)
        sheets = {int(row["slide_no"]): row["sheet"] for row in [*(unit.get("slides") or []), *batch] if isinstance(row.get("sheet"), int) and row.get("slide_no")}
        for turn in range(REWRITES):
            again, issues = [], []
            for row in batch:
                found = done.get(int(row["slide_no"]))
                if found is not None and (not found.issues or (turn and not (found.empty or found.sparse or found.copied or found.long or found.wrong or found.unanswered))):
                    continue
                if found is None:
                    again.append(row)
                    issues.append(f"{row['slide_no']}번 장표가 없습니다")
                    continue
                number = int(row["slide_no"])
                smaller = smaller_sheet(shrink, found, {sheets[near] for near in (number - 1, number + 1) if near in sheets},
                                        answers=bool(official(row.get("requirements")))) \
                    if found.sparse and not found.copied else None
                sheets[number] = found.sheet if smaller is None else smaller
                row = {**row, "sheet": found.sheet}
                again.append(row if smaller is None else {**row, "sheet": smaller})
                issues += [*found.issues, *found.notes] if smaller is None else \
                    [f"{row['slide_no']}번 장표: 내용이 적어 칸이 더 적은 장표로 바꿨습니다. 새 spec의 칸에 맞춰 다시 쓰세요"]
            if not again:
                break
            try:
                second = self._ask(sheet_write_prompt(again, self.book, **options, violations=issues))
            except StudioError:
                _LOG.warning("AUTHORING_SHEET_REWRITE_FAILED")  # 앞 답을 쓴다
                break
            for number, found in check_sheets(second.data, again, self.book, evidence, kind=kind, used=used).items():
                before = done.get(number)
                if before is None:
                    done[number] = found
                    continue
                choices = [found]
                if before.values["tables"] and before.sheet == found.sheet:  # 칸 글만 고치고 표를 빠뜨리거나 나쁘게 쓰기도 한다
                    row = next(row for row in again if int(row["slide_no"]) == number)
                    choices += check_sheets({"slides": [{**with_tables(found, before), "slide_no": number}]}, [row], self.book, evidence, kind=kind, used=used).values()
                best = min(choices, key=_worse)
                if _worse(best) < _worse(before):
                    done[number] = best
            terms += _terms(second.data)
        for row in batch:
            number = int(row["slide_no"])
            if number in done:
                done[number] = self._tighten(done[number], row, evidence, kind, used, needs)
                self._ground(done[number], numbers)
        provider = (getattr(generation, "provider_code", ""), getattr(generation, "model_id", ""), getattr(generation, "connection_short_code", ""))
        # 옛 제안서 구간은 넣지 않는다: 그 사업의 금액·기간·건수가 용어집으로 이번 제안서에 퍼진다
        return done, grounded_terms(terms, [label, overview, *evidence.allowed]), provider

    def _ground(self, found: Written, numbers: NumberCheck) -> None:
        """다시 써도 남은 근거 없는 숫자를 가리고 메모와 표시로 알린다(칸·표·대본)."""
        whole = "\n".join([str(found.slide["headline"]), body_text(found.values), found.slide.get("notes") or ""])
        values = {**found.values, "cells": {name: numbers.masked(text, whole) for name, text in found.values["cells"].items()},
                  "tables": {name: ground_table(table, numbers, whole) for name, table in found.values["tables"].items()}}
        notes = numbers.masked(found.slide.get("notes") or "", whole)
        texts = [str(found.slide["headline"]), body_text(values), notes]
        if not any(MASK in text for text in texts):
            return
        found.values = values
        found.slide = view_of(self.book.sheets[found.sheet], str(found.slide["headline"]), values, found.slide["refs"], note_masked(notes, texts))
        found.flags = list(dict.fromkeys([*found.flags, NUMBERS_FLAG]))

    def _tighten(self, found: Written, row: Mapping[str, Any], evidence: Evidence, kind: str, used: Mapping[int, Any],
                 needs: Mapping[str, str]) -> Written:
        """답이 빠진 요구를 채우고, 넘친 칸과 옛 회사 이름이 든 칸만 다시 물어 고친다. 그래도 남은 이름은 서버가 바꾸고 확인할 값으로 표시한다."""
        row = {**row, "sheet": found.sheet}

        def checked(item: Mapping[str, Any]) -> Written:
            return check_sheets({"slides": [{**item, "slide_no": int(row["slide_no"])}]}, [row], self.book, evidence, kind=kind, used=used)[int(row["slide_no"])]

        def kept(new: Written) -> bool:
            """고친 장에 앞 장에 없던 문제가 생기지 않았다."""
            return new.long <= found.long and new.sparse <= found.sparse and not set(new.flags) - set(found.flags) and not set(new.pending) - set(found.pending)

        def marked(new: Written) -> Written:
            if SAMPLE_FLAG in found.flags and SAMPLE_FLAG not in new.flags:  # 고쳐 놓은 값으로 다시 보면 표시가 빠진다
                new.flags.append(SAMPLE_FLAG)
            for value in found.pending:
                mark_pending(new, value)
            return new

        def shortened(texts: Mapping[Any, str]) -> Written:
            new = checked(with_cells(found, texts)) if texts else found
            if new is found or sum(new.spill.values()) > sum(found.spill.values()) or new.unanswered > found.unanswered or not kept(new):
                return found
            return marked(new)
        working = True
        for _ in range(ANSWERS):
            missing = [name for name in official(row.get("requirements")) if name not in named_requirements(body_text(found.values)) and name in named_requirements(name)]
            if not missing or not answer_cells(found, self.book):
                break
            try:
                answers = given_answers(self._ask(sheet_answer_prompt(row, found, self.book, missing, needs)).data, found, self.book, missing, needs)
                long = {name: text for name, (text, _, size) in answers.items() if len(text) > size}
                if long:
                    data = self._ask(short_prompt(row["headline"], [(name, int(answers[name][2] * SHORTEN[0]), text) for name, text in long.items()])).data
                    answers.update({name: (text, *answers[name][1:]) for name, text in short_texts(data, long).items()})
            except StudioError:
                _LOG.warning("AUTHORING_SHEET_ANSWER_FAILED")  # 앞 답을 쓴다
                working = False
                break
            for part in [answers, *({name: answer} for name, answer in answers.items())]:  # 한 칸의 답이 나쁘면 나머지만 따로 넣는다
                item = with_answers(found, part)
                new = found if item is None else checked(item)
                if new.unanswered < found.unanswered and kept(new):
                    found = marked(new)
                    if part is answers:
                        break
        for share in SHORTEN:
            cells = long_cells(found, self.book, share)[:CELLS_PER_ASK * ASKS] if found.spill and working else []
            texts: dict[Any, str] = {}
            for at in range(0, len(cells), CELLS_PER_ASK):
                part = cells[at:at + CELLS_PER_ASK]
                try:
                    texts.update(shorter_cells(self._ask(sheet_rows_prompt(row, found, part)).data, found, part))
                except StudioError:
                    _LOG.warning("AUTHORING_SHEET_TIGHTEN_FAILED")  # 앞 답을 쓴다
                    working = False
                    break
            found = shortened(texts)
        if found.spill:
            new = shortened(cut_cells(found, self.book))
            found = new if sum(new.spill.values()) < sum(found.spill.values()) else found  # 그래도 넘치면 글을 자르지 않는다
        for share in TIGHTEN:
            if not found.tight or not working:
                break
            try:
                item = tightened(self._ask(sheet_tighten_prompt(row, found, self.book, share)).data, found)
            except StudioError:
                _LOG.warning("AUTHORING_SHEET_TIGHTEN_FAILED")  # 앞 답을 쓴다
                break
            if item is None:
                continue
            new = checked(item)
            better = new.long + len(new.companies) < found.long + len(found.companies) and len(new.issues) <= len(found.issues)
            if better and new.unanswered <= found.unanswered and new.sparse <= found.sparse and not set(new.flags) - set(found.flags):
                for value in found.pending:
                    mark_pending(new, value)
                found = new
        if found.companies:
            new = checked(nameless(found))
            for value in [*found.pending, "회사 이름"]:
                mark_pending(new, value)
            found = new
        return found


def _worse(found: Written) -> tuple[int, bool, bool, bool, int, int, int, int]:
    return found.empty, found.sparse, found.copied, found.wrong, found.unanswered, sum(found.spill.values()), len(found.issues), found.long


def _terms(data: Any) -> list[Any]:
    found = data.get("terms") if isinstance(data, Mapping) else None
    return found if isinstance(found, list) else []
