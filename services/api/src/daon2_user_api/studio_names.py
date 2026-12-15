"""모델이 소스의 기관 이름을 잘못 옮긴 것을 바로잡는다(2026-12-15 실제 화면: 새솔복지공단 → 새솔시설공단).

소스에 없는 이름이 소스의 이름과 앞 두 글자·끝말·길이가 같고 가운데만 다르거나, 같은 말이 겹친 것(정보정보)일 때만 고친다.
「한국」·「서울」처럼 흔한 앞말은 실제로 다른 기관일 수 있고, 소스가 「새솔복지공단과 시설공단」처럼 앞말을 줄여 쓴 둘째 기관일 수도 있으며, 앞말이 같은 이름이 소스에 둘이면 어느 것인지 알 수 없으므로 그대로 둔다.
"""
from __future__ import annotations

import re
from os.path import commonprefix
from typing import Any, Mapping

from .studio_context_builder import ContextPack

_KIND = "공단|재단|협회|학회|진흥원|개발원|정보원|연구원"
_PERSON = "연구원"  # 사람의 직함이기도 해서 겹친 말만 고친다
_AFTER = r"(?:에서는|에서|에게는|에게|으로는|으로|로|이라는|이라고|이라|이며|이고|이다|입니다|과의|과는|과|와의|와는|와|의|은|는|이|가|을|를|도|만|에|까지|부터)?(?![가-힣])"
_NAME = re.compile(rf"(?<![가-힣A-Za-z0-9])[가-힣]{{3,14}}?(?P<kind>{_KIND})(?={_AFTER})")
_TWICE = re.compile(r"(.{2,4})\1")
# 이 말로 시작하는 기관은 여럿 있다: 나라·지역 이름과 하는 일을 적은 말.
_COMMON = frozenset((
    "한국 대한 국민 국가 국립 국제 세계 전국 중앙 공공 민간 동북 동남 서북 서남 남북 수도 "
    "서울 부산 대구 인천 광주 대전 울산 세종 경기 강원 충북 충남 충청 전북 전남 전라 경북 경남 경상 제주 영남 호남 "
    "수원 성남 고양 용인 부천 안산 안양 남양 화성 평택 의정 시흥 파주 김포 광명 군포 하남 오산 이천 안성 구리 포천 양주 여주 과천 "
    "춘천 원주 강릉 동해 태백 속초 삼척 청주 충주 제천 천안 공주 보령 아산 서산 논산 계룡 당진 전주 군산 익산 정읍 남원 김제 "
    "목포 여수 순천 나주 광양 포항 경주 김천 안동 구미 영주 영천 상주 문경 경산 창원 진주 통영 사천 김해 밀양 거제 양산 서귀 "
    "강남 강북 강동 강서 종로 중구 동구 서구 남구 북구 용산 성동 광진 동대 중랑 성북 도봉 노원 은평 서대 마포 양천 구로 금천 영등 동작 관악 서초 송파 "
    "사회 교육 문화 환경 산업 과학 기술 정보 의료 보건 건강 청소 청년 여성 노인 아동 장애 가족 주민 시민 지역 지방 농업 농어 어업 수산 산림 해양 항만 항공 철도 "
    "도로 교통 도시 시설 주택 토지 건설 건축 금융 신용 예금 보험 연금 근로 노동 고용 소상 중소 기업 창업 벤처 무역 수출 관광 체육 예술 언론 방송 통신 인터 전자 "
    "전기 전력 가스 석유 석탄 원자 에너 기후 안전 재난 소방 경찰 국방 군인 보훈 법률 변호 세무 회계 소비 품질 표준 특허 저작 개인 디지 인공 데이 "
    "선임 책임 수석 전임 전문 전담 보조 공동 참여 객원 초빙 위촉 외부 내부 연구 학술 장학 복지 자원 평생 통합 종합 생명 공인 경제 식품 직업 대학 자동 자연 미래 "
    "달성 기장 울주 강화 옹진 홍천 횡성 영월 평창 정선 철원 화천 양구 인제 고성 보은 옥천 영동 증평 진천 괴산 음성 단양 금산 부여 서천 청양 홍성 예산 태안 "
    "완주 진안 무주 장수 임실 순창 고창 부안 담양 곡성 구례 고흥 보성 화순 장흥 강진 해남 영암 무안 함평 영광 장성 완도 진도 신안 "
    "의성 청송 영양 영덕 청도 고령 성주 칠곡 예천 봉화 울진 울릉 의령 함안 창녕 남해 하동 산청 함양 거창 합천 가평 양평 연천 교보 "
    "미국 일본 중국 영국 독일 유럽 아시 삼성 롯데 포스 현대 두산 한화 농협 신한 우리 하나 엘지 에스"
).split())


def source_names(data: Any, pack: ContextPack, said: str = "") -> Any:
    """모델 답의 글에서 잘못 옮긴 기관 이름을 소스의 이름으로 바꾼 새 값. said(사용자 지시·확정한 구성)에 있는 이름은 그대로 둔다."""
    source = "\n".join(passage.text for passage in pack.passages)
    files = "\n".join(dict.fromkeys(passage.filename for passage in pack.passages))
    text = re.sub(r"\s", "", f"{source}\n{said}")
    flat = f"{text}\n{re.sub(r'\s', '', files)}"
    names = {found.group(): found["kind"] for found in _NAME.finditer(source)}

    def right(found: re.Match[str]) -> str:
        name, kind = found.group(), found["kind"]
        if name in flat:
            return name
        once = _TWICE.sub(r"\1", name)
        if names.get(once) == kind:
            return once
        head = name[:2]
        alike = [one for one in names if one.startswith(head)]
        if head in _COMMON or kind == _PERSON or len(alike) != 1 or names[alike[0]] != kind or len(alike[0]) != len(name) or text.count(head) != text.count(alike[0]):
            return name
        rest = name[len(commonprefix((name, alike[0]))):]
        listed = re.search(re.escape(rest.removesuffix(kind)) + r"[·ㆍ,/]", flat)  # 「복지·시설·교육공단」
        return name if rest in flat or listed else alike[0]

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return _NAME.sub(right, value)
        if isinstance(value, Mapping):
            return {key: walk(one) for key, one in value.items()}
        return [walk(one) for one in value] if isinstance(value, list) else value
    return walk(data) if names else data
