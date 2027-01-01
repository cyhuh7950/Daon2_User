"""문서 승인 범위(coverage) 계약 해석: Daon2 DAON2_DOCUMENT_COVERAGE_MCP_CONTRACT v1."""
import unittest

from daon2_user_api.document_coverage import (
    CANNOT_ANSWER, CoverageInvalid, DocumentScope, asked_pages, only_refusal, page_refusal, parse_coverage, refusal, scope_note, titled, within_scope, without_absence,
)

D, V, R = "doc-1", "ver-1", "run-1"


def raw(excluded=((3, 4, "table_unverified"), (6, 6, "human_mismatch")), total=6, human=1, **over):
    out = sum(end - start + 1 for start, end, _ in excluded)
    return {"schema": "daon.document_coverage.v1", "document_id": D, "version_id": V, "run_id": R, "approval": "partial" if out else "full",
            "pages": {"total": total, "verified_auto": total - out - human, "verified_human": human, "excluded": out, "unconfirmed": 0},
            "excluded": [{"from": start, "to": end, "reason": reason} for start, end, reason in excluded], "excluded_truncated": False, **over}


def scope(*rows):
    found = DocumentScope()
    for name, value in rows:
        found.add(name, parse_coverage(value))
    found.supported = True
    return found


class ParseTests(unittest.TestCase):
    def test_partial_document_keeps_page_ranges_and_reasons(self):
        found = parse_coverage(raw(), D, V, R)
        self.assertTrue(found.partial)
        self.assertEqual(found.confirmed_text, "1–2쪽, 5쪽")
        self.assertEqual(found.excluded_text, "3–4쪽(표가 원본과 맞는지 확인하지 못함), 6쪽(원본과 다름)")
        self.assertEqual([page for page in range(1, 7) if found.allows(page)], [1, 2, 5])

    def test_missing_coverage_is_unknown_not_full(self):
        self.assertIsNone(parse_coverage(None, D, V, R))

    def test_pages_with_the_same_reason_are_grouped(self):
        found = parse_coverage(raw(((2, 2, "table_unverified"), (3, 3, "unreadable"), (5, 6, "table_unverified")), human=0))
        self.assertEqual(found.excluded_text, "2쪽, 5–6쪽(표가 원본과 맞는지 확인하지 못함), 3쪽(읽지 못함)")

    def test_unknown_reason_is_other(self):
        self.assertIn("기타 사유", parse_coverage(raw(((3, 3, "new_code"),))).excluded_text)

    def test_wrong_shapes_are_refused(self):
        pages = raw()["pages"]
        for name, value in {
            "합계": raw(pages={**pages, "total": 9}), "미확인 있음": raw(pages={**pages, "unconfirmed": 1, "verified_auto": 1}),
            "구분과 쪽 수": raw(approval="full"), "모르는 구분": raw(approval="maybe"), "다른 판": raw(schema="daon.document_coverage.v2"),
            "범위 밖": raw(((3, 9, "other"),)), "순서": raw(((6, 6, "other"), (3, 4, "other"))), "겹침": raw(((3, 4, "other"), (4, 4, "other"))),
            "범위 합": {**raw(), "excluded": [{"from": 3, "to": 3, "reason": "other"}]}, "참거짓 쪽": raw(pages={**pages, "excluded": True}), "글": "partial",
        }.items():
            with self.subTest(name), self.assertRaises(CoverageInvalid):
                parse_coverage(value)

    def test_other_document_or_run_is_refused(self):
        for ids in (("doc-2", V, R), (D, "ver-2", R), (D, V, "run-2")):
            with self.assertRaises(CoverageInvalid):
                parse_coverage(raw(), *ids)

    def test_truncated_list_does_not_claim_confirmed_pages(self):
        value = raw()
        value["pages"] = {"total": 600, "verified_auto": 300, "verified_human": 0, "excluded": 300, "unconfirmed": 0}
        value["excluded_truncated"] = True
        found = parse_coverage(value)
        self.assertEqual(found.confirmed_text, "600쪽 중 300쪽")
        self.assertIn("외", found.excluded_text)


class ScopeTests(unittest.TestCase):
    def test_refusal_uses_the_agreed_sentence_and_names_the_scope(self):
        text = refusal(scope(("약관.pdf", raw())))
        self.assertTrue(text.startswith(CANNOT_ANSWER))
        self.assertEqual(CANNOT_ANSWER, "해당 범위의 근거가 확인되지 않아 답변할 수 없습니다")
        for part in ("약관.pdf", "부분 승인", "1–2쪽, 5쪽", "3–4쪽", "6쪽"):
            self.assertIn(part, text)

    def test_note_lists_only_the_partial_documents_used(self):
        found = scope(("약관.pdf", raw()), ("정상.pdf", {**raw(()), "document_id": "doc-2"}))
        self.assertIn("약관.pdf", scope_note(found, {D, "doc-2"}))
        self.assertNotIn("정상.pdf", scope_note(found, {D, "doc-2"}))
        self.assertEqual(scope_note(found, {"doc-2"}), "")

    def test_published_knowledge_on_an_excluded_page_is_not_used(self):
        found = scope(("약관.pdf", raw()))
        self.assertTrue(found.trusts({"evidence": [{"document_id": D, "page_no": 5}]}))
        self.assertFalse(found.trusts({"evidence": [{"document_id": D, "page_no": 5}, {"document_id": D, "page_no": 3}]}))
        self.assertFalse(found.trusts({"evidence": [{"document_id": "gone", "page_no": 1}]}))
        self.assertFalse(found.trusts({"evidence": [{"excerpt": "쪽을 알 수 없는 근거"}]}))

    def test_evidence_with_a_document_but_no_page_follows_that_document(self):
        found = scope(("약관.pdf", raw()), ("정상.pdf", {**raw(()), "document_id": "doc-2"}))
        self.assertFalse(found.trusts({"evidence": [{"document_id": D}]}))
        self.assertTrue(found.trusts({"evidence": [{"document_id": "doc-2"}]}))
        self.assertFalse(found.trusts({"evidence": [{"resolved": False, "excerpt": "위치를 모르는 근거"}]}))

    def test_evidence_whose_processing_lost_approval_is_never_used(self):
        """같은 문서의 새 처리분이 전체 승인돼 있어도, 승인이 취소된 옛 처리분에서 나온 규칙·답은 쓰지 않는다(Daon2 계약 5절)."""
        stale = {"document_id": "doc-2", "document_version": "v1", "resolved": False, "source_approved": False}
        found = scope(("정상.pdf", {**raw(()), "document_id": "doc-2"}))
        self.assertFalse(found.trusts({"evidence": [stale]}))
        self.assertFalse(found.trusts({"evidence": [{"document_id": "doc-2", "page_no": 1}, stale]}))
        self.assertTrue(found.trusts({"evidence": [{**stale, "source_approved": True}]}))
        self.assertFalse(DocumentScope().trusts({"evidence": [stale]}))  # 승인 범위를 받지 못했어도 막는다
        self.assertTrue(within_scope(None, {"evidence": [stale]})["outside_scope"])
        self.assertEqual(within_scope(None, {"evidence": [{"document_id": "doc-2"}]}), {"evidence": [{"document_id": "doc-2"}]})

    def test_without_coverage_support_nothing_changes(self):
        found = DocumentScope()
        found.add("약관.pdf", None, D)
        self.assertTrue(found.trusts({"evidence": [{"document_id": "gone", "page_no": 1}]}))

    def test_unlisted_document_is_kept_when_the_list_was_cut(self):
        found = scope(("약관.pdf", raw()))
        found.complete = False
        self.assertTrue(found.trusts({"evidence": [{"document_id": "gone", "page_no": 1}]}))

    def test_title_marks_partial_documents_only(self):
        self.assertEqual(titled("약관.pdf", parse_coverage(raw())), "약관.pdf (부분 승인)")
        self.assertEqual(titled("약관.pdf", parse_coverage(raw(()))), "약관.pdf")
        self.assertEqual(titled("약관.pdf", None), "약관.pdf")


class AbsenceTests(unittest.TestCase):
    """실제 모델이 쓴 모양(문장 구조)을 줄인 것."""

    def test_absent_claims_become_the_agreed_sentence(self):
        for text in ("요청하신 비율 표는 제공된 근거 자료에서 확인할 수 없습니다.", "해당 표의 구체적인 수치나 비율은 본 자료에 포함되지 않았습니다.",
                     "약관에 규정되어 있으나, 제공된 근거 자료에는 수치가 포함되어 있지 않아 확인할 수 없습니다.", "문서에 그런 내용은 없습니다.", "문서에 없습니다.", "제공된 자료에는 없습니다.", "해당 내용은 문서에 명시되어 있지 않습니다.",
                     "경과기간별 비율은 해당 증거의 범위에서 확인되지 않습니다."):
            with self.subTest(text):
                self.assertEqual(without_absence(text), CANNOT_ANSWER + ".")
        self.assertEqual(without_absence("비율 표의 수치에 관해서는, 자료에 포함되어 있지 않습니다."), f"비율 표의 수치에 관해서는, {CANNOT_ANSWER}.")

    def test_document_content_is_kept(self):
        for text in ("약관에 명시되지 않은 사항은 보장하지 않습니다.", "회사는 청구 자료가 확인되지 않으면 지급을 미룰 수 있습니다.", "해지하면 해약환급금이 없습니다.",
                     "약관을 제공하지 않은 경우 계약을 취소할 수 있습니다.", "계약자는 이의를 제기할 수 없습니다.",
                     "선택특약 보험료는 보험가입금액에 포함되지 않습니다.", "이자는 환급 금액에 포함되지 않습니다.", "문서에 따라 지급할 의무가 없습니다.",
                     "이자는 환급 금액에 포함되지 않으며, 상해는 첫날부터 보장합니다."):
            with self.subTest(text):
                self.assertEqual(without_absence(text), text)

    def test_content_after_an_absent_claim_is_kept(self):
        self.assertEqual(without_absence("금액은 자료에 포함되어 있지 않으며, 상해는 첫날부터 보장합니다."), f"{CANNOT_ANSWER}. 상해는 첫날부터 보장합니다.")

    def test_confirmed_part_stays(self):
        self.assertEqual(without_absence("기한은 3영업일입니다. 표의 금액은 자료에 포함되어 있지 않습니다."), f"기한은 3영업일입니다. {CANNOT_ANSWER}.")
        self.assertTrue(only_refusal(without_absence("자료에서 확인할 수 없습니다.\n\n수치는 본 자료에 포함되지 않았습니다.")))


class AskedPageTests(unittest.TestCase):
    def test_reads_page_numbers_the_question_names(self):
        self.assertEqual(asked_pages("3쪽 내용을 알려줘"), {3})
        self.assertEqual(asked_pages("4~6페이지 표"), {4, 5, 6})
        self.assertEqual(asked_pages("제 3 쪽과 p.5"), {3, 5})
        self.assertEqual(asked_pages("3쪽짜리로 요약해줘"), set())
        self.assertEqual(asked_pages("보험금 3만원"), set())
        self.assertEqual(asked_pages("분량은 5쪽 이내로 정리해 줘"), set())

    def test_excluded_page_of_the_named_document_is_refused(self):
        found = scope(("약관.pdf", raw()), ("정상.pdf", {**raw(()), "document_id": "doc-2"}))
        self.assertTrue(page_refusal("약관 3쪽에 무엇이 있나요?", found, other_sources=True).startswith(CANNOT_ANSWER))
        self.assertEqual(page_refusal("약관 5쪽에 무엇이 있나요?", found, other_sources=False), "")
        self.assertEqual(page_refusal("정상 3쪽에 무엇이 있나요?", found, other_sources=False), "")

    def test_unnamed_page_is_refused_only_when_no_other_document_can_have_it(self):
        self.assertTrue(page_refusal("3쪽에 무엇이 있나요?", scope(("약관.pdf", raw())), other_sources=False))
        self.assertEqual(page_refusal("3쪽에 무엇이 있나요?", scope(("약관.pdf", raw())), other_sources=True), "")
        two = scope(("약관.pdf", raw()), ("정상.pdf", {**raw(()), "document_id": "doc-2"}))
        self.assertEqual(page_refusal("3쪽에 무엇이 있나요?", two, other_sources=False), "")

    def test_length_or_exclusion_of_pages_is_not_a_question_about_them(self):
        for question in ("약관을 3쪽으로 요약해줘", "약관 내용으로 3쪽 보고서 써줘", "약관 3쪽 말고 나머지 요약", "약관 3쪽까지 요약해줘", "약관 3쪽부터 끝까지 정리해줘", "약관 3쪽은 빼고 정리해줘"):
            with self.subTest(question):
                self.assertEqual(page_refusal(question, scope(("약관.pdf", raw())), other_sources=False), "")

    def test_a_local_source_with_that_name_is_not_blocked(self):
        found = scope(("약관.pdf", raw()))
        self.assertEqual(page_refusal("여행자보험 약관 3쪽 내용", found, other_sources=True, other_names=("여행자보험 약관.pdf",)), "")
        self.assertTrue(page_refusal("약관 3쪽 내용", found, other_sources=True, other_names=("여행자보험 약관.pdf",)))

    def test_mixed_pages_are_not_refused_whole(self):
        self.assertEqual(page_refusal("2쪽과 3쪽을 비교해 줘", scope(("약관.pdf", raw())), other_sources=False), "")


if __name__ == "__main__":
    unittest.main()
