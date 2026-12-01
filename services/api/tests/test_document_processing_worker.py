from __future__ import annotations

import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from contextlib import ExitStack
from pathlib import Path

from daon2_user_api.document_processing_queue import DocumentProcessingJob
from daon2_user_api.document_processing_worker import DocumentProcessingWorker, DocumentWorkerSettings, build_worker
from daon2_user_api.egress_policy import EgressPolicyContext, EgressPolicyPayload, ReferenceEgressPolicyRepository
from test_document_processing import RecordingRepository, ModelResolver, Adapter, AdapterFactory
from daon2_user_api.document_understanding_adapter import (
    DocumentUnderstandingError,
    DocumentUnderstandingResult,
    ParserValidation,
    SemanticUnderstanding,
)


NOW = datetime(2026, 8, 6, 6, 0, tzinfo=timezone.utc)


def test_document_worker_inherits_existing_qa_workspace_without_new_default():
    compose = (Path(__file__).resolve().parents[3] / 'deploy/daon2-user/compose.yaml').read_text(encoding='utf-8')
    worker = compose.split('  document-worker:', 1)[1].split('  studio-worker:', 1)[0]
    assert 'DAON_QA_STRUCTURED_OLLAMA_WORKSPACE_ID: ${DAON_QA_STRUCTURED_OLLAMA_WORKSPACE_ID-}' in worker
    assert 'workspace-2edb96cb84a252046e67307d' not in worker


def job() -> DocumentProcessingJob:
    return DocumentProcessingJob(
        "tenant-cp3", "workspace-cp3", "job-cp3", "source-cp3",
        "source-version-cp3", "run-cp3", "leased", 1, 3, "worker-cp3",
        NOW + timedelta(minutes=2), "trace-cp3", "policy-v1", "actor-cp3",
        NOW - timedelta(minutes=1), 2,
    )


def result() -> DocumentUnderstandingResult:
    return DocumentUnderstandingResult(
        "source-cp3", "source-version-cp3", "ready",
        ("vision_llm_understanding", "parser_ocr_validation", "evidence_reconciliation"),
        SemanticUnderstanding("계약서", "계약 요약", ("계약 기간은 12개월",)),
        ParserValidation("계약 기간은 12개월", "", "", (1,), ((1, "계약 기간은 12개월"),)),
        {"provider_code": "UPSTAGE", "parser_role": "validation_only"},
    )


class FakeQueue:
    def __init__(self, claimed: DocumentProcessingJob | None) -> None:
        self.claimed = claimed
        self.events: list[tuple[str, object]] = []

    def claim(self, worker_id: str, *, lease_seconds: int = 120):  # type: ignore[no-untyped-def]
        self.events.append(("claim", worker_id))
        return self.claimed

    def complete(self, claimed, worker_id: str, *, now):  # type: ignore[no-untyped-def]
        self.events.append(("complete", claimed.processing_run_id))

    def fail_terminal(self, claimed, worker_id: str, code: str, *, now):  # type: ignore[no-untyped-def]
        self.events.append(("dead_letter", code))


class FakeProcessingService:
    def __init__(self, *, failure: DocumentUnderstandingError | None = None) -> None:
        self.failure = failure
        self.calls: list[tuple[str, str]] = []

    def process_existing(self, context, *, source_id: str, processing_run_id: str):  # type: ignore[no-untyped-def]
        self.calls.append((source_id, processing_run_id))
        if self.failure is not None:
            raise self.failure
        return result()


class FakeIndex:
    def __init__(self, events: list[tuple[str, object]]) -> None:
        self.events = events

    def index_result(self, context, understanding):  # type: ignore[no-untyped-def]
        self.events.append(("index", understanding.source_version_id))
        return "index-version-cp3"


class DocumentProcessingWorkerTests(unittest.TestCase):
    def test_worker_independently_parses_readiness_scope_without_enabling_default(self):
        import json
        values = {"DAON_CLOUD_DATABASE_DSN": "postgresql://fixture/fixture",
            "DAON_OBJECT_STORAGE_ENDPOINT": "object-storage:9000", "DAON_OBJECT_STORAGE_BUCKET": "fixture",
            "DAON_OBJECT_ACCESS_KEY_FILE": "fixture-access", "DAON_OBJECT_SECRET_KEY_FILE": "fixture-secret",
            "DAON_PROVIDER_CREDENTIAL_KEY_FILE": "fixture-provider"}
        with patch.dict("os.environ", values, clear=True):
            self.assertEqual(DocumentWorkerSettings.from_env().readiness_settings.scopes, frozenset())
            with patch.dict("os.environ", {"DAON_DOCUMENT_READINESS_SCOPES_JSON": json.dumps([
                {"tenant_id": "tenant-a", "workspace_id": "workspace-a", "actor_id": "actor-a", "source_version_id": "version-a"}])}):
                self.assertEqual(DocumentWorkerSettings.from_env().readiness_settings.scopes,
                    frozenset({("tenant-a", "workspace-a", "actor-a", "version-a")}))
            with patch.dict("os.environ", {"DAON_DOCUMENT_READINESS_SCOPES_JSON": "[{}]"}):
                with self.assertRaises(ValueError):
                    DocumentWorkerSettings.from_env()

    def test_office_worker_completes_text_layer_and_indexes_once(self):
        from contextlib import contextmanager
        from daon2_user_api.workspace_model_defaults import ResolvedModel
        from daon2_user_api.document_processing import DocumentProcessingService
        from daon2_user_api.document_processing_postgres import PostgresDocumentProcessingRepository
        from daon2_user_api.office_text_understanding import OfficeTextDocumentAdapter
        from legacy_office_results import DOCX_MIME, PPTX_MIME
        from test_document_processing_postgres import FakeCloudStore, FakeObjectStorage
        from test_office_text_understanding import Transport, reply, sample_deck, sample_docx

        class Resolver:
            @contextmanager
            def resolve(self, context, capability):
                self.capability = capability
                yield ResolvedModel('local', 'OLLAMA', 'fixture-model', capability, 'https://models.example.com', 0, 1, 1, 'server_internal', 'provider', True, None)

        for kind, content, mime in (('pptx', sample_deck(), PPTX_MIME), ('docx', sample_docx(), DOCX_MIME)):
            for failure in ('none', 'broken-reply', 'guard'):
                with self.subTest(kind=kind, failure=failure):
                    store, storage, queue, resolver = FakeCloudStore(), FakeObjectStorage(), FakeQueue(job()), Resolver()
                    transport = Transport('broken', 'broken') if failure == 'broken-reply' else Transport(reply())
                    store.connection.filename = f'qa.{kind}'; store.connection.content_type = mime
                    store.connection.content = storage.content = content
                    store.connection.states = {'ProcessingRun': 'vision_llm_understanding', 'Source': 'processing'}
                    store.connection.versions = {'ProcessingRun': 2, 'Source': 3}
                    service = DocumentProcessingService(PostgresDocumentProcessingRepository(store, storage), resolver,
                        AdapterFactory(Adapter()), office_text_adapter=OfficeTextDocumentAdapter(transport))
                    if failure == 'guard':
                        class RejectGuard:
                            def authorize(self, *args): raise DocumentUnderstandingError('EGRESS_POLICY_DENIED', status=403)
                        service._egress_guard = RejectGuard()
                    worker = DocumentProcessingWorker('worker-cp3', queue, service, FakeIndex(queue.events), clock=lambda: NOW)
                    self.assertTrue(worker.run_once())
                    self.assertEqual(resolver.capability, 'text_generation')
                    self.assertEqual(sum(e[0] == 'index' for e in queue.events), 0 if failure == 'guard' else 1)
                    if failure == 'guard':
                        self.assertEqual(transport.calls, [])
                        self.assertEqual(queue.events[-1], ('dead_letter', 'EGRESS_POLICY_DENIED'))
                        self.assertEqual(store.connection.states['ProcessingRun'], 'failed')
                    else: self.assertEqual(queue.events[-1], ('complete', 'run-cp3'))

    def test_xlsx_worker_indexes_only_cell_verified_native_completion(self):
        from contextlib import contextmanager
        from daon2_user_api.workspace_model_defaults import ResolvedModel
        from daon2_user_api.document_processing import DocumentProcessingService
        from daon2_user_api.document_processing_postgres import PostgresDocumentProcessingRepository
        from daon2_user_api.xlsx_document_understanding import OllamaXlsxDocumentAdapter
        from test_document_processing_postgres import FakeCloudStore, FakeObjectStorage
        from test_xlsx_document_understanding import Transport, original
        class Resolver:
            @contextmanager
            def resolve(self, context, capability):
                yield ResolvedModel('ollama-1', 'OLLAMA', 'llama3.2:3b', capability, 'https://ollama.example', 0, 1, 1, 'server_internal', 'provider', True, None)
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch):
                store = FakeCloudStore(); storage = FakeObjectStorage(); transport = Transport(); queue = FakeQueue(job())
                store.connection.filename = 'qa.xlsx'; store.connection.content_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                store.connection.content = storage.content = original()
                store.connection.states = {'ProcessingRun': 'vision_llm_understanding', 'Source': 'processing'}
                store.connection.versions = {'ProcessingRun': 2, 'Source': 3}
                if mismatch: transport.value['key_facts'][0]['text'] = 'ORANGE-99'
                service = DocumentProcessingService(PostgresDocumentProcessingRepository(store, storage), Resolver(), AdapterFactory(Adapter()), xlsx_adapter=OllamaXlsxDocumentAdapter(transport))
                worker = DocumentProcessingWorker('worker-cp3', queue, service, FakeIndex(queue.events), clock=lambda: NOW)
                self.assertTrue(worker.run_once())
                self.assertEqual(sum(event[0] == 'index' for event in queue.events), 0 if mismatch else 1)
                self.assertEqual(queue.events[-1], ('complete', 'run-cp3'))
                self.assertEqual(store.connection.states['Source'], 'needs_review' if mismatch else 'processing')

    def test_template_source_ready_without_index(self) -> None:
        """WO-N11 ③-0: .potx·.dotx 소스는 모델 없이 준비 완료(색인 조각 0개)되고 OFFICE_TEXT_NOT_FOUND로 실패하지 않는다."""
        import copy
        from contextlib import contextmanager
        from daon2_user_api.document_index_postgres import PostgresDocumentIndex
        from daon2_user_api.document_processing import DocumentProcessingContext, DocumentProcessingService
        from daon2_user_api.document_processing_postgres import PostgresDocumentProcessingRepository
        from test_document_processing_postgres import FakeCloudStore, FakeObjectStorage
        import test_document_index_postgres as index_fixture
        from test_source_ingest import DOTX_MIME, POTX_MIME, dotx_bytes, potx_bytes

        class Resolver:
            def __init__(self):
                self.calls = []

            @contextmanager
            def resolve(self, context, capability):
                self.calls.append(capability)
                raise AssertionError("템플릿 소스는 모델을 부르지 않는다")

        class Exploding:
            def understand(self, *args, **kwargs):
                raise AssertionError("템플릿 소스는 글자 이해 어댑터를 부르지 않는다")

        context = DocumentProcessingContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1")
        for kind, filename, mime, content in (("pptx_template", "회사양식.potx", POTX_MIME, potx_bytes()),
                                              ("docx_template", "양식.DOTX", DOTX_MIME, dotx_bytes())):
            with self.subTest(kind=kind):
                store, storage, queue, resolver = FakeCloudStore(), FakeObjectStorage(), FakeQueue(job()), Resolver()
                store.connection.filename = filename
                store.connection.content_type = mime
                store.connection.content = storage.content = content
                store.connection.states = {"ProcessingRun": "vision_llm_understanding", "Source": "processing"}
                store.connection.versions = {"ProcessingRun": 2, "Source": 3}
                service = DocumentProcessingService(PostgresDocumentProcessingRepository(store, storage), resolver,
                    AdapterFactory(Adapter()), office_text_adapter=Exploding(), text_adapter=Exploding(),
                    external_text_adapter=Exploding())
                results = []
                original_process = service.process_existing
                service.process_existing = lambda *a, **k: results.append(original_process(*a, **k)) or results[-1]
                worker = DocumentProcessingWorker("worker-cp3", queue, service, FakeIndex(queue.events), clock=lambda: NOW)
                self.assertTrue(worker.run_once())
                self.assertEqual(resolver.calls, [])
                self.assertEqual(queue.events[-1], ("complete", "run-cp3"))
                self.assertNotIn("OFFICE_TEXT_NOT_FOUND", str(queue.events))
                self.assertEqual(store.connection.states["ProcessingRun"], "completed")
                (result,) = results
                self.assertEqual((result.status, result.lineage["source_format"]), ("ready", kind))
                self.assertEqual((result.semantic.key_facts, result.parser.pages, result.parser.page_texts), ((), (), ()))
                understandings = [params[4].obj for sql, params in store.connection.statements
                                  if sql.startswith("INSERT INTO understanding_results")]
                self.assertEqual(len(understandings), 1)
                self.assertEqual(understandings[0]["lineage"]["source_format"], kind)
                self.assertEqual([sql for sql, _ in store.connection.statements
                                  if sql.startswith("INSERT INTO extraction_evidence")], [])
                # 색인: 근거 구간 0개, 소스는 준비 완료(processing → indexing → ready).
                cloud = index_fixture.FakeCloudStore()
                cloud.connection.understanding_payload = copy.deepcopy(understandings[0])
                PostgresDocumentIndex(cloud).index_result(context, result)
                self.assertEqual(cloud.connection.inserts, ["index_versions"])
                self.assertEqual(cloud.connection.index_payload["chunks"], [])
                self.assertEqual(cloud.connection.index_payload["lineage"]["source_format"], kind)
                self.assertEqual(cloud.connection.source_state, "ready")

    def test_template_completion_rejects_forged_result_for_normal_office_original(self) -> None:
        """템플릿 결과는 묶인 원본이 실제 템플릿 파일일 때만 받는다."""
        from daon2_user_api.document_processing import DocumentProcessingContext
        from daon2_user_api.document_processing_postgres import PostgresDocumentProcessingRepository
        from daon2_user_api.template_source import template_only_result
        from legacy_office_results import PPTX_MIME
        from test_document_processing_postgres import FakeCloudStore, FakeObjectStorage
        from test_office_text_understanding import sample_deck
        context = DocumentProcessingContext("tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1")
        store, storage = FakeCloudStore(), FakeObjectStorage()
        store.connection.filename = "deck.pptx"
        store.connection.content_type = PPTX_MIME
        store.connection.content = storage.content = sample_deck()
        store.connection.states = {"ProcessingRun": "vision_llm_understanding", "Source": "processing"}
        store.connection.versions = {"ProcessingRun": 2, "Source": 3}
        repository = PostgresDocumentProcessingRepository(store, storage)
        document = repository.load_source_document(context, "source-cp3", processing_run_id="run-cp3")
        forged = template_only_result(document, context, "pptx_template")
        with self.assertRaises(DocumentUnderstandingError):
            repository.complete(context, "run-cp3", forged)
        self.assertEqual(store.connection.states["ProcessingRun"], "vision_llm_understanding")

    def test_needs_review_result_never_indexes_or_becomes_ready(self):
        from dataclasses import replace
        queue = FakeQueue(job())
        service = FakeProcessingService()
        service.process_existing = lambda *args, **kwargs: replace(result(), status="needs_review", conflict="UNDERSTANDING_PARSER_CONFLICT")
        worker = DocumentProcessingWorker("worker-cp3", queue, service, FakeIndex(queue.events), clock=lambda: NOW)
        self.assertTrue(worker.run_once())
        self.assertEqual(queue.events, [("claim", "worker-cp3"), ("complete", "run-cp3")])
    def test_built_worker_consumes_real_policy_service_before_external_adapter(self) -> None:
        settings = DocumentWorkerSettings("worker-cp3", "unused-fixture-dsn", "unused-fixture-storage",
            "fixture-bucket", Path("fixture-access"), Path("fixture-secret"), Path("fixture-provider"), True, 600, 0.5)
        queue = FakeQueue(job())
        repository = RecordingRepository()
        adapter = Adapter()
        factory = AdapterFactory(adapter)
        policy_repository = ReferenceEgressPolicyRepository()
        context = EgressPolicyContext("tenant-cp3", "tenant-cp3", "workspace-cp3", "actor-cp3", "trace-cp3", "policy-v1")
        for scope in ("organization", "workspace"):
            policy_repository.seed(context, scope_type=scope, payload=EgressPolicyPayload.deny_external())
        prefix = "daon2_user_api.document_processing_worker."
        with ExitStack() as stack:
            stack.enter_context(patch.object(Path, "read_text", return_value="fixture-only"))
            stack.enter_context(patch.object(Path, "read_bytes", return_value=b"x" * 32))
            for name, value in (
                ("PostgresCloudStore", object()), ("MinioObjectStorageAdapter", object()),
                ("ProviderCredentialCipher", object()), ("PostgresDocumentProcessingRepository", repository),
                ("PostgresWorkspaceModelResolver", ModelResolver()), ("DefaultDocumentAdapterFactory", factory),
                ("PostgresDocumentProcessingQueue", queue), ("PostgresDocumentIndex", FakeIndex(queue.events)),
                ("PostgresEgressPolicyRepository", policy_repository),
            ):
                stack.enter_context(patch(prefix + name, return_value=value, create=True))
            worker, _, _ = build_worker(settings)
            worker._clock = lambda: NOW
            self.assertTrue(worker.run_once())
        self.assertEqual(factory.calls, [])
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(queue.events, [("claim", "worker-cp3"), ("dead_letter", "EGRESS_POLICY_DENIED")])
        self.assertEqual(repository.events, [("load", "source-cp3"), ("fail", ("run-cp3", "EGRESS_POLICY_DENIED", False))])

    def test_default_lease_covers_bounded_semantic_parser_and_database_work(self) -> None:
        with patch.dict("os.environ", {
            "DAON_CLOUD_DATABASE_DSN": "postgresql://worker@database/app",
            "DAON_OBJECT_STORAGE_ENDPOINT": "object-storage:9000",
            "DAON_OBJECT_STORAGE_BUCKET": "daon2-user",
            "DAON_OBJECT_ACCESS_KEY_FILE": "/run/secrets/access",
            "DAON_OBJECT_SECRET_KEY_FILE": "/run/secrets/secret",
            "DAON_PROVIDER_CREDENTIAL_KEY_FILE": "/run/secrets/provider-credential-key",
        }, clear=True):
            settings = DocumentWorkerSettings.from_env()

        self.assertEqual(settings.lease_seconds, 600)
        self.assertEqual(
            settings.provider_credential_key_file,
            __import__("pathlib").Path("/run/secrets/provider-credential-key"),
        )

    def test_claimed_existing_run_is_processed_indexed_then_completed(self) -> None:
        queue = FakeQueue(job())
        service = FakeProcessingService()
        worker = DocumentProcessingWorker(
            "worker-cp3", queue, service, FakeIndex(queue.events), clock=lambda: NOW,
        )

        worked = worker.run_once()

        self.assertTrue(worked)
        self.assertEqual(service.calls, [("source-cp3", "run-cp3")])
        self.assertEqual(queue.events, [
            ("claim", "worker-cp3"),
            ("index", "source-version-cp3"),
            ("complete", "run-cp3"),
        ])

    def test_no_job_returns_without_processing(self) -> None:
        queue = FakeQueue(None)
        service = FakeProcessingService()
        worker = DocumentProcessingWorker(
            "worker-cp3", queue, service, FakeIndex(queue.events), clock=lambda: NOW,
        )

        self.assertFalse(worker.run_once())
        self.assertEqual(service.calls, [])

    def test_processing_failure_dead_letters_same_terminal_run(self) -> None:
        queue = FakeQueue(job())
        service = FakeProcessingService(
            failure=DocumentUnderstandingError(
                "NO_AVAILABLE_UNDERSTANDING_MODEL", status=503, retryable=True,
            ),
        )
        worker = DocumentProcessingWorker(
            "worker-cp3", queue, service, FakeIndex(queue.events), clock=lambda: NOW,
        )

        self.assertTrue(worker.run_once())

        self.assertEqual(queue.events, [
            ("claim", "worker-cp3"),
            ("dead_letter", "NO_AVAILABLE_UNDERSTANDING_MODEL"),
        ])


if __name__ == "__main__":
    unittest.main()
