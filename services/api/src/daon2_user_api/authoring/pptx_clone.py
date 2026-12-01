"""같은 PPTX 파일 안 슬라이드 복제(WO-N11 ③ 작업 4, 설계 §5.3-C).

옮김: OfficeCLI v1.0.163 src/officecli/Handlers/Pptx/PowerPointHandler.Mutations.cs (Apache-2.0)
의 CloneSlide·CopySlideParts·CopyPartsAndRelationships·NeedsDeepCopy·DeepCopySubParts·RemapRelationshipIds,
바꾼 점: C#/Open XML SDK 대신 python-pptx 파트·관계 API와 lxml로 다시 썼다. 노트 슬라이드는 복제하지 않고
(패턴 슬라이드에는 노트가 없고 발표자 노트는 렌더러가 새로 쓴다), 새 슬라이드는 언제나 맨 뒤에 붙인다.
깊은 복사할 파트는 Open XML SDK 파트 형식 대신 관계 형식으로 가린다. 원본이 실패를 삼키던 최선 노력 분기
(공유로 대신하기 등)는 두지 않았다. 원본 NOTICE·LICENSE는 third_party/officecli/에 있다.

- 도형 id(`p:cNvPr/@id`)를 새로 매긴다(슬라이드 최상위 묶음 표지 제외). 새 id는 원본 슬라이드의 가장 큰 id 다음부터라
  원본과 겹치지 않는다. 커넥터 `a:stCxn`/`a:endCxn`과 애니메이션 `@spid`도 새 id로 고친다.
- 그림·미디어 파트는 같은 파트를 함께 쓰고, 차트·차트 스타일/색·포함 개체·SmartArt·태그 파트는 하위 파트까지 깊은 복사한다.
- 관계 id가 바뀌면 복제한 XML의 `r:*` 속성을 다시 쓴다. 레이아웃 관계는 원본과 같은 레이아웃으로 둔다.
"""
from __future__ import annotations

import copy
import re
from typing import Any

from lxml import etree
from pptx.opc.constants import CONTENT_TYPE as CT
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.package import PartFactory, XmlPart
from pptx.parts.slide import SlidePart

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# 슬라이드마다 따로 가져야 하는 파트(같은 파트를 두 슬라이드가 가리키면 PowerPoint가 열지 못한다 — 원본 주석).
_DEEP_COPY = frozenset({
    RT.CHART,
    "http://schemas.microsoft.com/office/2014/relationships/chartEx",
    "http://schemas.microsoft.com/office/2011/relationships/chartStyle",
    "http://schemas.microsoft.com/office/2011/relationships/chartColorStyle",
    RT.TAGS,
    RT.PACKAGE,
    RT.OLE_OBJECT,
    RT.DIAGRAM_DATA,
    RT.DIAGRAM_COLORS,
    RT.DIAGRAM_LAYOUT,
    RT.DIAGRAM_QUICK_STYLE,
    "http://schemas.microsoft.com/office/2007/relationships/diagramDrawing",
})
# 복제본이 따로 잇는 관계(레이아웃)와 만들지 않는 관계(노트).
_SKIP = frozenset({RT.SLIDE_LAYOUT, RT.NOTES_SLIDE})


def clone_slide(prs: Any, source_slide: Any) -> Any:
    """source_slide를 같은 프레젠테이션 맨 뒤에 복제하고 새 슬라이드를 돌려준다."""
    source = source_slide.part
    package = source.package
    element = copy.deepcopy(source._element)
    _renumber_shape_ids(element)
    part = SlidePart(package.next_partname("/ppt/slides/slide%d.xml"), CT.PML_SLIDE, package, element)
    part.relate_to(source.part_related_by(RT.SLIDE_LAYOUT), RT.SLIDE_LAYOUT)
    # 먼저 프레젠테이션에 이어야 깊은 복사 파트의 새 이름을 고를 때 앞서 만든 파트가 패키지에서 보인다.
    rel_id = prs.part.relate_to(part, RT.SLIDE)
    prs.slides._sldIdLst.add_sldId(rel_id)
    _remap(element, _copy_relationships(source, part))
    return part.slide


def _renumber_shape_ids(slide_element: Any) -> None:
    tree = slide_element.find(f"{{{_P}}}cSld/{{{_P}}}spTree")
    if tree is None:
        return
    root = tree.find(f"{{{_P}}}nvGrpSpPr/{{{_P}}}cNvPr")
    nodes = [node for node in tree.iter(f"{{{_P}}}cNvPr") if node is not root]
    ids = [_int(node.get("id")) for node in nodes] + [_int(root.get("id")) if root is not None else 0]
    next_id = max(ids, default=0) + 1
    mapping: dict[str, str] = {}
    for node in nodes:
        old = node.get("id")
        node.set("id", str(next_id))
        if old is not None:
            mapping.setdefault(old, str(next_id))
        next_id += 1
    for name in ("stCxn", "endCxn"):
        for node in tree.iter(f"{{{_A}}}{name}"):
            if node.get("id") in mapping:
                node.set("id", mapping[node.get("id")])
    timing = slide_element.find(f"{{{_P}}}timing")
    if timing is not None:
        for node in timing.iter():
            if node.get("spid") in mapping:
                node.set("spid", mapping[node.get("spid")])


def _int(value: str | None) -> int:
    try:
        return int(value or 0)
    except ValueError:
        return 0


def _copy_relationships(source: Any, target: Any) -> dict[str, str]:
    """source 파트의 관계를 target에 다시 만든다(_SKIP 제외). 바뀐 관계 id 표(옛 → 새)를 돌려준다."""
    mapping: dict[str, str] = {}
    for rel_id, rel in list(source.rels.items()):
        if rel.reltype in _SKIP:
            continue
        if rel.is_external:
            new_id = target.relate_to(rel.target_ref, rel.reltype, is_external=True)
        elif rel.reltype in _DEEP_COPY:
            new_id = _deep_copy(rel.target_part, rel.reltype, target)
        else:
            new_id = target.relate_to(rel.target_part, rel.reltype)  # 그림·미디어 등은 함께 쓴다
        if new_id != rel_id:
            mapping[rel_id] = new_id
    return mapping


def _deep_copy(part: Any, reltype: str, owner: Any) -> str:
    """part를 새 이름의 파트로 복사해 owner에 잇고 하위 관계도 복사한다. 새 관계 id를 돌려준다.
    하위 파트 이름을 고르기 전에 이어 두어야 새 파트가 패키지에서 보여 이름이 겹치지 않는다."""
    package = part.package
    copied = PartFactory(package.next_partname(_name_template(str(part.partname))), part.content_type, package,
                         part.blob)
    new_id = owner.relate_to(copied, reltype)
    mapping = _copy_relationships(part, copied)
    if mapping:
        if isinstance(copied, XmlPart):
            _remap(copied._element, mapping)
        elif _is_xml(copied.content_type):
            root = etree.fromstring(copied.blob, etree.XMLParser(resolve_entities=False, no_network=True))
            _remap(root, mapping)
            copied._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return new_id


def _name_template(partname: str) -> str:
    """'/ppt/charts/chart3.xml' → '/ppt/charts/chart%d.xml'(숫자가 없으면 확장자 앞에 붙인다)."""
    escaped = partname.replace("%", "%%")
    match = re.match(r"^(.*?)(\d*)(\.[^./]+)$", escaped)
    if match is None:
        return escaped + "%d"
    return f"{match.group(1)}%d{match.group(3)}"


def _is_xml(content_type: str) -> bool:
    return content_type.endswith("+xml") or content_type.endswith("/xml")


def _remap(root: Any, mapping: dict[str, str]) -> None:
    """r 이름공간 속성(r:id·r:embed·r:link 등)의 관계 id를 표대로 바꾼다(한 번에, 연쇄 없이)."""
    if not mapping:
        return
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        for key, value in node.attrib.items():
            if key.startswith(f"{{{_R}}}") and value in mapping:
                node.set(key, mapping[value])
