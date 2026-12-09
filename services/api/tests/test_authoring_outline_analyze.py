"""WO-N12 작업 2: 목차 템플릿의 분석 단계(목차 파일 → RFP 작성 요령 → 기본 장 6개)."""
from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace

from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.templates import TemplateRegistry
from daon2_user_api.studio_source_reader import SourceSection, SourceText
from daon2_user_api.studio_v2_generation import GenerationContext
from daon2_user_api.studio_workspace import StudioContext

CTX = StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")
REGISTRY = TemplateRegistry()

RFP_GUIDE = ("Ⅴ. 제안서 작성 요령\n제안서는 40쪽 이내로 작성하며 표지와 목차는 쪽수에서 제외한다.\n"
             "Ⅰ. 사업 이해\nⅡ. 기술 부문\n1. 시스템 구성\n2. 보안 대책\nⅢ. 사업 관리")
RFP_SCORES = "사업 이해 10점\n기술 부문 60점\n사업 관리 30점"
OUTLINE_TEXT = "목차\nⅠ. 추진 전략\n1. 사업 목표\nⅡ. 기술 부문\n1. 시스템 구성\n2. 보안 대책"

DOCUMENTS = {
    "rfp-v1": ("요구서.pdf", [(None, "1. 사업 개요\n본 사업은 민원 시스템을 고도화한다.\n보안 대책을 제시해야 한다."),
                            (None, RFP_GUIDE), ("평가 항목 및 배점", RFP_SCORES)]),
    "rfp-plain": ("요구서.pdf", [(None, "1. 사업 개요\n본 사업은 민원 시스템을 고도화한다.\n보안 대책을 제시해야 한다.")]),
    "rfp-sections": ("요구서.pdf", [(None, "보안 대책을 제시해야 한다.\n제안서 목차: 수행 방안, 추진 일정")]),
    "outline-v1": ("목차.docx", [(None, OUTLINE_TEXT)]),
    "proposal-v1": ("기존 제안서.docx", [(None, "시범 운영에서는 단계별 인수 목록을 사용한다.")]),
}

FILE_DATA = {"items": [{"level": 1, "title": "추진 전략", "pages": None, "score": None},
                       {"level": 2, "title": "1. 사업 목표", "pages": 4, "score": None},
                       {"level": 1, "title": "Ⅱ. 기술 부문", "pages": None, "score": None},
                       {"level": 2, "title": "시스템 구성", "pages": None, "score": None},
                       {"level": 2, "title": "보안 대책", "pages": None, "score": None}],
             "page_limit": None, "excludes": {"cover": False, "toc": False, "divider": False}, "rule_quote": ""}
BAD_FILE_DATA = {"items": [{"level": 1, "title": "지어낸 장", "pages": None, "score": None},
                           {"level": 1, "title": "기술 부문", "pages": None, "score": None},
                           {"level": 1, "title": "없는 항목", "pages": None, "score": None}],
                 "page_limit": None, "excludes": {"cover": False, "toc": False, "divider": False}, "rule_quote": ""}
RFP_DATA = {"items": [{"level": 1, "title": "사업 이해", "pages": None, "score": 10},
                      {"level": 1, "title": "기술 부문", "pages": None, "score": 60},
                      {"level": 2, "title": "1. 시스템 구성", "pages": None, "score": None},
                      {"level": 2, "title": "보안 대책", "pages": None, "score": None},
                      {"level": 1, "title": "Ⅲ. 사업 관리", "pages": None, "score": 30}],
            "page_limit": 40, "excludes": {"cover": True, "toc": True, "divider": True},
            "rule_quote": "표지와 목차는 쪽수에서 제외한다"}
DESIGN = {"sections": [{"key": "approach", "title": "수행", "subsections": [{"title": "단계별 수행"}, {"title": "산출물"}]}]}
META_KEYS = {"origin", "page_limit", "excludes", "rfp_outline", "warnings", "next_key", "requirements_for", "source_chars", "reference_stages"}


class Reader:
    def __init__(self):
        self.calls = []

    def read(self, context, ids, **options):
        self.calls.append((tuple(ids), options))
        return tuple(SourceText(version, version, DOCUMENTS[version][0],
                                tuple(SourceSection(version, None, "page", str(n), heading, text)
                                      for n, (heading, text) in enumerate(DOCUMENTS[version][1], 1)), False)
                     for version in ids)


class LLM:
    def __init__(self, file_data=FILE_DATA):
        self.prompts, self.file_data = [], file_data

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        name = prompt.schema_name
        if name == "rfp_requirements":
            data = {"requirements": []}
        elif name == "authoring_outline_extract":
            data = copy.deepcopy(self.file_data if "[출처] 목차 파일" in prompt.user else RFP_DATA)
        elif name == "authoring_outline":
            data = copy.deepcopy(DESIGN)
        else:  # 문체 지침 등
            data = {"guide_lines": []}
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")

    def calls(self, name):
        return [prompt for prompt in self.prompts if prompt.schema_name == name]


def _job(progress):
    return GenerationContext(CTX, "sv2-x", "authored_document", None, {"step": "analyze"}, (), "", "ko", "create",
                             lambda p, n: progress.append((p, n)), lambda: None)


def _collected(rfp="rfp-v1", outline=None, template_id="rfp_response_proposal"):
    template = REGISTRY.get(template_id)
    current = S.new_session(template, mode="agent", notebook_references=True)
    answers = [{"key": "rfp_document", "source_version_ids": [rfp]}] if template_id == "rfp_response_proposal" else [
        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]}, {"key": "purpose", "value": "새 고객용 운영 제안서"}]
    if outline:
        answers.append({"key": "outline_document", "source_version_ids": [outline]})
    return S.apply_answers(template, current, answers, skip_remaining=True)


class AnalyzeOutlineTests(unittest.TestCase):
    def setUp(self):
        self.reader, self.llm, self.progress = Reader(), LLM(), []

    def analyze(self, session):
        pipeline = AuthoringPipeline(REGISTRY, self.reader, self.llm, None, lambda ctx, oid: None)
        return pipeline.analyze(_job(self.progress), session)

    def test_analyze_uses_file_outline_and_rfp_meta(self):
        result = self.analyze(_collected(outline="outline-v1"))
        self.assertEqual(result["state"], "review")
        meta = result["outline_meta"]
        self.assertEqual(set(meta), META_KEYS)
        self.assertEqual(meta["origin"], "file")
        self.assertEqual(meta["page_limit"], 40)
        self.assertEqual(meta["excludes"], {"cover": True, "toc": True, "divider": False})
        self.assertEqual(meta["warnings"], [])
        self.assertIsNone(meta["requirements_for"])
        self.assertEqual([(r["level"], r["title"], r["score"]) for r in meta["rfp_outline"]],
                         [(1, "사업 이해", 10), (1, "기술 부문", 60), (2, "시스템 구성", None), (2, "보안 대책", None), (1, "사업 관리", 30)])
        outline = result["outline"]
        self.assertEqual([(i["level"], i["title"], i["pages"], i["source"]) for i in outline],
                         [(1, "추진 전략", None, "file"), (2, "사업 목표", 4, "file"), (1, "기술 부문", None, "file"),
                          (2, "시스템 구성", None, "file"), (2, "보안 대책", None, "file")])
        self.assertEqual([i["key"] for i in outline], ["o1", "o2", "o3", "o4", "o5"])
        self.assertEqual(meta["next_key"], 6)
        # 같은 제목의 RFP 항목은 배점을 쓰도록 이어 둔다.
        technical = next(r for r in meta["rfp_outline"] if r["title"] == "기술 부문")
        self.assertEqual(outline[2]["rfp_ref"], technical["key"])
        self.assertNotIn("rfp_ref", outline[0])
        self.assertEqual(len(self.llm.calls("authoring_outline_extract")), 2)
        self.assertEqual(self.llm.calls("authoring_outline"), [])
        self.assertEqual(result["units"], [])
        self.assertEqual([(s["key"], s["title"]) for s in result["plan"]["sections"]], [("o1", "추진 전략"), ("o3", "기술 부문")])
        self.assertIn((50, "목차 읽기"), self.progress)
        # F8-06: 기본 분량을 원문 양에 맞추려고 근거 원문(RFP·참고 문서) 본문 글자 수를 남긴다(목차 파일은 넣지 않는다)
        self.assertEqual(meta["source_chars"], sum(len(text) for _, text in DOCUMENTS["rfp-v1"][1]))
        outline_reads = [options for ids, options in self.reader.calls if ids == ("outline-v1",)]
        self.assertEqual(outline_reads, [{"require_body": True}])

    def test_analyze_unusable_file_falls_back_to_rfp_with_warning(self):
        self.llm = LLM(file_data=BAD_FILE_DATA)
        result = self.analyze(_collected(outline="outline-v1"))
        meta = result["outline_meta"]
        self.assertEqual(meta["origin"], "rfp")
        self.assertEqual(meta["warnings"], ["OUTLINE_FILE_UNUSABLE"])
        outline = result["outline"]
        self.assertEqual([(i["level"], i["title"], i["source"]) for i in outline],
                         [(1, "사업 이해", "rfp"), (1, "기술 부문", "rfp"), (2, "시스템 구성", "rfp"), (2, "보안 대책", "rfp"), (1, "사업 관리", "rfp")])
        self.assertEqual([i["rfp_ref"] for i in outline], [r["key"] for r in meta["rfp_outline"]])
        self.assertEqual(meta["page_limit"], 40)
        self.assertEqual(len(self.llm.calls("authoring_outline_extract")), 2)
        self.assertEqual(result["units"], [])

    def test_analyze_requirement_sections_become_outline(self):
        result = self.analyze(_collected(rfp="rfp-sections"))
        meta = result["outline_meta"]
        self.assertEqual((meta["origin"], meta["warnings"]), ("rfp", []))
        self.assertEqual([(i["title"], i["source"]) for i in result["outline"]], [("수행 방안", "rfp"), ("추진 일정", "rfp")])
        self.assertFalse([r for r in result["requirements"] if r["category"] in {"제안서 목차", "proposal sections"}])
        self.assertTrue(result["requirements"])

    def test_analyze_default_outline_when_rfp_has_none(self):
        result = self.analyze(_collected(rfp="rfp-plain"))
        meta = result["outline_meta"]
        self.assertEqual(meta["origin"], "default")
        self.assertEqual(meta["warnings"], ["RFP_OUTLINE_NOT_FOUND"])
        self.assertEqual(meta["rfp_outline"], [])
        self.assertIsNone(meta["page_limit"])
        outline = result["outline"]
        self.assertEqual([i["title"] for i in outline if i["level"] == 1],
                         ["사업의 이해", "제안 개요", "수행 방안", "추진 일정", "투입 조직", "사업비"])
        self.assertEqual([i["title"] for i in outline if i["level"] == 2], ["단계별 수행", "산출물"])
        self.assertEqual({(i["source"], i["pages"]) for i in outline}, {("default", None)})
        self.assertEqual(len(self.llm.calls("authoring_outline")), 1)
        self.assertEqual(self.llm.calls("authoring_outline_extract"), [])
        self.assertEqual(len(result["plan"]["sections"]), 6)
        self.assertEqual(result["units"], [])

    def test_default_outline_design_has_no_learning_documents(self):
        template = REGISTRY.get("rfp_response_proposal")
        current = S.new_session(template, mode="agent", notebook_references=True)
        collected = S.apply_answers(template, current, [{"key": "rfp_document", "source_version_ids": ["rfp-plain"]},
                                                        {"key": "reference_proposals", "source_version_ids": ["proposal-v1"]}], skip_remaining=True)
        result = self.analyze(collected)
        self.assertEqual(result["outline_meta"]["origin"], "default")
        self.assertIn("style_profile", result)  # 문체 분석은 학습 문서를 그대로 쓴다
        design = self.llm.calls("authoring_outline")[0].user
        self.assertNotIn("시범 운영에서는 단계별 인수 목록을 사용한다.", design)
        self.assertNotIn("[참고 문서 또는 기준 약관]", design)
        self.assertNotIn("[학습 문서의 장·절 제목]", design)

    def test_analyze_reference_proposal_without_rfp_uses_file_then_default(self):
        result = self.analyze(_collected(template_id="reference_proposal_draft", outline="outline-v1"))
        self.assertEqual(result["outline_meta"]["origin"], "file")
        self.assertEqual(result["outline_meta"]["rfp_outline"], [])
        self.assertEqual(len(self.llm.calls("authoring_outline_extract")), 1)
        self.assertEqual(result["outline_meta"]["source_chars"], sum(len(text) for _, text in DOCUMENTS["proposal-v1"][1]))
        self.assertIn("reference_stages", result["outline_meta"])
        self.assertIsNone(result["source_scale"])  # 다시 분석하면 이전 확정의 분량 비율을 지운다
        plain = AuthoringPipeline(REGISTRY, self.reader, LLM(), None, lambda ctx, oid: None).analyze(
            _job([]), _collected(template_id="reference_proposal_draft"))
        self.assertEqual((plain["outline_meta"]["origin"], plain["outline_meta"]["warnings"]), ("default", []))

    def test_analyze_terms_template_unchanged(self):
        template = REGISTRY.get("insurance_terms_draft")
        current = S.new_session(template, mode="agent")
        collected = S.apply_answers(template, current, [{"key": "product_type", "value": "자동차보험"}], skip_remaining=True)
        result = self.analyze(collected)
        self.assertEqual(result["state"], "review")
        self.assertNotIn("outline", result)
        self.assertNotIn("outline_meta", result)
        self.assertTrue(result["units"])
        self.assertEqual(self.llm.calls("authoring_outline_extract"), [])


if __name__ == "__main__":
    unittest.main()
