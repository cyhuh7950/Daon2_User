"""제안서 장표의 근거 나누기와 옛 고객 정보 찾기(설계 2026-12-14 제안서 템플릿 장표 §4.6). 순수 함수."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Sequence

COMMON, BUSINESS = "common", "business"

_COMMON_WORDS = re.compile(
    r"품질|(?:사업|프로젝트|일정|진도|위험|리스크|이슈|인력|형상|변경|산출물|문서|의사소통|범위|보안|장애)\s*관리|관리\s*(?:방안|계획|체계)"
    r"|(?:추진|수행|세부)\s*일정|^일정|추진\s*체계|수행\s*(?:조직|인력|체계)|투입\s*인력|조직\s*(?:구성|및|도)|기밀|비밀|개인정보\s*보호"
    r"|교육\s*(?:$|훈련|지원|계획|방안|및)|기술\s*(?:이전|지원)|유지\s*(?:보수|관리)|하자|시험|테스트|검수|인수|비상|재해|백업"
    r"|일반\s*현황|회사\s*(?:소개|현황|연혁)|제안사|연혁|수행\s*실적|주요\s*실적|보고\s*(?:체계|계획)|지원\s*(?:부문|방안|체계)")
_RFP_NAME = re.compile(r"제안\s*요청|과업|RFP|제안\s*안내|입찰\s*공고", re.IGNORECASE)


def content_kind(titles: Sequence[str]) -> str:
    """제목에 공통 내용(품질·사업 관리, 일정, 교육, 유지보수 등)을 뜻하는 말이 있으면 공통. 작성자가 목차에서 바꿀 수 있다."""
    return COMMON if any(_COMMON_WORDS.search(str(title or "").strip()) for title in titles) else BUSINESS


def with_kinds(outline: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """목차 항목마다 공통/업무를 채운다(정해진 값은 그대로, 요구사항 대응표는 빼고). 윗 항목 제목도 본다."""
    titles: list[str] = []
    rows = []
    for item in outline:
        titles = [*titles[:item["level"] - 1], str(item["title"])]
        rows.append(dict(item) if item.get("fill") or item.get("content_kind") else {**item, "content_kind": content_kind(titles)})
    return rows


def is_past_proposal(title: str) -> bool:
    """승인 지식 문서 중 제안서를 제목으로 가른다. 「제안요청서」·「과업」·「RFP」가 있으면 제안서로 보지 않는다."""
    return "제안서" in title.replace(" ", "") and not _RFP_NAME.search(title)


@dataclass
class Evidence:
    """근거 구간 (번호, 글). `allowed`는 숫자·이름을 그대로 써도 되는 글(제안요청서 전체, 작성자 입력 등)."""
    rfp: list[tuple[str, str]] = field(default_factory=list)
    past: list[tuple[str, str]] = field(default_factory=list)
    knowledge: list[tuple[str, str]] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)
    company_known: bool = True  # 작성자가 제안사 정보를 주었는가
    request: list[str] = field(default_factory=list)  # 이 사업의 자료만(제안요청서 전체, 요청 글, 작성자 입력). 지식 문서는 뺀다
    own: list[str] = field(default_factory=list)  # 작성자가 준 글(입력 칸, 요청 글). 제안사 값은 여기 있는 것만 쓴다
    old: list[str] = field(default_factory=list)  # 옛 고객 정보를 가리는 글(이름을 지우지 않은 기존 제안서·템플릿 원문)

    def texts(self) -> dict[str, str]:
        return dict([*self.rfp, *self.past, *self.knowledge])

    def render(self) -> str:
        def block(name: str, rows: list[tuple[str, str]]) -> str:
            body = "\n".join(f'<source id="{ref}">\n{html.escape(text, quote=False)}\n</source>' for ref, text in rows)
            return f"<{name}>\n{body or '자료 없음'}\n</{name}>"
        return "\n".join((block("rfp", self.rfp), block("past_proposal", self.past), block("knowledge", self.knowledge)))


_FACTS = re.compile(
    r"\d(?:[\d,.]*\d)?\s*(?:조|억|천만|백만|만|천)?\s*원(?!칙)|\d(?:[\d,.]*\d)?\s*억"
    r"|(?:19|20)\d{2}\s*(?:년|[.\-/]\s*\d{1,2})"
    r"|(?<![\d.])\d{1,2}\s*(?:개월|년)(?!\s*(?:마다|주기|단위|이내|이하|전|후|간격))"
    r"|\d[\d,]*\s*(?:명|인(?![가-힣]))|\d(?:[\d,.]*\d)?\s*(?:M/M|MM\b)|\d[\d,]*\s*건")
_ORGS = re.compile(r"[가-힣A-Za-z]{2,}(?:공사|공단|재단|진흥원|연구원|병원|대학교|교육청|시청|구청|도청|군청|은행|협회|위원회)"
                   r"|(?:㈜|\(주\)|주식회사)\s*[가-힣A-Za-z]{2,}")
_NAMED = re.compile(r"(?:사업명|과업명|용역명|발주\s*기관|주관\s*기관|수요\s*기관|고객사?)\s*[:：]\s*([^\n,/|]{3,60})")
_METRIC = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)|\d(?:[\d,.]*\d)?\s*(?:%|퍼센트|초|시간|건|배|명|원|억|TB|GB|점|개월|분(?![가-힣])|분(?=\s*(?:이내|안|내|이하)))|제\s*\d+\s*조(?:의\s*\d+)?")


_DURATION = re.compile(r"(?:사업|과업|용역|계약|수행|구축|개발|추진)\s*기간[^\n]{0,40}?(\d{1,3})\s*(개월|일(?!\s*부터))")
_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2,5}[-_]\d{2,4}(?![A-Za-z0-9])")
_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:년|[.\-/])\s*(\d{1,2})\s*(?:월|[.\-/])\s*(\d{1,2})(?!\d)")


def project_months(texts: Sequence[str]) -> int | None:
    """제안요청서에 적힌 사업 기간(개월). 날수는 30일을 한 달로 올린다. 없거나 60개월을 넘으면 None."""
    for text in texts:
        for match in _DURATION.finditer(text):
            count = int(match[1]) if match[2] == "개월" else -(-int(match[1]) // 30)
            if 2 <= count <= 60:
                return count
    return None


def unknown_identifiers(text: str, sources: Sequence[str]) -> list[str]:
    """요구 번호(SFR-001)와 날짜 중 sources 어디에도 없는 것. 날짜는 쓰는 모양이 달라도 같은 날이면 있는 것으로 본다."""
    pool = "\n".join(sources)
    ids = {match.group(0).lower() for match in _IDENTIFIER.finditer(pool)}
    days = {tuple(map(int, match.groups())) for match in _DATE.finditer(pool)}
    found = [(match.start(), match.group(0)) for match in _IDENTIFIER.finditer(text) if match.group(0).lower() not in ids]
    found += [(match.start(), match.group(0)) for match in _DATE.finditer(text) if tuple(map(int, match.groups())) not in days]
    return list(dict.fromkeys(name for _, name in sorted(found)))


def _tight(text: str) -> str:
    return re.sub(r"[\s,]", "", text)


def _has(pool: str, fact: str) -> bool:
    """공백·쉼표를 뺀 글에 fact가 있는가. 「12명」을 「112명」에서 찾지 않는다."""
    return re.search(r"(?<![\d.])" + re.escape(_tight(fact)) if fact[:1].isdigit() else re.escape(_tight(fact)), pool) is not None


def carried_facts(text: str, old: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """text에 나온 고객명·사업명·금액·날짜·기간·인력·실적 중 기존 제안서(old)에는 있고 새 사업 자료(allowed)에는 없는 것."""
    past, fresh, here = _tight("\n".join(old)), _tight("\n".join(allowed)), _tight(text)
    found = [match.group(0).strip() for pattern in (_FACTS, _ORGS) for match in pattern.finditer(text)]
    found += [name for source in old for name in (match.group(1).strip() for match in _NAMED.finditer(source)) if _tight(name) in here]
    return list(dict.fromkeys(fact for fact in found if _has(past, fact) and not _has(fresh, fact)))


# 앞 낱말에 붙은 (주)는 그 낱말의 것(「다온소프트(주)」·「기간(주)」)이라 뒤 낱말을 이름으로 보지 않는다
_COMPANY_NAME = re.compile(r"(?<![가-힣A-Za-z0-9])(?:㈜|\(주\)|주식회사)[^\S\n]*([가-힣A-Za-z][가-힣A-Za-z0-9]+)")
_PARTICLES = re.compile(r"(?:입니다|이다|이며|이고|에서|에게|으로|까지|부터|은|는|이|가|을|를|의|와|과|에|로|도|만)*")
_NOT_COMPANY = re.compile(r"(?:설립|형태|등기|전환|법인|정관|대표)")


def unknown_companies(text: str, sources: Sequence[str]) -> list[str]:
    """「㈜한결」처럼 회사로 적은 이름 중 sources 어디에도 없는 것."""
    pool = _tight("\n".join(sources))

    def known(name: str) -> bool:
        return any(name[:end] in pool and _PARTICLES.fullmatch(name[end:]) for end in range(len(name), 1, -1))
    return list(dict.fromkeys(match.group(0) for match in _COMPANY_NAME.finditer(text)
                              if not _NOT_COMPANY.match(match[1]) and not known(match[1])))


_OLD_COMPANY = re.compile(r"(?:㈜|\(주\)|주식회사)[^\S\n]*([가-힣A-Za-z][가-힣A-Za-z0-9]{2,})|([가-힣A-Za-z][가-힣A-Za-z0-9]{2,})[^\S\n]*(?:㈜|\(주\))"
                          r"|(?:일반\s*현황|연혁|연력|회사\s*소개)[^()\n]{0,15}\(([가-힣A-Za-z][가-힣A-Za-z0-9]{2,})\)")


def old_companies(text: str, old: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """기존 제안서(old)에 회사로 적힌 이름 중 이 사업 자료(allowed)에는 없는데 text에 나온 것."""
    names = dict.fromkeys(name for source in old for match in _OLD_COMPANY.finditer(source) for name in match.groups() if name)
    here, fresh = _tight(text), _tight("\n".join(allowed))
    return [name for name in names if not _NOT_COMPANY.match(name) and name in here and name not in fresh]


_GOAL_NAME = r"[가-힣A-Za-z]{0,8}(?:정확도|만족도|신뢰도|정밀도|가용성|(?<![효비환세요])(?:율|률))"
_GOAL_BOUND = r"(\d+(?:\.\d+)?)(?:%|퍼센트)(이상|초과|이하|미만|이내)?"
_GOAL_AFTER = re.compile(f"({_GOAL_NAME})((?:(?!{_GOAL_NAME}).){{0,30}}?){_GOAL_BOUND}")  # 정확도 90% 이상
_GOAL_BEFORE = re.compile(f"{_GOAL_BOUND}의({_GOAL_NAME})")  # 90% 이상의 정확도
_LOW = ("이상", "초과")


def _goals(text: str) -> list[tuple[str, str, float, str]]:
    """글에서 (지표 이름, 같은 지표인지 가리는 말, %, 이상·이하)를 찾는다."""
    tight = re.sub(r"[\s|]", "", text)
    front = list(_GOAL_BEFORE.finditer(tight))
    found = [(match[3], match[1], match[2]) for match in front]
    found += [(match[1], match[3], match[4]) for match in _GOAL_AFTER.finditer(tight) if not any(one.end() == match.end(1) for one in front)]
    out = []
    for name, value, bound in found:
        core = name[-3:].replace("률", "율")
        out.append((name, "정확도" if core in ("정답율", "정확율") else core, float(value), bound or ""))
    return out


def goal_conflicts(text: str, request: Sequence[str], others: Sequence[str]) -> list[str]:
    """제안요청서(request)나 다른 근거(others)에 적힌 같은 지표의 값과 맞지 않는 목표치. 「정확도 85% 이상(제안요청서 90% 이상)」."""
    asked = [goal for source in request for goal in _goals(source)]
    known = [*asked, *(goal for source in others for goal in _goals(source))]
    out = []
    for line in text.split("\n"):
        for name, core, value, bound in _goals(line):
            def same(rows: list[tuple[str, str, float, str]]) -> list[tuple[str, str, float, str]]:
                return [row for row in rows if row[1] == core and (not bound or not row[3] or (row[3] in _LOW) == (bound in _LOW))]
            base = same(asked)
            met = not base or any(value >= row[2] if row[3] in _LOW else value <= row[2] if row[3] else value == row[2] for row in base)
            if same(known) and not (met and value in [row[2] for row in same(known)]):
                row = (base or same(known))[0]
                out.append(f"{name} {value:g}%{' ' + bound if bound else ''}({'제안요청서' if base else '근거'}는 {row[2]:g}%{' ' + row[3] if row[3] else ''})")
    return list(dict.fromkeys(out))


def unknown_numbers(text: str, sources: Sequence[str]) -> list[str]:
    """단위가 붙은 숫자 중 sources 어디에도 없는 것."""
    pool = _tight("\n".join(sources))
    return list(dict.fromkeys(match.group(0) for match in _METRIC.finditer(text) if not _has(pool, match.group(0))))
