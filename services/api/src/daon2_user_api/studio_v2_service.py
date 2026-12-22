"""Studio v2 서비스: 저장소 + 내보내기 + 근거 콘텐츠(+후속: 질문 답변 메모 변환)."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field

from .question_answering_postgres import PostgresQuestionAnsweringRepository, QuestionContext, QuestionRepositoryError
from .studio_v2_export import StudioV2Export, export_asset, export_v2, render_markdown, safe_stem
from .studio_v2_postgres import PostgresStudioV2Repository
from .studio_v2_types import STUDIO_V2_TYPES
from .studio_workspace import StudioContext, StudioError

_MAX_EXCERPT_CHARS = 32_768


@dataclass(frozen=True, slots=True)
class EvidenceContent:
    body: bytes
    media_type: str
    headers: dict[str, str] = field(default_factory=dict)


_MEDIA_KINDS = {"audio_overview": "mp3", "video_overview": "mp4"}
# 「메모로 저장」 대상: 내보내기 마크다운(to_elements)으로 바꿀 수 있는 글 산출물. 화면 studio-panel-model.js의 MEMO_COPY_TYPES와 같다.
MEMO_COPY_TYPES = frozenset({"report", "data_table", "flashcards", "quiz", "slides", "authored_document"})
MEMO_MAX_BYTES = 200_000
TABLE_PROFILE_SECONDS = 60.0
TABLE_PROFILE_WAIT_SECONDS = 5.0
# API 프로세스에서 표 정보 읽기는 한 번에 하나만(큰 표가 동시에 메모리에 올라오지 않게). 오래 기다리지 않고 503으로 돌려준다.
_TABLE_PROFILE_SLOTS = threading.BoundedSemaphore(1)
_SHEET_RECOVERABLE = frozenset({"TABLE_TOO_LARGE", "TABLE_HEADER_INVALID", "TABLE_SHEET_NOT_FOUND", "TABLE_FORMAT_UNSUPPORTED",
                                "TABLE_ENCODING_UNSUPPORTED", "TABLE_TIMEOUT"})


def table_profile_from_original(content: bytes, file_name: str, source_format: str, sheet: str | None, header_row: int,
                                *, seconds: float = TABLE_PROFILE_SECONDS) -> dict[str, object]:
    """데이터 집계 화면의 표 정보: 시트 이름·열 이름과 종류·행 수만. 셀 값은 넣지 않는다(WO-N9)."""
    from .table_reader import TableLimits, TableReadError, list_sheets, profile, read_table
    deadline = time.monotonic() + seconds
    try:
        sheets = list_sheets(content, deadline=deadline) if source_format == "xlsx" else []
    except TableReadError as error:
        raise StudioError(error.code, 422) from None  # 시트 목록조차 못 읽으면 오류 응답
    try:
        table = read_table(content, file_name=file_name, source_format=source_format, sheet=sheet, header_row=header_row,
                           limits=TableLimits(), deadline=deadline)
    except TableReadError as error:
        # 검토 Ruling: 시트 목록은 읽었는데 고른 시트를 표로 못 읽으면, 다른 시트를 고를 수 있게 목록과 코드를 200으로 돌려준다.
        if sheets and error.code in _SHEET_RECOVERABLE:
            return {"sheets": sheets, "columns": [], "row_count": 0, "error_code": error.code}
        raise StudioError(error.code, 422) from None
    info = profile(table)
    return {"sheets": sheets, "columns": info["columns"], "row_count": info["row_count"]}


class StudioV2Service(PostgresStudioV2Repository):
    def __init__(self, cloud_store, *, object_storage=None, clock=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(cloud_store, clock=clock, object_storage=object_storage)
        self._knowledge_status = None
        self._knowledge_stale: dict[tuple[str, str, str], bool] = {}

    def set_knowledge_status(self, checker) -> None:  # type: ignore[no-untyped-def]
        """checker(context, external_ref) -> True(지식 버전이 바뀜)/False(최신)/None(확인 불가). MCP Connector 연동 시 runtime이 설정한다."""
        self._knowledge_status = checker

    def knowledge_changed(self, context: StudioContext, output_id: str, revision: int | None = None) -> bool:
        """저장된 MCP 근거 스냅샷의 문서 버전이 지식 서버에서 바뀌었는지 확인한다(확인 불가는 stale로 보지 않는다)."""
        if self._knowledge_status is None:
            return False
        cache_key = (context.tenant_id, context.workspace_id, output_id)
        with self._cloud_store._transaction(self._cloud(context, "studio.v2.read")) as connection:
            head = self._owned_output(connection, context, output_id)
            number = int(head[8]) if revision is None else revision
            rows = connection.execute(
                "SELECT DISTINCT external_ref FROM studio_v2_evidence WHERE tenant_id=%s AND workspace_id=%s AND output_id=%s AND revision_no=%s "
                "AND left(origin,4)='mcp_' AND external_ref IS NOT NULL LIMIT 10",
                (context.tenant_id, context.workspace_id, output_id, number)).fetchall()
        seen: set[tuple[object, ...]] = set()
        for (ref,) in rows:
            key = (ref.get("connector_id"), ref.get("document_id"), ref.get("version_id"))
            if key in seen or not ref.get("document_id") or not ref.get("version_id"):
                continue
            seen.add(key)
            try:
                if self._knowledge_status(context, ref) is True:
                    self._knowledge_stale[cache_key] = True
                    return True
            except Exception:  # noqa: BLE001 — 지식 서버 장애가 산출물 조회를 막으면 안 된다
                continue
        self._knowledge_stale.pop(cache_key, None)
        return False

    def apply_knowledge_stale(self, context: StudioContext, items: list[dict[str, object]]) -> None:
        """상세 조회에서 확인된 지식 변경(stale)을 목록 카드에도 반영한다(목록 조회 때마다 지식 서버를 부르지 않는다)."""
        for item in items:
            if self._knowledge_stale.get((context.tenant_id, context.workspace_id, str(item.get("output_id")))):
                item["stale"] = True

    def export(self, context: StudioContext, output_id: str, format_name: str, revision: int | None, include_sources: bool = True) -> StudioV2Export:
        output = self.get_output(context, output_id, revision)
        spec = STUDIO_V2_TYPES[str(output["type_id"])]
        if format_name not in spec.export_formats:
            raise StudioError("EXPORT_FORMAT_UNSUPPORTED", 400)
        content = (output.get("revision") or {}).get("content") or {}
        if str(output["type_id"]) == "authored_document":
            # 작성 문서는 세션이 정한 형식(output_formats)만 받는다. 형식 정보가 없는 예전 문서는 템플릿 선택지(output_choices)를 따른다.
            chosen = content.get("output_formats")
            if not (isinstance(chosen, list) and chosen):
                chosen = content.get("output_choices")
            if isinstance(chosen, list) and chosen and format_name not in chosen:
                raise StudioError("EXPORT_FORMAT_UNSUPPORTED", 400)
        if output.get("revision") is None:
            raise StudioError("STUDIO_VERSION_CONFLICT", 409)
        body = content.get("body")
        if isinstance(body, dict) and body.get("outline_review"):
            # N1-B10: 구성 검토 중에는 본문이 없다. 빈 파일 생성 오류(500) 대신 확정 뒤 받으라고 알린다.
            raise StudioError("OUTLINE_REVIEW_PENDING", 409)
        type_id = str(output["type_id"])
        if type_id in _MEDIA_KINDS:
            stem = safe_stem(str(output.get("title", "")))
            if type_id == "video_overview" and format_name == "vtt":
                from .studio_video import render_vtt
                return export_asset(stem, "vtt", render_vtt(content.get("body") or {}))
            asset = self.get_asset(context, output_id, format_name)
            return export_asset(stem, format_name, asset["content"])  # type: ignore[arg-type]
        if type_id == "slides" and format_name == "pptx" and isinstance(body, dict):
            # 편집형 슬라이드: 그 리비전의 삽화 그림 묶음을 읽어 장 사양에 채워 그린다(생성 때와 같은 그림).
            from .studio_illustrations import illustrations_for
            blob = self.illustration_bundle(context, output_id, int(output["revision"]["revision_no"]))  # type: ignore[index]
            if blob:
                output = {**output, "illustrations": illustrations_for(blob, body.get("slides") or [])}
        template_bytes = None
        template_info = None
        sheet_bytes = None
        document = content.get("document") if isinstance(content.get("document"), dict) else {}
        choice = content.get("template_choice")
        if type_id == "authored_document" and format_name == "pptx" and document.get("slides"):
            if document.get("sheet_deck"):
                sheet_bytes = self._authored_template(context, content, sheets=True)
            else:
                loaded = self._authored_template(context, content)
                template_bytes = loaded.content if loaded is not None else None
        elif type_id == "authored_document" and format_name == "docx" and document.get("docx_render") == 1 \
                and isinstance(choice, dict) and choice.get("format") == "docx":
            # 작성 단계(_compose_docx)와 같은 틀·틀 정보로 다시 그린다. 읽지 못하면 고정 서식 + 안내.
            loaded = self._authored_template(context, content)
            if loaded is not None:
                template_bytes, template_info = loaded.content, loaded.info
        return export_v2(format_name, output, include_sources=include_sources, template_bytes=template_bytes,
                         template_info=template_info, **({"sheet_bytes": sheet_bytes} if sheet_bytes is not None else {}))

    def _authored_template(self, context: StudioContext, content: dict[str, object], *, sheets: bool = False):  # type: ignore[no-untyped-def]
        """작성 때 정한 PPTX·DOCX 틀을 읽기 권한(VIEW)으로 다시 읽는다(TemplateResult). 읽기 실패는 None(고정 테마·서식).
        sheets면 제안서 장표로 쓴 템플릿 원본(bytes)."""
        from .authoring import pptx_template_source
        from .authorization import Action
        from .document_template_store import PostgresDocumentTemplateStore
        from .studio_original_reader import StudioOriginalReader
        store = PostgresDocumentTemplateStore(self._cloud_store, self._object_storage) if self._object_storage is not None else None
        reader = StudioOriginalReader(self._cloud_store, self._object_storage) if self._object_storage is not None else None
        if sheets:
            return pptx_template_source.load_sheets(context, content.get("template_choice"), store=store, reader=reader, action=Action.VIEW)
        return pptx_template_source.load_template(context, content.get("template_choice"), store=store, reader=reader, action=Action.VIEW)

    def table_profile(self, context: StudioContext, source_version_id: str, sheet: str | None, header_row: int) -> dict[str, object]:
        """노트북에 연결된 XLSX·CSV 원본의 표 정보(값 없음). 읽기 권한(VIEW)으로 같은 노트북 범위 검사를 한다."""
        if self._object_storage is None:
            raise StudioError("STUDIO_SERVICE_UNAVAILABLE", 503)
        from .authorization import Action
        from .studio_original_reader import StudioOriginalReader
        if not _TABLE_PROFILE_SLOTS.acquire(timeout=TABLE_PROFILE_WAIT_SECONDS):
            raise StudioError("STUDIO_SERVICE_UNAVAILABLE", 503)
        try:
            content, file_name, source_format, _ = StudioOriginalReader(self._cloud_store, self._object_storage).read(
                context, source_version_id, action=Action.VIEW)
            return table_profile_from_original(content, file_name, source_format, sheet, header_row)
        finally:
            _TABLE_PROFILE_SLOTS.release()

    def get_media(self, context: StudioContext, output_id: str, type_id: str) -> dict[str, object]:
        """오디오·동영상 개요의 재생용 자산(mp3·mp4). 완료된 해당 유형 산출물만."""
        output = self.get_output(context, output_id, None)
        if str(output["type_id"]) != type_id or output.get("status") != "completed":
            raise StudioError("RESOURCE_UNAVAILABLE", 404)
        return self.get_asset(context, output_id, _MEDIA_KINDS[type_id])

    def get_slides_preview(self, context: StudioContext, output_id: str) -> dict[str, object]:
        """v2 슬라이드의 화면 그림(장별 PNG를 세로로 이은 것). 현재 리비전 그림만(디자인 1단계 작업 5)."""
        output = self.get_output(context, output_id, None)
        if str(output["type_id"]) != "slides" or output.get("status") != "completed":
            raise StudioError("RESOURCE_UNAVAILABLE", 404)
        return self.get_asset(context, output_id, "png")

    def _view_body(self, context: StudioContext, output_id: str, type_id: str) -> tuple[dict[str, object], dict[str, object]]:
        output = self.get_output(context, output_id, None)
        body = ((output.get("revision") or {}).get("content") or {}).get("body")  # type: ignore[union-attr]
        if str(output["type_id"]) != type_id or output.get("status") != "completed" or not isinstance(body, dict):
            raise StudioError("RESOURCE_UNAVAILABLE", 404)
        return output, body

    def get_infographic_image(self, context: StudioContext, output_id: str) -> dict[str, object]:
        """인포그래픽의 화면 그림(PNG). 보기이므로 내보내기 추가 인증을 받지 않는다(slides-preview와 같음)."""
        output, _ = self._view_body(context, output_id, "infographic")
        rendered = export_v2("png", output)
        return {"content": rendered.content, "sha256": rendered.sha256}

    def get_video_captions(self, context: StudioContext, output_id: str) -> dict[str, object]:
        """동영상 재생기가 쓰는 자막(WebVTT). 영상 재생과 같은 보기 권한만 본다."""
        from .studio_video import render_vtt
        _, body = self._view_body(context, output_id, "video_overview")
        rendered = export_asset("captions", "vtt", render_vtt(body))
        return {"content": rendered.content, "sha256": rendered.sha256}

    def get_audio(self, context: StudioContext, output_id: str) -> dict[str, object]:
        return self.get_media(context, output_id, "audio_overview")

    def get_video(self, context: StudioContext, output_id: str) -> dict[str, object]:
        return self.get_media(context, output_id, "video_overview")

    def create_memo_from_run_result(self, context: StudioContext, run_result_id: str, title: str | None, idempotency_key: str):
        """채팅 답변(run_results)과 인용(citations)을 메모로 변환한다. 같은 노트북의 대화에서 만든 답변만 허용한다."""
        notebook_id = self._require_notebook(context)
        with self._cloud_store._transaction(self._cloud(context, "studio.v2.read")) as connection:
            head = connection.execute(
                "SELECT rr.canonical_json->>'answer',COALESCE((rr.canonical_json->>'insufficient')::boolean,false) "
                "FROM run_results rr JOIN runs r ON r.tenant_id=rr.tenant_id AND r.workspace_id=rr.workspace_id AND r.record_id=rr.run_id "
                "JOIN notebook_bindings nb ON nb.tenant_id=r.tenant_id AND nb.workspace_id=r.workspace_id "
                "AND nb.binding_kind='conversation_thread' AND nb.record_id=r.conversation_id "
                "WHERE rr.tenant_id=%s AND rr.workspace_id=%s AND rr.record_id=%s AND nb.notebook_id=%s",
                (context.tenant_id, context.workspace_id, run_result_id, notebook_id)).fetchone()
            if head is None or not head[0]:
                raise StudioError("RESOURCE_UNAVAILABLE", 404)
            if head[1]:
                raise StudioError("STUDIO_INPUT_INVALID", 400)
            rows = connection.execute(
                "SELECT c.source_version_id,c.evidence_span_id,c.canonical_json->'locator',c.canonical_json->>'page' FROM citations c "
                "WHERE c.tenant_id=%s AND c.workspace_id=%s AND c.run_result_id=%s ORDER BY c.record_id",
                (context.tenant_id, context.workspace_id, run_result_id)).fetchall()
        refs = []
        for index, (version, span, locator, page) in enumerate(rows, 1):
            loc = locator if isinstance(locator, dict) else {"kind": "page", "value": page}
            refs.append({"ref_id": f"S{index}", "source_version_id": version, "evidence_span_id": span,
                         "locator_kind": loc.get("kind"), "locator_value": str(loc.get("value")), "origin": "notebook_source"})
        suffix = ("\n\n" + " ".join(f"[{r['ref_id']}]" for r in refs)) if refs else ""
        markdown = str(head[0]) + suffix
        return self.create_memo(context, title, markdown, idempotency_key, refs=refs)

    def create_memo_from_output(self, context: StudioContext, output_id: str, title: str | None, idempotency_key: str):
        """카드 메뉴 「메모로 저장」(S1-13): 글로 바꿀 수 있는 완성 산출물을 내보내기(md)와 같은 마크다운으로 메모에 복사한다.
        근거는 각주 글자로만 옮긴다(메모의 근거 연결은 만들지 않는다)."""
        self._require_notebook(context)
        output = self.get_output(context, output_id)
        if str(output.get("type_id")) not in MEMO_COPY_TYPES or output.get("status") != "completed" or output.get("revision") is None:
            raise StudioError("STUDIO_INPUT_INVALID", 400)
        body = ((output.get("revision") or {}).get("content") or {}).get("body")
        if isinstance(body, dict) and body.get("outline_review"):
            raise StudioError("OUTLINE_REVIEW_PENDING", 409)
        name = (title or "").strip() or str(output.get("title") or "").strip()[:160] or None
        markdown = render_markdown(output)
        if len(markdown.encode("utf-8")) > MEMO_MAX_BYTES:
            # 메모 한도(create_memo와 같은 200,000바이트)를 넘으면 「입력 확인」 대신 너무 길다고 알린다.
            raise StudioError("MEMO_TOO_LARGE", 413)
        return self.create_memo(context, name, markdown, idempotency_key)

    def evidence_content(self, context: StudioContext, output_id: str, ref_id: str, revision: int | None) -> EvidenceContent:
        """근거 보기용 원문. PDF는 원본 PDF(+쪽), 그 밖의 형식은 근거 구간 텍스트(JSON)."""
        with self._cloud_store._transaction(self._cloud(context, "studio.v2.read")) as connection:
            head = self._owned_output(connection, context, output_id)
            number = int(head[8]) if revision is None else revision
            ref = connection.execute(
                "SELECT source_version_id,evidence_span_id,locator_kind,locator_value,origin,external_ref "
                "FROM studio_v2_evidence WHERE tenant_id=%s AND workspace_id=%s AND output_id=%s AND revision_no=%s AND ref_id=%s",
                (context.tenant_id, context.workspace_id, output_id, number, ref_id)).fetchone()
            if ref is None:
                raise StudioError("RESOURCE_UNAVAILABLE", 404)
            if ref[4] != "notebook_source":
                # MCP 근거는 생성 당시 저장한 불변 스냅샷을 그대로 돌려준다.
                body = json.dumps({"origin": ref[4], "snapshot": ref[5]}, ensure_ascii=False).encode("utf-8")
                return EvidenceContent(body, "application/json", {"x-citation-locator-kind": str(ref[2] or "")})
            source_version_id, span_id, kind, value = str(ref[0]), ref[1], ref[2], ref[3]
            row = connection.execute(
                "SELECT sv.source_id,COALESCE(sv.canonical_json->>'filename',s.canonical_json->>'filename',sv.record_id),"
                "es.canonical_json FROM source_versions sv JOIN sources s ON s.tenant_id=sv.tenant_id AND s.workspace_id=sv.workspace_id "
                "AND s.record_id=sv.source_id LEFT JOIN evidence_spans es ON es.tenant_id=sv.tenant_id AND es.workspace_id=sv.workspace_id "
                "AND es.record_id=%s AND es.source_version_id=sv.record_id "
                "WHERE sv.tenant_id=%s AND sv.workspace_id=%s AND sv.record_id=%s "
                "AND NOT EXISTS(SELECT 1 FROM deletion_requests d WHERE d.tenant_id=sv.tenant_id AND d.workspace_id=sv.workspace_id "
                "AND d.source_id=sv.source_id AND d.source_active=false) "
                "AND NOT EXISTS(SELECT 1 FROM notebook_source_unbindings u WHERE u.tenant_id=sv.tenant_id AND u.workspace_id=sv.workspace_id "
                "AND u.notebook_id=%s AND u.source_version_id=sv.record_id) "
                "AND NOT EXISTS(SELECT 1 FROM identity_auth_source_access a WHERE a.tenant_id=sv.tenant_id AND a.workspace_id=sv.workspace_id "
                "AND a.source_version_id=sv.record_id AND a.user_id=%s AND a.allowed=0)",
                (span_id, context.tenant_id, context.workspace_id, source_version_id, context.notebook_id, context.actor_id)).fetchone()
        if row is None:
            raise StudioError("RESOURCE_UNAVAILABLE", 404)
        source_id, filename, evidence = str(row[0]), str(row[1]), row[2] if isinstance(row[2], dict) else {}
        headers = {"x-citation-locator-kind": str(kind or "")}
        if kind == "page" and self._object_storage is not None and str(value or "").isdigit():
            try:
                pdf = PostgresQuestionAnsweringRepository(self._cloud_store, self._object_storage).read_current_pdf(
                    QuestionContext(context.tenant_id, context.workspace_id, context.actor_id, context.trace_id,
                                    context.policy_version, context.notebook_id), source_id, source_version_id)
                headers["x-citation-page"] = str(value)
                return EvidenceContent(pdf.content, "application/pdf", headers)
            except QuestionRepositoryError:
                pass  # PDF가 아니거나 읽을 수 없으면 구간 텍스트로 대체한다.
        text = str(evidence.get("text", ""))[:_MAX_EXCERPT_CHARS]
        if not text and kind and value is not None:
            # 근거 구간(span)이 없는 로케이터는 본문에서 다시 찾는다(생성기가 만든 쪽·섹션 근거).
            from .studio_source_reader import StudioSourceReader
            found = StudioSourceReader(self._cloud_store, object_storage=self._object_storage).read_section(context, source_version_id, str(kind), str(value))
            if found is not None:
                filename, text = found[0], found[1][:_MAX_EXCERPT_CHARS]
        body = json.dumps({"filename": filename, "locator": {"kind": kind, "value": value}, "page": evidence.get("page"),
                           "text": text}, ensure_ascii=False).encode("utf-8")
        if value is not None and kind == "page":
            headers["x-citation-page"] = str(value)
        return EvidenceContent(body, "application/json", headers)
