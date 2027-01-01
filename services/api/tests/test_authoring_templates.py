"""약관·계약서 템플릿(WO-A1 A2): 기준 문서 기반 분석, 변경 표시, 법령 대조. 가상 MCP 서버를 같은 프로세스에서 직접 호출한다."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_authoring import (  # noqa: E402
    COLLECTIONS, CTX, REGISTRY, FakeConnectors, FakeReader, ScriptedLLM, build_documents, ctx_for,
)

from daon2_user_api.authoring import session as S  # noqa: E402
from daon2_user_api.authoring.diff import similarity, split_sentences, summarize, tag_section  # noqa: E402
from daon2_user_api.authoring.pipeline import AuthoringPipeline  # noqa: E402
from daon2_user_api.authoring.service import AuthoringGenerator  # noqa: E402
from daon2_user_api.authoring.templates import AuthoringError, TemplateRegistry, parse_template  # noqa: E402

TERMS_DOC = next(d for d in build_documents() if d["document_type"] == "insurance_terms" and "자동차" in d["title"])
CONTRACT_DOC = next(d for d in build_documents() if d["document_type"] == "contract" and "용역" in d["title"])
CONNECTOR = "kc-" + "a" * 32


def blocks_after(document, heading_part):
    """개요 노드(제목에 heading_part 포함)의 본문 블록 텍스트(제목 블록 제외)."""
    texts = {b["block_id"]: b["text"] for b in document["blocks"]}
    node = next(n for n in document["outline"] if heading_part in n["title"])
    return [texts[b] for b in node["block_ids"][1:]]


PREMIUM = blocks_after(TERMS_DOC, "보험료")
UNCHANGED = PREMIUM[0]
MODIFIED = UNCHANGED.replace("매월 말일", "매월 25일")


def terms_responder(prompt):
    if prompt.schema_name == "authoring_section":
        if "제5장 보험료" in prompt.user:
            return {"paragraphs": [{"text": UNCHANGED, "refs": ["K1"]}, {"text": MODIFIED + " 연체 이자는 별도로 정한다.", "refs": ["K1"]},
                                   {"text": "자동이체 할인 조항을 새로 둔다.", "refs": []}], "open_items": []}
        return {"paragraphs": [{"text": "이 장의 내용은 기준 약관을 따른다.", "refs": []}], "open_items": []}
    raise AssertionError(prompt.schema_name)


def contract_responder(prompt):
    if prompt.schema_name == "authoring_section":
        laws = re.findall(r'id="(L\d+)"', prompt.user)
        refs = laws[:1] if "[작성할 섹션] 제3조(대금)" in prompt.user else []
        return {"paragraphs": [{"text": "계약 대금은 [작성 필요]원으로 한다.", "refs": refs}], "open_items": ["대금 금액 입력"]}
    if prompt.schema_name == "law_crosscheck":
        return {"rows": [{"index": 0, "relation": "possible_conflict", "note": "조문이 정한 한도와 다를 수 있다."}, {"index": 1, "relation": "bogus"}]}
    raise AssertionError(prompt.schema_name)


def make_pipeline(responder):
    store = {}
    llm = ScriptedLLM(responder)
    connectors = FakeConnectors()
    pipeline = AuthoringPipeline(REGISTRY, FakeReader(), llm, connectors, lambda ctx, oid: (1, "completed", store["s"]), context_chars=16000)
    return pipeline, store, llm, connectors


def answered(template_id, answers):
    template = REGISTRY.get(template_id)
    session = S.new_session(template, request_text="초안")
    session = S.apply_answers(template, session, answers)
    return template, S.apply_answers(template, session, [], skip_remaining=True)


class DiffTests(unittest.TestCase):
    def test_renamed_terms_heading_does_not_delete_the_article_or_hide_deleted_text(self):
        base = ["제11조 보험금 청구", "보험금은 청구 서류를 받은 뒤 심사한다.",
                "제11조의2 이의신청", "제13조 청구 결과 전달", "청구 결과는 인편으로 배달한다."]
        paragraphs, removed = tag_section(
            ["제11조 청구 서류 검토와 심사 절차\n보험금은 청구 서류를 받은 뒤 심사한다.",
             "제13조에 따른 인편 배달은 적용하지 않는다."],
            base, exact_unchanged=True, deletion_candidates=base,
        )
        self.assertEqual(paragraphs[0]["sentences"][0]["tag"], "modified")
        self.assertEqual(removed, base[2:])

    def test_sentence_tags_and_delete_suggestions(self):
        base = ["회사는 보험금을 지급한다.", "면책 기간은 90일로 한다.", "분쟁은 계약자 주소지 법원에서 해결한다."]
        paragraphs, removed = tag_section(["회사는 보험금을 지급한다. 면책 기간은 30일로 한다.", "새로운 환급 조항을 둔다."], base)
        self.assertEqual([p["tag"] for p in paragraphs], ["modified", "new"])
        self.assertEqual([s["tag"] for s in paragraphs[0]["sentences"]], ["unchanged", "modified"])
        self.assertEqual(paragraphs[0]["sentences"][1]["base"], "면책 기간은 90일로 한다.")
        self.assertEqual(removed, ["분쟁은 계약자 주소지 법원에서 해결한다."])
        section = {"paragraphs": [{"diff": p} for p in paragraphs], "delete_suggested": removed}
        self.assertEqual(summarize([section]), {"unchanged": 1, "modified": 1, "new": 1, "delete_suggested": 1})

    def test_normalization_ignores_spacing_and_punctuation(self):
        self.assertEqual(similarity("보험료를  납입한다.", "보험료를 납입한다"), 1.0)
        self.assertEqual(split_sentences("가나다라. 마바사아\n자차카타"), ["가나다라.", "마바사아", "자차카타"])


class TemplateRegistryTests(unittest.TestCase):
    def test_three_templates_with_distinct_analysis_and_classification(self):
        self.assertEqual([t["template_id"] for t in REGISTRY.list()],
                         ["rfp_response_proposal", "insurance_terms_draft", "contract_draft", "general_document", "reference_proposal_draft"])
        self.assertEqual(REGISTRY.get("insurance_terms_draft").analysis, "base_document")
        self.assertEqual(REGISTRY.get("contract_draft").style, "contract")
        self.assertIsNone(REGISTRY.get("contract_draft").source_input)
        self.assertEqual(REGISTRY.classify("보험 약관 초안"), ["insurance_terms_draft"])
        self.assertEqual(REGISTRY.classify("용역 계약서 만들어줘"), ["contract_draft"])

    def test_base_document_template_needs_a_required_knowledge_input_and_valid_style(self):
        base = {"template_id": "t", "title": "t", "version": 1, "analysis": "base_document", "inputs": [], "knowledge": [],
                "sections": [{"key": "a", "title": "A"}], "checks": [], "output": {"formats": ["docx"], "default": ["docx"]}}
        with self.assertRaises(AuthoringError):
            parse_template(base)
        with self.assertRaises(AuthoringError):
            parse_template({**base, "style": "poem", "inputs": [{"key": "b", "kind": "knowledge_ref", "question": "q", "required": True}]})
        parse_template({**base, "inputs": [{"key": "b", "kind": "knowledge_ref", "question": "q", "required": True}]})


class TermsTests(unittest.TestCase):
    def setUp(self):
        self.pipeline, self.store, self.llm, self.connectors = make_pipeline(terms_responder)
        self.template, self.session = answered("insurance_terms_draft", [
            {"key": "product_type", "value": "자동차보험"},
            {"key": "base_terms", "knowledge_ref": {"connector_id": CONNECTOR, **COLLECTIONS[0], "document_ids": [TERMS_DOC["document_id"]]}}])

    def test_session_collects_choice_and_base_document_without_a_rfp_source(self):
        self.assertEqual(self.session["state"], "analyzing")
        self.assertEqual(self.session["inputs"]["product_type"], "자동차보험")
        with self.assertRaises(AuthoringError):
            S.apply_answers(self.template, S.new_session(self.template), [{"key": "product_type", "value": "해상보험"}])

    def _live(self, evidence):
        self.connectors.list = lambda ctx: [{"connector_id": CONNECTOR, "kind": "daon2", "status": "verified", "virtual": False}]
        self.pipeline._evidence = evidence

    def _scope_evidence(self, daon2_call, connector_id="kc-" + "d" * 32):
        from types import SimpleNamespace

        target = SimpleNamespace(daon2_connector_id=connector_id, packages=(
            {"tenant_id": "t1", "project_id": "p1", "work_package_id": "w1", "work_package_name": "보험"},))
        return SimpleNamespace(prepare=lambda ctx: target, with_documents=lambda found: found, daon2_call=daon2_call)

    @staticmethod
    def _daon2_with_one_rule(package, tool, arguments):
        if tool == "ruleset_list":
            return {"provenance": "EXPERT_APPROVED", "rulesets": [
                {"ruleset_id": "r1", "revision": 1, "name": "수익자 규칙", "purpose": "수익자 지정", "published": True, "package_version": 6}]}
        if tool == "ruleset_get":
            return {"provenance": "EXPERT_APPROVED", "published": True, "evidence": [{"document_id": "doc-1", "resolved": True}]}
        raise AssertionError(tool)

    def test_rule_from_an_excluded_page_is_not_used_as_a_standard(self):
        from daon2_user_api.document_coverage import DocumentScope, parse_coverage
        from test_document_coverage import raw

        def daon2_call(_target, package, tool, arguments):
            if tool == "ruleset_get":
                return {"provenance": "EXPERT_APPROVED", "published": True, "formal": {"if": []}, "evidence": [{"document_id": "doc-1", "page_no": 3, "excerpt": "제외 쪽 글"}]}
            return self._daon2_with_one_rule(package, tool, arguments)

        evidence = self._scope_evidence(daon2_call)
        scope = DocumentScope()
        scope.supported = True
        scope.add("약관.pdf", parse_coverage(raw()))
        target = evidence.prepare(None)
        evidence.with_documents = lambda found: type(target)(**{**vars(target), "documents": scope})
        self._live(evidence)
        sections = [{"key": "s1", "title": "수익자 지정", "paragraphs": [{"text": "수익자 규칙: 수익자 지정은 계약자가 한다.", "refs": []}]}]
        from daon2_user_api.authoring import pipeline as module
        from unittest.mock import patch
        with patch.object(module, "run_rule_consistency", lambda packages, _sections, call, _llm, **_o: call(packages[0], "ruleset_get", {"ruleset_id": "r1"})):
            found = self.pipeline.ruleset(ctx_for("generate")[0], self.template, sections)
        self.assertNotIn("제외 쪽 글", str(found))
        self.assertTrue(found["outside_scope"])

    def test_live_terms_without_notebook_scope_skips_with_scope_reason_and_no_calls(self):
        from types import SimpleNamespace

        self._live(SimpleNamespace(prepare=lambda ctx: None))
        check = self.pipeline.ruleset(ctx_for("generate")[0], self.template, [])
        self.assertEqual(check, {"id": "terms_rule_consistency", "title": "승인 규칙 사례 대조", "status": "skipped",
                                 "reason": "노트북에서 사용할 수 있는 승인 지식 범위가 없습니다"})
        self.assertEqual(self.connectors.calls, [])

    def test_live_terms_without_daon2_connector_in_scope_skips_as_not_registered(self):
        self._live(self._scope_evidence(lambda *a: self.fail("호출 없음"), connector_id=None))
        check = self.pipeline.ruleset(ctx_for("generate")[0], self.template, [])
        self.assertEqual((check["id"], check["status"], check["reason"]), ("terms_rule_consistency", "skipped", "connector_not_registered"))

    def test_live_terms_rule_consistency_runs_with_scope(self):
        calls = []

        evidence = self._scope_evidence(None)
        target = evidence.prepare(None)

        def real_call(tgt, package, tool, arguments):
            calls.append((tgt, package["work_package_id"], tool))
            return self._daon2_with_one_rule(package, tool, arguments)

        evidence.daon2_call = real_call
        self._live(evidence)
        self.llm.responder = lambda prompt: {"rows": []} if prompt.schema_name == "rule_mapping" else self.fail(prompt.schema_name)
        sections = [{"key": "premium", "title": "보험료", "paragraphs": [{"text": "보험료는 매월 납입한다."}]}]
        check = self.pipeline.ruleset(ctx_for("generate")[0], self.template, sections)
        self.assertEqual((check["id"], check["status"]), ("terms_rule_consistency", "done"))
        self.assertEqual(check["summary"]["no_clause"], 1)
        self.assertEqual(calls, [(target, "w1", "ruleset_list"), (target, "w1", "ruleset_get")])
        self.assertEqual(self.connectors.calls, [])  # 가상 평가 호출 경로는 쓰지 않는다

    def test_live_proposal_rule_consistency_runs_with_scope(self):
        template, _ = answered("rfp_response_proposal", [])
        calls = []
        evidence = self._scope_evidence(None)

        def real_call(tgt, package, tool, arguments):
            calls.append(tool)
            return self._daon2_with_one_rule(package, tool, arguments)

        evidence.daon2_call = real_call
        self._live(evidence)
        prompts = []

        def responder(prompt):
            prompts.append(prompt)
            return {"rows": []}

        self.llm.responder = responder
        sections = [{"key": "scope", "title": "범위", "paragraphs": [{"text": "수행 범위는 다음과 같다."}]}]
        check = self.pipeline.ruleset(ctx_for("generate")[0], template, sections)
        self.assertEqual((check["id"], check["status"]), ("terms_rule_consistency", "done"))
        self.assertEqual(calls, ["ruleset_list", "ruleset_get"])
        self.assertIn(f"{template.title} 초안", prompts[0].system)
        self.assertNotIn("보험 약관", prompts[0].system)
        self.assertEqual(self.connectors.calls, [])

    def test_live_contract_rule_consistency_without_scope_skips(self):
        from types import SimpleNamespace

        template, _ = answered("contract_draft", [])
        self._live(SimpleNamespace(prepare=lambda ctx: None))
        check = self.pipeline.ruleset(ctx_for("generate")[0], template, [])
        self.assertEqual(check["id"], "terms_rule_consistency")
        self.assertEqual(check["status"], "skipped")
        self.assertEqual(check["reason"], "노트북에서 사용할 수 있는 승인 지식 범위가 없습니다")
        self.assertEqual(self.connectors.calls, [])

    def test_rule_document_label_per_builtin_template_and_prompts(self):
        from daon2_user_api.authoring.pipeline import rule_document_label
        from daon2_user_api.authoring.rule_consistency import interpretation_prompt, mapping_prompt

        expected = {"insurance_terms_draft": "보험 약관", "contract_draft": "계약서",
                    "rfp_response_proposal": "RFP 대응 제안서", "reference_proposal_draft": "제안서"}
        for template_id, label in expected.items():
            template, _ = answered(template_id, [])
            self.assertEqual(rule_document_label(template), label, template_id)
            prompts = (mapping_prompt([{"key": "r1", "name": "규칙", "purpose": "목적"}], [{"key": "s1", "title": "제1조", "text": "본문"}], document_label=label),
                       interpretation_prompt({"name": "규칙", "purpose": "목적", "result": "결과"}, {"title": "제1조", "text": "본문"}, [], {}, document_label=label))
            for prompt in prompts:
                self.assertIn(f"{label} 초안", prompt.system)
                self.assertNotIn("초안 초안", prompt.system + prompt.user)

    def test_rule_consistency_error_does_not_fail_generation(self):
        from daon2_user_api.question_external_evidence import ExternalEvidenceError

        def failing(tgt, package, tool, arguments):
            raise ExternalEvidenceError("unavailable", "Daon2 호출 실패")

        self._live(self._scope_evidence(failing))
        check = self.pipeline.ruleset(ctx_for("generate")[0], self.template, [])
        self.assertEqual((check["id"], check["status"]), ("terms_rule_consistency", "skipped"))
        document = self._generate_completed()["document"]
        self.assertEqual(next(c for c in document["checks"] if c["id"] == "terms_rule_consistency")["status"], "skipped")

    def test_unexpected_exception_in_rule_consistency_is_skipped_not_raised(self):
        evidence = self._scope_evidence(lambda target, package, tool, arguments: self._daon2_with_one_rule(package, tool, arguments))
        self._live(evidence)
        self.llm.responder = lambda prompt: (_ for _ in ()).throw(RuntimeError("모델 연결 secret-token-xyz"))
        with self.assertLogs("daon2_user_api.authoring.pipeline", level="WARNING") as logs:
            check = self.pipeline.ruleset(ctx_for("generate")[0], self.template, [{"key": "a", "title": "A", "paragraphs": [{"text": "x"}]}])
        self.assertEqual((check["id"], check["status"]), ("terms_rule_consistency", "skipped"))
        self.assertTrue(check["reason"])
        self.assertNotIn("secret-token-xyz", check["reason"] + " ".join(logs.output))
        document = self._generate_completed()["document"]
        self.assertEqual(next(c for c in document["checks"] if c["id"] == "terms_rule_consistency")["status"], "skipped")

    def test_rule_consistency_renews_lease_and_passes_cancel_check(self):
        cancel_args = []
        original = self.llm.generate

        def generate(context, prompt, cancel_check=None):
            cancel_args.append(cancel_check)
            return original(context, prompt, cancel_check=cancel_check)

        self.llm.generate = generate
        self._live(self._scope_evidence(lambda target, package, tool, arguments: self._daon2_with_one_rule(package, tool, arguments)))
        self.llm.responder = lambda prompt: {"rows": []}
        ctx, progress = ctx_for("generate")
        check = self.pipeline.ruleset(ctx, self.template, [{"key": "a", "title": "A", "paragraphs": [{"text": "x"}]}])
        self.assertEqual(check["status"], "done")
        self.assertTrue(progress and all(pct == 92 for pct, _ in progress))
        self.assertEqual(cancel_args, [ctx.cancel_check])

    def test_cancel_or_lease_lost_during_rule_consistency_propagates(self):
        from daon2_user_api.studio_v2_generation import StudioCancelled
        from daon2_user_api.studio_v2_queue import StudioV2QueueError

        for error in (StudioCancelled(), StudioV2QueueError("STUDIO_JOB_LEASE_LOST")):
            def daon2(target, package, tool, arguments, error=error):
                raise error
            self._live(self._scope_evidence(daon2))
            with self.assertRaises(type(error)):
                self.pipeline.ruleset(ctx_for("generate")[0], self.template, [{"key": "a", "title": "A", "paragraphs": [{"text": "x"}]}])

    def test_prepare_failure_is_skipped_and_generation_completes(self):
        from types import SimpleNamespace

        from daon2_user_api.question_external_evidence import ExternalEvidenceError

        def prepare(ctx):
            raise ExternalEvidenceError("unavailable", "지식 서비스 실패")

        self._live(SimpleNamespace(prepare=prepare))
        check = self.pipeline.ruleset(ctx_for("generate")[0], self.template, [])
        self.assertEqual((check["id"], check["status"], check["reason"]), ("terms_rule_consistency", "skipped", "점검을 실행하지 못했습니다"))
        document = self._generate_completed()["document"]
        self.assertEqual(next(c for c in document["checks"] if c["id"] == "terms_rule_consistency")["status"], "skipped")

    def _generate_completed(self):
        # 점검의 모델 호출(rule_mapping)은 예외를 던지고 본문 작성 호출만 정상 응답한다
        self.llm.responder = lambda prompt: terms_responder(prompt) if prompt.schema_name == "authoring_section" else (_ for _ in ()).throw(RuntimeError("x"))
        result = self.generate()
        self.assertEqual(result.content["state"], "completed")
        return result.content

    def test_registered_ontology_without_approved_notebook_scope_explains_scope(self):
        from types import SimpleNamespace

        self.connectors.list = lambda ctx: [{"connector_id": CONNECTOR, "kind": "daon2", "status": "verified", "virtual": False}]
        self.pipeline._evidence = SimpleNamespace(prepare=lambda ctx: None, concepts=lambda target, terms: self.fail("조회 범위가 없습니다"))
        check = self.pipeline._terms_units(ctx_for("generate")[0], {"units": []}, [])
        self.assertEqual((check["status"], check["reason"]), ("skipped", "노트북에서 사용할 수 있는 승인 지식 범위가 없습니다"))

    def test_analyze_has_no_requirements_and_assigns_base_clauses_by_section_hints(self):
        reviewed = self.pipeline.analyze(ctx_for("analyze")[0], self.session)
        self.assertEqual((reviewed["state"], reviewed["requirements"]), ("review", []))
        sections = {s["key"]: s for s in reviewed["plan"]["sections"]}
        self.assertEqual(list(sections), [s["key"] for s in self.template.sections])
        self.assertTrue(sections["premium"]["knowledge_refs"])
        self.assertTrue(all(s["requirement_ids"] == [] for s in sections.values()))
        self.assertNotIn("search_law", [c[1] for c in self.connectors.calls])  # 약관은 법령 검색을 하지 않는다
        self.assertNotIn("extract", " ".join(p.schema_name for p in self.llm.prompts))  # 요구사항 추출 호출 없음
        self.assertFalse([p for p in self.llm.prompts if p.schema_name in {"rfp_requirements", "authoring_plan"}])

    def generate(self):
        reviewed = self.pipeline.analyze(ctx_for("analyze")[0], self.session)
        self.store["s"] = S.transition(reviewed, "generating")
        return AuthoringGenerator(self.pipeline).generate(ctx_for("generate")[0])

    def test_generated_terms_carry_change_marks_deletions_and_rule_check(self):
        result = self.generate()
        document = result.content["document"]
        self.assertEqual((document["style"], document["coverage"], result.sources), ("terms", [], []))
        premium = next(s for s in document["sections"] if s["key"] == "premium")
        self.assertEqual([p["diff"]["tag"] for p in premium["paragraphs"]], ["unchanged", "modified", "new"])
        self.assertTrue(premium["delete_suggested"])  # 새 초안이 잇지 않은 기준 문장
        summary = next(c for c in document["checks"] if c["id"] == "terms_change_summary")["summary"]
        self.assertGreaterEqual(summary["unchanged"], 1)
        self.assertGreaterEqual(summary["modified"], 1)
        self.assertGreaterEqual(summary["new"], 1)
        ruleset = next(c for c in document["checks"] if c["id"] == "terms_required_clauses")
        self.assertEqual((ruleset["status"], len(ruleset["results"])), ("done", 7))
        self.assertFalse([c for c in document["checks"] if c["id"] in {"rfp_requirement_coverage", "law_crosscheck"}])
        self.assertEqual({e["origin"] for e in result.evidence}, {"mcp_daon_rag"})
        self.assertIn("기준 약관", self.llm.prompts[-1].system)


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.pipeline, self.store, self.llm, self.connectors = make_pipeline(contract_responder)
        self.template, self.session = answered("contract_draft", [
            {"key": "contract_type", "value": "용역계약"},
            {"key": "base_contract", "knowledge_ref": {"connector_id": CONNECTOR, **COLLECTIONS[2], "document_ids": [CONTRACT_DOC["document_id"]]}}])

    def test_analyze_adds_law_articles_per_section_from_the_law_tool(self):
        reviewed = self.pipeline.analyze(ctx_for("analyze")[0], self.session)
        laws = [k for k in reviewed["knowledge"] if k["ref"].startswith("L")]
        self.assertTrue(laws)
        self.assertIn("search_law", [c[1] for c in self.connectors.calls])
        self.assertTrue(all(k.get("section_key") and k["text"] for k in laws))
        planned = [r for s in reviewed["plan"]["sections"] for r in s["knowledge_refs"] if r.startswith("L")]
        self.assertTrue(planned)

    def test_generate_builds_law_crosscheck_with_safe_relations_and_law_evidence(self):
        reviewed = self.pipeline.analyze(ctx_for("analyze")[0], self.session)
        self.store["s"] = S.transition(reviewed, "generating")
        result = AuthoringGenerator(self.pipeline).generate(ctx_for("generate")[0])
        document = result.content["document"]
        self.assertIn("법률 자문이 아닌", document["notice"])
        law = next(c for c in document["checks"] if c["id"] == "law_crosscheck")
        self.assertEqual(law["status"], "done")
        self.assertIn("법률 자문이 아닌", law["notice"])
        self.assertTrue(law["rows"])
        relations = {r["relation"] for r in law["rows"]}
        self.assertLessEqual(relations, {"related", "possible_conflict"})  # 알 수 없는 값은 related로 낮춘다
        self.assertEqual(law["rows"][0]["relation"], "possible_conflict")
        self.assertEqual(law["summary"]["possible_conflict"], 1)
        self.assertTrue(any(e["origin"] == "mcp_law" and e["external_ref"]["tool"] == "get_law_text" for e in result.evidence))
        self.assertTrue(next(c for c in document["checks"] if c["id"] == "contract_required_clauses")["status"] == "done")

    def test_without_a_law_connector_the_law_check_is_skipped_not_failed(self):
        self.connectors.list = lambda ctx: [{"connector_id": "kc-" + "b" * 32, "kind": "daon2", "status": "verified"}]  # 법령 종류 Connector 없음
        reviewed = self.pipeline.analyze(ctx_for("analyze")[0], self.session)
        self.assertIn("LAW_CONNECTOR_UNAVAILABLE", reviewed["analysis_warnings"])
        self.store["s"] = S.transition(reviewed, "generating")
        document = AuthoringGenerator(self.pipeline).generate(ctx_for("generate")[0]).content["document"]
        law = next(c for c in document["checks"] if c["id"] == "law_crosscheck")
        self.assertEqual((law["status"], law["reason"]), ("skipped", "no_law_articles"))


class ExportTests(unittest.TestCase):
    @staticmethod
    def docx_text(result):
        import io
        import zipfile
        from xml.etree import ElementTree

        from daon2_user_api.studio_v2_export import export_v2
        evidence = [{"ref_id": e["ref_id"], "origin": e["origin"], "locator_kind": e["locator_kind"], "locator_value": e["locator_value"], "source_name": "기준 문서"} for e in result.evidence]
        output = {"output_id": "sv2-x", "type_id": "authored_document", "title": "초안", "status": "completed", "evidence": evidence, "revision": {"revision_no": 3, "content": result.content}}
        archive = zipfile.ZipFile(io.BytesIO(export_v2("docx", output).content))
        for name in archive.namelist():
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(archive.read(name))
        return archive.read("word/document.xml").decode()

    def test_terms_docx_marks_changes_deletions_and_summary_without_requirement_appendix(self):
        test = TermsTests("test_generated_terms_carry_change_marks_deletions_and_rule_check")
        test.setUp()
        text = self.docx_text(test.generate())
        for needle in ("[수정]", "[신규]", "삭제 제안", "기준 약관 대비 변경 요약", "부록 B. 근거 목록", "부록 C. 가정과 미결 항목"):
            self.assertIn(needle, text, needle)
        self.assertNotIn("부록 A. 요구사항 대응표", text)

    def test_docx_rule_consistency_section(self):
        from types import SimpleNamespace
        notice = "참고 점검입니다. 규칙 판정은 Daon2 승인 규칙의 시뮬레이션이고, 초안 해석은 모델이 읽은 결과입니다. 최종 판단은 담당자가 합니다."
        scenario = {"facts": [{"label": "가입 연령", "value_text": "65세 이상"}], "daon2": "applies", "draft": "not_applies", "quote": "65세 이상은 가입할 수 없다", "quote_mismatch": False}
        check = {"id": "terms_rule_consistency", "title": "승인 규칙 사례 대조", "status": "done", "notice": notice, "packages": [],
                 "summary": {"match": 1, "mismatch": 1, "no_clause": 1, "undetermined": 1},
                 "rules": [{"ruleset_id": "r1", "revision": 2, "name": "불일치규칙갑", "work_package_name": "wp", "verdict": "mismatch", "section_key": "a", "section_title": "제2조", "scenarios": [scenario],
                            "evidence": [{"evidence_id": "e0", "resolved": True, "document_id": "d", "document_version": "v", "block_id": "b", "page_no": 3, "block_no": 2},
                                         {"evidence_id": "ev-unresolved", "resolved": False}]},
                           {"ruleset_id": "r2", "revision": 1, "name": "판정불가규칙을", "work_package_name": "wp", "verdict": "undetermined", "reason": "미지원 조건", "section_key": "a", "section_title": "제2조", "scenarios": [], "evidence": []},
                           {"ruleset_id": "r3", "revision": 1, "name": "일치규칙병", "work_package_name": "wp", "verdict": "match", "section_key": "a", "section_title": "제1조", "scenarios": [], "evidence": [], "unanswered": 2, "quote_mismatch": False},
                           {"ruleset_id": "r4", "revision": 1, "name": "조항없음규칙정", "work_package_name": "wp", "verdict": "no_clause", "section_key": "a", "section_title": "제1조", "scenarios": [], "evidence": [], "unanswered": 1, "quote_mismatch": True}]}
        document = {"title": "초안", "notice": "AI", "style": "terms", "sections": [{"key": "a", "title": "A", "paragraphs": []}], "checks": [check], "coverage": [], "open_items": [], "assumptions": []}
        text = self.docx_text(SimpleNamespace(content={"document": document}, evidence=[]))
        for needle in ("승인 규칙 사례 대조", "일치 1 · 불일치 1 · 대응 조항 없음 1 · 판정 불가 1", "최종 판단은 담당자가 합니다", "불일치규칙갑", "65세 이상", "결론 적용", "결론 미적용",
                       "65세 이상은 가입할 수 없다", "판정불가규칙을", "미지원 조건", "일치규칙병 (답하지 않은 사례 2개)",
                       "조항없음규칙정 (인용 불일치 · 대응 조항: 제1조)", "불일치규칙갑 규칙 근거", "3쪽 2번 블록", "ev-unresolved (위치 미확인)"):
            self.assertIn(needle, text, needle)
        for header in ("규칙", "사례", "Daon2", "초안", "인용"):
            self.assertIn(f">{header}<", text, header)

    def test_contract_docx_has_law_crosscheck_table_and_disclaimer(self):
        test = ContractTests("test_generate_builds_law_crosscheck_with_safe_relations_and_law_evidence")
        test.setUp()
        reviewed = test.pipeline.analyze(ctx_for("analyze")[0], test.session)
        test.store["s"] = S.transition(reviewed, "generating")
        text = self.docx_text(AuthoringGenerator(test.pipeline).generate(ctx_for("generate")[0]))
        for needle in ("법령 대조표", "법률 자문이 아닌", "충돌 가능(확인 필요)", "관련 법령 조문"):
            self.assertIn(needle, text, needle)


class ExportFormatRestrictionTests(unittest.TestCase):
    """WO-N11 ① 작업 3: 작성 문서는 정한 형식(output_formats)만 내려받는다. PDF는 없앴다(신산님 2026-12-01)."""

    DOCUMENT = {"title": "이용약관", "notice": "AI 초안", "style": "terms", "coverage": [], "checks": [], "open_items": [], "assumptions": [],
                "sections": [{"key": "a", "title": "제1조 (목적)", "paragraphs": [{"text": "이 약관은 서비스 이용 조건을 정한다.", "refs": []}]},
                             {"key": "b", "title": "제2조 (정의)", "paragraphs": [{"text": "회원이란 가입한 사람을 말한다.", "refs": []}]}]}

    def service(self, formats="unset", choices=None, type_id="authored_document", document=None):
        from daon2_user_api.studio_v2_service import StudioV2Service

        class Service(StudioV2Service):
            def __init__(self):
                pass

            def get_output(self, context, output_id, revision=None):  # type: ignore[no-untyped-def]
                content = {"template_id": "x", "document": document}
                if formats != "unset":
                    content["output_formats"] = formats
                if choices is not None:
                    content["output_choices"] = choices
                return {"output_id": output_id, "type_id": type_id, "title": "t", "status": "completed", "evidence": [],
                        "revision": {"revision_no": 1, "content": content}}

        return Service()

    def assertRejected(self, service, format_name):
        from daon2_user_api.studio_workspace import StudioError
        with self.assertRaises(StudioError) as rejected:
            service.export(CTX, "sv2-x", format_name, None)
        self.assertEqual((rejected.exception.code, rejected.exception.status), ("EXPORT_FORMAT_UNSUPPORTED", 400))

    def test_authored_document_exports_only_chosen_format(self):
        service = self.service(["pptx"], ["docx", "pptx"], document=self.DOCUMENT)
        self.assertTrue(service.export(CTX, "sv2-x", "pptx", None))
        self.assertRejected(service, "docx")
        self.assertRejected(service, "pdf")

    def test_authored_document_pdf_always_rejected(self):
        self.assertRejected(self.service(["docx"], ["docx", "pptx"], document=self.DOCUMENT), "pdf")
        self.assertRejected(self.service("unset", None, document=self.DOCUMENT), "pdf")  # 신산님 2026-12-01 PDF 없앰

    def test_old_document_with_two_formats_exports_both(self):
        service = self.service(["docx", "pptx"], document=self.DOCUMENT)
        self.assertTrue(service.export(CTX, "sv2-x", "docx", None))
        self.assertTrue(service.export(CTX, "sv2-x", "pptx", None))

    def test_old_document_without_output_formats_uses_choices(self):
        service = self.service("unset", ["docx"], document=self.DOCUMENT)
        self.assertTrue(service.export(CTX, "sv2-x", "docx", None))
        self.assertRejected(service, "pptx")

    def test_session_without_format_info_still_exports_docx_and_pptx(self):
        service = self.service("unset", None, document=self.DOCUMENT)  # 제안서 등 기존 세션(형식 정보 없음)은 그대로
        self.assertTrue(service.export(CTX, "sv2-x", "docx", None))
        self.assertTrue(service.export(CTX, "sv2-x", "pptx", None))

    def test_terms_document_exports_pptx(self):
        import io
        from pptx import Presentation

        exported = self.service(["pptx"], document=self.DOCUMENT).export(CTX, "sv2-x", "pptx", None)
        presentation = Presentation(io.BytesIO(exported.content))
        text = chr(10).join(shape.text_frame.text for slide in presentation.slides for shape in slide.shapes if shape.has_text_frame)
        self.assertIn("제1조 (목적)", text)
        self.assertIn("제2조 (정의)", text)

    def test_other_types_keep_pdf_export(self):
        from daon2_user_api.studio_v2_types import STUDIO_V2_TYPES
        self.assertNotIn("pdf", STUDIO_V2_TYPES["authored_document"].export_formats)
        for type_id in ("slides", "quiz"):
            self.assertIn("pdf", STUDIO_V2_TYPES[type_id].export_formats)


STYLE_QUESTION = "양식으로 삼을 기존 문서를 선택해 주세요."


class StyleReferencesAndFormatsTests(unittest.TestCase):
    """WO-N11 ① 작업 1: 학습 문서 입력(style_references)과 템플릿 출력 형식."""

    def test_all_builtin_templates_offer_docx_and_pptx(self):
        for item in REGISTRY.list():
            template = REGISTRY.get(item["template_id"])
            self.assertEqual(list(template.output["formats"]), ["docx", "pptx"], template.template_id)
            self.assertEqual(list(template.output["default"]), ["docx"], template.template_id)

    def test_org_template_formats_widened(self):
        raw = {"template_id": "org_memo", "title": "메모", "version": 1, "analysis": "free_outline", "inputs": [{"key": "goal", "question": "q", "kind": "text", "required": True}],
               "knowledge": [], "sections": [{"key": "a", "title": "A"}], "checks": [], "output": {"formats": ["docx"], "default": ["docx"]}}

        class Provider:
            def active(self, tenant_id):
                return [raw]

            def get(self, tenant_id, template_id, version):
                return raw

        registry = TemplateRegistry(org_provider=Provider())
        for template in (registry.get("org_memo", "t1"), registry._org_templates("t1")["org_memo"]):
            session = S.new_session(template)
            self.assertEqual(session["output_choices"], ["docx", "pptx"])
            self.assertEqual(session["output_formats"], ["docx"])
        self.assertEqual(raw["output"]["formats"], ["docx"])  # 등록된 정의는 바꾸지 않는다

    def test_style_references_input_offered_for_contract_and_general(self):
        for template_id in ("contract_draft", "general_document"):
            template = REGISTRY.get(template_id)
            session = S.new_session(template, mode="agent", notebook_references=True)
            items = {i["key"]: i for i in S._inputs(template, session)}
            self.assertEqual(S._inputs(template, session)[-1]["key"], "style_references")
            item = items["style_references"]
            self.assertEqual((item["kind"], item["required"], item["max_sources"], item["question"]), ("source_ref", False, 5, STYLE_QUESTION))
            session = S.apply_answers(template, session, [{"key": k, "value": "x"} for k, i in items.items() if i["required"] and i["kind"] in ("text", "structured")]
                                      + [{"key": k, "value": i["choices"][0]} for k, i in items.items() if i["required"] and i["kind"] == "choice"])
            self.assertIn("style_references", [q["key"] for q in session["pending_questions"]], template_id)
            self.assertNotIn("style_references", [i["key"] for i in template.inputs])

    def test_reference_templates_do_not_get_style_references(self):
        for template_id in ("rfp_response_proposal", "reference_proposal_draft", "insurance_terms_draft"):
            template = REGISTRY.get(template_id)
            session = S.new_session(template, mode="agent", notebook_references=True)
            self.assertNotIn("style_references", [i["key"] for i in S._inputs(template, session)], template_id)
            self.assertEqual(S.reference_input_key(template), S.REFERENCE_INPUTS[template_id])

    def test_style_references_become_reference_versions(self):
        template = REGISTRY.get("contract_draft")
        session = S.new_session(template, notebook_references=True)
        session = S.apply_answers(template, session, [{"key": "style_references", "source_version_ids": ["sv-1", "sv-2"]}])
        self.assertEqual(S.reference_versions(template, session), ["sv-1", "sv-2"])
        self.assertEqual(S.generation_versions(template, session), ["sv-1", "sv-2"])
        self.assertEqual(S.reference_versions(template, S.new_session(template)), [])

    def test_notebook_references_in_legacy_mode(self):
        for template_id in ("contract_draft", "general_document", "insurance_terms_draft"):
            session = S.new_session(REGISTRY.get(template_id), mode="legacy", notebook_references=True)
            self.assertIs(session["notebook_references"], True, template_id)
        self.assertNotIn("notebook_references", S.new_session(REGISTRY.get("contract_draft")))


if __name__ == "__main__":
    unittest.main()
