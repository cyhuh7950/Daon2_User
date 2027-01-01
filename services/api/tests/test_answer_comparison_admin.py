"""답변 비교 관리자 기능(WO-N18): 사례 확인, 가림, 셈, 호출 직전의 문, 실행기, HTTP 경로. 실제 DB는 test_answer_comparison_postgres.py가 확인한다."""
import importlib.util
import json
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from daon2_user_api.answer_comparison import DOCUMENTS, ONTOLOGY, ArmRun, Case, Compared, ModelCall
from daon2_user_api.answer_comparison_run import DEADLINE, Halted, OpenGate, RecordingConnectors, Runner
from daon2_user_api.answer_comparison_store import (
    NOTHING, AnswerComparisonError, ComparisonJob, arm_record, case_status, check_marks, explained, guessable, neutral_answer, neutral_text, neutral_title, parse_cases, summarize,
)
from daon2_user_api.answer_comparison_worker import ARM_SECONDS, JobGate, enabled
from daon2_user_api.question_answerability import FAILED_NOTICE, GUARD_FAILED_NOTICE, JUDGMENT_GUIDE, MISSING_PREFIX, NO_BASIS_NOTICE
from daon2_user_api.question_answering_service import QuestionAnsweringService

ROW = {"id": "A01", "group": "가능", "question": " 질문 "}
CALL = ModelCall("h", "m", "m")


def test_cases_are_taken_whole_or_not_at_all():
    assert parse_cases([ROW]) == [{"id": "A01", "group": "가능", "question": "질문", "answer": "", "condition": "", "sources": []}]
    for rows, at, field in (([], 0, "cases"), ("x", 0, "cases"), ([ROW] * 201, 0, "cases"), ([ROW, ROW], 2, "id"), ([ROW, {**ROW, "id": "-x"}], 2, "id"), ([{**ROW, "extra": 1}], 1, "extra"),
                            ([{**ROW, "question": " "}], 1, "question"), ([{**ROW, "answer": 3}], 1, "answer"), ([{**ROW, "question": "가" * 4001}], 1, "question"),
                            ([{**ROW, "sources": ["a"] * 11}], 1, "sources"), ([3], 1, "case"), ([{**ROW, "group": "x\x00"}], 1, "group")):
        with pytest.raises(AnswerComparisonError) as caught:
            parse_cases(rows)
        assert caught.value.code == "COMPARISON_CASES_INVALID" and caught.value.details == {"case": at, "field": field}


def test_every_fixed_notice_reads_the_same():
    said = {neutral_answer(text) for text in (NO_BASIS_NOTICE, FAILED_NOTICE, GUARD_FAILED_NOTICE, QuestionAnsweringService.NO_KNOWLEDGE_ANSWER)}
    assert said == {NOTHING}
    assert "규칙" not in neutral_answer(MISSING_PREFIX + "\n- 나이") and "나이" in neutral_answer(MISSING_PREFIX + "\n- 나이")
    assert neutral_title("규칙 판정 · 기준") == "기준" and neutral_title("약관 본문") == "약관 본문"
    assert neutral_text(f"승인 규칙 판정: 이름\n질문에서 확인한 내용: 값\n{JUDGMENT_GUIDE}") == "내용: 이름\n질문의 내용: 값"


def test_what_a_reader_could_guess_is_marked():
    plain = ArmRun(DOCUMENTS, calls=(CALL,), sources=(("약관", 1),))
    assert not guessable(plain)
    assert guessable(ArmRun(ONTOLOGY)) and guessable(ArmRun(ONTOLOGY, calls=(ModelCall("h", "m", "m", (), "prepare"),)))
    assert guessable(ArmRun(ONTOLOGY, calls=(CALL,), sources=(("온톨로지 · 낱말", 1),)))


def test_no_model_is_told_apart_from_an_unknown_model():
    def reasons(ontology):
        return explained(Compared(Case("A", "g", "q"), {DOCUMENTS: ArmRun(DOCUMENTS, calls=(CALL,)), ONTOLOGY: ontology}, "not_comparable", ("MODEL_UNKNOWN",)))
    assert reasons(ArmRun(ONTOLOGY)) == ("NO_MODEL",)
    assert reasons(ArmRun(ONTOLOGY, calls=(ModelCall("h", "auto", "auto"),))) == ("MODEL_UNKNOWN",)


def test_long_evidence_is_cut_and_says_so():
    record = arm_record(ArmRun(DOCUMENTS, cited=("가" * 5000,) * 12, sources=(("약관", 2),) * 12))
    assert sum(len(item["text"]) for item in record["cited"]) == 40_000 and all(item["cut"] for item in record["cited"]) and record["cited"][0]["page"] == 2


def test_rounds_of_one_case_count_once():
    assert case_status(["improved", "improved", "worse"]) == "improved" and case_status(["improved", "worse"]) == "same_short"
    assert case_status(["improved", "ungraded"]) == "ungraded" and case_status(["not_comparable", "unmeasured"]) == "not_comparable"
    assert case_status(["both_right", "not_comparable"]) == "both_right"


def _row(case, number=1, marks=None, **given):
    return {"case_id": case, "round": number, "status": "comparable", "reasons": [], "side_a": DOCUMENTS, "guessable": False, "edition": "e", "seconds": {DOCUMENTS: 10.0, ONTOLOGY: 30.0},
            "marks": marks, "unblinded": False, **given}


def test_the_summary_has_no_total_and_keeps_unjudged_cases_closed():
    full = {item: "right" for item in ("content", "basis", "condition")}
    better = {"가": {**full, "content": "wrong"}, "나": full}
    cases = [{"id": key, "group": group, "question": "질문"} for key, group in (("A1", "가"), ("A2", "가"), ("N1", "나"))]
    found = summarize(cases, [_row("A1", 1, better), _row("A1", 2), _row("A2", 1, better), _row("A2", 2, better), _row("N1", status="unmeasured", reasons=["RUN_FAILED"])], 2, "running")
    assert [row["group"] for row in found["groups"]] == ["가", "나"]
    first = found["groups"][0]
    assert (first["improved"], first["ungraded"]) == (1, 1) and "느림" in first["verdict"]
    assert found["cases"][0]["status"] == "ungraded" and [row["status"] for row in found["cases"][0]["rounds"]] == ["ungraded", "ungraded"]  # 판정했어도 아직 밝히지 않는다
    assert found["groups"][1]["verdict"] is None and found["groups"][1]["excluded"] == {"오류나 시간 초과로 답을 얻지 못함": 1} and found["retryable"] == 1


@pytest.mark.parametrize("marks", [None, {"가": {}}, {"가": {"content": "right"}, "나": {"content": "right"}}, {"가": {"content": "x", "basis": "right", "condition": "right"}, "나": {"content": "right", "basis": "right", "condition": "right"}}])
def test_all_six_marks_are_needed(marks):
    with pytest.raises(AnswerComparisonError):
        check_marks(marks)


class Charge:
    def __init__(self, code=None):
        self.code, self.charged = code, 0

    def charge(self, _job):
        self.charged += 1
        return self.code


def test_nothing_is_called_past_a_closed_gate():
    def halted(call):
        with pytest.raises(Halted) as caught:
            call()
        return caught.value.code
    now, stop, queue = [0.0], threading.Event(), Charge()
    gate = JobGate(queue, None, stop, lambda: now[0])
    gate.begin()
    gate.model()
    assert queue.charged == 1
    queue.code = "CALL_LIMIT"
    assert halted(gate.model) == "CALL_LIMIT"
    now[0] = ARM_SECONDS
    assert halted(gate.model) == DEADLINE and halted(gate.knowledge) == DEADLINE and queue.charged == 2
    gate.begin()
    gate.knowledge()
    gate.heard("running")
    gate.knowledge()
    gate.heard("stopping")
    assert halted(gate.knowledge) == "STOPPED" and halted(lambda: gate.sleep(1)) == "STOPPED"
    gate.heard(None)
    assert halted(gate.begin) == "LOST"
    stop.set()
    assert halted(gate.begin) == "SHUTDOWN"
    assert not issubclass(Halted, Exception)  # 질문 처리의 오류 처리에 잡히면 멈추지 않고 다른 길로 답한다


def test_both_flags_are_needed(monkeypatch):
    for flag, connectors, on in (("true", "true", True), ("true", "false", False), ("false", "true", False), (None, "true", False)):
        monkeypatch.setenv("DAON_KNOWLEDGE_CONNECTORS_ENABLED", connectors)
        monkeypatch.delenv("DAON_ANSWER_COMPARISON_ENABLED", raising=False)
        if flag:
            monkeypatch.setenv("DAON_ANSWER_COMPARISON_ENABLED", flag)
        assert enabled() is on


def test_every_ontology_connection_is_left_out_and_recorded():
    rows = [{"connector_id": "rag", "kind": "daon2_rag"}, {"connector_id": "o1", "kind": "daon2"}, {"connector_id": "o2", "kind": "daon2"}]
    runner = Runner.__new__(Runner)
    runner._scope, runner._shared = SimpleNamespace(tenant_id="t", actor_id="a", trace_id="x", workspace_id="w", policy_version="p"), None
    runner._connectors = SimpleNamespace(list=lambda _context: rows)
    assert runner._connections() == (frozenset({"rag"}), frozenset({"o1", "o2"}))
    knocks = []
    gate = OpenGate()
    gate.knowledge = lambda: knocks.append(1)
    inner = SimpleNamespace(call=lambda *_args: SimpleNamespace(structured={"rulesets": [1, 2], "next_cursor": None}))
    seen = RecordingConnectors(inner, {"rag"}, gate)
    seen.call(None, "새로 생긴 연결", "ruleset_list", {})
    seen.call(None, "rag", "list_approved_documents", {})
    assert seen.tools == ["ruleset_list"] and seen.used == [(ONTOLOGY, "ruleset_list", True, 2), (DOCUMENTS, "list_approved_documents", True, 2)] and len(knocks) == 2


def test_migration_chain():
    versions = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    spec = importlib.util.spec_from_file_location("m0100", versions / "0100_answer_comparison.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sql = (versions / "0100_answer_comparison.sql").read_text(encoding="utf-8")
    assert (module.revision, module.down_revision) == ("0100", "0099") and "<>'0099'" in sql and "FORCE ROW LEVEL SECURITY" in sql
    assert "GRANT SELECT,INSERT ON public.answer_comparison_marks" in sql


SET_ID, RUN_ID = "acs-" + "a" * 32, "acr-" + "b" * 32
PACKAGE = {"project_id": "p", "project_name": "사업", "work_package_id": "w", "work_package_name": "약관"}


class Store:
    def __init__(self):
        self.calls, self.error = [], None

    def __getattr__(self, name):
        def call(ctx, *args, **options):
            self.calls.append((name, ctx, args, options))
            if self.error:
                raise self.error
            return {"set_id": SET_ID, "package": PACKAGE} if "set" in name else {"run_id": RUN_ID}
        return call


class AnswerComparisonRouteTests(unittest.IsolatedAsyncioTestCase):
    from test_website_source_runtime import WebsiteRuntimeTests as _Fixture
    _authenticated = _Fixture._authenticated
    asyncTearDown = _Fixture.asyncTearDown

    async def asyncSetUp(self):
        await self._Fixture.asyncSetUp(self)
        await self.client.aclose()
        from fastapi import FastAPI

        from daon2_user_api.answer_comparison_routes import BASE, register_answer_comparison_routes
        from daon2_user_api.runtime import create_app
        self.store, self.base = Store(), BASE
        object.__setattr__(self.dependencies.settings, "system_admin_user_ids", frozenset({"user-001"}))
        self.models = SimpleNamespace(workspace_models=lambda _ctx: ([{"connection_id": "c", "model_id": "m", "display_name": "연결", "reasoning_levels": ["low"]}], {"connection_id": "c", "model_id": "m"}))
        self.ontology = ("ctx", "o1")
        self.scopes = SimpleNamespace(catalog=lambda _ctx: {"projects": [{"project_id": "p", "project_name": "사업", "work_packages": [{"work_package_id": "w", "work_package_name": "약관"}]}]},
                                      daon2_target=lambda _ctx: self.ontology, daon2_allows=lambda *_args: True)
        app = create_app(self.dependencies)
        assert isinstance(app, FastAPI)
        register_answer_comparison_routes(app, self.dependencies, self.store, self.models, self.scopes)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")
        self.q = "?workspace_id=" + self.workspace

    workspace = "workspace-001"

    async def _send(self, method, path, body=None, **headers):
        with self._authenticated():
            return await self.client.request(method, self.base + path + self.q, json=body, headers={**self.headers, **headers})

    async def test_options_sets_and_start(self):
        options = (await self._send("GET", "/options")).json()["data"]
        self.assertEqual((options["packages"], options["problems"]), ([PACKAGE], []))
        self.assertNotIn("provider_code", json.dumps(options))
        key = {"Idempotency-Key": "k" * 20}
        body = {"name": "세트", "package": {"project_id": "p", "work_package_id": "w"}, "cases": [ROW]}
        self.assertEqual((await self._send("POST", "/sets", body, **key)).status_code, 201)
        self.assertEqual(self.store.calls[-1][3]["package"], PACKAGE)  # 이름은 서버가 읽는다
        self.assertEqual((await self._send("POST", "/sets", {**body, "package": {"project_id": "p", "work_package_id": "없음"}}, **key)).json()["error"]["code"], "COMPARISON_PACKAGE_UNAVAILABLE")
        big = {**body, "cases": [{**ROW, "answer": "가" * 300_000}]}
        self.assertEqual((await self._send("POST", "/sets", big, **key)).status_code, 201)
        self.assertEqual((await self._send("POST", "/sets", {**body, "cases": ["가" * 500_000]}, **key)).status_code, 413)
        started = await self._send("POST", "/runs", {"set_id": SET_ID, "rounds": 1}, **key)
        self.assertEqual(started.status_code, 201, started.text)
        self.assertEqual(self.store.calls[-1][3]["model"], {"connection_id": "c", "model_id": "m", "reasoning_level": None, "mode": "default", "label": "연결 · m"})
        for model in ({"connection_id": "c", "model_id": "다른"}, {"connection_id": "c", "model_id": "m", "reasoning_level": "high"}):
            self.assertEqual((await self._send("POST", "/runs", {"set_id": SET_ID, "rounds": 1, "model": model}, **key)).json()["error"]["code"], "COMPARISON_MODEL_UNAVAILABLE")
        self.ontology = None
        self.assertEqual((await self._send("POST", "/runs", {"set_id": SET_ID, "rounds": 1}, **key)).json()["error"]["code"], "COMPARISON_ONTOLOGY_UNAVAILABLE")
        self.assertEqual((await self._send("GET", "/options")).json()["data"]["problems"], ["COMPARISON_ONTOLOGY_UNAVAILABLE"])

    async def test_the_rest_of_the_paths_and_their_audit(self):
        run = f"/runs/{RUN_ID}"
        marks = {"가": {"content": "right"}, "나": {"content": "right"}}
        for method, path, body, name, status in (
                ("GET", "/sets", None, "sets", 200), ("GET", f"/sets/{SET_ID}", None, "read_set", 200), ("DELETE", f"/sets/{SET_ID}", None, "delete_set", 204), ("GET", "/runs", None, "runs", 200),
                ("GET", run, None, "read_run", 200), ("POST", run + "/stop", {}, "stop", 200), ("POST", run + "/resume", {"call_limit": 9}, "resume", 200), ("POST", run + "/retry", {}, "resume", 200),
                ("GET", run + "/cases/A01/1", None, "pair", 200), ("POST", run + "/cases/A01/1/marks", {"marks": marks, "note": "비밀메모"}, "mark", 200), ("GET", run + "/export", None, "export", 200),
                ("DELETE", run, None, "delete_run", 204)):
            response = await self._send(method, path, body)
            self.assertEqual((response.status_code, self.store.calls[-1][0]), (status, name), response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
        with self._authenticated():
            compared = await self.client.get(f"{self.base}{run}/compare{self.q}&with={RUN_ID}", headers=self.headers)
        self.assertEqual((compared.status_code, self.store.calls[-1][2]), (200, (RUN_ID, RUN_ID)))
        updated = await self._send("PUT", f"/sets/{SET_ID}", {"name": "세트", "package": {"project_id": "p", "work_package_id": "w"}, "cases": []}, **{"If-Match": '"3"'})
        self.assertEqual((updated.status_code, self.store.calls[-1][3]["version"]), (200, 3))
        events = [event for action in ("set_delete", "stop", "resume", "retry", "mark", "export", "run_delete") for event in self.audit.list(tenant_id="tenant-001", action="answer_comparison." + action).items]
        self.assertEqual(len(events), 7)
        self.assertNotIn("비밀메모", json.dumps([dict(event.metadata) for event in events], ensure_ascii=False))

    async def test_only_a_system_admin_gets_in(self):
        object.__setattr__(self.dependencies.settings, "system_admin_user_ids", frozenset({"admin"}))
        self.assertEqual((await self._send("GET", "/runs")).status_code, 403)
        object.__setattr__(self.dependencies.settings, "system_admin_user_ids", frozenset({"user-001"}))
        self.assertEqual((await self.client.get(self.base + "/runs" + self.q)).status_code, 401)
        for path in ("/runs/bad", "/sets/bad", f"/runs/{RUN_ID}/cases/-x/1"):
            self.assertEqual((await self._send("GET", path)).status_code, 400, path)
        self.assertEqual(self.store.calls, [])

    async def test_failures_are_plain_codes(self):
        self.store.error = AnswerComparisonError("COMPARISON_CASES_INVALID", 400, {"case": 3, "field": "question"})
        failed = (await self._send("GET", "/runs")).json()["error"]
        self.assertEqual((failed["code"], failed["details"]), ("COMPARISON_CASES_INVALID", {"case": 3, "field": "question"}))
        self.store.error = AnswerComparisonError("LEAKED", 400)
        self.assertEqual((await self._send("GET", "/runs")).json()["error"]["code"], "COMPARISON_UNAVAILABLE")
