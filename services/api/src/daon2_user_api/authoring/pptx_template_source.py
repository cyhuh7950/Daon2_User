"""작성 때 쓸 PPTX·DOCX 템플릿 불러오기(WO-N11 ③ 작업 7·④ 작업 2, 설계 §5.1a·§5.3-B·§5.4).

`choice.format`이 `pptx`·`docx`이면 같은 방식으로 읽고 `make_template(bytes, fmt)`로 다시 정리한다. DOCX는 본문이 패턴 블록뿐인
템플릿이라 학습 문서에서 계산한 `heading_format`도 저장된 정보에서 이어받는다.

`template_choice`(template_choice.prepare가 확정한 값)의 템플릿 파일을 읽어, 돌려주기 전에 `make_template`으로 다시
정리한다(§5.1a 쓸 때마다 지우기: 제공 템플릿에도 옛 글자가 남아 있을 수 있다). 패턴 슬라이드 표지가 있는 슬라이드는
다시 분류하지 않으므로 이미 만든 템플릿을 다시 정리해도 패턴이 유지된다.

- `org`·`saved`: 템플릿 저장소 `read_bytes(tenant, workspace, template_id)`. 다시 정리하면 패턴 빈도(`count`)가 템플릿 자신의
  패턴 슬라이드 수가 되므로, 저장된 정보(`store.get(...).info["patterns"]`)에 같은 유형이 있으면 그 빈도를 쓴다.
  저장 템플릿은 이미 정리된 파일이라 다시 정리하면 지운 문구가 0이므로, 저장된 정보의 `removed_texts`(앞, 중복 제거)·
  `removed_pictures`·`kept_small_pictures`(큰 값)를 다시 정리한 정보에 합친다(점검 탭 "틀에서 지운 문구"·옛 글자 점검).
- `notebook`: 원본 리더 `read_named(context, source_version_id, "pptx", action=GENERATE)`.
- `none`·형식이 다름·저장소 없음·어떤 실패든 None(고정 Daon2 테마로 그린다, §5.3-G). 취소는 그대로 올린다.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any, Mapping

from ..studio_v2_generation import StudioCancelled
from .template_maker import TemplateResult, _fit_info, make_template

_LOGGER = logging.getLogger(__name__)


def _stored_info(context: Any, store: Any, template_id: str) -> Mapping[str, Any]:
    try:
        stored = store.get(context.tenant_id, context.workspace_id, template_id)
    except Exception:  # noqa: BLE001 — 저장 정보는 참고값이라 못 읽어도 템플릿은 쓴다
        return {}
    info = getattr(stored, "info", None)
    return info if isinstance(info, Mapping) else {}


def _stored_counts(info: Mapping[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for pattern in info.get("patterns") or []:
        if isinstance(pattern, Mapping) and isinstance(pattern.get("type"), str) and isinstance(pattern.get("count"), int):
            counts[pattern["type"]] = max(counts.get(pattern["type"], 0), pattern["count"])
    return counts


def _merge_cleanup(info: dict[str, Any], stored: Mapping[str, Any]) -> None:
    """저장 정보의 정리 결과를 다시 정리한 정보에 합친다. 문구는 저장된 것 먼저(중복 제거). 그림 수는 큰 값: 저장 템플릿은
    이미 정리된 파일이라 다시 세면 0이고, 조직 템플릿은 원본 파일을 저장해 다시 정리하면 같은 그림을 또 세기 때문이다."""
    def count(value: Any) -> int:
        return value if isinstance(value, int) and value > 0 else 0
    texts = [text for text in [*(stored.get("removed_texts") or []), *(info.get("removed_texts") or [])]
             if isinstance(text, str)]
    info["removed_texts"] = list(dict.fromkeys(texts))
    info["removed_pictures"] = max(count(info.get("removed_pictures")), count(stored.get("removed_pictures")))
    info["kept_small_pictures"] = max(count(info.get("kept_small_pictures")), count(stored.get("kept_small_pictures")))
    _merge_style_usage(info, stored)
    if "heading_format" not in info and isinstance(stored.get("heading_format"), Mapping):
        info["heading_format"] = dict(stored["heading_format"])  # DOCX: 본문이 비어 다시 계산할 수 없는 직접 서식 제목


def _merge_style_usage(info: dict[str, Any], stored: Mapping[str, Any]) -> None:
    """DOCX: 저장 정보 `styles`의 사용 수(학습 문서에서 센 값)를 이어받는다. 다시 정리한 템플릿은 본문이 비어 0이 되기 때문."""
    old = [item for item in stored.get("styles") or [] if isinstance(item, Mapping) and isinstance(item.get("style_id"), str)]
    if not old:
        return
    styles = [dict(item) for item in info.get("styles") or [] if isinstance(item, Mapping)]
    by_id = {item.get("style_id"): item for item in styles}
    for item in old:
        used = item.get("used") if isinstance(item.get("used"), int) else 0
        current = by_id.get(item["style_id"])
        if current is None:
            current = {"style_id": item["style_id"], "name": item.get("name") or item["style_id"], "used": 0}
            styles.append(current)
            by_id[item["style_id"]] = current
        current["used"] = max(current.get("used") if isinstance(current.get("used"), int) else 0, used)
    styles.sort(key=lambda item: -(item.get("used") or 0))  # 쓰인 것이 앞(크기를 줄일 때 뒤부터 뺀다)
    info["styles"] = styles
    _fit_info(info)


TEMPLATE_MISSING_NOTE = "선택한 문서 템플릿을 찾지 못해 기본 서식으로 만들었습니다."
_TEMPLATE_ORIGINS = ("org", "saved", "notebook")
_FORMATS = ("pptx", "docx")


def points_to_template(choice: Mapping[str, Any] | None) -> bool:
    """template_choice가 PPTX·DOCX 틀(조직·저장·노트북)을 가리키는가(고정 서식 'none'이 아님)."""
    return isinstance(choice, Mapping) and choice.get("format") in _FORMATS and choice.get("origin") in _TEMPLATE_ORIGINS


def load_template(context: Any, choice: Mapping[str, Any] | None, *, store: Any, reader: Any, action: Any = None) -> TemplateResult | None:
    if not isinstance(choice, Mapping) or choice.get("format") not in _FORMATS:
        return None
    fmt = str(choice["format"])
    origin = choice.get("origin")
    stored: Mapping[str, Any] = {}
    try:
        if origin in ("org", "saved"):
            template_id = choice.get("template_id")
            if store is None or not isinstance(template_id, str) or not template_id:
                return None
            content = store.read_bytes(context.tenant_id, context.workspace_id, template_id)
            stored = _stored_info(context, store, template_id)
        elif origin == "notebook":
            version = choice.get("source_version_id")
            if reader is None or not isinstance(version, str) or not version:
                return None
            from ..authorization import Action

            content = reader.read_named(context, version, fmt, action=action or Action.GENERATE)[0]
        else:
            return None
        result = make_template(content, fmt)
    except StudioCancelled:
        raise
    except Exception:  # noqa: BLE001 — 읽기·정리 실패는 어떤 것이든 작성을 멈추지 않는다(고정 테마)
        _LOGGER.warning("AUTHORING_PPTX_TEMPLATE_UNAVAILABLE")
        return None
    counts = _stored_counts(stored)
    for pattern in result.info.get("patterns") or []:
        if pattern.get("type") in counts:
            pattern["count"] = counts[pattern["type"]]
    if stored:
        _merge_cleanup(result.info, stored)
    return result


def load_sheets(context: Any, choice: Mapping[str, Any] | None, *, store: Any, reader: Any, action: Any = None) -> bytes | None:
    """제안서 장표로 쓸 원본 PPTX(글을 지우지 않은 것). 학습 문서로 만든 템플릿은 글이 지워져 있어 학습 문서 원본을 읽는다.
    읽지 못하면 None(지금 방식으로 그린다). 취소는 그대로 올린다."""
    if not isinstance(choice, Mapping) or choice.get("format") != "pptx":
        return None
    from ..authorization import Action
    try:
        if choice.get("origin") == "org":
            return store.read_bytes(context.tenant_id, context.workspace_id, choice["template_id"])
        version, made_from = choice.get("source_version_id"), None
        if choice.get("origin") == "saved" and choice.get("template_id"):  # 이 템플릿을 만든 문서여야 한다(지금 학습 문서와 다를 수 있다)
            made_from = store.get(context.tenant_id, context.workspace_id, choice["template_id"])
            version = version or getattr(made_from, "source_version_id", None)
        if choice.get("origin") not in ("saved", "notebook", "generate") or not version:
            return None
        content = reader.read_named(context, version, "pptx", action=action or Action.GENERATE)[0]
        if made_from is not None and made_from.source_sha256 and hashlib.sha256(content).hexdigest() != made_from.source_sha256:
            if not made_from.source_version_id or made_from.source_version_id == version:
                return None
            content = reader.read_named(context, made_from.source_version_id, "pptx", action=action or Action.GENERATE)[0]
        return content
    except StudioCancelled:
        raise
    except Exception:  # noqa: BLE001 — 원본을 못 읽으면 지금 방식으로 계속한다
        _LOGGER.warning("AUTHORING_PPTX_SHEETS_UNAVAILABLE")
    return None
