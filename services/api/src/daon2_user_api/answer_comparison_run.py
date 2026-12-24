"""`answer_comparison`을 실제 질문 처리 흐름으로 실행한다. 질문·답·실행 기록을 DB에 남기지 않는다.

    python -m daon2_user_api.answer_comparison_run --workspace … --notebook … < 사례.json > 결과.json

사례: [{"id", "group", "question", "expected"}]. notebook은 업무 패키지 선택만 읽는다(자료·대화·맞춤설정·MCP는 쓰지 않는다).
답 하나마다 처리기를 새로 만든다. 그래서 앞선 대화를 읽을 길도, 앞서 찾은 근거를 재사용할 자리도 없다."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from .answer_comparison import ANSWERED, ASKED, DOCUMENTS, FAILED, NO_BASIS, ONTOLOGY, REASON_LABEL, ArmRun, Case, Compared, Edition, ModelCall, compare, summary

_SETTINGS = ("reasoning_effort", "temperature", "top_p")
_PAGES = 40
_BUSY = {"LIMIT_EXCEEDED", "MCP_RATE_LIMITED"}  # 지식 서버의 분당 한도. 잠시 기다리면 풀린다
_WAITS = (10, 20, 30, 30)
_WINDOW = 61.0


class RecordingTransport:
    """모델 호출마다 응답이 밝힌 모델 이름을 적는다. 보낸 글은 원문 질문이 들어 있는지만 보고 남기지 않는다."""

    def __init__(self, transport: Any, question: str) -> None:
        self._transport, self._question = transport, question
        self.calls: list[ModelCall] = []
        self.question_sent = False

    def _seen(self, url: str, payload: Mapping[str, Any], send: Callable[[], Any]) -> Any:
        quoted = json.dumps(self._question, ensure_ascii=False)[1:-1]
        texts = [str(item.get("content")) for key in ("messages", "input") for item in payload.get(key) or [] if isinstance(item, Mapping)]
        self.question_sent |= any(self._question in text or quoted in text for text in texts)
        settings = tuple((name, str(payload[name])) for name in _SETTINGS if name in payload)
        step = "answer" if any(text.startswith("{") and '"evidence"' in text for text in texts) else "prepare"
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
    """지식 연결 호출을 그대로 넘기고, 온톨로지 쪽 도구 이름과 찾은 문서의 판본만 적는다."""

    def __init__(self, connectors: Any, daon2_id: str | None) -> None:
        self._connectors, self._daon2_id = connectors, daon2_id
        self.tools: list[str] = []
        self.documents: set[tuple[str, str]] = set()
        self.failures: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connectors, name)

    def call(self, context: Any, connector_id: str, tool: str, arguments: Mapping[str, Any]) -> Any:
        if connector_id == self._daon2_id:
            self.tools.append(tool)
        try:
            result = self._connectors.call(context, connector_id, tool, arguments)
        except Exception as failure:
            self.failures.append(str(getattr(failure, "code", type(failure).__name__)))
            raise
        rows = result.structured.get("result") if tool == "search_document_evidence" and isinstance(result.structured, Mapping) else None
        self.documents |= {_document(row) for row in rows or []}
        return result


def _patient(read: Callable[[], Any]) -> Any:
    for wait in (*_WAITS, None):
        try:
            return read()
        except Exception as failure:  # noqa: BLE001
            if wait is None or getattr(failure, "code", "") not in _BUSY:
                raise
            time.sleep(wait)


def _all(name: str, read: Callable[[dict[str, Any]], Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """목록을 끝까지 읽는다. 끝에 닿지 못하면 실패다(일부만 보고 판본이 같다고 하지 않는다)."""
    rows: list[Mapping[str, Any]] = []
    asked: dict[str, Any] = {"limit": 50}
    for _ in range(_PAGES):
        page = _patient(lambda: read(asked))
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
    """읽는 사람이 받은 결과. state는 답변 가능 여부 확인의 판정이고 「문서만」에는 없다. 승인 규칙이 없어 문서로 답했으면 두 갈래 모두 「답함」이다."""
    from .question_answerability import FAILED as CHECK_FAILED, NO_BASIS as CHECK_NO_BASIS

    if state == CHECK_FAILED:
        return FAILED
    if state not in (None, CHECK_NO_BASIS) and not result.provider_called:
        return ASKED
    return NO_BASIS if not result.provider_called or result.result.insufficient else ANSWERED


class Runner:
    def __init__(self, workspace: str, notebook: str, actor: str = "admin", tenant: str = "admin") -> None:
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

        settings = RuntimeSettings.from_env()
        if settings.provider_credential_key_file is None or settings.cloud_database_dsn is None:
            raise SystemExit("RUNTIME_NOT_CONFIGURED")
        store = PostgresCloudStore(settings.cloud_database_dsn)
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
        found = self._scopes(self._connectors).daon2_target(self._scope)
        self._daon2_id = found[1] if found else None
        self._last_call = -_WINDOW

    def _scopes(self, connectors: Any) -> Any:
        from .knowledge_scope_service import KnowledgeScopeService

        return KnowledgeScopeService(self._store, connectors, self._shared)

    def _rest(self) -> None:
        """판본을 읽느라 쓴 분당 한도가 답의 온톨로지 호출을 막지 않게, 마지막 호출에서 1분이 지나기를 기다린다."""
        time.sleep(max(0.0, self._last_call + _WINDOW - time.monotonic()))

    def ask(self, question: str, arm: str) -> ArmRun:
        from .question_answering_service import QuestionAnsweringService
        from .question_external_evidence import NotebookKnowledgeEvidence
        from .question_tools import QuestionToolState

        transport, connectors = RecordingTransport(self._transport, question), RecordingConnectors(self._connectors, self._daon2_id)
        if arm == ONTOLOGY:
            self._rest()
        states: list[str] = []
        service = QuestionAnsweringService(self._resolver, _NoStore(), None, None, transport, self._egress)  # type: ignore[arg-type]
        planner = NotebookKnowledgeEvidence(self._scopes(connectors), connectors)
        service.set_external_evidence(planner.search, planner=planner, answerability_audit=lambda _context, trace: states.append(str(trace.get("state"))))
        without = frozenset({self._daon2_id} if arm == DOCUMENTS and self._daon2_id else ())
        service.set_question_tools_reader(lambda *_args, **_options: QuestionToolState(True, without, ()))
        fresh = service._all_history is None and service._external_history is None and not service._external_cache  # noqa: SLF001
        started, result, error = time.monotonic(), None, None
        try:
            result = service.ask(self._context(), run_id=f"cmp-{uuid4().hex}", source_id=None, source_version_id=None, question=question, context_mode="general_ungrounded")
        except Exception as failure:  # noqa: BLE001 - 한 사례의 실패가 나머지를 멈추지 않는다. 코드만 남긴다
            error = str(getattr(failure, "code", type(failure).__name__))
        self._last_call = time.monotonic() if connectors.tools else self._last_call
        state = states[-1] if states else None
        if error is None and connectors.failures and outcome_of(state, result) == FAILED:
            error = connectors.failures[-1]  # 연결·한도 때문에 확인하지 못한 것은 답의 잘못이 아니다
        return ArmRun(arm, FAILED if result is None else outcome_of(state, result), "" if result is None else result.result.answer, tuple(transport.calls),
                      tuple(connectors.tools), frozenset(connectors.documents), transport.question_sent, fresh, state is not None, error, round(time.monotonic() - started, 1))

    def edition(self) -> Edition | None:
        """업무 패키지마다 승인 문서의 판본, 게시 규칙의 개정, 온톨로지 스냅샷을 끝까지 읽는다. 하나라도 읽지 못하면 None."""
        from .question_external_evidence import NotebookKnowledgeEvidence

        try:
            planner = NotebookKnowledgeEvidence(self._scopes(self._connectors), self._connectors)
            target = planner.prepare(self._context())
            if target is None:
                return None
            documents: set[tuple[str, ...]] = set()
            knowledge: set[tuple[str, ...]] = set()
            for package in target.packages:
                scope = {"project_id": package["project_id"], "work_package_id": package["work_package_id"]}
                documents |= {(row["document_id"], row["version_id"], row["run_id"]) for row in _all("documents", lambda page, scope=scope: self._connectors.call(
                    target.connector_context, target.connector_id, "list_approved_documents", {**scope, **page}).structured)}
                if self._daon2_id is not None:
                    def call(tool: str, arguments: Mapping[str, Any], package: Mapping[str, str] = package) -> Mapping[str, Any]:
                        return _patient(lambda: planner.daon2_call(target, package, tool, arguments))

                    knowledge |= {("rule", row["ruleset_id"], str(row["revision"]), row["package_id"], str(row["package_version"]))
                                  for row in _all("rulesets", lambda page, call=call: call("ruleset_list", page))}
                    concepts = call("ontology_search_concepts", {"query": "계약", "limit": 1}).get("concepts") or []
                    knowledge |= {("ontology", str(row["snapshot_id"]), str(row["package_version"])) for row in concepts}
            self._last_call = time.monotonic()
            return Edition(frozenset(documents), frozenset(knowledge))
        except Exception as failure:  # noqa: BLE001 - 읽지 못했으면 같다고 보지 않는다
            print("edition", getattr(failure, "code", type(failure).__name__), file=sys.stderr, flush=True)
            return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--notebook", required=True)
    options = parser.parse_args()
    cases = [Case(row["id"], row["group"], row["question"], row["expected"]) for row in json.load(sys.stdin)]
    runner = Runner(options.workspace, options.notebook)

    def show(result: Compared) -> None:  # 한 건씩 적어 멈춰도 앞 결과가 남는다
        print(json.dumps({"id": result.case.case_id, "status": result.status, "reasons": [REASON_LABEL[reason] for reason in result.reasons], "runs": {
            arm: {"outcome": run.outcome, "error": run.error, "seconds": run.seconds, "models": sorted({call.reported or f"?{call.requested}" for call in run.calls}),
                  "tools": list(run.tools), "answer": run.answer} for arm, run in result.runs.items()}}, ensure_ascii=False), flush=True)

    print(json.dumps({"summary": summary(compare(cases, runner.ask, runner.edition, show))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
