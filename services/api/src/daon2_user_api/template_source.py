"""템플릿 파일 소스(.potx·.dotx, WO-N11 ③-0).

템플릿 파일은 글자 색인·질문 근거·문체 표본에 쓰지 않고 문서 템플릿으로만 쓴다. 처리 때 모델을 부르지 않고
(외부 전송 없음) 근거 0개의 '준비 완료' 결과를 만든다. 글자가 없어도 준비 실패(OFFICE_TEXT_NOT_FOUND)가 아니다.
"""

from __future__ import annotations

import hashlib

from .document_processing import DocumentProcessingContext, StoredSourceDocument
from .document_understanding_adapter import (
    DocumentUnderstandingError, DocumentUnderstandingResult, ParserValidation, SemanticUnderstanding,
)

POTX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.template"
DOTX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.template"
# 확장자 → (소스 형식, 콘텐츠 형식, 안전 검사 종류)
_TEMPLATES = {
    "potx": ("pptx_template", POTX_CONTENT_TYPE, "pptx"),
    "dotx": ("docx_template", DOTX_CONTENT_TYPE, "docx"),
}
TEMPLATE_SOURCE_FORMATS = frozenset(value[0] for value in _TEMPLATES.values())
TEMPLATE_SUFFIXES = tuple("." + suffix for suffix in _TEMPLATES)


def template_source_format(filename: str, content_type: str) -> str | None:
    """이름과 콘텐츠 형식이 모두 템플릿 파일이면 "pptx_template"·"docx_template", 아니면 None."""
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    entry = _TEMPLATES.get(suffix)
    return entry[0] if entry is not None and entry[1] == content_type else None


def is_template_filename(filename: object) -> bool:
    """이름만으로 템플릿 파일인지(질문·작성 표본에서 뺄 때 쓴다)."""
    return isinstance(filename, str) and filename.strip().lower().endswith(TEMPLATE_SUFFIXES)


def check_template_original(document: StoredSourceDocument) -> str:
    """저장된 원본이 안전한 템플릿 파일인지 다시 확인하고 소스 형식을 돌려준다."""
    from .office_package import check_template_package
    from .source_ingest import SourceRejected
    source_format = template_source_format(document.filename, document.content_type)
    if source_format is None:
        raise DocumentUnderstandingError("UNDERSTANDING_RESULT_MISMATCH", status=409)
    try:
        check_template_package(document.content, "pptx" if source_format == "pptx_template" else "docx")
    except SourceRejected:
        raise DocumentUnderstandingError("SOURCE_OBJECT_NOT_READY", status=409) from None
    return source_format


def template_only_result(document: StoredSourceDocument, context: DocumentProcessingContext,
                         source_format: str) -> DocumentUnderstandingResult:
    """모델 없이 만든 근거 0개 결과. 원본이 유일한 자료이고, 문서 템플릿을 쓸 때만 원본을 다시 읽는다."""
    return DocumentUnderstandingResult(
        document.source_id, document.source_version_id, "ready",
        ("vision_llm_understanding", "parser_ocr_validation", "evidence_reconciliation"),
        SemanticUnderstanding(document.filename, "", ()),
        ParserValidation("", "", "", (), role="validation_only"),
        {"source_format": source_format, "source_digest": hashlib.sha256(document.content).hexdigest(),
         "template_only": "true", "parser_role": "validation_only", "prompt_version": "template-source-v1",
         "policy_version": context.policy_version, "trace_id": context.trace_id, "reconciliation": "matched"},
    )


def is_template_result(result: DocumentUnderstandingResult) -> bool:
    return result.lineage.get("source_format") in TEMPLATE_SOURCE_FORMATS


def validate_template_shape(result: DocumentUnderstandingResult) -> None:
    """근거·글자가 하나도 없는 결과만 받는다."""
    parser = result.parser
    if (result.status != "ready" or result.conflict is not None or result.semantic.key_facts or result.semantic.summary
            or parser.text or parser.markdown or parser.html or parser.pages or parser.page_texts or parser.regions
            or parser.cell_evidence or parser.block_evidence or parser.slide_evidence or parser.audio_evidence
            or parser.role != "validation_only" or result.lineage.get("template_only") != "true"
            or result.lineage.get("reconciliation") != "matched"):
        raise DocumentUnderstandingError("UNDERSTANDING_RESULT_MISMATCH", status=409)


def validate_template_result(result: DocumentUnderstandingResult, original: StoredSourceDocument) -> None:
    """템플릿 결과는 묶인 원본이 실제 템플릿 파일이고 내용 digest가 같을 때만 받는다."""
    validate_template_shape(result)
    if (original.source_version_id != result.source_version_id
            or result.lineage.get("source_digest") != hashlib.sha256(original.content).hexdigest()
            or template_source_format(original.filename, original.content_type) != result.lineage.get("source_format")):
        raise DocumentUnderstandingError("UNDERSTANDING_RESULT_MISMATCH", status=409)
