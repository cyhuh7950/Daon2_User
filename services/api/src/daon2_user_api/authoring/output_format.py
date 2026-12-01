"""출력 형식 하나 정하기(WO-N11 ① §5.1). 순수 함수.

순서: ① 확인 단계에서 사용자가 고른 형식 ①-1 노트북 문서 템플릿(`document_template`) 형식
② 학습 문서가 모두 PPTX/DOCX면 그 형식 ③ 섞이면 묻는다 ④ PDF뿐이면 묻는다 ⑤ 없으면 템플릿 기본값.
PPTX·DOCX가 하나라도 있으면 PDF는 판단에서 뺀다(PDF는 내보낸 사본이라 원본 형식이 우선).
"""

from __future__ import annotations

import copy
from typing import Any, Mapping, Sequence

from .templates import AuthoringTemplate

FORMAT_QUESTIONS = {"mixed": "학습 문서에 PPTX와 DOCX가 함께 있습니다. 어떤 형식으로 만들까요?", "pdf_only": "학습 문서가 PDF뿐입니다. 어떤 형식으로 만들까요?"}
MAX_REFERENCE_FILES = 15
_REFERENCE_FORMATS = {"pptx": "pptx", "docx": "docx", "pdf": "pdf"}
# 노트북 문서 템플릿 확장자 → 출력 형식. 템플릿 파일(.potx·.dotx, ③-0)은 같은 형식의 문서를 만든다.
TEMPLATE_FORMATS = {"pptx": "pptx", "docx": "docx", "potx": "pptx", "dotx": "docx"}


def extension(filename: str | None) -> str | None:
    """소문자 확장자. 이름이 없거나 확장자가 없으면 None."""
    if not isinstance(filename, str) or "." not in filename.strip(". "):
        return None
    return filename.rsplit(".", 1)[1].strip().lower() or None


def reference_files(versions: Sequence[str], filenames: Mapping[str, str]) -> list[dict[str, str]]:
    """사용자가 고른 순서대로 판단에 쓰는 학습 문서. pptx·docx·pdf 밖이나 이름 모름은 뺀다."""
    files = []
    for version in versions:
        fmt = _REFERENCE_FORMATS.get(extension(filenames.get(version)) or "")
        if fmt:
            files.append({"source_version_id": version, "format": fmt})
    return files


def template_file(version: str | None, filenames: Mapping[str, str]) -> dict[str, str] | None:
    """노트북 문서 템플릿의 형식. 고르지 않았으면 None, 이름이 .pptx·.potx·.docx·.dotx가 아니면 ValueError."""
    if version is None:
        return None
    fmt = TEMPLATE_FORMATS.get(extension(filenames.get(version)) or "")
    if fmt is None:
        raise ValueError(version)
    return {"source_version_id": version, "format": fmt}


def decide(template_default: Sequence[str], files: Sequence[Mapping[str, Any]], template_file: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if template_file:
        return {"reason": "document_template", "needs_choice": False, "chosen": False}
    formats = {item["format"] for item in files}
    office = formats & {"pptx", "docx"}
    if len(office) == 1:
        return {"reason": next(iter(office)), "needs_choice": False, "chosen": False}
    if office:
        return {"reason": "mixed", "needs_choice": True, "chosen": False}
    if "pdf" in formats:
        return {"reason": "pdf_only", "needs_choice": True, "chosen": False}
    return {"reason": "template", "needs_choice": False, "chosen": False}


def style_source(files: Sequence[Mapping[str, Any]], fmt: str) -> str | None:
    """정한 형식과 같은 학습 문서 중 사용자가 고른 순서의 첫 번째."""
    return next((item["source_version_id"] for item in files if item["format"] == fmt), None)


def _template_source(template_file: Mapping[str, Any] | None, fmt: str) -> str | None:
    return template_file["source_version_id"] if template_file and template_file["format"] == fmt else None


def apply_decision(session: Mapping[str, Any], template: AuthoringTemplate, files: Sequence[Mapping[str, Any]],
                   template_file: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """세션에 형식 결정을 넣은 복사본. 사용자가 이미 고른 세션은 형식을 유지하고 틀 학습 문서만 다시 계산한다."""
    updated = copy.deepcopy(dict(session))
    files = [dict(item) for item in files][:MAX_REFERENCE_FILES]
    previous = session.get("format_decision")
    if isinstance(previous, Mapping) and previous.get("chosen"):
        decision = dict(previous)
        fmt = updated["output_formats"][0]
    else:
        decision = decide(template.output["default"], files, template_file)
        if decision["reason"] == "document_template":
            fmt = template_file["format"]  # type: ignore[index]
        elif decision["reason"] in ("pptx", "docx"):
            fmt = decision["reason"]
        else:  # 묻는 경우와 학습 문서가 없는 경우는 템플릿 기본값을 둔다.
            fmt = list(template.output["default"])[0]
        updated["output_formats"] = [fmt]
    asking = decision["needs_choice"] and not decision["chosen"]
    updated.update({"format_decision": decision, "reference_files": files, "template_file": dict(template_file) if template_file else None,
                    "style_source_version_id": None if asking else style_source(files, fmt),
                    "template_source_version_id": _template_source(template_file, fmt)})
    return updated


def choose(session: Mapping[str, Any], fmt: str, style_source_version_id: str | None = None) -> dict[str, Any]:
    """확인 단계에서 사용자가 고른 형식을 반영한 필드. 틀 학습 문서는 보낸 값(같은 형식이어야 함) 또는 첫 번째."""
    files = session.get("reference_files") or []
    if style_source_version_id is not None and not any(item["source_version_id"] == style_source_version_id and item["format"] == fmt for item in files):
        raise ValueError(style_source_version_id)
    fields: dict[str, Any] = {"output_formats": [fmt]}
    if isinstance(session.get("format_decision"), Mapping):
        fields.update({"format_decision": {**session["format_decision"], "chosen": True},
                       "style_source_version_id": style_source_version_id or style_source(files, fmt),
                       "template_source_version_id": _template_source(session.get("template_file"), fmt)})
    return fields


def question(session: Mapping[str, Any]) -> str | None:
    decision = session.get("format_decision")
    if not isinstance(decision, Mapping) or not decision.get("needs_choice") or decision.get("chosen"):
        return None
    return FORMAT_QUESTIONS.get(decision.get("reason"))
