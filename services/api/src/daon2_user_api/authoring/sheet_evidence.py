"""제안서 장표의 근거 나누기와 옛 고객 정보 찾기(설계 2026-12-14 제안서 템플릿 장표 §4.6). 순수 함수."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Sequence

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
    """승인 지식 문서 중 제안서를 제목으로 가른다. 「제안요청서」·「과업」·「RFP」가 있으면 제안서로 보지 않는다(「RFP 대응」은 제안서)."""
    return re.search(r"제안서|제안\s*(?:발표|최종|PT|본문)", title.replace(" ", "")) is not None and not _RFP_NAME.search(re.sub(r"RFP\s*대응", "", title, flags=re.I))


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
    numbers: Any = None  # 이 사업 자료의 숫자(`number_check.NumberCheck`). 있으면 장표의 숫자를 값으로 대조한다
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

# 요구 번호(「SFR-001~003」·「SFR-001, 002」). 뒤에 낱말이 와도(「SFR-001 점검」) 단위가 붙은 숫자가 아니다
_AMOUNT = r"(?!\d|\s?(?:%|퍼센트|[초건배명원억점분GT]|시간|개월)(?![가-힣]))"
_ID_RUN = re.compile(rf"(?<![A-Za-z0-9])[A-Z]{{2,5}}-\d{{1,4}}{_AMOUNT}(?:-\d{{1,3}}{_AMOUNT})?(?:\s*[~∼〜～,·/]\s*(?:[A-Z]{{2,5}}-)?\d{{2,4}}{_AMOUNT})*")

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


_OLD_COMPANY = re.compile(r"(?<![가-힣A-Za-z0-9])(?:㈜|\(주\)|주식회사)[^\S\n]*([가-힣A-Za-z][가-힣A-Za-z0-9]+)|([가-힣A-Za-z][가-힣A-Za-z0-9]+)[^\S\n]*(?:㈜|\(주\))"
                          r"|(?:일반\s*현황|연혁|연력|회사\s*소개)[^()\n]{0,15}\(([가-힣A-Za-z][가-힣A-Za-z0-9]{2,})\)")
_COMMON_WORD = re.compile(r"(?:제안|주관|수행|참여|협력|공동|당|자|원도급|하도급)(?:사|업체|기관|수급사|수급인|수급체)|회사|업체|기업|컨소시엄|발주(?:처|기관|자)"
                          r"|.*(?:기간|공수|일수|일정|소요|투입|주기|인원|단위)"
                          r"|.*(?:조직도|현황|연혁|실적|개요|소개|사항|내용|요약|예시|기준|분야|인력|조직|담당|본부|부서|[가-힣]팀)")
# 이름이 어디서 끝나는지 분명한 표기: 「㈜한빛」 뒤가 문장 끝·조사이거나 「한빛(주)」. 「㈜데이터 스트림즈」의 「데이터」는 이름의 일부일 수 있다
_CUT_NAME = re.compile(r"[^\S\n]+(?!대표|주관|참여|협력|컨소시엄|공동|소속|담당)[가-힣A-Za-z]")
_LAST_PARTICLE = re.compile(r"(?:에서|은|는|이|가|을|를|의|와|과|로|도)$")


def old_companies(text: str, old: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """기존 제안서(old)에 회사로 적힌 이름 중 이 사업 자료(allowed)에는 없는데 text에 나온 것. 두 글자 이름은 (주)가 붙은 것만 본다."""
    names = dict.fromkeys(name for source in old for match in _OLD_COMPANY.finditer(source) for name in match.groups() if name)
    here, fresh = _tight(text), _tight("\n".join(allowed))
    out: dict[str, None] = {}
    for full in names:
        if _NOT_COMPANY.match(full) or _COMMON_WORD.fullmatch(full):
            continue
        short = _LAST_PARTICLE.sub("", full)
        for name in (full, short) if len(short) > 2 else (full,):
            shown = name in here if len(name) > 2 else re.search(rf"(?:㈜|\(주\)|주식회사){re.escape(name)}|(?<![가-힣A-Za-z0-9]){re.escape(name)}(?:㈜|\(주\))", here)
            if shown and name not in fresh and not _COMMON_WORD.fullmatch(name):
                out[short if len(short) > 2 else full] = None
                break
    return list(out)


def sure_companies(names: Sequence[str], old: Sequence[str]) -> list[str]:
    """old_companies가 찾은 이름 중 (주) 없이 적혀도 회사로 볼 수 있는 것(보통 낱말을 회사로 잘못 바꾸지 않는다)."""
    sure = {name for source in old for match in _OLD_COMPANY.finditer(source) for at, name in enumerate(match.groups())
            if name and (at or _LAST_PARTICLE.search(name) or not _CUT_NAME.match(source, match.end()))}
    sure |= {_LAST_PARTICLE.sub("", name) for name in sure}
    return [name for name in names if name in sure]


_GOAL_NAME = r"[가-힣A-Za-z]{0,8}(?:정확도|만족도|신뢰도|정밀도|가용성|(?<![효비환세요])(?:율|률))"
_GOAL_BOUND = r"(\d+(?:\.\d+)?)(?:%|퍼센트)(?!에서|보다)(이상|초과|이하|미만|이내)?"
_GOAL_AFTER = re.compile(f"({_GOAL_NAME})((?:(?!{_GOAL_NAME}).){{0,20}}?){_GOAL_BOUND}")  # 정확도 90% 이상
_GOAL_BEFORE = re.compile(f"{_GOAL_BOUND}의({_GOAL_NAME})")  # 90% 이상의 정확도
_LOW = ("이상", "초과")
_NEAR = 4  # 「이상·이하」가 없는 값은 지표 이름에 이만큼 붙어 있어야 그 지표의 값으로 본다


@lru_cache(maxsize=256)
def _goals(text: str) -> tuple[tuple[str, str, float, str], ...]:
    """글에서 (지표 이름, 같은 지표인지 가리는 말, %, 이상·이하)를 찾는다."""
    tight = re.sub(r"[\s|]", "", text)
    front = list(_GOAL_BEFORE.finditer(tight))
    ends = {match.end(3) for match in front}
    found = [(match[3], match[1], match[2]) for match in front]
    found += [(match[1], match[3], match[4]) for match in _GOAL_AFTER.finditer(tight)
              if match.end(1) not in ends and (match[4] or len(match[2]) <= _NEAR)]
    out = []
    for name, value, bound in found:
        name = name.replace("률", "율")
        core = "정확도" if name[-3:] in ("정답율", "정확율") else name[-4:] if name[-4:-3] in ("오", "미") else name[-3:]
        out.append((name, core, float(value), bound or ""))
    return tuple(out)


def _nearest(name: str, rows: list[tuple[str, str, float, str]]) -> list[tuple[str, str, float, str]]:
    """앞말까지 같은 지표(「음성인식 정확도」)가 있으면 그것만 견준다."""
    def alike(other: str) -> int:
        return next((at for at, (a, b) in enumerate(zip(reversed(name), reversed(other))) if a != b), min(len(name), len(other)))
    best = max((alike(row[0]) for row in rows), default=0)
    return [row for row in rows if alike(row[0]) == best] if best >= 5 else rows


def goal_conflicts(text: str, request: Sequence[str], others: Sequence[str]) -> list[str]:
    """제안요청서(request)나 다른 근거(others)에 「이상·이하」로 적힌 같은 지표의 기준과 맞지 않는 목표치. 「정확도 85% 이상(제안요청서는 90% 이상)」."""
    asked = [goal for source in request for goal in _goals(source) if goal[3]]
    known = [*asked, *(goal for source in others for goal in _goals(source) if goal[3])]
    out = []
    for line in text.split("\n"):
        for name, core, value, bound in _goals(line):
            def same(rows: list[tuple[str, str, float, str]]) -> list[tuple[str, str, float, str]]:
                return _nearest(name, [row for row in rows if row[1] == core and (not bound or (row[3] in _LOW) == (bound in _LOW))])
            base, every = same(asked), same(known)
            met = not base or any(value >= row[2] if row[3] in _LOW else value <= row[2] for row in base)
            if every and not (met and value in [row[2] for row in every]):
                row = (base or every)[0]
                out.append(f"{name} {value:g}%{' ' + bound if bound else ''}({'제안요청서' if base else '근거'}는 {row[2]:g}% {row[3]})")
    return list(dict.fromkeys(out))


def unknown_numbers(text: str, sources: Sequence[str]) -> list[str]:
    """단위가 붙은 숫자 중 sources 어디에도 없는 것."""
    pool = _tight("\n".join(sources))
    text = _ID_RUN.sub("번호", text)
    return list(dict.fromkeys(match.group(0) for match in _METRIC.finditer(text) if not _has(pool, match.group(0))))
