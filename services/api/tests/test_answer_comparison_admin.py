"""답변 비교 관리자 기능(WO-N18): 사례 확인, 가림, 셈, 호출 직전의 문, 실행기, HTTP 경로. 실제 DB는 test_answer_comparison_postgres.py가 확인한다."""
import importlib.util
import json
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from daon2_user_api import answer_comparison_worker, question_answerability
from daon2_user_api.answer_comparison import DOCUMENTS, ONTOLOGY, ArmRun, Case, Compared, ModelCall
from daon2_user_api.answer_comparison_run import DEADLINE, Halted, OpenGate, RecordingConnectors, RecordingTransport, Runner, WatchedResolver
from daon2_user_api.answer_comparison_store import (
    NOTHING, AnswerComparisonError, ComparisonJob, arm_record, case_status, check_marks, explained, guessable, neutral_answer, neutral_text, neutral_title, parse_cases, summarize,
)
from daon2_user_api.answer_comparison_worker import ARM_SECONDS, JobGate, enabled
from daon2_user_api.question_answerability import FAILED_NOTICE, GUARD_FAILED_NOTICE, JUDGMENT_GUIDE, MISSING_PREFIX, NO_BASIS_NOTICE
from daon2_user_api.cloud_storage import CloudDatabaseError
from daon2_user_api.identity import IdentityError
from daon2_user_api.question_answering_service import QuestionAnsweringService
from daon2_user_api.question_external_evidence import ExternalEvidenceError
from daon2_user_api.runtime import request_timeout_for_path
from daon2_user_api.workspace_model_defaults import WorkspaceModelUnavailable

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
    plain = ArmRun(DOCUMENTS, "answered", "답", calls=(CALL,), sources=(("약관", 1),))
    assert not guessable(plain)
    assert guessable(ArmRun(ONTOLOGY, "answered")) and guessable(ArmRun(ONTOLOGY, "answered", calls=(ModelCall("h", "m", "m", (), "prepare"),)))
    for outcome, answer in (("asked", MISSING_PREFIX), ("failed", ""), ("no_basis", NO_BASIS_NOTICE), ("answered", GUARD_FAILED_NOTICE + "\n\n안내"), ("no_basis", FAILED_NOTICE)):  # 모델을 불렀어도 안내로 끝났다
        assert guessable(ArmRun(ONTOLOGY, outcome, answer, calls=(CALL,)))
    assert guessable(ArmRun(ONTOLOGY, "answered", calls=(CALL,), sources=(("온톨로지 · 낱말", 1),)))


def test_what_the_real_judgment_writes_carries_no_rule_words():
    """시험용 글이 아니라 실제 흐름이 만든 근거 글과 안내로 본다."""
    rule = {"provenance": question_answerability.DAON2_APPROVED, "published": True, "revision": 1, "purpose": "보장 범위를 정한다"}
    for result, exceptions in (("satisfied", []), ("not_satisfied", []), ("not_satisfied", ["e"]), ("not_satisfied", None), ("needs_review", [])):
        made = question_answerability._evidence(lambda _tool, _arguments: rule, lambda title, _id, _version, text, _score: (title, text),
                                                {"rulesets": [{"ruleset_id": "r", "name": "지급 기준", "revision": 1, "result": result, "applied_exception_ids": exceptions}], "criteria": []}, "나이는 40")
        text = neutral_text(made[0][1])
        assert "규칙" not in text and "판정" not in text and "보장 범위를 정한다" in text and "나이는 40" in text, text
    for reason in (*question_answerability.FAILED_HINTS, None):
        said = neutral_answer(question_answerability.Verdict(question_answerability.FAILED, reason=reason).notice())
        assert said == NOTHING, said


def test_an_answer_made_without_a_failed_call_is_not_measured():
    class Down(Exception):
        code, retryable = "MCP_UNAVAILABLE", True

    class Refused(Exception):
        code, retryable = "NOT_READY", True

    replies = []

    def call(*_args):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(structured={})
    seen = RecordingConnectors(SimpleNamespace(call=call), {"rag"})
    for reply in (Refused(), Down()):
        replies.append(reply)
        with pytest.raises(type(reply)):
            seen.call(None, "o", "ruleset_list", {"n": type(reply).__name__})
    assert list(seen.unanswered.values()) == ["MCP_UNAVAILABLE"]  # 늘 같은 거절은 운영에서도 건너뛰고 답한다
    replies.append("답")
    seen.call(None, "o", "ruleset_list", {"n": "Down"})
    assert not seen.unanswered and len(seen.failures) == 2  # 같은 것을 다시 불러 답을 받았다
    inner = SimpleNamespace(call=lambda *_args: SimpleNamespace(structured=said, is_error=True))
    for said, lost in (({}, ["KNOWLEDGE_EVIDENCE_UNAVAILABLE"]), ({"error": {"code": "NOT_READY"}}, []), ({"code": "INTERNAL"}, ["INTERNAL"])):
        seen = RecordingConnectors(inner, {"rag"})
        assert seen.call(None, "rag", "search_document_evidence", {}).is_error
        assert list(seen.unanswered.values()) == lost and len(seen.failures) == 1 and seen.used[0][2] is False


@pytest.mark.parametrize("lost", ["model", "knowledge"])
def test_an_answer_that_hid_a_passing_failure_carries_the_error(monkeypatch, lost):
    """질문 처리가 실패를 삼키고 답해도 그 갈래의 결과에는 오류가 남는다."""
    from daon2_user_api import question_answering_service, question_external_evidence

    class Service:
        _all_history = _external_history = None
        _external_cache = ()

        def __init__(self, *args):
            self._transport = args[4]

        def __getattr__(self, _name):
            return lambda *_args, **_options: None

        def ask(self, *_args, **_options):
            if lost == "model":
                self._transport.broken.append("DATABASE_UNAVAILABLE")
            else:
                seen[0].unanswered["물음"] = "MCP_TIMEOUT"
            return SimpleNamespace(result=SimpleNamespace(answer="답"), external_citations=(), insufficient_evidence=False, provider_called=True)
    seen = []
    monkeypatch.setattr(question_answering_service, "QuestionAnsweringService", Service)
    monkeypatch.setattr(question_external_evidence, "NotebookKnowledgeEvidence", lambda _scopes, connectors: seen.append(connectors) or SimpleNamespace(search=None))
    runner = object.__new__(Runner)
    vars(runner).update(_gate=OpenGate(), _transport=None, _connectors=None, _resolver=None, _egress=None, _model=None, _last_call=0.0)
    runner._connections, runner._scopes, runner._context = lambda: (frozenset({"rag"}), frozenset()), lambda _connectors: None, lambda: None
    made = runner.ask("질문", DOCUMENTS)
    assert made.answer == "답" and made.error == {"model": "DATABASE_UNAVAILABLE", "knowledge": "MCP_TIMEOUT"}[lost]


def test_a_passing_model_failure_is_recorded_even_when_swallowed():
    broken = []

    class Resolver:
        flag = True

        @contextmanager
        def resolve(self, retryable):
            if retryable is not None:
                raise WorkspaceModelUnavailable("X", retryable=retryable)
            yield "모델"
    watched = WatchedResolver(Resolver(), broken)
    for retryable in (False, True):
        with pytest.raises(WorkspaceModelUnavailable), watched.resolve(retryable):
            pass
    assert broken == ["X"] and watched.flag
    with pytest.raises(WorkspaceModelUnavailable), watched.resolve(None):
        raise WorkspaceModelUnavailable("Y", retryable=True)  # 고른 뒤의 오류는 고르기 오류가 아니다
    assert broken == ["X"]
    gate = OpenGate()

    def lost():
        raise CloudDatabaseError("DATABASE_UNAVAILABLE", retryable=True)
    gate.model = lost
    transport = RecordingTransport(SimpleNamespace(post_json=lambda **_options: {}), "질문", gate)
    with pytest.raises(CloudDatabaseError):
        transport.post_json(url="https://h/x", payload={})
    assert transport.broken == ["DATABASE_UNAVAILABLE"] and not transport.calls


def test_a_database_that_does_not_answer_is_not_a_verdict(monkeypatch):
    class Resolver:
        @contextmanager
        def resolve(self, *_args, **_options):
            raise WorkspaceModelUnavailable("X", retryable=self.passing)
            yield
    runner = Runner.__new__(Runner)
    runner._scope, runner._model, runner._resolver = SimpleNamespace(tenant_id="t", actor_id="a", workspace_id="w"), None, Resolver()
    runner._resolver.passing = True
    with pytest.raises(CloudDatabaseError):
        runner.model_in_use()
    runner._resolver.passing = False
    assert runner.model_in_use() is None

    class Users:
        def __init__(self, _dsn):
            pass

        def transaction(self):
            raise IdentityError("PERSISTENCE_UNAVAILABLE", 503)
    monkeypatch.setattr("daon2_user_api.identity_postgres.PostgresIdentityRepository", Users)
    monkeypatch.setattr("daon2_user_api.postgres_adapters.PostgresAuthorizationRepository", Users)
    with pytest.raises(CloudDatabaseError):
        answer_comparison_worker._admin_check("dsn")(SimpleNamespace(actor_id="admin"))


def test_the_start_check_waits_for_a_busy_knowledge_server(monkeypatch):
    tries, naps = [], []

    class Evidence:
        def __init__(self, *_args):
            pass

        def prepare(self, _context):
            tries.append(1)
            if len(tries) < 3 or len(naps) > 4:
                raise ExternalEvidenceError("KNOWLEDGE_EVIDENCE_UNAVAILABLE", 503, True)
            return SimpleNamespace(daon2_connector_id="o", answerability=True)
    monkeypatch.setattr("daon2_user_api.question_external_evidence.NotebookKnowledgeEvidence", Evidence)
    runner = Runner.__new__(Runner)
    runner._allowed, runner.model_in_use, runner._scopes, runner._connectors, runner._context = True, lambda: ("c", "m"), lambda _c: None, None, lambda: None
    runner._gate = SimpleNamespace(sleep=naps.append)
    assert runner.blocked() is None and naps == [10, 20]
    naps[:] = [0] * 5
    assert runner.blocked() == "KNOWLEDGE_UNAVAILABLE"


def test_the_worker_starts_late_when_the_database_is_late(monkeypatch, tmp_path):
    for name in ("DAON_ANSWER_COMPARISON_ENABLED", "DAON_KNOWLEDGE_CONNECTORS_ENABLED"):
        monkeypatch.setenv(name, "true")
    monkeypatch.setenv("DAON_PROVIDER_CREDENTIAL_KEY_FILE", str(tmp_path / "file"))
    monkeypatch.setattr(answer_comparison_worker, "POLL_SECONDS", 0.01)
    tries, began, stop = [], threading.Event(), threading.Event()

    def check(_dsn):
        tries.append(1)
        if len(tries) < 3:
            raise CloudDatabaseError("DATABASE_UNAVAILABLE", retryable=True)
    monkeypatch.setattr(answer_comparison_worker, "_admin_check", check)
    monkeypatch.setattr(answer_comparison_worker.AnswerComparisonWorker, "run_forever", lambda _self: began.set())
    thread = answer_comparison_worker.start(None, worker_id="w", database_dsn="dsn", shutdown=stop, exclusive=False)
    assert began.wait(5) and len(tries) == 3
    thread.join(5)


def test_reading_the_knowledge_server_gets_more_time():
    settings = SimpleNamespace(request_timeout_seconds=30.0)
    base = "/api/v1/admin/answer-comparison"
    set_id = "acs-" + "a" * 32
    assert [request_timeout_for_path(settings, base + path, method=method) for method, path in
            (("GET", "/options"), ("POST", "/runs"), ("POST", "/sets"), ("PUT", f"/sets/{set_id}"), ("GET", "/runs"), ("DELETE", f"/sets/{set_id}"))] == [55.0, 55.0, 55.0, 55.0, 30.0, 30.0]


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
    counted = summarize(cases, [_row("A1", 1, better, guessable=True), _row("A2", 1, better, unblinded=True), _row("N1", 1, better)], 1, "done")
    assert (counted["blind"], counted["guessable"], counted["unblinded"]) == (1, 1, 1)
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
