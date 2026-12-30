"""작성 문서 내보내기: DOCX(표지·목차·본문·부록 A/B/C)와 PPTX(발표용 요약). WO-A1 T-A1-10."""

from __future__ import annotations

import json

import re
from typing import Any, Mapping

from .open_items import cleaned, finished_text
from .outline import without_marks
from .rfp import best_subsection, matching_sections
from .session import INPUT_NAMES, unresolved_inputs

NOTICE = "AI 작성 초안, 전문가 검토 필요"
STATUS_LABEL = {"covered": "대응", "partial": "부분 대응", "missing": "누락"}
DIFF_LABEL = {"unchanged": "유지", "modified": "수정", "new": "신규"}
RELATION_LABEL = {"related": "관련", "possible_conflict": "충돌 가능(확인 필요)", "unchecked": "대조하지 못함"}
FLAG_LABEL = {"NO_MATERIAL": "쓸 자료 없음", "NO_EVIDENCE": "근거 없음", "ANCHOR_MISMATCH": "근거와 다름", "UNSUPPORTED_SOURCE_CLAIM": "근거에 없는 주장", "UNSUPPORTED_NUMBER": "근거에 없는 숫자",
              "NUMBER_NOT_GROUNDED": "근거에 없는 숫자", "NUMBER_WITHHELD": "확인 필요한 숫자", "UNKNOWN_REF": "없는 근거 번호", "NUMBERS_ONLY": "숫자만 확인"}  # 화면의 `authoring.flag_code.*`와 같은 말
LAW_REASON = {"no_law_connection": "등록된 법령 연결이 없습니다", "no_law_articles": "맞는 법령 조문을 찾지 못했습니다", "law_server_failed": "법령 서버에서 조문을 읽지 못했습니다",
              "law_model_failed": "모델이 답하지 못했습니다", "law_check_failed": "대조를 실행하지 못했습니다"}
_INTEGRITY = (("근거 확인", "verified"), ("새 제안", "proposed"), ("수치 일치·내용 미검증", "numbers_only"), ("내용 미검증", "content_unverified"), ("근거 미확인", "unverified"), ("확인 실패", "check_failed"))


_OFFICE_WHERE = {"pptx_slide": ("slide", "슬라이드", 300), "docx_part": ("part", "부분", 20000)}  # 화면 PAGE_MAX와 같음


def _office_number(kind: str, value: str) -> int | None:
    """화면 `parseOfficePage`(packages/ui/src/shared-office-page.js)와 같은 규칙: 정규형 `{"<키>":N}`, 1 ≤ N ≤ 상한."""
    key, _, limit = _OFFICE_WHERE[kind]
    if len(value) > 32:
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or list(parsed) != [key]:
        return None
    number = parsed[key]
    if type(number) is not int or not 1 <= number <= limit or json.dumps(parsed, separators=(",", ":")) != value:
        return None
    return number


def _where(item: Mapping[str, Any]) -> str:
    """근거 위치 글(부록 B·내보내기 공용): page → "N쪽", docx_part → "부분 N", pptx_slide → "슬라이드 N"(화면
    `officePageLabel`과 같은 번호 규칙, 그 밖의 값은 원래 글자), 위치 값이 없으면 빈 글, 그 밖 종류는 위치 값 그대로."""
    kind, value = item.get("locator_kind"), item.get("locator_value")
    if value is None or value == "":
        return ""
    if kind == "page":
        return f"{value}쪽"
    if kind in _OFFICE_WHERE and isinstance(value, str):
        number = _office_number(kind, value)
        return f"{_OFFICE_WHERE[kind][1]} {number}" if number is not None else value
    return str(value)


_RULE_VERDICT = {"match": "일치", "mismatch": "불일치", "no_clause": "대응 조항 없음", "undetermined": "판정 불가"}
_RULE_CASE = {"applies": "결론 적용", "not_applies": "결론 미적용", "needs_review": "확인 필요", "not_stated": "초안에 없음"}


def _rule_evidence_text(item: Any) -> str:
    """Daon2 규칙 근거 항목(evidence_id·resolved·page_no·block_no)을 짧은 위치 글자로 바꾼다. 화면과 같은 규칙."""
    if not isinstance(item, Mapping):
        return ""
    page, block = item.get("page_no"), item.get("block_no")
    if item.get("resolved") is True and isinstance(page, int) and not isinstance(page, bool):
        return f"{page}쪽 {block}번 블록" if isinstance(block, int) and not isinstance(block, bool) else f"{page}쪽"
    evidence_id = str(item.get("evidence_id") or "")
    return f"{evidence_id} (위치 미확인)" if evidence_id and item.get("resolved") is False else evidence_id


def _rule_name_note(rule: Mapping[str, Any]) -> str:
    """이름 목록에 붙일 표시: 일치의 답하지 않은 사례 수, 인용 불일치(대응 섹션 포함)."""
    notes = []
    if rule.get("verdict") == "match" and rule.get("unanswered"):
        notes.append(f"답하지 않은 사례 {rule['unanswered']}개")
    if rule.get("quote_mismatch"):
        notes.append("인용 불일치" + (f" · 대응 조항: {rule['section_title']}" if rule.get("section_title") else ""))
    return f" ({' · '.join(notes)})" if notes else ""


def _rule_consistency_elements(check: Mapping[str, Any]) -> list[tuple]:
    """승인 규칙 사례 대조: 요약 한 줄·안내, 불일치·판정 불가 표, 일치·대응 조항 없음 이름 목록."""
    summary = check.get("summary") or {}
    els: list[tuple] = [("h2", check["title"]),
                        ("p", " · ".join(f"{_RULE_VERDICT[k]} {summary.get(k, 0)}" for k in _RULE_VERDICT), [])]
    if check.get("notice"):
        els.append(("p", str(check["notice"]), []))
    rules = [r for r in check.get("rules") or [] if isinstance(r, Mapping)]
    rows = [["규칙", "사례", "Daon2", "초안", "인용"]]
    for rule in rules:
        if rule.get("verdict") not in ("mismatch", "undetermined"):
            continue
        name = f"{rule.get('name', '')} ({_RULE_VERDICT[rule['verdict']]}{'·' + str(rule['reason']) if rule.get('reason') else ''}{'·인용 불일치' if rule.get('quote_mismatch') else ''})"
        scenarios = rule.get("scenarios") or []
        if not scenarios:
            rows.append([name, "-", "-", "-", "-"])
        for scenario in scenarios:
            facts = " / ".join(f"{f.get('label', '')}: {f.get('value_text', '')}" for f in scenario.get("facts") or [])
            quote = str(scenario.get("quote") or "")
            if scenario.get("quote_mismatch"):
                quote = f"{quote} (인용을 본문에서 찾지 못함)".strip()
            rows.append([name, facts, _RULE_CASE.get(scenario.get("daon2"), str(scenario.get("daon2") or "")),
                         _RULE_CASE.get(scenario.get("draft"), str(scenario.get("draft") or "")), quote])
    if len(rows) > 1:
        els.append(("table", rows))
    for rule in rules:  # 불일치·판정 불가 규칙의 근거 위치(설계 목표: 규칙 근거와 초안 인용을 함께 보인다)
        if rule.get("verdict") not in ("mismatch", "undetermined"):
            continue
        evidence = [text for text in (_rule_evidence_text(item) for item in rule.get("evidence") or []) if text]
        if evidence:
            els += [("p", f"{rule.get('name', '')} 규칙 근거:", []), ("bullets", evidence, [])]
    for verdict, label in (("match", "일치한 규칙"), ("no_clause", "대응 조항 없음 규칙")):
        names = [str(r.get("name", "")) + _rule_name_note(r) for r in rules if r.get("verdict") == verdict]
        if names:
            els += [("p", f"{label}:", []), ("bullets", names, [])]
    return els


def document_of(output: Mapping[str, Any]) -> Mapping[str, Any]:
    """리비전의 문서. 목차 PPT 문서는 섹션 문단을 장표에서 채운다(`expand_document`)."""
    from .slide_check import without_old_checks
    from .storyline import expand_document

    content = (output.get("revision") or {}).get("content") or {}
    document = expand_document(without_old_checks(content)) if isinstance(content, Mapping) else None
    return document if isinstance(document, Mapping) else {}


def result_document(doc: Mapping[str, Any]) -> dict[str, Any]:
    """이전 리비전을 다시 저장하지 않고 결과 화면과 내보내기에 같은 값을 제공한다."""
    sections = doc.get("sections") or []
    keys = {section["key"] for section in sections}
    coverage = []
    for row in doc.get("coverage") or []:
        key = row.get("section_key")
        if key and key not in keys:
            subsection = best_subsection(row["text"], matching_sections(key, sections))
            key = subsection["key"] if subsection else None
        coverage.append({**row, "section_key": key})
    pending = unresolved_inputs(doc.get("assumptions") or [])
    raw = {f"{key}: [작성 필요]" for key in INPUT_NAMES}  # 앞서 저장한 문서는 입력의 내부 이름으로 적혀 있다
    kept = [item for item in doc.get("open_items") or [] if item not in raw]
    if doc.get("open_items_settled"):  # 사실과 대조해 정리한 목록(WO-N17)에 정리한 항목을 되돌려 넣지 않는다
        pending = []
    return finished_document({**doc, "coverage": coverage, "open_items": list(dict.fromkeys([*kept, *pending]))})


def finished_document(doc: Mapping[str, Any]) -> dict[str, Any]:
    """제안서 워드에서 작성 표시(「[작성 필요]」「(미결)」)를 읽는 사람의 말로 바꾼다. 앞서 저장한 문서도 열고 내려받을 때 같다.
    계약서·약관은 빈칸을 채워 쓰는 문서라 표시를 남기고, 장표는 따로 쓴 글이라 건드리지 않는다."""
    if doc.get("style", "proposal") != "proposal" or doc.get("slides") or doc.get("sheet_deck"):
        return dict(doc)

    def paragraph(row: Mapping[str, Any]) -> dict[str, Any]:
        lines = {"sentences": [{**line, "text": finished_text(str(line.get("text") or ""))} for line in row["sentences"]]} if row.get("sentences") else {}
        return {**row, "text": finished_text(str(row.get("text") or "")), **lines}

    sections = [{**section, "title": without_marks(section.get("title") or ""), "paragraphs": [paragraph(row) for row in section.get("paragraphs") or []]} for section in doc.get("sections") or []]
    outline = {"outline": [{**item, "title": without_marks(item.get("title") or "")} for item in doc["outline"]]} if doc.get("outline") else {}
    return {**doc, "sections": sections, **outline, "open_items": list(dict.fromkeys(filter(None, map(cleaned, doc.get("open_items") or []))))}


def authored_elements(output: Mapping[str, Any]) -> list[tuple]:
    doc = document_of(output)
    if not doc:
        return [("title", str(output.get("title", ""))), ("p", "아직 작성이 끝나지 않은 문서입니다.", [])]
    doc = result_document(doc)
    notice = str(doc.get("notice") or NOTICE)
    els: list[tuple] = [("title", str(doc["title"])), ("p", notice, []), ("pagebreak",), ("h1", "목차")]
    els += [("p", f"{section['title']}", []) for section in doc["sections"]]
    els.append(("pagebreak",))
    for section in doc["sections"]:
        els.append(("h1", section["title"]))
        for paragraph in section["paragraphs"]:
            text = paragraph["text"]
            tag = (paragraph.get("diff") or {}).get("tag")
            if tag in ("modified", "new"):  # 약관: 기준 대비 수정·신규 문장을 본문에서 표시한다
                text = f"[{DIFF_LABEL[tag]}] {text}"
            els.append(("p", text, paragraph.get("refs", [])))
        if section.get("delete_suggested"):
            els += [("h2", f"{section['title']} — 삭제 제안(기준 약관에만 있는 문장)"), ("bullets", list(section["delete_suggested"]), [])]
    return els + authored_appendix(doc, output.get("evidence") or [])


def authored_appendix(doc: Mapping[str, Any], evidence: list[Mapping[str, Any]]) -> list[tuple]:
    """본문 뒤 부록 요소: 요구사항 대응표(부록 A)·점검 결과·근거 목록(부록 B)·가정과 미결 항목(부록 C).
    doc은 `result_document`를 거친 문서. DOCX 렌더러(작업 4)도 같은 요소를 쓴다."""
    els: list[tuple] = []
    titles = {s["key"]: s["title"] for s in doc["sections"]}
    if doc.get("style", "proposal") == "proposal" and doc.get("analysis") != "base_document":
        # 부록 A: 요구사항 대응표
        els += [("pagebreak",), ("h1", "부록 A. 요구사항 대응표")]
        rows = [["ID", "요구사항", "대응 섹션", "상태"]]
        for row in doc["coverage"]:
            rows.append([row["requirement_id"], row["text"], titles.get(row["section_key"]) or "-", STATUS_LABEL.get(row["status"], row["status"])])
        els.append(("table", rows))
    else:
        els.append(("pagebreak",))
    # 점검 결과(RuleSet·변경 요약·법령 대조)
    for check in doc.get("checks", []):
        if check.get("id") == "terms_change_summary" and check.get("summary"):
            summary = check["summary"]
            els += [("h2", check["title"]), ("table", [["구분", "문장 수"], ["유지", str(summary.get("unchanged", 0))], ["수정", str(summary.get("modified", 0))],
                                                       ["신규", str(summary.get("new", 0))], ["삭제 제안", str(summary.get("delete_suggested", 0))]])]
            if check.get("uncompared_passages") or check.get("source_truncated"):
                els.append(("p", "비교하지 못한 기준 약관 구간은 삭제 제안에 포함하지 않았습니다.", []))
        elif check.get("id") == "law_crosscheck" and check.get("rows"):
            els += [("h2", check["title"]), ("p", str(check.get("notice") or ""), []),
                    ("table", [["조항", "관련 법령 조문", "판단", "메모"], *[[r["section_title"], r["law"], RELATION_LABEL.get(r["relation"], r["relation"]), r.get("note", "")] for r in check["rows"]]])]
        elif check.get("id") == "evidence_integrity" and check.get("summary"):
            summary = check["summary"]
            left = [("확인 필요", sum(summary.get(key, 0) for key in ("numbers_only", "content_unverified", "unverified")))] if "numbers_only" in summary else []
            counts = [(name, summary[key]) for name, key in _INTEGRITY if key in summary]
            els += [("h2", check["title"]), ("p", " · ".join(f"{name} {count}건" for name, count in counts[:1] + left + counts[1:]), [])]
            if check.get("items"):
                els.append(("bullets", [f"{i.get('section_title', '')}: {i.get('text', '')}" for i in check["items"]], []))
        elif check.get("id") == "style_match" and check.get("summary"):
            els.append(("p", f"{check['title']}: 학습 문서와 문장 끝 일치율 {check['summary'].get('match_rate', 0)}%", []))
            if check.get("items"):
                els.append(("bullets", [f"{i.get('section_title', '')}: {i.get('text', '')}" for i in check["items"]], []))
        elif check.get("id") == "term_consistency" and check.get("summary"):
            els += [("h2", check["title"]), ("p", f"혼용 {check['summary'].get('mixed', 0)}건 · 동의어만 사용 {check['summary'].get('synonym_only', 0)}건", [])]
            if check.get("items"):
                els.append(("bullets", [f"\"{i['found']}\" → 기준 용어 \"{i['preferred']}\" ({i['count']}회)" for i in check["items"]], []))
        elif check.get("id") == "terms_rule_consistency" and check.get("status") != "skipped":
            els += _rule_consistency_elements(check)
        elif check.get("id") == "flagged_review":  # 목차 세션만 이 점검이 있다
            if check.get("items"):
                els += [("h2", "확인 필요 항목"), ("bullets", [f"{cleaned(i['location'])}: {', '.join(FLAG_LABEL.get(code, code) for code in i.get('codes') or [])}" for i in check["items"]], [])]
        elif check.get("results"):
            els += [("h2", check["title"]), ("table", [["규칙", "결과", "설명"], *[[r["rule_id"], r["status"], r.get("message", "")] for r in check["results"]]])]
        elif check.get("status") == "skipped":
            els.append(("p", f"{check['title']}: 점검하지 못했습니다({LAW_REASON.get(str(check.get('reason')), check.get('reason'))}).", []))
    # 부록 B: 근거 목록
    if evidence:
        els += [("pagebreak",), ("h1", "부록 B. 근거 목록"), ("table", [["번호", "출처", "위치"], *[[f"[{e['ref_id']}]", str(e.get("source_name") or e.get("origin") or ""), _where(e)] for e in evidence]])]
    # 부록 C: 가정·미결 항목
    els += [("pagebreak",), ("h1", "부록 C. 가정과 미결 항목")]
    assumptions = [f"{a['key']}: {a['reason']} → {a['default']}" for a in doc.get("assumptions") or [] if a["default"] != "[작성 필요]"]
    if assumptions:
        els.append(("bullets", assumptions, []))
    els.append(("bullets", doc["open_items"] or ["미결 항목 없음"], []))
    return els


def authored_slides(output: Mapping[str, Any]) -> list[dict[str, Any]]:
    """발표용 슬라이드: 표지 + 섹션별 핵심 문장(최대 5개) + 요구사항 대응 요약. 문서의 문장만 쓴다(새 사실 없음)."""
    doc = document_of(output)
    notice = str(doc.get("notice") or NOTICE)
    slides: list[dict[str, Any]] = [{"layout": "title", "title": str(doc.get("title", output.get("title", ""))), "bullets": [notice], "notes": "", "refs": []}]
    for section in doc.get("sections", []):
        bullets, refs = [], []
        for paragraph in section["paragraphs"]:
            sentence = re.split(r"(?<=[.다요])\s+", paragraph["text"].strip())[0][:80]
            if sentence:
                bullets.append(sentence)
                refs += paragraph.get("refs", [])
            if len(bullets) >= 5:
                break
        slides.append({"layout": "bullets", "title": re.sub(r"^\d+\.\s*", "", section["title"]), "bullets": bullets,
                       "notes": " ".join(p["text"] for p in section["paragraphs"])[:800], "refs": list(dict.fromkeys(refs))[:6]})
    coverage = doc.get("coverage", [])
    if coverage:
        counts = {s: sum(1 for c in coverage if c["status"] == s) for s in ("covered", "partial", "missing")}
        slides.append({"layout": "table", "title": "요구사항 대응 현황", "bullets": [], "refs": [],
                       "table": {"columns": ["상태", "건수"], "rows": [[STATUS_LABEL[k], str(v)] for k, v in counts.items()]}, "notes": f"총 {len(coverage)}건"})
    slides[-1]["notes"] = (slides[-1].get("notes", "") + "\n" + notice).strip()
    return slides
