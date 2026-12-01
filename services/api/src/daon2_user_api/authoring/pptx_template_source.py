"""작성 때 쓸 PPTX 템플릿 불러오기(WO-N11 ③ 작업 7, 설계 §5.1a·§5.3-B).

`template_choice`(template_choice.prepare가 확정한 값)의 템플릿 파일을 읽어, 돌려주기 전에 `make_template`으로 다시
정리한다(§5.1a 쓸 때마다 지우기: 제공 템플릿에도 옛 글자가 남아 있을 수 있다). 패턴 슬라이드 표지가 있는 슬라이드는
다시 분류하지 않으므로 이미 만든 템플릿을 다시 정리해도 패턴이 유지된다.

- `org`·`saved`: 템플릿 저장소 `read_bytes(tenant, workspace, template_id)`. 다시 정리하면 패턴 빈도(`count`)가 템플릿 자신의
  패턴 슬라이드 수가 되므로, 저장된 정보(`store.get(...).info["patterns"]`)에 같은 유형이 있으면 그 빈도를 쓴다.
- `notebook`: 원본 리더 `read_named(context, source_version_id, "pptx", action=GENERATE)`.
- `none`·형식이 다름·저장소 없음·어떤 실패든 None(고정 Daon2 테마로 그린다, §5.3-G). 취소는 그대로 올린다.
"""
from __future__ import annotations

import logging
from typing import Any, Mapping

from ..studio_v2_generation import StudioCancelled
from .template_maker import TemplateResult, make_template

_LOGGER = logging.getLogger(__name__)


def _stored_counts(context: Any, store: Any, template_id: str) -> dict[str, int]:
    try:
        stored = store.get(context.tenant_id, context.workspace_id, template_id)
    except Exception:  # noqa: BLE001 — 빈도는 참고값이라 못 읽어도 템플릿은 쓴다
        return {}
    counts: dict[str, int] = {}
    for pattern in ((getattr(stored, "info", None) or {}).get("patterns") or []):
        if isinstance(pattern, Mapping) and isinstance(pattern.get("type"), str) and isinstance(pattern.get("count"), int):
            counts[pattern["type"]] = max(counts.get(pattern["type"], 0), pattern["count"])
    return counts


TEMPLATE_MISSING_NOTE = "선택한 문서 템플릿을 찾지 못해 기본 서식으로 만들었습니다."
_TEMPLATE_ORIGINS = ("org", "saved", "notebook")


def points_to_template(choice: Mapping[str, Any] | None) -> bool:
    """template_choice가 PPTX 틀(조직·저장·노트북)을 가리키는가(고정 서식 'none'이 아님)."""
    return isinstance(choice, Mapping) and choice.get("format") == "pptx" and choice.get("origin") in _TEMPLATE_ORIGINS


def load_template(context: Any, choice: Mapping[str, Any] | None, *, store: Any, reader: Any, action: Any = None) -> TemplateResult | None:
    if not isinstance(choice, Mapping) or choice.get("format") != "pptx":
        return None
    origin = choice.get("origin")
    counts: dict[str, int] = {}
    try:
        if origin in ("org", "saved"):
            template_id = choice.get("template_id")
            if store is None or not isinstance(template_id, str) or not template_id:
                return None
            content = store.read_bytes(context.tenant_id, context.workspace_id, template_id)
            counts = _stored_counts(context, store, template_id)
        elif origin == "notebook":
            version = choice.get("source_version_id")
            if reader is None or not isinstance(version, str) or not version:
                return None
            from ..authorization import Action

            content = reader.read_named(context, version, "pptx", action=action or Action.GENERATE)[0]
        else:
            return None
        result = make_template(content, "pptx")
    except StudioCancelled:
        raise
    except Exception:  # noqa: BLE001 — 읽기·정리 실패는 어떤 것이든 작성을 멈추지 않는다(고정 테마)
        _LOGGER.warning("AUTHORING_PPTX_TEMPLATE_UNAVAILABLE")
        return None
    if counts:
        for pattern in result.info.get("patterns") or []:
            if pattern.get("type") in counts:
                pattern["count"] = counts[pattern["type"]]
    return result
