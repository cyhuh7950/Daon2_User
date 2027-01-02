"""`answer_comparison`을 실제 질문 처리 흐름으로 실행한다. 질문·답·실행 기록을 DB에 남기지 않는다.

    python -m daon2_user_api.answer_comparison_run run --workspace … --notebook … < 사례.json > 결과.jsonl
    python -m daon2_user_api.answer_comparison_run sheet 결과.jsonl > 채점지.json
    python -m daon2_user_api.answer_comparison_run score 결과.jsonl 채점1.json 채점2.json [--decided 정함.json]

사례: [{"id", "group", "question"}]. 채점: {사례: {"가"|"나": {"content"|"basis"|"condition": "right"|"partial"|"absent"|"wrong"}}}. notebook은 업무 패키지 선택만 읽는다(자료·대화·맞춤설정·MCP는 쓰지 않는다).
답 하나마다 처리기를 새로 만든다. 그래서 앞선 대화를 읽을 길도, 앞서 찾은 근거를 재사용할 자리도 없다."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, replace
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from .answer_comparison import ANSWERED, ASKED, DOCUMENTS, FAILED, NO_BASIS, ONTOLOGY, REASON_LABEL, ArmRun, Case, Compared, Edition, ModelCall, blind_sheet, compare, graded, settle, summary

_SETTINGS = ("reasoning_effort", "temperature", "top_p")
_PAGES = 40
_BUSY = {"LIMIT_EXCEEDED", "MCP_RATE_LIMITED"}  # 지식 서버의 분당 한도. 잠시 기다리면 풀린다
_WAITS = (10, 20, 30, 30)
_SETTLED = {"NOT_READY", "SCOPE_FORBIDDEN", "MCP_FORBIDDEN", "MCP_TOOL_NOT_ALLOWED"}  # 다시 물어도 같은 거절. 운영에서도 건너뛰고 답한다
_WINDOW = 61.0
DEADLINE = "DEADLINE"  # 한 갈래가 정한 시간을 넘김. 멈추는 것이 아니라 그 답의 실패로 적는다


class Halted(BaseException):
    """더 부르지 말라는 뜻. 질문 처리의 오류 처리에 잡히지 않아야 하므로 Exception이 아니다."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class OpenGate:
    """모델과 지식 연결을 부르기 직전에 거치는 문. 막을 것이 없으면 그냥 지나간다."""

    def begin(self) -> None:
        """한 갈래의 답이나 판본 읽기를 시작한다."""

    def model(self) -> None:
        """모델 호출 직전. 막으려면 Halted를 던진다."""

    def knowledge(self) -> None:
        """지식 연결 호출 직전."""

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _passing(failure: Exception) -> bool:
    """잠시 뒤 다시 하면 달라질 수 있는 실패인가(시간 초과·한도·서버 오류)."""
    code = getattr(failure, "code", "")
    return code not in _SETTLED and (bool(getattr(failure, "retryable", False)) or code in _BUSY or code == "CONNECTOR_UNAVAILABLE")


class WatchedResolver:
    """모델을 고르다 난 일시 오류를 적는다. 질문 처리가 이 오류를 삼키고 다른 길로 답하면 그 답은 잰 것이 아니다."""

    def __init__(self, resolver: Any, broken: list[str]) -> None:
        self._resolver, self._broken = resolver, broken

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolver, name)

    @contextmanager
    def resolve(self, *args: Any, **options: Any) -> Iterator[Any]:
        chosen = False
        try:
            with self._resolver.resolve(*args, **options) as resolved:
                chosen = True
                yield resolved
        except Exception as failure:
            if not chosen and _passing(failure):
                self._broken.append(str(getattr(failure, "code", type(failure).__name__)))
            raise


class RecordingTransport:
    """모델 호출마다 응답이 밝힌 모델 이름을 적는다. 보낸 글은 원문 질문이 들어 있는지만 보고 남기지 않는다."""

    def __init__(self, transport: Any, question: str, gate: Any = OpenGate()) -> None:
        self._transport, self._question, self._gate = transport, question, gate
        self.calls: list[ModelCall] = []
        self.question_sent = False
        self.broken: list[str] = []

    def _seen(self, url: str, payload: Mapping[str, Any], send: Callable[[], Any]) -> Any:
        quoted = json.dumps(self._question, ensure_ascii=False)[1:-1]
        texts = [str(item.get("content")) for key in ("messages", "input") for item in payload.get(key) or [] if isinstance(item, Mapping)]
        self.question_sent |= any(self._question in text or quoted in text for text in texts)
        settings = tuple((name, str(payload[name])) for name in _SETTINGS if name in payload)
        step = "answer" if any(text.startswith("{") and '"evidence"' in text for text in texts) else "prepare"
        try:
            self._gate.model()
        except Exception as failure:  # 호출 수를 적지 못했다(DB). 질문 처리가 이것을 모델 오류로 보고 넘어가도 남는다
            self.broken.append(str(getattr(failure, "code", type(failure).__name__)))
            raise
        at = len(self.calls)
        self.calls.append(ModelCall(urlsplit(url).hostname or "", str(payload.get("model") or ""), None, settings, step))  # 답이 오지 않으면 확인하지 못한 것이다
        response = send()
        name = response.get("model") if isinstance(response, Mapping) else None
        self.calls[at] = replace(self.calls[at], reported=name if isinstance(name, str) and name.strip() else None)
        return response

    def post_json(self, *, url: str, payload: Any, **options: Any) -> Any:
        return self._seen(url, payload, lambda: self._transport.post_json(url=url, payload=payload, **options))

    def post_json_no_auth(self, *, url: str, payload: Any, **options: Any) -> Any:
        return self._seen(url, payload, lambda: self._transport.post_json_no_auth(url=url, payload=payload, **options))

    def post_json_headers(self, *, url: str, payload: Any, **options: Any) -> Any:
        return self._seen(url, payload, lambda: self._transport.post_json_headers(url=url, payload=payload, **options))


class RecordingConnectors:
    """지식 연결 호출을 그대로 넘기고, 온톨로지 쪽 도구 이름과 찾은 문서의 판본만 적는다.

    문서 연결(document_ids)이 아니면 모두 온톨로지 쪽으로 적는다. 도중에 새로 생긴 연결을 부른 것도 놓치지 않는다."""

    def __init__(self, connectors: Any, document_ids: Collection[str], gate: Any = OpenGate()) -> None:
        self._connectors, self._document_ids, self._gate = connectors, frozenset(document_ids), gate
        self.tools: list[str] = []
        self.used: list[tuple[str, str, bool, int]] = []
        self.documents: set[tuple[str, str]] = set()
        self.failures: list[str] = []
        self.unanswered: dict[str, str] = {}  # 일시 오류로 끝내 답을 받지 못한 호출

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connectors, name)

    def call(self, context: Any, connector_id: str, tool: str, arguments: Mapping[str, Any]) -> Any:
        self._gate.knowledge()
        kind = DOCUMENTS if connector_id in self._document_ids else ONTOLOGY
        if kind == ONTOLOGY:
            self.tools.append(tool)
        asked = json.dumps([connector_id, tool, arguments], ensure_ascii=False, sort_keys=True, default=str)
        try:
            result = self._connectors.call(context, connector_id, tool, arguments)
        except Exception as failure:
            self.failures.append(str(getattr(failure, "code", type(failure).__name__)))
            self.used.append((kind, tool, False, 0))
            if _passing(failure):
                self.unanswered[asked] = self.failures[-1]
            raise
        if getattr(result, "is_error", False):  # 예외가 아니라 실패라고 적힌 답으로 오기도 한다
            said = result.structured if isinstance(result.structured, Mapping) else {}
            inner = said.get("error")
            code = str((inner.get("code") if isinstance(inner, Mapping) else None) or said.get("code") or "KNOWLEDGE_EVIDENCE_UNAVAILABLE")
            self.failures.append(code)
            self.used.append((kind, tool, False, 0))
            if code not in _SETTLED:
                self.unanswered[asked] = code
            return result
        self.unanswered.pop(asked, None)
        self.used.append((kind, tool, True, _count(result.structured)))
        rows = result.structured.get("result") if tool == "search_document_evidence" and isinstance(result.structured, Mapping) else None
        self.documents |= {_document(row) for row in rows or []}
        return result


def _count(page: Any) -> int:
    """응답에 든 첫 목록의 길이. 목록이 없는 답(판정 하나 따위)은 1건으로 센다."""
    return next((len(value) for value in page.values() if isinstance(value, list)), 1) if isinstance(page, Mapping) else 0


def _patient(read: Callable[[], Any], sleep: Callable[[float], None] = lambda seconds: time.sleep(seconds),
             again: Callable[[Exception], bool] = lambda failure: getattr(failure, "code", "") in _BUSY) -> Any:
    for wait in (*_WAITS, None):
        try:
            return read()
        except Exception as failure:  # noqa: BLE001
            if wait is None or not again(failure):
                raise
            sleep(wait)


def _all(name: str, read: Callable[[dict[str, Any]], Mapping[str, Any]], sleep: Callable[[float], None] = lambda seconds: time.sleep(seconds)) -> list[Mapping[str, Any]]:
    """목록을 끝까지 읽는다. 끝에 닿지 못하면 실패다(일부만 보고 판본이 같다고 하지 않는다)."""
    rows: list[Mapping[str, Any]] = []
    asked: dict[str, Any] = {"limit": 50}
    for _ in range(_PAGES):
        page = _patient(lambda: read(asked), sleep)
        rows += page[name]
        if not page.get("next_cursor"):
            return rows
        asked = {"limit": 50, "cursor": page["next_cursor"]}
    raise ValueError("PAGES")


def _document(row: Any) -> tuple[str, str]:
    from .question_external_evidence import _parsed

    parsed, _ = _parsed(row)
    return parsed["document_id"], parsed["version_id"]


class _NoStore:
    """질문 저장소 자리. 저장하지 않고 결과만 들고 있는다."""

    def load_completed_for_replay(self, *_args: Any) -> None:
        return None

    def persist_completed(self, _context: Any, **result: Any) -> Any:
        return SimpleNamespace(**result)


class _PolicyOnly:
    """외부 전송 판정은 운영과 같은 정책으로 하고, 승인 기록은 만들지 않는다. 사람의 추가 승인이 필요한 정책이면 보내지 않는다."""

    def __init__(self, egress: Any) -> None:
        self.prepare_payload, self.authorize_plan = egress.prepare_payload, egress.authorize_plan

    def authorize(self, context: Any, *, selection: Any, provider_payload: bytes, no_external_payload: bool = False, **_options: Any) -> Mapping[str, Any]:
        from .question_answering_service import QuestionAnsweringError

        if not no_external_payload and not self.authorize_plan(context, selection, provider_payload):
            raise QuestionAnsweringError("EGRESS_APPROVAL_REQUIRED", status=403)
        return {}


def outcome_of(state: str | None, result: Any) -> str:
    """읽는 사람이 받은 결과. state는 답변 가능 여부 확인의 판정이고 「문서만」에는 없다. 승인 규칙이 없어 문서로 답했으면 두 갈래 모두 「답함」이다.
    문서를 보고도 정해지지 않아 되물은 답은 모델을 불렀어도 「되물음」이다."""
    from .question_answerability import FAILED as CHECK_FAILED, MISSING_PREFIX

    if state == CHECK_FAILED:
        return FAILED
    if result.result.answer.startswith(MISSING_PREFIX):
        return ASKED
    return NO_BASIS if not result.provider_called or result.result.insufficient else ANSWERED


class Runner:
    """package를 주면 노트북의 선택 대신 그 업무 패키지로 답한다. 그때 notebook은 DB에 없는 형식만 맞는 값이다.

    model은 직접 고른 모델({connection_id, model_id, reasoning_level})이고, 없으면 운영처럼 작업공간 기본 모델과 그 추론 수준 규칙을 탄다."""

    def __init__(self, workspace: str, notebook: str, actor: str = "admin", tenant: str = "admin", *, store: Any = None,
                 package: Mapping[str, str] | None = None, model: Mapping[str, Any] | None = None, gate: Any = OpenGate(), settings: Any = None) -> None:
        from .cloud_storage import PostgresCloudStore
        from .document_understanding_adapter import UrlLibDocumentUnderstandingTransport
        from .egress_policy import EgressPolicyService
        from .egress_policy_postgres import PostgresEgressPolicyRepository
        from .knowledge_connector_egress import ConnectorEgressGate
        from .knowledge_connector_service import KnowledgeConnectorService, settings_from_env
        from .knowledge_scope_service import KnowledgeScopeContext
        from .provider_credentials import ProviderCredentialCipher
        from .question_answering_postgres import QuestionContext
        from .question_egress import PostgresQuestionEgressAuthorizer
        from .runtime import RuntimeSettings
        from .workspace_model_defaults import PostgresWorkspaceModelResolver

        settings = settings or RuntimeSettings.from_env()
        if settings.provider_credential_key_file is None or settings.cloud_database_dsn is None:
            raise SystemExit("RUNTIME_NOT_CONFIGURED")
        store = store or PostgresCloudStore(settings.cloud_database_dsn)
        cipher = ProviderCredentialCipher(settings.provider_credential_key_file.read_bytes(), encryption_key_version=1)
        policy = EgressPolicyService(PostgresEgressPolicyRepository(store))
        self._store, self._transport = store, UrlLibDocumentUnderstandingTransport()
        self._resolver = PostgresWorkspaceModelResolver(store, cipher)
        self._egress = _PolicyOnly(PostgresQuestionEgressAuthorizer(store, policy))
        self._connectors = KnowledgeConnectorService(store, cipher, egress_gate=ConnectorEgressGate(policy), **settings_from_env())
        self._shared = os.environ.get("DAON_SHARED_KNOWLEDGE_CONNECTOR_TENANT") or None
        self._scope = KnowledgeScopeContext(tenant, workspace, actor, "answer-comparison", settings.policy_version)
        self._context = lambda: QuestionContext(tenant, workspace, actor, f"cmp-{uuid4().hex}", settings.policy_version, notebook)
        self._notebook = notebook
        self._package, self._model, self._gate = package, model, gate
        self._last_call = -_WINDOW

    def _scopes(self, connectors: Any) -> Any:
        from .knowledge_scope_service import KnowledgeScopeService

        scopes = KnowledgeScopeService(self._store, connectors, self._shared)
        if self._package is not None:  # 승인 목록 확인(evidence_target)은 그대로 거친다
            scopes.selection = lambda _context, _notebook: {"items": [dict(self._package)]}  # type: ignore[method-assign]
        return scopes

    def _connections(self) -> tuple[frozenset[str], frozenset[str]]:
        """(문서 연결, 온톨로지 연결)의 식별값. 갈래마다 새로 읽는다. 온톨로지 연결이 둘이면 하나만 빼서는 다음 것을 쓴다."""
        from .knowledge_connector_service import ConnectorContext

        scope = self._scope
        rows = self._connectors.list(ConnectorContext(scope.tenant_id, scope.actor_id, scope.trace_id, scope.workspace_id, scope.policy_version, self._shared))
        return tuple(frozenset(row["connector_id"] for row in rows if row["kind"] == kind) for kind in ("daon2_rag", "daon2"))  # type: ignore[return-value]

    def model_in_use(self) -> tuple[str, str] | None:
        """지금 답할 모델(연결, 모델). 쓸 수 없으면 None. DB가 잠시 닿지 않은 것은 쓸 수 없는 것이 아니라 CloudDatabaseError로 올린다."""
        from .cloud_storage import CloudDatabaseError
        from .workspace_model_defaults import WorkspaceModelContext, WorkspaceModelUnavailable

        scope, chosen = self._scope, self._model or {}
        try:
            with self._resolver.resolve(WorkspaceModelContext(scope.tenant_id, scope.workspace_id, scope.actor_id), "text_generation",
                                        connection_id=chosen.get("connection_id"), model_id=chosen.get("model_id")) as resolved:
                self._allowed = self._egress.authorize_plan(self._context(), resolved, b"{}")
                return resolved.connection_id, resolved.model_id
        except WorkspaceModelUnavailable as error:
            if error.retryable:
                raise CloudDatabaseError("DATABASE_UNAVAILABLE", retryable=True) from None
            return None

    def blocked(self) -> str | None:
        """시작할 수 없는 이유. 운영과 같은 모델·전송 정책·승인 목록·온톨로지 연결을 실제로 확인한다."""
        from .question_external_evidence import ExternalEvidenceError, NotebookKnowledgeEvidence

        if self.model_in_use() is None:
            return "MODEL_UNAVAILABLE"
        if not self._allowed:
            return "EGRESS_NOT_ALLOWED"
        try:
            target = _patient(lambda: NotebookKnowledgeEvidence(self._scopes(self._connectors), self._connectors).prepare(self._context()), self._gate.sleep, _passing)
        except ExternalEvidenceError:
            return "KNOWLEDGE_UNAVAILABLE"
        if target is None:
            return "PACKAGE_UNAVAILABLE"
        return None if target.daon2_connector_id is not None and target.answerability else "ONTOLOGY_UNAVAILABLE"

    def _rest(self) -> None:
        """판본을 읽느라 쓴 분당 한도가 답의 온톨로지 호출을 막지 않게, 마지막 호출에서 1분이 지나기를 기다린다."""
        self._gate.sleep(max(0.0, self._last_call + _WINDOW - time.monotonic()))

    def ask(self, question: str, arm: str) -> ArmRun:
        from .question_answering_service import QuestionAnsweringService
        from .question_external_evidence import NotebookKnowledgeEvidence
        from .question_tools import QuestionToolState

        self._gate.begin()
        documents, ontology = self._connections()
        transport, connectors = RecordingTransport(self._transport, question, self._gate), RecordingConnectors(self._connectors, documents, self._gate)
        if arm == ONTOLOGY:
            self._rest()
        states: list[str] = []
        discarded: list[dict[str, str]] = []
        service = QuestionAnsweringService(WatchedResolver(self._resolver, transport.broken), _NoStore(), None, None, transport, self._egress)  # type: ignore[arg-type]
        planner = NotebookKnowledgeEvidence(self._scopes(connectors), connectors)
        service.set_external_evidence(planner.search, planner=planner, answerability_audit=lambda _context, trace: states.append(str(trace.get("state"))),
                                      answer_guard_audit=lambda _context, record: discarded.append({name: str(value) for name, value in record.items() if name != "run_id"}))
        without = ontology if arm == DOCUMENTS else frozenset()
        if self._model is not None:
            service.set_model_selection_reader(lambda *_args: dict(self._model or {}))
        service.set_question_tools_reader(lambda *_args, **_options: QuestionToolState(True, without, ()))
        fresh = service._all_history is None and service._external_history is None and not service._external_cache  # noqa: SLF001
        started, result, error = time.monotonic(), None, None
        try:
            result = service.ask(self._context(), run_id=f"cmp-{uuid4().hex}", source_id=None, source_version_id=None, question=question, context_mode="general_ungrounded")
        except Halted as halted:
            if halted.code != DEADLINE:
                raise
            error = halted.code
        except Exception as failure:  # noqa: BLE001 - 한 사례의 실패가 나머지를 멈추지 않는다. 코드만 남긴다
            error = str(getattr(failure, "code", type(failure).__name__))
        self._last_call = time.monotonic() if connectors.tools else self._last_call
        state = states[-1] if states else None
        if error is None and connectors.failures and outcome_of(state, result) == FAILED:
            error = connectors.failures[-1]  # 연결·한도 때문에 확인하지 못한 것은 답의 잘못이 아니다
        if error is None and (lost := [*connectors.unanswered.values(), *transport.broken]):
            error = lost[-1]  # 일시 오류로 지식이나 모델 하나를 빼고 답했다. 답이 나왔어도 그 갈래를 잰 것이 아니다
        cited = tuple(getattr(result, "external_citations", ()) or ())
        return ArmRun(arm, FAILED if result is None else outcome_of(state, result), "" if result is None else result.result.answer, tuple(transport.calls),
                      tuple(connectors.tools), frozenset(connectors.documents), transport.question_sent, fresh, state is not None, error, round(time.monotonic() - started, 1),
                      tuple(item.chunk.text for item in cited), tuple((str(item.document_name or ""), int(item.page)) for item in cited), tuple(connectors.used), tuple(discarded))

    def edition(self) -> Edition | None:
        """업무 패키지마다 승인 문서의 판본, 게시 규칙의 개정, 온톨로지 스냅샷을 끝까지 읽는다. 하나라도 읽지 못하면 None."""
        from .question_external_evidence import NotebookKnowledgeEvidence

        self._gate.begin()
        try:
            connectors = RecordingConnectors(self._connectors, self._connections()[0], self._gate)
            planner = NotebookKnowledgeEvidence(self._scopes(connectors), connectors)
            target = planner.prepare(self._context())
            if target is None:
                return None
            documents: set[tuple[str, ...]] = set()
            knowledge: set[tuple[str, ...]] = set()
            for package in target.packages:
                scope = {"project_id": package["project_id"], "work_package_id": package["work_package_id"]}
                documents |= {(row["document_id"], row["version_id"], row["run_id"]) for row in _all("documents", lambda page, scope=scope: connectors.call(
                    target.connector_context, target.connector_id, "list_approved_documents", {**scope, **page}).structured, self._gate.sleep)}
                if target.daon2_connector_id is not None:
                    def call(tool: str, arguments: Mapping[str, Any], package: Mapping[str, str] = package) -> Mapping[str, Any]:
                        return _patient(lambda: planner.daon2_call(target, package, tool, arguments), self._gate.sleep)

                    knowledge |= {("rule", row["ruleset_id"], str(row["revision"]), row["package_id"], str(row["package_version"]))
                                  for row in _all("rulesets", lambda page, call=call: call("ruleset_list", page), self._gate.sleep)}
                    concepts = call("ontology_search_concepts", {"query": "계약", "limit": 1}).get("concepts") or []
                    knowledge |= {("ontology", str(row["snapshot_id"]), str(row["package_version"])) for row in concepts}
            self._last_call = time.monotonic()
            return Edition(frozenset(documents), frozenset(knowledge))
        except Halted as halted:
            if halted.code != DEADLINE:
                raise
            return None
        except Exception as failure:  # noqa: BLE001 - 읽지 못했으면 같다고 보지 않는다
            print("edition", getattr(failure, "code", type(failure).__name__), file=sys.stderr, flush=True)
            return None


def _line(result: Compared) -> dict[str, Any]:
    runs = {arm: {**asdict(run), "documents": sorted(map(list, run.documents))} for arm, run in result.runs.items()}
    return {**asdict(result.case), "status": result.status, "reasons": list(result.reasons), "why": [REASON_LABEL[reason] for reason in result.reasons], "runs": runs}


def _read(path: str) -> list[Compared]:
    """`run`이 적은 줄. 채점과 집계에 쓰는 것만 되살린다. 같은 사례를 다시 돌린 줄이 있으면 어느 쪽을 쓸지 몰라 멈춘다."""
    with open(path, encoding="utf-8") as lines:
        rows = [json.loads(line) for line in lines if line.strip()]
    if len({row["case_id"] for row in rows}) != len(rows):
        raise SystemExit("DUPLICATE_CASE")
    return [Compared(Case(row["case_id"], row["group"], row["question"]), {
        arm: ArmRun(arm, run["outcome"], run["answer"], seconds=run["seconds"], error=run["error"], cited=tuple(run["cited"])) for arm, run in row["runs"].items()
    }, row["status"], tuple(row["reasons"])) for row in rows]


def neutral(answer: str) -> str:
    """갈래가 드러나는 안내를 지우고, 되묻는 답도 물은 내용만 남긴다."""
    from .question_answerability import MISSING_PREFIX, NO_BASIS_NOTICE

    text = answer.replace(MISSING_PREFIX, "답하려면 다음을 알아야 합니다.").replace(NO_BASIS_NOTICE, "선택한 원문 근거에 질문에 답할 정보가 없습니다.")
    return "\n".join(line for line in text.splitlines() if not line.startswith("※")).strip()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--workspace", required=True)
    run.add_argument("--notebook", required=True)
    commands.add_parser("sheet").add_argument("results")
    score = commands.add_parser("score")
    score.add_argument("results")
    score.add_argument("marks", nargs="+")
    score.add_argument("--decided")
    options = parser.parse_args(argv)
    if options.command == "run":
        cases = [Case(row["id"], row["group"], row["question"]) for row in json.load(sys.stdin)]
        runner = Runner(options.workspace, options.notebook)
        compare(cases, runner.ask, runner.edition, lambda result: print(json.dumps(_line(result), ensure_ascii=False), flush=True))  # 한 건씩 적어 멈춰도 앞 결과가 남는다
        return
    results = _read(options.results)
    if options.command == "sheet":
        print(json.dumps(blind_sheet(results, neutral), ensure_ascii=False, indent=1))
        return

    def load(path: str) -> Any:
        with open(path, encoding="utf-8") as found:
            return json.load(found)

    settled, split = settle([load(path) for path in options.marks], load(options.decided) if options.decided else None)
    scored = graded(results, settled)
    print(json.dumps({"summary": summary(scored), "cases": {row.case.case_id: row.status for row in scored}, "split": split}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
