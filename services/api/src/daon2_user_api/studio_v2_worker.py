"""Studio v2 생성 워커(별도 컨테이너 studio-v2-worker). WO-F1 T1-08."""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from dataclasses import dataclass

from .authoring.slide_capacity import start_warm
from .cloud_storage import CloudAccessContext, PostgresCloudStore
from .studio_v2_generation import GenerationContext, GeneratorRegistry, StudioCancelled
from .studio_v2_postgres import PostgresStudioV2Repository
from .studio_v2_queue import CHAT_EDIT_MODE, PostgresStudioV2Queue, StudioV2Job, StudioV2QueueError
from .studio_title import derive_title
from .studio_text_generation import quota_delay
from .studio_workspace import StudioContext, StudioError

_LOGGER = logging.getLogger(__name__)
RETRYABLE = frozenset({"STUDIO_DATABASE_UNAVAILABLE", "OBJECT_STORAGE_UNAVAILABLE", "PROVIDER_TIMEOUT", "PROVIDER_UNAVAILABLE", "TTS_TIMEOUT", "TTS_ENGINE_UNREACHABLE", "TTS_ENGINE_UNAVAILABLE"})
_SWEEP_SECONDS = 60.0
QUOTA_CODE = "STUDIO_QUOTA_EXCEEDED"
SIZE_LIMIT_CODE = "STUDIO_REVISION_TOO_LARGE"  # 리비전 크기 상한(studio_v2_postgres.MAX_REVISION_BYTES)


@dataclass(frozen=True, slots=True)
class StudioV2WorkerSettings:
    database_dsn: str
    worker_id: str
    lease_seconds: int
    poll_seconds: float
    user_concurrency: int
    global_concurrency: int
    enabled: bool

    @classmethod
    def from_env(cls) -> "StudioV2WorkerSettings":
        flag = os.environ.get("DAON_STUDIO_V2_ENABLED", "false")
        if flag not in {"true", "false"}:
            raise ValueError("DAON_STUDIO_V2_ENABLED_FLAG_INVALID")
        dsn = os.environ.get("DAON_CLOUD_DATABASE_DSN", "").strip()
        if flag == "true" and not dsn:
            raise ValueError("STUDIO_V2_WORKER_DATABASE_REQUIRED")
        return cls(dsn, os.environ.get("DAON_STUDIO_V2_WORKER_ID", "studio-v2-worker-1"),
                   int(os.environ.get("DAON_STUDIO_V2_LEASE_SECONDS", "900")),
                   float(os.environ.get("DAON_STUDIO_V2_POLL_SECONDS", "0.5")),
                   int(os.environ.get("DAON_STUDIO_V2_USER_CONCURRENCY", "2")),
                   int(os.environ.get("DAON_STUDIO_V2_GLOBAL_CONCURRENCY", "4")), flag == "true")


class StudioV2Worker:
    def __init__(self, queue: PostgresStudioV2Queue, repository: PostgresStudioV2Repository, registry: GeneratorRegistry,
                 cloud_store, *, worker_id: str, lease_seconds: int = 900, clock=time.monotonic, overview=None) -> None:  # type: ignore[no-untyped-def]
        self._queue = queue
        self._overview = overview  # 노트북 개요 작업 처리(NB2-F2). 같은 프로세스·같은 루프에서 한 건씩 처리한다
        self._repository = repository
        self._registry = registry
        self._cloud_store = cloud_store
        self._worker_id = worker_id
        self._lease_seconds = lease_seconds
        self._clock = clock
        self._last_sweep = float("-inf")

    def _context(self, job: StudioV2Job) -> StudioContext:
        request = job.request_json
        return StudioContext(job.tenant_id, job.workspace_id, job.actor_id, str(request.get("trace_id") or "studio-v2-worker"),
                             str(request.get("policy_version") or "studio-v2"), str(request.get("notebook_id")))

    def _customization(self, context: StudioContext) -> str:
        try:
            return str(self._repository.get_customization(context)["instruction"])
        except Exception:  # 맞춤설정 조회 실패가 생성을 막지 않는다.
            return ""

    def release_own_leases(self, *, exclusive: bool) -> int:
        """시작 때 이전 프로세스(같은 ID)가 남긴 점유를 즉시 푼다(F8-04 T08). exclusive는 이 ID의 advisory lock을 쥐었는지다.
        못 쥐었으면 같은 ID로 살아 있는 작업자가 있다는 뜻이라 그 점유를 빼앗지 않고 종전처럼 만료를 기다린다.
        풀기에 실패해도 작업자는 계속 돈다(종전 동작: 점유 만료 뒤 재시도)."""
        if not exclusive:
            _LOGGER.warning("STUDIO_V2_WORKER_ID_IN_USE")
            return 0
        try:
            released = self._queue.release_own_leases(self._worker_id)
        except Exception:
            _LOGGER.warning("STUDIO_V2_LEASE_RELEASE_FAILED")
            return 0
        if released:
            _LOGGER.info("STUDIO_V2_LEASES_RELEASED count=%d", released)
        return released

    def run_once(self) -> bool:
        self._sweep_if_due()
        job = self._queue.claim(self._worker_id, lease_seconds=self._lease_seconds)
        worked = job is not None
        if job is not None:
            try:
                self._process(job)
            except StudioV2QueueError as error:
                if error.code != "STUDIO_JOB_LEASE_LOST":
                    raise
                _LOGGER.warning("STUDIO_V2_LEASE_LOST")
        return self._overview_once() or worked

    def _overview_once(self) -> bool:
        """노트북 개요 queued 행을 한 건 처리한다. 실패해도 스튜디오 작업 루프를 멈추지 않는다."""
        if self._overview is None:
            return False
        try:
            return bool(self._overview.run_once())
        except Exception:
            _LOGGER.warning("NOTEBOOK_OVERVIEW_POLL_FAILED")
            return False

    def _sweep_if_due(self) -> None:
        now = self._clock()
        if now - self._last_sweep < _SWEEP_SECONDS:
            return
        self._last_sweep = now

        def pause(connection, tenant: str, workspace: str, actor: str, output_id: str, state: str) -> None:  # type: ignore[no-untyped-def]
            context = StudioContext(tenant, workspace, actor, "studio-v2-sweep", "studio-v2")
            self._pause_authoring(connection, context, output_id, "cancelled" if state == "cancelled" else "unit_failed")

        try:
            self._queue.sweep(on_output=pause)
        except Exception:
            _LOGGER.warning("STUDIO_V2_SWEEP_FAILED")

    def _process(self, job: StudioV2Job) -> None:
        if job.request_json.get("mode") == CHAT_EDIT_MODE:
            self._process_chat_edit(job)
            return
        worker = self._worker_id
        try:
            job = self._queue.start(job, worker)
            request = job.request_json
            context = self._context(job)
            versions = tuple(str(v) for v in request.get("source_version_ids", ()))
            with self._cloud_store._transaction(CloudAccessContext(job.tenant_id, job.workspace_id, job.actor_id, "studio.v2.read")) as connection:
                if versions:
                    self._repository.require_scope(connection, context, versions)
            settings = dict(request.get("settings") or {})
            generator = self._registry.resolve(str(request.get("type_id")), settings)  # 심층 조사 보고서는 조사 생성기(NB4-F2)

            def cancel_check() -> None:
                if self._queue.heartbeat(job, worker, extend_seconds=self._lease_seconds):
                    raise StudioCancelled()

            def progress(pct: int, note: str) -> None:
                if self._queue.heartbeat(job, worker, extend_seconds=self._lease_seconds,
                                         progress_pct=max(0, min(int(pct), 99)), note=note):
                    raise StudioCancelled()

            result = generator.generate(GenerationContext(
                context=context, output_id=job.output_id, type_id=str(request.get("type_id")),
                format_id=request.get("format_id") if isinstance(request.get("format_id"), str) else None,
                settings=settings, source_version_ids=versions, customization=self._customization(context),
                language=str(settings.get("language", "ko")), mode=str(request.get("mode", "create")),
                progress=progress, cancel_check=cancel_check))
            cancel_check()
            if result.next_step:  # 긴 작성(WO-N12 작업 9): 내용은 마지막 체크포인트다. 다시 쌓으면 그 사이 저장된 멈춤 요청을 덮는다
                # 이어 걸기 직전 취소면 같은 거래에서 세션을 멈춘다
                self._queue.chain(job, worker, settings={**settings, "step": result.next_step}, on_cancel=self._pause_in(job, "cancelled"))
                return
            self._repository.add_revision(
                context, job.output_id, "regenerated" if request.get("mode") == "regenerate" else "generated",
                result.content, warnings=list(result.warnings), generated_with=result.generated_with,
                sources=result.sources, evidence=result.evidence, assets=result.assets)
            if request.get("mode", "create") == "create":
                try:
                    title = derive_title(result.content)
                    if title:
                        self._repository.apply_generated_title(context, job.output_id, title)
                except Exception:
                    _LOGGER.warning("STUDIO_V2_TITLE_FAILED")  # 제목은 부가 기능이다. 실패해도 산출물은 완료한다.
            self._queue.finish(job, worker, state="completed")
        except StudioCancelled:
            self._queue.finish(job, worker, state="cancelled", after=self._pause_in(job, "cancelled"))
        except StudioV2QueueError:
            raise
        except StudioError as error:
            self._fail(job, error.code, retryable=self._retryable(job, error), delay=self._delay(job, error))
        except Exception:
            self._fail(job, "STUDIO_JOB_PROCESSING_FAILED", retryable=True)

    def _pause_in(self, job: StudioV2Job, reason: str):  # type: ignore[no-untyped-def]
        """작업 종결 거래 안에서 부를 목차 세션 멈춤(WO-N12 Ruling 8, 최종 검토 I1). 큐가 그 거래의 연결로 부른다."""
        context = self._context(job)
        return lambda connection: self._pause_authoring(connection, context, job.output_id, reason)

    def _pause_authoring(self, connection, context: StudioContext, output_id: str, reason: str) -> None:  # type: ignore[no-untyped-def]
        """작성 중(generating)인 목차 세션을 paused(reason)로 둔다. 목차 세션이 아니면 저장소가 그대로 둔다.
        저장점(savepoint) 안에서 해 멈춤 저장이 실패해도 같은 거래의 작업 종결·출력 상태는 남긴다."""
        pause = getattr(self._repository, "pause_authoring", None)
        if pause is None:
            return
        nested = getattr(connection, "transaction", None)
        try:
            if callable(nested):
                with nested():
                    pause(connection, context, output_id, reason)
            else:
                pause(connection, context, output_id, reason)
        except Exception:
            _LOGGER.warning("STUDIO_V2_AUTHORING_PAUSE_FAILED")

    def _process_chat_edit(self, job: StudioV2Job) -> None:
        """수정안만 만든다. 리비전과 자료 상태는 건드리지 않는다(WO-K5 §5.4)."""
        worker = self._worker_id
        turn_id = str((job.request_json.get("settings") or {}).get("turn_id"))
        context = self._context(job)
        try:
            job = self._queue.start(job, worker)

            def cancel_check() -> None:
                if self._queue.heartbeat(job, worker, extend_seconds=self._lease_seconds):
                    raise StudioCancelled()

            self._registry.chat_editor().run(context, job.output_id, turn_id, str(job.request_json.get("type_id")), cancel_check=cancel_check)
            self._queue.finish(job, worker, state="completed")
        except StudioCancelled:
            self._queue.finish(job, worker, state="cancelled")
            self._repository.fail_edit_turn(context, turn_id, "STUDIO_JOB_CANCELLED")
        except StudioV2QueueError:
            raise
        except StudioError as error:
            self._fail_chat_edit(job, context, turn_id, error.code, retryable=self._retryable(job, error), delay=self._delay(job, error))
        except Exception:
            self._fail_chat_edit(job, context, turn_id, "STUDIO_JOB_PROCESSING_FAILED", retryable=True)

    @staticmethod
    def _delay(job: StudioV2Job, error: StudioError) -> float | None:
        return quota_delay(job.attempt, error) if error.code == QUOTA_CODE else None

    @classmethod
    def _retryable(cls, job: StudioV2Job, error: StudioError) -> bool:
        return error.code in RETRYABLE or cls._delay(job, error) is not None

    def _retry(self, job: StudioV2Job, code: str, delay: float | None) -> bool:
        options = {} if delay is None else {"delay_seconds": delay}  # 없으면 큐의 기본 간격
        return self._queue.retry(job, self._worker_id, error_code=code, **options)

    @staticmethod
    def _final_code(code: str, retryable: bool) -> str:
        """재시도를 다 쓴 실패의 코드. 한도 초과는 사유를 알려야 하므로 그대로 둔다."""
        return "STUDIO_DEAD_LETTER" if retryable and code != QUOTA_CODE else code

    def _fail_chat_edit(self, job: StudioV2Job, context: StudioContext, turn_id: str, code: str, *, retryable: bool,
                        delay: float | None = None) -> None:
        if retryable and self._retry(job, code, delay):
            return
        final = self._final_code(code, retryable)
        self._queue.finish(job, self._worker_id, state="failed", error_code=final)
        self._repository.fail_edit_turn(context, turn_id, final)

    def _fail(self, job: StudioV2Job, code: str, *, retryable: bool, delay: float | None = None) -> None:
        """재시도할 수 없으면 실패로 끝내고, 목차 세션이면 같은 거래에서 paused로 둔다(이어 쓰기 가능, 최종 검토 I1).
        리비전 크기 상한(STUDIO_REVISION_TOO_LARGE)은 사유 size_limit, 그 밖은 unit_failed."""
        if retryable and self._retry(job, code, delay):
            return
        reason = "size_limit" if code == SIZE_LIMIT_CODE else "unit_failed"
        self._queue.finish(job, self._worker_id, state="failed", error_code=self._final_code(code, retryable),
                           after=self._pause_in(job, reason))

    def run_forever(self, stop: threading.Event, *, poll_seconds: float = 0.5) -> None:
        if not 0 < poll_seconds <= 60:
            raise ValueError("STUDIO_V2_WORKER_POLL_INVALID")
        while not stop.is_set():
            try:
                worked = self.run_once()
            except Exception:
                _LOGGER.warning("STUDIO_V2_POLL_FAILED")
                worked = False
            if not worked:
                stop.wait(poll_seconds)


def acquire_worker_identity(connect, worker_id: str):  # type: ignore[no-untyped-def]
    """이 작업자 ID의 세션 advisory lock을 잡은 전용 연결을 돌려준다. 프로세스가 사는 동안 열어 두어야 한다.

    작업자 ID는 compose에서 고정값(`<프로젝트>-studio-v2-worker-1`)이라 `--scale`이나 잘못된 설정이면 두 프로세스가 겹칠 수 있다.
    강제 종료된 프로세스의 연결은 Postgres가 끊으며 잠금을 풀기 때문에, 잠금을 잡으면 같은 ID로 살아 있는 프로세스가 없다.
    잠금을 못 잡거나 DB에 닿지 않으면 None(점유를 풀지 않고 종전처럼 만료를 기다린다)."""
    try:
        connection = connect()
    except Exception:
        _LOGGER.warning("STUDIO_V2_WORKER_IDENTITY_UNAVAILABLE")
        return None
    try:
        row = connection.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                                 (f"studio_v2_worker:{worker_id}",)).fetchone()
        if row is not None and bool(row[0]):
            return connection
    except Exception:
        _LOGGER.warning("STUDIO_V2_WORKER_IDENTITY_UNAVAILABLE")
    connection.close()
    return None


def _object_storage_from_env():  # type: ignore[no-untyped-def]
    """원본 저장소 어댑터(데이터 집계용). document_processing_worker와 같은 환경 변수를 쓴다.

    설정이 없거나 비밀 파일을 읽지 못하면 None — 데이터 집계만 등록하지 않고 작업자는 계속 돈다.
    """
    endpoint = os.environ.get("DAON_OBJECT_STORAGE_ENDPOINT", "").strip()
    bucket = os.environ.get("DAON_OBJECT_STORAGE_BUCKET", "").strip()
    access = os.environ.get("DAON_OBJECT_ACCESS_KEY_FILE", "").strip()
    secret = os.environ.get("DAON_OBJECT_SECRET_KEY_FILE", "").strip()
    if not (endpoint and bucket and access and secret):
        _LOGGER.warning("STUDIO_V2_OBJECT_STORAGE_UNCONFIGURED")
        return None
    from pathlib import Path
    from .object_queue import MinioObjectStorageAdapter
    try:
        access_key = Path(access).read_text(encoding="utf-8").strip()
        secret_key = Path(secret).read_text(encoding="utf-8").strip()
        return MinioObjectStorageAdapter(endpoint=endpoint, bucket=bucket, access_key=access_key, secret_key=secret_key,
                                         secure=os.environ.get("DAON_OBJECT_STORAGE_SECURE", "true").lower() == "true")
    except (OSError, ValueError):
        _LOGGER.warning("STUDIO_V2_OBJECT_STORAGE_UNAVAILABLE")
        return None


def _audit_store_from_env():  # type: ignore[no-untyped-def]
    """보안 감사 저장소(security_audit_events). API와 같은 DSN을 쓴다. 없으면 None."""
    dsn = os.environ.get("DAON_CLOUD_DATABASE_DSN", "").strip()
    if not dsn:
        return None
    from .audit import PostgresSecurityAuditStore
    return PostgresSecurityAuditStore(dsn)


def _registry(cloud_store) -> GeneratorRegistry:  # type: ignore[no-untyped-def]
    """Provider 키 파일이 있으면 실제 생성기, 없으면 스텁(시험용)."""
    key_file = os.environ.get("DAON_PROVIDER_CREDENTIAL_KEY_FILE", "").strip()
    if not key_file:
        _LOGGER.warning("STUDIO_V2_STUB_GENERATORS")
        return GeneratorRegistry.with_stubs()
    from pathlib import Path
    from .provider_credentials import ProviderCredentialCipher
    from .studio_generators import build_registry
    from .studio_source_reader import StudioSourceReader
    from .studio_text_generation import StudioModelCatalog, StudioTextGenerator
    from .user_provider_credentials import PostgresUserProviderCredentialService
    from .workspace_model_defaults import PostgresWorkspaceModelResolver
    cipher = ProviderCredentialCipher(Path(key_file).read_bytes(), encryption_key_version=1)
    resolver = PostgresWorkspaceModelResolver(cloud_store, cipher, PostgresUserProviderCredentialService(cloud_store, cipher))
    from .egress_policy import EgressPolicyService
    from .egress_policy_postgres import PostgresEgressPolicyRepository
    from .studio_egress import StudioEgressGate
    egress_policy = EgressPolicyService(PostgresEgressPolicyRepository(cloud_store))
    gate = StudioEgressGate(egress_policy)
    llm = StudioTextGenerator(resolver, StudioModelCatalog(cloud_store), egress_gate=gate)
    context_chars = int(os.environ.get("DAON_STUDIO_V2_CONTEXT_CHARS", "16000"))
    storage = _object_storage_from_env()
    reader = StudioSourceReader(cloud_store, object_storage=storage)
    original_reader = None
    if storage is not None:
        from .studio_original_reader import StudioOriginalReader
        original_reader = StudioOriginalReader(cloud_store, storage)
    registry = build_registry(reader, llm, context_chars=context_chars, original_reader=original_reader,
                              audit_store=_audit_store_from_env() if original_reader is not None else None)
    from .tts_engines import configured_from_env as tts_file_config
    from .tts_engine_service import TtsEngineService
    from .knowledge_connector_service import settings_from_env as _tts_env
    tts_engines = TtsEngineService(cloud_store, cipher, file_config=tts_file_config(), allow_private=_tts_env()["allow_private"])
    from .studio_audio import AudioOverviewGenerator
    registry.register(AudioOverviewGenerator(reader, llm, tts_engines.for_tenant, egress_gate=gate, context_chars=context_chars))
    from .studio_video import VideoOverviewGenerator, ffmpeg_path
    repository = PostgresStudioV2Repository(cloud_store)
    if ffmpeg_path() is not None:
        # 「슬라이드에서 만들기」: 같은 노트북의 완성된 v2 슬라이드(고정한 리비전의 본문·근거·소스)를 산출물 읽기와 같은 권한 경로로 읽는다.
        registry.register(VideoOverviewGenerator(reader, llm, tts_engines.for_tenant, egress_gate=gate, context_chars=context_chars,
                                                 slides_loader=repository.slides_for_video))
    # 삽화(디자인 3단계): API와 같은 조립 함수로 이미지 서비스·그림 설정 저장소를 만들어 슬라이드·동영상 생성기에 넘긴다.
    from .studio_image_wiring import build_studio_image
    image_service, image_settings = build_studio_image(cloud_store, resolver, egress_policy)
    registry.attach_images(image_service, image_settings)
    from .authoring.pipeline import AuthoringPipeline
    from .authoring.service import AuthoringGenerator
    from .authoring.templates import TemplateRegistry
    from .authoring.org_templates import OrgTemplateProvider, OrgTemplateStore
    from .knowledge_connector_service import KnowledgeConnectorService, settings_from_env
    from .knowledge_connector_egress import ConnectorEgressGate
    connectors = KnowledgeConnectorService(cloud_store, cipher, egress_gate=ConnectorEgressGate(EgressPolicyService(PostgresEgressPolicyRepository(cloud_store))), **settings_from_env())
    from .knowledge_scope_service import KnowledgeScopeService
    from .question_external_evidence import NotebookKnowledgeEvidence
    knowledge_evidence = None
    studio_knowledge = None
    if os.environ.get("DAON_NOTEBOOK_EXTERNAL_EVIDENCE_ENABLED", "false") == "true":
        knowledge_evidence = NotebookKnowledgeEvidence(KnowledgeScopeService(cloud_store, connectors, os.environ.get("DAON_SHARED_KNOWLEDGE_CONNECTOR_TENANT") or None), connectors)
        from .studio_knowledge import StudioKnowledge
        studio_knowledge = StudioKnowledge(llm, knowledge_evidence)
        registry.attach_knowledge(studio_knowledge)
    from .studio_chat_edit_runner import ChatEditRunner
    registry.attach_chat_editor(ChatEditRunner(llm, repository, reader=reader, knowledge=studio_knowledge))
    # 심층 조사(WO-N1 NB4-F2): 빠른 찾기와 같은 검색 함수·같은 지식 연결(ConnectorEgressGate)과 같은 모델 어댑터(StudioEgressGate)를 쓴다.
    from .source_discovery import DiscoverySearcher
    from .studio_research import ResearchGenerator
    shared_tenant = os.environ.get("DAON_SHARED_KNOWLEDGE_CONNECTOR_TENANT") or None
    registry.attach_research(ResearchGenerator(llm, DiscoverySearcher(connectors, shared_tenant), KnowledgeScopeService(cloud_store, connectors, shared_tenant)))
    from .notebook_overview import NotebookOverviewGenerator
    registry.attach_overview(NotebookOverviewGenerator(reader, llm, context_chars=context_chars))
    # 문서 템플릿(③-0): 원본 저장소가 있어야 학습 문서로 템플릿을 만들고 저장한다. 없으면 생성 때 고정 서식으로 둔다.
    document_templates = None
    if storage is not None:
        from .document_template_store import PostgresDocumentTemplateStore
        document_templates = PostgresDocumentTemplateStore(cloud_store, storage)
    # 계약서 법령 대조(S4-12): 사용자가 등록한 국가법령정보센터 연결을 쓴다.
    from .authoring.law_check import law_tools
    from .mcp_connections import McpConnectionService, PostgresMcpConnectionStore
    law_connections = McpConnectionService(PostgresMcpConnectionStore(cloud_store), cipher)
    registry.register(AuthoringGenerator(AuthoringPipeline(TemplateRegistry(org_provider=OrgTemplateProvider(OrgTemplateStore(cloud_store))), reader, llm, connectors, repository.latest_content,
                                                           context_chars=context_chars, evidence=knowledge_evidence, checkpoint=repository.authoring_merge,
                                                           templates=document_templates, original_reader=original_reader,
                                                           law=lambda context: law_tools(law_connections, context))))
    return registry


def main() -> None:
    settings = StudioV2WorkerSettings.from_env()
    if not settings.enabled:
        return
    stop = threading.Event()
    start_warm(stop)  # 장표 글자 예산(내장 틀 칸 크기)을 백그라운드에서 미리 잰다 — 작업 처리는 기다리지 않는다
    cloud_store = PostgresCloudStore(settings.database_dsn)
    queue = PostgresStudioV2Queue(cloud_store, user_concurrency=settings.user_concurrency,
                                  global_concurrency=settings.global_concurrency)
    repository = PostgresStudioV2Repository(cloud_store)
    registry = _registry(cloud_store)
    overview = None
    if registry.overview() is not None:
        from .notebook_overview import NotebookOverviewWorker
        overview = NotebookOverviewWorker(cloud_store, registry.overview(), worker_id=settings.worker_id,
                                          lease_seconds=settings.lease_seconds)
    worker = StudioV2Worker(queue, repository, registry, cloud_store,
                            worker_id=settings.worker_id, lease_seconds=settings.lease_seconds, overview=overview)
    signal.signal(signal.SIGTERM, lambda *_a: stop.set())
    signal.signal(signal.SIGINT, lambda *_a: stop.set())
    import psycopg
    identity = acquire_worker_identity(lambda: psycopg.connect(settings.database_dsn, autocommit=True, connect_timeout=5),
                                       settings.worker_id)
    try:
        worker.release_own_leases(exclusive=identity is not None)
        from .answer_comparison_worker import start as start_answer_comparison
        start_answer_comparison(cloud_store, worker_id=settings.worker_id, database_dsn=settings.database_dsn, shutdown=stop, exclusive=identity is not None)
        worker.run_forever(stop, poll_seconds=settings.poll_seconds)
    finally:
        if identity is not None:
            identity.close()
        cloud_store.close()


if __name__ == "__main__":
    main()
