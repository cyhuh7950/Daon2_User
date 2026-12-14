"""kpi 숫자 그림(설계 2026-12-11 기본형 보강 §3.2): 변화는 막대, 비율 하나는 도넛.

그림만 보고 숫자의 변화·비율이 보이게 그림을 장의 주인공으로 그린다. 어느 그림으로 그릴지는 엔진이 값의 모양으로 정한다
(`figure_kind`). 그림이 아니면 기존 숫자 카드(`pptx_layouts._kpi_cards`)를 그대로 쓴다.

- 막대(bars): 단위와 시점을 뺀 이름표가 같고 시점이 다른 항목 2개 이상. 항목 하나가 막대 하나(높이 = 값/최댓값), 위에
  값, 아래에 시점 이름표. 시점의 앞뒤를 알면 옛것부터 그리고, 모르면 준 순서대로 그리되 표식을 두지 않는다. 처음 → 끝 화살표 위에 배수(「×2.8」) 또는 %p 차이(「+12%p」) 표식을 둔다. 남은 % 항목 하나는 막대 옆 도넛,
  그 밖의 항목은 기존 숫자 카드.
- 도넛(donut): % 항목이 정확히 하나(0~100)이고 변화율(감소·증가·성장 등)이 아님. 다른 항목은 도넛 옆 기존 숫자 카드.
- 계산값(배수·차이)은 저장하지 않고 그릴 때 항목 value에서만 계산한다(숫자를 지어내지 않는다).
- 모두 PowerPoint 기본 도형(막대 = 사각형, 도넛 = 도넛 + 블록 호, 표식 = 둥근 사각형, 화살표 = 연결선)과 편집 가능한
  글 상자다. LibreOffice 그림 변환에서도 보인다.
- 블록 높이 규칙은 `pptx_diagrams`와 같다: 정수 내림, dry 실행과 실제 그리기의 높이가 같고, 가장 작은 크기로도
  가로·세로가 들어가지 않으면 영역 높이보다 큰 값을 돌려줘 넘침으로 보고한다.
- 항목 i를 그리는 동안 `ctx.part = i`(동영상 항목 등장). 배수 표식·화살표는 마지막에 나오는 막대와 함께, 공통 이름(캡션)은
  처음 나오는 막대와 함께 나타난다.

`pptx_layouts`는 이 파일 끝에서 가져온다(서로 가져오기).
"""
from __future__ import annotations

import re
from math import isqrt
from typing import Any, Literal

from lxml import etree
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Pt

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_EMU_PT = 12700
_INSET_LR = 91440
# 시점 낱말(설계 3.2): 연도·월·분기·반기·전후·첫해·올해·작년. 한 글자 「전·후」는 앞뒤에 한글이 붙지 않을 때만
# (「전체·후원·전국·전략·오전·오후」는 시점이 아니다). 「사전·사후·전년」, 「3개월 후」, 「1년차」는 따로 적는다.
TIME_WORDS = re.compile(r"(19|20)\d{2}|\d{1,2}월|분기|상반기|하반기|이전|이후|도입 ?(전|후)|첫해|올해|작년|지난해"
                        r"|사전|사후|전년|\d+\s?(년|개월|주|일)\s?(전|후)|\d+년차|(?<![가-힣])(전|후)(?![가-힣])")
# 이름표에서 떼어 낼 시점 표현 하나(단위·조사 포함). 남은 이름표가 같아야 견줄 수 있는 값이다.
_TIME_CUT = re.compile(
    r"(?:(?:19|20)\d{2}(?:\s?년도?)?|\d{1,2}\s?월|(?:제?\d(?:/4)?)?\s?분기|상반기|하반기|\d+\s?(?:년|개월|주|일)\s?(?:전|후)"
    r"|\d+년차|(?:도입\s?)?이전|(?:도입\s?)?이후|도입\s?(?:전|후)|첫해|올해|작년도?|지난해|사전|사후|전년도?"
    r"|(?<![가-힣])(?:전|후)(?![가-힣]))(?:(?:의|에는|에|엔)(?![가-힣]))?")
_DAYS = {"년": 360, "개월": 30, "주": 7, "일": 1}
# 함께 앞뒤를 정할 수 있는 시점 갈래(값은 날 수: ago·now·later, 또는 앞뒤: before·after)
_COMPARABLE = ({"ago", "now", "later"}, {"before", "later"}, {"ago", "after"}, {"before", "after"}, {"before", "nth"},
               {"first", "year"}, {"first", "now", "later"}, {"first", "nth"})
# 변화율 낱말: 전체 가운데 몫이 아니므로 도넛으로 그리지 않는다
_CHANGE_WORDS = re.compile(r"감소|증가|증감|절감|감축|축소|상승|하락|인하|인상|할인율|성장|신장|향상|개선율|단축|전년\s?대비")
_VALUE = re.compile(r"^\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([^\d\s][^\d]*)?\s*$")
MINUS = "\u2212"  # 줄어든 값 표식의 빼기 기호(−)
_BAR_W = 62  # 막대 폭 = 칸 폭의 62%
_RING = 22  # 도넛 고리 두께 = 지름의 22%
_VALUE_SHARE = 72  # 도넛 가운데 값 폭 어림(`_value_w`) 상한 = 구멍 지름의 72%(실제 글 폭 약 64%, 견본 비율)


# ---------------------------------------------------------------- 값 읽기·판정

def parse_value(text: str) -> tuple[float, str] | None:
    """「120가구」→(120.0, "가구"), 「87%」→(87.0, "%"), 「1,200명」→(1200.0, "명"). 숫자 하나 + 단위(숫자 없음)가
    아니면(「많음」, 「약 120가구」, 「120~150가구」) None."""
    match = _VALUE.match(str(text or ""))
    if not match:
        return None
    return float(match.group(1).replace(",", "")), (match.group(2) or "").strip()


def _bar_group(items: list[dict]) -> list[int]:
    """막대로 그릴 항목 번호(시점의 앞뒤를 알면 옛것부터): 시점 낱말이 제목에 있고 값을 읽을 수 있는(0 이상) 항목 가운데
    단위와 시점을 뺀 이름표가 같은 것이 2개 이상인 가장 큰 무리(같으면 먼저 나온 무리). 시점이 겹치거나 최댓값이
    0이면(빈 막대) 무리가 아니다."""
    groups: dict[tuple[str, str], list[int]] = {}
    for index, item in enumerate(items):
        parsed = parse_value(item.get("value") or "")
        if parsed and parsed[0] >= 0 and TIME_WORDS.search(str(item.get("title") or "")):
            groups.setdefault((parsed[1], _time_key(item["title"])[1]), []).append(index)
    best: list[int] = []
    for group in groups.values():
        times = {_time_key(items[i]["title"])[0] for i in group}
        if len(group) >= 2 and len(times) == len(group) and len(group) > len(best) \
                and max(_num(items[i]) for i in group) > 0:
            best = group
    order = _time_order([items[i]["title"] for i in best])
    return best if order is None else [best[i] for i in order]


def _time_key(title: str) -> tuple[tuple[str, ...], str]:
    """(시점 표현들, 시점을 뺀 이름표). 띄어쓰기·괄호는 견주지 않는다."""
    times = tuple(re.sub(r"\s+|(?:의|에는|에|엔)$", "", match.group()) for match in _TIME_CUT.finditer(title))
    times = tuple(re.sub(r"^((?:19|20)\d{2})년도?$|도$", r"\1", time) for time in times)
    return times, re.sub(r"[\s()\[\]·,:]+", "", _TIME_CUT.sub(" ", title))


def _time_point(title: str) -> tuple[str, tuple[int, ...]] | None:
    """(갈래, 앞뒤 값). 갈래가 다르면 앞뒤를 정할 수 없을 수 있다(`_COMPARABLE`). 모르면 None."""
    times = list(_time_key(title)[0])
    years = [int(time) for time in times if re.fullmatch(r"\d{4}", time)]
    rest = [time for time in times if not re.fullmatch(r"\d{4}", time)]
    point = _single_point(rest[0]) if len(rest) == 1 else None
    if len(years) == 1:
        if not rest or (point and point[0] in ("before", "after")):  # 「2024년 도입 전」은 연도로 견준다
            return "year", (years[0],)
        return (f"year {point[0]}", (years[0], *point[1])) if point and point[0] in ("월", "분기", "반기") else None
    return point if not years else None


def _single_point(time: str) -> tuple[str, tuple[int, ...]] | None:
    if match := re.fullmatch(r"(\d+)(년|개월|주|일)(전|후)", time):
        days = int(match.group(1)) * _DAYS[match.group(2)]
        return ("ago", (-days,)) if match.group(3) == "전" else ("later", (days,))
    if match := re.fullmatch(r"(\d+)(월|년차)|제?(\d)(?:/4)?분기", time):
        return ("분기", (int(match.group(3)),)) if match.group(3) else \
            ("nth" if match.group(2) == "년차" else "월", (int(match.group(1)),))
    if time in ("상반기", "하반기"):
        return "반기", (int(time == "하반기"),)
    if time in ("올해", "작년", "지난해", "전년"):
        return "now", (0 if time == "올해" else -360,)
    if time == "첫해":
        return "first", (0,)
    return ("before", (0,)) if time.endswith("전") else ("after", (0,)) if time.endswith("후") else None


def _time_order(titles: list[str]) -> list[int] | None:
    """옛것부터 늘어놓은 번호. 앞뒤를 확실히 알 수 없으면 None(배수 표식을 쓰지 않는다).
    연도 없는 월·분기·반기는 해가 바뀌었을 수 있어(12월 → 1월) 준 순서가 이미 커지는 차례일 때만 안다."""
    points = [point for point in map(_time_point, titles) if point is not None]
    if len(points) != len(titles):
        return None
    kinds = {kind for kind, _ in points}
    if len(kinds) > 1 and (not any(kinds <= group for group in _COMPARABLE)
                           or ("first" in kinds and ("nth", (1,)) in points)):  # 첫해와 1년차는 같은 때다
        return None
    rank = {"first": -1, "before": -1, "after": 1}
    keys = [(rank.get(kind, 0), value) for kind, value in points]
    if len(set(keys)) != len(keys):
        return None
    order = sorted(range(len(keys)), key=lambda i: keys[i])
    if kinds <= {"월", "분기", "반기"} and order != list(range(len(keys))):
        return None
    return order


def _num(item: dict) -> float:
    parsed = parse_value(item.get("value") or "")
    return parsed[0] if parsed else 0.0


def _donut_index(items: list[dict], skip: list[int]) -> int | None:
    """% 항목이 정확히 하나(0~100)면 그 번호(skip 항목은 세지 않는다). 변화율(「처리 시간 단축 35%」)은 전체 가운데 몫이
    아니므로 None(숫자 카드)."""
    percents = [i for i, item in enumerate(items) if i not in skip
                and (parse_value(item.get("value") or "") or (0, ""))[1] == "%"]
    if len(percents) != 1:
        return None
    label = str(items[percents[0]].get("title") or items[percents[0]].get("text") or "")
    if _CHANGE_WORDS.search(label):
        return None
    return percents[0] if 0 <= _num(items[percents[0]]) <= 100 else None


def figure_kind(items: list[dict]) -> Literal["donut", "bars"] | None:
    """단위·이름표가 같은 다른 시점 항목이 2개 이상이면 "bars", 아니고 % 항목이 정확히 하나(0~100)면 "donut", 그 밖은 None(기존 카드)."""
    if _bar_group(items):
        return "bars"
    if _donut_index(items, []) is not None:
        return "donut"
    return None


def _short(value: float) -> str:
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def ratio_label(first: tuple[float, str], last: tuple[float, str]) -> str | None:
    """처음→끝 표식(그릴 때만 계산, 저장하지 않음). 단위가 다르거나 처음이 0이면 None.
    - %: 차이 「+12%p」·「−12%p」(U+2212).
    - 그 밖(배율 r = 끝/처음): r < 1이면 줄어든 비율 「−86%」, 1 ≤ r < 1.5면 늘어난 비율 「+4%」,
      r ≥ 1.5면 배수 「×2.8」(소수 첫째 자리, 「.0」은 뺌: 「×1000」).
    - 비율·차이가 반올림해 0이면 None(표식 없음)."""
    if first[1] != last[1] or not first[0]:
        return None
    if first[1] == "%":
        diff = last[0] - first[0]
        text = _short(abs(diff))
        return None if text == "0" else f"{'+' if diff > 0 else MINUS}{text}%p"
    ratio = last[0] / first[0]
    if ratio >= 1.5:
        return f"×{_short(ratio)}"
    percent = round(abs(ratio - 1) * 100)
    if not percent:
        return None
    return f"{MINUS}{percent}%" if ratio < 1 else f"+{percent}%"


# ---------------------------------------------------------------- 공통 도우미

def _text_w(text: str, pt: float) -> int:
    """한 줄 글 상자 폭 어림(측정 여유 20%)."""
    return int(L._units(text) * pt * _EMU_PT * 1.2) + 2 * _INSET_LR


def _value_w(text: str, pt: float) -> int:
    """큰 굵은 값 한 줄 폭 어림(한글·「%」 1, 숫자·기호 0.7, 여유 10%). `_units`의 0.55는 큰 굵은 숫자·「%」에서 좁아
    LibreOffice가 「87%」를 두 줄로 꺾었다(Task 7 견본 비교)."""
    return int(_value_units(text) * pt * _EMU_PT) + 2 * _INSET_LR


def _value_units(text: str) -> float:
    return sum(1.0 if L._is_wide(ch) or ch == "%" else 0.7 for ch in text) * 1.1


def _one_line(ctx: Any, text: str, pt: float, width: int) -> bool:
    return width > 2 * _INSET_LR and ctx.measure(text, pt, width, major=True) <= ctx.measure("가", pt, width, major=True)


def _fit_pt(ctx: Any, text: str, width: int, sizes: list[float]) -> float | None:
    """sizes(큰 것부터) 가운데 text가 width 한 줄에 드는 가장 큰 크기. 변환기가 숫자와 한글 사이에 틈을 넣으므로
    여유를 둔 어림(`_value_w`)으로도 드는 크기를 고르고, 그런 크기가 없으면 측정으로 드는 가장 작은 크기를 쓴다."""
    fitting = [pt for pt in sizes if _one_line(ctx, text, pt, width)]
    return next((pt for pt in fitting if _value_w(text, pt) <= width), fitting[-1] if fitting else None)


def _value_sizes(ctx: Any) -> list[float]:
    return [ctx.kpi_pt * 2 // 3, ctx.item + 6, ctx.item]


def _on_bg(ctx: Any, color: str) -> str:
    """배경 위 강조 글자: 대비 3:1 이상이면 color, 아니면 배경 글자 색."""
    if ctx.dark:
        return ctx.bg_ink()
    return color if L.contrast(color, ctx.color("lt1")) >= 3 else ctx.bg_ink()


def _mix(a: str, b: str, t: float) -> str:
    t = min(max(t, 0.0), 1.0)
    return "".join(f"{int(int(a[i:i + 2], 16) * (1 - t) + int(b[i:i + 2], 16) * t):02X}" for i in (0, 2, 4))


def _readable(color: str, fill: str, ink: str) -> str:
    """fill 위 큰 글자로 읽히게(대비 3:1) color를 글자 색(ink) 쪽으로 조금씩 섞는다."""
    for step in range(0, 101, 5):
        mixed = _mix(color, ink, step / 100)
        if L.contrast(mixed, fill) >= 3:
            return mixed
    return ink


def _connector(ctx: Any, x1: int, y1: int, x2: int, y2: int, color: str) -> None:
    if ctx.dry:
        return
    connector = L._tag(ctx, ctx.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, x1, y1, x2, y2))
    L._strip_style(connector)
    connector.line.color.rgb = RGBColor.from_string(color)
    connector.line.width = Pt(2.25)
    etree.SubElement(connector.line._get_or_add_ln(), f"{{{_A}}}tailEnd", type="triangle")


# ---------------------------------------------------------------- 막대

def _time_split(title: str) -> tuple[str, str]:
    """제목을 (시점 낱말이 든 말, 나머지)로 나눈다. 「2024년 참여 가구」→(「2024년」, 「참여 가구」)."""
    match = TIME_WORDS.search(title)
    if not match:
        return title, ""
    start, end = match.start(), match.end()
    while start > 0 and not title[start - 1].isspace():
        start -= 1
    while end < len(title) and not title[end].isspace():
        end += 1
    return title[start:end].strip(), (title[:start] + " " + title[end:]).strip()


def _bar_labels(bars: list[dict]) -> tuple[list[str], str]:
    """막대 아래 이름표와 공통 이름(캡션). 시점 낱말을 뺀 나머지가 모두 같으면 이름표는 시점 낱말만, 캡션은 그 나머지.
    아니면 이름표는 제목 전체, 캡션 없음."""
    split = [_time_split(item["title"]) for item in bars]
    rests = {rest for _, rest in split}
    if len(rests) == 1 and next(iter(rests)) and all(token for token, _ in split):
        return [token for token, _ in split], next(iter(rests))
    return [item["title"] for item in bars], ""


def _bars_plan(ctx: Any, bars: list[dict], width: int) -> dict | None:
    """막대 묶음의 크기. 칸이 값 한 줄을 가장 작은 크기로도 못 담으면 None(가로 넘침)."""
    n = len(bars)
    slot = (width - (n - 1) * L.GAP) // n
    values = [item["value"] for item in bars]
    sizes = _value_sizes(ctx)
    pts = [_fit_pt(ctx, value, slot, sizes) for value in values]
    if slot <= 0 or any(pt is None for pt in pts):
        return None
    vpt = min(pts)  # type: ignore[type-var]
    labels, caption = _bar_labels(bars)
    first, last = parse_value(values[0]), parse_value(values[-1])
    known = _time_order([item["title"] for item in bars]) is not None  # 앞뒤를 모르면 늘었는지 줄었는지 말하지 않는다
    ratio = ratio_label(first, last) if known and first and last else None
    badge_w = badge_h = band = 0
    if ratio:
        badge_w = min(_text_w(ratio, ctx.item) + L.PAD, width)
        badge_h = ctx.measure(ratio, ctx.item, badge_w, major=True)
        band = badge_h + L.GAP // 2
    value_h = ctx.measure(max(values, key=len), vpt, slot, major=True)
    label_h = max(ctx.measure(label, ctx.body, slot) for label in labels)
    caption_h = ctx.measure(caption, ctx.label_pt, width) if caption else 0
    fixed = band + value_h + label_h + caption_h
    return {"n": n, "slot": slot, "vpt": vpt, "labels": labels, "caption": caption, "ratio": ratio,
            "badge_w": badge_w, "badge_h": badge_h, "band": band, "value_h": value_h, "label_h": label_h,
            "caption_h": caption_h, "fixed": fixed, "min": fixed + ctx.circle}


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _diagonal(ctx: Any, bars: list[dict], plan: dict, x: int, y: int, width: int, height: int) -> dict | None:
    """막대 둘: 배수 표식을 낮은 막대에서 높은 막대 쪽으로 가는 대각 화살표 위에 둔다(견본). 맨 위 표식 띠(band)를 막대
    자리로 돌려 막대가 더 높아진다(비율은 그대로 0부터 값에 비례). 값 글 상자는 글 폭으로 좁힌다.
    화살표는 낮은 쪽 값 글 옆 가운데에서 높은 쪽 막대 옆 위 끝(값 글 아래)으로 간다. 화살표가 두 막대 사이에 들어가지
    않거나, 화살표·표식이 막대·값 글과 겹치거나, 표식이 영역 위 끝을 넘으면 None(가로 화살표를 쓴다)."""
    if plan["n"] != 2 or not plan["ratio"]:
        return None
    slot, value_h = plan["slot"], plan["value_h"]
    zone = height - plan["fixed"] + plan["band"]
    base = y + value_h + zone
    nums = [_num(item) for item in bars]
    top = max(nums)
    bar_w = slot * _BAR_W // 100
    heights = [int(zone * num / top) if top else 0 for num in nums]
    if heights[0] == heights[1]:
        return None
    centers = [x + i * (slot + L.GAP) + slot // 2 for i in range(2)]
    # 값 글 상자는 글 폭으로 좁히되, 큰 굵은 숫자 어림(`_value_w`)보다 좁히지 않는다(다른 글꼴에서 줄꺾임 방지)
    value_w = [min(slot, max(_text_w(item["value"], plan["vpt"]), _value_w(item["value"], plan["vpt"])))
               for item in bars]
    values = [(c - vw // 2, base - bh - value_h, c - vw // 2 + vw, base - bh)
              for c, vw, bh in zip(centers, value_w, heights)]
    rects = [(c - bar_w // 2, base - bh, c - bar_w // 2 + bar_w, base) for c, bh in zip(centers, heights)]
    pad = L.GAP // 4
    ends = []
    for i, sign in ((0, 1), (1, -1)):  # 첫 막대는 오른쪽 옆, 끝 막대는 왼쪽 옆
        if heights[i] > heights[1 - i]:  # 높은 쪽: 막대 옆, 위 끝 바로 아래(값 글보다 아래)
            ends.append((centers[i] + sign * (bar_w // 2 + pad), base - heights[i] + pad))
        else:  # 낮은 쪽: 값 글(또는 막대) 옆, 값 글 가운데 높이
            ends.append((centers[i] + sign * (max(value_w[i], bar_w) // 2 + pad), values[i][1] + value_h // 2))
    (x1, y1), (x2, y2) = ends
    if x2 - x1 < L.GAP or abs(y2 - y1) < pad:
        return None
    solids = values + rects
    for step in range(1, 20):  # 화살표가 값 글·막대를 지나지 않는다
        px, py = x1 + (x2 - x1) * step // 20, y1 + (y2 - y1) * step // 20
        if any(r[0] < px < r[2] and r[1] < py < r[3] for r in solids):
            return None
    bw, bh = plan["badge_w"], plan["badge_h"]

    def line_y(px: int) -> int:
        px = min(max(px, x1), x2)
        return y1 + (y2 - y1) * (px - x1) // (x2 - x1)

    # 표식 자리: 화살표 위(선에서 pad 떨어져), 화살표 가운데에 가까운 자리부터 본다
    middle = (x1 + x2) // 2
    spots = sorted(range(x1 - bw, x2 + 1, max((x2 - x1 + bw) // 24, 1)), key=lambda bx: abs(bx + bw // 2 - middle))
    for bx in spots:
        bx = min(max(bx, x), x + width - bw)
        by = min(line_y(bx), line_y(bx + bw)) - pad - bh
        badge = (bx, by, bx + bw, by + bh)
        if by >= y and not any(_overlap(badge, other) for other in solids):
            return {"zone": zone, "base": base, "value_w": value_w, "arrow": (x1, y1, x2, y2), "badge": (bx, by)}
    return None


def _draw_bars(ctx: Any, bars: list[dict], parts: list[int], plan: dict, x: int, y: int, width: int,
               height: int) -> None:
    n, slot = plan["n"], plan["slot"]
    diagonal = _diagonal(ctx, bars, plan, x, y, width, height)
    if diagonal:
        zone, base = diagonal["zone"], diagonal["base"]
    else:
        zone = height - plan["fixed"]
        base = y + plan["band"] + plan["value_h"] + zone
    nums = [_num(item) for item in bars]
    top = max(nums)
    bar_w = slot * _BAR_W // 100
    low, high = _mix(ctx.surface, ctx.color("accent1"), 0.3), ctx.color("accent1")
    value_ink = ctx.bg_ink()
    centers = []
    for i, item in enumerate(bars):
        ctx.part = parts[i]
        sx = x + i * (slot + L.GAP)
        centers.append(sx + slot // 2)
        bar_h = int(zone * nums[i] / top) if top else 0  # 0부터 값에 비례(최소 높이 없음: 숫자를 왜곡하지 않는다)
        color = high if i == n - 1 else _mix(low, high, i / max(n - 1, 1) * 0.6)
        if bar_h > 0:
            L._box(ctx, MSO_SHAPE.RECTANGLE, sx + (slot - bar_w) // 2, base - bar_h, bar_w, bar_h, color)
        value_color = _on_bg(ctx, high) if i == n - 1 else value_ink
        vw = diagonal["value_w"][i] if diagonal else slot
        L._text(ctx, sx + (slot - vw) // 2, base - bar_h - plan["value_h"], vw, plan["value_h"], item["value"],
                plan["vpt"], value_color, bold=True, major=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.BOTTOM,
                wrap=False)  # 글꼴이 어림보다 넓어도 두 줄로 꺾여 제목 쪽으로 올라가지 않게
        L._text(ctx, sx, base, slot, plan["label_h"], plan["labels"][i], ctx.body, ctx.bg_ink(),
                align=PP_ALIGN.CENTER)
    if plan["caption"]:
        ctx.part = min(parts)
        L._text(ctx, x, base + plan["label_h"], width, plan["caption_h"], plan["caption"], ctx.label_pt,
                ctx.bg_ink(), align=PP_ALIGN.CENTER)
    if plan["ratio"]:
        ctx.part = max(parts)  # 시간 순서로 바꿔 그려도 두 막대가 다 나온 뒤에
        accent = ctx.color("accent3")
        bw, bh = plan["badge_w"], plan["badge_h"]
        arrow_color = _mix(accent, ctx.color("lt1"), 0.15)
        if diagonal:
            bx, by = diagonal["badge"]
            _connector(ctx, *diagonal["arrow"], arrow_color)
        else:
            mid = y + bh // 2
            bx, by = min(max((centers[0] + centers[-1] - bw) // 2, x), x + width - bw), y
            if centers[-1] - centers[0] > bw:
                _connector(ctx, centers[0], mid, centers[-1], mid, arrow_color)
        shape = L._box(ctx, MSO_SHAPE.ROUNDED_RECTANGLE, bx, by, bw, bh, accent)
        if shape is not None:
            shape.adjustments[0] = 0.3
            L._write(shape.text_frame, plan["ratio"], ctx.item, ctx.ink(accent), bold=True, major=True,
                     align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    ctx.part = None


# ---------------------------------------------------------------- 도넛

def _donut_plan(ctx: Any, item: dict, width: int, height: int, cap: int | None = None) -> dict | None:
    """도넛 지름과 글. 가운데 구멍에 값(한 줄)과 이름표를 넣고, 이름표가 안 들어가면 고리 아래에 둔다.
    구멍이 값 한 줄도 못 담으면 None(넘침)."""
    title = item["title"] or item["text"]
    value = item["value"]
    for inside in (True, False):
        below = 0 if inside or not title else ctx.measure(title, ctx.body, width) + L.GAP // 2
        d = min(width, height - below, cap or width)
        hole = d - 2 * (d * _RING // 100)
        square = hole * 70 // 100  # 구멍에 든 네모(이름표 폭)
        if square <= 0:
            continue
        title_h = ctx.measure(title, ctx.label_pt, square) if inside and title else 0
        # 값은 구멍 지름의 _VALUE_SHARE%(어림 폭)까지 크게(견본 비율). 글 묶음(값+이름표) 높이에서 구멍 원의 현 폭에
        # 한 줄로 드는 가장 큰 크기. 현 폭이 이름표 폭(네모)보다 좁아지면 그 크기는 쓰지 않는다.
        top_pt = int(hole * _VALUE_SHARE // 100 / (max(_value_units(value), 1.0) * _EMU_PT))
        sizes = {*range(top_pt, ctx.item - 1, -1), ctx.kpi_pt, ctx.kpi_pt * 2 // 3, ctx.item + 6, ctx.item}
        for vpt in sorted((pt for pt in sizes if pt <= max(top_pt, ctx.item)), reverse=True):
            value_h = ctx.measure(value, vpt, hole, major=True)
            inner = value_h + title_h
            if inner >= hole:
                continue
            side = isqrt(hole * hole - inner * inner) * 95 // 100  # 글 묶음 위·아래 끝에서 구멍 원의 현 폭
            # 측정 한 줄 + 큰 굵은 숫자 어림 폭(`_value_w`): 변환기 글꼴이 달라도 값이 두 줄로 꺾여 이름표를 덮지 않게
            if side < square or _value_w(value, vpt) > side or not _one_line(ctx, value, vpt, side):
                continue
            return {"d": d, "hole": hole, "side": side, "vpt": vpt, "value_h": value_h, "title": title,
                    "inside": inside, "title_h": title_h, "below": below}
    return None


def _donut_min(ctx: Any, item: dict, width: int) -> int:
    """도넛이 가로 width에서 들어가는 가장 작은 높이(이름표 아래 배치 기준 어림)."""
    side = _text_w(item["value"], ctx.item)
    d = side * 100 // 70 * 100 // (100 - 2 * _RING) + 1
    title = item["title"] or item["text"]
    return d + (ctx.measure(title, ctx.body, width) + L.GAP // 2 if title else 0)


def _draw_donut(ctx: Any, item: dict, part: int, plan: dict, x: int, y: int, width: int) -> None:
    ctx.part = part
    d = plan["d"]
    rx = x + (width - d) // 2
    accent = ctx.color("accent3")
    ring = d * _RING // 100
    track = L._box(ctx, MSO_SHAPE.DONUT, rx, y, d, d, ctx.surface)
    if track is not None:
        track.adjustments[0] = ring / d
    share = min(max(_num(item) / 100, 0.0), 1.0)
    if share >= 1:
        full = L._box(ctx, MSO_SHAPE.DONUT, rx, y, d, d, accent)
        if full is not None:
            full.adjustments[0] = ring / d
    elif share > 0:
        arc = L._box(ctx, MSO_SHAPE.BLOCK_ARC, rx, y, d, d, accent)
        if arc is not None:  # 12시에서 시계 방향(각도 1/60000°, python-pptx 정규화 값 = 각도 × 0.6)
            arc.adjustments[0] = 270 * 0.6
            arc.adjustments[1] = ((270 + share * 360) % 360) * 0.6
            arc.adjustments[2] = ring / d
    # 구멍을 바탕색(lt1) 원으로 채운다: 어두운 덱에서도 가운데 글이 읽히고, 넘침·대비 검사가 글 바탕을 바로 본다.
    hole, fill = plan["hole"], ctx.color("lt1")
    L._box(ctx, MSO_SHAPE.OVAL, rx + (d - hole) // 2, y + (d - hole) // 2, hole, hole, fill)
    side = plan["side"]
    inner = plan["value_h"] + plan["title_h"]
    sx, sy = rx + (d - side) // 2, y + (d - inner) // 2
    value_color = _readable(accent, fill, ctx.ink(fill))
    L._text(ctx, sx, sy, side, plan["value_h"], item["value"], plan["vpt"], value_color, bold=True,
            major=True, align=PP_ALIGN.CENTER, wrap=False)
    if plan["title"] and plan["inside"]:
        L._text(ctx, sx, sy + plan["value_h"], side, plan["title_h"], plan["title"], ctx.label_pt, ctx.ink(fill),
                align=PP_ALIGN.CENTER)
    elif plan["title"]:
        L._text(ctx, x, y + d + L.GAP // 2, width, plan["below"] - L.GAP // 2, plan["title"], ctx.body,
                ctx.bg_ink(), align=PP_ALIGN.CENTER)
    ctx.part = None


# ---------------------------------------------------------------- 묶어 놓기

def _split(items: list[dict], kind: str) -> tuple[list[int], int | None, list[int]]:
    """(막대 항목 번호, 도넛 항목 번호, 카드 항목 번호)."""
    bars = _bar_group(items) if kind == "bars" else []
    donut = _donut_index(items, bars)
    if kind == "donut" and donut is None:
        bars = []
    rest = [i for i in range(len(items)) if i not in bars and i != donut and L._label(items[i]) + items[i]["value"]]
    return bars, donut, rest


def _cards_h(ctx: Any, items: list[dict], parts: list[int], width: int) -> int:
    return L._dry_run(ctx, lambda: L._kpi_cards(ctx, [items[i] for i in parts], 0, 0, width, 0, parts=parts))


def _across(ctx: Any, items: list[dict], groups: tuple, x: int, y: int, w: int, h: int) -> int:
    """가로로 나란히: 막대(항목 수만큼) | 도넛 | 카드. 막대는 영역 높이를 채우고 나머지는 세로 가운데."""
    bars, donut, rest = groups
    weights = []
    if bars:
        weights.append(("bars", len(bars) + 0.5))
    if donut is not None:
        weights.append(("donut", 2.0))
    if rest:
        weights.append(("cards", 1.4 * min(len(rest), 2)))
    total = sum(weight for _, weight in weights)
    free = w - (len(weights) - 1) * L.GAP * 2
    widths = {name: int(free * weight / total) for name, weight in weights}
    heights: dict[str, int] = {}
    plans: dict[str, Any] = {}
    overflow = False
    if bars:
        plan = _bars_plan(ctx, [items[i] for i in bars], widths["bars"])
        overflow |= plan is None
        plans["bars"] = plan
        heights["bars"] = max(plan["min"], h) if plan else h + 1
    if donut is not None:
        plan = _donut_plan(ctx, items[donut], widths["donut"], h)
        overflow |= plan is None
        plans["donut"] = plan
        heights["donut"] = plan["d"] + plan["below"] if plan else _donut_min(ctx, items[donut], widths["donut"])
    if rest:
        if widths["cards"] < L._min_inner(L.MIN_CHARS, ctx.body) + 2 * L.PAD:
            overflow = True
        heights["cards"] = _cards_h(ctx, items, rest, widths["cards"])
    used = max(heights.values())
    if overflow:
        return max(used, h + 1)
    if ctx.dry or used > h:
        return used
    cx = x
    for name, _ in weights:
        cw, ch = widths[name], heights[name]
        top = y + (used - ch) // 2
        if name == "bars":
            _draw_bars(ctx, [items[i] for i in bars], bars, plans["bars"], cx, top, cw, ch)
        elif name == "donut":
            _draw_donut(ctx, items[donut], donut, plans["donut"], cx, top, cw)
        else:
            L._kpi_cards(ctx, [items[i] for i in rest], cx, top, cw, ch, parts=rest)
        cx += cw + 2 * L.GAP
    return used


def _down(ctx: Any, items: list[dict], groups: tuple, x: int, y: int, w: int, h: int) -> int:
    """세로로 쌓기(세로로 긴 쪽): 막대 → 도넛 → 카드. 카드는 내용 높이, 막대·도넛이 남은 높이를 나눈다."""
    bars, donut, rest = groups
    cards_h = _cards_h(ctx, items, rest, w) if rest else 0
    parts = int(bool(bars)) + int(donut is not None) + int(bool(rest))
    room = h - cards_h - (parts - 1) * L.GAP * 2
    bars_plan = _bars_plan(ctx, [items[i] for i in bars], w) if bars else None
    if bars and bars_plan is None:
        return h + 1
    donut_room = room * 45 // 100 if bars else room
    donut_plan = None
    if donut is not None:
        donut_plan = _donut_plan(ctx, items[donut], w, max(donut_room, 0), cap=w * 3 // 4)
        if donut_plan is None:
            return h + 1
    donut_h = donut_plan["d"] + donut_plan["below"] if donut_plan else 0
    bars_h = room - donut_h if bars else 0
    if bars_plan and bars_h < bars_plan["min"]:
        bars_h = bars_plan["min"]
    used = bars_h + donut_h + cards_h + (parts - 1) * L.GAP * 2
    if ctx.dry or used > h:
        return used
    top = y
    if bars_plan:
        _draw_bars(ctx, [items[i] for i in bars], bars, bars_plan, x, top, w, bars_h)
        top += bars_h + 2 * L.GAP
    if donut_plan:
        _draw_donut(ctx, items[donut], donut, donut_plan, x, top, w)  # type: ignore[arg-type]
        top += donut_h + 2 * L.GAP
    if rest:
        L._kpi_cards(ctx, [items[i] for i in rest], x, top, w, cards_h, parts=rest)
    return used


def draw_figure(ctx: Any, items: list[dict], kind: str | None, x: int, y: int, w: int, h: int) -> int:
    """숫자 그림을 그리고 쓴 높이를 돌려준다. 가로로 나란히·세로로 쌓기 가운데 영역에 들어가는 배치(넓은 쪽은 가로
    먼저)를 쓰고, 어느 것도 안 들어가면 가장 낮은 배치의 높이(> h)를 돌려준다(그리지 않음)."""
    groups = _split(items, kind or "")
    layouts = [_across, _down] if w >= h else [_down, _across]
    heights = [L._dry_run(ctx, lambda fn=fn: fn(ctx, items, groups, x, y, w, h)) for fn in layouts]
    fitting = [i for i, height in enumerate(heights) if height <= h]
    if not fitting:
        return min(heights)
    return layouts[fitting[0]](ctx, items, groups, x, y, w, h)


def figure_fits(ctx: Any, items: list[dict], kind: str, w: int, h: int) -> bool:
    """가장 작은 본문 크기에서 그림이 영역에 들어가는가(크기 고르기와 무관하게 그림을 쓸지 정한다)."""
    saved = ctx.body
    ctx.body = L.BODY_PT
    try:
        return L._dry_run(ctx, lambda: draw_figure(ctx, items, kind, 0, 0, w, h)) <= h
    finally:
        ctx.body = saved


from . import pptx_layouts as L  # noqa: E402  (서로 가져오기: 위 정의를 마친 뒤 가져온다)
