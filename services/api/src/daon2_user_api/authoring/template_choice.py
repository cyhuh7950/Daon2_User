"""쓸 문서 템플릿 정하기(WO-N11 ③-0 작업 4, 설계 §5.1a).

순서(고른 출력 형식과 같은 형식만): ① 노트북 문서 템플릿 ② 조직 기본 템플릿 ③ 같은 학습 문서(원본 sha256이 같음)로
전에 만든 템플릿 ④ 학습 문서로 새로 만들어 저장 ⑤ 고정 서식.

- `choose`는 순수 함수다. 확인 단계(API)는 아무것도 만들지 않고 이 순서로 미리 정해 보인다.
- `prepare`는 작성 작업자가 생성 시작 때 부른다. "generate"면 학습 문서 원본으로 템플릿을 만들어 저장하고
  "saved"로 바꾼다. "org"·"saved"는 템플릿이 아직 있는지 확인하고 없으면 다음 순서로 다시 정한다.
  어떤 실패든 작성은 멈추지 않는다: "none"으로 두고 경고 `TEMPLATE_UNAVAILABLE`을 남긴다.
- 같은 학습 문서 판단은 원본 sha256(객체 기록의 digest, StudioOriginalReader가 확인하는 값)으로 한다.
  만든 템플릿 바이트는 실행마다 달라지므로 결과 sha256으로 비교하지 않는다.
- (③ 개정) 패턴 슬라이드가 없는 예전 PPTX 저장 템플릿(정보에 `pattern_version`이 1이 아님)은 쓰지 않고 학습 문서로
  다시 만들어 저장한 뒤 예전 것을 지운다(지우기 실패는 넘어간다). (④ 개정) 패턴 블록이 없는 예전 DOCX 저장
  템플릿(정보에 `docx_pattern_version`이 1이 아님)도 같은 방식으로 다시 만든다.
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping

from ..studio_v2_generation import StudioCancelled
from .template_maker import DOCX_PATTERN_VERSION, PATTERN_VERSION, make_template

if TYPE_CHECKING:  # 순환 가져오기를 피한다(저장소가 template_maker·templates를 가져옴)
    from ..document_template_store import DocumentTemplate

_LOGGER = logging.getLogger(__name__)

FORMATS = ("pptx", "docx")
ORIGIN_LABELS = {"notebook": "노트북 템플릿", "org": "조직 템플릿", "saved": "학습 문서로 만든 템플릿",
                 "generate": "학습 문서로 만든 템플릿", "none": "고정 서식"}
WARNING = "TEMPLATE_UNAVAILABLE"
# 확인 단계 선택 목록에서 노트북 문서 템플릿(저장소 id가 없음)을 가리키는 id. 저장소 id는 "dt-"로 시작한다.
NOTEBOOK_OPTION_PREFIX = "notebook:"
# 학습 문서로 새로 만들기("generate:<학습 문서 판>")와 고정 서식("none") 선택지.
GENERATE_OPTION_PREFIX = "generate:"
NONE_OPTION_ID = "none"


def _stem(filename: str) -> str:
    name = filename.strip()
    head, dot, _ = name.rpartition(".")
    return head.strip() if dot and head.strip() else name


def generated_name(learning_name: str | None) -> str:
    """만든 템플릿 이름: "<학습 문서 파일 이름에서 확장자를 뺀 것> 기반 템플릿"."""
    stem = _stem(learning_name) if isinstance(learning_name, str) and learning_name.strip() else "학습 문서"
    return f"{stem} 기반 템플릿"


def _stale(template: "DocumentTemplate | None") -> bool:
    """패턴이 없는 예전 템플릿인지(다시 만들 대상): PPTX는 패턴 슬라이드 판, DOCX는 패턴 블록 판으로 본다."""
    if template is None:
        return False
    info = template.info or {}
    if template.format == "pptx":
        return info.get("pattern_version") != PATTERN_VERSION
    if template.format == "docx":
        return info.get("docx_pattern_version") != DOCX_PATTERN_VERSION
    return False


def _choice(origin: str, fmt: str, template_id: str | None, source_version_id: str | None, name: str) -> dict[str, Any]:
    return {"origin": origin, "format": fmt, "template_id": template_id, "source_version_id": source_version_id, "name": name}


def none_choice(fmt: str) -> dict[str, Any]:
    return _choice("none", fmt, None, None, ORIGIN_LABELS["none"])


def notebook_source(session: Mapping[str, Any], fmt: str) -> str | None:
    """같은 형식의 노트북 문서 템플릿 소스 판. 형식이 다르면 None."""
    version = session.get("template_source_version_id")
    if not isinstance(version, str) or not version:
        return None
    template_file = session.get("template_file")
    if isinstance(template_file, Mapping) and template_file.get("format") != fmt:
        return None
    return version


def choose(session: Mapping[str, Any], *, fmt: str, org_default: "DocumentTemplate | None", saved: "DocumentTemplate | None",
           learning_name: str | None, notebook_name: str | None = None) -> dict[str, Any]:
    """Global Constraints 순서의 `template_choice`. 다른 형식의 템플릿은 건너뛴다."""
    notebook = notebook_source(session, fmt)
    if notebook is not None:
        return _choice("notebook", fmt, None, notebook, notebook_name or ORIGIN_LABELS["notebook"])
    if org_default is not None and org_default.format == fmt:
        return _choice("org", fmt, org_default.id, None, org_default.name)
    learning = session.get("style_source_version_id")
    learning = learning if isinstance(learning, str) and learning else None
    if saved is not None and saved.format == fmt:
        return _choice("saved", fmt, saved.id, learning or saved.source_version_id, saved.name)
    if learning is not None and learning_name:
        return _choice("generate", fmt, None, learning, generated_name(learning_name))
    return none_choice(fmt)


def option_origin(template: "DocumentTemplate") -> str:
    return "org" if template.scope == "org" else "saved"


def options(session: Mapping[str, Any], fmt: str, templates: Iterable["DocumentTemplate"], notebook_name: str | None = None, *,
            learning_name: str | None = None, saved: "DocumentTemplate | None" = None) -> list[dict[str, Any]]:
    """같은 형식의 고를 수 있는 목록: 노트북 템플릿 → 조직 템플릿 → 이 작업공간 템플릿 → 학습 문서로 새로 만들기 → 고정 서식.

    학습 문서로 새로 만들기는 같은 학습 문서로 저장한 템플릿(`saved`)이 없을 때만 둔다(있으면 작업공간 항목으로 나온다)."""
    found: list[dict[str, Any]] = []
    notebook = notebook_source(session, fmt)
    if notebook is not None:
        found.append({"template_id": NOTEBOOK_OPTION_PREFIX + notebook, "name": notebook_name or ORIGIN_LABELS["notebook"], "origin": "notebook"})
    ordered = sorted((t for t in templates if t.format == fmt), key=lambda t: 0 if t.scope == "org" else 1)
    found.extend({"template_id": t.id, "name": t.name, "origin": option_origin(t)} for t in ordered)
    learning = session.get("style_source_version_id")
    if isinstance(learning, str) and learning and learning_name and (saved is None or saved.format != fmt):
        found.append({"template_id": GENERATE_OPTION_PREFIX + learning, "name": generated_name(learning_name), "origin": "generate"})
    found.append({"template_id": NONE_OPTION_ID, "name": ORIGIN_LABELS["none"], "origin": "none"})
    return found


def selected(option: Mapping[str, Any], fmt: str, session: Mapping[str, Any]) -> dict[str, Any]:
    """확인 단계에서 고른 목록 항목을 `template_choice`로. 출처는 그 템플릿의 출처."""
    origin = option["origin"]
    if origin == "notebook":
        return _choice("notebook", fmt, None, str(option["template_id"])[len(NOTEBOOK_OPTION_PREFIX):], option["name"])
    if origin == "generate":
        return _choice("generate", fmt, None, str(option["template_id"])[len(GENERATE_OPTION_PREFIX):], option["name"])
    if origin == "none":
        return none_choice(fmt)
    learning = session.get("style_source_version_id") if origin == "saved" else None
    return _choice(origin, fmt, option["template_id"], learning if isinstance(learning, str) and learning else None, option["name"])


# ---------------------------------------------------------------------- 생성 때(작성 작업자)
def _from_learning(context: Any, choice: Mapping[str, Any], session: Mapping[str, Any], *, store: Any, reader: Any,
                   progress: Callable[[int, str], None] | None, cancel_check: Callable[[], None] | None) -> dict[str, Any]:
    """학습 문서 원본으로 템플릿을 찾거나 만들어 저장한다. 결과는 "saved"."""
    from ..authorization import Action

    fmt = choice["format"]
    learning = session.get("style_source_version_id")
    if not isinstance(learning, str) or not learning:
        raise LookupError("learning document unavailable")
    if progress is not None:  # 실제로 템플릿을 준비할 때만 진행 문구를 보인다
        progress(5, "템플릿 준비")
    if cancel_check is not None:
        cancel_check()
    content, file_name = reader.read_named(context, learning, fmt, action=Action.GENERATE)
    digest = hashlib.sha256(content).hexdigest()  # 리더가 객체 기록의 digest와 같음을 확인했다
    template = store.find_generated(context, fmt, digest)
    old = template if _stale(template) else None
    if template is None or old is not None:
        if old is not None:
            name = old.name
        else:
            name = choice["name"] if choice.get("origin") == "generate" and choice.get("name") else generated_name(file_name)
        result = make_template(content, fmt)
        if cancel_check is not None:
            cancel_check()
        if old is not None:
            # 같은 학습 문서의 생성 템플릿은 하나뿐(유일 색인)이라 새로 저장하기 전에 예전 것을 지운다.
            try:
                store.delete(context.tenant_id, context.actor_id, context.workspace_id, old.id)
            except Exception:  # noqa: BLE001 — 지우기 실패는 경고 없이 넘어간다(저장은 예전 것을 돌려준다)
                _LOGGER.info("AUTHORING_TEMPLATE_STALE_DELETE_FAILED")
        template = store.save_generated(context, fmt=fmt, name=name, source_version_id=learning, source_sha256=digest, result=result)
    return _choice("saved", fmt, template.id, learning, template.name)


def _visible(context: Any, store: Any, template_id: Any) -> "DocumentTemplate | None":
    return store.get(context.tenant_id, context.workspace_id, template_id) if isinstance(template_id, str) else None


def _notebook_readable(context: Any, reader: Any, choice: Mapping[str, Any]) -> bool:
    """노트북 템플릿이 아직 이 노트북 범위에서 읽을 수 있는지(파일은 받지 않음)."""
    from ..authorization import Action
    from ..studio_workspace import StudioError

    version = choice.get("source_version_id")
    if not isinstance(version, str) or not version:
        return False
    try:
        reader.check_named(context, version, choice["format"], action=Action.GENERATE)
    except StudioError:
        return False
    return True


def prepare(context: Any, session: Mapping[str, Any], *, store: Any, reader: Any,
            progress: Callable[[int, str], None] | None = None,
            cancel_check: Callable[[], None] | None = None) -> tuple[dict[str, Any] | None, bool]:
    """생성 시작 때 쓸 템플릿을 확정한다. (새 template_choice 또는 바꿀 것 없음 None, 경고 여부).

    사용자가 확인 단계에서 본 선택을 따르고, 고른 템플릿이 없어졌을 때만 다음 순서로 다시 정한다. 노트북 템플릿을
    읽을 수 없으면 다음 순서로 정하고 경고를 남긴다. 파일이 필요한 선택인데 작업자에 원본 저장소가 없으면 고정 서식 +
    경고. `template_choice`가 없는 예전 세션·고정 서식은 아무것도 하지 않는다. 취소(StudioCancelled)는 그대로 올린다."""
    choice = session.get("template_choice")
    if not isinstance(choice, Mapping) or choice.get("origin") not in ("notebook", "org", "saved", "generate"):
        return None, False
    fmt = choice.get("format")
    if fmt not in FORMATS:
        return None, False
    if store is None or reader is None:
        _LOGGER.warning("AUTHORING_TEMPLATE_STORAGE_UNCONFIGURED")
        return none_choice(fmt), True
    try:
        origin = choice["origin"]
        warn = False
        if origin == "notebook":
            if _notebook_readable(context, reader, choice):
                return None, False
            warn = True  # 다음 순서: 조직 기본 → 학습 문서로 만든 템플릿 → 고정 서식
        elif origin in ("org", "saved"):
            current = _visible(context, store, choice.get("template_id"))
            learning = session.get("style_source_version_id")
            if (current is not None and origin == "saved" and _stale(current) and current.origin == "generated"
                    and learning and current.source_version_id == learning):
                # 이 학습 문서로 만든 예전(패턴 없는) 템플릿: 다시 만든다
                return _from_learning(context, choice, session, store=store, reader=reader, progress=progress,
                                      cancel_check=cancel_check), False
            if current is not None:
                return None, False
        if origin in ("notebook", "org"):
            default = store.org_default(context.tenant_id, fmt)
            if default is not None:
                return _choice("org", fmt, default.id, None, default.name), warn
        if session.get("style_source_version_id"):
            return _from_learning(context, choice, session, store=store, reader=reader, progress=progress, cancel_check=cancel_check), warn
        return none_choice(fmt), warn
    except StudioCancelled:
        raise
    except Exception:  # noqa: BLE001 — 만들기·저장 실패는 어떤 것이든 작성을 멈추지 않는다
        _LOGGER.warning("AUTHORING_TEMPLATE_UNAVAILABLE")
        return none_choice(fmt), True
